#!/usr/bin/env python3
"""Specialist outcome ownership hook (t1725u, Nov 29 2026).

Reads docs/shared-memory/objectives.json (twin of objectives.md). This is not a
new platform: the existing dispatch/verify path calls after_verify() once a
ticket has a final verdict, and results_report.py renders the constraints
section. Kill switch: SPECIALIST_OBJECTIVES_OFF in the queue root.

Auto-advance stages the objective's next eligible step only when:
  - the ticket verified with verdict PASS (and STATUS SUCCESS when present)
  - the objective is still active and not met
  - the next step does not wait on Rodney, is not external, is not blocked by
    a holiday outreach blackout, and is not marked do_not_seed
  - the same step is not already in ready/, dispatch/, or running/
A STATUS SUCCESS followed by a verify FAIL in FAST_FAIL_SEC seconds or less
is a verify-gate contract bug (Mini Ops, Nov 29). Do not auto-advance.

Generators call generator_may_stage() so volume work (overnight_backlogs,
demand_discovery, money scouting) stages nothing unless it feeds a current
binding constraint. If the objectives file is missing (tests), staging is
allowed so existing suites stay green.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
from pathlib import Path

ET = dt.timezone(dt.timedelta(hours=-5))
FAST_FAIL_SEC = 0.08
REL_JSON = "docs/shared-memory/objectives.json"
REL_MD = "docs/shared-memory/objectives.md"
OFF_NAME = "SPECIALIST_OBJECTIVES_OFF"
VERIFY_SH = """#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
test -f RESULT.md
head -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$'
grep -Fxq '## How we verified' RESULT.md
echo PASS
"""
SENSITIVE = re.compile(
    r"\b(send|sent|email|apply|submit|merge|post|spend|purchase|login|password)\b",
    re.I,
)
PREP_OK = re.compile(r"\b(prepare|draft|plan|write|qualify|inspect|verify|research|reconcil|prep|ready)\b", re.I)
PATH_RE = re.compile(r"(/Users/|/private/|/tmp/|~/|file://)\S*")


def enabled(queue: Path) -> bool:
    return not (Path(queue) / OFF_NAME).exists()


def _load(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def objectives_path(queue: Path) -> Path:
    return Path(queue) / REL_JSON


def load_objectives(queue: Path) -> list[dict]:
    data = _load(objectives_path(queue))
    if not isinstance(data, dict):
        return []
    rows = data.get("objectives") or []
    return [r for r in rows if isinstance(r, dict)]


def _now_et(now=None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(ET)
    if isinstance(now, dt.datetime):
        return now if now.tzinfo else now.replace(tzinfo=ET)
    return dt.datetime.fromtimestamp(float(now), ET)


def _blackout(now=None) -> bool:
    when = _now_et(now)
    try:
        import holidays
        return bool(holidays.outreach_blackout(when.date()))
    except Exception:
        return when < dt.datetime(2026, 11, 30, 6, 0, tzinfo=ET)


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")[:70] or "objective-step"


def _blob(obj: dict) -> str:
    parts = [
        obj.get("id"), obj.get("owner"), obj.get("binding_constraint"),
        obj.get("next_eligible_step"), obj.get("step_id"),
        " ".join(obj.get("constraint_keywords") or []),
    ]
    return " ".join(str(p or "") for p in parts).lower()


def feeds_binding_constraint(queue: Path, spec) -> bool:
    """True when spec (dict, Path, or text) matches an active, unmet binding constraint."""
    if isinstance(spec, dict):
        text = " ".join(str(spec.get(k) or "") for k in (
            "slug", "title", "purpose", "outcome", "source", "extra", "keys", "area", "kind"))
    elif isinstance(spec, Path):
        text = spec.name + " " + _text(spec / "TASK.md")[:2000] + " " + _text(spec / "CONSTRAINT")
    else:
        text = str(spec or "")
    text = text.lower()
    if not text.strip():
        return False
    for obj in load_objectives(queue):
        if str(obj.get("status") or "active") not in {"active", ""}:
            continue
        for kw in obj.get("constraint_keywords") or []:
            if kw and str(kw).lower() in text:
                return True
    return False


def generator_may_stage(queue: Path, spec) -> bool:
    """Volume generators: stage only when the item feeds a binding constraint.

    If the objectives file is missing (isolated tests), allow staging so
    existing suites stay green. Never stages when the module is switched off.
    """
    queue = Path(queue)
    if not enabled(queue):
        return False
    if not objectives_path(queue).is_file():
        return True
    if not load_objectives(queue):
        return True
    return feeds_binding_constraint(queue, spec)


def is_contract_bug(status, verdict, seconds) -> bool:
    """SUCCESS in RESULT.md plus a verify FAIL in <= FAST_FAIL_SEC is a gate artifact."""
    try:
        secs = float(seconds)
    except (TypeError, ValueError):
        secs = 999.0
    st = str(status or "").strip().upper()
    vd = str(verdict or "").strip().upper()
    return st == "SUCCESS" and vd == "FAIL" and secs <= FAST_FAIL_SEC


def verified_pass(status, verdict) -> bool:
    vd = str(verdict or "").strip().upper()
    st = str(status or "").strip().upper()
    if vd != "PASS":
        return False
    if st and st not in {"SUCCESS", "PASS", "VERIFIED"}:
        return False
    return True


def _ticket_objective_id(task: Path) -> str:
    raw = _text(task / "OBJECTIVE").strip()
    if raw:
        return raw.splitlines()[0].strip()
    raw = _text(task / "CONSTRAINT").strip()
    if raw:
        # first token or first line may be the objective id
        token = raw.splitlines()[0].split()[0].strip().lower()
        if token in {"jobs", "products", "launch-lead", "mini-ops"}:
            return token
    name = task.name.lower()
    for oid in ("jobs", "products", "launch-lead", "mini-ops"):
        if oid in name or oid.replace("-", "") in name:
            return oid
    return ""


def _objective_by_id(queue: Path, oid: str) -> dict | None:
    oid = (oid or "").strip().lower()
    if not oid:
        return None
    for obj in load_objectives(queue):
        if str(obj.get("id") or "").strip().lower() == oid:
            return obj
    return None


def _step_exists(queue: Path, oid: str, step_id: str) -> bool:
    signature = (step_id or "").strip().lower()
    if not signature:
        return False
    q = Path(queue)
    for root in ("ready", "dispatch", "running"):
        base = q / root
        if not base.is_dir():
            continue
        try:
            kids = list(base.iterdir())
        except OSError:
            continue
        for task in kids:
            if not task.is_dir():
                continue
            if _text(task / "OBJECTIVE").strip().lower() == oid and (
                _text(task / "STEP_ID").strip().lower() == signature or signature in task.name.lower()
            ):
                return True
            if signature in task.name.lower():
                return True
    return False


RESEED_COOLDOWN_SEC = 6 * 3600


def _recent_same_step(queue: Path, oid: str, step_id: str, now=None, home: Path | None = None):
    """t2012u (Dec 3 2026): _step_exists only looked in ready/, dispatch/ and running/, so once a
    seeded step finished (moved to ~/T-*) the next PASS on any ticket matching the objective's
    keywords re-seeded the SAME step. launch-paylink-stripe-docomomo-ready was seeded 20+ times on
    Dec 2 from a frozen Nov 29 premise and came back BLOCKED every time (38 of the day's BLOCKED
    verdicts). Return the newest finished folder for this objective+step, or None."""
    slug = _slug(str(oid) + "-" + str(step_id))
    home = Path(home) if home is not None else Path.home()
    try:
        cands = [p for p in home.glob(f"T-*-{slug}") if p.is_dir()]
    except OSError:
        return None
    if not cands:
        return None
    return max(cands, key=lambda p: p.stat().st_mtime)


def _reseed_blocked(queue: Path, obj: dict, step_id: str, now=None, home: Path | None = None) -> str:
    """Why seeding the same step again would be churn, or '' when it may be seeded.

    - finished less than RESEED_COOLDOWN_SEC ago: wait (one attempt per 6 h per step)
    - last attempt ended STATUS: BLOCKED or FAILED and objectives.json has not changed since:
      the premise is unchanged, so another identical attempt cannot succeed. Refresh the
      objective (metric_current / binding_constraint / next_eligible_step) to unblock.
    """
    last = _recent_same_step(queue, str(obj.get("id") or ""), step_id, now, home)
    if last is None:
        return ""
    stamp = _now_et(now).timestamp()
    try:
        age = stamp - last.stat().st_mtime
    except OSError:
        return ""
    if age < RESEED_COOLDOWN_SEC:
        return f"cooldown: {last.name} finished {int(age // 60)} min ago"
    head = _text(last / "RESULT.md").strip().splitlines()[:1]
    if head and head[0].strip() in {"STATUS: BLOCKED", "STATUS: FAILED"}:
        try:
            obj_mtime = objectives_path(queue).stat().st_mtime
            res_mtime = (last / "RESULT.md").stat().st_mtime
        except OSError:
            return ""
        if obj_mtime <= res_mtime:
            return f"unchanged-premise: {last.name} ended {head[0].strip()}; objectives.json not updated since"
    return ""


def _blocked_by_blackout(obj: dict, now=None) -> bool:
    if not _blackout(now):
        return False
    if obj.get("external"):
        return True
    title = str(obj.get("next_eligible_step") or "")
    if SENSITIVE.search(title) and not PREP_OK.search(title):
        return True
    if re.search(r"\boutreach\b", title, re.I) and not PREP_OK.search(title):
        return True
    return False


def _allocate_id(queue: Path):
    try:
        import task_ids
        ids = task_ids.allocate_task_ids(1, queue=queue, holder="specialist_objectives")
        return int(ids[0]) if ids else None
    except Exception:
        return None


def _approved_text(tid: str, now=None) -> str:
    stamp = _now_et(now).strftime("%Y-%m-%d %H:%M ET")
    who = (
        "Example Owner (t1725u, Nov 29 2026 6:51 PM ET, own words: "
        "\"An agent completing a task must automatically advance the next eligible "
        "step toward its objective.\"; internal next steps only, no send/apply/purchase)"
    )
    return f"Approved by: {who}\nApproved at: {stamp}\nBoard row: {tid}\n"


def seed_next(queue: Path, obj: dict, now=None) -> Path | None:
    """Stage the next eligible step for an active objective. None if skipped."""
    queue = Path(queue)
    if not enabled(queue):
        return None
    if str(obj.get("status") or "active") not in {"active", ""}:
        return None
    if obj.get("waits_on_rodney") or obj.get("external") or obj.get("do_not_seed"):
        return None
    if _blocked_by_blackout(obj, now):
        return None
    title = str(obj.get("next_eligible_step") or "").strip()
    if not title:
        return None
    try:  # t1900u: never seed a step whose deliverable Rodney does not consume (interview prep, briefs, STAR)
        import operating_loop as _ol
        if _ol.unconsumed_reason(title, queue):
            return None
    except Exception:
        pass
    oid = str(obj.get("id") or "").strip()
    step_id = str(obj.get("step_id") or _slug(title))
    if _reseed_blocked(queue, obj, step_id, now):
        return None
    if _step_exists(queue, oid, step_id):
        return None
    lane = str(obj.get("next_lane") or "headless").strip()
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", lane):
        return None
    tid = _allocate_id(queue)
    slug = _slug(oid + "-" + step_id)
    name = f"T-{tid}-{slug}" if tid else "OBJ-" + slug
    folder = queue / "ready" / name
    if folder.exists():
        return None
    folder.mkdir(parents=True)
    agent = str(obj.get("next_agent") or "Codex")
    board_id = f"T-{tid}" if tid else name
    packet = (
        f"Objective: {obj.get('outcome') or oid}\n"
        f"Owner: {obj.get('owner') or oid}\n"
        f"Metric now: {obj.get('metric_current') or ''}\n"
        f"Binding constraint: {obj.get('binding_constraint') or ''}\n"
        f"Authorized next step: {title}\n"
        f"Agent: {agent}\n"
        f"Source: {obj.get('metric_source') or 'docs/shared-memory/objectives.json'}\n"
    )
    packet = PATH_RE.sub("[local path omitted]", packet)
    (folder / "OBJECTIVE").write_text(oid + "\n", encoding="utf-8")
    (folder / "STEP_ID").write_text(step_id + "\n", encoding="utf-8")
    (folder / "LANE").write_text(lane + "\n", encoding="utf-8")
    (folder / "CONSTRAINT").write_text(oid + "\n" + (obj.get("binding_constraint") or "") + "\n", encoding="utf-8")
    (folder / "VALUE").write_text("A\n", encoding="utf-8")
    (folder / "ESTIMATE_MIN").write_text("30\n", encoding="utf-8")
    (folder / "CONTEXT.md").write_text(packet, encoding="utf-8")
    (folder / "TASK.md").write_text(
        f"Board row: {board_id} on the Agent Task Board.\n\n" + packet +
        "\nWrite RESULT.md with first line exactly STATUS: SUCCESS, STATUS: BLOCKED or STATUS: FAILED, "
        "then outcome and evidence, and a section headed exactly ## How we verified. "
        "Write RECEIPT or ACK when you start. Do not send, apply, purchase, or write the Agent Task Board "
        "(BOARD_WRITES_HOLD is on). Do not perform external actions unless this step already authorizes them.\n",
        encoding="utf-8",
    )
    (folder / "APPROVED").write_text(_approved_text(board_id, now), encoding="utf-8")
    verify = folder / "VERIFY.sh"
    verify.write_text(VERIFY_SH, encoding="utf-8")
    verify.chmod(0o755)
    (folder / "VERIFY_TASK.md").write_text(
        "Confirm RESULT.md includes evidence for the stated outcome.\n",
        encoding="utf-8",
    )
    return folder


def after_verify(queue, directory, status="", verdict="", seconds=None, key="") -> dict:
    """Post-verify hook. Safe to call from dispatch_pass.finish(); never raises to the caller."""
    out = {"advanced": False, "reason": "", "folder": None, "objective": None}
    try:
        queue = Path(queue)
        directory = Path(directory)
        if not enabled(queue):
            out["reason"] = "off"
            return out
        if is_contract_bug(status, verdict, seconds):
            out["reason"] = "contract-bug"
            return out
        if not verified_pass(status, verdict):
            out["reason"] = "not-pass"
            return out
        oid = _ticket_objective_id(directory)
        if not oid:
            # A CONSTRAINT file with free text still maps via keywords
            if feeds_binding_constraint(queue, directory):
                for obj in load_objectives(queue):
                    if feeds_binding_constraint(queue, " ".join(obj.get("constraint_keywords") or []) + " " + directory.name):
                        # tighter: match this ticket's constraint/name to one objective
                        blob = (directory.name + " " + _text(directory / "CONSTRAINT") + " " + _text(directory / "TASK.md")[:1500]).lower()
                        if any(str(k).lower() in blob for k in (obj.get("constraint_keywords") or [])):
                            oid = obj.get("id")
                            break
        obj = _objective_by_id(queue, oid) if oid else None
        if not obj:
            out["reason"] = "no-objective"
            return out
        folder = seed_next(queue, obj)
        if folder is None:
            out["reason"] = "not-seeded"
            out["objective"] = oid
            return out
        out.update({"advanced": True, "reason": "seeded", "folder": str(folder), "objective": oid})
        try:
            ev = queue / "events.log"
            with ev.open("a", encoding="utf-8") as fh:
                stamp = _now_et().strftime("%Y-%m-%d %H:%M:%S ET")
                fh.write(f"{stamp}\t{key or directory.name}\tspecialist-objectives-advance\t"
                         f"objective={oid} next={folder.name}\n")
        except OSError:
            pass
        return out
    except Exception as exc:  # never break dispatch
        out["reason"] = type(exc).__name__
        return out


def report_lines(queue: Path | None = None, data: dict | None = None) -> list[str]:
    """Compact bullets for the Binding constraints by objective report section."""
    rows = None
    if data and data.get("binding_constraints"):
        rows = data["binding_constraints"]
    elif queue is not None:
        rows = load_objectives(queue)
    elif data is not None:
        rows = load_objectives(Path(data.get("queue") or Path.home() / "agent-queue"))
    if not rows:
        return ["- No specialist objectives file on disk."]
    lines = []
    for obj in rows:
        owner = obj.get("owner") or obj.get("id") or "?"
        metric = obj.get("metric_current") or obj.get("metric") or "(not recorded)"
        change = obj.get("metric_change") or ""
        constraint = obj.get("binding_constraint") or "(not recorded)"
        done = obj.get("done_against_constraint") or obj.get("next_eligible_step") or ""
        wait = "yes" if obj.get("waits_on_rodney") else "no"
        metric = metric.rstrip()
        if change:
            bit = f"- {owner}. Metric: {metric} Change: {change}. Constraint: {constraint} Against it: {done} Waits on Rodney: {wait}."
        else:
            end = "" if metric.endswith((".", "!", "?")) else "."
            bit = f"- {owner}. Metric: {metric}{end} Constraint: {constraint} Against it: {done} Waits on Rodney: {wait}."
        lines.append(bit)
    return lines


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    args = p.parse_args()
    print(json.dumps({"objectives": load_objectives(Path(args.queue)),
                      "lines": report_lines(Path(args.queue))}, indent=2))
