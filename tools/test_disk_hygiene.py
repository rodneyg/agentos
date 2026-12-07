#!/usr/bin/env python3
"""Tests for tools/disk_hygiene.py (Rodney t1394u, PM-005 disk-floor-hover recurrence).

Every test runs in a temp HOME / queue / TMPDIR. Nothing touches the live Mini."""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / "disk_hygiene.py"
AQ = Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))


def load(home: Path, queue: Path, tmpdir: Path):
    os.environ["DISK_CLEANUP_HOME"] = str(home)
    os.environ["AGENT_QUEUE"] = str(queue)
    os.environ["DISK_HYGIENE_TMPDIR"] = str(tmpdir)
    spec = importlib.util.spec_from_file_location(f"dh_{time.time_ns()}", SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.live_task_ids = lambda: set()
    return mod


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t"})


def mkfile(p: Path, size: int = 4096, age: float = 0.0) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * size)
    if age:
        t = time.time() - age
        os.utime(p, (t, t))
    return p


def age_tree(p: Path, seconds: float) -> None:
    t = time.time() - seconds
    for root, dirs, files in os.walk(p):
        for n in dirs + files:
            try:
                os.utime(os.path.join(root, n), (t, t), follow_symlinks=False)
            except OSError:
                pass
    os.utime(p, (t, t))


class Base(unittest.TestCase):
    ENV_KEYS = ("DISK_CLEANUP_HOME", "AGENT_QUEUE", "DISK_HYGIENE_TMPDIR")

    def setUp(self):
        self._env = {k: os.environ.get(k) for k in self.ENV_KEYS}
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.home = root / "home"
        self.queue = self.home / "agent-queue"
        self.tmpdir = root / "T"
        for d in (self.home, self.queue / "state", self.queue / "dispatch", self.tmpdir):
            d.mkdir(parents=True, exist_ok=True)
        self.m = load(self.home, self.queue, self.tmpdir)
        self.no_open = self.m.OpenSet(paths=["/nonexistent/x"])

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def job(self, name: str, finished: str | None = "verified", age: float = 5 * 3600) -> Path:
        j = self.home / name
        j.mkdir(parents=True, exist_ok=True)
        (j / "TASK.md").write_text("task\n")
        if finished == "verified":
            (j / "VERIFIED.md").write_text("VERDICT: PASS\n")
        elif finished == "cloud":
            (j / "RESULT.cloud.md").write_text("STATUS: SUCCESS\n")
        elif finished == "result":
            (j / "RESULT.md").write_text("STATUS: FAILED\n")
        return j

    def pushed_repo(self, where: Path, unpushed: bool = False, dirty: bool = False) -> Path:
        bare = Path(self.tmp.name) / f"bare-{time.time_ns()}.git"
        git("init", "--bare", "-q", str(bare), cwd=self.tmp.name)
        where.parent.mkdir(parents=True, exist_ok=True)
        git("clone", "-q", str(bare), str(where), cwd=self.tmp.name)
        (where / "a.txt").write_text("a\n")
        git("add", "a.txt", cwd=where)
        git("commit", "-q", "-m", "a", cwd=where)
        git("push", "-q", "origin", "HEAD", cwd=where)
        if unpushed:
            (where / "b.txt").write_text("b\n")
            git("add", "b.txt", cwd=where)
            git("commit", "-q", "-m", "b", cwd=where)
        if dirty:
            (where / "a.txt").write_text("changed\n")
        return where


class FinishedDetection(Base):
    def test_cloud_and_verified_and_result_count_as_finished(self):
        for kind in ("verified", "cloud", "result"):
            self.assertIsNotNone(self.m.finish_time(self.job(f"T-1{len(kind)}-{kind}", kind)), kind)

    def test_outcomes_row_counts_as_finished(self):
        j = self.job("T-77-x", None)
        self.assertIsNone(self.m.finish_time(j, set()))
        self.assertIsNotNone(self.m.finish_time(j, {"T-77"}))

    def test_freeform_result_counts_after_three_idle_days(self):
        j = self.job("pr-refresh-1117", None)
        (j / "RESULT.md").write_text("Refreshed 4 PRs\n")
        self.assertIsNone(self.m.finish_time(j, set()))
        age_tree(j, 4 * 86400)
        self.assertIsNotNone(self.m.finish_time(j, set()))

    def test_running_result_is_not_finished(self):
        j = self.job("T-78-x", None)
        (j / "RESULT.md").write_text("STATUS: RUNNING\n")
        self.assertIsNone(self.m.finish_time(j, set()))


class ReapJob(Base):
    def test_completion_hook_removes_rebuildable_and_keeps_evidence(self):
        j = self.job("T-100-app")
        (j / "app" / "package.json").parent.mkdir(parents=True)
        (j / "app" / "package.json").write_text("{}")
        mkfile(j / "app" / "node_modules" / "lib" / "x.js", 200_000)
        mkfile(j / "app" / "dist" / "bundle.js", 100_000)
        mkfile(j / "app" / ".next" / "cache" / "c", 100_000)
        mkfile(j / "evidence" / "node_modules" / "proof.png", 1000)
        out = self.m.reap_job(j, "T-100", opens=self.no_open)
        self.assertFalse((j / "app" / "node_modules").exists())
        self.assertFalse((j / "app" / "dist").exists())
        self.assertFalse((j / "app" / ".next").exists())
        self.assertTrue((j / "evidence" / "node_modules" / "proof.png").exists())
        self.assertGreater(out["freed_bytes"], 0)
        log = self.m.LOG.read_text()
        self.assertIn(str(j / "app" / "node_modules"), log)
        self.assertIn("\tdeleted\t", log)

    def test_generic_output_without_manifest_is_a_deliverable(self):
        j = self.job("T-101-report")
        mkfile(j / "out" / "report.pdf")
        mkfile(j / "build" / "site.zip")
        self.m.reap_job(j, "T-101", opens=self.no_open)
        self.assertTrue((j / "out" / "report.pdf").exists())
        self.assertTrue((j / "build" / "site.zip").exists())

    def test_git_tracked_build_dir_is_kept(self):
        j = self.job("T-102-repo")
        repo = self.pushed_repo(j / "repo")
        (repo / "package.json").write_text("{}")
        mkfile(repo / "build" / "script.sh", 100)
        git("add", "-A", cwd=repo)
        git("commit", "-q", "-m", "build", cwd=repo)
        self.m.reap_job(j, "T-102", opens=self.no_open)
        self.assertTrue((repo / "build" / "script.sh").exists())

    def test_open_file_holds_the_dir(self):
        j = self.job("T-103-live")
        nm = mkfile(j / "node_modules" / "x.js").parent
        held = self.m.OpenSet(paths=[str(nm / "x.js")])
        self.m.reap_job(j, "T-103", opens=held)
        self.assertTrue(nm.exists())

    def test_lsof_failure_holds_everything(self):
        o = self.m.OpenSet(paths=[])
        o.failed = True
        self.assertTrue(o.holds(self.home / "anything"))

    def test_prefix_sibling_does_not_false_match(self):
        o = self.m.OpenSet(paths=["/a/node_modules_old/x", "/a/nodez"])
        self.assertFalse(o.holds(Path("/a/node_modules")))
        self.assertTrue(self.m.OpenSet(paths=["/a/node_modules/x"]).holds(Path("/a/node_modules")))

    def test_budget_row_and_over_budget_flag(self):
        self.m.JOB_BUDGET_GIB = 0.0001
        j = self.job("T-104-big")
        mkfile(j / "evidence" / "video.mp4", 400_000)
        out = self.m.reap_job(j, "T-104", opens=self.no_open)
        self.assertTrue(out["over_budget"])
        rows = self.m.BUDGET_TSV.read_text().splitlines()
        self.assertTrue(rows[0].startswith("time_et\tkey"))
        self.assertTrue(rows[1].endswith("\t1"))
        self.assertIn(str(j), self.m.APPROVAL.read_text())
        self.assertIn("job-disk-over-budget", (self.queue / "events.log").read_text())

    def test_under_budget_not_flagged(self):
        j = self.job("T-105-small")
        out = self.m.reap_job(j, "T-105", opens=self.no_open)
        self.assertFalse(out["over_budget"])
        self.assertFalse(self.m.APPROVAL.exists())


class Sweep(Base):
    def test_scratch_with_clean_pushed_repo_is_removed(self):
        j = self.job("T-200-scratch")
        self.pushed_repo(j / ".work.aB3dE9xy" / "SafeDose")
        mkfile(j / ".bp.Qw12Er" / "pnpm-store" / "p", 10_000)
        age_tree(j, 5 * 3600)
        self.m.sweep(opens=self.no_open)
        self.assertFalse((j / ".work.aB3dE9xy").exists())
        self.assertFalse((j / ".bp.Qw12Er").exists())
        self.assertTrue((j / "VERIFIED.md").exists())

    def test_scratch_with_unsaved_work_is_kept(self):
        a = self.job("T-201-dirty")
        self.pushed_repo(a / ".work.Dirty01" / "r", dirty=True)
        b = self.job("T-202-unpushed")
        self.pushed_repo(b / ".work.Unpush1" / "r", unpushed=True)
        for j in (a, b):
            age_tree(j, 5 * 3600)
        self.m.sweep(opens=self.no_open)
        self.assertTrue((a / ".work.Dirty01" / "r").exists())
        self.assertTrue((b / ".work.Unpush1" / "r").exists())

    def test_scratch_named_in_result_is_kept(self):
        j = self.job("T-203-ref")
        (j / "RESULT.md").write_text("STATUS: SUCCESS\nsee .work.Keep01/report.md\n")
        mkfile(j / ".work.Keep01" / "report.md")
        age_tree(j, 5 * 3600)
        self.m.sweep(opens=self.no_open)
        self.assertTrue((j / ".work.Keep01" / "report.md").exists())

    def test_grace_period_after_finish(self):
        j = self.job("T-204-fresh")
        mkfile(j / "tmp.Abc123" / "x")
        self.m.sweep(opens=self.no_open)
        self.assertTrue((j / "tmp.Abc123").exists())

    def test_unfinished_old_job_loses_only_rebuildable(self):
        j = self.job("T-205-orphan", None)
        mkfile(j / "node_modules" / "x")
        mkfile(j / ".work.Orphan1" / "notes.md")
        age_tree(j, 4 * 86400)
        self.m.sweep(opens=self.no_open)
        self.assertFalse((j / "node_modules").exists())
        self.assertTrue((j / ".work.Orphan1" / "notes.md").exists())

    def test_unfinished_recent_job_untouched(self):
        j = self.job("T-206-running", None)
        mkfile(j / "node_modules" / "x")
        self.m.sweep(opens=self.no_open)
        self.assertTrue((j / "node_modules").exists())

    def test_live_task_skipped(self):
        j = self.job("T-207-live")
        mkfile(j / "node_modules" / "x")
        age_tree(j, 5 * 3600)
        self.m.live_task_ids = lambda: {"T-207"}
        self.m.sweep(opens=self.no_open)
        self.assertTrue((j / "node_modules").exists())

    def test_protected_trees_untouched(self):
        for p in (self.home / "local-agent-lab" / "node_modules" / "x", self.home / "Documents" / "GitHub" / "a" / "node_modules" / "x",
                  self.queue / "profiles" / "agent" / ".cache" / "x"):
            mkfile(p)
        (self.queue / "PAUSED").write_text("paused\n")
        lab = self.home / "local-agent-lab-1120"  # dated name, still protected by prefix? no: separate dir
        self.m.sweep(opens=self.no_open)
        self.assertTrue((self.home / "local-agent-lab" / "node_modules" / "x").exists())
        self.assertTrue((self.home / "Documents" / "GitHub" / "a" / "node_modules" / "x").exists())
        self.assertTrue((self.queue / "profiles" / "agent" / ".cache" / "x").exists())
        self.assertTrue((self.queue / "PAUSED").exists())

    def test_dry_run_deletes_nothing_and_logs(self):
        j = self.job("T-208-dry")
        mkfile(j / "node_modules" / "x")
        age_tree(j, 5 * 3600)
        out = self.m.sweep(dry_run=True, opens=self.no_open)
        self.assertTrue((j / "node_modules").exists())
        self.assertIn("would-delete", self.m.LOG.read_text())
        self.assertEqual(out["mode"], "dry-run")

    def test_reaped_jobs_are_skipped_next_pass(self):
        j = self.job("T-209-once")
        mkfile(j / "node_modules" / "x")
        age_tree(j, 5 * 3600)
        self.m.sweep(opens=self.no_open)
        self.assertIn(str(j), json.loads(self.m.REAPED.read_text()))
        calls = []
        orig = self.m.reap
        self.m.reap = lambda *a, **k: (calls.append(a[0]), orig(*a, **k))[1]
        self.m.sweep(opens=self.no_open)
        self.assertNotIn(j, calls)


class Retention(Base):
    def test_imsg_copies_retired_after_six_hours(self):
        old = mkfile(self.tmpdir / "imsg-ro-old" / "chat.db", 1000).parent
        age_tree(old, 7 * 3600)
        new = mkfile(self.tmpdir / "imsg-ro-new" / "chat.db", 1000).parent
        self.m.retention(opens=self.no_open)
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())

    def test_old_job_logs_gzipped_and_media_aged_out(self):
        j = self.job("T-300-old")
        log = mkfile(j / "codex.log", 2 * 1024 * 1024)
        shot = mkfile(j / "shots" / "a.png", 1000)
        proof = mkfile(j / "evidence" / "b.png", 1000)
        named = mkfile(j / "shots" / "keep.png", 1000)
        (j / "VERIFIED.md").write_text("VERDICT: PASS\nkeep.png\n")
        age_tree(j, 40 * 86400)
        self.m.retention(opens=self.no_open)
        self.assertFalse(log.exists())
        self.assertTrue((j / "codex.log.gz").exists())
        self.assertFalse(shot.exists())
        self.assertTrue(proof.exists(), "evidence screenshots keep 60 days")
        self.assertTrue(named.exists(), "files named in VERIFIED/RESULT are kept")

    def test_recent_media_kept(self):
        j = self.job("T-301-new")
        shot = mkfile(j / "shots" / "a.png", 1000)
        age_tree(j, 3 * 86400)
        self.m.retention(opens=self.no_open)
        self.assertTrue(shot.exists())


class Growth(Base):
    def hist(self, values, now, step_min=60):
        return [(now - dt.timedelta(minutes=step_min * (len(values) - i)), v) for i, v in enumerate(values)]

    def test_alert_when_daily_growth_exceeds_threshold(self):
        now = self.m.now_et()
        posts = []
        r = self.m.growth_check(now=now, free=200.0, hist=self.hist([100, 90, 60, 70], now),
                                poster=lambda ch, t: posts.append((ch, t)))
        self.assertTrue(r["alert"])
        self.assertEqual(posts[0][0], "alerts")
        self.assertIn("grew", posts[0][1])

    def test_alert_when_free_under_floor_plus_twice_worst_day(self):
        now = self.m.now_et()
        posts = []
        r = self.m.growth_check(now=now, free=20.0, hist=self.hist([40, 30, 32, 28], now),
                                poster=lambda ch, t: posts.append(t))
        self.assertEqual(r["required_gib"], 10.0 + 2 * 12.0)
        self.assertTrue(r["alert"])
        self.assertIn("2x worst day", posts[0])

    def test_no_alert_when_healthy(self):
        now = self.m.now_et()
        posts = []
        r = self.m.growth_check(now=now, free=120.0, hist=self.hist([121, 119, 120, 118], now),
                                poster=lambda ch, t: posts.append(t))
        self.assertFalse(r["alert"])
        self.assertEqual(posts, [])

    def test_cooldown_suppresses_repeat_posts(self):
        now = self.m.now_et()
        posts = []
        h = self.hist([40, 30, 32, 28], now)
        self.m.growth_check(now=now, free=20.0, hist=h, poster=lambda ch, t: posts.append(t))
        r = self.m.growth_check(now=now + dt.timedelta(hours=1), free=20.0, hist=h, poster=lambda ch, t: posts.append(t))
        self.assertEqual(len(posts), 1)
        self.assertEqual(r.get("suppressed"), "cooldown")
        self.m.growth_check(now=now + dt.timedelta(hours=7), free=20.0, hist=h, poster=lambda ch, t: posts.append(t))
        self.assertEqual(len(posts), 2)

    def test_preview_does_not_start_cooldown(self):
        now = self.m.now_et()
        posts = []
        h = self.hist([40, 30, 32, 28], now)
        r = self.m.growth_check(post=False, now=now, free=20.0, hist=h)
        self.assertTrue(r["alert"])
        self.assertFalse(self.m.ALERT_STATE.exists())
        self.m.growth_check(now=now, free=20.0, hist=h, poster=lambda ch, t: posts.append(t))
        self.assertEqual(len(posts), 1)

    def test_history_parser_reads_disk_free_tsv(self):
        self.m.HISTORY.write_text("time_et\tavail_gib\n2026-11-25 19:11:23 ET\t15.84\t1\n2026-11-25 19:21:23 ET\t14.00\n")
        h = self.m.load_history()
        self.assertEqual([v for _, v in h], [15.84, 14.0])


class Lock(Base):
    def test_second_sweep_is_skipped_while_one_runs(self):
        import fcntl
        fh = open(self.m.STATE / "disk-hygiene.lock", "w")
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            self.assertFalse(self.m._take_lock())
        finally:
            fh.close()
        self.assertTrue(self.m._take_lock())


class Wiring(unittest.TestCase):
    def test_dispatch_finish_calls_reap_job(self):
        src = (AQ / "dispatch_pass.py").read_text()
        body = src.split("def finish(", 1)[1].split("\ndef ", 1)[0]
        self.assertIn("disk_hygiene.py", body)
        self.assertIn("reap-job", body)
        self.assertIn("Popen", body, "the hook must not block the dispatcher")

    def test_launchd_runs_cron(self):
        script = AQ / "tools" / "install_disk_hygiene_launchd.sh"
        self.assertTrue(script.is_file())
        text = subprocess.run(["bash", str(script), "--print"], capture_output=True, text=True).stdout
        self.assertIn("disk_hygiene.py", text)
        self.assertIn("<string>cron</string>", text)
        self.assertIn("<integer>1800</integer>", text)


if __name__ == "__main__":
    unittest.main()
