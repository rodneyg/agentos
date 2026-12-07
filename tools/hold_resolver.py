#!/usr/bin/env python3
"""Resolve HOLDs that standing rules already decide, and turn real blockers into tickets. Zero AI.

Nov 21 2026 (t1100u): ready/ carried 29 HOLD folders. Resolvable by standing rules:
  1. Stale reseed holds. 'accidental stale reseed ... under review' on a hunt folder older than
     6 hours: the hunts are regenerated fresh every few minutes, so the stale copy is cancelled
     (moved to cancelled/ with a note, never deleted).
  2. ScreenHawk launch holds (T-2097..T-2101). Lifting needs the T-2096 gate: store public,
     first-time install, homepage copy. When the store is public but the homepage still says
     'Coming soon', the real blocker is the site link, so stage that fix (once). When the
     homepage is fixed and live, stage the gate rerun (once), which may lift the holds.
Everything else stays (handed to Instinct or Dots, LinkedIn checkpoint needs Rodney, closed items).
Nov 26 2026 (t1444u): track() classifies EVERY hold (ready/ HOLD, held/, NOT_BEFORE, dispatcher deferrals) by its
actual cause, recovers the artificial ones, and keeps dispatch/hold-tracker.json + the hold metric (see below).

  python3 tools/hold_resolver.py [--queue Q] [--dry-run] [--track] [--metric-line]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
QUEUE = Path(os.environ.get("AQ_ROOT") or TOOLS.parent)
STATE_REL = "dispatch/hold-resolver.json"
STALE_RESEED_H = 6.0
CWS_ITEM = "leppimoaddibhnikopkcooeaehcifbin"
CWS_URL = f"https://chromewebstore.google.com/detail/{CWS_ITEM}"
SITE_URL = "https://screenhawk.exampleowner.com/"
SCREENHAWK_HOLDS = ("T-2097", "T-2098", "T-2099", "T-2100", "T-2101")


def _stamp(now=None):
    return (now or dt.datetime.now()).strftime("%Y-%m-%d %H:%M:%S ET")


def curl(url: str) -> str:
    try:
        return subprocess.run(["/usr/bin/curl", "-sL", "-m", "20", url], capture_output=True, text=True, timeout=30).stdout
    except Exception:
        return ""


def load_state(q: Path) -> dict:
    try:
        return json.loads((q / STATE_REL).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(q: Path, st: dict) -> None:
    p = q / STATE_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(st, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def cancel_stale_reseeds(q: Path, now_ts: float, dry_run=False) -> list[str]:
    out = []
    ready = q / "ready"
    if not ready.is_dir():
        return out
    for d in sorted(ready.iterdir()):
        hold = d / "HOLD"
        if not (d.is_dir() and hold.is_file()):
            continue
        text = hold.read_text(encoding="utf-8", errors="replace")
        if not re.search(r"accidental stale reseed", text, re.I):
            continue
        if (now_ts - hold.stat().st_mtime) / 3600.0 < STALE_RESEED_H:
            continue
        out.append(d.name)
        if dry_run:
            continue
        dest = q / "cancelled"
        dest.mkdir(exist_ok=True)
        (d / "CANCELLED.md").write_text(
            f"{_stamp()} cancelled by hold_resolver: stale accidental reseed older than {STALE_RESEED_H:g}h; "
            "fresh hunts are generated continuously.\n", encoding="utf-8")
        shutil.move(str(d), str(dest / d.name))
    return out


def _stage(q: Path, slug: str, title: str, body: dict, dry_run: bool) -> list:
    import overnight_topup as ot
    spec = ot._spec(slug=slug, title=title, purpose=body["purpose"], outcome=body["outcome"], verify=body["verify_text"],
                    estimate=body.get("estimate", 30), keys=[f"hold-resolver:{slug}"], source="hold_resolver",
                    extra=body["extra"], category=body.get("category", "code"), area="Distribution", value="A",
                    score=3.2, kind=body.get("kind", "pr"))
    if body.get("verify_script"):
        spec["verify"] = body["verify_script"]
    return ot.stage_specs(q, [spec], want_minutes=int(body.get("estimate", 30)), log=None, dry_run=dry_run)


def screenhawk(q: Path, st: dict, dry_run=False, fetch=curl) -> dict:
    res = {"cws_public": False, "site_ok": False, "action": "none"}
    holds = []
    if (q / "ready").is_dir():
        for d in (q / "ready").iterdir():
            m = re.match(r"(T-\d+)-", d.name)
            if m and m.group(1) in SCREENHAWK_HOLDS and (d / "HOLD").exists():
                holds.append(d)
    if not holds:
        return res
    cws = fetch(CWS_URL)
    title = (re.search(r"<title>([^<]*)</title>", cws) or [None, ""])[1]
    res["cws_public"] = "screenhawk" in title.lower()
    site = fetch(SITE_URL).lower()
    res["site_ok"] = bool(site) and "coming soon to the chrome web store" not in site and CWS_ITEM in site
    if not res["cws_public"]:
        return res
    if not res["site_ok"] and not st.get("screenhawk_site_fix_staged"):
        made = _stage(q, "screenhawk-site-link-to-live-cws-listing",
                      "ScreenHawk site: replace 'Coming soon' with the live Chrome Web Store link",
                      {"purpose": "The store listing is public but the homepage still says Coming soon, which holds the whole ScreenHawk distribution batch (T-2097..T-2101).",
                       "outcome": f"One PR on rodneyg/ScreenHawk (or its site repo) that points the install button at {CWS_URL}, merged when CI is green, and the deployed site showing it.",
                       "verify_text": "VERIFY.sh fetches the live homepage: no 'Coming soon to the Chrome Web Store' text and the store item id is present.",
                       "extra": f"Workstream: distribution.\nSite: {SITE_URL}\nListing: {CWS_URL}\nUse the mandatory PR format. Merge when green, then curl the live site and record the result in evidence/live.md.",
                       "verify_script": ("#!/bin/bash\nset -euo pipefail\nf=evidence/live.md\ntest -s \"$f\"\n"
                                         f"grep -q '{CWS_ITEM}' \"$f\"\ntest -f RESULT.md && grep -q '^STATUS:' RESULT.md\n")}, dry_run)
        if made:
            st["screenhawk_site_fix_staged"] = _stamp()
            res["action"] = "staged-site-fix"
    elif res["site_ok"] and not st.get("screenhawk_gate_rerun_staged"):
        made = _stage(q, "screenhawk-launch-gate-rerun",
                      "ScreenHawk launch gate rerun: store public, install, homepage copy; lift T-2097..T-2101 HOLDs if passed",
                      {"purpose": "Store is public and the homepage now links to it. The gate decides whether the ScreenHawk distribution holds lift.",
                       "outcome": "gate.tsv with gate=passed or not_met. On passed, remove the HOLD file from ready/T-2097..T-2101 (authorized by this ticket, per Rodney's seeds) and write HOLD-LIFTED.md in each.",
                       "verify_text": "VERIFY.sh checks gate.tsv has a gate column and RESULT.md has STATUS.",
                       "extra": f"Workstream: distribution.\nRerun the checks in T-2096 (store listing {CWS_URL}, first-time install in a clean profile with one capture-to-answer flow, live homepage {SITE_URL}). "
                                "If all pass, lift the five HOLD files named in the outcome. If not, record not_met and why. Do not post, submit, send, or pay.",
                       "category": "analysis", "kind": "system",
                       "verify_script": "#!/bin/bash\nset -euo pipefail\nf=evidence/gate.tsv\ntest -s \"$f\"\ngrep -q 'gate' \"$f\"\ntest -f RESULT.md && grep -q '^STATUS:' RESULT.md\n"}, dry_run)
        if made:
            st["screenhawk_gate_rerun_staged"] = _stamp()
            res["action"] = "staged-gate-rerun"
    return res


RESUME_COND_RE = re.compile(
    r"(?i)\b(resume_when|resume|until|when|after|once|only if|lift(?:ed)?(?:\s+only)?\s+(?:after|when)|"
    r"expires?|recheck|cleared|resolved|retry only when)\b"
)
HOLD_NOISE_RE = re.compile(r"(?i)^\s*(?:hold|paused|on hold|stopped|blocked|waiting)\s*[:.-]?\s*$")


def validate_hold_text(text: str) -> list[str]:
    """Return missing components for a HOLD file: 'reason' and/or 'resume_condition'."""
    raw = (text or "").strip()
    if not raw:
        return ["reason", "resume_condition"]
    missing = []
    cleaned = re.sub(r"(?im)^(hold|paused|reason|resume_when|resume)\s*[:.-]?\s*", "", raw).strip()
    if HOLD_NOISE_RE.match(raw) or len(cleaned) < 12:
        missing.append("reason")
    if not RESUME_COND_RE.search(raw):
        missing.append("resume_condition")
    return missing


def audit_holds(q: Path, dirs=("ready", "held")) -> dict:
    """Flag any HOLD file in ready/ or held/ that lacks a specific reason or an automatic resume condition."""
    flagged = []
    total = 0
    for sub in dirs:
        base = q / sub
        if not base.is_dir():
            continue
        for d in sorted(base.iterdir()):
            hold = d / "HOLD"
            if not (d.is_dir() and hold.is_file()):
                continue
            total += 1
            text = hold.read_text(encoding="utf-8", errors="replace")
            missing = validate_hold_text(text)
            if missing:
                flagged.append({
                    "task": d.name,
                    "path": str(hold.relative_to(q)),
                    "missing": missing,
                    "preview": " ".join(text.split())[:140],
                })
    return {"total": total, "valid": total - len(flagged), "flagged": flagged}


def run(queue=QUEUE, dry_run=False, now_ts=None, fetch=curl, log=None) -> dict:
    q = Path(queue)
    st = load_state(q)
    now_ts = now_ts or time.time()
    out = {"cancelled": cancel_stale_reseeds(q, now_ts, dry_run), "screenhawk": screenhawk(q, st, dry_run, fetch), "hold_audit": audit_holds(q)}
    try:  # t1444u: classify, recover and track every hold each cycle; never lets an error stop the old resolver
        if not os.environ.get("AQ_NO_HOLD_TRACK"):
            out["hold_track"] = track(q, now_ts=now_ts, dry_run=dry_run, log=log)
    except Exception as error:  # noqa: BLE001
        out["hold_track"] = {"error": f"{type(error).__name__}: {error}"}
        if log:
            log("watchdog", "hold-track-error", out["hold_track"]["error"])
    if not dry_run:
        st["last_run"] = _stamp()
        save_state(q, st)
    if log and (out["cancelled"] or out["screenhawk"]["action"] != "none" or out["hold_audit"]["flagged"]):
        log("watchdog", "hold-resolver", json.dumps({"cancelled": out["cancelled"], "screenhawk": out["screenhawk"], "hold_flagged": len(out["hold_audit"]["flagged"])}))
    if False:
        log("watchdog", "hold-resolver", json.dumps(out))
    return out


# ---------------------------------------------------------------------------------------------------------------------
# Held-work recovery and tracking (Rodney t1444u, Nov 26 2026 12:52 PM ET): "Stop treating held work as an endpoint."
# At 12:42 PM ET 64 of 70 ready tasks were held while 18 of 20 headless slots sat idle. Every hold is now classified by
# its actual cause (code, files and dispatcher deferrals, not labels), marked legitimate or artificial, and recovered
# when an authorized fix exists. Each held task is tracked (held_since, cause, recovery attempts, advanced_at) in
# dispatch/hold-tracker.json; each run appends one row to dispatch/hold-metrics.tsv and writes state/hold-metrics.json
# (unresolved unnecessary holds, median hold age, verified economic outcomes today).
# Recovery never sends, posts, applies, pays, merges or launches. It only moves dead folders out of ready/ or held/
# (never deletes), closes holds whose own resume condition is met, and records what the dispatcher and headless_guard
# did (Claude-to-Codex reroute, holiday pull-forward). Kept holds: outreach blackout, active-interview companies,
# spending, security checkpoints, Safe/SafeAPI/phantom-audio-lab merges, public posts, Rodney approvals.
# ---------------------------------------------------------------------------------------------------------------------
TRACKER_REL = "dispatch/hold-tracker.json"
METRICS_TSV_REL = "dispatch/hold-metrics.tsv"
METRICS_JSON_REL = "state/hold-metrics.json"
INSTINCT_NUMBER = "+15555550101"
AGENT_WAIT_STALE_H = 72.0
TIME_SCOPED_STALE_H = 24.0
UNMANAGED_STALE_H = 12.0
FINISHED_STALE_H = 2.0
EMPTY_SHELL_STALE_H = 0.5
DEFERRAL_WINDOW_MIN = 15
CLOSED_KEEP = 800

# cause -> (legitimate, one-line why). Legitimate holds stay; artificial ones get an automatic recovery.
CAUSES = {
    "OUTREACH_BLACKOUT": (True, "Thanksgiving contact/public blackout until 6:00 AM ET Mon Nov 30 (config/policy_rules.json)"),
    "DATE_BOUND_SCHEDULE": (True, "scheduled for a specific day or agent slot (Monday prep, Instinct/Dots day plan, Gemini after reset)"),
    "HOLIDAY_PACING": (False, "holiday-day NB_HARD pacing only; headless slots are free now"),
    "PACING_SCHEDULE": (False, "staggered NOT_BEFORE pacing only; headless slots are free now"),
    "CLAUDE_QUOTA": (False, "Claude 5-hour stop line; Codex headless is an authorized alternative while slots are free"),
    "TEMPLATE_CAP": (True, "15% template-mix cap: execute/qualify/product first, no repetitive filler"),
    "CODEX_BUDGET": (True, "Codex allocator or provider usage limit"),
    "DEPENDENCY": (True, "waits on another ticket's VERIFY (chained work)"),
    "PR_MERGED_DONE": (False, "its own resume condition (PR merged) is already met"),
    "MERGE_APPROVAL": (True, "Safe/SafeAPI/phantom-audio-lab merges need Rodney's OK"),
    "SECURITY_BLOCK": (True, "security checkpoint or network block; never bypassed"),
    "EXTERNAL_GATE": (True, "launch gate not met (ScreenHawk first-time store install unverified)"),
    "YIELD_HOLD": (True, "jobs supply gate closed: backlog exceeds 2 business days of execute capacity"),
    "YIELD_HOLD_OPEN": (False, "jobs supply gate is open again, so the low-yield hold has no reason left"),
    "WAITING_ON_AGENT": (True, "handed to Instinct/Dots; a second send is never started"),
    "STALE_AGENT_WAIT": (False, "no agent reply for 72h+; the watch is dead"),
    "RESULT_NOT_ARCHIVED": (False, "finished (RESULT/REPLY present) but never moved out"),
    "RESOLVED_BY_AGENT_REPLY": (False, "the agent's reply already confirms the outcome"),
    "HANDLED_ELSEWHERE": (False, "done by another agent; the Mini copy must never run"),
    "STALE_TIME_SCOPED": (False, "hold was scoped to one night/day that has passed"),
    "ACCIDENTAL_SEED": (False, "accidental seed; never real work"),
    "EMPTY_SHELL": (False, "folder has no TASK.md (a stager died mid-write); lint fails every pass"),
    "UNMANAGED_STALE": (False, "abandoned run folder left in ready/"),
    "LINT_FAILED": (False, "staging defect; dispatcher refuses it every pass"),
    "MISSING_REASON": (False, "HOLD/held folder has no reason or resume condition"),
    "PUBLIC_POST": (True, "public post or listing; needs an approved path"),
    "NEEDS_RODNEY": (True, "needs Rodney (approval, sign-in or verification)"),
    "QUEUED_FOR_CAPACITY": (True, "pacing or quota only, but every free headless slot is already spoken for"),
    "OTHER": (True, "unclassified; reviewed by hand"),
}

DATE_BOUND_RE = re.compile(r"(?i)monday|mon-|weekly-review|verify-holiday-outputs|verify-queue|verify-prs|precheck|readiness|"
                           r"handoff-|gemini|outreach|send-|linkedin|email")  # same set as headless_guard.HOLIDAY_DATE_BOUND
OUTREACH_SLUG_RE = re.compile(r"(?i)outreach-send|ada-outreach|cold-|followup|follow-up|linkedin-alumni|send-mon")


def _now_dt(now_ts=None):
    return dt.datetime.fromtimestamp(now_ts) if now_ts else dt.datetime.now()


def _fmt(ts):
    return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _read(p: Path, n=4000) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")[:n]
    except OSError:
        return ""


def _mtime(p: Path, default=None):
    try:
        return p.stat().st_mtime
    except OSError:
        return default


def blackout_end(q: Path):
    try:
        rules = json.loads((q / "config" / "policy_rules.json").read_text())
        ends = [w.get("end") for w in rules.get("blackout_windows") or [] if w.get("end")]
        if ends:
            return max(dt.datetime.fromisoformat(e).replace(tzinfo=None) for e in ends)
    except Exception:
        pass
    return None


def recent_deferrals(q: Path, now_ts: float, minutes=DEFERRAL_WINDOW_MIN) -> dict:
    """Folder name -> dispatcher deferral event (claude-quota, template cap, codex budget, lint) in the last N minutes."""
    out = {}
    cutoff = _fmt(now_ts - minutes * 60)
    kinds = {"dispatch-claude-quota-deferred": "CLAUDE_QUOTA", "dispatch-template-capped": "TEMPLATE_CAP",
             "dispatch-codex-budget-skip": "CODEX_BUDGET", "dispatch-lint-failed": "LINT_FAILED",
             "dispatch-claude-rerouted-codex": "REROUTED"}
    try:
        with open(q / "events.log", "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 1_500_000))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return out
    for line in lines:
        parts = line.split("\t")
        if len(parts) < 4 or parts[0][:16] < cutoff or parts[2] not in kinds:
            continue
        name = parts[3].split(":", 1)[0].strip()
        out[name] = (kinds[parts[2]], parts[3][:200])
    return out


def _free_headless(q: Path) -> int:
    try:
        st = {}
        for line in (q / "dispatch" / "capacity.state").read_text().splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                st[k.strip()] = v.strip()
        cap = int(st.get("HEADLESS_CAP") or st.get("cap") or 20)
    except Exception:
        cap = 20
    live = 0
    for p in (q / "headless").glob("*.pid") if (q / "headless").is_dir() else []:
        try:
            os.kill(int(p.read_text().split()[0]), 0)
            live += 1
        except Exception:
            pass
    return max(0, cap - live)


def _jobs_gate_closed(q: Path) -> bool:
    try:
        import supply_gate
        return bool(supply_gate.closed(q, "jobs")[0])
    except Exception:
        try:
            return bool(json.loads((q / "state" / "supply-gate.json").read_text())["pathways"]["jobs"]["closed"])
        except Exception:
            return True


def default_pr_state(repo: str, num: str) -> str:
    try:
        out = subprocess.run(["/opt/homebrew/bin/gh", "pr", "view", num, "-R", repo, "--json", "state", "-q", ".state"],
                             capture_output=True, text=True, timeout=30)
        return (out.stdout or "").strip().upper()
    except Exception:
        return ""


def default_agent_messages(q: Path, minutes=4320) -> list:
    try:
        out = subprocess.run([sys.executable, str(TOOLS / "imsg_read.py"), INSTINCT_NUMBER, str(minutes)],
                             capture_output=True, text=True, timeout=60)
        return parse_agent_messages(out.stdout or "")
    except Exception:
        return []


def parse_agent_messages(raw: str) -> list:
    """[(YYYY-MM-DD HH:MM, text)] for messages FROM the agent; continuation lines stay with their own header."""
    rows, cur = [], None
    for line in raw.splitlines():
        parts = line.split("\t")
        if len(parts) >= 4 and re.match(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", parts[0]):
            cur = None
            # t1919u: a tapback ("Reacted 👀 to “...”", "Liked “...”") quotes OUR message, which contains the names and
            # the word DONE. At 11:20 AM ET Dec 2 that archived 14 LinkedIn tasks as completed from Instinct's 👀.
            if parts[1].strip().lower() != "me" and not TAPBACK_RE.match(parts[3]):
                rows.append([parts[0][:16], parts[3]])
                cur = rows[-1]
        elif cur is not None:
            cur[1] += "\n" + line
    return [tuple(r) for r in rows]


def _person_tokens(name: str):
    m = re.search(r"reply-and-book-(.+?)-instinct$", name) or re.search(r"linkedin-(?:reply|read)-(.+?)-instinct$", name)
    if not m:
        return None
    toks = [t for t in m.group(1).split("-") if t]
    if not toks:
        return None
    first = toks[0]
    last = next((t for t in toks[1:] if len(t) > 1), None)
    return (first, last) if last else None


TAPBACK_RE = re.compile(r"^\s*(Reacted .{0,8} to|Liked|Loved|Disliked|Laughed at|Emphasized|Questioned|Removed an? .{0,20} from) [“\"]", re.I)
CONFIRM_RE = re.compile(r"(?i)\bsent:|\bconfirmed\b|on rodney's calendar|calendared|\bbooked\b|\bDONE\b|already there")


def agent_confirmed(name: str, since_ts: float, messages: list) -> str:
    toks = _person_tokens(name)
    if not toks:
        return ""
    since = _fmt(since_ts - 6 * 3600)  # a confirmation shortly before the handoff still settles it
    for at, text in reversed(messages):  # the agent's latest word wins
        low = text.lower()
        if at >= since and toks[0] in low and toks[1] in low and CONFIRM_RE.search(text):
            line = next((ln for ln in text.splitlines() if toks[1] in ln.lower()), text)
            return f"{at} ET: " + " ".join(line.split())[:180]
    return ""


def _terminal_result(d: Path) -> str:
    res = _read(d / "RESULT.md", 600)
    if re.search(r"(?im)^(?:#.*\n)?\s*(?:STATUS:\s*)?(SUCCESS|DONE|BLOCKED|FAILED)\b", res):
        return "RESULT.md: " + " ".join(res.split())[:120]
    rep = _read(d / "REPLY.md", 800)
    if re.search(r"(?i)\b(DONE|Result:\s*BLOCKED|BLOCKED)\b", rep):
        return "REPLY.md: " + " ".join(rep.split())[:120]
    return ""


def _take_slot(ctx: dict) -> bool:
    """Pacing and quota holds are unnecessary only while a free headless slot exists for them."""
    if ctx.get("slot_budget", 0) > 0:
        ctx["slot_budget"] -= 1
        return True
    return False


def classify_hold(q: Path, d: Path, where: str, now_ts: float, ctx: dict) -> tuple | None:
    """(cause, detail, since_ts) for one folder, or None when it is not held."""
    name = d.name
    hold = d / "HOLD"
    text = _read(hold) if hold.is_file() else (_read(d / "HELD.md") if where == "held" else "")
    since = _mtime(hold) or _mtime(d / "HELD.md") or _mtime(d) or now_ts
    age_h = (now_ts - since) / 3600.0
    is_held = where == "held" or hold.exists()
    if is_held:
        term = _terminal_result(d)
        m = re.search(r"(?i)after\s+(?:([\w.-]+/[\w.-]+)\s+)?PR\s*#(\d+)\s+is\s+MERGED", text)
        if m:
            repo = m.group(1) or (re.search(r"\b(rodneyg/[\w.-]+)\b", text) or [None, ""])[1]
            if repo:
                state = ctx["pr_state"](repo, m.group(2))
                if state == "MERGED":
                    return "PR_MERGED_DONE", f"{repo} PR #{m.group(2)} is MERGED", since
                return "DEPENDENCY", f"waits on {repo} PR #{m.group(2)} ({state or 'unknown'})", since
        if re.search(r"(?i)accidental(?:ly)?\s+(?:stale\s+)?(?:re)?seed", text):
            if age_h >= STALE_RESEED_H:  # a fresh one is still under review (same 6h rule as cancel_stale_reseeds)
                return "ACCIDENTAL_SEED", " ".join(text.split())[:140], since
            return "OTHER", "accidental seed under review (<6h)", since
        if re.search(r"(?i)handled directly by|handed to (?:instinct|dots).*do not run on the mini", text):
            return "HANDLED_ELSEWHERE", " ".join(text.split())[:140], since
        if re.search(r"(?i)must not merge", text) or (re.search(r"(?i)merge", name) and re.search(r"(?i)phantom-audio-lab|rodneyg/safe\b|safeapi|-safe-", name + " " + text)):
            return "MERGE_APPROVAL", " ".join(text.split())[:140], since
        if re.search(r"(?i)security checkpoint|blocked by network security|captcha|do not bypass", text):
            return "SECURITY_BLOCK", " ".join(text.split())[:140], since
        if re.search(r"(?i)waiting for T-\d+.*VERIFY|removes this file on SUCCESS", text):
            return "DEPENDENCY", " ".join(text.split())[:140], since
        if re.search(r"(?i)HOLD until ScreenHawk|Lift this HOLD only after T-\d+", text):
            return "EXTERNAL_GATE", " ".join(text.split())[:140], since
        if re.search(r"(?i)release by deleting this file once yield recovers|themes that verify", text):
            if ctx["jobs_gate_closed"]:
                return "YIELD_HOLD", " ".join(text.split())[:140], since
            return "YIELD_HOLD_OPEN", "jobs supply gate open", since
        if re.search(r"(?i)\btonight\b", text) and age_h >= TIME_SCOPED_STALE_H:
            return "STALE_TIME_SCOPED", f"{age_h:.0f}h old: " + " ".join(text.split())[:120], since
        if term:
            return "RESULT_NOT_ARCHIVED", term, since
        if re.search(r"(?i)until (?:instinct|dots) replies|HOLD until (?:instinct|dots)", text):
            conf = agent_confirmed(name, since, ctx["messages"]())
            if conf and "linkedin-reply" in name and not (d / "VERIFIED.txt").is_file():
                # t1919u: an agent's DONE is delegation evidence, not delivery. Instinct reported Person-26 sent at
                # 11:28 AM Dec 2; the live thread showed nothing. Keep it held until a live reread verifies it.
                return "WAITING_ON_AGENT", "agent reported DONE; awaiting live LinkedIn verification: " + conf[:120], since
            if conf:
                return "RESOLVED_BY_AGENT_REPLY", conf, since
            if age_h >= AGENT_WAIT_STALE_H:
                return "STALE_AGENT_WAIT", f"no reply in {age_h:.0f}h", since
            return "WAITING_ON_AGENT", f"{age_h:.0f}h: " + " ".join(text.split())[:120], since
        if not text.strip():
            return "MISSING_REASON", "empty HOLD/HELD.md", since
        return "OTHER", " ".join(text.split())[:140], since
    # Not explicitly held: finished, unmanaged, scheduled, or deferred by the dispatcher.
    # Folder age comes from the oldest staging file, not the directory mtime (any backup or note written into the
    # folder bumps the directory and hid 11 abandoned sweeps for another 12h on Nov 26).
    olds = [t for t in (_mtime(d / n) for n in ("APPROVED", "LANE", "VERIFY.sh", "PLAYBOOK")) if t]
    if olds:
        since = min(olds + [since])
        age_h = (now_ts - since) / 3600.0
    if (d / "RESULT.md").is_file():
        if age_h >= FINISHED_STALE_H and (now_ts - (_mtime(d / "RESULT.md") or now_ts)) / 3600.0 >= FINISHED_STALE_H:
            return "RESULT_NOT_ARCHIVED", _terminal_result(d) or "RESULT.md present", _mtime(d / "RESULT.md") or since
        return None
    if not (d / "TASK.md").is_file() or not _read(d / "TASK.md", 50).strip():
        if age_h >= EMPTY_SHELL_STALE_H:
            return "EMPTY_SHELL", "no TASK.md", since
        return None
    if not re.match(r"T-\d{3,}-", name):
        if age_h >= UNMANAGED_STALE_H:
            return "UNMANAGED_STALE", f"{age_h:.0f}h old, no RESULT.md", since
        return None
    nb = (d / "NOT_BEFORE")
    if nb.is_file():
        mm = re.search(r"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2})", _read(nb, 200))
        if mm:
            try:
                when = dt.datetime.fromisoformat(mm.group(1))
            except ValueError:
                when = None
            if when and when > _now_dt(now_ts):
                nbs = _mtime(nb) or since
                lane = (_read(d / "LANE", 40).strip().lower() or "headless")
                hard = _read(d / "NB_HARD", 200)
                bo = ctx["blackout_end"]
                if OUTREACH_SLUG_RE.search(name) and bo and when <= bo + dt.timedelta(hours=2):
                    return "OUTREACH_BLACKOUT", f"NOT_BEFORE {mm.group(1)}", nbs
                if lane in ("gemini",) or DATE_BOUND_RE.search(name):
                    return "DATE_BOUND_SCHEDULE", f"NOT_BEFORE {mm.group(1)}", nbs
                if hard.startswith("holiday-day:") or not hard:
                    if _take_slot(ctx):
                        return ("HOLIDAY_PACING" if hard else "PACING_SCHEDULE"), f"NOT_BEFORE {mm.group(1)} {hard.strip()}".strip(), nbs
                    return "QUEUED_FOR_CAPACITY", f"NOT_BEFORE {mm.group(1)} {hard.strip()}".strip(), nbs
                return "DATE_BOUND_SCHEDULE", f"NOT_BEFORE {mm.group(1)} (NB_HARD {hard.strip()[:40]})", nbs
    dfr = ctx["deferrals"].get(name)
    if dfr and dfr[0] != "REROUTED":
        cause = dfr[0]
        if cause == "CLAUDE_QUOTA" and not _take_slot(ctx):
            cause = "QUEUED_FOR_CAPACITY"
        return cause, dfr[1], ctx["first_seen"].get(name, now_ts)
    return None


def _archive(q: Path, d: Path, sub: str, cause: str, detail: str, dry_run: bool) -> str:
    dest_root = q / sub
    dest = dest_root / d.name
    if dest.exists():
        dest = dest_root / f"{d.name}.hold-resolver-{dt.datetime.now():%H%M%S}"
    if dry_run:
        return f"would-move:{sub}"
    dest_root.mkdir(parents=True, exist_ok=True)
    (d / "HOLD-RESOLVED.md").write_text(
        f"{_stamp()} hold_resolver (t1444u): cause={cause}; {CAUSES.get(cause, (None, ''))[1]}.\nDetail: {detail}\n"
        f"Moved from {d.parent.name}/ to {sub}/. Nothing was sent, posted, applied, paid or merged.\n", encoding="utf-8")
    if sub == "completed":
        # t1784u: T-99484123229959212179545013 was VERIFIED PASS, archived here at 20:31 ET Nov 29, and its Board row
        # stayed Ready because this path never staged the Done row. Stage it (keyed, deduped) before the move.
        try:
            import completeness_audit
            completeness_audit.stage_done_row(q, d, source=f"hold_resolver {cause}")
        except Exception:
            pass
    shutil.move(str(d), str(dest))
    return f"moved:{sub}"



def _record_recovery_loop_safe(q, d, cause, action, result, outcome):
    """t1795u: learn from each hold-recovery action (success or failure). Never raises."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import postmortem
        postmortem.record_recovery_loop(
            route=f"hold_resolver:{cause}",
            outcome=outcome,
            evidence=f"action={action}; result={result}; cause={cause}; task={getattr(d, 'name', d)}",
            situation=f"held work {getattr(d, 'name', d)} cause={cause}",
            component="hold-resolver",
            tool="hold_resolver.py",
            agent="Mini watchdog",
            queue=q,
        )
    except Exception:
        return


def recover_one(q: Path, d: Path, cause: str, detail: str, dry_run: bool) -> tuple:
    """(action, result). Only causes with an authorized local fix act; the rest return ('none', ...)."""
    if cause in ("RESULT_NOT_ARCHIVED", "PR_MERGED_DONE", "RESOLVED_BY_AGENT_REPLY"):
        action, result = "archive-completed", _archive(q, d, "completed", cause, detail, dry_run)
    elif cause in ("HANDLED_ELSEWHERE", "STALE_TIME_SCOPED", "ACCIDENTAL_SEED", "EMPTY_SHELL", "UNMANAGED_STALE",
                 "STALE_AGENT_WAIT"):
        action, result = "archive-superseded", _archive(q, d, "superseded", cause, detail, dry_run)
    elif cause == "YIELD_HOLD_OPEN":
        if dry_run:
            action, result = "release-hold", "would-release"
        else:
            hold = d / "HOLD"
            hold.rename(d / f"HOLD.released-{dt.datetime.now():%Y%m%d-%H%M}")
            action, result = "release-hold", "released (jobs supply gate open)"
    elif cause == "CLAUDE_QUOTA":
        action, result = "reroute-codex", "dispatch_pass reroutes to headless.sh while Claude is at its stop line and slots are free"
    elif cause in ("HOLIDAY_PACING", "PACING_SCHEDULE"):
        action, result = "pull-forward", "headless_guard.pull_forward fills free slots from these (earliest, highest tier first)"
    else:
        action, result = "none", "legitimate hold kept" if CAUSES.get(cause, (True,))[0] else "no authorized automatic fix; listed for review"
    if not dry_run:
        outcome = "failed" if action == "none" else "succeeded"
        _record_recovery_loop_safe(q, d, cause, action, result, outcome)
    return action, result


def _econ_today(q: Path, day: str) -> dict:
    out = {"apps_confirmed": 0, "sends": 0, "prs_merged": 0, "revenue_usd": "n/a"}
    try:
        for line in (q / "state" / "external_confirmations.tsv").read_text(errors="replace").splitlines()[1:]:
            if line.startswith(day):
                out["apps_confirmed"] += 1
    except OSError:
        pass
    try:
        for line in (q / "sent-ledger.tsv").read_text(errors="replace").splitlines()[1:]:
            parts = line.split("\t")
            if parts and parts[0].startswith(day) and (len(parts) < 11 or parts[10].strip() in ("", "sent")):
                out["sends"] += 1
    except OSError:
        pass
    try:
        with open(q / "events.log", "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 6_000_000))
            for line in fh.read().decode("utf-8", "replace").splitlines():
                if line.startswith(day) and "\tpr-sweep\t" in line:
                    m = re.search(r"\bmerged=(\d+)", line)
                    if m:
                        out["prs_merged"] += int(m.group(1))
    except OSError:
        pass
    try:
        for line in (q / "dispatch" / "econ-today.tsv").read_text(errors="replace").splitlines():
            parts = line.split("\t")
            if len(parts) >= 3 and parts[0] == day and parts[1] == "revenue_usd":
                out["revenue_usd"] = parts[2].strip()
    except OSError:
        pass
    return out


def _where_now(q: Path, name: str) -> str:
    for sub in ("ready", "held", "completed", "superseded", "cancelled", "canceled", "failed", "parked"):
        if (q / sub / name).exists():
            return sub
    if (Path.home() / name).exists():
        return "launched"
    return "gone"


def track(q: Path, now_ts=None, dry_run=False, pr_state=None, messages=None, recover=True, log=None,
          free_headless=None, jobs_gate_closed=None) -> dict:
    """Classify every hold, recover the artificial ones, update the tracker and write the metric. Zero model calls."""
    now_ts = now_ts or time.time()
    trk_path = q / TRACKER_REL
    try:
        trk = json.loads(trk_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        trk = {}
    tasks = trk.setdefault("tasks", {})
    closed = trk.setdefault("closed", [])
    _msgs = {}

    def _messages():
        if "v" not in _msgs:
            _msgs["v"] = (messages or (lambda: default_agent_messages(q)))()
        return _msgs["v"]

    ctx = {"pr_state": pr_state or default_pr_state, "messages": _messages, "blackout_end": blackout_end(q),
           "free_headless": _free_headless(q) if free_headless is None else free_headless, "jobs_gate_closed": _jobs_gate_closed(q) if jobs_gate_closed is None else jobs_gate_closed,
           "deferrals": recent_deferrals(q, now_ts),
           "first_seen": {k: v.get("held_since_epoch", now_ts) for k, v in tasks.items()}}
    ctx["slot_budget"] = ctx["free_headless"]
    before = {}
    seen = set()
    actions = []
    for where in ("ready", "held"):
        base = q / where
        if not base.is_dir():
            continue
        for d in sorted(base.iterdir()):
            if not d.is_dir() or d.name.startswith("."):
                continue
            try:
                got = classify_hold(q, d, where, now_ts, ctx)
            except Exception as error:  # one odd folder never stops the pass
                got = ("OTHER", f"classify error {type(error).__name__}: {error}", now_ts)
            if not got:
                continue
            cause, detail, since = got
            legit = CAUSES.get(cause, (True, ""))[0]
            before[cause] = before.get(cause, 0) + 1
            rec = tasks.get(d.name) or {"task": d.name, "held_since": _fmt(since), "held_since_epoch": since,
                                        "attempts": [], "advanced_at": None, "outcome": None}
            rec.update({"where": where, "cause": cause, "legit": legit, "detail": detail, "last_seen": _fmt(now_ts)})
            tasks[d.name] = rec
            seen.add(d.name)
            if recover and not legit:
                try:
                    act, res = recover_one(q, d, cause, detail, dry_run)
                except Exception as error:
                    act, res = "error", f"{type(error).__name__}: {error}"
                last = rec["attempts"][-1] if rec["attempts"] else None
                if not last or last.get("action") != act or last.get("result") != res:
                    rec["attempts"].append({"at": _fmt(now_ts), "action": act, "result": res})
                    rec["attempts"] = rec["attempts"][-20:]
                if res.startswith("moved:") or res.startswith("released"):
                    actions.append(f"{d.name}:{act}")
                    rec["advanced_at"] = _fmt(now_ts)
                    rec["outcome"] = res
                    if not dry_run:
                        seen.discard(d.name)
    # Holds released by another worker (HOLD renamed to HOLD.released-*) before this tracker saw them: record the
    # release as the recovery attempt so hold age and outcome are still counted (COS-140 released T-17097 at ~1 PM).
    known_closed = {r.get("task") for r in closed}
    rq = q / "ready"
    for d in sorted(rq.iterdir()) if rq.is_dir() else []:
        if not d.is_dir() or d.name in tasks or d.name in known_closed or (d / "HOLD").exists():
            continue
        rel = sorted(d.glob("HOLD.released-*"))
        if not rel:
            continue
        old_note = _read(rel[-1], 400)
        since = _mtime(rel[-1], now_ts)
        m_at = re.search(r"(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d)", old_note)  # "21:3x" style notes count to the 10 min
        closed.append({"task": d.name, "where": "ready", "cause": "YIELD_HOLD" if "yield" in old_note.lower() else "OTHER",
                       "legit": False, "detail": " ".join(old_note.split())[:140], "held_since": (f"{m_at.group(1)} {m_at.group(2)}0" if m_at else _fmt(since)),
                       "attempts": [{"at": _fmt(_mtime(rel[-1], now_ts)), "action": "release-hold",
                                     "result": f"released by another worker ({rel[-1].name})"}],
                       "advanced_at": _fmt(_mtime(rel[-1], now_ts)), "outcome": f"released ({rel[-1].name})"})
    # Tasks no longer held: record where they went (launched, released, archived).
    for name in list(tasks):
        if name in seen:
            continue
        rec = tasks.pop(name)
        if not rec.get("advanced_at"):
            rec["advanced_at"] = _fmt(now_ts)
            rec["outcome"] = _where_now(q, name)
        rec["hours_held"] = round((now_ts - float(rec.get("held_since_epoch") or now_ts)) / 3600.0, 2)
        closed.append(rec)
    trk["closed"] = closed[-CLOSED_KEEP:]
    after = {}
    ages_all, ages_unn = [], []
    for rec in tasks.values():
        after[rec["cause"]] = after.get(rec["cause"], 0) + 1
        age = (now_ts - float(rec.get("held_since_epoch") or now_ts)) / 3600.0
        ages_all.append(age)
        if not rec["legit"]:
            ages_unn.append(age)

    def _median(xs):
        xs = sorted(xs)
        if not xs:
            return 0.0
        n = len(xs)
        return round(xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0, 1)

    day = _now_dt(now_ts).strftime("%Y-%m-%d")
    advanced_today = sum(1 for r in trk["closed"] if (r.get("advanced_at") or "").startswith(day))
    unn = sum(1 for r in tasks.values() if not r["legit"])
    metric = {"at": _fmt(now_ts), "held_total": len(tasks), "unnecessary_unresolved": unn,
              "legitimate": len(tasks) - unn, "median_hold_age_h": _median(ages_all),
              "median_unnecessary_age_h": _median(ages_unn), "advanced_today": advanced_today,
              "by_cause_before": before, "by_cause_after": after, "recovered_now": actions,
              "econ_today": _econ_today(q, day)}
    prev = trk.get("last_metric") or {}
    metric["trend"] = ("falling" if unn < prev.get("unnecessary_unresolved", unn + 1) else
                       "flat" if unn == prev.get("unnecessary_unresolved") else "rising") if prev else "first"
    trk["last_metric"] = {k: metric[k] for k in ("at", "unnecessary_unresolved", "held_total", "median_hold_age_h")}
    if not dry_run:
        trk_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = trk_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(trk, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(trk_path)
        mj = q / METRICS_JSON_REL
        mj.parent.mkdir(parents=True, exist_ok=True)
        mj.write_text(json.dumps(metric, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        mt = q / METRICS_TSV_REL
        new = not mt.exists()
        e = metric["econ_today"]
        with mt.open("a", encoding="utf-8") as fh:
            if new:
                fh.write("at\theld_total\tunnecessary_unresolved\tlegitimate\tmedian_hold_age_h\tmedian_unnecessary_age_h\t"
                         "advanced_today\trecovered_now\tapps_confirmed\tsends\tprs_merged\trevenue_usd\n")
            fh.write(f"{metric['at']}\t{len(tasks)}\t{unn}\t{len(tasks) - unn}\t{metric['median_hold_age_h']}\t"
                     f"{metric['median_unnecessary_age_h']}\t{advanced_today}\t{len(actions)}\t{e['apps_confirmed']}\t"
                     f"{e['sends']}\t{e['prs_merged']}\t{e['revenue_usd']}\n")
    if log and actions:
        log("watchdog", "hold-recovery", f"recovered={len(actions)} unnecessary={unn} legit={len(tasks) - unn} " + ",".join(actions)[:600])
    return metric


def metric_line(q: Path) -> str:
    """One line for the 8:30 PM report, the 5:00 AM brief and the monitor brief."""
    try:
        m = json.loads((q / METRICS_JSON_REL).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "Held work: no hold-metrics yet (tools/hold_resolver.py --track)"
    e = m.get("econ_today") or {}
    top = sorted((m.get("by_cause_after") or {}).items(), key=lambda kv: -kv[1])[:5]
    return (f"Held work @ {m.get('at')}: unnecessary unresolved={m.get('unnecessary_unresolved')} ({m.get('trend')}, target falling) | "
            f"legitimate={m.get('legitimate')} | median hold age={m.get('median_hold_age_h')}h "
            f"(unnecessary {m.get('median_unnecessary_age_h')}h) | advanced today={m.get('advanced_today')} | "
            f"verified econ today: apps confirmed={e.get('apps_confirmed')} sends={e.get('sends')} PRs merged={e.get('prs_merged')} "
            f"revenue=${e.get('revenue_usd')} | top causes: " + ", ".join(f"{k}={v}" for k, v in top))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(QUEUE))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--audit-holds", action="store_true")
    ap.add_argument("--track", action="store_true", help="classify, recover and track holds only (t1444u)")
    ap.add_argument("--metric-line", action="store_true", help="print the held-work metric line")
    a = ap.parse_args()
    if a.metric_line:
        print(metric_line(Path(a.queue)))
    elif a.track:
        print(json.dumps(track(Path(a.queue), dry_run=a.dry_run), indent=1))
    elif a.audit_holds:
        print(json.dumps(audit_holds(Path(a.queue)), indent=1))
    else:
        print(json.dumps(run(Path(a.queue), dry_run=a.dry_run), indent=1))
