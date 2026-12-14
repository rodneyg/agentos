"""Compatibility exports for the Dashboard's legacy state-file readers."""
from __future__ import annotations

import json
import os
from pathlib import Path

TICKET_FIELDS = ("id", "title", "kind", "lane", "state", "created", "updated", "attempts")
BREAKER_FIELDS = ("state", "consecutive_failures", "trips", "retry_after", "updated")


def _read_object(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise RuntimeError("cannot read AgentOS state file %s" % path) from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError("invalid JSON in AgentOS state file %s" % path) from exc
    if not isinstance(value, dict):
        raise RuntimeError("expected JSON object in AgentOS state file %s" % path)
    return value


def export_legacy(state_dir: Path, output_dir: Path) -> dict[str, str]:
    """Export display-only ticket and breaker JSON, excluding prompts and approvals."""
    source = Path(state_dir).resolve()
    output = Path(output_dir).resolve()
    if output == source or source in output.parents:
        raise ValueError("output directory must be outside the AgentOS state directory")
    try:
        list(source.iterdir())
    except OSError as exc:
        raise RuntimeError("cannot read AgentOS state directory %s" % source) from exc

    exported: dict[str, str] = {}
    sources = (
        ("tickets", "T-*.json", TICKET_FIELDS, ("id", "title", "state")),
        ("breaker", "*.json", BREAKER_FIELDS, ()),
    )
    for folder, pattern, fields, required in sources:
        source_dir = source / folder
        if not source_dir.exists():
            continue
        if not source_dir.is_dir():
            raise RuntimeError("AgentOS state path is not a directory: %s" % source_dir)
        for path in sorted(source_dir.glob(pattern)):
            if path.is_symlink() or not path.is_file():
                continue
            record = _read_object(path)
            if any(key not in record for key in required):
                raise RuntimeError("state file is missing dashboard fields: %s" % path)
            safe = {key: record[key] for key in fields if key in record}
            relative = path.relative_to(source)
            target = output / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(safe, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            exported[relative.as_posix()] = str(target)
    return exported
