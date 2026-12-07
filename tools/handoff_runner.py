#!/usr/bin/env python3
"""Deterministic Instinct / Dots application handoff (COS-42, Nov 22 2026). Zero AI.

Why: handoff tickets (T-*-handoff-instinct-apply-*, T-*-handoff-dots-*) ran on the Codex headless lane,
so when Codex hit its limit (12:42 ET, reset Nov 28) no application batch could go out. The capacity
guardian also called an idle Instinct "unresponsive" and rerouted the handoff to that same dead lane, and
"agent busy" treated a long LinkedIn sweep as an open apply batch. Sending a batch is ordinary code:
build_batch.py + a fixed message template + imsg_send.sh (allowlisted, duplicate-blocked).

Busy rule (priority over long sweeps): the agent is busy only with an open APPLY batch (handoffs/sent.tsv
row for this agent, no "DONE <task>" reply, sent under 60 min (Instinct) / 45 min (Dots) ago). Other open
work (a LinkedIn sweep) does not block: the message asks the agent to do this batch at its next safe
stopping point, then resume the sweep (preemption at a safe boundary).
Defers (exit 75, DEFERRED.md + RESULT DEFERRED reason): Rodney active in the thread in the last 10 min,
desktop busy for a Dots real-browser batch, open apply batch.

  handoff_runner.py TASKDIR [--dry-run]
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import holidays

TOOLS = Path(__file__).resolve().parent
Q = Path(os.environ.get("AQ_ROOT") or TOOLS.parent)
HANDLES = {"instinct": "+15555550101", "dots": "+15555550102"}
# t1921u (Dec 2 2026, permanent): carried in every Instinct / Dots handoff so the rule travels with the work.
CONSEQUENTIAL_LINE = ("Rodney's standing rule: do not make consequential changes to his employment history or resume facts, money, "
                      "legal or IP commitments, relationships, sensitive personal information, or anything irreversible without his "
                      "explicit approval. If records conflict, stop and report the evidence to Chief of Staff; do not decide which is true.")
# Agent OS defaults (Rodney, Dec 2 2026, permanent): ambitious output + aggressive 24/7, loaded from code so every
# Instinct / Dots handoff carries it. Plain text, no paths.
try:
    import agent_os_defaults as _aod
    AGENT_OS_LINE = _aod.handoff_line(Q)
except Exception:  # noqa: BLE001  fallback keeps the rule travelling if the loader is unavailable
    AGENT_OS_LINE = ("Rodney's standing rules: never limit outreach or execution volume arbitrarily; send every message to at least 10 "
                     "recipients, default 10-30 per wave unless Rodney caps a specific send; work every open lane around the clock "
                     "and follow up on non-responses. The consequential-decisions approval rule and all send gates still apply.")
OPEN_MIN = {"instinct": 60, "dots": 45}
RODNEY_ACTIVE_MIN = 10
PY = "/usr/bin/python3"
LOCAL_PATH_RE = re.compile(r"(/Users/|/private/|/tmp/|~/|file://)")
REACTION_RE = re.compile(r"^\s*(Reacted|Liked|Loved|Disliked|Laughed at|Emphasized|Questioned|Removed a)\b")
EXCLUDE = ("company-11", "company-01", "company-02", "company-03", "company-07", "company-04", "company-05", "company-06")
try:  # Rodney t1392u: one rules source; this list lacked Company-08, Company-09 Studios and the always-block names
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import policy as _policy
    EXCLUDE = tuple(dict.fromkeys(EXCLUDE + tuple(_policy.outreach_exclude_list())))
except Exception:  # noqa: BLE001
    pass


def now():
    return dt.datetime.now().astimezone()


def stamp(t=None):
    return (t or now()).strftime("%Y-%m-%d %H:%M:%S ET")


def agent_of(name: str) -> str:
    m = re.search(r"handoff-(instinct|dots)", name)
    return m.group(1) if m else ""


def task_of(name: str) -> str:
    m = re.match(r"(T-\d+)", name)
    return m.group(1) if m else name


def read_thread(handle: str, minutes: int) -> list[dict]:
    try:
        p = subprocess.run([PY, str(TOOLS / "imsg_read.py"), handle, str(minutes), "--json"],
                           capture_output=True, text=True, timeout=60)
        data = json.loads(p.stdout or "[]")
        return data if isinstance(data, list) else data.get("messages", [])
    except Exception:  # noqa: BLE001
        return []


def _msg_text(m: dict) -> str:
    return str(m.get("text") or m.get("body") or "")


def _is_me(m: dict) -> bool:
    return str(m.get("who") or m.get("sender") or m.get("from") or "").lower() in {"me", "rodney"} or bool(m.get("is_from_me"))


def open_apply_batches(agent: str, thread: list[dict], sent_rows: list[list[str]], t=None) -> list[str]:
    """Open APPLY batches only: sent.tsv rows for this agent with no DONE reply, sent under OPEN_MIN ago."""
    t = t or now()
    # A tapback ("Reacted 👀 to “T-1: ... Reply DONE T-1 ...”") quotes our own message; it is not a DONE.
    replies = [_msg_text(m) for m in thread if not _is_me(m) and not REACTION_RE.match(_msg_text(m))]
    done = set(re.findall(r"(?m)^\s*DONE\s+(T-\d+)", "\n".join(replies)))
    out = {}
    for r in sent_rows:
        if len(r) < 3 or r[2].strip().lower() != agent:
            continue
        task = r[1].strip()
        try:
            when = dt.datetime.strptime(r[0].replace(" ET", "").strip(), "%Y-%m-%d %H:%M:%S").astimezone()
        except ValueError:
            continue
        if task in done:
            continue
        if (t - when).total_seconds() < OPEN_MIN[agent] * 60:
            out[task] = when
    return sorted(out)


def rodney_active(thread: list[dict], t=None) -> bool:
    """Rodney typing to the agent himself (outgoing rows not sent by the queue's imsg_send)."""
    t = t or now()
    log = Q / "handoffs" / "imsg-send.log"
    ours = log.read_text(errors="replace") if log.is_file() else ""
    for m in thread:
        if not _is_me(m):
            continue
        ts = str(m.get("time") or m.get("date") or "")
        try:
            when = dt.datetime.strptime(ts[:19], "%Y-%m-%d %H:%M:%S").astimezone()
        except ValueError:
            continue
        if (t - when).total_seconds() < RODNEY_ACTIVE_MIN * 60 and ts[:16] not in ours:
            return True
    return False


# Never put a phone number in an iMessage body. Rodney approved filling a required
# phone field from the local profile, not sending the number through iMessage.
_PHONE_QUESTION_RE = re.compile(r"(?i)\b(phone|mobile|cell|telephone|sms)\b")
_PHONE_VALUE_RE = re.compile(r"(?:\+?1[\s.\-()]*)?\b\d{3}[\s.\-()]*\d{3}[\s.\-()]*\d{4}\b")


def _is_phone_answer(question: str, answer) -> bool:
    if _PHONE_QUESTION_RE.search(question or ""):
        return True
    return bool(_PHONE_VALUE_RE.search(str(answer or "")))


def public_answers(answers) -> list[tuple[str, str]]:
    """Form answers safe to include in an Instinct or Dots iMessage. Phone is omitted."""
    out = []
    for q, a in list((answers or {}).items()):
        if _is_phone_answer(str(q), a):
            continue
        out.append((str(q), str(a)))
    return out[:6]


def render(agent: str, task: str, roles: list[dict], sweep_open: bool) -> str:
    import job_rules
    start = job_rules.earliest_start(now().date()).strftime("%b %-d %Y")
    where = "your cloud browser" if agent == "instinct" else "your browser, one at a time"
    why = ("These need a job-site account, Lever hCaptcha, or a login the Mini cannot do headless."
           if agent == "instinct" else ("Each form has a CAPTCHA or human check. Rodney's rule: if it is a plain I'm not a robot checkbox, click it once and "
              "submit. If it shows a puzzle or image challenge, or the checkbox does not pass, stop on that form, do not retry "
              "or use any solver, and list it in your reply as CAPTCHA-FOR-RODNEY <company>."))
    lines = [f"{task}: {len(roles)} applications for {where}. {why}"]
    if sweep_open:
        lines.append("Priority: if you are in the middle of a longer task, finish the current item, do this batch, then go back to it.")
    lines.append(
        "Privacy (Rodney, Nov 25; phone updated Dec 4 2026 8:09 PM ET): never enter or send a street or home address; if a form requires an address, skip that role and report SKIP-ADDRESS <company>. If a form requires a phone number, fill it from the saved Phone line in candidate/application_answers.md (Mini application profile; fallback application_answers.md). The number is not in this message. Never type a number from anywhere else, and never write it in DONE replies, logs or reports; if it is not on file, skip and report SKIP-PHONE-NOT-ON-FILE <company>. Standing answers: legal name Example Owner, owner@example.com, "
        "United States. Employment (Rodney, Dec 2 2026, follow LinkedIn): FormerCo, Staff Software Engineer, Nov 2025 - Present (per Rodney's LinkedIn, Dec 2 2026). If a form requires a current employer, enter FormerCo. "
        f"Earliest start {start}. Desired salary $200,000. US citizen, authorized to work in the US, no sponsorship, no felony. "
        "On-call yes. Full-time W2 or 1099 contract yes. US remote. Heard about it via Google. No accommodations. "
        "Decline marketing opt-ins. EEO: decline to self-identify. LinkedIn https://linkedin.com/in/exampleowner. "
        "Never mention any side company, side work or outside business.")
    lines.append(
        "Location rule (Dec 1 2026): never enter a city, state, ZIP or postal code, or street address. On an Ashby Location picker that offers Country, "
        "select \"United States\" only. If the picker refuses \"United States\" without a city, skip that role and report SKIP-LOCATION <company>. "
        "If a form requires a ZIP or postal code or a specific city and state, skip that role and report SKIP-LOCATION <company>. Leave an optional Location field blank.")
    lines.append(job_rules.reference_answers_brief())
    lines.append(holidays.STANDING_INSTRUCTION)
    lines.append("Read the live form instructions before entering data or drafting answers. "
                 "If the employer prohibits AI assistance, report SELF-SERVICE with the role and URL. "
                 "Leave the form and any acknowledgment for the applicant.")
    lines.append("Resume (Rodney, Dec 5 2026): every application uses the role-specific tailored resume named under its role below, "
                 "uploaded exactly as given. Do not submit a role without its tailored resume. Never upload any other resume file, never edit it, "
                 "and never swap in the base resume. If you cannot open or upload the named resume, skip that role and report NEEDS-RESUME <company>. "
                 "Short, plain sentences. No em dashes.")
    lines.append(CONSEQUENTIAL_LINE)
    lines.append(AGENT_OS_LINE)
    if agent == "instinct":
        lines.append("You may create the job-site account (Workday etc.) and save the login in your vault.")
    lines.append("")
    for i, r in enumerate(roles, 1):
        comp = f" ({r['comp']})" if r.get("comp") else ""
        lines.append(f"{i}. {r.get('company')}, {r.get('role')}{comp}: {r.get('url')}")
        if r.get("resume_name"):
            link = f" Drive link: {r['resume_link']}" if r.get("resume_link") else ""
            lines.append(f"- Resume to upload (tailored for this role, required): {r['resume_name']}.{link} Do not submit without it.")
        for q, a in public_answers(r.get("answers")):
            lines.append(f"- {q}: {a}")
    lines.append("")
    lines.append("Skip a role if listed base pay tops out under $170k, if it is not open to US remote, if it requires an intro video, "
                 "a degree, a street address, or a phone number, or if it asks something you can't answer from verified facts, and tell me the question. One Submit per role.")
    lines.append(f"Proof for each: confirmation email or confirmation screenshot. Reply DONE {task} with company, role and confirmation for each, or the skip reason.")
    lines.append("Jobs: https://docs.google.com/spreadsheets/d/EXAMPLE_DOC_ID_01/edit")
    return "\n".join(lines) + "\n"


def write_result(d: Path, status: str, summary: str, verified: list[str], report_rows: list[list[str]]):
    (d / "evidence").mkdir(exist_ok=True)
    with open(d / "evidence" / "report.tsv", "w", newline="") as fh:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(["time_et", "task", "agent", "company", "role", "url", "status"])
        w.writerows(report_rows)
    body = f"STATUS: {status}\n{summary}\n\n## How we verified\n" + "\n".join(f"{i}. {v}" for i, v in enumerate(verified, 1)) + "\n"
    (d / "RESULT.md").write_text(body.replace("\u2014", "-").replace("\u2013", "-"), encoding="utf-8")



def parse_done_text(text: str, task: str, sent_rows: list[dict]) -> dict | None:
    """Return a parsed DONE report when the reply is for this task, else None."""
    if not text or not re.search(rf"(?m)^\s*DONE\s+{re.escape(task)}\b", text):
        return None
    import handoff_reconcile as hr
    return hr.parse_done_report(text, sent_rows)


def result_from_done(task: str, agent: str, report: dict, when: str = "") -> str:
    submitted = report.get("submitted") or 0
    skipped = report.get("skipped") or 0
    lines = [
        f"DONE {task} received at {when or stamp()}. {submitted} submitted, {skipped} skipped.",
        "",
        "## Roles",
    ]
    for row in report.get("roles") or []:
        status = row.get("status") or "unknown"
        reason = row.get("reason") or ""
        extra = f" ({reason})" if reason else ""
        lines.append(f"- {row.get('company') or ''} - {row.get('role') or ''}: {status}{extra}")
    return "\n".join(lines)


def write_done_result(d: Path, task: str, agent: str, report: dict, raw: str = "") -> None:
    when = stamp()
    summary = result_from_done(task, agent, report, when)
    rows = []
    for row in report.get("roles") or []:
        rows.append([when, task, agent, row.get("company") or "", row.get("role") or "",
                     row.get("url") or "", row.get("status") or "unknown"])
    verified = [
        f"Agent DONE {task} reply parsed at {when}.",
        f"{report.get('submitted') or 0} submitted, {report.get('skipped') or 0} skipped, "
        f"{report.get('unknown') or 0} unclassified.",
    ]
    if raw:
        (d / "evidence").mkdir(exist_ok=True)
        (d / "evidence" / "done-reply.txt").write_text(raw.replace("\u2014", "-").replace("\u2013", "-"), encoding="utf-8")
        verified.append("Raw DONE text saved to evidence/done-reply.txt.")
    write_result(d, "SUCCESS", summary, verified, rows)


def record_dones_for_queue(queue: Path, dones: dict, batches: dict | None = None) -> list[Path]:
    """Update RESULT.md for each task that has a DONE reply. No iMessage, no sends."""
    updated = []
    queue = Path(queue)
    for task, text in (dones or {}).items():
        if not text or not re.search(rf"(?m)^\s*DONE\s+{re.escape(task)}\b", text):
            continue
        sent_rows = []
        if batches and task in batches:
            sent_rows = list(batches[task].get("rows") or [])
        else:
            sent_path = queue / "handoffs" / "sent.tsv"
            if sent_path.is_file():
                for r in csv.reader(sent_path.open(encoding="utf-8", newline=""), delimiter="\t"):
                    if len(r) >= 6 and r[1].strip() == task:
                        sent_rows.append({"company": r[3], "role": r[4], "url": r[5]})
        import handoff_reconcile as hr
        report = hr.parse_done_report(text, sent_rows)
        dirs = []
        claimed = queue / "dispatch" / "claimed" / task
        if claimed.is_dir():
            dirs.append(claimed)
        dirs.extend(sorted(queue.glob(f"{task}-handoff-*")))
        # Ticket folders sometimes live next to the queue (make_task layout).
        home = queue.parent
        if home != queue:
            dirs.extend(sorted(home.glob(f"{task}-handoff-*")))
        for d in dirs:
            write_done_result(d, task, agent_of(d.name) or (batches or {}).get(task, {}).get("agent") or "", report, raw=text)
            updated.append(d)
    return updated



def defer(d: Path, task: str, agent: str, why: str, resume_when: str) -> int:
    prior = (d / "DEFERRED.md").read_text(encoding="utf-8", errors="replace") if (d / "DEFERRED.md").is_file() else ""
    # Retries run in separate attempt directories. Keep the cap at the ticket
    # root so a new attempt cannot reset the count and loop forever.
    root = d.parent if re.fullmatch(r"attempt-\d+(?:\.d\d+)?", d.name) else d
    counter = root / "HANDOFF_DEFER_COUNT"
    with open(counter, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        fh.seek(0)
        raw_count = fh.read().strip()
        count = (int(raw_count) if raw_count.isdigit() else 0) + 1
        fh.seek(0)
        fh.truncate()
        fh.write(f"{count}\n")
        fh.flush()
        os.fsync(fh.fileno())
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    record = f"{stamp()}\nDEFERRED_AT: {stamp()}\n{why}\nRESUME_WHEN: {resume_when}\n"
    (d / "DEFERRED.md").write_text(prior.rstrip() + "\n---\n" + record if prior else record, encoding="utf-8")
    (d / "RESUME_WHEN").write_text(resume_when + "\n")
    capped = count >= 3
    status = "BLOCKED" if capped else "DEFERRED"
    summary = (f"Defer cap reached after {count} deferrals. {why} Follow-up: {resume_when}."
               if capped else f"Defer {count}/3. {why} Resume when: {resume_when}.")
    write_result(d, status, summary,
                 [f"Thread and handoffs/sent.tsv read at {stamp()}; no message sent by this task."], [])
    json.dump({"task": task, "agent": agent, "status": status.lower(), "deferrals": count, "roles": [], "reason": why},
              open(d / "batch.json", "w"), indent=1)
    return 75 if not capped else 0



NO_GUARD_VERDICT = "refused to send without an apply_guard verdict"


def apply_guard_verdict(roles, queue=None, path=None, dest=None):
    """Run apply_guard on a batch. The only approved way to obtain a send verdict."""
    import apply_guard as ag
    verdict = ag.guard_batch(roles, path=path, queue=queue or Q)
    if dest is not None:
        try:
            Path(dest).mkdir(parents=True, exist_ok=True)
            (Path(dest) / "guard-verdict.json").write_text(
                json.dumps(verdict, indent=1, default=str) + "\n", encoding="utf-8"
            )
        except OSError:
            pass
    return verdict


def has_guard_verdict(verdict):
    return (
        isinstance(verdict, dict)
        and verdict.get("guarded") is True
        and "allowed" in verdict
        and "blocked" in verdict
    )


def tailor_gate_roles(roles, agent, task, tailor_fn=None):
    """Resume tailoring gate (Rodney, Dec 5 2026; rules/RESUME_TAILORING_RULE.md). Every role needs a verified role-specific
    resume and, for cloud lanes, a Drive link before the message is built. Blocked roles are queued as NEEDS_TAILOR in
    state/needs-tailor.tsv and dropped from this batch, never silently submitted. Fails closed. Returns (ok, blocked)."""
    try:
        import resume_tailor_gate as rtg
        return rtg.gate_roles(roles, lane=agent, task=task, agent=agent, need_link=True, ensure_fn=tailor_fn)
    except Exception as exc:  # noqa: BLE001
        why = f"tailoring gate unavailable {type(exc).__name__}: {str(exc)[:80]}"
        return [], [{**r, "needs_tailor_reason": why} for r in roles]


def send_apply_message(d, agent, task, handle, roles, guard_verdict=None, *, dry_run=False,
                       thread=None, sent_path=None, send_fn=None, sweep_open=None,
                       when=None, queue=None, tailor_fn=None):
    """Send a Dots or Instinct apply-batch iMessage.

    Refuses (no iMessage) unless apply_guard has rendered a verdict for this batch.
    There is no bypass flag. Over-cap roles are dropped and the rest still go.
    policy.check(kind=apply) is the send-gate for the Thanksgiving apply blackout.
    """
    d = Path(d)
    if not has_guard_verdict(guard_verdict):
        write_result(d, "FAILED", NO_GUARD_VERDICT + ". No iMessage sent.",
                     ["send_apply_message requires apply_guard_verdict / apply_guard.guard_batch"], [])
        return 1
    allowed = list(guard_verdict.get("allowed") or [])
    blocked = list(guard_verdict.get("blocked") or [])
    if blocked:
        try:
            ev = d / "evidence"
            ev.mkdir(parents=True, exist_ok=True)
            with (ev / "cap-dropped.tsv").open("w", encoding="utf-8", newline="") as fh:
                writer = csv.writer(fh, delimiter="\t")
                writer.writerow(["company", "role", "url", "reason"])
                for item in blocked:
                    writer.writerow([item.get("company", ""), item.get("role", ""),
                                     item.get("url", ""), item.get("reason", "")])
        except OSError:
            pass
    if not allowed:
        write_result(d, "SUCCESS",
                     f"No roles sent; {len(blocked)} dropped by apply_guard company cap. No iMessage sent.",
                     ["guard-verdict.json lists allowed and blocked roles."], [])
        return 0
    import policy
    action = {
        "kind": "apply",
        "caller": "handoff_runner",
        "queue": str(queue or Q),
        "task": task,
        "agent": agent,
        "apply_handoff": True,
    }
    if when is not None:
        action["when"] = when
    decision = policy.check(action)
    if not decision.allowed:
        why = f"policy {decision.verdict} ({decision.rule}): {decision.reason}. No iMessage sent."
        release = ""
        m = re.search(r"release\s+(\S+)", decision.reason or "")
        if m:
            release = m.group(1).rstrip(".;")
        if release:
            return defer(d, task, agent, why, release)
        write_result(d, "FAILED", why, ["policy.check kind=apply"], [])
        return 1
    allowed, untailored = tailor_gate_roles(allowed, agent, task, tailor_fn=tailor_fn)
    if untailored:
        try:
            ev = d / "evidence"
            ev.mkdir(parents=True, exist_ok=True)
            with (ev / "needs-tailor.tsv").open("w", encoding="utf-8", newline="") as fh:
                writer = csv.writer(fh, delimiter="\t")
                writer.writerow(["company", "role", "url", "reason"])
                for item in untailored:
                    writer.writerow([item.get("company", ""), item.get("role", ""), item.get("url", ""), item.get("needs_tailor_reason", "")])
        except OSError:
            pass
    if not allowed:
        write_result(d, "SUCCESS",
                     f"NEEDS_TAILOR: no roles sent; {len(untailored)} role(s) lack a verified tailored resume and were requeued "
                     "(state/needs-tailor.tsv). No iMessage sent.",
                     ["resume_tailor_gate.gate_roles blocked every role; evidence/needs-tailor.tsv lists them."], [])
        return 0
    thread = thread or []
    if sweep_open is None:
        sweep_open = any(re.search(r"\bT-\d+\b", _msg_text(m)) for m in thread[-20:] if _is_me(m)) and not dry_run
    msg = render(agent, task, allowed, sweep_open)
    if LOCAL_PATH_RE.search(msg):
        write_result(d, "FAILED", "Message contained a local path; not sent.", ["render check"], [])
        return 1
    mf = d / f"{agent}-message.txt"
    mf.write_text(msg, encoding="utf-8")
    if dry_run:
        print(msg)
        return 0
    if send_fn is None:
        def send_fn(handle_, message_file):
            return subprocess.run([str(TOOLS / "imsg_send.sh"), handle_, str(message_file)],
                                  capture_output=True, text=True, timeout=120)
    p = send_fn(handle, mf)
    out = ((getattr(p, "stdout", None) or "") + (getattr(p, "stderr", None) or ""))
    (d / "send.log").write_text(out)
    if "duplicate-blocked" in out:
        write_result(d, "SUCCESS", "Identical message already sent to this agent; not sent twice (duplicate-blocked).",
                     ["imsg_send.sh output"], [])
        return 0
    if getattr(p, "returncode", 1) == 75:
        return defer(d, task, agent, "imsg_send.sh deferred (desktop busy).", "desktop idle")
    if getattr(p, "returncode", 1) != 0 or "SENT" not in out:
        write_result(d, "FAILED", f"imsg_send.sh exit {getattr(p, 'returncode', 1)}: {out.strip()[:200]}",
                     ["send.log"], [])
        return 1
    time.sleep(3)
    after = read_thread(handle, 5)
    rowid = next((str(m.get("rowid") or m.get("id") or "") for m in reversed(after)
                  if _is_me(m) and _msg_text(m).startswith(task)), "")
    t = stamp()
    sent_path = Path(sent_path) if sent_path else Q / "handoffs" / "sent.tsv"
    rows = [[t, task, agent, r.get("company", ""), r.get("role", ""), r.get("url", ""), "sent"] for r in allowed]
    sent_path.parent.mkdir(parents=True, exist_ok=True)
    with open(sent_path, "a", newline="") as fh:
        csv.writer(fh, delimiter="\t").writerows(rows)
    dropped = f" Dropped {len(blocked)} over-cap role(s)." if blocked else ""
    if untailored:
        dropped += f" Requeued {len(untailored)} role(s) as NEEDS_TAILOR (no verified tailored resume yet)."
    write_result(d, "SUCCESS",
                 f"Sent {agent.title()} {len(allowed)} applications in one message (chat.db row {rowid or 'unread'}).{dropped} Awaiting DONE {task}.",
                 [f"imsg_send.sh printed SENT; imsg_read shows the outgoing row {rowid or '(not yet visible)'} starting with {task}.",
                  f"handoffs/sent.tsv has {len(rows)} rows for {task}; evidence/report.tsv lists them."], rows)
    return 0


def run(d: Path, dry_run=False) -> int:
    name = d.name
    agent, task = agent_of(name), task_of(name)
    if not agent:
        print("not a handoff ticket")
        return 2
    handle = HANDLES[agent]
    thread = read_thread(handle, 24 * 60)
    (d / "thread.json").write_text(json.dumps(thread[-80:], indent=1))
    sent_path = Q / "handoffs" / "sent.tsv"
    sent_rows = list(csv.reader(open(sent_path), delimiter="\t")) if sent_path.is_file() else []
    if any(len(r) > 1 and r[1].strip() == task for r in sent_rows):
        batch_rows = [{"company": r[3], "role": r[4], "url": r[5]}
                      for r in sent_rows if len(r) >= 6 and r[1].strip() == task]
        replies = [_msg_text(m) for m in thread if not _is_me(m) and not REACTION_RE.match(_msg_text(m))]
        done_text = next((t for t in reversed(replies)
                          if re.search(rf"(?m)^\s*DONE\s+{re.escape(task)}\b", t)), "")
        if done_text:
            import handoff_reconcile as hr
            write_done_result(d, task, agent, hr.parse_done_report(done_text, batch_rows), raw=done_text)
        else:
            existing = (d / "RESULT.md").read_text(encoding="utf-8") if (d / "RESULT.md").is_file() else ""
            if "DONE " + task + " received" not in existing:
                write_result(d, "SUCCESS",
                             f"{task} batch already sent earlier (handoffs/sent.tsv). Awaiting DONE {task}.",
                             ["handoffs/sent.tsv already has rows for this task; no DONE reply yet."], [])
        return 0
    if rodney_active(thread):
        return defer(d, task, agent, "Rodney is active in the thread (last 10 min).", "Rodney idle in the thread for 10 min")
    opened = open_apply_batches(agent, thread, sent_rows)
    if opened:
        return defer(d, task, agent, f"Open apply batch {', '.join(opened)} with no DONE yet.",
                     f"DONE {opened[-1]} or {OPEN_MIN[agent]} min after it was sent")
    if agent == "dots":
        g = subprocess.run([PY, str(TOOLS / "desktop_guard.py"), "check"], capture_output=True, text=True, timeout=30)
        if g.returncode == 3:
            return defer(d, task, agent, "Desktop busy; Dots uses Rodney's real browser.", "desktop idle")
    alt_file = d / "HANDOFF_ALT.json"
    if alt_file.is_file() and not (json.loads(alt_file.read_text(encoding="utf-8")).get("prefer_apply_batch")):
        alt = json.loads(alt_file.read_text(encoding="utf-8"))
        # t1921u: never hand Instinct or Dots a consequential change Rodney has not explicitly approved.
        try:
            import consequential_gate as _cg
            _cg_issue = _cg.lint_issue(d)
            if _cg_issue:
                _cg.write_hold(d, _cg.check(d), Q, move_to_held=False)
        except Exception as _e:  # noqa: BLE001  fail closed
            _cg_issue = f"CONSEQUENTIAL_HOLD: gate error {type(_e).__name__}: {_e}"
        if _cg_issue:
            write_result(d, "BLOCKED", "Held for Rodney's explicit approval (consequential decisions rule t1921u); not sent.",
                         [_cg_issue[:300]], [])
            return 1
        msg = (
            f"{task}: {alt['body']}\n"
            f"Reply DONE {task} with your verified findings. No local paths, no em dashes, no unapproved sends or posts.\n"
            f"{CONSEQUENTIAL_LINE}\n{AGENT_OS_LINE}\n"
        )
        if LOCAL_PATH_RE.search(msg):
            write_result(d, "FAILED", "Alt handoff message contained a local path; not sent.", ["render check"], [])
            return 1
        mf = d / f"{agent}-message.txt"
        mf.write_text(msg, encoding="utf-8")
        if dry_run:
            print(msg)
            return 0
        p = subprocess.run([str(TOOLS / "imsg_send.sh"), handle, str(mf)], capture_output=True, text=True, timeout=120)
        out = (p.stdout or "") + (p.stderr or "")
        (d / "send.log").write_text(out)
        if "duplicate-blocked" in out:
            write_result(d, "SUCCESS", "Identical alt message already sent; not sent twice (duplicate-blocked).", ["imsg_send.sh output"], [])
            return 0
        if p.returncode == 75:
            return defer(d, task, agent, "imsg_send.sh deferred (desktop busy).", "desktop idle")
        if p.returncode != 0 or "SENT" not in out:
            write_result(d, "FAILED", f"imsg_send.sh exit {p.returncode}: {out.strip()[:200]}", ["send.log"], [])
            return 1
        t = stamp()
        rows = [[t, task, agent, f"alt:{alt['category']}", alt["slug"], "n/a", "sent"]]
        with open(sent_path, "a", newline="") as fh:
            csv.writer(fh, delimiter="\t").writerows(rows)
        write_result(d, "SUCCESS",
                     f"Sent {agent.title()} supply-decline alt task ({alt['category']}). Awaiting DONE {task}.",
                     [f"imsg_send.sh printed SENT for {task}.", f"handoffs/sent.tsv recorded alt:{alt['category']}."], rows)
        return 0
    default_max = 8 if agent == "instinct" else 10
    try:
        import handoff_reconcile as _hr
        apply_max = _hr.batch_limit(Q, agent, default_max)
    except Exception:
        apply_max = default_max
    args = [PY, str(TOOLS / "build_batch.py"), agent, "--task", task, "--out", str(d / "batch.json"),
            "--fetch-budget", "60", "--max", str(apply_max)]
    try:
        subprocess.run(args, capture_output=True, text=True, timeout=300, cwd=str(Q), check=True)
        batch = json.loads((d / "batch.json").read_text())
    except (subprocess.SubprocessError, OSError, ValueError):
        # A prior batch.json has not passed this run's form checks.
        batch = {"roles": []}
    roles = [r for r in batch.get("roles") or [] if r.get("url") and not any(x in str(r.get("company", "")).lower() for x in EXCLUDE)]
    if not roles:
        if alt_file.is_file():
            alt = json.loads(alt_file.read_text(encoding="utf-8"))
            try:  # t1921u gate, same as the preferred-alt path above; fail closed
                import consequential_gate as _cg
                _cg_issue = _cg.lint_issue(d)
                if _cg_issue:
                    _cg.write_hold(d, _cg.check(d), Q, move_to_held=False)
            except Exception as _e:  # noqa: BLE001
                _cg_issue = f"CONSEQUENTIAL_HOLD: gate error {type(_e).__name__}: {_e}"
            if _cg_issue:
                write_result(d, "BLOCKED", "Held for Rodney's explicit approval (consequential decisions rule t1921u); not sent.",
                             [_cg_issue[:300]], [])
                return 1
            msg = (
                f"{task}: {alt['body']}\n"
                f"Reply DONE {task} with your verified findings. No local paths, no em dashes, no unapproved sends or posts.\n"
                f"{CONSEQUENTIAL_LINE}\n{AGENT_OS_LINE}\n"
            )
            if LOCAL_PATH_RE.search(msg):
                write_result(d, "FAILED", "Alt handoff message contained a local path; not sent.", ["render check"], [])
                return 1
            mf = d / f"{agent}-message.txt"
            mf.write_text(msg, encoding="utf-8")
            if dry_run:
                print(msg)
                return 0
            p = subprocess.run([str(TOOLS / "imsg_send.sh"), handle, str(mf)], capture_output=True, text=True, timeout=120)
            out = (p.stdout or "") + (p.stderr or "")
            (d / "send.log").write_text(out)
            if "duplicate-blocked" in out:
                write_result(d, "SUCCESS", "Identical alt fallback message already sent; not sent twice (duplicate-blocked).", ["imsg_send.sh output"], [])
                return 0
            if p.returncode == 75:
                return defer(d, task, agent, "imsg_send.sh deferred (desktop busy).", "desktop idle")
            if p.returncode != 0 or "SENT" not in out:
                write_result(d, "FAILED", f"imsg_send.sh exit {p.returncode}: {out.strip()[:200]}", ["send.log"], [])
                return 1
            t = stamp()
            rows = [[t, task, agent, f"alt:{alt['category']}", alt["slug"], "n/a", "sent"]]
            with open(sent_path, "a", newline="") as fh:
                csv.writer(fh, delimiter="\t").writerows(rows)
            write_result(d, "SUCCESS",
                         f"Sent {agent.title()} fallback alt task ({alt['category']}) after 0 eligible apply rows. Awaiting DONE {task}.",
                         [f"imsg_send.sh printed SENT for {task}.", f"handoffs/sent.tsv recorded alt:{alt['category']}."], rows)
            return 0
        batch.update(status="no eligible roles", roles=[])
        (d / "batch.json").write_text(json.dumps(batch, indent=1))
        write_result(d, "SUCCESS", "No eligible roles: zero roles sent. build_batch.py found nothing new after filters.",
                     ["batch.json lists the skipped roles and reasons."], [])
        return 0
    verdict = apply_guard_verdict(roles, dest=d)
    return send_apply_message(d, agent, task, handle, roles, verdict,
                              dry_run=dry_run, thread=thread, sent_path=sent_path)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    sys.exit(run(Path(a.dir), a.dry_run))
