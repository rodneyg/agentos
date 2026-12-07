#!/usr/bin/env python3
"""Grok-free auto-answer for Instinct (and Dots) questions that standing rules already cover.

Incident: 2026-11-20 10:02:58 PM ET Instinct asked whether to keep past employers on
resumes, with 4 applications waiting. No answer went out until 8:00 AM ET, so
Instinct sat idle all night. Grok was away or conserving, and nothing on the Mini
replied from TASK_RULES.md or application_answers.md.

This module matches inbound agent questions against those files (and other
RECORD_FILES) and, when a standing rule already answers, replies within minutes
through the existing imsg_send.sh path. Questions the files do not cover are
written to an escalation flag, not guessed, and not sent to Rodney unless they
are in the short list only he can decide.

No Grok calls. Runs from watchdog even when state/ENDURANCE_NO_GROK exists.

  python3 tools/agent_auto_answer.py --queue Q match --question "..."
  python3 tools/agent_auto_answer.py --queue Q tick [--lookback-min 20] [--no-send]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import needs_rodney_guard as nrg  # noqa: E402

ET = dt.timezone(dt.timedelta(hours=-5))
QUEUE_DEFAULT = Path.home() / "agent-queue"
INSTINCT = "+15555550101"
DOTS = "+15555550102"
HANDLES = {"instinct": INSTINCT, "dots": DOTS}
LOOKBACK_MIN = 20
STATE_REL = "dispatch/agent-auto-answer.tsv"
STATE_HEADER = "rowid\thandle\taction\trule\tanswered_at_et\n"
ALERT_KIND = "AGENT-QUESTION"
QUESTION_RE = re.compile(
    r"(\?|"
    r"\bshould i\b|\bdo i keep\b|\bdo we keep\b|\bcan i\b|\bcan we\b|"
    r"\bwhat (?:should|do) i\b|"
    r"\bkeep or (?:drop|remove)\b|\bleave them on\b|\binclude past\b|\bremove past\b|"
    r"\bplease confirm\b|\bconfirm (?:that|whether|if|this)\b)",
    re.I,
)


def now_et(when=None) -> dt.datetime:
    if when is None:
        return dt.datetime.now().astimezone()
    if when.tzinfo is None:
        return when.replace(tzinfo=ET)
    return when.astimezone()


def stamp(when=None) -> str:
    return now_et(when).strftime("%Y-%m-%d %H:%M:%S ET")


def records_text(queue: Path) -> str:
    return nrg.standing_answers(queue)


# Each rule: (name, regex, answer, source_needles that must appear in the standing files
# when those files exist; if the files are missing, the built-in answer still applies
# because the same text lives in TASK_RULES / application_answers on the live Mini).
RULES = (
    (
        "past_employers_stay",
        re.compile(
            r"(past|previous|prior|old) employ(?:er|ers|ment)|keep .{0,40}(employers?|jobs?|roles?) "
            r"on (the )?resume|remove .{0,40}(past|previous|prior).{0,20}(employer|job)|"
            r"leave (them|past employers|previous jobs) on",
            re.I,
        ),
        (
            "Yes, keep every past employer already on the verified resume. Tailor a copy of "
            "that resume for the role, using only true facts. Do not invent jobs, titles, "
            "dates, metrics, or skills, and do not drop true work history. FormerCo, Staff Software Engineer, Nov 2025 - Present (per Rodney's LinkedIn, Dec 2 2026). "
            "Never mention any business entity or products as employment."
        ),
        ("never mention any business entity", "formerco, staff software engineer", "use only true facts"),
    ),
    (
        "never_mention_llc",
        re.compile(
            r"\b(llc|limited liability|own business|owns a business|side (work|project)|"
            r"conflict of interest|outside (work|employment|activities)|"
            r"disclose .{0,20}(llc|business|products?)|mention .{0,20}llc|products as employment)\b",
            re.I,
        ),
        (
            "Never mention any business entity, own business, products, side work, or secondary employment. "
            "Never answer No (that would be false) and never auto-answer Yes. Skip the question "
            "when it is optional. When it is required, or it is a conflict-of-interest or "
            "outside-work question, hold the application and park it for Rodney with the exact "
            "question text. Do not submit."
        ),
        ("never disclose", "never mention any business entity"),
    ),
    (
        "formerco_present",
        re.compile(
            r"\b(current employer|formerco (end|termination|present|current)|end date at formerco|"
            r"still at formerco|write present)\b",
            re.I,
        ),
        (
            "FormerCo, Staff Software Engineer, Nov 2025 - Present (per Rodney's LinkedIn, Dec 2 2026). "
            "If a form requires a current employer, enter FormerCo."
        ),
        ("formerco", "present"),
    ),
    (
        "relocation",
        re.compile(r"\brelocat(?:e|ing|ion)\b|\bopen to moving\b|\bmove to\b", re.I),
        "No. Rodney is not open to relocating. US remote only.",
        ("not open to relocating", "us remote only", "relocat"),
    ),
    (
        "how_heard",
        re.compile(r"\bhow did (you|he|rodney) hear\b|\bhow did you hear about (this|us|the role)\b", re.I),
        "Google.",
        ("how did you hear", "google"),
    ),
    (
        "accommodations",
        re.compile(r"\baccommodations?( to perform| needed)?\b", re.I),
        "No accommodations needed.",
        ("no accommodations needed",),
    ),
    (
        "legal_name",
        re.compile(r"\b(legal name|full name|what name should i use)\b", re.I),
        "Example Owner (first Rodney, last Owner, suffix Jr).",
        ("rodney Owner jr",),
    ),
    (
        "zip",
        re.compile(r"\bzip(?: code)?\b", re.I),
        "No ZIP or postal code is on file. Skip any form that requires a ZIP/postal code or street address.",
        ("none on file",),
    ),
    (
        "no_local_paths",
        re.compile(r"\b(send|share|attach) .{0,40}(/Users/|~/|local (file|path)|file path)", re.I),
        "Never send local file paths to Instinct or Dots. Upload to Google Drive or another shareable link first, then send that link.",
        ("never send local file paths", "local file path"),
    ),
    (
        "no_interview_prep",
        re.compile(r"\binterview prep\b|\bprep (him|rodney) for (the |an )?interview\b", re.I),
        "No interview prep. Follow-up drafts only.",
        ("no interview prep", "interview prep"),
    ),
)


def _files_support_rule(records: str, needles: tuple[str, ...]) -> bool:
    if not records.strip():
        # Isolated tests may omit the files; built-in answers still stand.
        return True
    blob = records.lower()
    return any(n.lower() in blob for n in needles)


def match_question(question: str, queue: Path | None = None, context: str = "") -> dict:
    """Return action=answer or action=escalate for one question. Never guesses."""
    text = " ".join((question or "").split())
    records = records_text(Path(queue)) if queue else ""
    # Prefer the existing guard so needs-Rodney and auto-answer stay consistent.
    recorded = nrg.recorded_answer(text, context, queue)
    if recorded:
        return {
            "action": "answer",
            "text": recorded,
            "rule": "needs_rodney_guard.recorded_answer",
            "source": "TASK_RULES.md / application_answers.md",
        }
    # Route through the guard first so standing answers (Finni pay-range / t1140u)
    # are replied to, not escalated with "text Rodney now".
    try:
        gated = nrg.classify(text, context, queue)
        if (not gated.allowed) and gated.reason == "standing_answer" and (gated.default or "").strip():
            return {
                "action": "answer",
                "text": gated.default,
                "rule": "needs_rodney_guard.classify",
                "source": "needs_rodney_guard standing answer",
            }
    except Exception:
        pass
    blob = (text + " " + context).strip()
    for name, pattern, answer, needles in RULES:
        if pattern.search(blob) and _files_support_rule(records, needles):
            return {
                "action": "answer",
                "text": answer,
                "rule": name,
                "source": "TASK_RULES.md / application_answers.md",
            }
    return {
        "action": "escalate",
        "text": "",
        "rule": "uncovered",
        "source": "",
        "reason": "No standing rule covers this question. Do not guess.",
    }


def state_path(queue: Path) -> Path:
    return Path(queue) / STATE_REL


def load_seen(queue: Path) -> set[str]:
    path = state_path(queue)
    seen: set[str] = set()
    if not path.is_file():
        return seen
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[1:]:
            parts = line.split("\t")
            if parts and parts[0].strip():
                seen.add(parts[0].strip())
    except OSError:
        return seen
    return seen


def record_seen(queue: Path, rowid: str, handle: str, action: str, rule: str, when=None) -> None:
    path = state_path(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file():
        path.write_text(STATE_HEADER, encoding="utf-8")
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"{rowid}\t{handle}\t{action}\t{rule}\t{stamp(when)}\n")


def _event(queue: Path, event: str, detail: str, when=None) -> None:
    try:
        with (Path(queue) / "events.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp(when)}\twatchdog\t{event}\t{detail}\n")
    except OSError:
        pass


def write_escalation(queue: Path, handle: str, question: str, when=None) -> None:
    queue = Path(queue)
    reason = (
        f"Uncovered {handle} question needs a human or Grok decision: "
        + " ".join((question or "").split())[:240]
    )
    try:
        import raise_alert
        raise_alert.raise_alert(queue, ALERT_KIND, reason, send_imsg=False)
    except Exception:
        flag = queue / f"ALERT-{ALERT_KIND}.flag"
        txt = queue / f"ALERT-{ALERT_KIND}.txt"
        body = f"{stamp(when)} ET ALERT {ALERT_KIND}\n{reason}\n"
        flag.write_text(f"{stamp(when)}\t{reason}\n", encoding="utf-8")
        txt.write_text(body, encoding="utf-8")
    _event(queue, "agent-question-escalate", reason, when=when)


def format_reply(answer: dict) -> str:
    text = (answer.get("text") or "").strip()
    # Short, direct, no em or en dashes.
    return text


def default_reader(handle: str, lookback_min: float):
    """Call imsg_read.py. Returns a list of {rowid, who, text, time}."""
    script = TOOLS / "imsg_read.py"
    proc = subprocess.run(
        [sys.executable, str(script), handle, str(lookback_min), "--json"],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if proc.returncode != 0:
        return []
    raw = proc.stdout.strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if isinstance(data, dict):
        data = data.get("messages") or data.get("rows") or []
    out = []
    for row in data or []:
        if isinstance(row, dict):
            out.append(row)
    return out


def is_question(text: str, who: str) -> bool:
    if (who or "").lower() in {"me", "us", "rodney"}:
        return False
    raw = (text or "").strip()
    if not raw:
        return False
    # Reactions and quote-echoes are not new questions from the agent.
    if re.match(r"^(Reacted|Loved|Liked|Emphasized|Laughed|Disliked)\b", raw, re.I):
        return False
    stripped = re.sub(r"https?://\S+", "", raw).strip()
    if not stripped:
        return False
    return bool(QUESTION_RE.search(stripped))


DONE_RE = re.compile(r"^\s*DONE\s+(T-\d+)\b", re.I)
# t1807u: an agent's blocker report ("I couldn't get past the passkey on Studio") is a decision point too.
BLOCKER_RE = re.compile(r"\b(can'?t|cannot|couldn'?t|unable|blocked|stuck|failed|won'?t let|no access|passkey|"
                        r"verify it'?s you|sign.?in (?:wall|required|prompt)|2fa|locked out)\b", re.I)
ROUTE_REASONS = {"proven_path", "capability_route", "regular_chrome_untried"}


def route_agent_blocker(queue: Path, name: str, text: str, now=None) -> dict | None:
    """Reflexion at the delegation decision point (t1807u): when Instinct or Dots reports a blocker (or asks
    to escalate) on work a recorded lesson or capability route says another agent can do, record the failed
    route, stage the work on the proven agent's lane, and tell the reporting agent. Never asks Rodney.
    Returns None when no route applies (existing answer/escalate behavior continues)."""
    try:
        d = nrg.classify(text, "agent blocker report", queue)
    except Exception:
        return None
    if d.allowed or d.reason not in ROUTE_REASONS:
        return None
    target = (d.default or "").lower()
    if name.lower() in target.split("route to", 1)[-1][:60]:
        return None  # the route is the reporting agent itself; nothing to hand over
    tid = (re.search(r"\bT-\d+\b", text) or [""])[0]
    try:
        import postmortem
        postmortem.record_recovery_loop(route=name.lower(), outcome="failed", evidence=text[:300],
                                        situation=re.sub(r"\bT-\d+\b", "", text)[:300], component="agent-handoff",
                                        agent=name, queue=queue, refresh_digest=False)
    except Exception:
        pass
    staged = nrg.stage_default_ticket(queue, text, f"{name} reported this blocker in the agent thread", d.default,
                                      d.reason, task=tid, now=now)
    if not staged:
        return None
    lesson = (re.search(r"PM-\d+", d.default or "") or [""])[0]
    reply = (f"Thanks. The Mini is taking this one{(' (' + tid + ')') if tid else ''} on the proven path"
             f"{(' from ' + lesson) if lesson else ''}. No need to retry it or ask Rodney.")
    _event(queue, "agent-blocker-rerouted", f"{name} {tid} reason={d.reason} -> {staged.get('id')} lane={staged.get('lane')}",
           when=now)
    return {"staged": staged, "reason": d.reason, "reply": reply, "route": d.default}
AUDIT_LINE_RE = re.compile(r"^\s*AUDIT\s+(FINDING|OK|VERIFIED|REJECTED)\b", re.I)


def close_done_report(queue: Path, text: str, who: str = "", home: Path | None = None, now=None) -> str:
    """Nov 22 2026 (t1140u part 7): Instinct replied "DONE T-11705. 6 submitted, 2 skipped" at 08:10 ET. The
    handoff folder had no RESULT.md, auto-answer escalated the report as an uncovered question, and
    apply_stager kept reporting "open: T-11705..." so no new Instinct batch went out for 3 hours.
    A DONE report from an agent now closes its open handoff folder (RESULT.md, agent-reported; receipts are
    still verified from Gmail separately). Returns the closed task id, or "" when nothing was closed."""
    m = DONE_RE.match(text or "")
    if not m:
        return ""
    tid = m.group(1)
    home = Path(home or Path.home())
    for folder in sorted(home.glob(f"{tid}-*")):
        if not folder.is_dir() or (folder / "RESULT.md").exists():
            continue
        if not any((folder / f).exists() for f in ("SENT.txt", "instinct-message.txt", "batch.json", "TASK.md")):
            continue
        body = (f"STATUS: SUCCESS\n\nRESULT: {who or 'agent'} reported DONE {tid} at {stamp(now)} "
                f"(agent-reported; Gmail receipts verified separately).\n\n{text.strip()}\n")
        tmp = folder / "RESULT.md.tmp"
        tmp.write_text(body, encoding="utf-8")
        tmp.replace(folder / "RESULT.md")
        _event(queue, "agent-done-closed", f"{who or 'agent'} {tid} -> {folder.name}/RESULT.md", when=now)
        return tid
    return ""


def tick(queue: Path, lookback_min: float = LOOKBACK_MIN, send: bool = True,
         reader=None, send_fn=None, now=None, handles=None) -> dict:
    """Answer or escalate recent agent questions. send_fn is injected in tests."""
    queue = Path(queue)
    reader = reader or default_reader
    seen = load_seen(queue)
    results = {"answered": [], "escalated": [], "skipped": 0, "looked": 0}
    for name, handle in (handles or HANDLES).items():
        try:
            rows = reader(handle, lookback_min)
        except Exception as exc:  # noqa: BLE001
            _event(queue, "agent-auto-answer-read-error", f"{name}: {type(exc).__name__}: {exc}", when=now)
            continue
        for row in rows:
            results["looked"] += 1
            rowid = str(row.get("rowid") or row.get("id") or "")
            text = str(row.get("text") or row.get("body") or "")
            who = str(row.get("who") or row.get("from") or name)
            if not rowid or rowid in seen:
                results["skipped"] += 1
                continue
            # t1784u: Instinct's oversight findings come back in this same thread ("AUDIT FINDING: ...",
            # "AUDIT VERIFIED: CA-..", "AUDIT OK") and become audit findings directly; nobody forwards them.
            if AUDIT_LINE_RE.match(text) and (who or "").lower() not in {"me", "us", "rodney"}:
                try:
                    import completeness_audit
                    got = completeness_audit.ingest_instinct(queue, text, rowid=rowid, who=name)
                except Exception as exc:  # noqa: BLE001
                    got = {"action": f"error:{type(exc).__name__}"}
                record_seen(queue, rowid, handle, "audit-" + str(got.get("action")), got.get("fp") or "audit", when=now)
                results.setdefault("audit", []).append(got)
                _event(queue, "agent-audit-ingested", f"{name} row={rowid} {got.get('action')} {got.get('fp', '')}", when=now)
                continue
            if DONE_RE.match(text) and (who or "").lower() not in {"me", "us", "rodney"}:
                closed = close_done_report(queue, text, who=name, now=now)
                record_seen(queue, rowid, handle, "done-closed" if closed else "done", "done-report", when=now)
                results.setdefault("closed", []).append(closed or "")
                continue
            if (who or "").lower() not in {"me", "us", "rodney"} and BLOCKER_RE.search(text or ""):
                routed = route_agent_blocker(queue, name, text, now=now)
                if routed:
                    sent = False
                    if send:
                        if send_fn:
                            send_fn(handle, routed["reply"])
                            sent = True
                        else:
                            sent = _send(queue, handle, routed["reply"])
                    record_seen(queue, rowid, handle, "rerouted", routed["reason"], when=now)
                    results.setdefault("rerouted", []).append({"rowid": rowid, "handle": handle, "ticket": routed["staged"].get("id"),
                                                               "lane": routed["staged"].get("lane"), "sent": sent or not send})
                    continue
            if not is_question(text, who):
                results["skipped"] += 1
                continue
            decision = match_question(text, queue=queue)
            if decision["action"] == "answer":
                body = format_reply(decision)
                sent = False
                if send:
                    if send_fn:
                        send_fn(handle, body)
                        sent = True
                    else:
                        sent = _send(queue, handle, body)
                record_seen(queue, rowid, handle, "answer" if (sent or not send) else "answer-unsent",
                            decision["rule"], when=now)
                results["answered"].append({"rowid": rowid, "handle": handle, "rule": decision["rule"], "sent": sent or not send})
                _event(queue, "agent-auto-answer", f"{name} rule={decision['rule']} sent={int(sent or not send)}", when=now)
            else:
                write_escalation(queue, name, text, when=now)
                record_seen(queue, rowid, handle, "escalate", "uncovered", when=now)
                results["escalated"].append({"rowid": rowid, "handle": handle, "question": text[:200]})
    return results


def _send(queue: Path, handle: str, body: str) -> bool:
    script = TOOLS / "imsg_send.sh"
    if not script.is_file():
        return False
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as fh:
        fh.write(body.strip() + "\n")
        path = fh.name
    try:
        proc = subprocess.run(
            ["/bin/bash", str(script), handle, path],
            capture_output=True, text=True, timeout=120, check=False,
            cwd=str(queue),
        )
        return proc.returncode == 0 and "SENT" in (proc.stdout or "")
    except Exception:
        return False
    finally:
        try:
            Path(path).unlink()
        except OSError:
            pass


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cmd", choices=["match", "tick"])
    parser.add_argument("--queue", default=str(QUEUE_DEFAULT))
    parser.add_argument("--question", default="")
    parser.add_argument("--lookback-min", type=float, default=LOOKBACK_MIN)
    parser.add_argument("--no-send", action="store_true")
    args = parser.parse_args(argv)
    queue = Path(args.queue)
    if args.cmd == "match":
        print(json.dumps(match_question(args.question, queue=queue), indent=2))
        return 0
    out = tick(queue, lookback_min=args.lookback_min, send=not args.no_send)
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
