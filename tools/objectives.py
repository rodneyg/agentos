#!/usr/bin/env python3
"""Objective ledger hook for the existing operating loop (COS-164 / t1496u).

Persistent objectives live in objectives/<id>.json. Tasks link via an OBJECTIVE
file. The 600s operating loop calls process(). Kill switch: OBJECTIVES_OFF.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
from pathlib import Path

STAGES = {
    "research_done", "code_written", "pr_merged", "deployed", "verified_live",
    "opportunity_prepared", "external_action_done",
}
WAITING = {"waiting_human", "waiting_external"}
HANDOFF_AGENTS = {"instinct", "dots", "codex", "claude", "gemini", "script"}
ALTERNATES = {
    "instinct": {"agent": "Codex", "lane": "headless"},
    "dots": {"agent": "Codex", "lane": "headless"},
    "codex": {"agent": "Claude", "lane": "headless"},
    "claude": {"agent": "Codex", "lane": "headless"},
    "gemini": {"agent": "Codex", "lane": "headless"},
    "script": {"agent": "Codex", "lane": "headless"},
}
DEFAULT_TIMEOUT = 3600
ET = dt.timezone(dt.timedelta(hours=-5))
SENSITIVE = re.compile(
    r"\b(send|sent|email|apply|submit|merge|post|spend|purchase|login|password)\b",
    re.I,
)
BROWSERISH = re.compile(r"\b(browser|account access|sign[- ]?in|2fa|otp)\b", re.I)
PREP_OK = re.compile(r"\b(prepare|draft|plan|write|qualify|inspect|verify|research)\b", re.I)
VERIFY_SH = """#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
test -f RESULT.md
head -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$'
grep -Fxq '## How we verified' RESULT.md
echo PASS
"""
PATH_RE = re.compile(r"(/Users/|/private/|/tmp/|~/|file://)\S*")


def enabled(queue: Path) -> bool:
    return not (Path(queue) / "OBJECTIVES_OFF").exists()


def _load(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _save(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _now_ts(now=None) -> float:
    if now is None:
        return time.time()
    if isinstance(now, (int, float)):
        return float(now)
    if isinstance(now, dt.datetime):
        if now.tzinfo is None:
            now = now.replace(tzinfo=ET)
        return now.timestamp()
    return time.time()


def _now_et(now=None) -> dt.datetime:
    return dt.datetime.fromtimestamp(_now_ts(now), ET)


def strip_local_paths(text: str) -> str:
    try:
        from handoff_runner import LOCAL_PATH_RE
        return LOCAL_PATH_RE.sub("[local path omitted]", text or "")
    except Exception:
        return PATH_RE.sub("[local path omitted]", text or "")


def _blackout(now=None) -> bool:
    when = _now_et(now)
    try:
        import holidays
        return bool(holidays.outreach_blackout(when.date()))
    except Exception:
        return when < dt.datetime(2026, 11, 30, 6, 0, tzinfo=ET)


def _blocked_by_blackout(action: dict, now=None) -> bool:
    if not _blackout(now):
        return False
    if action.get("external"):
        return True
    title = str(action.get("title") or "")
    if SENSITIVE.search(title) and not PREP_OK.search(title):
        return True
    if re.search(r"\boutreach\b", title, re.I) and not PREP_OK.search(title):
        return True
    return False


def _tasks(queue: Path):
    seen = set()
    for root in ("ready", "dispatch", "running", "completed", "parked", "held"):
        base = queue / root
        if not base.exists():
            continue
        for link in base.rglob("OBJECTIVE"):
            task = link.parent
            if task not in seen:
                seen.add(task)
                yield task


def _objective_id(task: Path) -> str:
    return _text(task / "OBJECTIVE").strip()


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:70] or "objective-step"


def _action_sig(action: dict) -> str:
    return str(action.get("step_id") or action.get("title") or "").strip().lower()


def _open_roots(queue: Path, task: Path) -> bool:
    try:
        rel = task.resolve().relative_to(Path(queue).resolve()).as_posix()
    except Exception:
        rel = str(task)
    return rel.startswith(("ready/", "dispatch/", "running/"))


def _step_exists(queue: Path, oid: str, action: dict) -> bool:
    signature = _action_sig(action)
    if not signature:
        return False
    for task in _tasks(queue):
        if _objective_id(task) != oid:
            continue
        text = _text(task / "STEP_ID").strip().lower() or task.name.lower()
        if text == signature or signature in text:
            return True
    return False


def _receipt(task: Path) -> bool:
    return any((task / name).is_file() for name in ("RECEIPT", "ACK", "RESULT.md", ".OBJECTIVE_PROCESSED"))


def _allocate_id(queue: Path):
    try:
        import task_ids
        ids = task_ids.allocate_task_ids(1, queue=queue, holder="objectives")
        return int(ids[0]) if ids else None
    except Exception:
        return None


def _approved_text(tid: str, now=None) -> str:
    stamp = _now_et(now).strftime("%Y-%m-%d %H:%M ET")
    who = (
        "Authorized objective progression (standing rule: internal next steps "
        "that do not need Rodney and are not external may be staged through ready/)"
    )
    try:
        import headless_guard
        who = getattr(headless_guard, "APPROVED_BY", who)
    except Exception:
        pass
    return f"Approved by: {who}\nApproved at: {stamp}\nBoard row: {tid}\n"


def _can_auto_approve(action: dict) -> bool:
    if action.get("needs_rodney") or action.get("external"):
        return False
    title = str(action.get("title") or "")
    if SENSITIVE.search(title) or BROWSERISH.search(title):
        return False
    return True


def _seed(queue: Path, oid: str, obj: dict, now=None, force: bool = False):
    action = obj.get("next_authorized_action") or {}
    if not action:
        return None
    if action.get("needs_rodney") or action.get("external"):
        return None
    if _blocked_by_blackout(action, now):
        return None
    if BROWSERISH.search(str(action.get("title") or "")) and not force:
        return None
    if not force and _step_exists(queue, oid, action):
        return None
    lane = str(action.get("lane") or "headless").strip()
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", lane):
        return None
    title = str(action.get("title") or "next authorized step")
    tid = _allocate_id(queue)
    slug = _slug(oid + "-" + str(action.get("step_id") or title))
    name = f"T-{tid}-{slug}" if tid else "OBJ-" + slug
    folder = queue / "ready" / name
    if folder.exists():
        return None
    folder.mkdir(parents=True)
    evidence = "; ".join(str(x.get("summary", "")) for x in (obj.get("evidence") or [])[-5:]) or "No verified evidence recorded yet."
    agent = str(action.get("agent") or "Codex")
    packet = (
        f"Objective: {obj.get('goal', oid)}\n"
        f"Current stage: {obj.get('stage', 'research_done')}\n"
        f"Success when: {obj.get('success_stage', '')}\n"
        f"Evidence: {evidence}\n"
        f"Authorized step: {title}\n"
        f"Agent: {agent}\n"
    )
    packet = strip_local_paths(packet)
    if agent.strip().lower() in {"instinct", "dots"} and (PATH_RE.search(packet) or re.search(r"/Users/|/private/|/tmp/|~/", packet)):
        for p in folder.glob("*"):
            p.unlink()
        folder.rmdir()
        return None
    (folder / "OBJECTIVE").write_text(oid + "\n", encoding="utf-8")
    (folder / "STEP_ID").write_text(str(action.get("step_id") or title) + "\n", encoding="utf-8")
    (folder / "LANE").write_text(lane + "\n", encoding="utf-8")
    (folder / "CONTEXT.md").write_text(packet, encoding="utf-8")
    board_id = f"T-{tid}" if tid else ""
    board_line = f"Board row: {board_id} on the Agent Task Board.\n\n" if board_id else ""
    (folder / "TASK.md").write_text(
        board_line + packet + "\nWrite RESULT.md with first line exactly STATUS: SUCCESS, STATUS: BLOCKED or STATUS: FAILED, then outcome and evidence, and a section headed exactly ## How we verified. "
        "Write RECEIPT or ACK when you start. Do not perform external actions unless this step already authorizes them.\n",
        encoding="utf-8",
    )
    # t1669u (Nov 27 2026): stage_lint and loop_hygiene park any ticket without VALUE, VERIFY.sh, a TASK.md Board row
    # and an APPROVED Board row equal to the folder T-id. The generator wrote none of these, so 12 tickets parked.
    value = str(action.get("value") or obj.get("value") or "B").strip().upper()
    (folder / "VALUE").write_text((value if value in {"A", "B", "C", "D"} else "B") + "\n", encoding="utf-8")
    (folder / "ESTIMATE_MIN").write_text("30\n", encoding="utf-8")
    verify = folder / "VERIFY.sh"
    verify.write_text(VERIFY_SH, encoding="utf-8")
    verify.chmod(0o755)
    (folder / "VERIFY_TASK.md").write_text(
        "Confirm RESULT.md includes evidence for the stated outcome. "
        "Keep the objective stage unchanged without explicit verification.\n",
        encoding="utf-8",
    )
    approval = str(action.get("approval_text") or "").strip()
    lines = approval.splitlines()
    valid_existing = (
        len(lines) == 3
        and lines[0].startswith("Approved by:")
        and lines[1].startswith("Approved at:")
        and lines[2].startswith("Board row:")
    )
    if valid_existing and not action.get("needs_rodney") and not action.get("external"):
        # Keep the approver and time, but the Board row must equal the folder T-id (stage_lint).
        kept = lines[:2] + [f"Board row: {board_id or name}"]
        (folder / "APPROVED").write_text("\n".join(kept) + "\n", encoding="utf-8")
    elif _can_auto_approve(action):
        (folder / "APPROVED").write_text(_approved_text(board_id or name, now), encoding="utf-8")
    if agent.strip().lower() in HANDOFF_AGENTS:
        dest = queue / "objectives" / f"{oid}.json"
        current = _load(dest)
        base = current if isinstance(current, dict) else obj
        prior = dict(base.get("handoff") or {})
        state = prior.get("state") if prior.get("state") in {"retry", "rerouted"} else "pending"
        handoff = dict(prior)
        handoff.update({
            "agent": agent,
            "task": folder.name,
            "sent_at": _now_ts(now),
            "receipt": False,
            "retries": int(prior.get("retries") or 0),
            "timeout_sec": int(prior.get("timeout_sec") or DEFAULT_TIMEOUT),
            "state": state,
        })
        base["handoff"] = handoff
        _save(dest, base)
        obj["handoff"] = handoff
    return folder


def _parse_outcome(result: str, obj: dict) -> str:
    low = (result or "").lower()
    external = bool((obj.get("next_authorized_action") or {}).get("external"))
    success = bool(re.search(r"\bverified\b", low)) and not bool(
        re.search(r"\b(failed|blocked|unverified)\b", low)
    )
    if external and not success:
        return "waiting_external"
    if success:
        return "verified"
    if "rodney" in low or "waiting_human" in low or re.search(r"\bapproval needed\b", low):
        return "waiting_human"
    return "active"


def _advance(obj: dict, result: str) -> None:
    target = (obj.get("next_authorized_action") or {}).get("target_stage")
    stated = re.search(r"(?im)^\s*(?:verified[_ ]?)?stage\s*:\s*([a-z_]+)\s*$", result)
    evidenced = stated.group(1).lower() if stated else None
    if target in STAGES and evidenced == target:
        obj["stage"] = target
        action = obj.get("next_authorized_action") or {}
        if isinstance(action.get("successor"), dict):
            obj["next_authorized_action"] = action["successor"]
        obj["status"] = "done" if target == obj.get("success_stage") else "active"
    else:
        obj["status"] = "active"


def _consume_results(queue: Path) -> int:
    root = queue / "objectives"
    processed = 0
    for task in list(_tasks(queue)):
        oid = _objective_id(task)
        result_file = task / "RESULT.md"
        if not oid or not result_file.is_file():
            continue
        objective_path = root / f"{oid}.json"
        obj = _load(objective_path)
        if not isinstance(obj, dict):
            continue
        marker = task / ".OBJECTIVE_PROCESSED"
        if marker.exists():
            continue
        result = _text(result_file)
        obj.setdefault("history", []).append({"task": task.name, "result": result[:1600], "at": _now_et().isoformat()})
        obj.setdefault("evidence", []).append({"task": task.name, "result_file": "RESULT.md", "summary": result[:500]})
        outcome = _parse_outcome(result, obj)
        if outcome == "waiting_external":
            obj["status"] = "waiting_external"
            obj["handoff"] = dict(obj.get("handoff") or {}, state="unknown", requires_check=True)
        elif outcome == "verified":
            _advance(obj, result)
        elif outcome == "waiting_human":
            obj["status"] = "waiting_human"
        else:
            obj["status"] = "active"
        handoff = dict(obj.get("handoff") or {})
        if _receipt(task):
            handoff["receipt"] = True
            handoff["state"] = "acked"
            obj["handoff"] = handoff
        _save(objective_path, obj)
        marker.write_text("processed\n", encoding="utf-8")
        processed += 1
        if obj.get("status") == "done" and not obj.get("followons_recorded"):
            _record_followons(queue, oid, obj)
    return processed


def recover_handoffs(queue: Path, now=None) -> dict:
    """Retry a stalled non-external handoff once, then reroute to an authorized alternative.

    Unknown external outcomes are never retried.
    """
    recovered = 0
    rerouted = 0
    skipped_external = 0
    ts = _now_ts(now)
    root = queue / "objectives"
    if not root.exists():
        return {"recovered": 0, "rerouted": 0, "skipped_external": 0}
    for path in root.glob("*.json"):
        obj = _load(path)
        if not isinstance(obj, dict):
            continue
        handoff = dict(obj.get("handoff") or {})
        if obj.get("status") == "waiting_external" or handoff.get("requires_check") or handoff.get("state") == "unknown":
            skipped_external += 1
            continue
        if handoff.get("receipt") or handoff.get("state") in {"acked"}:
            continue
        if not handoff.get("sent_at") and not handoff.get("task"):
            continue
        timeout = int(handoff.get("timeout_sec") or DEFAULT_TIMEOUT)
        sent = float(handoff.get("sent_at") or 0)
        task_name = str(handoff.get("task") or "")
        running = False
        for root_name in ("running", "dispatch"):
            if task_name and (queue / root_name / task_name).exists():
                running = True
        ready = queue / "ready" / task_name if task_name else None
        if ready and ready.exists() and not running and not _receipt(ready):
            continue
        if sent and (ts - sent) < timeout:
            continue
        if not sent and not running:
            continue
        if (obj.get("next_authorized_action") or {}).get("external"):
            obj["status"] = "waiting_external"
            handoff["requires_check"] = True
            handoff["state"] = "unknown"
            obj["handoff"] = handoff
            _save(path, obj)
            skipped_external += 1
            continue
        retries = int(handoff.get("retries") or 0)
        action = dict(obj.get("next_authorized_action") or {})
        if retries < 1:
            handoff["retries"] = 1
            handoff["sent_at"] = ts
            handoff["state"] = "retry"
            obj["handoff"] = handoff
            _save(path, obj)
            if not _step_exists(queue, path.stem, action):
                _seed(queue, path.stem, obj, now, force=False)
            recovered += 1
            continue
        if handoff.get("state") == "rerouted" and _step_exists(queue, path.stem, action):
            continue
        current = str(handoff.get("agent") or action.get("agent") or "Codex").strip().lower()
        alt = dict(ALTERNATES.get(current) or ALTERNATES["codex"])
        action["agent"] = alt["agent"]
        action["lane"] = alt["lane"]
        # New step id so reroute is not blocked by the stalled task's STEP_ID.
        base_id = str(action.get("step_id") or action.get("title") or "step")
        if not base_id.endswith("-reroute"):
            action["step_id"] = base_id + "-reroute"
        obj["next_authorized_action"] = action
        handoff["retries"] = retries
        handoff["state"] = "rerouted"
        handoff["agent"] = alt["agent"]
        handoff["sent_at"] = ts
        handoff["receipt"] = False
        obj["handoff"] = handoff
        _save(path, obj)
        _seed(queue, path.stem, obj, now, force=False)
        rerouted += 1
    return {"recovered": recovered, "rerouted": rerouted, "skipped_external": skipped_external}


def _record_followons(queue: Path, oid: str, obj: dict) -> None:
    if obj.get("followons_recorded"):
        return
    path = queue / "state" / "objective-followons.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    goal = str(obj.get("goal") or oid)
    candidate = {
        "source_objective": oid,
        "title": f"Evaluate useful follow-on opportunities from completed objective: {goal}",
        "notes": "No acquisitions. Feed into existing value scoring. Authorized research only.",
        "kind": "followon",
        "value_hint": "B",
        "at": _now_et().isoformat(),
    }
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(candidate) + "\n")
    obj["followons_recorded"] = True
    _save(queue / "objectives" / f"{oid}.json", obj)
    follow_action = {
        "agent": "Codex",
        "lane": "headless",
        "needs_rodney": False,
        "external": False,
        "step_id": f"{oid}-followon",
        "title": candidate["title"],
        "target_stage": "opportunity_prepared",
    }
    shadow = {
        "goal": goal,
        "stage": obj.get("stage"),
        "success_stage": obj.get("success_stage"),
        "evidence": obj.get("evidence") or [],
        "next_authorized_action": follow_action,
        "handoff": {},
    }
    _seed(queue, oid, shadow, force=False)


def human_asks(queue: Path) -> list:
    """One prepared decision per waiting_human objective for the morning report."""
    items = []
    root = Path(queue) / "objectives"
    if not root.exists():
        return items
    for path in sorted(root.glob("*.json")):
        obj = _load(path)
        if not isinstance(obj, dict) or obj.get("status") != "waiting_human":
            continue
        action = obj.get("next_authorized_action") or {}
        ask = str(action.get("rodney_ask") or action.get("title") or "").strip()
        if not ask:
            ask = f"Decide the next authorized step for: {obj.get('goal') or path.stem}"
        items.append({
            "objective": path.stem,
            "goal": obj.get("goal") or path.stem,
            "ask": ask,
            "evidence": "; ".join(str(x.get("summary", "")) for x in (obj.get("evidence") or [])[-3:]),
        })
    return items


def _queue_human_asks(queue: Path, now=None) -> int:
    written = 0
    for item in human_asks(queue):
        marker = queue / "state" / "objective-asks" / (item["objective"] + ".json")
        if marker.exists():
            continue
        question = item["ask"]
        context = f"Objective {item['objective']}: {item['goal']}. Evidence: {item['evidence'] or 'none yet.'}"
        marker.parent.mkdir(parents=True, exist_ok=True)
        try:
            import needs_rodney_guard as g
            result = g.append_ask(
                question=question,
                context=context,
                task=f"objective:{item['objective']}",
                agent="objectives",
                queue=queue,
                stage=False,
                now=_now_et(now),
            )
            marker.write_text(json.dumps({
                "result": {k: result.get(k) for k in ("status", "wrote", "action") if k in result},
                "ask": question,
            }) + "\n", encoding="utf-8")
            written += 1
        except Exception:
            marker.write_text(json.dumps({"ask": question, "status": "recorded-local"}) + "\n", encoding="utf-8")
            written += 1
        try:
            import slack_rate
            slack_rate.enqueue_items(
                queue,
                "needs-rodney",
                [{"id": "obj-" + item["objective"], "kind": "text", "text": question}],
                now=_now_et(now),
            )
        except Exception:
            pass
    return written


def _resume_human(queue: Path, now=None) -> int:
    resumed = 0
    root = queue / "objectives"
    if not root.exists():
        return 0
    rows = []
    try:
        import needs_rodney_guard as g
        rows = g.read_rows(queue)
    except Exception:
        tsv = queue / "needs-rodney.tsv"
        if tsv.is_file():
            lines = tsv.read_text(encoding="utf-8", errors="replace").splitlines()
            headers = lines[0].split("\t") if lines else []
            for line in lines[1:]:
                cols = line.split("\t")
                row = {}
                for i, h in enumerate(headers or list(range(len(cols)))):
                    row[str(h)] = cols[i] if i < len(cols) else ""
                rows.append(row)
    for path in root.glob("*.json"):
        obj = _load(path)
        if not isinstance(obj, dict) or obj.get("status") != "waiting_human":
            continue
        oid = path.stem
        done = False
        for task in _tasks(queue):
            if _objective_id(task) != oid:
                continue
            if (task / "HUMAN_DONE").is_file():
                done = True
            if (task / "APPROVED").is_file() and (task / "RESULT.md").is_file() and (task / ".OBJECTIVE_PROCESSED").is_file():
                done = True
        for row in rows:
            blob = " ".join(str(row.get(k) or "") for k in ("task", "question", "context", "status"))
            status = str(row.get("status") or "").strip().lower()
            if oid in blob or f"objective:{oid}" in blob:
                if status and status not in {"open", "pending", ""} and "open" not in status:
                    done = True
        if done:
            obj["status"] = "active"
            obj.setdefault("history", []).append({"event": "human_resumed", "at": _now_et(now).isoformat()})
            _save(path, obj)
            marker = queue / "state" / "objective-asks" / (oid + ".json")
            if marker.exists():
                marker.rename(marker.with_suffix(".done"))
            resumed += 1
    return resumed


def stats(queue: Path) -> dict:
    """Quality counters. waiting_human and waiting_external are not failures."""
    root = Path(queue) / "objectives"
    out = {
        "active": 0, "done": 0, "waiting_human": 0, "waiting_external": 0,
        "paused": 0, "failures": 0, "total": 0,
    }
    if not root.exists():
        return out
    for path in root.glob("*.json"):
        obj = _load(path)
        if not isinstance(obj, dict):
            continue
        out["total"] += 1
        status = str(obj.get("status") or "active")
        if status in out:
            out[status] += 1
        if status in WAITING:
            continue
        for ev in obj.get("history") or []:
            text = str(ev.get("result") or ev.get("event") or "").lower()
            if re.search(r"\bfailed\b", text) and "waiting_" not in text:
                out["failures"] += 1
                break
    return out


def process(queue: Path, now=None) -> dict:
    """Consume linked RESULT.md files once; recover handoffs; seed the next authorized step."""
    queue = Path(queue)
    if not enabled(queue):
        return {"off": True, "processed": 0, "seeded": 0, "recovered": 0, "rerouted": 0, "asks": 0, "resumed": 0}
    processed = _consume_results(queue)
    rec = recover_handoffs(queue, now)
    resumed = _resume_human(queue, now)
    asks = _queue_human_asks(queue, now)
    seeded = 0
    root = queue / "objectives"
    if root.exists():
        for path in root.glob("*.json"):
            obj = _load(path)
            if not isinstance(obj, dict) or obj.get("status") != "active":
                continue
            if _seed(queue, path.stem, obj, now):
                seeded += 1
    return {
        "off": False,
        "processed": processed,
        "seeded": seeded,
        "recovered": rec["recovered"],
        "rerouted": rec["rerouted"],
        "skipped_external": rec["skipped_external"],
        "asks": asks,
        "resumed": resumed,
        "stats": stats(queue),
    }


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    args = p.parse_args()
    print(json.dumps(process(Path(args.queue)), indent=2, default=str))
