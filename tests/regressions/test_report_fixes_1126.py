"""Incident: Nov 26 2026 (t1524u report audit).
1. opportunity-engine launchd job crashed every run: discovery_strategies.coverage_investigation
   called .get on a scalar entry in dispatch/discovery-sources.json (AttributeError).
2. capabilities-refresh crashed: _add_event compared naive and aware datetimes (TypeError).
Fix: tolerate scalar entries; treat naive timestamps as ET before comparing.
"""
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
import sys
_HERE = Path(__file__).resolve().parent
for _c in (_HERE, _HERE.parents[1] / "tests" / "regressions"):
    if (_c / "_rt.py").exists():
        sys.path.insert(0, str(_c))
        break
from _rt import Base, run  # noqa: F401  (sets sys.path and sandbox guards)
import capabilities as cap
import discovery_strategies as ds


class ReportFixes1126(unittest.TestCase):
    def test_coverage_investigation_tolerates_scalar_entries(self):
        with tempfile.TemporaryDirectory() as d:
            q = Path(d)
            (q / "dispatch").mkdir()
            (q / "dispatch" / "discovery-sources.json").write_text(json.dumps(
                {"hn-hiring": {"status": "exhausted"}, "updated_epoch": 123}))
            rep = ds.coverage_investigation(q, {"arms": {}}, {}, 0.0, 1795735768.0)
            self.assertEqual(rep["legacy_discover_expand"]["hn-hiring"], "exhausted")
            self.assertEqual(rep["legacy_discover_expand"]["updated_epoch"], 123)

    def test_add_event_mixed_naive_and_aware(self):
        agent = next(iter(cap.SKILLS and ["Codex"]))
        skill = sorted(cap.SKILLS)[0]
        sk = {"durations_min": [], "history": [], "successes": 0, "failures": 0, "blocked": 0,
              "verify_pass": 0, "verify_total": 0, "known_blockers": [],
              "last_tried": "2026-11-26T10:00:00-05:00", "last_result": "success"}
        data = {"agents": {agent: {"skills": {skill: sk}}}}
        cap._add_event(data, agent, skill, dt.datetime(2026, 11, 26, 11, 0), "success", "T-1")
        self.assertEqual(sk["last_tried"][:16], "2026-11-26T11:00")
        cap._add_event(data, agent, skill, "2026-11-26T09:00:00", "failure", "T-2")
        self.assertEqual(sk["last_tried"][:16], "2026-11-26T11:00")


if __name__ == "__main__":
    unittest.main()
