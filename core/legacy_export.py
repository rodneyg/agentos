"""Export a safe dashboard view of AgentOS state in the legacy file layout."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


TICKET_FIELDS = ("id", "title", "kind", "lane", "state", "created", "updated", "attempts")
OUTCOME_FIELDS = ("at", "ticket", "lane", "runner", "verdict", "state")
BREAKER_FIELDS = ("state", "consecutive_failures", "trips", "retry_after", "updated")


def _read_json(path: Path) -> dict:
    try:
        with path.open(encoding="utf-8") as f:
            value = json.load(f)
    except OSError as exc:
        raise RuntimeError("cannot read AgentOS source %s" % path) from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError("invalid JSON in AgentOS source %s" % path) from exc
    if not isinstance(value, dict):
        raise RuntimeError("expected a JSON object in AgentOS source %s" % path)
    return value


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".agentos-export-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, sort_keys=True, indent=2)
            f.write("\n")
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _object_lines(path: Path) -> list[dict]:
    rows = []
    try:
        with path.open(encoding="utf-8") as f:
            for number, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise RuntimeError("invalid JSON at %s:%d" % (path, number)) from exc
                if not isinstance(row, dict):
                    raise RuntimeError("expected a JSON object at %s:%d" % (path, number))
                rows.append(row)
    except OSError as exc:
        raise RuntimeError("cannot read AgentOS source %s" % path) from exc
    return rows


def export_legacy(state_dir: Path, destination: Path) -> list[Path]:
    """Write tickets/, outcomes.jsonl, and breaker/ in legacy dashboard layout.

    Only display fields are copied. Prompts, metadata, approval contents, and
    event histories are deliberately omitted. The caller chooses the destination;
    source state is never modified.
    """
    state_dir = Path(state_dir)
    destination = Path(destination)
    resolved_state = state_dir.resolve()
    resolved_destination = destination.resolve()
    if resolved_destination == resolved_state or resolved_state in resolved_destination.parents:
        raise ValueError("legacy export destination must be outside AgentOS state: %s" % destination)
    if not state_dir.is_dir():
        raise RuntimeError("AgentOS state directory is missing: %s" % state_dir)
    ticket_dir = state_dir / "tickets"
    breaker_dir = state_dir / "breaker"
    if not ticket_dir.is_dir():
        raise RuntimeError("AgentOS ticket directory is missing: %s" % ticket_dir)
    if not breaker_dir.is_dir():
        raise RuntimeError("AgentOS breaker directory is missing: %s" % breaker_dir)

    tickets = []
    for path in sorted(ticket_dir.glob("T-*.json")):
        raw = _read_json(path)
        if not all(key in raw for key in ("id", "title", "state")):
            raise RuntimeError("ticket is missing dashboard fields: %s" % path)
        tickets.append({key: raw[key] for key in TICKET_FIELDS if key in raw})

    outcome_path = state_dir / "outcomes.jsonl"
    outcomes = _object_lines(outcome_path)
    breakers = []
    for path in sorted(breaker_dir.glob("*.json")):
        raw = _read_json(path)
        breakers.append((path.name, {key: raw[key] for key in BREAKER_FIELDS if key in raw}))

    written = []
    for ticket in tickets:
        out = destination / "tickets" / (ticket["id"] + ".json")
        _write_json(out, ticket)
        written.append(out)
    outcome_out = destination / "outcomes.jsonl"
    outcome_out.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".agentos-export-", dir=str(outcome_out.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            for row in outcomes:
                safe = {key: row[key] for key in OUTCOME_FIELDS if key in row}
                f.write(json.dumps(safe, sort_keys=True) + "\n")
        os.replace(name, outcome_out)
    finally:
        if os.path.exists(name):
            os.unlink(name)
    written.append(outcome_out)
    for filename, breaker in breakers:
        out = destination / "breaker" / filename
        _write_json(out, breaker)
        written.append(out)
    return written
