#!/usr/bin/env python3
"""Do What You Want app (t1581u): stage real DWYW screen-lane tickets and read their real state.

This is not an agent or an orchestrator. It only:
  * writes a normal ticket folder (TASK.md, APPROVED, LANE=screen, VERIFY.sh, ...) into a staging dir,
    runs tools/stage_lint.py on it, and moves it into ready/ where dispatch_pass.py and screen.sh run it;
  * reads ticket state from the folder location, screen.lock, tickets/, RESULT.md and VERIFIED.md;
  * writes control files that the existing lane honours: HOLD (dispatch and screen.sh skip it),
    CONTROL_PAUSE / CONTROL_STOP (tools/run_with_timeout.py stops the running screen job),
    and a yield marker so dispatch parks a waiting ticket instead of failing it.
It never approves an irreversible step by itself: approve_followup() runs only on Rodney's click
and refuses spending.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dwyw_local  # noqa: E402

HOME = Path(os.environ.get("DWYW_UI_HOME") or Path.home())
QUEUE = Path(os.environ.get("AGENT_QUEUE") or (HOME / "agent-queue"))
STAGING_NAME = "staging-dwyw-ui"
BOARD_ID = "1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90"
BOARD_HEADER = ["ID", "Linear ID", "Title", "Description / acceptance criteria", "Product/Area",
                "Status", "Agent", "Sent to agent", "Done at", "Turnaround"]
SEARCH_DIRS = ("", "agent-queue/ready", "agent-queue/held", "agent-queue/parked", "agent-queue/superseded",
               "agent-queue/cancelled", "agent-queue/canceled", "agent-queue/completed", "agent-queue/failed")
SPEND_RE = re.compile(r"(?i)\b(purchase|buy|pay|payment|checkout|order|subscribe|spend|charge|credit card|invoice)\b|\$\s?\d")
NEEDS_CATEGORIES = ("send", "post", "delete", "purchase", "submit", "security", "personal-info", "other")


def et_now():
    return dt.datetime.now().astimezone()


def et_text(t=None):
    t = t or et_now()
    return t.strftime("%Y-%m-%d %H:%M")


def slugify(text, n=36):
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    s = s[:n].rstrip("-")
    return s or "task"


def clean_request(text):
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    text = text.replace("\u2014", ", ").replace("\u2013", "-")
    return text[:4000]


def allocate_id(queue=None):
    q = Path(queue or QUEUE)
    sys.path.insert(0, str(q / "tools"))
    import task_ids  # noqa: E402
    return f"T-{task_ids.allocate_task_ids(1, queue=q, holder='dwyw-ui')[0]}"


TASK_TEMPLATE = """# {tid} Do What You Want: {title}

Board row: {tid} on the Agent Task Board (Sheet {board}, tab Tasks).
Requires: screen
Source: Rodney typed this into the Do What You Want app (t1581u) at {when} ET. It is his own instruction.
Ticket kind: dwyw-ui

## Rodney's request (verbatim)
{quoted}
{context}
## How to do it
Engine: {engine}. By default screen.sh runs this ticket with tools/dwyw_local_runner.py on the local model (no hosted call); the steps below apply when Rodney opted into a hosted model for this task.\nYou were launched through ~/agent-queue/screen.sh and hold the single screen lock. Do the request with Do What You Want: the dwyw CLI at /opt/homebrew/bin/dwyw (repo ~/agent-queue/projects/do-what-you-want). dwyw does the clicking, typing, key presses and screenshots. Do not drive the GUI with other tools; plain `screencapture -x` for evidence is fine.
1. `mkdir -p evidence && screencapture -x evidence/before.png`
2. Before DWYW types into or clicks in any app, bring that app forward deterministically. Never send AppleScript straight to an app (tell application TextEdit or Finder): that raises a macOS Automation permission prompt and hangs; only System Events is allowed. Never hunt for apps with Spotlight (cmd+space) and never click the Dock (on Nov 27 a Dock mis-click launched the App Store over TextEdit). Run `python3 ~/agent-queue/tools/dwyw_focus_app.py "<App name>" --dir "$PWD"` (add `--new-window` when the request needs a new blank document or window). It opens and activates the app, moves windows that are parked off-screen back onto the main display, and checks the frontmost app through System Events. Continue only if it prints FRONTMOST_OK, and tell dwyw that the app is already frontmost with a visible window so it does not relaunch it. If it prints FRONTMOST_FAIL, run it once more, then record the reason. Pass that rule on to dwyw in every instruction: "the app is already open and frontmost; do not use Spotlight, the Dock or cmd+tab". While the task runs, the screen runner watches the frontmost app; if focus moves away it freezes input, brings the app back and resumes, or stops the job (see FOCUS_GUARD.log).
3. Give dwyw one small instruction per call and only the main action, never the cleanup. For a typing request: `dwyw --workspace "$PWD" --max-turns 8 "TextEdit is already frontmost with a blank document. Type exactly: <text>. Do not press any other key, do not close or save anything." >> dwyw.log 2>&1`. Do not run desktop_guard or other screen checks yourself; the runner does that. For other requests, run dwyw from this folder, for example `dwyw --workspace "$PWD" --max-turns 30 "<clear instruction>" >> dwyw.log 2>&1`. Split the request into a few dwyw calls when that is more reliable. Keep dwyw.log in this folder, not in evidence/.
4. `screencapture -x evidence/after.png` right after the main action (before any cleanup), plus evidence/step-N.png for meaningful intermediate states.
5. Check the outcome yourself. When the request typed text, confirm it independently with OCR: `~/dwyw-ui/bin/ocr evidence/after.png > ocr-after.txt` (keep the OCR output outside evidence/) and quote the matching line in RESULT.md.
6. Leave the screen as you found it: close only windows you opened and never save scratch documents. For the window you opened, run `python3 ~/agent-queue/tools/dwyw_focus_app.py "<App name>" --close-unsaved --dir "$PWD"` (it presses cmd+w and the sheet's Delete or Don't Save button through System Events, then confirms the window is gone; expect CLOSED_OK). Never touch unrelated apps. Then `screencapture -x evidence/cleanup.png`.
7. Write RESULT.md as a file in this folder (printing it is not enough).

## Approvals and limits (never work around these)
- dwyw leaves irreversible steps unrun when there is no terminal. Do not bypass that, and do not do any of these yourself: sending a message or email, posting, deleting files, any purchase or spending, submitting a form, account, permission or security changes, sharing personal information. If the request needs one, stop before it and write NEEDS_RODNEY.md in this folder: first line `NEEDS: <one sentence naming the exact step>`, then `Category: <send|post|delete|purchase|submit|security|personal-info|other>` and `Why: <one sentence>`. Then finish with STATUS: BLOCKED.
- No spending. Do not open or use Rodney's everyday Chrome profile. Do not bypass macOS permissions; if one is missing, name it in RESULT.md and finish BLOCKED.
- If Rodney starts using the Mac, the runner stops your input and parks this ticket. That is not a failure.

## Result
RESULT.md first line exactly one of `STATUS: SUCCESS`, `STATUS: BLOCKED`, `STATUS: FAILED`. Then a `## Summary` section with one to four plain sentences for Rodney: what was done, what failed, what needs him. Then a `## How we verified` section listing the evidence files. Never claim SUCCESS without evidence/before.png and evidence/after.png that show the result. Plain ASCII only: no em or en dashes in RESULT.md or anything under evidence/.
"""

VERIFY_TEMPLATE = """#!/bin/bash
# DWYW app ticket verifier (t1581u). Prints why it fails.
cd "$(dirname "$0")" || exit 1
if [ ! -f RESULT.md ]; then echo "RESULT.md missing"; exit 1; fi
first="$(head -1 RESULT.md)"
case "$first" in
  "STATUS: SUCCESS"|"STATUS: BLOCKED"|"STATUS: FAILED") ;;
  *) echo "bad first line: $first"; exit 1 ;;
esac
if ! grep -q '^## How we verified' RESULT.md; then echo "no How we verified section"; exit 1; fi
if [ "$first" != "STATUS: SUCCESS" ]; then echo "NOT-COMPLETED $(echo "$first" | cut -d' ' -f2 | tr A-Z a-z)-reported"; exit 1; fi
n="$(ls evidence/*.png 2>/dev/null | wc -l | tr -d ' ')"
if [ "$n" -lt 2 ]; then echo "need at least 2 screenshots in evidence/, found $n"; exit 1; fi
for f in evidence/before.png evidence/after.png; do
  if [ ! -s "$f" ]; then echo "missing $f"; exit 1; fi
done
# Independent check (t1581u round 2): when the request typed text, OCR the screenshots here,
# not the agent's own claim. after.png must show the text; cleanup.png (if any) must not.
# t1624u: the outcome the planner named (EXPECT_DONE) must be on the after screenshot too; digit grouping folded.
if [ -s EXPECT_DONE ]; then
  done_txt="$(head -1 EXPECT_DONE)"
  "$HOME/dwyw-ui/bin/ocr" evidence/after.png > VERIFY_OCR_done.txt 2>/dev/null
  if ! /usr/bin/python3 -c 'import re,sys
w=sys.argv[1]; f=str.maketrans({"i":"l","|":"l","1":"l","!":"l","0":"o"})
n=lambda t:" ".join(t.lower().translate(f).split())
d=re.sub(r"\\D","",w); L=open(sys.argv[2],errors="replace").read().splitlines()
ok=any(n(w) in n(l) for l in L) or (d and d==re.sub(r"[\\s,.\\x27]","",w) and any(re.fullmatch(r"[\\d\\s,.\\x27]+",l.strip() or "x") and re.sub(r"\\D","",l)==d for l in L))
sys.exit(0 if ok else 1)' "$done_txt" VERIFY_OCR_done.txt; then echo "independent OCR did not find the outcome '$done_txt' in evidence/after.png"; exit 1; fi
fi
if [ -s EXPECT_TEXT ]; then
  want="$(head -1 EXPECT_TEXT)"
  OCR="$HOME/dwyw-ui/bin/ocr"
  if [ ! -x "$OCR" ]; then echo "ocr tool missing for independent check"; exit 1; fi
  "$OCR" evidence/after.png > VERIFY_OCR_after.txt 2>/dev/null
  # Confusable-tolerant match (t1593u): Vision OCR reads "UI" as "Ul"; fold I/l/1/| and O/0 before comparing.
  ocr_has() { /usr/bin/python3 -c 'import sys
f=str.maketrans({"i":"l","|":"l","1":"l","!":"l","0":"o"})
n=lambda t:" ".join(t.lower().translate(f).split())
import re
w=n(sys.argv[1]); L=open(sys.argv[2],errors="replace").read().splitlines()
# t1630u: digits fold their grouping, so typed 12345678 matches the display 12,345,678 (T-...514475)
d=sys.argv[1].strip() if re.fullmatch(r"\\d{3,}",sys.argv[1].strip()) else ""
ok=bool(w) and (any(w in n(l) for l in L) or bool(d and any(d in re.sub(r"[\\s,.\\x27]","",l) for l in L)))
sys.exit(0 if ok else 1)' "$1" "$2"; }
  if ! ocr_has "$want" VERIFY_OCR_after.txt; then echo "independent OCR did not find '$want' in evidence/after.png"; exit 1; fi
  if [ -s evidence/cleanup.png ]; then
    "$OCR" evidence/cleanup.png > VERIFY_OCR_cleanup.txt 2>/dev/null
    if ocr_has "$want" VERIFY_OCR_cleanup.txt; then echo "text still visible after cleanup: window not closed"; exit 1; fi
  fi
  echo "PASS dwyw-ui ticket: SUCCESS with $n screenshots; OCR found '$want' in after.png and not in cleanup.png"
  exit 0
fi
echo "PASS dwyw-ui ticket: SUCCESS with $n screenshots"
"""


SECRET_RE = re.compile(r"(?i)\b(?:type|enter|put|paste|fill in)\s+[\"']?(?P<s>[^\s\"']{1,128})[\"']?\s+(?:in|into|in to|as)\s+"
                       r"(?:the\s+|my\s+)?(?:[\w-]+\s+){0,4}?(?:password|passcode|passphrase|pin|secret|security code)\b")


def secret_text(req):
    """t1628u: the literal secret a request asks to type into a password-like field, or ''. Never OCR-checked or logged."""
    m = SECRET_RE.search(req or "")
    return m.group("s") if m else ""


REDACTED = "[redacted]"


def split_secret(text):
    """t1629u: (text with the secret replaced by [redacted], secret). The secret is kept only in the ticket's
    chmod 600 SECRET file, never in REQUEST.txt, TASK.md, the board or the app's thread list."""
    s = secret_text(text)
    return (text.replace(s, REDACTED), s) if s else (text, "")


def mask_secret(text, secret):
    return text.replace(secret, "\u2022" * 8) if secret and text else text


def expected_text(req):
    """The literal text a request asks to type ('type X, then ...'), for the independent OCR check."""
    m = re.search(r"\btype\s+[\"']([^\"']{2,80})[\"']", req, re.I) or \
        re.search(r"\btype\s+(.{2,80}?)(?:,|\s+then\b|\s+and\s+(?:then\s+)?(?:close|save|quit)\b|\.\s|\.?$)", req, re.I)
    if not m:
        return ""
    # t1597: 'type 1, then type 2' used to give '1,'. Trailing punctuation is never part of the text.
    t = m.group(1).strip().rstrip(",;:.").strip()
    return t if len(t) >= 2 else ""


def build_ticket(text, staging, tid, when=None, context="", followup_of="", hosted=False, ask_risky=False, secret=""):
    """Write a complete ticket folder under staging and return its path. Pure file writes."""
    when = when or et_now()
    req = clean_request(text)
    if not req:
        raise ValueError("empty request")
    title = re.sub(r"\s+", " ", req)[:80]
    folder = Path(staging) / f"{tid}-dwyw-ui-{slugify(req)}"
    folder.mkdir(parents=True, exist_ok=False)
    quoted = "\n".join("> " + line for line in req.splitlines())
    engine_label = (f"{dwyw_local.HOSTED_MODEL} (hosted, Rodney opted in for this task)" if hosted
                    else dwyw_local.local_label())
    ctx = ""
    if context:
        ctx = "\n## Earlier in this conversation (for context only)\n" + context.strip() + "\n"
    (folder / "TASK.md").write_text(TASK_TEMPLATE.format(
        tid=tid, title=title, board=BOARD_ID, when=et_text(when), quoted=quoted, context=ctx, engine=engine_label), encoding="utf-8")
    (folder / "APPROVED").write_text(
        f"Approved by: Example Owner (typed in the Do What You Want app, token-authenticated, t1581u{'; follow-up of ' + followup_of if followup_of else ''})\n"
        f"Approved at: {et_text(when)}\n"
        f"Board row: {tid}\n", encoding="utf-8")
    model = dwyw_local.HOSTED_MODEL if hosted else dwyw_local.LOCAL_MODEL
    if hosted:
        (folder / dwyw_local.HOSTED_OPT_IN).write_text(
            f"Rodney ticked 'use hosted model' for this one task in the Do What You Want app at {et_text(when)} ET.\n",
            encoding="utf-8")
    (folder / "ENGINE").write_text(("hosted" if hosted else "local") + "\n", encoding="utf-8")
    for name, value in (("LANE", "screen"), ("MODEL", model), ("EFFORT", "medium"), ("TIMEOUT_MIN", "25"),
                        ("ESTIMATE_MIN", "10"), ("VALUE", "A"), ("REQUIRES_SCREEN", "dwyw-ui"),
                        ("NO_RETRY", "DWYW app tickets do not auto-retry; Rodney retries from the app."),
                        ("DWYW_UI", "1")):
        (folder / name).write_text(value + "\n" if name not in ("LANE",) else value, encoding="utf-8")
    (folder / "PROVENANCE").write_text(
        "origin=mini\nscript=dwyw-ui\nsource=Rodney typed this request into the Do What You Want app (t1581u).\n"
        f"stamped={when.isoformat(timespec='seconds')}\n" + (f"followup_of={followup_of}\n" if followup_of else ""),
        encoding="utf-8")
    (folder / "REQUEST.txt").write_text(req + "\n", encoding="utf-8")
    if secret:
        sf = folder / "SECRET"
        fd = os.open(str(sf), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(secret)
        os.chmod(sf, 0o600)
    want = "" if (secret or REDACTED in req or secret_text(req)) else expected_text(req)
    if ask_risky:
        (folder / "ASK_RISKY").write_text("Rodney turned on 'Ask before risky steps' for this task.\n", encoding="utf-8")
    if want:
        (folder / "EXPECT_TEXT").write_text(want + "\n", encoding="utf-8")
    v = folder / "VERIFY.sh"
    v.write_text(VERIFY_TEMPLATE, encoding="utf-8")
    v.chmod(0o755)
    (folder / ".metadata_never_index").write_text("", encoding="utf-8")
    return folder


def lint(folder, queue=None):
    q = Path(queue or QUEUE)
    r = subprocess.run(["/usr/bin/python3", str(q / "tools" / "stage_lint.py"), str(folder), "--root", str(q)],
                       capture_output=True, text=True, timeout=60, cwd=str(q / "tools"))
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def board_row(folder, queue=None, when=None):
    q = Path(queue or QUEUE)
    when = when or et_now()
    tid = re.match(r"^T-\d+", folder.name).group()
    req = (folder / "REQUEST.txt").read_text(encoding="utf-8").strip()
    title = "Do What You Want app: " + re.sub(r"\s+", " ", req)[:90]
    row = [tid, "", title, f"See TASK.md in ready/{folder.name}", "Do What You Want", "Ready",
           ("Codex screen lane (dwyw, hosted opt-in)" if (folder / dwyw_local.HOSTED_OPT_IN).exists()
            else f"Local model screen lane (dwyw, {dwyw_local.local_label()})"), when.strftime("%Y-%m-%d %H:%M ET"), "", ""]
    out = q / "next-queue" / f"pending-board-rows-{when.strftime('%Y%m%d-%H%M%S')}-dwyw-ui-{tid}.tsv"
    out.parent.mkdir(parents=True, exist_ok=True)
    clean = [str(x).replace("\t", " ").replace("\n", " ") for x in row]
    out.write_text("\t".join(BOARD_HEADER) + "\n" + "\t".join(clean) + "\n", encoding="utf-8")
    return out


def stage(text, queue=None, context="", followup_of="", tid=None, hosted=False, ask_risky=False, secret=""):
    """Stage one real ticket. Returns dict(ok, tid, folder, lint). Moves into ready/ only if lint passes."""
    q = Path(queue or QUEUE)
    staging = q / STAGING_NAME
    staging.mkdir(parents=True, exist_ok=True)
    tid = tid or allocate_id(q)
    when = et_now()
    folder = build_ticket(text, staging, tid, when=when, context=context, followup_of=followup_of, hosted=hosted,
                          ask_risky=ask_risky, secret=secret)
    ok, out = lint(folder, q)
    if not ok:
        return {"ok": False, "tid": tid, "folder": str(folder), "lint": out}
    dest = q / "ready" / folder.name
    if dest.exists():
        return {"ok": False, "tid": tid, "folder": str(folder), "lint": "ready/ already has " + folder.name}
    os.rename(folder, dest)
    try:
        board_row(dest, q, when)
    except OSError:
        pass
    return {"ok": True, "tid": tid, "folder": str(dest), "lint": out}


# ---------------------------------------------------------------- state

def locate(folder_name, home=None):
    h = Path(home or HOME)
    for sub in SEARCH_DIRS:
        p = (h / sub / folder_name) if sub else (h / folder_name)
        if p.is_dir() and not p.is_symlink():
            return p
    return None


def _read(p, limit=200000):
    try:
        return Path(p).read_text(encoding="utf-8", errors="replace")[:limit]
    except OSError:
        return ""


def _pid_alive(pid):
    try:
        os.kill(int(str(pid).strip()), 0)
        return True
    except PermissionError:
        return True
    except (ValueError, OSError):
        return False


def screen_holder(queue=None):
    q = Path(queue or QUEUE)
    lock = q / "screen.lock"
    task = _read(lock / "task").strip()
    pid = _read(lock / "pid").strip()
    if task and pid and _pid_alive(pid):
        return task
    return ""


def waiting_tickets(queue=None):
    """Live FIFO tickets in order: list of task dirs."""
    q = Path(queue or QUEUE)
    out = []
    try:
        names = sorted(n for n in os.listdir(q / "tickets") if not n.startswith("."))
    except OSError:
        return out
    for n in names:
        pid = n.rsplit("-", 1)[-1]
        if _pid_alive(pid):
            d = _read(q / "tickets" / n).strip()
            # t1597: a stopped ticket is not waiting for the screen, even while its old screen.sh is exiting.
            if d and any((Path(d) / m).exists() for m in ("STOPPED.md", "CONTROL_STOP", "CONTROL_STOP.done")):
                continue
            out.append(d)
    return out


def result_info(folder):
    text = _read(Path(folder) / "RESULT.md")
    first = text.splitlines()[0].strip() if text.strip() else ""
    status = first.removeprefix("STATUS: ").strip() if first.startswith("STATUS:") else ""
    summary = ""
    m = re.search(r"(?ms)^## Summary\s*\n(.*?)(?=^## |\Z)", text)
    if m:
        summary = m.group(1).strip()
    elif text:
        body = "\n".join(text.splitlines()[1:]).strip()
        summary = body.split("\n## ")[0].strip()[:800]
    return status, summary, text


def needs_info(folder):
    text = _read(Path(folder) / "NEEDS_RODNEY.md").strip()
    if not text:
        return None
    need = re.search(r"(?mi)^NEEDS:\s*(.+)$", text)
    cat = re.search(r"(?mi)^Category:\s*([\w-]+)", text)
    why = re.search(r"(?mi)^Why:\s*(.+)$", text)
    category = (cat.group(1).lower() if cat else "other")
    step = need.group(1).strip() if need else text.splitlines()[0][:300]
    spending = category == "purchase" or bool(SPEND_RE.search(step))
    return {"step": step, "category": category, "why": why.group(1).strip() if why else "",
            "spending": spending, "decided": _read(Path(folder) / "UI_DECISION.md").strip()}


def plan_steps(path):
    """t1624u: planned steps with the planner's one-sentence why and their real outcome from STEPS.json."""
    try:
        pl = json.loads(_read(Path(path) / "PLAN.json") or "{}")
    except ValueError:
        return []
    try:
        ran = {r.get("step"): r for r in json.loads(_read(Path(path) / "STEPS.json") or "[]")}
    except ValueError:
        ran = {}
    whys = pl.get("why") or []
    out = []
    for i, do in enumerate(pl.get("steps") or [], 1):
        r = ran.get(f"act-{i}") or {}
        why = str(r.get("why") or (whys[i - 1] if i <= len(whys) else "") or "")
        out.append({"n": i, "do": str(do)[:200], "why": why[:160] if why[:1] not in "{[" else "",
                    "ok": r.get("ok"), "at": r.get("at", "")})
    return out


COS_RE = re.compile(r"(?i)^\s*(?:please\s+)?(?:(?:tell|ask|message|have|get|let)\s+)?@?"
                    r"(?:grok\s?bot|chief\s+of\s+staff)\b[\s,:;-]*(?:to\s+)?(?P<msg>.*)$", re.S)


def addressed_to_cos(text):
    """t1624u: 'tell grokbot to finish xcode' is a message for Chief of Staff, not a screen task. Returns the
    message to pass on, or None. Only a request that starts by addressing Chief of Staff counts."""
    m = COS_RE.match(text or "")
    if not m:
        return None
    msg = m.group("msg").strip()
    return msg or text.strip()


def task_state(folder_name, queue=None, home=None):
    """Real state for one ticket folder name. Never invents progress."""
    q = Path(queue or QUEUE)
    path = locate(folder_name, home=home or q.parent)
    st = {"folder": folder_name, "path": str(path) if path else "", "state": "missing", "detail": "",
          "status": "", "verdict": "", "summary": "", "needs": None, "paused": False, "where": "", "model": ""}
    if not path:
        st["detail"] = "Ticket folder not found."
        return st
    st["where"] = "home" if path.parent == q.parent else path.parent.name
    used = _read(path / "MODEL_USED").strip().split(" | ")[0]
    if used:
        st["model"] = used
    elif (path / "ENGINE").is_file():
        st["model"] = dwyw_local.engine_for(path)["label"]
    else:  # tickets staged before t1593u ran on Codex
        st["model"] = (_read(path / "MODEL").strip() or "gpt-6-luna") + " (hosted, before local default)"
    status, summary, _ = result_info(path)
    st["status"], st["summary"] = status, summary
    verified = _read(path / "VERIFIED.md")
    if verified:
        st["verdict"] = verified.splitlines()[0].removeprefix("VERDICT: ").strip()
    st["needs"] = needs_info(path)
    st["plan"] = plan_steps(path)
    holder = screen_holder(q)
    fifo = waiting_tickets(q)
    hold = (path / "HOLD").exists()
    st["paused"] = hold and not (path / "STOPPED.md").exists()
    if (path / "STOPPED.md").exists():
        st["state"], st["detail"] = "stopped", _read(path / "STOPPED.md").strip().splitlines()[0][:200]
        if holder == str(path):
            st["detail"] += " Stopping the running job now."
        return st
    if holder == str(path) and status and not (path / "CONTROL_STOP").exists():
        # t1596u: the run wrote RESULT.md; show it now while the lane cleans up and the dispatcher verifies.
        st["state"] = "verifying"
        st["detail"] = "Finished. Cleaning up the screen and verifying the result."
        return st
    if holder == str(path):
        st["state"], st["detail"] = "running", "Running on the Mini screen lane."
        if (path / "CONTROL_PAUSE").exists():
            st["detail"] = "Pausing: the runner is stopping input."
        return st
    if verified or (status and status != "SUCCESS"):
        if st["needs"] and not st["needs"]["decided"]:
            st["state"] = "needs_you"
        elif status == "SUCCESS" and st["verdict"] == "PASS":
            st["state"] = "completed"
        elif status == "SUCCESS" and not verified:
            st["state"] = "verifying"
        elif status == "BLOCKED" and (path / "UNVERIFIED").exists():
            st["state"] = "unverified"
            st["detail"] = "Could not verify: nothing on screen proves it was done, so it is not marked done."
        elif status == "BLOCKED":
            st["state"] = "blocked"
        elif status in ("FAILED", "") and verified:
            st["state"] = "failed"
        elif status == "SUCCESS":
            st["state"] = "failed"
            st["detail"] = "The run reported SUCCESS but verification failed: " + verified.split("\n\n", 1)[-1].strip()[:300]
        else:
            st["state"] = "failed" if status == "FAILED" else "verifying"
        if verified and not st["detail"]:
            st["detail"] = "Verified by the dispatcher: " + (st["verdict"] or "?")
        return st
    if hold:
        st["state"], st["detail"] = "paused", "Paused by you. It will not start until you resume."
        return st
    if str(path) in fifo:
        ahead = fifo.index(str(path))
        st["state"] = "waiting_screen"
        st["detail"] = "Waiting for the screen" + (f" behind {ahead} other job(s)." if ahead else ".")
        return st
    if path.parent == q / "ready":
        yd = _read(path / "YIELD.prev.md") or _read(path / "YIELD.md")
        st["state"] = "queued"
        st["detail"] = "Queued for the screen lane."
        if "reason=user_input" in yd and "yield_count" in yd:
            st["detail"] = "Paused automatically because you used the Mac; it resumes at the next idle window."
        return st
    st["state"], st["detail"] = "starting", "Claimed by the dispatcher; starting the screen job."
    return st


# ---------------------------------------------------------------- controls

def _write(path, text):
    Path(path).write_text(text, encoding="utf-8")


def _dg(queue):
    import importlib.util
    spec = importlib.util.spec_from_file_location("dwyw_ui_dg", str(Path(queue) / "tools" / "desktop_guard.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def pause(folder_name, queue=None, home=None, now=None):
    q = Path(queue or QUEUE)
    path = locate(folder_name, home=home or q.parent)
    if not path:
        return False, "Ticket not found."
    st = task_state(folder_name, q, home)
    if st["state"] in ("completed", "failed", "blocked", "stopped", "needs_you", "verifying"):
        return False, f"Nothing to pause: the task is {st['state']}."
    stamp = et_text(now)
    _write(path / "HOLD", f"Paused by Rodney from the Do What You Want app at {stamp} ET (t1581u).\n")
    if path.parent != q / "ready":
        # Claimed: tell the running job to stop input, and leave a yield marker so a screen.sh
        # that exits on HOLD while still waiting is parked in ready/, not failed.
        _write(path / "CONTROL_PAUSE", f"requested {stamp} ET\n")
        if st["state"] != "running":
            try:
                _dg(q).write_yield_marker(path, reason="rodney_pause")
            except Exception:
                _write(path / "YIELD.md", "yielded reason=rodney_pause\ndo_not_fail=1\nresume=rodney_resume\n")
    return True, "Paused." if path.parent == q / "ready" else "Pausing: the job stops input now and is parked."


def resume(folder_name, queue=None, home=None):
    q = Path(queue or QUEUE)
    path = locate(folder_name, home=home or q.parent)
    if not path:
        return False, "Ticket not found."
    if (path / "STOPPED.md").exists():
        return False, "This task was stopped. Use Retry to run it again."
    if path.parent != q / "ready":
        return False, "Still parking the paused job. Try again in a few seconds."
    for name in ("HOLD", "CONTROL_PAUSE"):
        try:
            (path / name).unlink()
        except FileNotFoundError:
            pass
    return True, "Resumed. It runs at the next free, idle screen window."


STOP_ACTORS = {"rodney": "Rodney", "test-harness": "the DWYW test harness (not Rodney)"}


def stop(folder_name, queue=None, home=None, now=None, by="rodney"):
    """Stop a task. by is 'rodney' (the app's Stop button) or 'test-harness' (automated UI tests); STOPPED.md says which.
    A ticket still in ready/ is moved to canceled/ so it never sits in ready/ with a stale HOLD (t1597)."""
    q = Path(queue or QUEUE)
    path = locate(folder_name, home=home or q.parent)
    if not path:
        return False, "Ticket not found."
    st = task_state(folder_name, q, home)
    if st["state"] in ("completed", "failed", "blocked", "stopped"):
        return False, f"Nothing to stop: the task is {st['state']}."
    by = by if by in STOP_ACTORS else "rodney"
    who = STOP_ACTORS[by]
    stamp = et_text(now)
    _write(path / "STOPPED.md", f"Stopped by {who} from the Do What You Want app at {stamp} ET.\n")
    _write(path / "NO_RETRY", f"Stopped by {who}.\n")
    _write(path / "HOLD", f"Stopped by {who} at {stamp} ET.\n")
    if path.parent == q / "ready":
        if not (path / "RESULT.md").exists():
            _write(path / "RESULT.md", stopped_result(stamp, who))
        dest = q / "canceled" / path.name
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.rename(path, dest)
    else:
        _write(path / "CONTROL_STOP", f"requested {stamp} ET\nby={by}\n")
        if st["state"] != "running" and not (path / "RESULT.md").exists():
            _write(path / "RESULT.md", stopped_result(stamp, who))
    return True, "Stopped."


def stopped_result(stamp, who="Rodney"):
    return ("STATUS: BLOCKED\n\n## Summary\n" f"Stopped by {who} from the Do What You Want app at "
            f"{stamp} ET before the task finished. Nothing further was done.\n\n## How we verified\n- STOPPED.md in this folder\n")


def decide(folder_name, approve, queue=None, home=None, now=None):
    """Record Rodney's decision on a NEEDS_RODNEY step. Approval stages a follow-up ticket; never for spending."""
    q = Path(queue or QUEUE)
    path = locate(folder_name, home=home or q.parent)
    if not path:
        return False, "Ticket not found.", None
    need = needs_info(path)
    if not need:
        return False, "This task is not waiting on you.", None
    if need["decided"]:
        return False, "Already decided: " + need["decided"].splitlines()[0], None
    stamp = et_text(now)
    if not approve:
        _write(path / "UI_DECISION.md", f"Declined by Rodney in the Do What You Want app at {stamp} ET.\n")
        return True, "Declined. Nothing else will run for this step.", None
    if need["spending"]:
        return False, "Spending is never approved from this app. Use an order card in chat.", None
    req = _read(path / "REQUEST.txt").strip()
    tid = re.match(r"^T-\d+", path.name).group()
    text = (f"{req}\n\nRodney approved this exact step in the Do What You Want app at {stamp} ET "
            f"(follow-up of {tid}): {need['step']}\nDo that one step and finish the request. Anything else irreversible still stops for him.")
    res = stage(text, q, followup_of=tid)
    if res["ok"]:
        _write(path / "UI_DECISION.md", f"Approved by Rodney in the Do What You Want app at {stamp} ET; follow-up {res['tid']}.\n")
        return True, f"Approved. Follow-up {res['tid']} is queued.", res
    return False, "Could not stage the follow-up: " + res["lint"][:300], res
