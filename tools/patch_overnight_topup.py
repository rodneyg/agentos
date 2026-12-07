#!/usr/bin/env python3
"""Add target_override to overnight_topup.maybe_run. Idempotent."""
from pathlib import Path
import sys
p = Path(sys.argv[1] if len(sys.argv) > 1 else Path.home() / "agent-queue/tools/overnight_topup.py")
text = p.read_text(encoding="utf-8")
if "target_override" in text:
    print("already patched")
    raise SystemExit(0)
old_sig = """    extra_candidates: list[dict] | None = None,
    stage_fn=None,
    alert_fn=None,
    alloc_fn=None,
    write_marker_flag: bool = True,
) -> dict:"""
new_sig = """    extra_candidates: list[dict] | None = None,
    stage_fn=None,
    alert_fn=None,
    alloc_fn=None,
    write_marker_flag: bool = True,
    target_override: float | None = None,
) -> dict:"""
if old_sig not in text:
    raise SystemExit("signature not found")
text = text.replace(old_sig, new_sig, 1)
old_t = "    target_h = target_hours(when)\n"
new_t = "    target_h = float(target_override) if target_override is not None else target_hours(when)\n"
if old_t not in text:
    raise SystemExit("target_h assignment not found")
text = text.replace(old_t, new_t, 1)
p.write_text(text, encoding="utf-8")
print("patched", p)
