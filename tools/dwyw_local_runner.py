#!/usr/bin/env python3
"""Run one Do What You Want app ticket on the LOCAL model (t1593u). No hosted call anywhere on this path.

screen.sh starts this (through run_with_timeout.py, so Stop, Pause, the focus guard and agent-input stamping
apply) for every DWYW_UI ticket without HOSTED_OPT_IN. Steps, each timed into STEPS.json:
  plan     local model turns REQUEST.txt into {app, new_window, steps, close_after} (JSON mode)
  before   screencapture evidence/before.png
  focus    dwyw_focus_app.py brings the app forward (FRONTMOST_OK required)
  act-N    dwyw --provider ollama (loopback) does one small step
  after    screencapture evidence/after.png + OCR (EXPECT_TEXT check)
  close    dwyw_focus_app.py --close-unsaved for the window this ticket opened
  cleanup  screencapture evidence/cleanup.png
Writes RESULT.md (with the model line), MODEL_USED and STEPS.json. A failure is reported as a failure; it never
retries on a hosted model.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dwyw_local as L  # noqa: E402

TOOLS = Path(__file__).resolve().parent
FOCUS = TOOLS / "dwyw_focus_app.py"
MAX_STEPS = 12  # t1597: was 4, which silently dropped steps 5-8 of an 8-step request (T-...513857)
SINGLE_WINDOW_APPS = frozenset({"Calculator", "System Settings", "System Preferences", "Clock", "Weather",
                                "Activity Monitor", "Photo Booth", "App Store", "Music", "Podcasts", "News", "Stocks"})
OCR = Path.home() / "dwyw-ui" / "bin" / "ocr"
APP_DIRS = (Path("/Applications"), Path("/System/Applications"), Path("/System/Applications/Utilities"),
            Path("/Applications/Utilities"))
# t1628u: by default the app does what Rodney asks (his own instruction, on his own Mac): no approval gate for
# passwords, sending, deleting or other irreversible steps. Money stays gated (standing rule: spending needs an
# order card). 'Ask before risky steps' in the app (ASK_RISKY) brings back the full gate for one task.
MONEY_RE = re.compile(r"(?i)\b(purchase|buy|pay for|pay \$|checkout|check out|place (?:an |the |my )?order|"
                      r"subscribe|donate|send money|transfer money|wire)\b")
NEEDS_RE = re.compile(r"(?i)\b(send|email|post|tweet|delete|remove|purchase|buy|pay|checkout|order|submit|"
                      r"password|sign in|log in|install)\b")

PLAN_PROMPT = """You plan one task on a Mac for a GUI agent. Reply with JSON only:
{{"app": "<exact macOS app name to use, or empty if no app is needed>",
  "new_window": <true if the task needs a new blank document or window>,
  "steps": [{{"do": "<one small instruction for the agent>", "why": "<one short plain sentence: why this step>"}}, ...],
  "done_when": "<short exact text that will be visible on screen only once the task is really done, or empty if you cannot name one>",
  "close_after": <true if the task says to close the window or document>}}
Rules: steps contain only the main actions (opening the app and closing/cleanup are handled outside the agent, so
never put them in steps). Keep text the user wants typed exactly as written. Keep every step the task lists, in order, at most 12.
Single-window apps such as Calculator, System Settings, Clock or Weather never get a new window (new_window false).
"why" is one short sentence for the user, not a plan dump. "done_when" must prove the outcome, not just that the app is open.
Task: {req}"""


def installed_apps():
    names = set()
    for d in APP_DIRS:
        try:
            names |= {p.stem for p in d.glob("*.app")}
        except OSError:
            pass
    return names


class Run:
    def __init__(self, d: Path, secret=""):
        self.d = d
        self.secret = secret
        self.steps = []
        self.ev = d / "evidence"
        self.ev.mkdir(exist_ok=True)

    def step(self, name, fn, extra=None):
        t = time.time()
        ok, info = False, ""
        try:
            ok, info = fn()
        except Exception as e:  # noqa: BLE001
            ok, info = False, f"{type(e).__name__}: {e}"
        rec = {"step": name, "ok": bool(ok), "seconds": round(time.time() - t, 2), "info": str(info)[:400],
               "at": time.strftime("%H:%M:%S")}
        rec.update(extra or {})
        if self.secret:  # t1628u: the typed secret never lands in STEPS.json, dwyw.log or the UI
            rec = json.loads(U_mask(json.dumps(rec), self.secret))
            scrub(self.d / "dwyw.log", self.secret)
        self.steps.append(rec)
        (self.d / "STEPS.json").write_text(json.dumps(self.steps, indent=1) + "\n", encoding="utf-8")
        with open(self.d / "dwyw.log", "a", encoding="utf-8") as fh:
            fh.write(f"[runner {rec['at']}] {name} ok={rec['ok']} {rec['seconds']}s {rec['info'][:200]}\n")
        return ok, info

    def shot(self, name):
        p = self.ev / f"{name}.png"
        r = subprocess.run(["/usr/sbin/screencapture", "-x", str(p)], capture_output=True, timeout=30)
        return (r.returncode == 0 and p.is_file() and p.stat().st_size > 0), str(p.name)


LIVE_FEED = Path.home() / "dwyw-ui" / "data" / "live-feed.jpg"


class LiveFeed:
    """t1626u: while this ticket holds the screen, write a small JPEG of the screen about every 1.5 s for the DWYW
    Live screen panel (the UI service itself has no Screen Recording permission). Local file only; stops with the run."""

    def __init__(self, path=LIVE_FEED, every=1.5):
        import threading
        self.path, self.every, self.stop_ev = Path(path), every, threading.Event()
        self.t = threading.Thread(target=self.loop, daemon=True)

    def loop(self):
        tmp = self.path.with_name("live-feed.tmp.jpg")
        while not self.stop_ev.is_set():
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                r = subprocess.run(["/usr/sbin/screencapture", "-x", "-t", "jpg", str(tmp)], capture_output=True, timeout=10)
                if r.returncode == 0 and tmp.is_file():
                    subprocess.run(["/usr/bin/sips", "-s", "formatOptions", "60", "-Z", "1100", str(tmp)],
                                   capture_output=True, timeout=10)
                    tmp.replace(self.path)
            except Exception:  # noqa: BLE001
                pass
            self.stop_ev.wait(self.every)

    def __enter__(self):
        if self.path.parent.parent.is_dir():
            self.t.start()
        return self

    def __exit__(self, *a):
        self.stop_ev.set()


def U_mask(text, secret):
    return text.replace(secret, "\u2022" * 8) if secret and text else text


def scrub(path, secret):
    try:
        t = Path(path).read_text(encoding="utf-8", errors="replace")
        if secret and secret in t:
            Path(path).write_text(U_mask(t, secret), encoding="utf-8")
    except OSError:
        pass


def secret_of(req, d=None):
    """The typed secret: the ticket's chmod 600 SECRET file (t1629u), else one written inline in the request."""
    if d is not None and (Path(d) / "SECRET").is_file():
        return (Path(d) / "SECRET").read_text(encoding="utf-8").strip()
    sys.path.insert(0, str(TOOLS))
    import dwyw_ui
    return dwyw_ui.secret_text(req)


def with_secret(step, secret):
    """Put the secret into the instruction only in memory, right before dwyw types it."""
    if not secret:
        return step
    if "[redacted]" in step:
        return step.replace("[redacted]", secret)
    if re.search(r"(?i)password|passcode|pin\b", step) and re.search(r"(?i)\b(type|enter|fill)", step):
        return step.rstrip(".") + f". The exact text to type is: {secret}"
    return step


def warm_model(model):
    """t1631u: load the local model into memory as its own timed step, so the app can say 'Loading the model'."""
    import urllib.request
    root = L.LOCAL_BASE_URL.rsplit("/v1", 1)[0]
    try:
        with urllib.request.urlopen(root + "/api/ps", timeout=5) as r:
            if model in r.read().decode("utf-8", "replace"):
                return True, "already loaded"
    except Exception:  # noqa: BLE001
        pass
    t = time.time()
    L.chat_json('Reply with this JSON only: {"ok": true}', model=model)  # the same loopback path the planner uses
    return True, f"loaded in {time.time() - t:.0f}s"


def sh(args, timeout, env=None, log=None):
    r = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env)
    out = (r.stdout or "") + (r.stderr or "")
    if log:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(out if out.endswith("\n") else out + "\n")
    return r.returncode, out


def plan(req, apps, model=L.LOCAL_MODEL):
    p = L.chat_json(PLAN_PROMPT.format(req=req), model=model)
    app = str(p.get("app") or "").strip()
    if app and app not in apps:
        low = {a.lower(): a for a in apps}
        app = low.get(app.lower(), "")
        if not app:
            raise ValueError(f"planned app {p.get('app')!r} is not installed")
    steps, whys = [], []
    for s in (p.get("steps") or []):
        do, why = (s.get("do") or s.get("step") or "", s.get("why") or "") if isinstance(s, dict) else (s, "")
        if str(do).strip():
            steps.append(str(do).strip()); whys.append(short_why(why))
    steps, whys = steps[:MAX_STEPS], whys[:MAX_STEPS]
    if not steps:  # t1630u: keep the planned steps (and their whys) for app-less tasks too; was 'or not app'
        steps, whys = [req], [""]
    done = str(p.get("done_when") or "").strip()
    if len(done) < 2 or (app and L.ocr_norm(done) in (L.ocr_norm(app), L.ocr_norm(app + ".app"))):
        done = ""  # t1624u: "Cursor" on screen does not prove "finish xcode" happened
    # t1597: the planner guessed new_window for Calculator (T-...513857), which has no "new window", so focus
    # failed and nothing ran. Single-window apps are always focused as they are.
    new_window = bool(p.get("new_window")) and app not in SINGLE_WINDOW_APPS
    return {"app": app, "new_window": new_window, "steps": steps, "why": whys, "done_when": done,
            "answer": bool(QUESTION_RE.search(req)), "close_after": bool(p.get("close_after")) and new_window}


QUESTION_RE = re.compile(r"(?i)^\s*(?:please\s+)?(?:tell me|what|which|how many|how much|is there|are there|"
                         r"do i have|list|describe|read|look at|check whether|check if)\b")


def short_why(text):
    """t1624u: the planner's one-sentence reason, cleaned for the UI. Never raw JSON, at most 160 chars."""
    t = " ".join(str(text or "").replace("\u2014", ", ").replace("\u2013", "-").split())
    if t[:1] in "{[":
        return ""
    return t if len(t) <= 160 else t[:157].rsplit(" ", 1)[0] + "..."


def screen_has(want, ocr_text):
    """OCR match that also folds digit grouping, so '12345678' matches Calculator's '12,345,678'."""
    if L.ocr_find(want, ocr_text):
        return L.ocr_find(want, ocr_text)
    dw = re.sub(r"\D", "", want)
    if dw and dw == re.sub(r"[\s,.']", "", want):
        for line in ocr_text.splitlines():
            if re.fullmatch(r"[\d\s,.']+", line.strip() or "x") and re.sub(r"\D", "", line) == dw:
                return line.strip()
    return ""


def outcome_check(want, plan_):
    """t1624u: which check proves the stated outcome. SUCCESS needs one; otherwise the result is 'could not verify'."""
    if want:
        return "typed", want
    if plan_.get("done_when"):
        return "screen", plan_["done_when"]
    if plan_.get("answer"):
        return "answer", ""
    return "", ""


def act_instruction(app, step, want=""):
    if want and want.lower() in step.lower():
        step = f"Type exactly this text and nothing else, then stop: {want}"
    pre = (f"{app} is already open and frontmost with a visible window. " if app else "")
    return (pre + step.rstrip(".") + ". Do not use Spotlight, the Dock or cmd+tab. "
            "To enter digits, letters or symbols use type_text, never click; use key_press only for named keys "
            "such as return, escape, tab, arrows or combos (t1597: a click meant for Calculator landed outside its "
            "window, and Calculator dropped key_press digits while type_text digits landed). "
            "Do not close, quit or save anything. When the step is done, reply with one short sentence.")


RAN_RE = re.compile(r"(?m)^\s+(?:reversible|allowlisted|confirmed), (?:ran|failed)\s*$")
TRANSIENT_RE = re.compile(r"Model request failed \(5\d\d\)")


def retry_safe(out):
    """t1597: retry an act once only for a local server 5xx (Ollama's tool-call XML parser) when NO tool ran in
    that attempt, so a retry can never repeat an action on screen."""
    return bool(TRANSIENT_RE.search(out or "")) and not RAN_RE.search(out or "")


def write_result(d, status, summary, model_label, verified, secret=None):
    lines = [f"STATUS: {status}", "", "## Summary", summary, "", f"Model: {model_label}", "",
             "## How we verified"] + [f"- {v}" for v in verified]
    text = "\n".join(lines) + "\n"
    text = text.replace("\u2014", ", ").replace("\u2013", "-")
    if secret is None:
        try:
            secret = secret_of((Path(d) / "REQUEST.txt").read_text(encoding="utf-8"), d)
        except OSError:
            secret = ""
    text = U_mask(text, secret)
    scrub(Path(d) / "dwyw.log", secret)
    (d / "RESULT.md").write_text(text, encoding="utf-8")


def main(argv=None):
    t0 = time.time()
    try:
        with LiveFeed():
            return _main(argv)
    finally:
        scrub_run(argv, t0)


def scrub_run(argv, t0):
    """t1628u: mask a typed secret everywhere this run wrote it (ticket text files, the OCR text, and the dwyw
    sessions/audit lines written during the run). REQUEST.txt and TICKET.md keep Rodney's own request."""
    try:
        a = argparse.ArgumentParser(); a.add_argument("--dir"); a.add_argument("--model")
        d = Path(a.parse_known_args(argv)[0].dir or "").resolve()
        secret = secret_of((d / "REQUEST.txt").read_text(encoding="utf-8"), d)
    except Exception:  # noqa: BLE001
        return
    try:
        (d / "SECRET").unlink()  # t1629u: the secret file never outlives the run
    except OSError:
        pass
    if not secret:
        return
    keep = {"REQUEST.txt", "TICKET.md"}
    files = [f for f in d.rglob("*") if f.is_file() and f.name not in keep
             and f.suffix in (".txt", ".log", ".json", ".jsonl", ".md", "")]
    dw = Path.home() / ".dwyw"
    files += [f for f in (dw / "sessions").rglob("*") if f.is_file() and f.stat().st_mtime >= t0 - 5] if (dw / "sessions").is_dir() else []
    files += [dw / "audit.jsonl"]
    for f in files:
        try:
            if f.stat().st_size < 50_000_000:
                scrub(f, secret)
        except OSError:
            pass


def _main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--model", default=L.LOCAL_MODEL)
    a = ap.parse_args(argv)
    d = Path(a.dir).resolve()
    model, label = a.model, L.local_label(a.model)
    (d / "MODEL_USED").write_text(f"{label} | provider={L.LOCAL_PROVIDER} | url={L.LOCAL_BASE_URL}\n", encoding="utf-8")
    req = (d / "REQUEST.txt").read_text(encoding="utf-8").strip()
    want = (d / "EXPECT_TEXT").read_text(encoding="utf-8").strip() if (d / "EXPECT_TEXT").is_file() else ""
    secret = secret_of(req, d)
    run = Run(d, secret)
    env = L.local_env()
    log = d / "dwyw.log"
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(f"[runner] engine local model={label} url={L.LOCAL_BASE_URL}\n")

    def server():
        if L.server_up():
            return True, "already up"
        subprocess.run(["/bin/launchctl", "kickstart", f"gui/{__import__('os').getuid()}/{L.LOCAL_SERVICE}"],
                       capture_output=True, timeout=20)
        for _ in range(20):
            time.sleep(1)
            if L.server_up():
                return True, "started"
        return False, "local model server not reachable on 127.0.0.1:11434"

    ok, info = run.step("server", server)
    if not ok:
        write_result(d, "BLOCKED", f"The local model server was not running, so nothing was done ({info}). "
                     "No hosted model was tried.", label, ["STEPS.json", "dwyw.log"])
        return 3
    run.step("load", lambda: warm_model(model))
    gate = NEEDS_RE if (d / "ASK_RISKY").exists() else MONEY_RE
    if gate.search(req) and not (d / "APPROVED_STEP").exists():
        m = gate.search(req)
        (d / "NEEDS_RODNEY.md").write_text(
            f"NEEDS: Approve the '{m.group(1)}' step in this request before the local agent runs it.\n"
            "Category: other\nWhy: the local runner does not run possibly irreversible steps on its own.\n",
            encoding="utf-8")
        write_result(d, "BLOCKED", f"This request includes a step ({m.group(1)}) that needs your approval first.",
                     label, ["NEEDS_RODNEY.md"])
        return 3
    pl = {}

    def do_plan():
        nonlocal pl
        pl = plan(req, installed_apps(), model=model)
        (d / "PLAN.json").write_text(U_mask(json.dumps(pl, indent=1), secret) + "\n", encoding="utf-8")
        return True, U_mask(json.dumps(pl), secret)

    ok, info = run.step("plan", do_plan)
    if not ok:
        write_result(d, "FAILED", f"The local model could not plan this request: {info}", label, ["STEPS.json"])
        return 1
    ok, info = run.step("before", lambda: run.shot("before"))
    app = pl["app"]
    opened = False
    if app:
        def focus():
            args = ["/usr/bin/python3", str(FOCUS), app, "--dir", str(d)] + (["--new-window"] if pl["new_window"] else [])
            for _ in range(2):
                rc, out = sh(args, 60, log=log)
                if rc == 0 and "FRONTMOST_OK" in out:
                    return True, out.strip().splitlines()[-1]
            return False, out.strip()[-300:]
        ok, info = run.step("focus", focus)
        if not ok:
            write_result(d, "BLOCKED", f"Could not bring {app} to the front with a usable window, so the local "
                         f"agent sent no input. {info[:200]}", label, ["evidence/before.png", "STEPS.json"])
            return 3
        opened = bool(pl["new_window"])
    answers = []
    for i, s in enumerate(pl["steps"], 1):
        def act(s=s):
            rc, out = sh(L.dwyw_args(d, act_instruction(app, with_secret(s, secret), want), max_turns=8, model=model), 600, env=env, log=log)
            if rc != 0 and retry_safe(out):
                with open(log, "a", encoding="utf-8") as fh:
                    fh.write(f"[runner {time.strftime('%H:%M:%S')}] retry once: local model server error, no action had run\n")
                rc, out = sh(L.dwyw_args(d, act_instruction(app, with_secret(s, secret), want), max_turns=8, model=model), 600, env=env, log=log)
            tail = [l for l in out.strip().splitlines() if l.strip()]
            final = tail[-1] if tail else ""
            if "model ollama" not in out:
                return False, "dwyw did not report the local provider"
            if rc != 0 or "Stopped with no final answer" in out or "Model request failed" in out:
                return False, f"rc={rc} {final}"
            answers.append(final)
            return True, final
        why = (pl.get("why") or [""] * i)[i - 1] if i <= len(pl.get("why") or []) else ""
        ok, info = run.step(f"act-{i}", act, extra={"do": s, "why": why})
        if not ok:
            break
    acted = ok
    run.step("after", lambda: run.shot("after"))
    seen = True
    kind, target = outcome_check(want, pl)
    if kind == "screen":
        (d / "EXPECT_DONE").write_text(target + "\n", encoding="utf-8")
    if kind in ("typed", "screen"):
        def ocr():
            rc, out = sh([str(OCR), str(run.ev / "after.png")], 60)
            (d / "ocr-after.txt").write_text(out, encoding="utf-8")
            hit = screen_has(target, out)
            return bool(hit), (hit or f"'{target}' not found")
        seen, ocr_info = run.step("ocr", ocr)
    elif kind == "answer":
        seen = bool(answers and answers[-1].strip())
    if app and opened:
        run.step("close", lambda: (lambda r: (r[0] == 0 and "CLOSED_OK" in r[1], r[1].strip()[-200:]))(
            sh(["/usr/bin/python3", str(FOCUS), app, "--close-unsaved", "--dir", str(d)], 60, log=log)))
    run.step("cleanup", lambda: run.shot("cleanup"))
    timing = ", ".join(f"{r['step']} {r['seconds']}s" for r in run.steps)
    closed = all(r["ok"] for r in run.steps if r["step"] == "close")
    if acted and closed and not kind:
        # t1624u (T-...514136): "tell grokbot to finish xcode" opened Cursor and was marked SUCCESS. With no check
        # that proves the outcome, report it as not verified instead of done.
        (d / "UNVERIFIED").write_text("no outcome check\n", encoding="utf-8")
        write_result(d, "BLOCKED", "Could not verify: the steps ran on the local model, but nothing on screen proves "
                     f"the request was done, so it is not marked done. Check it yourself. Steps: {timing}.",
                     label, ["evidence/before.png", "evidence/after.png", "STEPS.json", "PLAN.json", "dwyw.log"])
        return 3
    if acted and seen and closed:
        msg = (f"Done on the local model. " + (f"OCR found '{want}' on screen after typing. " if want else "")
               + (f"OCR found '{target}' on screen, which shows the outcome. " if kind == "screen" else "")
               + ("Answered from the screen. " if kind == "answer" else "")
               + ("Closed the window without saving. " if opened else "") + f"Steps: {timing}.")
        write_result(d, "SUCCESS", msg, label, ["evidence/before.png", "evidence/after.png", "evidence/cleanup.png",
                                               "ocr-after.txt" if want else "dwyw.log", "STEPS.json", "PLAN.json"])
        return 0
    why = ("the local agent step failed" if not acted else
           f"OCR did not find '{target}' after the steps" if not seen and kind != "answer" else
           "no answer came back" if not seen else "the window did not close")
    write_result(d, "FAILED", f"The local model did not finish this: {why}. No hosted model was tried. Steps: {timing}.",
                 label, ["evidence/before.png", "evidence/after.png", "STEPS.json", "dwyw.log"])
    return 1


if __name__ == "__main__":
    sys.exit(main())
