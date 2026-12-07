#!/usr/bin/env python3
"""Hybrid Claude routing: default Sonnet, explicit hard -> Opus, failed VERIFY
retry -> Opus, and a row is written to claude/model_log.jsonl.
"""
from __future__ import annotations

import json
from pathlib import Path

from _rt import Base, run
import claude_difficulty as cd
import claude_model_split as split


class ClaudeDifficultyRouting(Base):
    def _task(self, name="T-route", body="Write a short ops note about disk space.\n"):
        folder = self.queue / "ready" / name
        folder.mkdir(parents=True)
        (folder / "TASK.md").write_text(body)
        (folder / "LANE").write_text("claude\n")
        return folder

    def test_default_is_sonnet(self):
        folder = self._task()
        rec = cd.score_task(folder)
        self.assertEqual(rec["model"], "sonnet")
        self.assertLess(rec["score"], rec["threshold"])
        self.assertFalse(rec["explicit"])

    def test_explicit_difficulty_hard_is_opus(self):
        folder = self._task()
        (folder / "DIFFICULTY").write_text("hard\n")
        rec = cd.score_task(folder)
        self.assertEqual(rec["model"], "opus")
        self.assertTrue(rec["explicit"])
        self.assertTrue(any("DIFFICULTY" in r for r in rec["reasons"]))

    def test_explicit_model_opus_in_task_md_is_opus(self):
        folder = self._task(body="MODEL=opus\nRefactor the API.\n")
        rec = cd.score_task(folder)
        self.assertEqual(rec["model"], "opus")
        self.assertTrue(rec["explicit"])

    def test_failed_verify_retry_is_opus(self):
        folder = self._task(body="Add a unit test for the parser.\n")
        (folder / "VERIFY_OUT.md").write_text("FAIL\n")
        (folder / "claude-difficulty.json").write_text(
            json.dumps({"model": "sonnet", "score": 0}) + "\n"
        )
        rec = cd.score_task(folder)
        self.assertEqual(rec["model"], "opus")
        self.assertGreaterEqual(rec["score"], rec["threshold"])
        self.assertTrue(any("VERIFY" in r for r in rec["reasons"]))

    def test_architecture_and_cross_repo_cross_threshold(self):
        folder = self._task(
            body=(
                "This is an architecture / design decision across two repositories.\n"
                "Cross-repo change with a large refactor of 1000+ lines.\n"
            )
        )
        rec = cd.score_task(folder)
        self.assertGreaterEqual(rec["score"], rec["threshold"])
        self.assertEqual(rec["model"], "opus")

    def test_log_written_and_split_counts(self):
        easy = self._task("T-easy", "Summarize yesterday's log.\n")
        hard = self._task("T-hard", "DIFFICULTY=hard\nDesign the new architecture.\n")
        rec1 = cd.decide_and_log(easy, self.queue, log=True)
        rec2 = cd.decide_and_log(hard, self.queue, log=True)
        self.assertEqual(rec1["model"], "sonnet")
        self.assertEqual(rec2["model"], "opus")
        path = cd.log_path(self.queue)
        self.assertTrue(path.is_file())
        rows = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["model"] for r in rows}, {"sonnet", "opus"})
        # Attach a list cost to the sonnet row via finalize, then summarize.
        (easy / "claude.log").write_text(json.dumps({"total_cost_usd": 0.25, "modelUsage": {"sonnet": {}}}))
        (easy / "claude-difficulty.json").write_text(json.dumps(rec1))
        cd.finalize_cost(self.queue, easy)
        summary = split.summarize(self.queue)
        self.assertEqual(summary["counts"].get("sonnet"), 1)
        self.assertEqual(summary["counts"].get("opus"), 1)
        self.assertAlmostEqual(summary["costs_usd"].get("sonnet", 0), 0.25)
        text = split.render(summary)
        self.assertIn("sonnet:", text)
        self.assertIn("opus:", text)

    def test_threshold_is_documented_five(self):
        self.assertEqual(cd.THRESHOLD, 5)
        doc = Path(cd.__file__).read_text()
        self.assertIn("THRESHOLD, which is 5", doc)
        self.assertIn("prior Sonnet attempt failed VERIFY", doc)


if __name__ == "__main__":
    run()
