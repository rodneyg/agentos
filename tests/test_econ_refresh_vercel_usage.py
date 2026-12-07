"""Vercel usage collection is part of every economic refresh."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import econ_refresh


class VercelUsageRefreshTests(unittest.TestCase):
    def test_usage_collector_runs_before_recompute_and_records_result(self):
        with tempfile.TemporaryDirectory() as temp:
            queue = Path(temp)
            calls = []

            def run(argv, **kwargs):
                calls.append(argv)
                return type("Proc", (), {"returncode": 0, "stdout": "safedose\twritten\n", "stderr": ""})()

            with patch.object(econ_refresh, "refresh_jobs", return_value=(True, "ok")), \
                 patch.object(econ_refresh, "refresh_gmail", return_value=(True, "ok")), \
                 patch.object(econ_refresh, "refresh_stripe", return_value=(True, "ok")), \
                 patch.object(econ_refresh.subprocess, "run", side_effect=run), \
                 patch.object(econ_refresh, "audit", return_value={"ok": True, "sources": {}, "problems": []}), \
                 patch.object(econ_refresh, "write_health"), \
                 patch.object(econ_refresh, "raise_flags"), \
                 patch.object(econ_refresh, "build_advance_first", return_value={"awaiting_total": 0, "fresh": False}), \
                 patch.object(econ_refresh, "recompute", side_effect=lambda q, force: calls.append("recompute") or {}):
                result = econ_refresh.run(queue, sources=("jobs", "gmail", "stripe"))

            self.assertEqual(len(calls), 2)
            self.assertTrue(str(calls[0][1]).endswith("collect_vercel_usage.py"))
            self.assertEqual(calls[1], "recompute")
            self.assertEqual(result["refresh"]["vercel_usage"], {"ok": True, "detail": "safedose\twritten"})
            self.assertEqual(econ_refresh.load_state(queue)["vercel_usage"]["last_error"], "")

    def test_collector_failure_is_recorded_and_does_not_stop_funnels(self):
        with tempfile.TemporaryDirectory() as temp:
            queue = Path(temp)
            calls = []

            def run(argv, **kwargs):
                calls.append(argv)
                return type("Proc", (), {"returncode": 1, "stdout": "safedose\terror\tmetrics failed", "stderr": ""})()

            with patch.object(econ_refresh, "refresh_jobs", return_value=(True, "ok")), \
                 patch.object(econ_refresh, "refresh_gmail", return_value=(True, "ok")), \
                 patch.object(econ_refresh, "refresh_stripe", return_value=(True, "ok")), \
                 patch.object(econ_refresh.subprocess, "run", side_effect=run), \
                 patch.object(econ_refresh, "audit", return_value={"ok": True, "sources": {}, "problems": []}), \
                 patch.object(econ_refresh, "write_health"), \
                 patch.object(econ_refresh, "raise_flags"), \
                 patch.object(econ_refresh, "build_advance_first", return_value={"awaiting_total": 0, "fresh": False}), \
                 patch.object(econ_refresh, "recompute", side_effect=lambda q, force: calls.append("recompute") or {"funnels": "ok"}):
                result = econ_refresh.run(queue, sources=("jobs", "gmail", "stripe"))

            self.assertEqual(calls[1], "recompute")
            self.assertEqual(result["refresh"]["vercel_usage"]["ok"], False)
            self.assertEqual(result["recompute"]["funnels"], "ok")
            self.assertIn("metrics failed", econ_refresh.load_state(queue)["vercel_usage"]["last_error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
