#!/usr/bin/env python3
"""Self-recovery: stall detector plus a fallback ladder per lane (rules/SELF_RECOVERY_RULE.md).

Dec 4 2026 (Rodney, voice): every lane needs an automatic fallback that kicks in when the primary
stalls, instead of silently stopping. Three real stalls this was built against:
  1. ready/T-SLACK-CLEANUP-20261204 sat unrun for 2 hours (dispatcher needs T-<digits>-slug).
  2. COS-290 Twilio 313 setup ended BLOCKED ("browser host unavailable") and stopped.
  3. Slack job's Codex run hit a promo modal, went RUN_FAILED, no retry (retries are repo-only).

Runs every 5 minutes (launchd com.exampleowner.agentqueue.self-recovery). One pass:
  detect  unparsed T- folders, BLOCKED/FAILED/RUN_FAILED results, dead launcher PIDs, stalled-alive
          runs, and watched external folders (state/self_recovery/watched.json, e.g. the 313 job)
  decide  classify the failure, pick the next rung of that class's ladder (backoff aware)
  act     rename-only, reversible edits: normalize a folder name, archive the failed RESULT, bump
          ATTEMPT, append a fallback brief to TASK.md (backup kept), switch LANE (LANE.original kept),
          relaunch an external runner. Never deletes, never kills, never spends, never sends.
  log     every trigger and resolution via tools/delegation_log.py (single locked writer) plus an
          events.log line and state/self_recovery/lessons.jsonl
  alert   after the last rung: raise ALERT-SELF-RECOVERY only if one of the 5 severe conditions in
          rules/ESCALATION_SEVERITY_RULE.md is affirmatively true; otherwise log and continue
          (cooldown then a fresh cycle, at most MAX_CYCLES).

Usage: self_recovery.py [--queue Q] [--dry-run] [--no-spawn] [--no-imsg] [--now EPOCH] [--json]
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

TASK_NAME = re.compile(r"(T-[0-9]{3,})-[a-z0-9]+(?:-[a-z0-9]+)*-?")  # mirrors dispatch_pass.TASK_NAME
MAX_ACTIONS_PER_RUN = 4
MAX_CYCLES = 3
COOLDOWN_MIN = 120
MAX_AGE_H = 36  # ignore failures older than this (never resurrect old history)
LEDGER_WINDOW_H = 3  # launched.tsv sweep only looks at runs started this recently
MAX_ATTEMPT_FOR_AUTO = 3  # never push a folder past the attempts.py cap on its own
DEAD_GRACE_MIN = 10
LANE_TIMEOUT_MIN = {"screen": 45, "cloud": 90, "headless": 60, "claude": 60, "gemini": 45,
                    "browser-parallel": 45, "codex": 60}
GUARD = ("Fallback rules (hard): do not spend money, buy, subscribe or click Pay; do not send or post any "
         "message, email or comment to a real person; do not delete or permanently change anything; do not "
         "widen access or change sign-in, 2FA or recovery. If finishing needs one of those, write "
         "STATUS: BLOCKED with the exact reason. Before repeating any step, check the live state: an earlier "
         "attempt may have completed it.")


class Rung:
    def __init__(self, name, backoff, lane, brief):
        self.name, self.backoff, self.lane, self.brief = name, backoff, lane, brief


CHROME_BRIEF = ("Rodney's regular Google Chrome is already running on the Mini with LastPass. Use it directly "
                "(desktop control through desktop_guard) instead of the isolated profile or any browser host "
                "that reported unavailable. If a sign-in wall appears, use LastPass in that Chrome.")
MODAL_BRIEF = ("The last attempt was blocked by a modal, popup or promo overlay. Dismiss it first (Escape, the "
               "X, 'Not now', 'Maybe later', 'Skip', 'Continue with free'). Never accept an offer, start a "
               "trial, upgrade or pay. Then continue the task from where it stopped.")
LADDERS = {
    "BROWSER_HOST": [
        Rung("everyday-chrome", 2, None, CHROME_BRIEF),
        Rung("computer-use-claude-code", 10, "claude",
             "The browser host and the screen lane failed twice. This attempt runs on Claude Code. Use its "
             "computer use or desktop control on the already-running regular Chrome. " + CHROME_BRIEF),
        Rung("chatgpt-handoff", 30, "chatgpt",
             "Last rung: hand the task to the ChatGPT app (Codex desktop) as a staged brief."),
    ],
    "MODAL": [
        Rung("dismiss-and-retry", 1, None, MODAL_BRIEF),
        Rung("dismiss-in-everyday-chrome", 5, None, MODAL_BRIEF + " The isolated profile keeps showing it: " + CHROME_BRIEF),
        Rung("claude-code", 15, "claude", MODAL_BRIEF + " This attempt runs on Claude Code."),
    ],
    "CODEX_FAIL": [
        Rung("retry-codex", 5, None, "The last Codex run failed before finishing. Retry from the saved state."),
        Rung("claude-code", 10, "claude", "Codex failed twice. This attempt runs on Claude Code."),
        Rung("chatgpt-handoff", 30, "chatgpt", "Last rung: hand the task to the ChatGPT app as a staged brief."),
    ],
    "GENERIC": [
        Rung("retry-1", 5, None, "The last run ended without a usable result. Read the previous attempt's files, "
             "pick a different approach if the same one failed, and finish."),
        Rung("retry-2", 15, None, "Second retry. Use a materially different approach than the previous two."),
        Rung("retry-3", 45, None, "Third and last retry. Use a materially different approach; write STATUS: "
             "BLOCKED with evidence if it still cannot finish."),
    ],
}
LADDERS["DEAD_PID"] = LADDERS["GENERIC"]
NO_AUTO = {"NEEDS_HUMAN": "result says it needs Rodney or an approval; retrying cannot help",
           "OUTWARD": "ticket sends or posts outside; an automatic retry could duplicate a send"}

# --- classification -------------------------------------------------------------------------
RX = {
    "BROWSER_HOST": re.compile(r"browser host|no browsers? (listed|found)|host (is )?unavailable|"
                               r"computer[- ]use[^.\n]{0,40}unavailable|browser access host", re.I),
    "MODAL": re.compile(r"\bmodal\b|pop-?up|promo(tion)?\b|overlay|interstitial|dialog (blocked|covered)|"
                        r"trial ended|\d+% off", re.I),
    "CODEX_FAIL": re.compile(r"codex[^.\n]{0,60}(error|failed|crash|disconnect|stream)|stream disconnected|"
                             r"not logged in|rate limit|usage limit|model (error|unavailable)|exec(ution)? error", re.I),
    "NEEDS_HUMAN": re.compile(r"(needs?|requires?|awaiting|waiting (on|for))[^.\n]{0,40}(rodney|approval|his tap|"
                              r"pay tap|captcha)|captcha (blocked|wall)|unapproved", re.I),
}
OUTWARD_TOKENS = {"send", "outreach", "apply", "reply", "post", "reddit", "dm", "email", "imessage",
                  "linkedin", "tweet", "text", "sms", "submit"}
SEVERE = {
    "security": re.compile(r"(credential|api key|token|secret|password)[^.\n]{0,40}(exposed|leaked|compromised)|"
                           r"suspected (breach|compromise)|account (was )?compromised", re.I),
    "money": re.compile(r"unapproved[^.\n]{0,30}(charge|payment|purchase|spend)|"
                        r"(charge|payment|purchase)[^.\n]{0,40}(requires|needs|awaiting)[^.\n]{0,20}approval", re.I),
    "destructive": re.compile(r"(permanent(ly)? delet|irreversible|cannot be undone)[^.\n]{0,60}(needs|requires|awaiting|would)", re.I),
    "outward": re.compile(r"(awaiting|needs|requires)[^.\n]{0,30}(send card|rodney'?s? approval to send)", re.I),
    "calendar": re.compile(r"calendar conflict|double[- ]book|interview conflict", re.I),
}


def classify(text, name="", lane="", status=""):
    """Failure class. Order matters: environment causes first, then human-needed, then outward, then generic."""
    t = text or ""
    for cls in ("BROWSER_HOST", "MODAL", "CODEX_FAIL"):
        if RX[cls].search(t):
            return cls
    if RX["NEEDS_HUMAN"].search(t):
        return "NEEDS_HUMAN"
    toks = set(re.split(r"[^a-z0-9]+", name.lower()))
    if toks & OUTWARD_TOKENS:
        return "OUTWARD"
    if status.upper() == "BLOCKED":
        return "NEEDS_HUMAN"  # the agent decided it cannot proceed, for a reason we cannot fix by retrying
    return "GENERIC"


def severity(text):
    """Return the severe condition name only if affirmatively present (negated mentions do not count)."""
    for cat, rx in SEVERE.items():
        for m in rx.finditer(text or ""):
            before = (text[max(0, m.start() - 16):m.start()]).lower()
            if re.search(r"\b(no|not|never|without|nothing)\s*\w*\s*$", before):
                continue
            return cat
    return None


# --- helpers --------------------------------------------------------------------------------
def et(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S ET", time.localtime(ts))


class Ctx:
    def __init__(self, q, now, dry, spawn, imsg):
        self.q, self.now, self.dry, self.spawn, self.imsg = Path(q), now, dry, spawn, imsg
        self.actions = 0
        self.out = []
        sd = self.q / "state" / "self_recovery"
        sd.mkdir(parents=True, exist_ok=True)
        self.sd = sd
        self.state_path = sd / "incidents.json"
        try:
            self.state = json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            self.state = {}

    def save(self):
        if self.dry:
            return
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1, sort_keys=True))
        tmp.replace(self.state_path)

    def event(self, task, event, detail):
        line = "\t".join([et(self.now), str(task), event, str(detail).replace("\n", " ").replace("\t", " ")])
        self.out.append(line)
        if self.dry:
            return
        fd = os.open(str(self.q / "events.log"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, (line + "\n").encode())
        finally:
            os.close(fd)

    def lesson(self, rec):
        if self.dry:
            return
        rec = dict(rec, at=et(self.now))
        with open(self.sd / "lessons.jsonl", "a") as fh:
            fh.write(json.dumps(rec) + "\n")

    def dlog(self, args):
        """Only writer to the delegation log: tools/delegation_log.py (locked). Returns stdout or ''."""
        if self.dry:
            return ""
        tool = self.q / "tools" / "delegation_log.py"
        if not tool.exists():
            tool = HERE / "delegation_log.py"
        p = subprocess.run([sys.executable, str(tool), "--queue", str(self.q)] + args,
                           capture_output=True, text=True, timeout=60)
        if p.returncode != 0:
            self.event("self-recovery", "selfrec-dlog-error", (p.stderr or p.stdout)[-300:])
        return p.stdout.strip()


def clean(s, n=400):
    s = re.sub(r"[\u2013\u2014]", "-", str(s or ""))
    s = re.sub(r"(?i)(password|passcode|api[_ -]?key|secret|token)\s*[:=]", r"\1 is", s)
    return re.sub(r"\s+", " ", s).strip()[:n]


def read(p, n=6000):
    try:
        return Path(p).read_text(errors="replace")[-n:]
    except OSError:
        return ""


def head(p, n=600):
    try:
        return Path(p).read_text(errors="replace")[:n]
    except OSError:
        return ""


def status_of(d):
    txt = read(Path(d) / "RESULT.md", 400)
    m = re.search(r"^STATUS:\s*([A-Za-z_]+)", txt, re.M)
    return m.group(1).upper() if m else ("MISSING" if not txt else "UNKNOWN")


def lane_of(d):
    t = read(Path(d) / "LANE", 60).strip().lower()
    return t or "headless"


def attempt_no(d):
    try:
        return max(1, int(read(Path(d) / "ATTEMPT", 20).strip() or "1"))
    except ValueError:
        return 1


def latest_mtime(d):
    best = 0
    try:
        for c in Path(d).iterdir():
            try:
                best = max(best, c.lstat().st_mtime)
            except OSError:
                pass
        best = max(best, Path(d).stat().st_mtime)
    except OSError:
        pass
    return best


def ps_args():
    try:
        return subprocess.run(["ps", "-axo", "args="], capture_output=True, text=True, timeout=20).stdout
    except Exception:
        return ""


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False


def paused(q):
    for f, why in (("DISPATCH_ON", "DISPATCH_ON absent"), ("PAUSED", "PAUSED"), ("MEETING_PAUSE", "MEETING_PAUSE")):
        exists = (q / f).exists()
        if (f == "DISPATCH_ON") != exists:
            return why
    return None


# --- findings -------------------------------------------------------------------------------
def finding(kind, fid, d, ts, cls, evidence, lane, ext=None):
    return dict(kind=kind, id=fid, dir=str(d), ts=ts, cls=cls, evidence=evidence, lane=lane, ext=ext)


def scan_unparsed(ctx):
    out = []
    rd = ctx.q / "ready"
    if not rd.is_dir():
        return out
    for e in sorted(rd.iterdir()):
        if (e.is_dir() and e.name.startswith("T-") and not TASK_NAME.fullmatch(e.name)
                and not (e / "RESULT.md").exists() and not (e / "HOLD").exists()):
            out.append(finding("unparsed", "unparsed:" + e.name, e, e.stat().st_mtime, "UNPARSED",
                               "dispatcher regex needs T-<digits>-slug", lane_of(e)))
    return out


def scan_failed(ctx):
    out = []
    rd = ctx.q / "ready"
    if not rd.is_dir():
        return out
    for e in sorted(rd.iterdir()):
        if not (e.is_dir() and TASK_NAME.fullmatch(e.name)) or (e / "HOLD").exists() or (e / "NO_RETRY").exists():
            continue
        st = status_of(e)
        res = e / "RESULT.md"
        failed_attempt = None
        try:
            aj = json.loads(read(e / "attempts.json", 100000) or "{}")
            last = (aj.get("attempts") or [{}])[-1]
            if aj.get("state") == "RUN_FAILED" or (last.get("stage") == "RUN_FAILED"
                                                   and not str(aj.get("state", "")).startswith("READY_ATTEMPT")
                                                   and not res.exists()):
                failed_attempt = last
        except (ValueError, IndexError, AttributeError):
            pass
        if st in ("BLOCKED", "FAILED"):
            ts = res.stat().st_mtime
        elif failed_attempt and not res.exists() and str(failed_attempt.get("run_result")) == "RUN_FAILED":
            try:
                ts = time.mktime(time.strptime(failed_attempt["finished"][:19], "%Y-%m-%dT%H:%M:%S"))
            except (KeyError, ValueError):
                ts = latest_mtime(e)
            st = "RUN_FAILED"
        else:
            continue
        if ctx.now - ts > MAX_AGE_H * 3600:
            continue
        text = read(res, 3000) + "\n" + read(e / "codex.log", 4000) + "\n" + read(e / "claude.log", 2000)
        lane = lane_of(e)
        cls = classify(text, e.name, lane, st)
        if st in ("FAILED", "RUN_FAILED") and cls in ("NEEDS_HUMAN",) and not RX["NEEDS_HUMAN"].search(text):
            cls = "GENERIC"
        if (e / "REPO").exists() and cls == "GENERIC":
            continue  # repo RUN_FAILED retries already belong to attempts.py
        out.append(finding("failed", e.name, e, ts, cls, clean(head(res, 400) or f"{st} (no RESULT.md)"), lane))
    return out


def outcome_rows(ctx):
    rows = {}
    for line in read(ctx.q / "dispatch" / "outcomes.tsv", 600000).splitlines()[-1500:]:
        f = line.split("\t")
        if len(f) >= 4:
            rows[f[0]] = f
    return rows


def scan_ledger(ctx):
    """Runs launched in the last LEDGER_WINDOW_H hours whose folder is outside ready/: dead launcher with no
    outcome row (dead-pid), alive but silent (stalled-alive), or finished MISSING/FAILED with no retry."""
    out = []
    led = ctx.q / "dispatch" / "launched.tsv"
    if not led.is_file():
        return out
    rows = {}
    for line in read(led, 400000).splitlines()[-600:]:
        f = line.split("\t")
        if len(f) >= 4:
            rows[f[1]] = f
    outcomes, procs = outcome_rows(ctx), None
    for dirp, f in rows.items():
        d = Path(dirp)
        try:
            launched = time.mktime(time.strptime(f[2][:19], "%Y-%m-%dT%H:%M:%S"))
        except ValueError:
            continue
        if ctx.now - launched > LEDGER_WINDOW_H * 3600 or not d.is_dir():
            continue
        if (d / "HOLD").exists() or (d / "YIELD.md").exists() or (d / "NO_RETRY").exists():
            continue
        lane = lane_of(d)
        n = attempt_no(d)
        base = re.match(r"T-\d+", d.name)
        cur_key = (base[0] if base else d.name) + (f".a{n}" if n > 1 else "")
        if f[0] != cur_key and not f[0].startswith(cur_key + "."):
            continue  # a newer attempt owns this folder
        if d.parent.name == "ready" or n >= MAX_ATTEMPT_FOR_AUTO or lane == "cloud":
            continue  # ready/ folders go through scan_failed; capped or remote runs are left to attempts.py
        oc = outcomes.get(f[0])
        if oc is not None:
            st = oc[3].upper()
            if st in ("MISSING", "FAILED", "RUN_FAILED") and (d / "REPO").exists() is False:
                text = read(d / "RESULT.md", 3000) + "\n" + read(d / "codex.log", 4000) + "\n" + read(d / "claude.log", 2000)
                cls = classify(text, d.name, lane, st)
                if cls == "NEEDS_HUMAN" and not RX["NEEDS_HUMAN"].search(text):
                    cls = "GENERIC"
                out.append(finding("failed", d.name, d, launched, cls, clean(f"outcome {st}; " + head(d / "RESULT.md", 300)), lane))
            continue
        if (d / "RESULT.md").exists():
            continue
        stale_min = (ctx.now - latest_mtime(d)) / 60
        tm = read(d / "TIMEOUT_MIN", 10).strip()
        timeout = max(LANE_TIMEOUT_MIN.get(lane, 60), int(tm) if tm.isdigit() else 0)
        if procs is None:
            procs = ps_args()
        if pid_alive(f[3]) or str(d) in procs:
            if stale_min > timeout:
                out.append(finding("stalled-alive", d.name, d, launched, "STALLED_ALIVE",
                                   f"no file change for {stale_min:.0f} min (lane {lane} limit {timeout})", lane))
        elif stale_min >= DEAD_GRACE_MIN:
            out.append(finding("dead-pid", d.name, d, launched, "DEAD_PID",
                               f"launcher pid {f[3]} gone, no process for folder, no outcome row, no RESULT.md, "
                               f"idle {stale_min:.0f} min", lane))
    return out


def scan_watched(ctx):
    out = []
    try:
        watched = json.loads(read(ctx.sd / "watched.json", 100000) or "[]")
    except ValueError:
        return out
    for w in watched:
        d = Path(os.path.expanduser(w["dir"]))
        if not d.is_dir():
            continue
        st = status_of(d)
        if st in ("SUCCESS",):
            continue
        lane = w.get("lane", "screen")
        if st in ("BLOCKED", "FAILED", "UNKNOWN"):
            ts = (d / "RESULT.md").stat().st_mtime
            text = read(d / "RESULT.md", 3000) + "\n" + read(d / "codex.log", 3000)
            cls = classify(text, d.name, lane, st)
            if cls == "OUTWARD" and w.get("allow_retry"):
                cls = "GENERIC"
            out.append(finding("external", w["id"], d, ts, cls, clean(head(d / "RESULT.md", 400)), lane, ext=w))
        else:  # no RESULT.md: is the runner alive?
            pat = w.get("alive_pattern") or str(d)
            if pat not in ps_args() and ctx.now - latest_mtime(d) > DEAD_GRACE_MIN * 60 and not (d / "YIELD.md").exists():
                out.append(finding("external", w["id"], d, latest_mtime(d), "DEAD_PID",
                                   "runner process gone and no RESULT.md", lane, ext=w))
    return out


# --- acting ---------------------------------------------------------------------------------
BRIEF_HDR = "## Self-recovery fallback (automatic, tools/self_recovery.py)"


def next_free(d, stem, suffix=".md"):
    n = 1
    while (Path(d) / f"{stem}-{n}{suffix}").exists():
        n += 1
    return Path(d) / f"{stem}-{n}{suffix}"


def append_brief(d, text, tag):
    tp = Path(d) / "TASK.md"
    cur = read(tp, 10**7) if tp.exists() else ""
    bak = Path(d) / f"TASK.md.bak-selfrecovery-{tag}"
    if tp.exists() and not bak.exists():
        shutil.copy2(tp, bak)
    base = cur.split("\n" + BRIEF_HDR)[0].rstrip()
    tp.write_text(base + "\n\n" + BRIEF_HDR + "\n" + text + "\n")


def archive_run(d, n):
    """Move (never delete) the failed run's files into attempt-N/ so the next run starts clean."""
    a = Path(d) / f"attempt-{n}"
    a.mkdir(exist_ok=True)
    for name in ("RESULT.md", "VERIFIED.md", ".dispatch-verified.tmp", "codex.log", "claude.log", "NEEDS_ATTENTION", "INFRA_FAIL"):
        p = Path(d) / name
        if p.exists():
            dest = a / name
            k = 1
            while dest.exists():
                dest = a / f"{name}.{k}"
                k += 1
            shutil.move(str(p), str(dest))


def requeue_in_place(ctx, f, rung, rung_no):
    d = Path(f["dir"])
    n = attempt_no(d)
    archive_run(d, n)
    lane_note = ""
    if rung.lane == "claude":
        if not (d / "LANE.original").exists() and (d / "LANE").exists():
            shutil.copy2(d / "LANE", d / "LANE.original")
        (d / "LANE").write_text("claude\n")
        lane_note = " Lane switched to claude (LANE.original keeps the previous lane)."
    brief = (f"Fallback rung {rung_no}: {rung.name}. Failure class {f['cls']} ({f['evidence'][:300]}).{lane_note}\n"
             f"{rung.brief}\n{GUARD}\nEarlier attempt files are in attempt-{n}/.")
    append_brief(d, brief, str(n))
    (d / "ATTEMPT").write_text(f"{n + 1}\n")
    (d / "STAGE").write_text(f"READY_ATTEMPT_{n + 1}\n")
    try:
        aj = json.loads(read(d / "attempts.json", 10**6) or "{}")
        if aj:
            aj["state"], aj["next_attempt"] = f"READY_ATTEMPT_{n + 1}", n + 1
            (d / "attempts.json").write_text(json.dumps(aj, indent=2))
    except ValueError:
        pass


def spawn_external(ctx, f, rung):
    w = f["ext"] or {}
    d = Path(f["dir"])
    lane = rung.lane or w.get("lane", "screen")
    if lane == "chatgpt":
        return stage_handoff(ctx, f, rung)
    if not ctx.spawn:
        (d / "SELFREC_RELAUNCH_REQUESTED").write_text(f"{et(ctx.now)} rung={rung.name} lane={lane}\n")
        return "relaunch recorded (spawn disabled)"
    env = dict(os.environ, HOME=str(Path.home()), AGENT_QUEUE=str(ctx.q))
    if lane == "claude":
        cmd = ["bash", str(ctx.q / "claude.sh"), str(d)]
    else:
        loop = d / "relaunch_loop.sh"
        cmd = ["bash", str(loop)] if loop.exists() else ["bash", str(ctx.q / "screen.sh"), str(d)]
        if lane == "screen" and subprocess.run(["pgrep", "-f", str(loop)], capture_output=True).returncode == 0:
            return "runner loop already alive"
    log = open(d / "selfrec-launch.log", "a")
    subprocess.Popen(cmd, cwd=str(d), env=env, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
    return "launched " + " ".join(os.path.basename(c) for c in cmd)


def stage_handoff(ctx, f, rung):
    """ChatGPT rung: there is no unattended ChatGPT driver, so stage a complete brief for the handoff lane."""
    hd = ctx.q / "handoffs"
    hd.mkdir(exist_ok=True)
    p = hd / f"SELFREC-{re.sub(r'[^A-Za-z0-9._-]+', '-', f['id'])}-{time.strftime('%m%d-%H%M', time.localtime(ctx.now))}.md"
    p.write_text(f"# Self-recovery handoff to ChatGPT (Codex desktop)\nTask folder: {f['dir']}\nClass: {f['cls']}\n"
                 f"Evidence: {f['evidence']}\nRead TASK.md there, finish with the regular Chrome or the app, write RESULT.md.\n"
                 f"{GUARD}\n")
    return f"handoff staged at {p.name}"


def dlog_add(ctx, f, inc):
    out = ctx.dlog(["add", "--task", clean(f"Self-recovery: {f['id']} stalled ({f['cls']}); {f['evidence']}", 300),
                    "--task-type", "self-recovery", "--bot", "Mini Ops", "--tool", "self_recovery.py",
                    "--delegated-by", "Chief of Staff", "--evidence", clean(f["dir"], 200)])
    inc["dlog"] = out.splitlines()[-1] if out else ""


def dlog_update(ctx, inc, outcome, learned, reason=""):
    if not inc.get("dlog"):
        return
    a = ["update", inc["dlog"], "--outcome", outcome, "--learned", clean(learned, 500),
         "--no-flag-check", "--no-notify"]
    if not reason and outcome in ("partial", "failed", "cancelled"):
        reason = learned  # Dec 4 2026 rule: no blank reasons; the learned note names the concrete cause here
    if reason:
        a += ["--failure-reason", clean(reason, 300)]
    ctx.dlog(a)


def raise_severe(ctx, f, cat, inc):
    reason = clean(f"{f['id']} stalled after every fallback rung and a severe condition applies ({cat}). "
                   f"Delegation log {inc.get('dlog') or 'n/a'} has the trail; folder {Path(f['dir']).name}.", 300)
    if ctx.dry:
        return "dry-run"
    try:
        import raise_alert
        r = raise_alert.raise_alert(ctx.q, "SELF-RECOVERY", reason, send_imsg=ctx.imsg)
        return f"alert {r.get('imsg')}"
    except Exception as e:
        return f"alert error {type(e).__name__}: {e}"


RECEIVER = "mini-self-recovery"


def claim_ids(f):
    """(task, step, handoff_id) for the owner check. Step comes from STEP or HANDOFF.json; none means 'main'."""
    d = Path(f["dir"])
    m = re.match(r"T-\d+", d.name)
    task = m[0] if m else f["id"]
    step = read(d / "STEP", 80).strip() or "main"
    hid = ""
    try:
        h = json.loads(read(d / "HANDOFF.json", 10**6) or "{}")
        step = h.get("step") or step
        hid = str(h.get("handoff_id") or "")
    except ValueError:
        pass
    return task, step, hid or "none"


def owner_gate(ctx, f, inc, rno, commit=True):
    """Check the acknowledged owner and reserve this retry in one operation. (ok, reason)."""
    try:
        import handoff_reconcile as hr
        task, step, hid = claim_ids(f)
        return hr.reserve_retry(ctx.q, task, step, hid, RECEIVER, f"c{inc['cycle']}:r{rno}:{int(f['ts'])}",
                                now=ctx.now, commit=commit)
    except Exception as e:  # noqa: BLE001 - a broken ledger must not block recovery of unowned work
        ctx.event(f["id"], "selfrec-owner-gate-error", f"{type(e).__name__}: {e}"[:200])
        return True, "gate-error-open"


def handle(ctx, f):
    inc = ctx.state.get(f["id"])
    if inc is None:
        inc = dict(id=f["id"], cls=f["cls"], kind=f["kind"], dir=f["dir"], rungs=0, cycle=0, status="new",
                   handled=[], opened=ctx.now, history=[], dlog="", last_action=0, lane=f["lane"])
    sig = f"{int(f['ts'])}"
    cooldown_due = inc["status"] == "cooldown" and ctx.now >= inc.get("cooldown_until", 0)
    if inc["status"] == "parked" or (sig in inc["handled"] and not cooldown_due):
        return
    if f["kind"] == "stalled-alive":
        if inc["status"] == "new":
            ctx.event(f["id"], "selfrec-stalled-alive", f"{f['evidence']}; process alive so nothing is killed or retried")
            inc.update(status="parked", note="alive but idle; log only")
            inc["handled"].append(sig)
            ctx.state[f["id"]] = inc
            dlog_add(ctx, f, inc)
            dlog_update(ctx, inc, "partial", "Run is alive but silent past the lane limit. Self-recovery never kills a live "
                        "process (run_with_timeout owns the hard limit); logged for visibility.", "stalled-alive, no action allowed")
        return
    if f["kind"] == "unparsed":
        return handle_unparsed(ctx, f, inc)
    if cooldown_due:
        inc.update(rungs=0, status="active")
        ctx.event(f["id"], "selfrec-cooldown-cycle", f"cycle {inc['cycle'] + 1} starts after {COOLDOWN_MIN} min cooldown")
    cls = f["cls"]
    ladder = LADDERS.get(cls, [])
    try:  # t2210u area 3: evidence-ordered ladder (proven lessons first, routes that failed here last), frozen per incident
        import route_advisor as _ra
        ladder = _ra.ordered_rungs(ctx.q, cls, f, inc, ladder, Rung) or ladder
    except Exception as _e:  # noqa: BLE001 - advice never blocks recovery; the static ladder still runs
        ctx.event(f["id"], "selfrec-advisor-error", f"{type(_e).__name__}: {_e}"[:200])
    if cls != inc.get("cls") and cls in LADDERS:
        inc["cls"] = cls  # the failure changed shape; keep rung count, switch ladder
    if cls in NO_AUTO or inc["rungs"] >= len(ladder):
        return exhaust(ctx, f, inc, sig, NO_AUTO.get(cls, f"all {len(ladder)} fallback rungs used"))
    rung = ladder[inc["rungs"]]
    if ctx.now < f["ts"] + rung.backoff * 60:
        return  # backoff not elapsed
    why = paused(ctx.q)
    if why and f["kind"] != "unparsed":
        key = f"deferred:{sig}"
        if key not in inc["handled"]:
            inc["handled"].append(key)
            ctx.event(f["id"], "selfrec-deferred", f"{why}; rung {inc['rungs'] + 1} ({rung.name}) waits for the pause to end")
        ctx.state[f["id"]] = inc
        return
    if ctx.actions >= MAX_ACTIONS_PER_RUN:
        return
    ctx.actions += 1
    rno = inc["rungs"] + 1
    if not inc["dlog"]:
        dlog_add(ctx, f, inc)
    if ctx.dry:
        ok, why_not = owner_gate(ctx, f, inc, rno, commit=False)
        ctx.event(f["id"], "selfrec-dry-run", f"would apply rung {rno} {rung.name} for {cls}" if ok
                  else f"would NOT launch rung {rno}: {why_not}")
        return
    ok, why_not = owner_gate(ctx, f, inc, rno)
    if not ok:  # another route owns this step (or this retry already fired): no old-route launch
        task, step, hid = claim_ids(f)
        inc["handled"].append(sig)
        inc.update(status="parked", note=f"launch blocked: {why_not}")
        ctx.state[f["id"]] = inc
        ctx.event(f["id"], "selfrec-launch-blocked", f"task={task} step={step} handoff={hid} rung={rno} {rung.name}: {why_not}")
        dlog_update(ctx, inc, "pending", f"Rung {rno} {rung.name} NOT launched for step {step}: {why_not}.")
        ctx.lesson(dict(id=f["id"], cls=cls, rung=rung.name, event="blocked-by-owner", step=step, why=why_not))
        return
    try:
        if f["kind"] == "external":
            d = Path(f["dir"])
            if (d / "RESULT.md").exists():
                shutil.move(str(d / "RESULT.md"), str(next_free(d, f"RESULT.selfrec-{cls.lower()}")))
            append_brief(d, f"Fallback rung {rno}: {rung.name}. Failure class {cls} ({f['evidence'][:300]}).\n"
                         f"{rung.brief}\n{GUARD}", str(rno))
            detail = spawn_external(ctx, f, rung)
        else:
            if rung.lane == "chatgpt":
                archive_run(Path(f["dir"]), attempt_no(f["dir"]))
                detail = stage_handoff(ctx, f, rung)
            else:
                requeue_in_place(ctx, f, rung, rno)
                d = Path(f["dir"])
                if d.parent != ctx.q / "ready":
                    dest = ctx.q / "ready" / d.name
                    if dest.exists():
                        raise RuntimeError(f"{dest} already exists")
                    d.rename(dest)
                    f["dir"] = str(dest)
                detail = f"requeued as attempt {attempt_no(f['dir'])} lane {lane_of(f['dir'])}"
    except Exception as e:  # never let one item stop the sweep
        ctx.event(f["id"], "selfrec-action-error", f"{type(e).__name__}: {e}")
        return
    inc.update(rungs=rno, status="parked" if rung.lane == "chatgpt" and f["kind"] != "external" else "active",
               last_action=ctx.now, kind=f["kind"], dir=f["dir"])
    inc["handled"].append(sig)
    inc["history"].append(dict(rung=rno, name=rung.name, at=et(ctx.now), detail=detail, step=claim_ids(f)[1]))
    ctx.state[f["id"]] = inc
    ctx.event(f["id"], "selfrec-rung-applied", f"class={cls} rung={rno}/{len(ladder)} {rung.name}: {detail} (step={claim_ids(f)[1]})")
    dlog_update(ctx, inc, "pending", f"Trigger {cls}. Rung {rno} {rung.name} applied: {detail}.")
    ctx.lesson(dict(id=f["id"], cls=cls, rung=rung.name, event="applied"))


def handle_unparsed(ctx, f, inc):
    d = Path(f["dir"])
    slug = re.sub(r"[^a-z0-9]+", "-", d.name[2:].lower()).strip("-") or "task"
    if ctx.dry:
        ctx.event(f["id"], "selfrec-dry-run", f"would normalize {d.name}")
        return
    if ctx.actions >= MAX_ACTIONS_PER_RUN:
        return
    ctx.actions += 1
    env = dict(os.environ, AQ_ROOT=str(ctx.q))
    p = subprocess.run([sys.executable, str(HERE / "board_id.py"), "next", "--agent", "Mini Ops"],
                       capture_output=True, text=True, env=env, timeout=60)
    m = re.search(r"T-\d{3,}", p.stdout or "")
    if not m:
        ctx.event(f["id"], "selfrec-action-error", "board_id allocation failed: " + (p.stderr or p.stdout)[-200:])
        return
    new = d.with_name(f"{m[0]}-{slug}")
    k = 1
    while new.exists():
        k += 1
        new = d.with_name(f"{m[0]}-{slug}-r{k}")
    old = d.name
    d.rename(new)
    (new / "ID_RENAME.md").write_text(f"Renamed {et(ctx.now)} by self_recovery.py.\nOriginal folder ready/{old} was skipped by the "
                                      f"dispatcher (events.log dispatch-unparsed-task-folder) because TASK_NAME needs "
                                      f"T-<digits>-slug. Renamed to {new.name}. No files deleted. Undo: rename back.\n")
    missing = [x for x in ("APPROVED", "LANE", "VALUE", "TASK.md") if not (new / x).exists()]
    inc.update(cls="UNPARSED", kind="unparsed", dir=str(new), status="active", last_action=ctx.now, rungs=1,
               new_id=m[0], missing=missing)
    inc["handled"].append(f"{int(f['ts'])}")
    inc["history"].append(dict(rung=1, name="normalize-name", at=et(ctx.now), detail=f"{old} -> {new.name}"))
    ctx.state[f["id"]] = inc
    dlog_add(ctx, f, inc)
    note = f"; missing launch files not auto-created: {','.join(missing)}" if missing else ""
    ctx.event(m[0], "selfrec-rung-applied", f"class=UNPARSED rung=1/1 normalize-name: {old} -> {new.name}{note}")
    dlog_update(ctx, inc, "pending", f"Unparsed folder normalized to {new.name}{note}. Resolution is confirmed when the dispatcher launches it.")


def escalation_gate_reroute(ctx, f, inc, sig, why):
    """Dec 5 2026 t2337u: parking a NEEDS_HUMAN ticket is a handback to Rodney. Without the failing step and proven
    fallbacks (tools/escalation_gate.py) it is rerouted to Codex/regular Chrome through task_handoff and requeued
    instead. True when rerouted."""
    try:
        import escalation_gate as eg
        if f["kind"] == "external" or not eg.enabled(ctx.q):
            return False
        d = Path(f["dir"])
        step = f"{f['cls']} ({why}): {f['evidence']}"
        res = eg.gate_ticket(ctx.q, d, step, context=f["evidence"], frm=f.get("lane") or "")
        if res["allowed"]:
            return False
        v = res["verdict"]
        ctx.event(f["id"], "selfrec-escalation-gate-rerouted", f"missing={','.join(v.missing)} reason={v.reason}; handback to Rodney blocked, rerouted via task_handoff")
        if ctx.dry:
            return True
        brief = Rung("escalation-gate-reroute", 0, None, eg.reroute_brief(v, f["evidence"]))
        requeue_in_place(ctx, f, brief, inc["rungs"] + 1)
        if d.parent != ctx.q / "ready":
            dest = ctx.q / "ready" / d.name
            if not dest.exists():
                d.rename(dest)
                f["dir"] = str(dest)
        inc.update(status="active", dir=f["dir"], last_action=ctx.now)
        inc["handled"].append(sig)
        inc["history"].append(dict(rung=inc["rungs"] + 1, name="escalation-gate-reroute", at=et(ctx.now), detail=",".join(v.missing)))
        ctx.state[f["id"]] = inc
        return True
    except Exception as exc:  # noqa: BLE001
        ctx.event(f["id"], "selfrec-escalation-gate-error", f"{type(exc).__name__}: {exc}"[:200])
        return False


def exhaust(ctx, f, inc, sig, why):
    if f["cls"] == "NEEDS_HUMAN" and escalation_gate_reroute(ctx, f, inc, sig, why):
        return
    inc["handled"].append(sig)
    inc["cycle"] += 1
    text = read(Path(f["dir"]) / "RESULT.md", 4000) + read(Path(f["dir"]) / "ATTEMPTS.md", 3000)
    cat = severity(text)
    if cat:
        alert = raise_severe(ctx, f, cat, inc)
        ctx.event(f["id"], "selfrec-escalated", f"severe condition {cat}; {alert}")
    parked = inc["cycle"] >= MAX_CYCLES or f["cls"] in NO_AUTO
    inc["status"] = "parked" if parked else "cooldown"
    inc["cooldown_until"] = ctx.now + COOLDOWN_MIN * 60
    ctx.state[f["id"]] = inc
    verdict = ("escalated: severe condition " + cat) if cat else "not severe under ESCALATION_SEVERITY_RULE, logged and continuing"
    nxt = "parked" if parked else f"fresh cycle after {COOLDOWN_MIN} min cooldown"
    ctx.event(f["id"], "selfrec-exhausted", f"class={f['cls']} cycle={inc['cycle']}: {why}; {verdict}; {nxt}")
    ctx.lesson(dict(id=f["id"], cls=f["cls"], event="exhausted", cycle=inc["cycle"], severe=cat))
    if not inc.get("dlog") and not ctx.dry:
        dlog_add(ctx, f, inc)
    dlog_update(ctx, inc, "failed" if parked else "pending",
                f"{why}. {verdict}. Next: {nxt}. Cause stays environmental or needs a human; ladder hands off, it does not loop.",
                f"{f['cls']}: {why}" if parked else "")


def check_resolutions(ctx):
    launched = read(ctx.q / "dispatch" / "launched.tsv", 400000)
    events_tail = read(ctx.q / "events.log", 300000)
    for fid, inc in list(ctx.state.items()):
        if inc.get("status") != "active":
            continue
        d = Path(inc["dir"])
        if not d.is_dir() and inc.get("kind") != "unparsed":
            continue
        age_min = (ctx.now - inc.get("last_action", 0)) / 60
        res = d / "RESULT.md"
        ok = False
        detail = ""
        if res.exists() and status_of(d) == "SUCCESS" and res.stat().st_mtime >= inc.get("last_action", 0):
            ok, detail = True, "RESULT.md STATUS: SUCCESS"
        elif inc["kind"] == "unparsed" and inc.get("new_id") and (inc["new_id"] + "\t") in launched:
            ok, detail = True, "dispatcher launched the normalized folder"
        elif inc["kind"] == "unparsed" and inc.get("new_id") and not ctx.dry and (
                lint := re.search(re.escape(inc["new_id"]) + r"\tdispatch-parked\t[^\t]*?: ([^\n]*)", events_tail)):
            inc["status"] = "parked"
            why = clean(lint.group(1), 220)
            ctx.event(fid, "selfrec-lint-parked", f"normalized folder was parked by the dispatcher lint: {why}")
            dlog_update(ctx, inc, "partial", "The name is fixed (the stall cause) but the dispatcher lint parked the folder: "
                        f"{why}. Board rows, APPROVED and VALUE are never invented by self-recovery.", "renamed, parked by lint")
            continue
        elif inc["kind"] == "unparsed" and age_min > 60 and not ctx.dry:
            inc["status"] = "parked"
            ctx.event(fid, "selfrec-unlaunched", f"normalized {age_min:.0f} min ago but not launched; missing: {inc.get('missing')}")
            dlog_update(ctx, inc, "partial", "Name fixed but the dispatcher has not launched it. Likely missing APPROVED, LANE or "
                        "VALUE, or a pause. Those are never auto-created (APPROVED is Rodney's).", "renamed, not launched")
            continue
        if ok and not ctx.dry:
            inc["status"] = "resolved"
            rung = inc["history"][-1]["name"] if inc.get("history") else "?"
            ctx.event(fid, "selfrec-resolved", f"class={inc['cls']} rung={inc['rungs']} {rung}: {detail}")
            dlog_update(ctx, inc, "success", f"Resolved by rung {inc['rungs']} ({rung}) for class {inc['cls']}: {detail}. "
                        f"Time from first trigger {(ctx.now - inc.get('opened', ctx.now)) / 60:.0f} min.")
            ctx.lesson(dict(id=fid, cls=inc["cls"], rung=rung, event="resolved"))
            if inc["cls"] != "UNPARSED":
                inc["handled"] = []


def run(q, now=None, dry=False, spawn=True, imsg=True):
    q = Path(q)
    ctx = Ctx(q, now or time.time(), dry, spawn, imsg)
    lock = open(ctx.sd / "run.lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return ["another self_recovery pass is running"]
    try:
        check_resolutions(ctx)
        findings = scan_unparsed(ctx) + scan_failed(ctx) + scan_ledger(ctx) + scan_watched(ctx)
        for f in findings:
            try:
                handle(ctx, f)
            except Exception as e:
                ctx.event(f["id"], "selfrec-handler-error", f"{type(e).__name__}: {e}")
        ctx.save()
        if not dry:
            try:  # t2210u area 2: promote this pass's outcomes (and other feeds) into the canonical lesson store
                import learning_bridge as _lb
                _lb.sync(q)
            except Exception as _e:  # noqa: BLE001
                ctx.event("learning-bridge", "selfrec-bridge-error", f"{type(_e).__name__}: {_e}"[:200])
            (ctx.sd / "last_run.json").write_text(json.dumps(dict(at=et(ctx.now), findings=len(findings),
                                                                  actions=ctx.actions)))
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()
    return ctx.out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=os.environ.get("AGENT_QUEUE") or str(Path.home() / "agent-queue"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-spawn", action="store_true")
    ap.add_argument("--no-imsg", action="store_true")
    ap.add_argument("--now", type=float)
    a = ap.parse_args(argv)
    for line in run(a.queue, a.now, a.dry_run, not a.no_spawn, not a.no_imsg):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
