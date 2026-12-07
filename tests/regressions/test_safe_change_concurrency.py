"""Incident class (Nov 22 2026 07:33 ET): one executor's `safe_change.sh check` failed on ANOTHER executor's
red tests and auto-restored LATEST, a snapshot newer than its own, over 316 files, reverting concurrent work.
Guard: check never restores by guess. It restores only with the caller's own --snapshot plus --only files, or
when that snapshot is still LATEST. apply never overwrites a destination somebody else changed after install.
"""
import os
import subprocess
import time
import unittest
from pathlib import Path

from _rt import AQ, Base, _REAL_POPEN

SCRIPT = AQ / "tools" / "safe_change.sh"


class SafeChangeConcurrency(Base):
    def setUp(self):
        super().setUp()
        self.kg = self.root / "kg"
        self.q = self.queue
        (self.q / "tools").mkdir(exist_ok=True)
        (self.q / "tests" / "regressions").mkdir(parents=True, exist_ok=True)
        (self.q / "tools" / "a.py").write_text("original\n")
        (self.q / "tests" / "t.sh").write_text("#!/bin/bash\nexit 0\n")
        self.suite = self.q / "tests" / "regressions" / "run_regressions.sh"
        self.set_suite(False)

    def set_suite(self, ok):
        self.suite.write_text(f"#!/bin/bash\nexit {0 if ok else 1}\n")

    def sc(self, *args):
        env = dict(os.environ, AQ_ROOT=str(self.q), AQ_KNOWN_GOOD=str(self.kg), HOME=str(self.home))
        p = _REAL_POPEN(["/bin/bash", str(SCRIPT), *args], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        out, _ = p.communicate(timeout=120)
        return p.returncode, out

    def snap(self, label):
        rc, out = self.sc("snapshot", label)
        self.assertEqual(rc, 0, out)
        time.sleep(1.1)  # snapshot names and LATEST ordering are per second
        return Path(out.strip().splitlines()[-1]).name

    def a(self):
        return (self.q / "tools" / "a.py").read_text()

    def test_check_without_snapshot_never_restores(self):
        self.snap("mine")
        (self.q / "tools" / "a.py").write_text("someone elses newer work\n")
        self.snap("theirs")
        rc, out = self.sc("check", "--problem", "p", "--test", "tests/t.sh")
        self.assertEqual(rc, 1)
        self.assertEqual(self.a(), "someone elses newer work\n", "check must not auto-restore a snapshot it cannot prove is its own")
        self.assertIn("NOT restoring", out)
        self.assertIn("fail-not-restored", (self.kg / "CHANGES.tsv").read_text())

    def test_check_refuses_when_a_newer_snapshot_exists(self):
        mine = self.snap("mine")
        (self.q / "tools" / "a.py").write_text("concurrent edit\n")
        self.snap("theirs")
        rc, out = self.sc("check", "--problem", "p", "--test", "tests/t.sh", "--snapshot", mine)
        self.assertEqual(rc, 1)
        self.assertEqual(self.a(), "concurrent edit\n")
        self.assertIn("newer than your snapshot", out)

    def test_check_with_only_restores_just_those_files(self):
        mine = self.snap("mine")
        (self.q / "tools" / "a.py").write_text("my broken edit\n")
        (self.q / "tools" / "b.py").write_text("another executor file\n")
        self.snap("theirs")
        rc, out = self.sc("check", "--problem", "p", "--test", "tests/t.sh", "--snapshot", mine, "--only", "tools/a.py")
        self.assertEqual(rc, 1)
        self.assertEqual(self.a(), "original\n", "named file is restored from the caller's own snapshot")
        self.assertEqual((self.q / "tools" / "b.py").read_text(), "another executor file\n", "other files are untouched")

    def test_check_restores_whole_snapshot_only_when_it_is_still_latest(self):
        mine = self.snap("mine")
        (self.q / "tools" / "a.py").write_text("my broken edit\n")
        rc, out = self.sc("check", "--problem", "p", "--test", "tests/t.sh", "--snapshot", mine)
        self.assertEqual(rc, 1)
        self.assertEqual(self.a(), "original\n")

    def test_passing_check_changes_nothing(self):
        self.set_suite(True)
        self.snap("mine")
        (self.q / "tools" / "a.py").write_text("good edit\n")
        rc, out = self.sc("check", "--problem", "p", "--test", "tests/t.sh")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.a(), "good edit\n")

    def test_apply_does_not_overwrite_a_file_changed_by_someone_else_during_the_gate(self):
        src = self.root / "new_a.py"
        src.write_text("my installed version\n")
        # The test script plays the concurrent executor: it edits the destination mid-gate.
        (self.q / "tests" / "t.sh").write_text(f"#!/bin/bash\necho 'concurrent executor edit' > '{self.q}/tools/a.py'\nexit 0\n")
        rc, out = self.sc("apply", "--problem", "p", "--test", "tests/t.sh", f"{src}=tools/a.py")
        self.assertEqual(rc, 1)  # the (red) suite fails the gate
        self.assertEqual(self.a(), "concurrent edit\n".replace("concurrent edit", "concurrent executor edit"), out)
        self.assertIn("left alone", out)

    def test_apply_restores_its_own_untouched_file_on_failure(self):
        src = self.root / "new_a.py"
        src.write_text("my installed version\n")
        rc, out = self.sc("apply", "--problem", "p", "--test", "tests/t.sh", f"{src}=tools/a.py")
        self.assertEqual(rc, 1)
        self.assertEqual(self.a(), "original\n")


if __name__ == "__main__":
    from _rt import run
    run()
