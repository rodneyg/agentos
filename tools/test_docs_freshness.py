#!/usr/bin/env python3
"""Tests for tools/docs_freshness.py."""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import docs_freshness as df  # noqa: E402

ET = ZoneInfo("America/Detroit")


class FakeResponse:
    def __init__(self, payload: dict):
        self._payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return BytesIO(self._payload)

    def __exit__(self, *args):
        return False


class CheckpointTests(unittest.TestCase):
    def test_after_830_uses_today_evening(self):
        now = dt.datetime(2026, 11, 20, 21, 15, tzinfo=ET)
        self.assertEqual(df.last_checkpoint(now), dt.datetime(2026, 11, 20, 20, 30, tzinfo=ET))

    def test_afternoon_uses_today_5am(self):
        now = dt.datetime(2026, 11, 20, 16, 0, tzinfo=ET)
        self.assertEqual(df.last_checkpoint(now), dt.datetime(2026, 11, 20, 5, 0, tzinfo=ET))

    def test_before_5am_uses_yesterdays_evening(self):
        now = dt.datetime(2026, 11, 21, 4, 50, tzinfo=ET)
        self.assertEqual(df.last_checkpoint(now), dt.datetime(2026, 11, 20, 20, 30, tzinfo=ET))

    def test_exactly_5am_is_that_checkpoint(self):
        now = dt.datetime(2026, 11, 21, 5, 0, tzinfo=ET)
        self.assertEqual(df.last_checkpoint(now), dt.datetime(2026, 11, 21, 5, 0, tzinfo=ET))


class ParseTests(unittest.TestCase):
    def test_sheet_row_after_checkpoint_is_fresh(self):
        checkpoint = dt.datetime(2026, 11, 20, 20, 30, tzinfo=ET)
        stamps = df.parse_cell_timestamps("EOD Nov 20 2026-11-20 20:55 ET")
        self.assertTrue(df.fresh_from_timestamps(stamps, checkpoint))

    def test_morning_row_is_stale_after_830(self):
        checkpoint = dt.datetime(2026, 11, 20, 20, 30, tzinfo=ET)
        stamps = df.parse_cell_timestamps("2026-11-20 13:00 ET")
        self.assertFalse(df.fresh_from_timestamps(stamps, checkpoint))

    def test_date_only_same_day_is_not_enough(self):
        checkpoint = dt.datetime(2026, 11, 20, 20, 30, tzinfo=ET)
        stamps = df.parse_cell_timestamps("2026-11-20")
        self.assertFalse(df.fresh_from_timestamps(stamps, checkpoint))


class CheckAllTests(unittest.TestCase):
    def _fresh_hooks(self, when=None):
        when = when or dt.datetime(2026, 11, 20, 21, 15, tzinfo=ET)
        stamp = dt.datetime(2026, 11, 20, 20, 55, tzinfo=ET)
        values = {"Tasks": [["2026-11-20 20:55 ET"]], "Open Items": [["2026-11-20 20:55 ET"]],
                  "Needs Rodney": [["2026-11-20 20:55 ET"]], "Log": [["2026-11-20 20:55 ET"]],
                  "Jobs": [["old"]], "Metrics": [["Last EOD check", "2026-11-20 20:55 ET"]]}
        mtimes = {
            "LESSONS.md": stamp,
            "TASK_RULES.md": stamp,
            "AGENTS.md": stamp,
            "LEARNING_LOG.md": stamp,
        }
        return when, {
            "linear_updated_at": stamp,
            "gdoc_delegation_modified": stamp,
            "gdoc_learning_modified": stamp,
            "gdoc_lessons_modified": stamp,
            "values_by_tab": values,
            "mtimes": mtimes,
        }

    def test_all_fresh_passes(self):
        when, hooks = self._fresh_hooks()
        result = df.check_all(now=when, hooks=hooks)
        self.assertFalse(result["stale"])
        self.assertEqual(result["pass_count"], 8)
        text = df.format_report(result)
        self.assertIn("PASS gdoc-delegation", text)
        self.assertIn("PASS all 8 living docs", text)
        self.assertNotIn("linear-delegation", text)
        text_lines = text.splitlines()
        self.assertTrue(any(line.startswith("PASS ") for line in text_lines))

    def test_one_stale_doc_fails(self):
        when, hooks = self._fresh_hooks()
        hooks["gdoc_lessons_modified"] = dt.datetime(2026, 11, 20, 5, 0, tzinfo=ET)
        result = df.check_all(now=when, hooks=hooks)
        self.assertTrue(result["stale"])
        lessons = next(row for row in result["rows"] if row["key"] == "gdoc-lessons")
        self.assertEqual(lessons["status"], "STALE")
        self.assertEqual(result["pass_count"], 7)
        self.assertIn("STALE gdoc-lessons", df.format_report(result))

    def test_missing_token_is_error_and_nonzero(self):
        when = dt.datetime(2026, 11, 20, 21, 15, tzinfo=ET)
        # only mini files provided; remote docs have no tokens and no injected stamps
        stamp = dt.datetime(2026, 11, 20, 20, 55, tzinfo=ET)
        result = df.check_all(now=when, hooks={
            "linear_token": "",
            "google_token": "",
            "codex_snapshot": {"ok": False, "sources": [], "error": "no GOOGLE_SHEETS_ACCESS_TOKEN"},
            "mtimes": {
                "LESSONS.md": stamp,
                "TASK_RULES.md": stamp,
                "AGENTS.md": stamp,
                "LEARNING_LOG.md": stamp,
            },
        })
        self.assertTrue(result["stale"])
        self.assertGreaterEqual(result["error_count"], 7)
        mini = next(row for row in result["rows"] if row["key"] == "mini-files")
        self.assertEqual(mini["status"], "PASS")

    def test_needs_rodney_tab_not_satisfied_by_tasks_row(self):
        when, hooks = self._fresh_hooks()
        hooks["values_by_tab"]["Needs Rodney"] = [["old note"], ["2026-11-19 09:00 ET"]]
        result = df.check_all(now=when, hooks=hooks)
        needs = next(row for row in result["rows"] if row["key"] == "needs-rodney")
        self.assertEqual(needs["status"], "STALE")
        tasks = next(row for row in result["rows"] if row["key"] == "task-board")
        self.assertEqual(tasks["status"], "PASS")

    def test_alert_called_when_stale(self):
        when, hooks = self._fresh_hooks()
        hooks["gdoc_lessons_modified"] = dt.datetime(2026, 11, 20, 13, 0, tzinfo=ET)
        result = df.check_all(now=when, hooks=hooks)
        called = {}

        def alert_fn(queue, kind, reason, dry_run=False, now=None):
            called["kind"] = kind
            called["reason"] = reason
            called["dry_run"] = dry_run
            return {"wrote": True, "imsg": "overnight-quiet", "kind": kind}

        with tempfile.TemporaryDirectory() as td:
            out = df.maybe_alert(Path(td), result, alert_fn=alert_fn)
        self.assertEqual(called["kind"], "DOCS-STALE")
        self.assertIn("gdoc-lessons=STALE", called["reason"])
        self.assertEqual(out["imsg"], "overnight-quiet")

    def test_no_alert_when_all_pass(self):
        when, hooks = self._fresh_hooks()
        result = df.check_all(now=when, hooks=hooks)
        self.assertIsNone(df.maybe_alert(Path("/tmp"), result, alert_fn=lambda *a, **k: {"wrote": True}))

    def test_proof_rows_include_each_doc(self):
        when, hooks = self._fresh_hooks()
        result = df.check_all(now=when, hooks=hooks)
        rows = df.proof_rows(result)
        self.assertEqual(rows[0][0], "checkpoint")
        self.assertEqual(len(rows), 9)
        keys = [row[2] for row in rows[1:]]
        self.assertIn("needs-rodney", keys)
        self.assertIn("mini-files", keys)




class SourcesAndDemoTests(unittest.TestCase):
    def _fresh_hooks(self, when=None):
        when = when or dt.datetime(2026, 11, 20, 21, 15, tzinfo=ET)
        stamp = dt.datetime(2026, 11, 20, 20, 55, tzinfo=ET)
        values = {"Tasks": [["2026-11-20 20:55 ET"]], "Open Items": [["2026-11-20 20:55 ET"]],
                  "Needs Rodney": [["2026-11-20 20:55 ET"]], "Log": [["2026-11-20 20:55 ET"]],
                  "Jobs": [["old"]], "Metrics": [["Last EOD check", "2026-11-20 20:55 ET"]]}
        mtimes = {
            "LESSONS.md": stamp,
            "TASK_RULES.md": stamp,
            "AGENTS.md": stamp,
            "LEARNING_LOG.md": stamp,
        }
        return when, {
            "linear_updated_at": stamp,
            "gdoc_delegation_modified": stamp,
            "gdoc_learning_modified": stamp,
            "gdoc_lessons_modified": stamp,
            "values_by_tab": values,
            "mtimes": mtimes,
        }

    def test_checkpoint_override_marks_fresh_docs_stale(self):
        when, hooks = self._fresh_hooks()
        later = dt.datetime(2026, 11, 20, 21, 30, tzinfo=ET)
        result = df.check_all(now=when, hooks=hooks, checkpoint=later)
        self.assertTrue(result["stale"])
        self.assertEqual(result["checkpoint"], "2026-11-20 21:30 ET")
        self.assertEqual(result["stale_count"], 8)
        self.assertEqual(result["pass_count"], 0)
        self.assertIn("STALE gdoc-delegation", df.format_report(result))
        self.assertNotIn("linear-delegation", df.format_report(result))

    def test_stale_demo_flags_one_doc_only(self):
        when, hooks = self._fresh_hooks()
        result = df.check_all(now=when, hooks=hooks, stale_demo="gdoc-learning")
        self.assertTrue(result["stale"])
        learning = next(row for row in result["rows"] if row["key"] == "gdoc-learning")
        self.assertEqual(learning["status"], "STALE")
        self.assertEqual(result["stale_count"], 1)
        self.assertEqual(result["pass_count"], 7)
        self.assertEqual(result["error_count"], 0)
        self.assertIn("stale-demo: gdoc-learning", df.format_report(result))

    def test_stale_demo_does_not_convert_inaccessible_source_to_stale(self):
        when = dt.datetime(2026, 11, 20, 21, 15, tzinfo=ET)
        stamp = dt.datetime(2026, 11, 20, 20, 55, tzinfo=ET)
        result = df.check_all(now=when, hooks={
            "linear_token": "",
            "google_token": "",
            "codex_snapshot": {"ok": False, "sources": [], "error": "no GOOGLE_SHEETS_ACCESS_TOKEN"},
            "mtimes": {
                "LESSONS.md": stamp,
                "TASK_RULES.md": stamp,
                "AGENTS.md": stamp,
                "LEARNING_LOG.md": stamp,
            },
        }, stale_demo="gdoc-learning")
        learning = next(row for row in result["rows"] if row["key"] == "gdoc-learning")
        self.assertEqual(learning["status"], "ERROR")
        self.assertIn("source inaccessible", learning["detail"])
        mini = next(row for row in result["rows"] if row["key"] == "mini-files")
        self.assertEqual(mini["status"], "PASS")

    def test_sources_tsv_is_used_when_present(self):
        when, hooks = self._fresh_hooks()
        with tempfile.TemporaryDirectory() as td:
            docs = Path(td) / "docs"
            docs.mkdir()
            (docs / "SOURCES.tsv").write_text(
                "key\tkind\tid\tlink\ttabs\n"
                "linear-delegation\tlinear\tb30d454c-9136-4780-abc9-6a78035e06ad\thttps://linear.example\t\n"
                "gdoc-delegation\tgdoc\t1yxuLQ2PEwWeemjCWtzzm_KBWODYcSucexARPJgaTfNg\thttps://docs.google.com/document/d/EXAMPLE_DOC_ID_02/edit\t\n"
                "mini-files\tfiles\t\tfile:///tmp\t\n",
                encoding="utf-8",
            )
            result = df.check_all(Path(td), now=when, hooks=hooks)
            keys = [row["key"] for row in result["rows"]]
            self.assertEqual(keys[:2], ["gdoc-delegation", "mini-files"])
            self.assertIn("google-sync", keys)
            self.assertNotIn("linear-delegation", keys)
            self.assertTrue(str(Path(td) / "docs" / "SOURCES.tsv") in result["sources"])
            self.assertFalse(result["stale"])
            self.assertGreaterEqual(result["pass_count"], 2)

    def test_empty_sources_tsv_is_error_not_pass(self):
        when, hooks = self._fresh_hooks()
        with tempfile.TemporaryDirectory() as td:
            docs = Path(td) / "docs"
            docs.mkdir()
            (docs / "SOURCES.tsv").write_text("key\tkind\tid\n", encoding="utf-8")
            result = df.check_all(Path(td), now=when, hooks=hooks)
            self.assertTrue(result["stale"])
            self.assertEqual(result["error_count"], 1)
            self.assertEqual(result["pass_count"], 0)
            self.assertEqual(result["rows"][0]["status"], "ERROR")
            self.assertIn("source list failed", result["rows"][0]["detail"])

    def test_parse_checkpoint_arg(self):
        stamp = df.parse_checkpoint_arg("2026-11-20 21:30 ET")
        self.assertEqual(stamp, dt.datetime(2026, 11, 20, 21, 30, tzinfo=ET))



class TokenFileTests(unittest.TestCase):
    def test_linear_key_file(self):
        with tempfile.TemporaryDirectory() as td:
            key = Path(td) / ".linear-api-key"
            key.write_text("lin_test_key\n", encoding="utf-8")
            old = {k: os.environ.pop(k) for k in ("LINEAR_API_KEY", "LINEAR_KEY") if k in os.environ}
            try:
                self.assertEqual(df.linear_token(Path(td)), "lin_test_key")
            finally:
                os.environ.update(old)

    def test_google_token_file(self):
        with tempfile.TemporaryDirectory() as td:
            key = Path(td) / ".google-sheets-token"
            key.write_text("ya29.test_token\n", encoding="utf-8")
            names = (
                "GOOGLE_SHEETS_ACCESS_TOKEN",
                "GOOGLE_DRIVE_ACCESS_TOKEN",
                "GOOGLE_ACCESS_TOKEN",
                "GOOGLE_SHEETS_TOKEN_FILE",
            )
            old = {k: os.environ.pop(k) for k in names if k in os.environ}
            try:
                self.assertEqual(df.google_token(Path(td)), "ya29.test_token")
            finally:
                os.environ.update(old)

    def test_google_mint_helper(self):
        with tempfile.TemporaryDirectory() as td:
            tools = Path(td) / "tools"
            tools.mkdir()
            helper = tools / "google_access_token.sh"
            helper.write_text("#!/bin/sh\nprintf '%s\n' minted-google-token\n", encoding="utf-8")
            helper.chmod(0o700)
            names = (
                "GOOGLE_SHEETS_ACCESS_TOKEN",
                "GOOGLE_DRIVE_ACCESS_TOKEN",
                "GOOGLE_ACCESS_TOKEN",
                "GOOGLE_SHEETS_TOKEN_FILE",
            )
            old = {k: os.environ.pop(k) for k in names if k in os.environ}
            try:
                self.assertEqual(df.google_token(Path(td)), "minted-google-token")
            finally:
                os.environ.update(old)




class CodexPluginTests(unittest.TestCase):
    def _fresh_snapshot(self):
        stamp = "2026-11-20 20:55 ET"
        return {
            "ok": True,
            "model": "gpt-4.1-mini",
            "sources": [
                {"key": "gdoc-delegation", "modified_time": stamp},
                {"key": "gdoc-learning", "modified_time": stamp},
                {"key": "gdoc-lessons", "modified_time": stamp},
                {"key": "task-board", "tabs": [
                    {"name": "Tasks", "latest": stamp},
                    {"name": "Open Items", "latest": stamp},
                ]},
                {"key": "needs-rodney", "tabs": [{"name": "Needs Rodney", "latest": stamp}]},
                {"key": "distribution-log", "tabs": [{"name": "Log", "latest": stamp}]},
                {"key": "jobs-sheet", "tabs": [
                    {"name": "Jobs", "latest": stamp},
                    {"name": "Metrics", "latest": stamp},
                ]},
            ],
        }

    def _mini_hooks(self, when=None):
        when = when or dt.datetime(2026, 11, 20, 21, 15, tzinfo=ET)
        stamp = dt.datetime(2026, 11, 20, 20, 55, tzinfo=ET)
        return when, {
            "mtimes": {
                "LESSONS.md": stamp,
                "TASK_RULES.md": stamp,
                "AGENTS.md": stamp,
                "LEARNING_LOG.md": stamp,
            },
            "google_token": "",
            "linear_token": "",
        }

    def test_codex_snapshot_all_eight_pass(self):
        when, hooks = self._mini_hooks()
        hooks["codex_snapshot"] = self._fresh_snapshot()
        result = df.check_all(now=when, hooks=hooks)
        self.assertFalse(result["stale"])
        self.assertEqual(result["pass_count"], 8)
        self.assertEqual(result["error_count"], 0)
        self.assertIn("PASS all 8 living docs", df.format_report(result))
        self.assertEqual(result["google_auth"], "codex-plugin")

    def test_codex_runner_called_once_and_cached(self):
        when, hooks = self._mini_hooks()
        calls = {"n": 0}

        def runner(prompt, model="gpt-4.1-mini"):
            calls["n"] += 1
            self.assertIn("google-drive", prompt.lower())
            self.assertIn("Do not use Linear", prompt)
            return self._fresh_snapshot()

        hooks["codex_runner"] = runner
        result = df.check_all(now=when, hooks=hooks)
        self.assertEqual(calls["n"], 1)
        self.assertEqual(result["pass_count"], 8)

    def test_codex_error_is_fail_closed(self):
        when, hooks = self._mini_hooks()
        hooks["codex_runner"] = lambda prompt, model="gpt-4.1-mini": (_ for _ in ()).throw(RuntimeError("boom"))
        result = df.check_all(now=when, hooks=hooks)
        self.assertTrue(result["stale"])
        self.assertEqual(result["pass_count"], 1)
        self.assertEqual(result["error_count"], 7)
        mini = next(row for row in result["rows"] if row["key"] == "mini-files")
        self.assertEqual(mini["status"], "PASS")
        gdoc = next(row for row in result["rows"] if row["key"] == "gdoc-delegation")
        self.assertEqual(gdoc["status"], "ERROR")
        self.assertNotEqual(gdoc["status"], "PASS")

    def test_codex_missing_source_is_error_not_pass(self):
        when, hooks = self._mini_hooks()
        snap = self._fresh_snapshot()
        snap["sources"] = [row for row in snap["sources"] if row["key"] != "jobs-sheet"]
        hooks["codex_snapshot"] = snap
        result = df.check_all(now=when, hooks=hooks)
        jobs = next(row for row in result["rows"] if row["key"] == "jobs-sheet")
        self.assertEqual(jobs["status"], "ERROR")
        self.assertIn("no data", jobs["detail"])
        self.assertEqual(result["pass_count"], 7)

    def test_stale_demo_on_google_source_after_plugin_pass(self):
        when, hooks = self._mini_hooks()
        hooks["codex_snapshot"] = self._fresh_snapshot()
        result = df.check_all(now=when, hooks=hooks, stale_demo="gdoc-learning")
        learning = next(row for row in result["rows"] if row["key"] == "gdoc-learning")
        self.assertEqual(learning["status"], "STALE")
        self.assertEqual(result["stale_count"], 1)
        self.assertEqual(result["pass_count"], 7)
        self.assertEqual(result["error_count"], 0)

    def test_injected_hooks_do_not_call_codex(self):
        when = dt.datetime(2026, 11, 20, 21, 15, tzinfo=ET)
        stamp = dt.datetime(2026, 11, 20, 20, 55, tzinfo=ET)
        calls = {"n": 0}

        def runner(prompt, model="gpt-4.1-mini"):
            calls["n"] += 1
            raise AssertionError("should not be called")

        hooks = {
            "linear_updated_at": stamp,
            "gdoc_delegation_modified": stamp,
            "gdoc_learning_modified": stamp,
            "gdoc_lessons_modified": stamp,
            "values_by_tab": {
                "Tasks": [["2026-11-20 20:55 ET"]],
                "Open Items": [["2026-11-20 20:55 ET"]],
                "Needs Rodney": [["2026-11-20 20:55 ET"]],
                "Log": [["2026-11-20 20:55 ET"]],
                "Jobs": [["2026-11-20 20:55 ET"]],
                "Metrics": [["2026-11-20 20:55 ET"]],
            },
            "mtimes": {
                "LESSONS.md": stamp,
                "TASK_RULES.md": stamp,
                "AGENTS.md": stamp,
                "LEARNING_LOG.md": stamp,
            },
            "codex_runner": runner,
        }
        result = df.check_all(now=when, hooks=hooks)
        self.assertEqual(calls["n"], 0)
        self.assertEqual(result["pass_count"], 8)



if __name__ == "__main__":
    unittest.main()
