#!/usr/bin/env python3
"""Tests for finished-task artifact pruning and the 10 GiB floor shortcut."""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import disk_cleanup  # noqa: E402


class DiskCleanupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.queue = self.home / "agent-queue"
        self.queue.mkdir()
        (self.queue / "headless").mkdir()
        os.environ["DISK_CLEANUP_HOME"] = str(self.home)
        os.environ["AGENT_QUEUE"] = str(self.queue)
        disk_cleanup.HOME = self.home
        disk_cleanup.QUEUE = self.queue
        disk_cleanup.LOG = self.queue / "tools" / "disk-cleanup.log"
        disk_cleanup.LOG.parent.mkdir(exist_ok=True)
        disk_cleanup.DRY_RUN_LOG = self.queue / "tools" / "disk-cleanup.dry-run.log"

    def _task(self, name: str, status: str = "SUCCESS", result_age: int = 3 * 3600) -> Path:
        task = self.home / name
        task.mkdir()
        result = task / "RESULT.md"
        result.write_text(f"STATUS: {status}\n")
        past = time.time() - result_age
        os.utime(result, (past, past))
        (task / "evidence").mkdir()
        (task / "evidence" / "keep.txt").write_text("keep")
        return task

    def _dir_with_file(self, path: Path, size: int = 2048) -> None:
        path.mkdir(parents=True)
        (path / "blob.bin").write_bytes(b"x" * size)

    def test_prunes_hf_and_env_immediately_in_finished_task(self):
        task = self._task("T-1150-safedose-vision-tune-local", result_age=60)
        self._dir_with_file(task / "work" / "hf", 4096)
        self._dir_with_file(task / "work" / "env", 4096)
        (task / "RESULT.md").write_text("STATUS: SUCCESS\nkeep this\n")
        # work/hf is nested raw even if RESULT is fresh
        targets = disk_cleanup.collect_task_targets(set(), time.time())
        names = {path.name for path, _ in targets}
        self.assertIn("hf", names)
        self.assertIn("env", names)
        # evidence stays
        self.assertNotIn("evidence", names)

    def test_keeps_fresh_run_dir_unless_below_floor(self):
        task = self._task("T-2139-firmware", result_age=60)
        self._dir_with_file(task / "run.abc123", 4096)
        with mock.patch.object(disk_cleanup, "below_proactive", return_value=False):
            targets = disk_cleanup.collect_task_targets(set(), time.time())
        names = {path.name for path, _ in targets}
        self.assertNotIn("run.abc123", names)
        with mock.patch.object(disk_cleanup, "below_proactive", return_value=True):
            targets = disk_cleanup.collect_task_targets(set(), time.time())
        names = {path.name for path, _ in targets}
        self.assertIn("run.abc123", names)

    def test_skips_live_and_unfinished_and_evidence(self):
        live = self._task("T-9999-live")
        self._dir_with_file(live / "node_modules", 4096)
        open_task = self.home / "T-1000-open"
        open_task.mkdir()
        (open_task / "TASK.md").write_text("still running")
        self._dir_with_file(open_task / "node_modules", 4096)
        finished = self._task("T-1155-done")
        self._dir_with_file(finished / "node_modules", 4096)
        targets = disk_cleanup.collect_task_targets({"T-9999"}, time.time())
        paths = [str(path) for path, _ in targets]
        self.assertTrue(any("T-1155-done" in path and "node_modules" in path for path in paths))
        self.assertFalse(any("T-9999-live" in path for path in paths))
        self.assertFalse(any("T-1000-open" in path for path in paths))

    def test_skips_repo_with_uncommitted_work(self):
        task = self._task("T-1200-dirty")
        repo = task / "clone"
        repo.mkdir()
        (repo / "node_modules").mkdir()
        (repo / "node_modules" / "x").write_text("x" * 2048)
        # Pretend this clone itself is uncommitted
        with mock.patch.object(disk_cleanup, "has_uncommitted_git", return_value=True):
            targets = disk_cleanup.collect_task_targets(set(), time.time())
        self.assertEqual(targets, [])

    def test_cache_targets_include_brew_and_hf(self):
        npm = self.home / ".npm"
        brew = self.home / "Library" / "Caches" / "Homebrew"
        hf = self.home / ".cache" / "huggingface"
        for path in (npm, brew, hf):
            self._dir_with_file(path, 4096)
        caches = disk_cleanup.collect_cache_targets(set())
        kinds = {kind for _, _, kind in caches}
        self.assertIn("npm-cache", kinds)
        self.assertIn("brew-cache", kinds)
        self.assertIn("hf-cache", kinds)
        # live tasks skip package caches unless free space is already under the
        # 15 GiB proactive threshold.
        with mock.patch.object(disk_cleanup, "below_proactive", return_value=False):
            live_caches = disk_cleanup.collect_cache_targets({"T-1"})
        live_kinds = {kind for _, _, kind in live_caches}
        self.assertNotIn("npm-cache", live_kinds)


    def _age(self, path: Path, age: int = 3 * 3600) -> None:
        past = time.time() - age
        os.utime(path, (past, past))
        if path.is_dir():
            for child in path.rglob("*"):
                try:
                    os.utime(child, (past, past))
                except OSError:
                    pass

    def test_is_home_job_dir_patterns(self):
        self.assertTrue(disk_cleanup.is_home_job_dir("pr-refresh-1120b"))
        self.assertTrue(disk_cleanup.is_home_job_dir("jobs-apply-r14-1118"))
        self.assertTrue(disk_cleanup.is_home_job_dir("T-1150-safedose-vision-tune-local"))
        self.assertFalse(disk_cleanup.is_home_job_dir("Documents"))
        self.assertFalse(disk_cleanup.is_home_job_dir("agent-queue"))
        self.assertFalse(disk_cleanup.is_home_job_dir("Library"))

    def test_prunes_node_modules_in_finished_pr_refresh(self):
        """The 7:17 PM gap: ~/pr-refresh-1120b is a finished routine folder, not T-*."""
        folder = self._task("pr-refresh-1120b", result_age=3 * 3600)
        self._dir_with_file(folder / "work" / "repo" / "node_modules", 4096)
        self._dir_with_file(folder / "work" / "repo" / ".next", 4096)
        self._dir_with_file(folder / "work" / "npm-cache", 4096)
        (folder / "work" / "repo" / "src").mkdir(parents=True, exist_ok=True)
        (folder / "work" / "repo" / "src" / "index.ts").write_text("keep source")
        self._age(folder, 3 * 3600)
        targets = disk_cleanup.collect_task_targets(set(), time.time(), live_paths=set())
        paths = [path for path, _ in targets]
        names = {path.name for path in paths}
        self.assertIn("node_modules", names)
        self.assertIn(".next", names)
        self.assertIn("npm-cache", names)
        self.assertTrue(any(str(path).endswith("work/repo/node_modules") or str(path).endswith("work/repo/node_modules") for path in paths) or any(p.name == "node_modules" for p in paths))
        self.assertFalse(any(p.name == "evidence" or p.name == "src" or p.name == "repo" for p in paths))
        # Does not delete source
        self.assertTrue((folder / "work" / "repo" / "src" / "index.ts").is_file())

    def test_skips_pr_refresh_modified_in_last_hour(self):
        folder = self._task("pr-refresh-1120a", result_age=60)
        self._dir_with_file(folder / "work" / "node_modules", 4096)
        # RESULT and folder are recent (60s)
        targets = disk_cleanup.collect_task_targets(set(), time.time(), live_paths=set())
        self.assertFalse(any("pr-refresh-1120a" in str(path) for path, _ in targets))

    def test_skips_pr_refresh_used_by_live_pid(self):
        folder = self._task("pr-refresh-1119", result_age=3 * 3600)
        self._dir_with_file(folder / "work" / "node_modules", 4096)
        self._age(folder, 3 * 3600)
        targets = disk_cleanup.collect_task_targets(set(), time.time(), live_paths={folder / "work"})
        self.assertFalse(any("pr-refresh-1119" in str(path) for path, _ in targets))

    def test_home_job_does_not_prune_model_checkpoints(self):
        folder = self._task("code-safedose-red-prs-1118", result_age=3 * 3600)
        self._dir_with_file(folder / "work" / "hf", 4096)
        self._dir_with_file(folder / "work" / "node_modules", 4096)
        self._age(folder, 3 * 3600)
        targets = disk_cleanup.collect_task_targets(set(), time.time(), live_paths=set())
        names = {path.name for path, _ in targets if "code-safedose-red-prs-1118" in str(path)}
        self.assertIn("node_modules", names)
        self.assertNotIn("hf", names)

    def test_prunes_nested_caches_inside_fresh_work_dir(self):
        """node_modules inside work.* must be prunable before the 2h raw-dir wait."""
        task = self._task("T-10347-followup", result_age=60)
        self._dir_with_file(task / "work.fJ9k3i" / "repo" / "node_modules", 4096)
        self._dir_with_file(task / "work.fJ9k3i" / "npm-cache", 4096)
        (task / "RESULT.md").write_text("STATUS: SUCCESS\n")
        with mock.patch.object(disk_cleanup, "below_proactive", return_value=False):
            targets = disk_cleanup.collect_task_targets(set(), time.time())
        names = {path.name for path, _ in targets if "T-10347-followup" in str(path)}
        self.assertIn("node_modules", names)
        self.assertIn("npm-cache", names)
        self.assertNotIn("work.fJ9k3i", names)

    def test_proactive_threshold_is_15_and_stricter_than_floor(self):
        self.assertEqual(disk_cleanup.PROACTIVE_GIB, 15.0)
        self.assertEqual(disk_cleanup.MIN_FREE_GIB, 10.0)
        self.assertGreater(disk_cleanup.PROACTIVE_GIB, disk_cleanup.MIN_FREE_GIB)
        with mock.patch.object(disk_cleanup, "free_gib", return_value=12.0):
            self.assertTrue(disk_cleanup.below_proactive())
            self.assertFalse(disk_cleanup.below_floor())
        with mock.patch.object(disk_cleanup, "free_gib", return_value=16.0):
            self.assertFalse(disk_cleanup.below_proactive())
            self.assertFalse(disk_cleanup.below_floor())

    def test_is_raw_dir_matches_product_checkout_leftovers(self):
        home = self.home
        self.assertTrue(disk_cleanup.is_raw_dir(home / "screenhawk.7Qk1CGrn"))
        self.assertTrue(disk_cleanup.is_raw_dir(home / "vouch.noyYpEGg"))
        self.assertFalse(disk_cleanup.is_raw_dir(home / "evidence"))
        self.assertFalse(disk_cleanup.is_raw_dir(home / "safedose.app"))
        task = self._task("T-11121-screenhawk-docs", result_age=3 * 3600)
        self._dir_with_file(task / "screenhawk.7Qk1CGrn", 4096)
        targets = disk_cleanup.collect_task_targets(set(), time.time())
        names = {path.name for path, _ in targets}
        self.assertIn("screenhawk.7Qk1CGrn", names)



    def test_local_agent_lab_and_profiles_are_protected(self):
        lab = self.home / "local-agent-lab" / "models"
        lab.mkdir(parents=True)
        (lab / "weights.bin").write_bytes(b"x" * 2048)
        profiles = self.queue / "profiles" / "agent-parallel"
        profiles.mkdir(parents=True)
        (profiles / "Cache").mkdir()
        (profiles / "Cache" / "big").write_bytes(b"x" * 2048)
        docs = self.home / "Documents" / "keep"
        docs.mkdir(parents=True)
        (docs / "file.txt").write_text("keep")
        self.assertTrue(disk_cleanup.is_protected(lab))
        self.assertTrue(disk_cleanup.is_protected(self.home / "local-agent-lab"))
        self.assertTrue(disk_cleanup.is_protected(profiles))
        self.assertTrue(disk_cleanup.is_queue_protected(profiles))
        self.assertFalse(disk_cleanup.is_on_auto_clean_whitelist(lab, "queue-scratch"))
        self.assertFalse(disk_cleanup.is_on_auto_clean_whitelist(profiles, "queue-scratch"))
        self.assertFalse(disk_cleanup.is_on_auto_clean_whitelist(docs, "queue-scratch"))

    def test_snapshot_retention_keeps_newest_and_latest(self):
        kg = self.queue / "known-good"
        kg.mkdir()
        paths = []
        base = 1_700_000_000
        for i in range(20):
            snap = kg / f"2026112{i:02d}-000000-label.tgz"
            snap.write_bytes(b"snap" + bytes([i]) * 100)
            os.utime(snap, (base + i * 60, base + i * 60))
            paths.append(snap)
        latest = kg / "LATEST"
        latest.symlink_to(paths[-1].name)
        (kg / "CHANGES.tsv").write_text("keep\n")
        targets = disk_cleanup.collect_snapshot_targets()
        names = {path.name for path, _, _ in targets}
        for path in paths[-15:]:
            self.assertNotIn(path.name, names)
        self.assertEqual(len([p for p in paths if p.name in names]), 5)
        self.assertNotIn("CHANGES.tsv", names)
        self.assertFalse(any(path.name == "LATEST" for path, _, _ in targets))

    def test_scratch_retention_and_uncommitted_git_skip(self):
        scratch = self.queue / "scratch"
        scratch.mkdir()
        old = scratch / "old-run"
        new = scratch / "new-run"
        for folder in (old, new):
            folder.mkdir()
            (folder / "blob.bin").write_bytes(b"x" * 4096)
        past = time.time() - 3 * 24 * 3600
        os.utime(old, (past, past))
        os.utime(old / "blob.bin", (past, past))
        now = time.time()
        targets = disk_cleanup.collect_scratch_targets(now, live_paths=set())
        names = {path.name for path, _, _ in targets}
        self.assertIn("old-run", names)
        self.assertNotIn("new-run", names)
        dirty = scratch / "dirty-old"
        dirty.mkdir()
        (dirty / "blob.bin").write_bytes(b"x" * 4096)
        os.utime(dirty, (past, past))
        with mock.patch.object(disk_cleanup, "has_uncommitted_git", return_value=True):
            targets = disk_cleanup.collect_scratch_targets(now, live_paths=set())
        self.assertFalse(any(path.name == "dirty-old" for path, _, _ in targets))

    def test_events_log_is_never_rotated_or_deleted(self):
        events = self.queue / "events.log"
        events.write_bytes(b"x" * (10 * 1024 * 1024))
        rotatable = self.queue / "tools" / "disk-cleanup.log"
        rotatable.parent.mkdir(exist_ok=True)
        rotatable.write_bytes(b"y" * (10 * 1024 * 1024))
        targets = disk_cleanup.collect_log_rotate_targets()
        paths = [path.name for path, _, _ in targets]
        self.assertNotIn("events.log", paths)
        self.assertIn("disk-cleanup.log", paths)
        self.assertTrue(disk_cleanup.is_queue_protected(events))
        self.assertFalse(disk_cleanup.is_on_auto_clean_whitelist(events, "rotated-log"))



if __name__ == "__main__":
    unittest.main()
