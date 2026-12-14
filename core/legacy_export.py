"""Export an allowlisted dashboard view in the legacy state-file layout."""
from __future__ import annotations
import json
import os
import tempfile
from pathlib import Path

TICKET_FIELDS = ("id", "title", "kind", "lane", "state", "created", "updated", "attempts")
OUTCOME_FIELDS = ("at", "ticket", "lane", "runner", "verdict", "state")
BREAKER_FIELDS = ("state", "consecutive_failures", "trips", "retry_after", "updated")


def _json(path):
    try:
        with Path(path).open(encoding="utf-8") as stream:
            value = json.load(stream)
    except OSError as exc:
        raise RuntimeError("cannot read AgentOS source %s" % path) from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError("invalid JSON in AgentOS source %s" % path) from exc
    if not isinstance(value, dict):
        raise RuntimeError("expected JSON object in AgentOS source %s" % path)
    return value


def _write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".agentos-export-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, sort_keys=True, indent=2)
            stream.write("\n")
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def export_legacy(state_dir: Path, destination: Path) -> list[Path]:
    """Export dashboard-only ticket, outcome, and breaker fields; never reads approvals."""
    state_dir, destination = Path(state_dir), Path(destination)
    src, dst = state_dir.resolve(), destination.resolve()
    if dst == src or src in dst.parents:
        raise ValueError("legacy export destination must be outside AgentOS state")
    if not state_dir.is_dir():
        raise RuntimeError("AgentOS state directory is missing: %s" % state_dir)
    tickets_dir, breakers_dir = state_dir / "tickets", state_dir / "breaker"
    if not tickets_dir.is_dir():
        raise RuntimeError("AgentOS ticket directory is missing: %s" % tickets_dir)
    if not breakers_dir.is_dir():
        raise RuntimeError("AgentOS breaker directory is missing: %s" % breakers_dir)
    tickets = []
    for path in sorted(tickets_dir.glob("T-*.json")):
        row = _json(path)
        if not all(key in row for key in ("id", "title", "state")):
            raise RuntimeError("ticket is missing dashboard fields: %s" % path)
        tickets.append({key: row[key] for key in TICKET_FIELDS if key in row})
    outcomes = []
    outcome_path = state_dir / "outcomes.jsonl"
    try:
        with outcome_path.open(encoding="utf-8") as stream:
            for number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise RuntimeError("invalid JSON at %s:%d" % (outcome_path, number)) from exc
                if not isinstance(row, dict):
                    raise RuntimeError("expected JSON object at %s:%d" % (outcome_path, number))
                outcomes.append({key: row[key] for key in OUTCOME_FIELDS if key in row})
    except OSError as exc:
        raise RuntimeError("cannot read AgentOS source %s" % outcome_path) from exc
    breakers = []
    for path in sorted(breakers_dir.glob("*.json")):
        row = _json(path)
        breakers.append((path.name, {key: row[key] for key in BREAKER_FIELDS if key in row}))
    written = []
    for row in tickets:
        path = destination / "tickets" / (row["id"] + ".json")
        _write(path, row)
        written.append(path)
    path = destination / "outcomes.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".agentos-export-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            for row in outcomes:
                stream.write(json.dumps(row, sort_keys=True) + "\n")
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)
    written.append(path)
    for filename, row in breakers:
        path = destination / "breaker" / filename
        _write(path, row)
        written.append(path)
    return written
