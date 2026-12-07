#!/usr/bin/env python3
"""Tests for tools/pipeline_ahead.py (proactive next-batch hunt)."""
from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import pipeline_ahead as pa  # noqa: E402

ET = dt.timezone(dt.timedelta(hours=-5))


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")


def _ticket(root: Path, name: str, title: str, estimate: int = 30, approved: bool = True) -> Path:
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    _write(folder / "TITLE", title)
    _write(folder / "TASK.md", f"# {title}\nPurpose: test.\n")
    _write(folder / "ESTIMATE_MIN", str(estimate))
    _write(folder / "LANE", "headless")
    _write(folder / "VERIFY.sh", "#!/bin/bash\nset -e\ntest -f RESULT.md\n")
    if approved:
        _write(folder / "APPROVED", "2026-11-20 20:00 ET\n")
    return folder


class ClassifyTests(unittest.TestCase):
    def test_jobs_beats_generic(self):
        self.assertEqual(pa.classify("T-1413-apply-fresh-wave-2008 greenhouse posting"), "jobs")

    def test_product_for_repo_fix(self):
        self.assertEqual(pa.classify("T-2281-topup-safedose regression verify.sh"), "product")

    def test_hunt_ticket_not_tagged_distribution_by_log_mention(self):
        text = (
            "T-2342-pipeline-ahead-jobs\nWorkstream: jobs. "
            "Deduplicate against the Distribution Log. Do not apply."
        )
        self.assertEqual(pa.classify(text), "jobs")
        text2 = (
            "T-2343-pipeline-ahead-product\nWorkstream: product. "
            "Deduplicate against the Distribution Log."
        )
        self.assertEqual(pa.classify(text2), "product")

    def test_revenue_and_distribution(self):

        self.assertEqual(pa.classify("buyer-evidence stripe payment path"), "revenue")
        self.assertEqual(pa.classify("add to distribution log launch kit"), "distribution")


class DepthAndHuntTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.queue = self.root / "queue"
        self.home = self.root / "home"
        for sub in ("ready", "next-queue", "dispatch", "done", "cancelled"):
            (self.queue / sub).mkdir(parents=True)
        self.home.mkdir()
        self.logs = []

        def log(task, event, detail):
            self.logs.append((task, event, detail))

        self.log = log
        # Avoid allocate_task_ids touching the real Mini by stubbing _alloc.
        import overnight_topup as ot
        self._orig_alloc = ot._alloc
        self._n = [9000]

        def fake_alloc(count, queue, home=None):
            ids = list(range(self._n[0], self._n[0] + count))
            self._n[0] += count
            return ids

        ot._alloc = fake_alloc

    def tearDown(self):
        import overnight_topup as ot
        ot._alloc = self._orig_alloc
        self.tmp.cleanup()

    def test_depth_shortfall_and_ok(self):
        _ticket(self.home, "T-1413-apply-fresh-wave-2008", "Apply fresh wave greenhouse", 40)
        _ticket(self.queue / "ready", "T-1500-job-discovery-next", "Job discovery next board", 20)
        d = pa.workstream_depth(self.queue, "jobs", home=self.home, launched=["T-1413-apply-fresh-wave-2008"])
        self.assertEqual(d["inflight_min"], 40)
        self.assertEqual(d["staged_min"], 20)
        self.assertEqual(d["target_min"], 60)  # 1.5 * 40
        self.assertEqual(d["shortfall_min"], 40)
        self.assertFalse(d["ok"])

    def test_after_dispatch_stages_hunt_immediately(self):
        _ticket(self.home, "T-1413-apply-fresh-wave-2008", "Apply fresh wave greenhouse", 40)
        when = dt.datetime(2026, 11, 20, 20, 15, tzinfo=ET)
        result = pa.after_dispatch(
            self.queue,
            ["T-1413-apply-fresh-wave-2008"],
            log=self.log,
            dry_run=False,
            now=when,
            home=self.home,
        )
        self.assertTrue(result["staged"], f"expected a hunt ticket, got {result}")
        hunt_id = result["staged"][0]
        # Ticket lands in next-queue or ready (if promote moved it).
        found = None
        for sub in ("next-queue", "ready"):
            for entry in (self.queue / sub).iterdir():
                if entry.name.startswith(hunt_id):
                    found = entry
        self.assertIsNotNone(found, f"hunt {hunt_id} not in next-queue/ready")
        text = (found / "TASK.md").read_text(encoding="utf-8")
        self.assertIn("Do not apply", text)
        self.assertIn("jobs", text.lower())
        # Second call while hunt is open must not stage another.
        result2 = pa.after_dispatch(
            self.queue,
            ["T-1413-apply-fresh-wave-2008"],
            log=self.log,
            dry_run=False,
            now=when + dt.timedelta(seconds=30),
            home=self.home,
        )
        self.assertEqual(result2["staged"], [])

    def test_after_dispatch_product_stream(self):
        _ticket(self.home, "T-2281-topup-safedose-fix", "SafeDose regression verify.sh", 25)
        when = dt.datetime(2026, 11, 20, 20, 16, tzinfo=ET)
        result = pa.after_dispatch(
            self.queue,
            ["T-2281-topup-safedose-fix"],
            log=self.log,
            dry_run=False,
            now=when,
            home=self.home,
        )
        self.assertTrue(result["staged"])
        self.assertIn("product", result["by_stream"])

    def test_cooldown_skips_after_hunt(self):
        _ticket(self.home, "T-1413-apply-fresh-wave-2008", "Apply fresh wave greenhouse", 40)
        when = dt.datetime(2026, 11, 20, 20, 15, tzinfo=ET)
        first = pa.after_dispatch(
            self.queue, ["T-1413-apply-fresh-wave-2008"], log=self.log,
            dry_run=False, now=when, home=self.home,
        )
        self.assertTrue(first["staged"])
        # Finish the hunt ticket so "already running" does not fire; cooldown should.
        for sub in ("next-queue", "ready"):
            for entry in list((self.queue / sub).iterdir()):
                if entry.is_dir() and "pipeline-ahead-jobs" in entry.name:
                    dest = self.queue / "done" / entry.name
                    dest.parent.mkdir(exist_ok=True)
                    entry.rename(dest)
                    _write(dest / "RESULT.md", "STATUS: SUCCESS\n")
        second = pa.after_dispatch(
            self.queue, ["T-1413-apply-fresh-wave-2008"], log=self.log,
            dry_run=False, now=when + dt.timedelta(minutes=5), home=self.home,
        )
        self.assertEqual(second["staged"], [])
        self.assertTrue(any(e == "pipeline-ahead-cooldown" for _, e, _ in self.logs))

    def test_learning_loop_stages_followon(self):
        import overnight_topup as ot
        called = {}

        def fake_fail(queue, home, when, window_hours=18):
            return [ot._spec(
                slug="retry-once-root-cause-x",
                title="One retry of root cause X",
                purpose="Failed job follow-on",
                outcome="Fixed and verified",
                verify="test -f RESULT.md",
                estimate=20,
                keys=[],
                source="test",
            )]

        def fake_follow(queue, home, when, window_hours=18):
            return [ot._spec(
                slug="retry-once-root-cause-x",
                title="Duplicate same root cause",
                purpose="dup",
                outcome="dup",
                verify="test -f RESULT.md",
                estimate=20,
                keys=[],
                source="test",
            )]

        orig_f, orig_o = ot.fetch_day_failures, ot.fetch_day_followons
        ot.fetch_day_failures = fake_fail
        ot.fetch_day_followons = fake_follow
        try:
            staged = pa.learning_loop(self.queue, self.log, dry_run=False, home=self.home)
        finally:
            ot.fetch_day_failures, ot.fetch_day_followons = orig_f, orig_o
        self.assertEqual(len(staged), 1, "one retry per root-cause slug")


class HuntDedupeTests(unittest.TestCase):
    """PM-489 / PM-994841232299592121512443: per-name recursive search overran 600 s."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.queue = self.root / "queue"
        self.home = self.root / "home"
        self.records = {
            "alpha-co": self.home / "T-1-hunt" / "TASK.md",
            "bravo-co": self.queue / "ready" / "T-2-x" / "evidence" / "next-batch.md",
            "charlie-co": self.queue / "next-queue" / "dropped" / "T-3-x" / "RESULT.md",
            "delta-co": self.queue / "archive" / "old" / "claimed" / "T-4-x" / "leads.tsv",
            "echo-co": self.queue / "demand" / "actions.jsonl",
            "foxtrot-co": self.home / "T-5-x" / "attempt-1" / "run" / "evidence" / "found.tsv",
            "golf-co": self.queue / "distribution-log.tsv",
        }
        for term, path in self.records.items():
            _write(path, f"prior record: {term.upper()}")
        _write(self.queue / "ready" / "T-2-x" / "repo" / "README.md", "worktree-only-co")

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, terms, *extra):
        _write(self.root / "names.txt", "\n".join(terms))
        out = self.root / "out" / "dedupe.tsv"
        code = pa.main(["dedupe", "--queue", str(self.queue), "--home", str(self.home),
                        "--terms-file", str(self.root / "names.txt"), "--out", str(out), *extra])
        rows = [line.split("\t") for line in out.read_text().splitlines()[1:]]
        return code, {r[0]: r[1] for r in rows}

    def test_finds_every_record_location_and_skips_worktrees(self):
        code, status = self._run([*self.records, "worktree-only-co", "fresh-co"])
        self.assertEqual(code, 0)
        self.assertEqual({t for t, v in status.items() if v == "seen"}, set(self.records))
        self.assertEqual(status["worktree-only-co"], "new")
        self.assertEqual(status["fresh-co"], "new")

    def test_each_record_is_read_once_however_many_names(self):
        opened = []

        def counting(path, *args, **kwargs):
            opened.append(str(path))
            return open(path, *args, **kwargs)

        pa.open = counting
        try:
            res = pa.hunt_dedupe([f"name-{i:03d}" for i in range(200)], self.queue, self.home)
        finally:
            del pa.open
        self.assertTrue(res["complete"])
        self.assertEqual(sorted(opened), sorted(str(p) for p in self.records.values()))

    def test_time_budget_never_reports_new(self):
        code, status = self._run(["alpha-co", "fresh-co"], "--max-seconds", "0")
        self.assertEqual(code, 3)
        self.assertNotIn("new", status.values())

    def test_missed_control_never_reports_new(self):
        code, status = self._run(["fresh-co"], "--control", "not-in-any-record")
        self.assertEqual(code, 4)
        self.assertEqual(status["fresh-co"], "unknown")

    def test_empty_corpus_is_unusable(self):
        empty = self.root / "empty"
        empty.mkdir()
        res = pa.hunt_dedupe(["fresh-co"], empty, empty)
        self.assertFalse(res["complete"])

    def test_excluded_folder_does_not_match_itself(self):
        code, status = self._run(["alpha-co"], "--exclude", str(self.home / "T-1-hunt"))
        self.assertEqual((code, status["alpha-co"]), (0, "new"))

    def test_hunt_brief_routes_to_shared_dedupe(self):
        for stream in pa.STREAMS:
            brief = json.dumps(pa._discovery_spec(stream, []), default=str)
            self.assertIn("pipeline_ahead.py dedupe --terms-file", brief)
            self.assertIn("Do not grep -r", brief)
            self.assertNotIn("Deduplicate against TASKS.tsv", brief)


if __name__ == "__main__":
    unittest.main()


class GeminiRoutingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.queue = Path(self.tmp.name) / "queue"
        self.queue.mkdir()
        _write(self.queue / "CAPABILITIES.tsv",
               "agent\ttask_type\tsuccesses\tfailures\tlast_result\n"
               "Gemini\tresearch\t2\t0\tverified\n"
               "Gemini\treview\t1\t0\tverified\n"
               "Gemini\tanalysis\t2\t0\tverified\n"
               "Gemini\ttest-writing\t2\t0\tverified\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_analysis_and_test_writing_go_to_gemini_when_clear(self):
        self.assertEqual(pa.choose_lane(self.queue, "analysis"), ("gemini", ""))
        self.assertEqual(pa.choose_lane(self.queue, "test-writing"), ("gemini", ""))
        self.assertEqual(pa.choose_lane(self.queue, "research"), ("gemini", ""))

    def test_code_stays_on_default_lane(self):
        self.assertEqual(pa.choose_lane(self.queue, "code"), ("headless", "gpt-6.2-sol"))
        self.assertEqual(pa.choose_lane(self.queue, "submit"), ("headless", "gpt-6.2-sol"))

    def test_failover_to_headless_terra_when_quota_blocked(self):
        _write(self.queue / "GEMINI_QUOTA.txt",
               "RESET_ET=2026-11-21 02:07:56\n"
               "WRITTEN=2026-11-20 21:07:56 ET\n"
               "REASON=test\nSOURCE=test\n")
        now = dt.datetime(2026, 11, 20, 21, 20, tzinfo=ET)
        # choose_lane reads is_blocked with current time; write a reset still in the future
        # relative to the real clock. The file above is 2026-11-21 02:07, which is in the
        # future as of this trial date; if this test is run after that instant, skip.
        import gemini_quota as gq
        blocked, _, _ = gq.is_blocked(self.queue)
        if not blocked:
            # Keep the reset 5 hours ahead of now so the test is time-stable.
            reset = dt.datetime.now(tz=ET) + dt.timedelta(hours=5)
            _write(self.queue / "GEMINI_QUOTA.txt",
                   f"RESET_ET={reset.strftime('%Y-%m-%d %H:%M:%S')}\n"
                   "WRITTEN=test\nREASON=test\nSOURCE=test\n")
        lane, model = pa.choose_lane(self.queue, "analysis")
        self.assertEqual(lane, "headless")
        self.assertEqual(model, "gpt-6.1-terra")

    def test_apply_gemini_lane_sets_discovery_spec(self):
        spec = {"category": "analysis", "lane": "headless", "model": "gpt-6.2-sol"}
        # Ensure quota is clear for this queue.
        flag = self.queue / "GEMINI_QUOTA.txt"
        if flag.exists():
            flag.unlink()
        pa.apply_gemini_lane(self.queue, spec)
        self.assertEqual(spec["lane"], "gemini")

