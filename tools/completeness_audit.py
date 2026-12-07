#!/usr/bin/env python3
"""Continuous completeness audit (Rodney t1784u, Nov 30 2026). Zero AI in the audit itself.

Why: Rodney asked for confidence that nothing important is forgotten, even when he does not ask. Instinct
accepted oversight but has no Mac Mini, Codex, Task Board or repo connection; it can only talk through its
iMessage thread. So the audit is owned on the Mini (this module, run by operating_loop.py every tick and
throttled here; remediation tickets go to the Codex headless lane), a different model (Claude via
`claude -p`) independently verifies every resolution against raw evidence, and Instinct adds supplementary
oversight through the existing iMessage thread (imsg_send.sh out, agent_auto_answer.py tick in).

Categories (each detector reads existing Agent OS records only; no new store besides this module's state):
  inbound      important inbound mail with no follow-through (email-reply-sla.tsv) and agent questions that
               auto-answer escalated in the last day (dispatch/agent-auto-answer.tsv)
  commitments  unanswered LinkedIn conversations past SLA (linkedin-reply-sla.tsv) and agent handoffs
               (handoffs/sent.tsv) still open after 24 h with no result
  unrecorded   RESULT.md STATUS: SUCCESS with no Status row staged in pending-board-update.tsv
  stalled      VALUE A/B tickets in ready/ with no file change for 72 h
  repeated     postmortem lessons reopened or recurring with no guard test (state/postmortems.jsonl)
  ownerless    ready/ tickets with no valid LANE (owner), no Board row, or a HOLD with no reason or date
  external     t1820u: open external outcomes (state/open_outcomes.json) that need a next action: canceled
               events, declined invites, counterparty responses, requests unanswered past follow-up, closes
               without verified evidence; MEETINGS.tsv CANCELED/DECLINED rows with no tracked next action
  human_threads t1855u: real-person scheduling/reconnect/intro threads in Gmail that no ledger owns (we sent last and
               nobody answered for 4+ days, or a person wrote last and we have not answered for 24+ h); see
               tools/human_thread_audit.py (scan / backfill --write)
  coverage     t1820u: freshness and coverage are separate; a channel is fully_audited only when fresh AND read
               thread-by-thread within its window (det_coverage -> one coverage_gap finding)

Flow per finding: detect -> assign (auto-fix when the fix is deterministic and local, else a lint-clean
ready/ ticket with owner + next action, or an Instinct line for LinkedIn items) -> resolved -> independent
verification (deterministic re-derivation from the raw source, then a Claude verdict) -> verified.
Records: state/completeness-audit.json (finding status), events.log (completeness-* events),
pending-board-update.tsv (keyed rows), state/postmortem-hook.json learning metrics.

Never sends email or messages to humans. Instinct briefs carry no local paths (imsg_send.sh policy also checks).

  completeness_audit.py [--queue Q] scan [--json]          # detect only, change nothing
  completeness_audit.py [--queue Q] tick [--force] [--no-model] [--no-stage]
  completeness_audit.py [--queue Q] verify [--fp CA-..] [--no-model]
  completeness_audit.py [--queue Q] recheck --fp CA-..     # exit 0 when the condition has cleared
  completeness_audit.py [--queue Q] instinct-brief [--send]
  completeness_audit.py [--queue Q] metrics
  completeness_audit.py [--queue Q] channels [--json]                     # freshness + coverage per channel
  completeness_audit.py [--queue Q] coverage --channel C --level L [--detail D] [--evidence E]
  completeness_audit.py [--queue Q] outcomes [--json]                     # open external outcomes
  completeness_audit.py [--queue Q] outcome-add --json '{...}'
  completeness_audit.py [--queue Q] outcome-observe --id ID --json '{event}'
  completeness_audit.py [--queue Q] outcome-close --id ID --status closed_verified|closed_by_rodney --evidence E
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
STATE_REL = "state/completeness-audit.json"
INSTINCT = "+15555550101"
SCAN_EVERY_S = 30 * 60
BRIEF_EVERY_S = 20 * 3600
UNRECORDED_DAYS = 7
STALL_H = 72
SLA_H = 24
TICKET_CAP_TICK = 2
TICKET_CAP_DAY = 8
VERIFY_CAP_TICK = 2
AUTO_CAP_TICK = 5
OUTBOX_STALE_H = 12
LANES = {"headless", "screen", "cloud", "browser-parallel", "gemini", "claude"}
LANE_OWNER = {"headless": "Codex", "cloud": "Codex", "claude": "Claude", "gemini": "Gemini",
              "screen": "Codex (screen lane)", "browser-parallel": "Codex (agent browser)"}
CATEGORIES = ("inbound", "commitments", "unrecorded", "stalled", "repeated", "ownerless", "sources", "external", "coverage")
# t1807u Reflexion: why each kind of responsibility gets missed, i.e. the upstream decision point to fix.
ROOT_CAUSE = {
    "inbound": "important inbound mail or an agent question had no owner at arrival (email_reply_sla / agent_auto_answer routing)",
    "commitments": "a promised reply or open handoff had no follow-up owner or timer (linkedin_reply_sla / handoffs)",
    "unrecorded": "an outcome landed but its Board write was not staged at the moment of success (board-after-outcome rule)",
    "stalled": "a high-value ticket sat in ready/ without dispatch priority or a live blocker owner (dispatch rank)",
    "repeated": "a lesson recurred without a guard test at the decision point (postmortem soak/guard)",
    "ownerless": "a ticket was staged without LANE, Board row or HOLD reason (stage_lint at staging time)",
    "learning": "the learning loop itself had a gap: lessons that cannot be retrieved, outcomes passed without independent "
                "evidence, send records Gmail contradicts, or retries that never changed strategy (Reflexion t1809u)",
    "sources": "a monitored channel stopped producing live reads and the audit counted its silence as zero obligations "
               "(source_freshness per-source liveness, COS-224)",
    "external": "an initial action (send, submit, invite) was treated as the outcome, or an external state change "
                "(canceled event, declined invite, counterparty response, unanswered request) had no next-action trigger "
                "(open_outcomes / det_external_state, t1820u)",
    "coverage": "a fresh heartbeat, message list or local artifact was reported as a full channel audit; freshness and "
                "coverage were conflated (channel_report / det_coverage, t1820u)",
}
UPSTREAM_EVERY = 5  # every N evaluated recoveries in one category, stage one fix for the upstream decision point
APPROVAL = ("Example Owner (t1784u, Nov 30 2026: completeness audit findings automatically become actionable "
            "work for the relevant specialist, verified independently, no forwarding through Rodney)")
PATHISH = re.compile(r"(/Users/|/home/|~/|file://|agent-queue/)")
CLOSED_SLA = {"replied", "closed", "done", "no-action", "sent", "resolved", "covered", "skip", "flagged", "no action"}
AUDIT_RE = re.compile(r"^\s*AUDIT\s+(FINDING|OK|VERIFIED|REJECTED)\b[:\s-]*(.*)$", re.I | re.S)
FP_RE = re.compile(r"\bCA-[0-9a-f]{10}\b")


# ---------------------------------------------------------------- small helpers
def now_et(now: float | None = None) -> dt.datetime:
    return dt.datetime.fromtimestamp(time.time() if now is None else float(now), ET)


def stamp(now: float | None = None) -> str:
    return now_et(now).strftime("%Y-%m-%d %H:%M:%S")


def fingerprint(cat: str, subject: str) -> str:
    return "CA-" + hashlib.sha1(f"{cat}|{subject}".encode()).hexdigest()[:10]


def _read(p: Path, n: int | None = None) -> str:
    try:
        t = Path(p).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return t if n is None else t[:n]


def _first_line(p: Path) -> str:
    t = _read(p, 400).lstrip()
    return t.splitlines()[0].strip() if t else ""


def _event(q: Path, event: str, detail: str, now: float | None = None) -> None:
    try:
        with (Path(q) / "events.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp(now)} ET\tcompleteness-audit\t{event}\t{' '.join(str(detail).split())[:400]}\n")
    except OSError:
        pass


def load_state(q: Path) -> dict:
    try:
        st = json.loads(_read(Path(q) / STATE_REL) or "{}")
    except json.JSONDecodeError:
        st = {}
    st.setdefault("findings", {})
    st.setdefault("metrics", {})
    return st


def save_state(q: Path, st: dict) -> None:
    p = Path(q) / STATE_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(".completeness-audit.tmp")
    tmp.write_text(json.dumps(st, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(p)


def _bump(st: dict, name: str, n: int = 1) -> None:
    m = st.setdefault("metrics", {})
    m[name] = int(m.get(name, 0)) + n
    day = now_et().strftime("%Y-%m-%d")
    d = m.setdefault("by_day", {}).setdefault(day, {})
    d[name] = int(d.get(name, 0)) + n
    for old in sorted(m["by_day"])[:-30]:
        m["by_day"].pop(old, None)


def _tsv(p: Path) -> list[dict]:
    try:
        with open(p, encoding="utf-8", errors="replace", newline="") as fh:
            return [r for r in csv.DictReader(fh, delimiter="\t")]
    except OSError:
        return []


def _hours_since(text: str, now: float) -> float | None:
    m = re.match(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?)", (text or "").strip())
    if not m:
        return None
    raw = m.group(1)
    fmt = "%Y-%m-%d %H:%M:%S" if raw.count(":") == 2 else "%Y-%m-%d %H:%M"
    try:
        t = dt.datetime.strptime(raw, fmt).replace(tzinfo=ET).timestamp()
    except ValueError:
        return None
    return (now - t) / 3600


def board_status(q: Path) -> dict:
    """task id -> latest staged Status value (pending-board-update.tsv, keyed rows)."""
    return board_status_file(Path(q) / "pending-board-update.tsv")


def board_status_file(path: Path) -> dict:
    out: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                p = line.rstrip("\n").split("\t")
                if len(p) >= 6 and p[4] == "Status":
                    out[p[0].strip()] = p[5].strip()
                    out[p[3].strip()] = p[5].strip()
    except OSError:
        pass
    return out


def board_cache_ids(q: Path) -> set:
    try:
        d = json.loads(_read(Path(q) / "state" / "board-ids-cache.json") or "{}")
    except json.JSONDecodeError:
        return set()
    ids = d.get("ids") if isinstance(d, dict) else d
    return set(ids or [])


BOARD_ROW_RE = re.compile(r"(?im)^\s*(?:[-*]\s*)?(?:\*\*)?Board row(?:\*\*)?\s*:?\s*`?(T-[0-9]+)\b")


def board_id(folder: Path) -> str | None:
    for name in ("BOARD_ID", "BOARD_ID.md", "APPROVED", "TASK.md"):
        t = _read(folder / name, 6000)
        if not t:
            continue
        if name == "BOARD_ID" and re.fullmatch(r"T-\d+", t.strip()):
            return t.strip()
        m = BOARD_ROW_RE.search(t)
        if m:
            return m.group(1)
    m = re.match(r"(T-\d+)", folder.name)
    return m.group(1) if m else None


def _latest_mtime(folder: Path) -> float:
    best = 0.0
    try:
        best = folder.stat().st_mtime
        for p in folder.iterdir():
            try:
                best = max(best, p.stat().st_mtime)
            except OSError:
                pass
    except OSError:
        pass
    return best


def _dirs(base: Path) -> list[Path]:
    try:
        return sorted(p for p in base.iterdir() if p.is_dir())
    except OSError:
        return []


def _home(q: Path) -> Path:
    return Path(q).resolve().parent


# ---------------------------------------------------------------- detectors
def _f(cat, subject, title, owner, next_action, evidence, auto=None, value="B", lane="headless", instinct=False):
    return {"fp": fingerprint(cat, subject), "cat": cat, "subject": subject, "title": title[:180],
            "owner": owner, "next_action": next_action, "evidence": [str(e)[:300] for e in evidence if e],
            "auto": auto, "value": value, "lane": lane, "instinct": instinct}


def det_inbound(q: Path, now: float, deep: bool = False) -> list[dict]:
    out = []
    for r in _tsv(Path(q) / "email-reply-sla.tsv"):
        status = (r.get("status") or "").strip().lower()
        if status in CLOSED_SLA or (r.get("our_last_reply") or "").strip():
            continue
        try:
            wait = float(r.get("waiting_hours") or 0)
        except ValueError:
            wait = 0
        deadline = (r.get("kind") or "") == "deadline"
        if wait < SLA_H and not (deadline and wait > 0):  # t1818u: deadline offers are findings immediately
            continue
        notes = f"{r.get('route','')} {r.get('notes','')}"
        if re.search(r"staged T-\d+", notes):
            continue
        rodney = re.search(r"rodney", notes, re.I) or (r.get("owner") or "").lower().startswith("rodney")
        owner = "Needs Rodney list (morning Mini prep)" if rodney else (
            "Launch Lead outreach send lane" if (r.get("kind") or "") == "economic" else "Jobs specialist")
        subj = r.get("thread_id") or f"{r.get('email')}|{r.get('subject')}"
        out.append(_f("inbound", f"email:{subj}",
                      f"Email from {r.get('person') or r.get('email')} ({r.get('company')}) waiting {wait:.0f} h: {r.get('subject','')[:80]}",
                      owner,
                      "Read the thread and decide under standing rules: if a reply is owed, write the draft into proposed_reply in "
                      "email-reply-sla.tsv and mark the row ready for the owner's send lane; if none is owed, record no-action with the "
                      "reason. Do not send or enqueue an email from this ticket.",
                      [f"email-reply-sla.tsv status={status} waiting_hours={wait:.1f} thread={r.get('thread_id','')}"],
                      value="A"))
    rows = _tsv(Path(q) / "dispatch" / "agent-auto-answer.tsv")
    pending = []
    for r in rows:
        if (r.get("action") or "").strip() != "escalate":
            continue
        h = _hours_since(r.get("answered_at_et") or "", now)
        if h is None or h > 24 or h < 1:
            continue
        later = [x for x in rows if (x.get("handle") == r.get("handle") and (x.get("action") or "").startswith("answer")
                                      and (x.get("answered_at_et") or "") > (r.get("answered_at_et") or ""))]
        if not later:
            pending.append(f"row {(r.get('rowid') or '').strip()} ({h:.0f} h)")
    if pending:
        out.append(_f("inbound", "agentq:escalated-24h",
                      f"{len(pending)} Instinct/Dots questions escalated in the last 24 h with no standing-rule answer on record",
                      "Grok coordinator",
                      "Answer each from standing rules or a proven lesson (postmortem.py retrieve) through the existing Instinct "
                      "thread, and add the missing rule to TASK_RULES.md so agent_auto_answer covers it next time.",
                      [f"dispatch/agent-auto-answer.tsv action=escalate: {', '.join(pending[:8])}", f"count={len(pending)}"],
                      value="B"))
    return out


def det_commitments(q: Path, now: float, deep: bool = False) -> list[dict]:
    out = []
    for r in _tsv(Path(q) / "linkedin-reply-sla.tsv"):
        status = (r.get("status") or "").strip().lower()
        if status in CLOSED_SLA or (r.get("our_last_reply") or "").strip():
            continue
        try:
            wait = float(r.get("waiting_hours") or 0)
        except ValueError:
            wait = 0
        notes = r.get("notes") or ""
        if wait < SLA_H or re.search(r"staged T-\d+|no-action|flag only|flagged|no-go", notes, re.I):
            continue
        out.append(_f("commitments", f"linkedin:{r.get('conversation_key') or r.get('person')}",
                      f"LinkedIn: {r.get('person')} ({r.get('company')}) waiting {wait:.0f} h with no reply",
                      r.get("owner") or "Instinct",
                      "Reply or book under the LinkedIn reply rule, or record no-action with a reason in linkedin-reply-sla.tsv.",
                      [f"linkedin-reply-sla.tsv status={status} waiting_hours={wait:.1f}", r.get("link", "")],
                      value="A", instinct=True))
    sent = [l.rstrip("\n").split("\t") for l in _read(Path(q) / "handoffs" / "sent.tsv").splitlines() if l.strip()]
    if sent:
        closed = set()
        for base in ("completed", "ready", "held", "failed", "superseded", "cancelled", "canceled", "parked"):
            for d in _dirs(Path(q) / base):
                if base != "ready" or (d / "RESULT.md").exists():
                    m = re.match(r"(T-\d+)", d.name)
                    if m:
                        closed.add(m.group(1))
        for d in _dirs(_home(q)):
            m = re.match(r"(T-\d+)", d.name)
            if m and (d / "RESULT.md").exists():
                closed.add(m.group(1))
        window = 7 * 24 if not deep else 30 * 24
        open_by_agent: dict[str, list[str]] = {}
        for vals in sent:
            if len(vals) < 7 or (vals[6] or "").strip().lower() != "sent":
                continue
            h = _hours_since(vals[0], now)
            tid = (vals[1] or "").strip()
            if h is None or h < 24 or h > window or not tid or tid in closed:
                continue
            open_by_agent.setdefault((vals[2] or "agent").strip().title(), []).append(f"{tid} ({vals[4][:40]}, {h:.0f} h)")
        for agent, items in sorted(open_by_agent.items()):
            out.append(_f("commitments", f"handoffs-open:{agent.lower()}",
                          f"{len(items)} {agent} handoffs open over 24 h with no DONE report or result",
                          agent,
                          f"Get {agent}'s DONE report for each, or close each handoff with its real outcome and stage the Board row.",
                          [f"handoffs/sent.tsv status=sent: {'; '.join(items[:5])}", f"count={len(items)}"],
                          value="B", instinct=(agent == "Instinct")))
    return out


TERMINAL = {"done", "completed", "cancelled", "canceled"}


def det_unrecorded(q: Path, now: float, deep: bool = False) -> list[dict]:
    """Per item: a Board-approved queue ticket (completed/, ready/, held/) that finished SUCCESS with no Done row,
    or any task whose staged Board Status is still open (Ready/In Progress/On Hold) after RESULT SUCCESS (a stale
    Board record). Lane runs under ~/T-* that never staged any Board row are one aggregate finding for Mini Ops."""
    out = []
    status = board_status(q)
    days = UNRECORDED_DAYS if not deep else 30
    seen = set()
    lane_backlog = []
    roots = [("queue", Path(q) / b) for b in ("completed", "ready", "held")]
    roots += [("home", d) for d in _dirs(_home(q)) if re.match(r"T-\d+", d.name)]
    for kind, item in roots:
        folders = [item] if kind == "home" else _dirs(item)
        for d in folders:
            r = d / "RESULT.md"
            if not r.is_file() or not _first_line(r).startswith("STATUS: SUCCESS"):
                continue
            try:
                age_h = (now - r.stat().st_mtime) / 3600
            except OSError:
                continue
            if age_h > days * 24 or age_h < 0.5:
                continue
            bid = board_id(d)
            if not bid or bid in seen:
                continue
            seen.add(bid)
            staged = status.get(bid, "")
            if staged.lower() in TERMINAL:
                continue
            local = board_status_file(d / "pending-board-update.tsv")
            if local.get(bid, "").lower() in TERMINAL | {"blocked", "failed"}:
                continue  # task-local keyed rows are drained by google_outbox; already recorded
            if kind == "home" and not staged:
                lane_backlog.append(bid)
                continue
            verified = _first_line(d / "VERIFIED.md").startswith("VERDICT: PASS")
            auto = "stage-done-row" if verified else None
            why = f"Board still says {staged}" if staged else "no Board Status row was ever staged"
            out.append(_f("unrecorded", f"board:{bid}",
                          f"{bid} finished SUCCESS{' and VERIFIED PASS' if verified else ''} {age_h:.0f} h ago but {why}",
                          "Mini board-sync (Codex)",
                          "Stage the keyed Done row (Title, Status, Done at, Result) in pending-board-update.tsv" if auto else
                          "Confirm the result is real (VERIFY.sh), then stage the keyed Done row; if it is not real, stage Blocked with the reason.",
                          [f"{d.parent.name}/{d.name}/RESULT.md first line STATUS: SUCCESS",
                           "VERIFIED.md VERDICT: PASS" if verified else "VERIFIED.md absent or not PASS",
                           f"pending-board-update.tsv Status for {bid}: {staged or 'none'}"],
                          auto=auto, value="B"))
            out[-1]["folder"] = str(d)
            out[-1]["board_id"] = bid
    ops = []
    for line in _read(Path(q) / "dispatch" / "google-outbox.jsonl").splitlines():
        try:
            ops.append(float(json.loads(line).get("queued_at") or 0))
        except (ValueError, AttributeError):
            continue
    ops = [t for t in ops if t > 0]
    if ops and (now - min(ops)) / 3600 > OUTBOX_STALE_H:
        oldest_h = (now - min(ops)) / 3600
        out.append(_f("unrecorded", "board:google-outbox-backlog",
                      f"{len(ops)} Board/Sheet writes waiting in the google outbox; oldest queued {oldest_h:.0f} h ago, so finished work is not reaching the Board",
                      "Mini Ops (Codex)",
                      "Find why google_outbox flush drains about one op a minute with failures and clear the backlog through the same "
                      "keyed ops (no direct Board edits); add a regression test for the cause.",
                      [f"dispatch/google-outbox.jsonl pending={len(ops)} oldest_h={oldest_h:.0f}"], value="A"))
    if lane_backlog:
        out.append(_f("unrecorded", "board:lane-run-backlog",
                      f"{len(lane_backlog)} lane runs under ~/T-* finished SUCCESS in the last {days} days with no Board row staged anywhere",
                      "Mini Ops (Codex)",
                      "Decide which lane-run kinds belong on the Board (generated scout and hunt slices may not); for those that do, "
                      "make the lane runner stage board_task_update.py --event done at completion and add a regression test.",
                      [f"examples: {', '.join(lane_backlog[:5])}", f"count={len(lane_backlog)}"], value="C"))
    return out


def det_stalled(q: Path, now: float, deep: bool = False) -> list[dict]:
    out = []
    for d in _dirs(Path(q) / "ready"):
        value = _read(d / "VALUE").strip()
        if value not in {"A", "B"} or (d / "RESULT.md").exists():
            continue
        nb = _read(d / "NOT_BEFORE").strip()
        if nb:
            try:
                if dt.datetime.strptime(nb, "%Y-%m-%d %H:%M").replace(tzinfo=ET).timestamp() > now:
                    continue
            except ValueError:
                pass
        idle_h = (now - _latest_mtime(d)) / 3600
        if idle_h < STALL_H:
            continue
        lane = _read(d / "LANE").strip()
        hold = _read(d / "HOLD", 300).strip()
        out.append(_f("stalled", f"ticket:{d.name}",
                      f"VALUE {value} ticket {d.name[:70]} unchanged {idle_h:.0f} h{' (HOLD: ' + hold[:60] + ')' if hold else ''}",
                      LANE_OWNER.get(lane, "Mini Ops (Codex)"),
                      "Resume it on its lane or re-route it to a lane that can do it (capability_routes). Cancel only when it is "
                      "superseded, with the reason recorded; never cancel a HOLD that waits on a named external gate.",
                      [f"ready/{d.name} VALUE={value} LANE={lane or 'none'} idle_h={idle_h:.0f}",
                       f"HOLD={hold[:120]}" if hold else ""], value="B"))
    return out


def det_repeated(q: Path, now: float, deep: bool = False) -> list[dict]:
    out = []
    try:
        import postmortem as pm
        rows = pm.load_latest(q)
    except Exception:
        return out
    window = (30 if deep else 7) * 24
    for o in rows:
        status = o.get("status") or ""
        rc = int(o.get("recurrence_count") or 0)
        if not (status == "reopened" or (rc >= 2 and status in {"open", "reopened"})):
            continue
        if (o.get("guard_test") or "").strip():
            continue
        h = _hours_since((o.get("opened_at") or "").replace("T", " "), now)
        if h is None or h > window:
            continue
        out.append(_f("repeated", f"pm:{o.get('signature') or o.get('id')}",
                      f"Repeated mistake {o.get('id')} ({o.get('component','')[:50]}): {o.get('symptom','')[:80]}",
                      "Mini Ops (Codex)",
                      "Fix the execution or routing logic that let it recur and add a regression guard test (postmortem guard_test).",
                      [f"postmortems.jsonl {o.get('id')} status={status} recurrence_count={rc} guard_test=none"], value="B"))
    return out


def det_ownerless(q: Path, now: float, deep: bool = False) -> list[dict]:
    out = []
    for d in _dirs(Path(q) / "ready"):
        if (d / "RESULT.md").exists():
            continue
        issues = []
        lane = _read(d / "LANE").strip()
        if lane not in LANES:
            issues.append(f"no owner lane (LANE={lane or 'missing'})")
        task = _read(d / "TASK.md", 20000)
        if not task.strip():
            issues.append("no TASK.md next action")
        elif d.name.startswith("T-") and not BOARD_ROW_RE.search(task):
            issues.append("no Board row")  # coordinator tickets (BTO-*, OS-*) are owned in chat, not on the Board
        hold = d / "HOLD"
        if hold.exists() and len(_read(hold).strip()) < 10 and not _read(d / "NOT_BEFORE").strip():
            issues.append("HOLD with no reason and no follow-up date")
        if not issues:
            continue
        out.append(_f("ownerless", f"ticket:{d.name}",
                      f"{d.name[:70]}: {'; '.join(issues)}",
                      "Mini Ops (Codex)",
                      "Add the missing owner lane, Board row, next action or follow-up date (stage_lint.py clean). Never cancel, move "
                      "or rewrite a ticket another agent is working; only fill in the missing fields.",
                      [f"ready/{d.name}: {'; '.join(issues)}"], value="C"))
    return out


LEARN_UNVERIFIED_MIN = 20      # PASS verdicts in 48 h before a work type's evidence gap counts
LEARN_UNVERIFIED_SHARE = 0.8   # share of those PASS verdicts with no independent outcome evidence
LEARN_DEFER_LOOP = 25          # deferrals of one ticket with no strategy change


def det_learning(q: Path, now: float, deep: bool = False) -> list[dict]:
    """Rodney t1809u: the learning loop diagnoses itself. Each finding becomes Codex work through the normal
    completeness pipeline (ticket, recheck, separate verifier, reflect) without waiting for Rodney."""
    out = []
    q = Path(q)
    try:
        import postmortem as pm
        bad = []
        for les in pm.lessons(q):
            if les.get("loop_key"):
                continue   # recovery-loop records too generic to route are stored for search on purpose
            rx = str(les.get("applies_to") or "").strip()
            if not rx or pm._rx(rx) is None:
                bad.append(str(les.get("id")))
        if bad:
            out.append(_f("learning", "learning:unretrievable-lessons",
                          f"{len(bad)} active lesson(s) can never be retrieved (no usable applies_to)", "Mini Ops (Codex)",
                          "Derive a precise applies_to (and exceptions_rx when needed) for each lesson from its own incident evidence; "
                          "check that the incident's situation matches and unrelated live TASK.md files do not (see "
                          "work/t1809u/apply_backfill.py for the method), then re-add the lesson with tools/postmortem.py.",
                          [f"lessons without applies_to: {', '.join(bad[:12])}"], value="B"))
    except Exception:  # noqa: BLE001
        pass
    try:   # send records Gmail contradicts (tools/gmail_sent_verify.py audit)
        st = json.loads((q / "state" / "gmail-sent-audit.json").read_text(encoding="utf-8"))
        for mid, state in (st.get("decided") or {}).items():
            if state not in ("invalid", "unconfirmed"):
                continue
            rows = [r for r in _tsv(q / "sent-ledger.tsv") if (r.get("gmail_message_id") or "").lower() == mid]
            task = (rows[0].get("task") if rows else "") or ""
            to = (rows[0].get("to") if rows else "") or ""
            # cleared once Gmail verified a later send for the same task and recipient
            later = [r for r in _tsv(q / "sent-ledger.tsv") if task and r.get("task") == task and r.get("to") == to
                     and r.get("status") == "sent" and (st.get("decided") or {}).get((r.get("gmail_message_id") or "").lower()) == "verified"]
            if later:
                continue
            out.append(_f("learning", f"learning:send-unverified:{mid}",
                          f"Send recorded for {task or 'a task'} to {to or '?'} is not in Gmail Sent ({state})", "Mini Ops (Codex)",
                          "The recorded send is contradicted by Gmail (tools/gmail_sent_verify.py). Find why the record was written "
                          "(sender path, wrong id), make sure the real message goes out through the existing authorized send path "
                          "under its existing approval (no new copy, no new recipients), and confirm it with gmail_sent_verify.py verify.",
                          [f"sent-ledger gmail_message_id={mid} task={task} to={to} audit={state}"], value="A"))
    except (OSError, ValueError):
        pass
    try:   # outcomes passed without independent evidence (dispatch/task_states.tsv)
        cutoff = dt.datetime.fromtimestamp(now - 48 * 3600, ET).isoformat()
        by_wt: dict = {}
        names = {}
        for base in (q / "completed", q / "ready", q / "failed", _home(q)):
            try:
                for nm in os.listdir(base):
                    m = re.match(r"(T-\d+)", nm)
                    if m:
                        names.setdefault(m.group(1), nm)
            except OSError:
                pass
        for r in _tsv(q / "dispatch" / "task_states.tsv"):
            if r.get("verdict") != "PASS" or (r.get("launched") or "") < cutoff:
                continue
            wt = r.get("work_type") or "generic"
            row = by_wt.setdefault(wt, {"n": 0, "unv": 0, "fam": {}})
            row["n"] += 1
            if (r.get("independently_verified") or "") != "yes":
                row["unv"] += 1
                import postmortem as _pm
                fam = _pm.task_family(names.get(r.get("task_id") or "", r.get("key") or ""))
                row["fam"][fam] = row["fam"].get(fam, 0) + 1
        for wt, row in by_wt.items():
            if row["n"] >= LEARN_UNVERIFIED_MIN and row["unv"] / row["n"] >= LEARN_UNVERIFIED_SHARE:
                top = sorted(row["fam"].items(), key=lambda kv: -kv[1])[:6]
                out.append(_f("learning", f"learning:unverified-outcomes:{wt}",
                              f"{row['unv']}/{row['n']} '{wt}' PASS verdicts in 48 h had no independent outcome evidence", "Mini Ops (Codex)",
                              "Add an independent outcome check in tools/verify_gate.py for the largest task families below "
                              "(external read-back, receipt, live state or ledger match), with a regression test, so a runner's "
                              "claim alone stops passing. Start with the top family.",
                              [f"work_type={wt} pass={row['n']} unverified={row['unv']}",
                               "top families: " + ", ".join(f"{k or '?'}={v}" for k, v in top)], value="B"))
    except Exception:  # noqa: BLE001
        pass
    for d in _dirs(q / "ready"):   # retry loops that never changed strategy
        try:
            n = int(_read(d / "DEFER_COUNT").strip() or 0)
        except ValueError:
            n = 0
        if n < LEARN_DEFER_LOOP or (d / "LEARNED_ROUTE.md").exists() or (d / "LANE.original").exists():
            continue
        out.append(_f("learning", f"learning:retry-loop:{d.name}",
                      f"{d.name[:70]} deferred {n} times with no change of strategy", "Mini Ops (Codex)",
                      "Read the deferral reasons, then change the approach (route, lane, inputs) or close the ticket with the reason "
                      "recorded. Do not let it requeue again unchanged.",
                      [f"ready/{d.name} DEFER_COUNT={n} LANE={_read(d / 'LANE').strip() or 'none'}"], value="B"))
    return out


def det_sources(q: Path, now: float, deep: bool = False) -> list[dict]:
    """COS-224 (t1816u): every monitored channel must prove a recent successful LIVE read. Missing, empty,
    failing or stale data is a finding, never zero obligations. Stale/failing sources trigger their bounded
    recovery path (source_freshness.recover: Reflexion lesson lookup, max 3 tries per 24 h)."""
    if os.environ.get("COMPLETENESS_SKIP_SOURCES") == "1":  # unit tests of unrelated detectors only
        return []
    sys.path.insert(0, str(TOOLS))
    import source_freshness as sf
    recover = os.environ.get("SOURCE_FRESHNESS_NO_RECOVER") != "1"
    out = []
    for row in sf.check(Path(q), now, recover_stale=recover):
        if not row["finding"]:
            continue
        rec = row.get("recovery") or {}
        exhausted = rec.get("action") == "exhausted"
        connector = row["source"] in ("slack", "x_dm")
        owner = "Grok coordinator" if (connector or exhausted) else "Mini Ops (Codex)"
        out.append(_f("sources", f"source:{row['source']}:{row['status']}",
                      f"Source {row['source']} is {row['status'].upper()} (last live read "
                      f"{row['last_success_et'] or 'never'}, limit {row['fresh_limit_h']} h): its obligations are UNKNOWN, not zero",
                      owner,
                      ("Read the source live through its connector now, reconcile owed replies, then run "
                       f"tools/source_freshness.py record --source {row['source']} --status ok") if connector else
                      ("Recovery retries are exhausted: investigate the read path by hand, record a postmortem, and fix it."
                       if exhausted else (
                           "Recovery launched automatically; confirm the next check shows fresh, otherwise investigate."
                           if rec.get("action") in ("launched", "backoff") else
                           f"Automatic recovery could not start ({rec.get('error') or rec.get('action') or 'none'}): repair "
                           "the read path, record a postmortem, and rerun completeness_audit.py sources.")),
                      [f"status={row['status']} age_h={row['age_h']} detail={row['detail']}",
                       f"recovery={json.dumps(rec, default=str)[:250]}"],
                      value="A"))
    return out


def det_event_triggers(q: Path, now: float, deep: bool = False) -> list[dict]:
    """t1817u hybrid routines: scheduled reconciliation of event-triggered pilots (tools/event_trigger_ledger.py).
    Only active pilots (start-pilot) produce findings; with no pilot this is a no-op, so the scheduled email SLA
    path is unchanged. Findings are trigger-health findings (cat 'sources'); the reply obligation itself stays
    with det_inbound / email_reply_sla, so one owed reply never becomes two tickets."""
    if os.environ.get("COMPLETENESS_SKIP_SOURCES") == "1" or os.environ.get("COMPLETENESS_SKIP_EVENT_TRIGGERS") == "1":
        return []
    sys.path.insert(0, str(TOOLS))
    import event_trigger_ledger as etl
    if not etl.active_pilots("gmail", Path(q)):
        return []
    res = etl.reconcile("gmail", Path(q), now=now, record=True)
    if res.get("status") != "ok":
        return [_f("sources", f"event-trigger:gmail:{res.get('status')}",
                   f"Gmail event-trigger reconciliation could not read its source ({res.get('status')}): trigger coverage is UNKNOWN",
                   "Mini Ops (Codex)", "Repair the Gmail snapshot read (econ_refresh / gmail-days.json), then rerun "
                   "tools/event_trigger_ledger.py reconcile --source gmail.", [str(res.get("error") or "")[:250]], value="A")]
    m = res.get("metrics") or {}
    out = []
    groups = {}
    for f in res.get("findings") or []:
        groups.setdefault(f["kind"], []).append(f)
    labels = {"missed_event": "inbound Gmail events the event trigger never claimed",
              "incomplete_execution": "event-trigger executions that failed, exhausted retries or lost their lease",
              "unverified_sent": "event-trigger 'verified_sent' outcomes still absent from the Mini Sent index",
              "stale_source": "Gmail snapshot is stale, so event-trigger coverage is unknown"}
    for kind, items in groups.items():
        ids = sorted({str(i.get("thread_id") or i.get("key") or "") for i in items} - {""})
        out.append(_f("sources", f"event-trigger:gmail:{kind}:{','.join(ids)[:200]}",
                      f"{len(items)} {labels.get(kind, kind)} (coverage={m.get('coverage')}, "
                      f"median_latency_sec={m.get('median_latency_sec')})",
                      "Mini Ops (Codex)",
                      "The scheduled email SLA path still owns each reply (do not send from this ticket). Inspect why the "
                      "routine trigger missed or failed these events (TestRoutineFilter, routine run log, ledger errors), fix "
                      "the filter or handler, and record the lesson with tools/postmortem.py.",
                      [json.dumps(i, default=str)[:280] for i in items[:6]] + [f"metrics={json.dumps(m)[:250]}"],
                      value="A"))
    return out




# ---------------------------------------------------------------- t1820u: external state + open outcomes + coverage
# Rodney t1820u (Dec 1 2026): "A declined invitation, canceled event, unanswered hardship request, or pending
# application should never silently become a completed responsibility." and "Don't report channels as fully
# audited when only a heartbeat, message list, or local artifact was checked. Track actual coverage separately
# from freshness." No new daemon: outcomes live in state/open_outcomes.json, coverage claims ride on the existing
# per-channel entries in state/source-freshness.json, and det_external_state / det_coverage run inside scan().
OUTCOMES_REL = "state/open_outcomes.json"
OPEN_STATUSES = {"awaiting_external", "action_required"}
TERMINAL_STATUSES = {"closed_verified", "closed_by_rodney"}
OUTCOME_STATUSES = OPEN_STATUSES | TERMINAL_STATUSES
# Words an agent tends to write when it treats the initial action as the outcome. Never valid outcome statuses.
PSEUDO_DONE = {"done", "sent", "submitted", "completed", "complete", "closed", "resolved", "booked", "missing"}
# Automated acknowledgements never close or advance an outcome (Perpay Company-01 "In progress", codes, auto-replies).
NOISE_RE = re.compile(
    r"(customer support ticket\s+(in progress|waiting on you)|we'?re working on your ticket|we need more information\s+we'?re here"
    r"|we (have )?received your (request|message|ticket|application)|\bauto[- ]?reply\b|out of (the )?office"
    r"|verification code|your [a-z ]{0,20}code\b|confirm your email|enter this code|do not reply to this"
    r"|ticket (was |has been )?(created|received|updated))", re.I)
COVERAGE_LEVELS = ("full_thread_verified", "list_or_metadata_only", "local_artifact_or_heartbeat_only", "unverified")
AUDIT_CHANNELS = ("gmail", "linkedin", "imessage", "slack", "x_dm", "calendar")
# What the Mini's own freshness probe actually reads per channel (an upper bound on coverage without a recorded
# full read): gmail-days.json is a thread list with snippets, the LinkedIn sweep is an inbox list, chat.db max(date)
# is a heartbeat, Slack/X stamps are connector self-reports, calendar_fetch scrapes week-view chip labels and never
# sees canceled events.
PROBE_COVERAGE = {"gmail": "list_or_metadata_only", "linkedin": "list_or_metadata_only",
                  "imessage": "local_artifact_or_heartbeat_only", "slack": "unverified", "x_dm": "unverified",
                  "calendar": "list_or_metadata_only"}
CHANNEL_FRESH_H = {"gmail": 6, "linkedin": 48, "imessage": 24, "slack": 24, "x_dm": 24, "calendar": 24}
MEETING_STATE_RE = re.compile(r"\b(CANCEL+ED|DECLINED_BY_GUEST|DECLINED)\b")


def _iso(ts: float | None) -> str:
    return dt.datetime.fromtimestamp(float(ts), ET).isoformat(timespec="seconds") if ts else ""


def _ts(value) -> float | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().replace("Z", "+00:00")
    try:
        d = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=ET)
    return d.timestamp()


def load_outcomes(q: Path) -> dict:
    try:
        d = json.loads(_read(Path(q) / OUTCOMES_REL) or "{}")
    except json.JSONDecodeError:
        d = {}
    if not isinstance(d, dict):
        d = {}
    d.setdefault("outcomes", {})
    return d


def save_outcomes(q: Path, d: dict) -> None:
    p = Path(q) / OUTCOMES_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(".open_outcomes.tmp")
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(p)


def _hist(rec: dict, now: float, event: str, detail: str = "", **extra) -> None:
    h = {"at": _iso(now), "event": event, "detail": str(detail)[:400]}
    h.update({k: v for k, v in extra.items() if v not in (None, "")})
    rec.setdefault("history", []).append(h)


def _check_status(status: str, rec: dict) -> None:
    if status in PSEUDO_DONE:
        raise ValueError(f"'{status}' is not an outcome status: an initial action is not an outcome "
                         f"(use one of {sorted(OUTCOME_STATUSES)})")
    if status not in OUTCOME_STATUSES:
        raise ValueError(f"invalid outcome status {status!r}")
    if status == "closed_verified":
        ev = rec.get("terminal_evidence") or {}
        if not ev.get("evidence") or ev.get("coverage") != "full_thread_verified":
            raise ValueError("closed_verified needs terminal_evidence with coverage=full_thread_verified")
    if status == "closed_by_rodney" and not (rec.get("terminal_evidence") or {}).get("rodney_message"):
        raise ValueError("closed_by_rodney needs terminal_evidence.rodney_message (Rodney's message id)")


def upsert_outcome(q: Path, rec: dict, now: float | None = None) -> dict:
    """Add or update one open outcome. Never deletes; merges history and seen ids; validates the status."""
    now = time.time() if now is None else float(now)
    d = load_outcomes(q)
    oid = str(rec.get("id") or "").strip()
    if not oid:
        raise ValueError("outcome needs an id")
    cur = d["outcomes"].get(oid) or {}
    merged = dict(cur)
    for k, v in rec.items():
        if k in ("history", "seen_event_ids"):
            continue
        merged[k] = v
    merged.setdefault("opened_at", _iso(now))
    merged.setdefault("status", "awaiting_external")
    merged.setdefault("seen_event_ids", list(cur.get("seen_event_ids") or []))
    merged["history"] = list(cur.get("history") or []) + list(rec.get("history") or [])
    _check_status(merged["status"], merged)
    if not cur:
        _hist(merged, now, "opened", merged.get("initial_action", {}).get("summary", "") if isinstance(
            merged.get("initial_action"), dict) else str(merged.get("initial_action") or ""))
    elif cur.get("status") != merged["status"]:
        _hist(merged, now, "status", f"{cur.get('status')} -> {merged['status']}")
    merged["updated_at"] = _iso(now)
    d["outcomes"][oid] = merged
    save_outcomes(q, d)
    return merged


def classify_outcome_event(rec: dict, ev: dict) -> tuple[str, dict | None]:
    """-> (kind, rule). kinds: noise | ignored | calendar_cancelled | calendar_declined | calendar_accepted |
    substantive | rule. Counterparty mail that only acknowledges (NOISE_RE) is noise and never closes anything."""
    src = (ev.get("source") or "").lower()
    if src == "calendar":
        cs = (ev.get("calendar_status") or "").lower()
        rs = (ev.get("response_status") or "").lower()
        if cs == "cancelled":
            return "calendar_cancelled", None
        if rs == "declined":
            return "calendar_declined", None
        if rs == "accepted":
            return "calendar_accepted", None
        return "ignored", None
    sender = (ev.get("from") or "").lower()
    if "owner@" in sender:
        return "ignored", None
    domains = [x.lower() for x in (rec.get("watch") or {}).get("from_domains") or []]
    tids = set((rec.get("watch") or {}).get("gmail_thread_ids") or [])
    if domains and not any(dm in sender for dm in domains) and ev.get("thread_id") not in tids:
        return "ignored", None
    text = " ".join(str(ev.get(k) or "") for k in ("subject", "text"))
    for rule in rec.get("rules") or []:
        if re.search(rule.get("pattern") or r"(?!x)x", text, re.I):
            return "rule", rule
    if NOISE_RE.search(text):
        return "noise", None
    return "substantive", None


def observe_outcome(q: Path, oid: str, ev: dict, now: float | None = None) -> dict:
    """Apply one external observation (email, calendar read-back, LinkedIn message, manual check) to an outcome.
    Idempotent on ev['id']. Terminal closes need full-thread evidence; list/snippet evidence only advances the
    outcome to action_required ("read the full thread, then close")."""
    now = time.time() if now is None else float(now)
    d = load_outcomes(q)
    rec = d["outcomes"].get(oid)
    if rec is None:
        raise KeyError(oid)
    eid = str(ev.get("id") or "")
    if eid and eid in (rec.get("seen_event_ids") or []):
        return {"id": oid, "kind": "duplicate", "status": rec.get("status")}
    kind, rule = classify_outcome_event(rec, ev)
    coverage = ev.get("coverage") or "unverified"
    before = rec.get("status")
    at = _iso(_ts(ev.get("at")) or now)
    if kind == "noise":
        rec["noise_seen"] = int(rec.get("noise_seen") or 0) + 1
        _hist(rec, now, "noise", f"{ev.get('from', '')}: {str(ev.get('subject') or ev.get('text') or '')[:120]} (does not close)",
              event_id=eid)
    elif kind == "calendar_cancelled":
        rec["status"] = "action_required"
        rec["next_action"] = rec.get("on_cancel") or ("Event is canceled, not missing: find who canceled and why, tell the "
                                                      "counterparty or reschedule, then mark MEETINGS.tsv CANCELED")
        rec["external_state"] = {"calendar_status": "cancelled", "updated": ev.get("updated") or at, "event_id": ev.get("event_id")}
        _hist(rec, now, "calendar_cancelled", f"event {ev.get('event_id')} status=cancelled updated={ev.get('updated')}", event_id=eid)
    elif kind == "calendar_declined":
        rec["status"] = "action_required"
        rec["next_action"] = rec.get("on_decline") or ("Guest declined: confirm whether the call is off or offer a new time, "
                                                       "then update the invite and MEETINGS.tsv")
        rec["external_state"] = {"response_status": "declined", "updated": ev.get("updated") or at, "event_id": ev.get("event_id")}
        _hist(rec, now, "calendar_declined", f"event {ev.get('event_id')} {ev.get('attendee', '')} declined updated={ev.get('updated')}",
              event_id=eid)
    elif kind == "calendar_accepted":
        if coverage == "full_thread_verified":
            rec["terminal_evidence"] = {"evidence": f"calendar get_event {ev.get('event_id')} responseStatus=accepted",
                                        "coverage": coverage, "at": at}
            rec["status"] = "closed_verified"
            rec["next_action"] = ""
        else:
            rec["status"] = "action_required"
            rec["next_action"] = "Read the event back with get_event to verify the acceptance, then close"
        _hist(rec, now, "calendar_accepted", f"event {ev.get('event_id')}", event_id=eid)
    elif kind in ("rule", "substantive"):
        rule = rule or {}
        target = rule.get("status") or "action_required"
        nxt = rule.get("next_action") or "Counterparty responded: read the full thread and act on it (do not leave it as handled)"
        if target in TERMINAL_STATUSES and coverage != "full_thread_verified":
            rec["terminal_candidate"] = {"rule": rule.get("pattern"), "event_id": eid, "at": at}
            target = "action_required"
            nxt = f"Possible final outcome ({rule.get('label') or rule.get('pattern')}): read the full thread to verify, then close"
        if target == "closed_verified":
            rec["terminal_evidence"] = {"evidence": f"{ev.get('source')} {eid}: {str(ev.get('text') or ev.get('subject') or '')[:200]}",
                                        "coverage": coverage, "at": at, "label": rule.get("label", "")}
        rec["status"] = target
        rec["next_action"] = "" if target in TERMINAL_STATUSES else nxt
        if rule.get("due_h") and target not in TERMINAL_STATUSES:
            rec["due"] = _iso((_ts(ev.get("at")) or now) + float(rule["due_h"]) * 3600)
        if rule.get("owner"):
            rec["owner"] = rule["owner"]
        rec["last_response"] = {"id": eid, "at": at, "from": ev.get("from", ""), "coverage": coverage,
                                "summary": str(ev.get("text") or ev.get("subject") or "")[:200]}
        _hist(rec, now, "response", f"{kind} {rule.get('label', '')}: {str(ev.get('text') or ev.get('subject') or '')[:160]}",
              event_id=eid)
    else:
        _hist(rec, now, "ignored", f"{ev.get('source')} {eid}", event_id=eid)
    if eid:
        rec.setdefault("seen_event_ids", []).append(eid)
    ev_ts = _ts(ev.get("at"))
    if ev_ts and (ev.get("source") or "") == "gmail" and isinstance(rec.get("watch"), dict):
        if ev_ts > (_ts(rec["watch"].get("since")) or 0):   # a snapshot row at or before this is already handled
            rec["watch"]["since"] = _iso(ev_ts)
    if before != rec.get("status"):
        _hist(rec, now, "status", f"{before} -> {rec.get('status')}")
    _check_status(rec["status"], rec)
    rec["updated_at"] = _iso(now)
    d["outcomes"][oid] = rec
    save_outcomes(q, d)
    if before != rec.get("status"):
        _event(q, "completeness-outcome", f"{oid} {before}->{rec.get('status')} ({kind})", now)
    return {"id": oid, "kind": kind, "status": rec.get("status"), "next_action": rec.get("next_action", "")}


def close_outcome(q: Path, oid: str, status: str, evidence: str, coverage: str = "full_thread_verified",
                  rodney_message: str = "", now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    d = load_outcomes(q)
    rec = d["outcomes"].get(oid)
    if rec is None:
        raise KeyError(oid)
    rec = dict(rec)
    rec["terminal_evidence"] = {"evidence": evidence, "coverage": coverage, "at": _iso(now), "rodney_message": rodney_message}
    before = rec.get("status")
    rec["status"] = status
    _check_status(status, rec)
    rec["next_action"] = ""
    _hist(rec, now, "closed", f"{before} -> {status}: {evidence[:200]}")
    rec["updated_at"] = _iso(now)
    d["outcomes"][oid] = rec
    save_outcomes(q, d)
    _event(q, "completeness-outcome", f"{oid} {before}->{status} (closed with evidence)", now)
    return rec


def _sender_emails(row: dict) -> list[str]:
    return [str(s.get("email") or "").lower() for s in row.get("senders") or [] if isinstance(s, dict)]


def gmail_snapshot_events(q: Path, rec: dict) -> list[dict]:
    """Counterparty mail for one outcome from the Mini's gmail-days.json thread list (coverage: list only)."""
    watch = rec.get("watch") or {}
    tids = set(watch.get("gmail_thread_ids") or [])
    domains = [x.lower() for x in watch.get("from_domains") or []]
    if not tids and not domains:
        return []
    since = _ts(watch.get("since")) or 0
    try:
        import email_reply_sla as ers
        inbound, _ = ers.load_gmail_days(Path(q))
        parse = ers.parse_gmail_date
    except Exception:
        return []
    out = []
    for tid, row in inbound.items():
        senders = [e for e in _sender_emails(row) if "owner@" not in e]
        if tid not in tids and not any(dm in e for e in senders for dm in domains):
            continue
        when = parse(row.get("date") or "")
        if not when or when.timestamp() <= since:
            continue
        last_sender = (_sender_emails(row) or [""])[-1]
        out.append({"source": "gmail", "id": f"gmail:{tid}@{int(when.timestamp())}", "thread_id": tid,
                    "from": last_sender if "owner@" not in last_sender else (senders[-1] if senders else last_sender),
                    "subject": row.get("subject") or "", "text": (row.get("snippet") or row.get("body") or "")[:1200],
                    "at": when.timestamp(), "coverage": "list_or_metadata_only"})
    return sorted(out, key=lambda e: e["at"])


def _meeting_rows(q: Path) -> list[dict]:
    rows = []
    for raw in (_read(Path(q) / "MEETINGS.tsv") or "").splitlines():
        if not raw.strip() or raw.startswith("#") or raw.startswith("start_iso"):
            continue
        parts = raw.split("\t")
        if len(parts) >= 3:
            rows.append({"start": parts[0].strip(), "end": parts[1].strip(), "title": "\t".join(parts[2:]).strip()})
    return rows


def det_external_state(q: Path, now: float, deep: bool = False) -> list[dict]:
    """t1820u: every responsibility whose first action is done but whose external outcome is not verified stays
    open here until a verified terminal outcome. Calendar cancellations and declines, counterparty responses,
    unanswered requests past their follow-up time, and closes without evidence all become findings."""
    if os.environ.get("COMPLETENESS_SKIP_EXTERNAL") == "1":
        return []
    d = load_outcomes(q)
    for oid, rec in list(d["outcomes"].items()):
        if rec.get("status") in OPEN_STATUSES:
            for ev in gmail_snapshot_events(q, rec):
                try:
                    observe_outcome(q, oid, ev, now)
                except Exception as exc:
                    _event(q, "completeness-outcome-error", f"{oid}: {type(exc).__name__}: {exc}", now)
    d = load_outcomes(q)
    out = []
    for oid, rec in sorted(d["outcomes"].items()):
        status = str(rec.get("status") or "")
        owner = rec.get("owner") or "Grok coordinator"
        due = _ts(rec.get("due"))
        overdue = bool(due and now > due)
        if status in PSEUDO_DONE or status not in OUTCOME_STATUSES:
            out.append(_f("external", f"outcome:{oid}:pseudo-closed:{status}",
                          f"{rec.get('title', oid)} is marked '{status}' without a verified external outcome",
                          "Grok coordinator", "Reopen it as awaiting_external or action_required; close only with "
                          "close_outcome and full-thread evidence.", [f"{OUTCOMES_REL} {oid} status={status}"], value="A"))
            continue
        if status in TERMINAL_STATUSES:
            try:
                _check_status(status, rec)
            except ValueError as exc:
                out.append(_f("external", f"outcome:{oid}:closed-unverified", f"{rec.get('title', oid)} closed without verified evidence",
                              "Grok coordinator", "Reopen it and verify the outcome from the source.", [str(exc)], value="A"))
            continue
        if status == "action_required":
            out.append(_f("external", f"outcome:{oid}:action:{rec.get('next_action', '')[:60]}:{'overdue' if overdue else 'due'}",
                          f"{'OVERDUE ' if overdue else ''}{rec.get('title', oid)}: {rec.get('next_action', '')}"
                          + (f" (due {dt.datetime.fromtimestamp(due, ET).strftime('%a %b %-d %-I:%M %p ET')})" if due else ""),
                          owner, rec.get("next_action") or "Act on the external change, then record it with observe/close.",
                          [f"{OUTCOMES_REL} {oid}", json.dumps(rec.get("external_state") or rec.get("last_response") or {}, default=str)[:250]],
                          value="A", lane=rec.get("lane", "headless")))
            continue
        fu = _ts(rec.get("follow_up_after"))
        if fu and now > fu:
            out.append(_f("external", f"outcome:{oid}:unanswered-past-sla:{rec.get('follow_up_after')}",
                          f"{rec.get('title', oid)}: no substantive response since {rec.get('follow_up_after')} "
                          f"({int(rec.get('noise_seen') or 0)} automated notices ignored)",
                          rec.get("follow_up_owner") or owner,
                          rec.get("follow_up_action") or "Follow up with the counterparty (draft for Rodney if it goes out under his name).",
                          [f"{OUTCOMES_REL} {oid} initial={json.dumps(rec.get('initial_action'), default=str)[:200]}"], value="A"))
    # MEETINGS.tsv rows marked canceled/declined must be backed by an outcome (open or verified closed).
    titles = " ".join((r.get("title") or "") + " " + " ".join(r.get("meeting_titles") or []) for r in d["outcomes"].values()).lower()
    for row in _meeting_rows(q):
        m = MEETING_STATE_RE.search(row["title"])
        if not m:
            continue
        base = row["title"][:m.start()].strip().lower()
        if base and base in titles:
            continue
        out.append(_f("external", f"meeting-state:{row['start']}:{base[:60]}",
                      f"MEETINGS.tsv row '{row['title'][:90]}' is {m.group(1)} but no open outcome tracks its next action",
                      "Grok coordinator", "Add an open outcome (completeness_audit.py outcome-add) with the next action, or "
                      "close it with evidence.", [f"MEETINGS.tsv {row['start']} {row['title'][:150]}"], value="B"))
    return out


# ---- coverage vs freshness
def record_coverage(q: Path, channel: str, coverage: str, detail: str = "", evidence: str = "",
                    now: float | None = None) -> dict:
    """Record what an audit actually read for one channel. Stored on the channel's entry in
    state/source-freshness.json (existing per-channel store) under 'coverage'."""
    if channel not in AUDIT_CHANNELS:
        raise ValueError(f"unknown channel {channel}")
    if coverage not in COVERAGE_LEVELS:
        raise ValueError(f"coverage must be one of {COVERAGE_LEVELS}")
    if coverage == "full_thread_verified" and not evidence:
        raise ValueError("full_thread_verified needs evidence (thread ids read in full)")
    now = time.time() if now is None else float(now)
    import source_freshness as sf
    st = sf.load(Path(q))
    e = st.setdefault(channel, {})
    e["coverage"] = {"level": coverage, "detail": str(detail)[:300], "evidence": str(evidence)[:500],
                     "at_ts": now, "at_et": stamp(now)}
    sf.save(Path(q), st)
    return e["coverage"]


def _calendar_freshness(q: Path, now: float) -> dict:
    try:
        last = float(json.loads(_read(Path(q) / "state" / "calendar-refresh-last.json") or "{}").get("last_run") or 0)
    except (ValueError, TypeError):
        last = 0
    age = None if not last else round((now - last) / 3600, 1)
    return {"status": "fresh" if age is not None and age <= CHANNEL_FRESH_H["calendar"] else ("unknown" if age is None else "stale"),
            "age_h": age, "last_live_read": stamp(last) if last else ""}


def audit_claim(freshness_status: str, coverage: str, coverage_age_h: float | None, limit_h: float) -> dict:
    """The one rule: fully_audited / status ok only when the data is fresh AND a full-thread read was recorded
    within the freshness window. A fresh heartbeat or list never counts as a full audit."""
    cov_current = coverage == "full_thread_verified" and coverage_age_h is not None and coverage_age_h <= limit_h
    full = freshness_status == "fresh" and cov_current
    if full:
        status = "ok"
    elif freshness_status != "fresh":
        status = "stale" if freshness_status in ("stale", "unknown") else freshness_status
    else:
        status = "coverage_gap"
    return {"fully_audited": full, "status": status}


def channel_report(q: Path, now: float | None = None, rows: list[dict] | None = None) -> list[dict]:
    """Per channel: freshness (age of the last live read) and coverage (what was actually read) side by side."""
    now = time.time() if now is None else float(now)
    import source_freshness as sf
    if rows is None:
        rows = sf.check(Path(q), now, recover_stale=False)
    by = {r["source"]: r for r in rows}
    st = sf.load(Path(q))
    out = []
    for ch in AUDIT_CHANNELS:
        if ch == "calendar":
            fr = _calendar_freshness(q, now)
        else:
            r = by.get(ch) or {}
            fr = {"status": r.get("status", "unknown"), "age_h": r.get("age_h"), "last_live_read": r.get("last_success_et", "")}
        cov = (st.get(ch) or {}).get("coverage") or {}
        cov_age = None if not cov.get("at_ts") else round((now - float(cov["at_ts"])) / 3600, 1)
        level = cov.get("level") if cov_age is not None and cov_age <= CHANNEL_FRESH_H[ch] else None
        level = level or PROBE_COVERAGE[ch]
        claim = audit_claim(fr["status"], level, cov_age if cov.get("level") == level else None, CHANNEL_FRESH_H[ch])
        out.append({"channel": ch, "freshness": fr, "coverage": level,
                    "coverage_detail": cov.get("detail") if cov.get("level") == level else f"probe only ({PROBE_COVERAGE[ch]})",
                    "coverage_recorded_et": cov.get("at_et", ""), "coverage_age_h": cov_age, **claim})
    return out


def det_coverage(q: Path, now: float, deep: bool = False) -> list[dict]:
    """One aggregated coverage_gap finding: channels that are fresh but were not read thread-by-thread within
    their window. Stale/failed channels are already det_sources findings, so they are not repeated here."""
    if os.environ.get("COMPLETENESS_SKIP_SOURCES") == "1" or os.environ.get("COMPLETENESS_SKIP_COVERAGE") == "1":
        return []
    rep = channel_report(q, now)
    gaps = [r for r in rep if r["status"] == "coverage_gap"]
    if not gaps:
        return []
    names = ",".join(sorted(r["channel"] for r in gaps))
    return [_f("coverage", f"coverage-gap:{names}",
               f"coverage_gap: {names} fresh but not fully audited (" +
               "; ".join(f"{r['channel']}={r['coverage']}" for r in gaps) + ")",
               "Grok coordinator",
               "Do not report these channels as fully audited. Read each one thread-by-thread through its connector, then "
               "run completeness_audit.py coverage --channel C --level full_thread_verified --evidence '<thread ids>'.",
               [json.dumps({k: r[k] for k in ("channel", "freshness", "coverage", "coverage_detail")}, default=str)[:280] for r in gaps],
               value="B")]


def det_human_threads(q: Path, now: float, deep: bool = False) -> list[dict]:
    """t1855u: real-person scheduling / reconnect / intro threads that no ledger owns (Person-30, Nov 23-Dec 1 2026:
    we replied last, the SLA row closed, nothing watched for their silence). Detect only; remediation is
    tools/human_thread_audit.py backfill --write plus a DRAFT for Rodney. Never sends."""
    if os.environ.get("COMPLETENESS_SKIP_HUMAN_THREADS") == "1":
        return []
    import human_thread_audit as hta
    return hta.findings_for_audit(q, now, deep)


DETECTORS = {"inbound": det_inbound, "commitments": det_commitments, "unrecorded": det_unrecorded,
             "stalled": det_stalled, "repeated": det_repeated, "ownerless": det_ownerless,
             "learning": det_learning, "sources": det_sources,
             "event_triggers": det_event_triggers, "external": det_external_state, "coverage": det_coverage,
             "human_threads": det_human_threads}


def scan(q: Path, now: float | None = None, deep: bool = False) -> list[dict]:
    now = time.time() if now is None else now
    out, seen = [], set()
    for cat, fn in DETECTORS.items():
        try:
            for f in fn(Path(q), now, deep):
                if f["fp"] not in seen:
                    seen.add(f["fp"])
                    out.append(f)
        except Exception as exc:  # one broken source must not hide the others
            _event(q, "completeness-detector-error", f"{cat}: {type(exc).__name__}: {exc}")
    return out


def recheck(q: Path, fp: str, now: float | None = None) -> bool:
    """True when the condition behind fp is no longer detected (deep window, so nothing ages out silently)."""
    return all(f["fp"] != fp for f in scan(q, now, deep=True))


# ---------------------------------------------------------------- resolution
def stage_done_row(q: Path, folder: Path, source: str = "completeness-audit", now: float | None = None) -> list[str]:
    """Keyed Done rows for one verified SUCCESS folder. Skips when a Done row is already staged."""
    folder = Path(folder)
    if not _first_line(folder / "RESULT.md").startswith("STATUS: SUCCESS"):
        return []
    bid = board_id(folder)
    if not bid or board_status(q).get(bid, "").lower() in {"done", "completed"}:
        return []
    try:
        import board_task_update as btu
        value = btu.result_value(folder)
        title = btu.title_of(folder)
    except Exception:
        value, title = "", ""
    if PATHISH.search(value or ""):
        value = ""
    when = stamp(now)
    rows = ([(bid, "Title", title)] if title and not PATHISH.search(title) else []) + \
        [(bid, "Status", "Done"), (bid, "Done at (ET)", when)]
    if value:
        rows.append((bid, "Result / PR link", value))
    lines = [f"{b}\tboard\tTasks\t{b}\t{fld}\t{' '.join(str(v).split())}\t{when}\n" for b, fld, v in rows]
    p = Path(q) / "pending-board-update.tsv"
    existing = _read(p)
    with p.open("a", encoding="utf-8") as fh:
        if not existing.strip():
            fh.write("task_id\tsheet\ttab\trow_or_key\tfield\tvalue\trecorded_at_et\n")
        elif not existing.endswith("\n"):
            fh.write("\n")
        fh.write("".join(lines))
    _event(q, "completeness-board-done-staged", f"{bid} by {source}", now)
    return lines


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40]


def stage_ticket(q: Path, f: dict, now: float | None = None) -> str | None:
    """One lint-clean ready/ ticket for a finding: owner lane, Board row, next action, VERIFY.sh rechecks fp."""
    try:
        import task_ids
        tid = f"T-{task_ids.allocate_task_ids(1, queue=Path(q), holder='completeness-audit')[0]}"
    except Exception as exc:
        _event(q, "completeness-ticket-error", f"{f['fp']}: id allocation {type(exc).__name__}", now)
        return None
    name = f"{tid}-completeness-{f['cat']}-{_slug(f['subject'].split(':', 1)[-1])}"
    d = Path(q) / "ready" / name
    d.mkdir(parents=True, exist_ok=False)
    ev = "\n".join(f"- {e}" for e in f["evidence"])
    (d / "TASK.md").write_text(
        f"# {tid} Completeness audit finding {f['fp']}: {f['title']}\n\n"
        f"Board row: {tid}\n\n"
        f"Detected by tools/completeness_audit.py (Rodney t1784u continuous completeness audit, category `{f['cat']}`).\n"
        f"Owner: {f['owner']}. Lane owner on the Mini: Codex.\n\n"
        f"## Evidence\n{ev}\n\n"
        f"## Next action\n{f['next_action']}\n\n"
        "## Rules\n"
        "- Do not send email, LinkedIn or text messages to people from this ticket. Stage under existing send rules only.\n"
        "- Never put local file paths in anything sent to Instinct or Dots.\n"
        "- Task Board: single keyed rows in ~/agent-queue/pending-board-update.tsv only.\n"
        "- Before acting, check prior lessons: `python3 ~/agent-queue/tools/postmortem.py retrieve \"<situation>\"`.\n\n"
        "## Done when\n"
        f"`python3 ~/agent-queue/tools/completeness_audit.py recheck --fp {f['fp']}` exits 0 (the condition cleared), and "
        "RESULT.md starts with `STATUS: SUCCESS` (or BLOCKED/FAILED with the real reason) and has a `## How we verified` section. "
        "A separate verifier (Claude) re-checks the raw evidence afterwards; do not mark the finding verified yourself.\n",
        encoding="utf-8")
    (d / "APPROVED").write_text(f"Approved by: {APPROVAL}\nApproved at: {now_et(now):%Y-%m-%d %H:%M}\nBoard row: {tid}\n",
                                encoding="utf-8")
    (d / "VALUE").write_text(f["value"] + "\n", encoding="utf-8")
    (d / "LANE").write_text("headless\n", encoding="utf-8")
    (d / "FINDING").write_text(f["fp"] + "\n", encoding="utf-8")
    v = d / "VERIFY.sh"
    v.write_text(
        "#!/bin/bash\nset -euo pipefail\ncd \"$(dirname \"$0\")\"\n"
        "test -f RESULT.md\nhead -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$'\n"
        "grep -Fxq '## How we verified' RESULT.md\n"
        "if ! head -1 RESULT.md | grep -q '^STATUS: SUCCESS$'; then echo \"PASS reported (not completion)\"; exit 0; fi\n"
        f"/usr/bin/python3 \"$HOME/agent-queue/tools/completeness_audit.py\" recheck --fp {f['fp']}\n"
        "echo PASS\n", encoding="utf-8")
    v.chmod(0o755)
    when = stamp(now)
    rows = [("Title", f"{tid} Completeness audit: {f['title'][:120]}"), ("Agent", "Codex"), ("Status", "Ready"),
            ("Why (evidence)", f"{f['fp']} {f['cat']}: {f['evidence'][0][:160] if f['evidence'] else ''}")]
    with (Path(q) / "pending-board-update.tsv").open("a", encoding="utf-8") as fh:
        for fld, val in rows:
            clean = " ".join(str(val).split())
            if PATHISH.search(clean):
                clean = PATHISH.sub("", clean)
            fh.write(f"{tid}\tboard\tTasks\t{tid}\t{fld}\t{clean}\t{when}\n")
    try:
        import stage_lint
        issues = stage_lint.lint(d, Path(q))
    except Exception as exc:
        issues = [f"lint unavailable: {type(exc).__name__}"]
    issues = [i for i in issues if not i.startswith("lint unavailable")]
    if issues:
        _event(q, "completeness-ticket-lint", f"{name}: {'; '.join(issues)[:200]}", now)
    _event(q, "completeness-ticket-staged", f"{f['fp']} -> {name} owner={f['owner']}", now)
    return name


def _find_ticket(q: Path, name: str) -> Path | None:
    for base in (Path(q) / "ready", Path(q) / "completed", Path(q) / "failed", Path(q) / "held",
                 Path(q) / "superseded", _home(q)):
        p = base / name
        if p.is_dir():
            return p
    return None


# ---------------------------------------------------------------- independent verification
def board_apply_state(q: Path, bid: str, since: str = "") -> tuple[str, str]:
    """Did the staged keyed rows reach the live Board? ('applied'|'queued'|'missing', detail).
    applied = dispatch/google-outbox-done.jsonl has an op naming bid, done at or after `since`, read back ok."""
    needle = f'"{bid}"'
    best = ""
    for line in _read(Path(q) / "dispatch" / "google-outbox-done.jsonl").splitlines():
        if needle not in line:
            continue
        try:
            op = json.loads(line)
        except ValueError:
            continue
        done_at = str(op.get("done_at") or "")
        detail = str(op.get("detail") or "")
        if done_at[:19] >= since[:19] and not re.search(r"fail|error|mismatch", detail, re.I):
            best = f"{done_at} {op.get('kind')} key={op.get('key')} detail={detail[:120]}"
    if best:
        return "applied", best
    if needle in _read(Path(q) / "dispatch" / "google-outbox.jsonl"):
        return "queued", "keyed rows are in dispatch/google-outbox.jsonl, not yet applied to the Board"
    return "missing", "no google outbox op names this task yet (drain_board_pending has not picked the rows up)"


def _evidence_pack(q: Path, rec: dict) -> str:
    lines = [f"Finding {rec['fp']} category={rec['cat']}: {rec['title']}", f"Claimed resolution: {rec.get('resolution','')}",
             "Raw evidence gathered by the verifier itself (not the auditor's claims):"]
    if rec["cat"] == "unrecorded" and rec.get("board_id"):
        bid = rec["board_id"]
        rows = [l.rstrip("\n") for l in _read(Path(q) / "pending-board-update.tsv").splitlines() if l.startswith(bid + "\t")]
        lines.append(f"pending-board-update.tsv rows for {bid}:")
        lines += ["  " + PATHISH.sub("", r)[:300] for r in rows[-6:]] or ["  (none)"]
        folder = Path(rec.get("folder") or "")
        if not folder.exists():
            alt = _find_ticket(q, folder.name) if folder.name else None
            folder = alt or folder
        lines.append(f"RESULT.md first line: {_first_line(folder / 'RESULT.md') or '(missing)'}")
        lines.append(f"VERIFIED.md first line: {_first_line(folder / 'VERIFIED.md') or '(missing)'}")
        state, detail = board_apply_state(q, bid, rec.get("resolved_at", ""))
        lines.append(f"Live Board apply (google outbox done log, read back by the drain): {state}: {detail}")
    tk = rec.get("ticket")
    if tk:
        d = _find_ticket(q, tk)
        lines.append(f"Ticket {tk} location: {d.parent.name if d else 'not found'}")
        if d:
            lines.append("Ticket RESULT.md (first 25 lines):")
            lines += ["  " + PATHISH.sub("", l)[:240] for l in _read(d / "RESULT.md", 4000).splitlines()[:25]]
    lines.append(f"Deterministic recheck (condition no longer detected by a fresh deep scan): {rec.get('recheck')}")
    return "\n".join(lines)


def claude_verdict(pack: str, timeout: int = 90) -> tuple[str, str]:
    """Second, different-model verifier. Returns (VERIFIED|REJECTED|UNAVAILABLE, reason)."""
    if os.environ.get("AQ_TEST_NO_IMSG") or os.environ.get("COMPLETENESS_NO_MODEL"):
        return "UNAVAILABLE", "model verifier disabled in this environment"
    prompt = ("You are an independent auditor checking another agent's claimed fix. Use ONLY the raw evidence below. "
              "Reply with one line: 'VERDICT: VERIFIED - <reason>' if the evidence proves the finding is resolved, "
              "otherwise 'VERDICT: REJECTED - <what is missing>'.\n\n" + pack)
    claude = os.environ.get("CLAUDE_BIN") or str(Path.home() / ".local" / "bin" / "claude")
    try:
        proc = subprocess.run([claude, "-p", prompt, "--model", os.environ.get("COMPLETENESS_VERIFIER_MODEL", "haiku")],
                              capture_output=True, text=True, timeout=timeout, check=False)
    except Exception as exc:
        return "UNAVAILABLE", f"{type(exc).__name__}"
    out = (proc.stdout or "").strip()
    m = re.search(r"VERDICT:\s*(VERIFIED|REJECTED)\b[\s:-]*(.*)", out)
    if not m:
        return "UNAVAILABLE", out[:160] or f"rc={proc.returncode}"
    return m.group(1), m.group(2).strip()[:240]


def verify(q: Path, st: dict, now: float | None = None, use_model: bool = True, only: str | None = None,
           cap: int = VERIFY_CAP_TICK, model=None) -> list[dict]:
    model = model or claude_verdict
    done = []
    for fp, rec in st["findings"].items():
        if only and fp != only:
            continue
        if rec.get("status") == "staged":
            d = _find_ticket(q, rec.get("ticket") or "")
            if d and d.parent.name != "ready" and (d / "RESULT.md").exists():
                first = _first_line(d / "RESULT.md")
                rec["status"] = "resolved" if first.startswith("STATUS: SUCCESS") else "open"
                rec["resolution"] = f"ticket {rec['ticket']} {first}"
                rec["resolved_at"] = stamp(now)
        if rec.get("status") != "resolved":
            continue
        if len(done) >= cap:
            break
        rec["recheck"] = recheck(q, fp, now)
        if not rec["recheck"] and str(rec.get("resolution", "")).startswith("Instinct confirmed"):
            # Instinct's sources say it is handled but the Mini's ledger still shows it open: the ledger is stale.
            rec["status"] = "ledger-mismatch"
            rec["next_action"] = "Update the Mini ledger row from Instinct's evidence (or show Instinct the record that says otherwise)."
            rec["verifier"] = "deterministic recheck: Mini ledger still open while Instinct confirmed it handled"
            _bump(st, "ledger_mismatches")
            _event(q, "completeness-ledger-mismatch", f"{fp} Instinct confirmed handled; Mini source still open", now)
            done.append(rec)
            continue
        if not rec["recheck"]:
            rec["status"] = "verify-failed"
            rec["verifier"] = "deterministic recheck: condition still detected"
            _bump(st, "false_completions")
            _event(q, "completeness-verify-failed", f"{fp} condition still present after claimed fix", now)
            done.append(rec)
            continue
        if rec["cat"] == "unrecorded" and rec.get("board_id"):
            state, detail = board_apply_state(q, rec["board_id"], rec.get("resolved_at", ""))
            rec["board_apply"] = f"{state}: {detail}"
            if state != "applied":
                rec["verifier"] = f"recheck=PASS; waiting for the Board write to land ({state})"
                done.append(rec)
                continue  # not a false completion; the drain has not applied it yet, so re-check next tick
        verdict, why = model(_evidence_pack(q, rec)) if use_model else ("UNAVAILABLE", "model verifier skipped")
        rec["verifier"] = f"recheck=PASS; claude={verdict}: {why}"
        rec["verified_at"] = stamp(now)
        if verdict == "REJECTED":
            rec["status"] = "verify-failed"
            _bump(st, "false_completions")
            _event(q, "completeness-verify-failed", f"{fp} claude rejected: {why}", now)
            reflect(q, st, rec, False, now)
        elif verdict == "VERIFIED":
            reflect(q, st, rec, True, now)
            rec["status"] = "verified"
            _bump(st, "verified")
            _event(q, "completeness-verified", f"{fp} {rec['cat']} recheck=PASS claude=VERIFIED: {why}", now)
            try:
                import postmortem as pm
                pm.bump_metric("autonomous_recoveries", key=f"completeness:{fp}", detail=rec["title"], queue=q)
            except Exception:
                pass
        else:
            rec["status"] = "resolved"  # deterministic pass only; the model verdict is retried next tick
            _event(q, "completeness-verify-pending", f"{fp} recheck=PASS; model verifier {verdict}: {why}", now)
        done.append(rec)
    return done


def reflect(q: Path, st: dict, rec: dict, ok: bool, now: float | None = None) -> dict | None:
    """t1807u Reflexion for missed responsibilities: after the independent verifier's verdict, record the
    root cause and the recovery outcome as one evaluated lesson per category (merged counts, no new store),
    and when a category keeps recurring, stage one fix for the upstream decision point that let it slip.
    Never raises."""
    try:
        import postmortem as pm
        cat = rec.get("cat") or "unknown"
        cause = ROOT_CAUSE.get(cat, "unknown upstream decision point")
        rec["root_cause"] = cause
        how = "auto" if rec.get("auto") else ("instinct" if rec.get("instinct") else "ticket")
        les = pm.record_recovery_loop(
            route=f"completeness-{cat}-{how}", outcome="succeeded" if ok else "failed",
            evidence=f"{rec.get('fp')} {rec.get('title', '')[:160]} | verifier: {rec.get('verifier', '')[:160]}",
            situation=f"completeness audit missed {cat} responsibility: {cause}", component="completeness-audit",
            agent=str(rec.get("assigned_to") or rec.get("owner") or "")[:80], queue=q, refresh_digest=False)
        n = int((les or {}).get("success_count") or 0) + int((les or {}).get("failure_count") or 0)
        if les and cat != "repeated" and n and n % UPSTREAM_EVERY == 0:
            subject = f"upstream:{cat}:{n}"
            fp = fingerprint("repeated", subject)
            if fp not in st["findings"]:
                st["findings"][fp] = dict(
                    _f("repeated", subject,
                       f"Missed {cat} responsibilities recurred {n} times; fix the decision point: {cause}",
                       "Codex", f"Find where this slips ({cause}), change that code or rule, add a regression test that "
                                f"reproduces one of the recorded cases, then sweep open work for the same gap.",
                       [f"lesson {les.get('id')}", f"latest {rec.get('fp')}"], value="A"),
                    status="open", detected_at=stamp(now), source="reflexion")
                _event(q, "completeness-reflexion-upstream", f"{fp} {cat} n={n} lesson={les.get('id')}", now)
        return les
    except Exception:
        return None


# ---------------------------------------------------------------- Instinct channel (existing iMessage thread)
def instinct_brief(q: Path, st: dict, now: float | None = None) -> str:
    open_recs = [r for r in st["findings"].values() if r.get("status") in {"open", "queued", "staged", "verify-failed"}]
    open_recs.sort(key=lambda r: (not r.get("disputed"), r.get("detected_at", "")))
    counts = {c: sum(1 for r in open_recs if r["cat"] == c) for c in CATEGORIES}
    mine = [r for r in open_recs if r.get("instinct")][:5]
    lines = ["Completeness audit from the Mini (independent oversight check). This thread is the audit channel: "
             "any reply line starting with AUDIT is picked up by the Mini automatically and turned into assigned work, "
             "so nothing needs forwarding.",
             "Open items by type: " + ", ".join(f"{c} {n}" for c, n in counts.items()) + "."]
    if mine:
        lines.append("Yours to check or close:")
        for r in mine:
            link = next((e for e in r.get("evidence", []) if e.startswith("https://")), "")
            lines.append(f"{r['fp']}: {r['title']}{' ' + link if link else ''}")
            if r.get("disputed") and r.get("evidence"):
                lines.append("  IDs: " + PATHISH.sub("", r["evidence"][0])[:300])
    lines += ["Please cross-check your sources (email, texts, calendar, LinkedIn) for anything important we missed.",
              "Reply with one line per item, starting exactly with:",
              "AUDIT FINDING: what was missed | owner: who | evidence: link or detail",
              "AUDIT VERIFIED: CA-id (when you confirm one is done) or AUDIT REJECTED: CA-id reason",
              "or AUDIT OK if you found nothing new (add 'sources:' and the sources you could read)."]
    body = "\n".join(lines)
    body = PATHISH.sub("", body)
    return body


def send_instinct_brief(q: Path, st: dict, now: float | None = None, sender=None) -> str:
    body = instinct_brief(q, st, now)
    if sender:
        return sender(INSTINCT, body)
    tmp = Path(q) / "handoffs" / f"completeness-brief-{now_et(now):%Y%m%d-%H%M}.txt"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(body + "\n", encoding="utf-8")
    proc = subprocess.run(["/bin/bash", str(TOOLS / "imsg_send.sh"), INSTINCT, str(tmp)],
                          capture_output=True, text=True, timeout=120, check=False)
    out = (proc.stdout or proc.stderr or "").strip().splitlines()
    return out[-1] if out else f"rc={proc.returncode}"


def ingest_instinct(q: Path, text: str, rowid: str = "", who: str = "Instinct", now: float | None = None) -> dict:
    """Called by agent_auto_answer.tick for 'AUDIT ...' replies in the Instinct thread. No Rodney forwarding.
    One iMessage may carry several lines (AUDIT VERIFIED / REJECTED / FINDING / OK, plus 'sources:'); each is handled."""
    st = load_state(q)
    actions, fps, sources = [], [], ""
    for line in (text or "").splitlines():
        line = line.strip()
        if line.lower().startswith("sources:"):
            sources = line.split(":", 1)[1].strip()[:300]
            continue
        m = AUDIT_RE.match(line)
        if not m:
            continue
        kind, rest = m.group(1).upper(), m.group(2).strip()
        actions.append(kind.lower())
        if kind == "OK":
            _bump(st, "instinct_ok")
            if "sources:" in rest.lower():
                sources = rest.lower().split("sources:", 1)[1].strip()[:300]
        elif kind in {"VERIFIED", "REJECTED"}:
            for fp in FP_RE.findall(rest):
                rec = st["findings"].get(fp)
                if not rec:
                    continue
                fps.append(fp)
                rec["instinct_check"] = f"{kind} {stamp(now)} row={rowid}: {rest[:240]}"
                _bump(st, f"instinct_{kind.lower()}")
                if kind == "VERIFIED" and rec.get("status") in {"open", "queued"}:
                    # Instinct confirmed from its own sources that the item is handled; the Mini re-derives it on the
                    # next deep scan before counting it verified, so a wrong confirmation reopens the finding.
                    rec["status"] = "resolved"
                    rec["resolution"] = f"Instinct confirmed from its sources: {rest[:200]}"
                    rec["resolved_at"] = stamp(now)
                if kind == "REJECTED":
                    if rec.get("status") in {"verified", "resolved"}:
                        rec["status"] = "verify-failed"
                        _bump(st, "false_completions")
                    else:
                        rec["disputed"] = rest[:240]  # Instinct disputes the finding itself: the owner must show the IDs
                _event(q, f"completeness-instinct-{kind.lower()}", f"{fp} row={rowid}: {rest[:200]}", now)
        else:
            parts = [p.strip() for p in rest.split("|")]
            what = parts[0][:200] if parts else rest[:200]
            owner = next((p.split(":", 1)[1].strip() for p in parts if p.lower().startswith("owner:")), "") or "Grok coordinator"
            evid = next((p.split(":", 1)[1].strip() for p in parts if p.lower().startswith("evidence:")), "")
            f = _f("inbound" if re.search(r"email|mail|text|message|repl|invit|call|rfp", what, re.I) else "commitments",
                   f"instinct:{what.lower()[:120]}", f"Instinct found: {what}", owner,
                   "Confirm against the underlying record, then do the follow-through or record why none is owed.",
                   [f"Instinct iMessage row {rowid}: {what}", evid], value="A")
            f["source"] = "instinct"
            f["instinct"] = owner.lower().startswith("instinct")
            if f["fp"] not in st["findings"]:
                st["findings"][f["fp"]] = dict(f, status="open", detected_at=stamp(now))
                _bump(st, "detected")
                _bump(st, "instinct_findings")
                _event(q, "completeness-instinct-finding", f"{f['fp']} row={rowid} owner={owner}: {what}", now)
            fps.append(f["fp"])
    if sources:
        st["instinct_sources"] = {"at": stamp(now), "row": rowid, "sources": sources}
    save_state(q, st)
    if not actions:
        return {"action": "ignored", "rowid": rowid}
    return {"action": "+".join(dict.fromkeys(actions)), "rowid": rowid, "fps": fps, "fp": fps[0] if fps else "",
            "sources": sources}


STOP = {"the", "and", "for", "not", "with", "from", "that", "this", "has", "was", "but", "nov", "dec", "owner",
        "evidence", "instinct", "found", "can't", "cant", "receive", "files", "episode", "downloaded"}


def _tokens(text: str) -> set:
    return {t for t in re.findall(r"[a-z0-9]{3,}", (text or "").lower()) if t not in STOP and not t.isdigit()}


def covered_by_existing(q: Path, rec: dict) -> str | None:
    """An open ready/ ticket already owns this (2+ distinctive words shared with its folder name or title)."""
    want = _tokens(rec.get("title", "") + " " + rec.get("subject", ""))
    if not want:
        return None
    for d in _dirs(Path(q) / "ready"):
        if (d / "RESULT.md").exists() or (d / "FINDING").exists():
            continue
        have = _tokens(d.name.replace("-", " ") + " " + _read(d / "TASK.md", 300))
        if len(want & have) >= 2:
            return d.name
    return None


# ---------------------------------------------------------------- tick (called by operating_loop.py)
def assign(q: Path, st: dict, findings: list[dict], now: float | None = None, stage: bool = True) -> dict:
    res = {"new": [], "auto_resolved": [], "staged": [], "queued": 0, "cleared": []}
    current = {f["fp"] for f in findings}
    for f in findings:
        if f["fp"] not in st["findings"]:
            st["findings"][f["fp"]] = dict(f, status="open", detected_at=stamp(now))
            res["new"].append(f["fp"])
            _bump(st, "detected")
            _bump(st, f"detected_{f['cat']}")
            _event(q, "completeness-finding", f"{f['fp']} {f['cat']} owner={f['owner']}: {f['title']}", now)
            if f["cat"] == "repeated":
                _bump(st, "repeated_mistakes")
            try:  # t1807u: behavior metric, missed responsibilities discovered without Rodney
                import postmortem as pm
                pm.bump_metric("missed_discovered", key=f"completeness:{f['fp']}", detail=f"{f['cat']}: {f['title'][:120]}", queue=q)
                if f.get("cat") == "learning":   # t1809u: the learning loop found a gap in itself
                    pm.bump_metric("learning_gaps_found", key=f"learning:{f['fp']}", detail=f['title'][:120], queue=q)
            except Exception:
                pass
    # condition gone without our action (someone else did it): close quietly, count as recorded elsewhere
    for fp, rec in st["findings"].items():
        if rec.get("status") in {"open", "queued"} and fp not in current and rec.get("source") not in ("instinct", "reflexion"):
            rec["status"] = "cleared"
            rec["cleared_at"] = stamp(now)
            res["cleared"].append(fp)
    today = now_et(now).strftime("%Y-%m-%d")
    staged_today = int(st["metrics"].get("by_day", {}).get(today, {}).get("tickets_staged", 0))
    staged_tick = 0
    order = sorted(st["findings"].items(), key=lambda kv: (kv[1].get("value", "C"), kv[1].get("detected_at", "")))
    for fp, rec in order:  # VALUE A findings get the limited ticket slots first
        if rec.get("status") not in {"open", "queued"}:
            continue
        if rec.get("auto") == "stage-done-row" and rec.get("folder"):
            if not stage or len(res["auto_resolved"]) >= AUTO_CAP_TICK:
                continue
            rows = stage_done_row(q, Path(rec["folder"]), source=f"completeness-audit {fp}", now=now)
            rec["status"] = "resolved"
            rec["resolution"] = f"auto: staged {len(rows)} keyed Done rows for {rec.get('board_id')}" if rows else \
                                "auto: Done row already present"
            rec["resolved_at"] = stamp(now)
            rec["assigned_to"] = "Mini board-sync (Codex lane, deterministic)"
            res["auto_resolved"].append(fp)
            _bump(st, "auto_resolved")
            continue
        if re.match(r"(needs )?rodney", (rec.get("owner") or "").strip(), re.I):
            rec["status"] = "needs-rodney"
            rec["assigned_to"] = "Needs Rodney list (refresh_waiting_on_rodney + morning Mini prep)"
            continue  # only Rodney can act; it already sits on his list, so no ticket and no text
        if rec.get("instinct") and (rec["cat"] == "commitments" or (rec.get("owner") or "").lower().startswith("instinct")):
            rec["status"] = "queued"
            rec["assigned_to"] = rec.get("owner") or "Instinct"
            res["queued"] += 1
            continue  # goes out in the Instinct brief through the existing iMessage thread
        aggregate = rec.get("subject", "").startswith(("handoffs-open:", "agentq:", "board:lane-run-backlog", "board:google-outbox"))
        if rec["cat"] in {"inbound", "commitments"} and not aggregate:
            owner_ticket = covered_by_existing(q, rec)
            if owner_ticket:
                rec["status"] = "covered"
                rec["assigned_to"] = f"existing ticket ready/{owner_ticket}"
                _event(q, "completeness-covered", f"{fp} already owned by {owner_ticket}", now)
                continue
        if not stage or staged_tick >= TICKET_CAP_TICK or staged_today >= TICKET_CAP_DAY:
            if rec.get("status") == "open":
                rec["status"] = "queued"
            res["queued"] += 1
            continue
        name = stage_ticket(q, rec, now)
        if name:
            rec["status"] = "staged"
            rec["ticket"] = name
            rec["assigned_to"] = f"{rec['owner']} via ready/{name} (Codex lane)"
            res["staged"].append(name)
            staged_tick += 1
            staged_today += 1
            _bump(st, "tickets_staged")
    return res


def tick(q: Path, now: float | None = None, force: bool = False, use_model: bool = True, stage: bool = True,
         send_brief: bool = True, sender=None, model=None) -> dict:
    q = Path(q)
    now = time.time() if now is None else float(now)
    if (q / "state" / "completeness-audit.OFF").exists():
        return {"ran": False, "skip": "state/completeness-audit.OFF"}
    st = load_state(q)
    out = {"ran": False}
    if force or now - float(st.get("last_scan", 0)) >= SCAN_EVERY_S:
        deep = now_et(now).weekday() == 6 and now - float(st.get("last_deep", 0)) > 6 * 86400  # weekly deep pass
        findings = scan(q, now, deep=deep)
        out.update(assign(q, st, findings, now, stage=stage))
        out.update(ran=True, found=len(findings), deep=deep)
        st["last_scan"] = now
        if deep:
            st["last_deep"] = now
        st["last_counts"] = {c: sum(1 for f in findings if f["cat"] == c) for c in CATEGORIES}
        _event(q, "completeness-scan", f"found={len(findings)} new={len(out['new'])} auto={len(out['auto_resolved'])} "
                                       f"staged={len(out['staged'])} queued={out['queued']} deep={int(deep)} "
                                       + " ".join(f"{k}={v}" for k, v in st["last_counts"].items()), now)
    out["verified"] = [{"fp": r["fp"], "status": r["status"], "verifier": r.get("verifier", "")}
                       for r in verify(q, st, now, use_model=use_model, model=model)]
    if send_brief and now_et(now).hour >= 9 and now - float(st.get("last_brief", 0)) >= BRIEF_EVERY_S:
        try:
            res = send_instinct_brief(q, st, now, sender=sender)
            st["last_brief"] = now
            st["last_brief_result"] = res
            _event(q, "completeness-instinct-brief", res, now)
            out["brief"] = res
        except Exception as exc:
            _event(q, "completeness-instinct-brief-error", type(exc).__name__, now)
    save_state(q, st)
    return out


def metrics(q: Path) -> dict:
    st = load_state(q)
    by = {}
    for r in st["findings"].values():
        by.setdefault(r.get("status", "?"), 0)
        by[r.get("status", "?")] += 1
    m = {k: v for k, v in st["metrics"].items() if k != "by_day"}
    return {"by_status": by, "totals": m, "last_counts": st.get("last_counts"), "last_scan": stamp(st.get("last_scan", 0))}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--queue", default=os.environ.get("AGENT_QUEUE", str(Path.home() / "agent-queue")))
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan"); s.add_argument("--json", action="store_true"); s.add_argument("--deep", action="store_true")
    t = sub.add_parser("tick"); t.add_argument("--force", action="store_true"); t.add_argument("--no-model", action="store_true")
    t.add_argument("--no-stage", action="store_true"); t.add_argument("--no-brief", action="store_true")
    v = sub.add_parser("verify"); v.add_argument("--fp"); v.add_argument("--no-model", action="store_true")
    r = sub.add_parser("recheck"); r.add_argument("--fp", required=True)
    b = sub.add_parser("instinct-brief"); b.add_argument("--send", action="store_true")
    sub.add_parser("metrics")
    so = sub.add_parser("sources"); so.add_argument("--no-recover", action="store_true")
    ch = sub.add_parser("channels"); ch.add_argument("--json", action="store_true")
    cv = sub.add_parser("coverage"); cv.add_argument("--channel", required=True, choices=AUDIT_CHANNELS)
    cv.add_argument("--level", required=True, choices=COVERAGE_LEVELS); cv.add_argument("--detail", default="")
    cv.add_argument("--evidence", default="")
    oc = sub.add_parser("outcomes"); oc.add_argument("--json", action="store_true")
    oa = sub.add_parser("outcome-add"); oa.add_argument("--json", required=True)
    oo = sub.add_parser("outcome-observe"); oo.add_argument("--id", required=True); oo.add_argument("--json", required=True)
    ox = sub.add_parser("outcome-close"); ox.add_argument("--id", required=True)
    ox.add_argument("--status", required=True, choices=sorted(TERMINAL_STATUSES)); ox.add_argument("--evidence", required=True)
    ox.add_argument("--coverage", default="full_thread_verified", choices=COVERAGE_LEVELS); ox.add_argument("--rodney-message", default="")
    a = ap.parse_args(argv)
    q = Path(a.queue)
    if a.cmd == "scan":
        fs = scan(q, deep=a.deep)
        if a.json:
            print(json.dumps(fs, indent=1))
        else:
            for f in fs:
                print(f"{f['fp']}\t{f['cat']}\t{f['owner']}\t{'AUTO ' if f['auto'] else ''}{f['title']}")
            print(f"total={len(fs)} " + " ".join(f"{c}={sum(1 for f in fs if f['cat'] == c)}" for c in CATEGORIES))
        return 0
    if a.cmd == "tick":
        print(json.dumps(tick(q, force=a.force, use_model=not a.no_model, stage=not a.no_stage,
                              send_brief=not a.no_brief), indent=1, default=str))
        return 0
    if a.cmd == "verify":
        st = load_state(q)
        res = verify(q, st, use_model=not a.no_model, only=a.fp, cap=50)
        save_state(q, st)
        print(json.dumps([{k: r.get(k) for k in ("fp", "status", "verifier", "resolution")} for r in res], indent=1))
        return 0
    if a.cmd == "recheck":
        ok = recheck(q, a.fp)
        print(f"{a.fp} {'CLEARED' if ok else 'STILL PRESENT'}")
        return 0 if ok else 1
    if a.cmd == "instinct-brief":
        st = load_state(q)
        if a.send:
            res = send_instinct_brief(q, st)
            st["last_brief"] = time.time(); st["last_brief_result"] = res
            save_state(q, st)
            _event(q, "completeness-instinct-brief", res)
            print(res)
        else:
            print(instinct_brief(q, st))
        return 0
    if a.cmd == "metrics":
        print(json.dumps(metrics(q), indent=1))
        return 0
    if a.cmd == "sources":
        import source_freshness as sf
        rows = sf.check(q, recover_stale=not a.no_recover)
        for r_ in rows:
            print(f"{r_['source']}\t{r_['status']}\tlast_live_read={r_['last_success_et'] or 'never'}\tage_h={r_['age_h']}"
                  f"\tlimit_h={r_['fresh_limit_h']}\t{r_['detail']}\trecovery={(r_.get('recovery') or {}).get('action', '-')}")
        return 0 if all(not r_["finding"] for r_ in rows) else 1
    if a.cmd == "channels":
        rep = channel_report(q)
        if a.json:
            print(json.dumps(rep, indent=1, default=str))
        else:
            for r_ in rep:
                print(f"{r_['channel']}\tfreshness={r_['freshness']['status']}(age_h={r_['freshness']['age_h']})"
                      f"\tcoverage={r_['coverage']}\tfully_audited={r_['fully_audited']}\tstatus={r_['status']}\t{r_['coverage_detail']}")
        return 0 if all(r_["fully_audited"] for r_ in rep) else 1
    if a.cmd == "coverage":
        print(json.dumps(record_coverage(q, a.channel, a.level, a.detail, a.evidence), indent=1))
        return 0
    if a.cmd == "outcomes":
        d = load_outcomes(q)
        if a.json:
            print(json.dumps(d, indent=1, default=str))
        else:
            for oid, r_ in sorted(d["outcomes"].items()):
                print(f"{oid}\t{r_.get('status')}\tdue={r_.get('due', '')}\tfollow_up_after={r_.get('follow_up_after', '')}"
                      f"\t{r_.get('next_action', '')}")
        return 0
    if a.cmd == "outcome-add":
        print(json.dumps(upsert_outcome(q, json.loads(a.json)), indent=1, default=str))
        return 0
    if a.cmd == "outcome-observe":
        print(json.dumps(observe_outcome(q, a.id, json.loads(a.json)), indent=1, default=str))
        return 0
    if a.cmd == "outcome-close":
        print(json.dumps(close_outcome(q, a.id, a.status, a.evidence, a.coverage, a.rodney_message), indent=1, default=str))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
