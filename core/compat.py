"""Compatibility exports for consumers that still read legacy state files."""
from __future__ import annotations

import json
import os
from pathlib import Path


def export_legacy(state_dir: Path, output_dir: Path) -> dict[str, str]:
    """Copy public JSON state into the legacy state-file layout.

    The export is intentionally limited to JSON files and never reads pack data.
    It refuses output inside the source tree.
    """
    source = Path(state_dir).resolve()
    output = Path(output_dir).resolve()
    if output == source or source in output.parents:
        raise ValueError("output directory must be outside the AgentOS state directory")
    try:
        list(source.iterdir())
    except OSError as exc:
        raise RuntimeError(f"cannot read AgentOS state directory {source}") from exc

    output.mkdir(parents=True, exist_ok=True)
    exported: dict[str, str] = {}
    source_errors: list[OSError] = []

    def raise_walk_error(error: OSError) -> None:
        source_errors.append(error)

    for root, _, names in os.walk(source, onerror=raise_walk_error):
        for name in sorted(names):
            path = Path(root) / name
            if path.is_symlink() or path.suffix != ".json" or not path.is_file():
                continue
            relative = path.relative_to(source)
            target = output / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                # Parse and rewrite to ensure a deterministic, complete JSON export.
                payload = json.loads(path.read_text(encoding="utf-8"))
            except OSError as exc:
                raise RuntimeError(f"cannot read AgentOS state file {path}") from exc
            target.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            exported[relative.as_posix()] = str(target)
    if source_errors:
        error = source_errors[0]
        raise RuntimeError(f"cannot read AgentOS state directory {source}") from error
    return exported
