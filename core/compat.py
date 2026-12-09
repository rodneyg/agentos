"""Compatibility exports for consumers that still read legacy state files."""
from __future__ import annotations

import json
import shutil
from pathlib import Path


def export_legacy(state_dir: Path, output_dir: Path) -> dict[str, str]:
    """Copy public JSON state into the legacy state-file layout.

    The export is intentionally limited to JSON files. It never exports logs,
    credentials, or pack data, and refuses output inside the source tree.
    """
    source = Path(state_dir).resolve()
    output = Path(output_dir).resolve()
    if output == source or source in output.parents:
        raise ValueError("output directory must be outside the AgentOS state directory")
    output.mkdir(parents=True, exist_ok=True)
    exported: dict[str, str] = {}
    for path in sorted(source.rglob("*.json")):
        if not path.is_file():
            continue
        relative = path.relative_to(source)
        target = output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        # Parse and rewrite to ensure a deterministic, complete JSON export.
        payload = json.loads(path.read_text(encoding="utf-8"))
        target.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        exported[relative.as_posix()] = str(target)
    return exported
