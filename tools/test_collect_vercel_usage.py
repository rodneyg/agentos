"""Regression tests for the Vercel usage collector."""

from contextlib import redirect_stdout
import datetime as dt
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
import collect_vercel_usage as collector
import funnels

NOW = dt.datetime(2026, 11, 21, tzinfo=dt.timezone.utc)


class CollectorTests(unittest.TestCase):
    def test_parse_ungrouped_count(self):
        field = f"{collector.TOTAL}_count"
        self.assertEqual(collector.parse_total({
            "summary": [{field: 8}], "data": [{field: 2}, {field: 6}],
        }, field), 8)
        self.assertEqual(collector.parse_total({"summary": [{field: 0}]}, field), 0)
        for value in (True, -1, "8", None):
            with self.subTest(value=value), self.assertRaises(collector.MetricsError):
                collector.parse_total({"summary": [{field: value}]}, field)

    def test_missing_and_disabled_analytics_skip(self):
        empty = subprocess.CompletedProcess([], 0, '{"summary":[]}', "")
        disabled = subprocess.CompletedProcess([], 1, "", "Web Analytics is not enabled")
        for result in (empty, disabled):
            with self.subTest(exit_code=result.returncode), patch.object(
                collector.subprocess, "run", return_value=result
            ) as run:
                self.assertIsNone(collector.collect("safe-dose", NOW, Path.cwd()))
                run.assert_called_once()

    def test_snapshot_matches_funnel_schema(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(
            collector, "metric_total", side_effect=[8, 3]
        ):
            queue = Path(temp)
            inputs = queue / "funnels" / "inputs"
            inputs.mkdir(parents=True)
            snapshot = collector.collect("safe-dose", NOW, queue)
            collector.write_snapshot(inputs / "usage_safedose.json", snapshot)
            loaded = funnels._usage_snapshot(queue, "safedose", NOW)
            self.assertEqual(loaded, {
                "as_of": NOW.isoformat(), "source": "Vercel Web Analytics (production)",
                "visitors": 3, "installs": None, "active_users": 3,
                "window_days": 7, "notes": snapshot["notes"], "pageviews": 8,
            })

    def test_atomic_replacement_and_cleanup(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "usage_safedose.json"
            path.write_text('{"old": true}')
            replace = collector.os.replace

            def observe(source, target):
                self.assertEqual(json.loads(path.read_text()), {"old": True})
                self.assertEqual(json.loads(source.read_text()), {"new": True})
                self.assertEqual(source.parent, target.parent)
                replace(source, target)

            with patch.object(collector.os, "replace", side_effect=observe):
                collector.write_snapshot(path, {"new": True})
            with patch.object(collector.os, "replace", side_effect=OSError):
                with self.assertRaises(OSError):
                    collector.write_snapshot(path, {"failed": True})
            self.assertEqual(json.loads(path.read_text()), {"new": True})
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_cli_secrets_never_reach_output(self):
        secret = "synthetic-secret-test-value"
        result = subprocess.CompletedProcess([], 1, f"token={secret}", f"401 cookie={secret}")
        output = io.StringIO()
        with patch.object(collector.subprocess, "run", return_value=result) as run, patch.object(
            collector, "projects", return_value={"safedose": "safe-dose"}
        ), patch.dict(collector.os.environ, {"VERCEL_TOKEN": secret}), redirect_stdout(output):
            self.assertEqual(collector.main(["--product", "safedose"]), 1)
        self.assertNotIn(secret, output.getvalue())
        self.assertNotIn(secret, run.call_args.args[0])
        self.assertIn("authentication rejected", output.getvalue())

    def test_dry_run_uses_registry_without_writing(self):
        with tempfile.TemporaryDirectory() as temp:
            queue = Path(temp)
            (queue / "products.tsv").write_text("key\tvercel\nphantom-audio-lab\tphantom-personal\n")
            with patch.object(collector, "QUEUE", queue), patch.object(
                collector, "collect", return_value={"visitors": 1}
            ) as collect, patch.object(collector, "write_snapshot") as write, redirect_stdout(io.StringIO()):
                self.assertEqual(collector.main(["--product", "phantom", "--dry-run"]), 0)
            self.assertEqual(collect.call_args.args[0], "phantom-personal")
            write.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
