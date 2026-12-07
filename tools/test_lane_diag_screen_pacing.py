#!/usr/bin/env python3
"""Screen lane held only by overnight NOT_BEFORE pacing is not an actionable underutilized lane (Dec 5 2026)."""
import sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import operating_loop as ol

q = Path(tempfile.mkdtemp())
lane = {"provider": "available", "held": {"not-before": 47, "hold": 8}, "useful_n": 1, "useful_h": 0.08, "target_h": 2.0}
d = ol.diagnose_lane(q, "screen", lane, {})
assert d["actionable"] is False and d["cause"].startswith("held:not-before"), d
lane2 = {"provider": "available", "held": {"hold": 8}, "useful_n": 1, "useful_h": 0.08, "target_h": 2.0}
assert ol.diagnose_lane(q, "screen", lane2, {})["actionable"] is True
assert ol.diagnose_lane(q, "codex", dict(lane, held={"not-before": 47}), {})["actionable"] is True
print("ok")
