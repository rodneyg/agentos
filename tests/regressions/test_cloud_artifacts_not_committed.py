"""Incident (t1102u, Nov 21 2026): SafeDose cloud PRs #533, #597 and #598 merged to main with
.metadata_never_index, error.log, RESULT.md, ATTEMPTS.md, fix.tsv, pr.tsv and pending-board-update.tsv.
cloud_run.py marks the worktree with .metadata_never_index and runs `git add -A`; its junk list missed
several artifacts. 49 merge attempts in 24 h then BLOCKED on conflicts, many in these files.
Fix: cloud_run._exclude_task_artifacts writes the patterns to .git/info/exclude after clone; the
pre-commit guard also refuses error.log, .metadata_never_index, pr.tsv, merge.tsv and friends.
"""
import subprocess
from pathlib import Path
from _rt import Base, AQ, run
import cloud_run


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


class CloudArtifacts(Base):
    def repo(self):
        r = Path(self.root) / "repo"
        r.mkdir()
        git(r, "init", "-q")
        git(r, "config", "user.email", "t@example.com")
        git(r, "config", "user.name", "t")
        (r / "README.md").write_text("x\n")
        git(r, "add", "README.md")
        git(r, "commit", "-qm", "init")
        return r

    def test_add_all_skips_task_artifacts_after_exclude(self):
        r = self.repo()
        self.assertTrue(cloud_run._exclude_task_artifacts(r))
        self.assertTrue(cloud_run._exclude_task_artifacts(r), "idempotent")
        for name in (".metadata_never_index", "error.log", "RESULT.md", "ATTEMPTS.md", "pr.tsv",
                     "pending-board-update.tsv", "fix.tsv"):
            (r / name).write_text("artifact\n")
        (r / "evidence").mkdir()
        (r / "evidence" / "shot.png").write_text("x")
        (r / "lib").mkdir()
        (r / "lib" / "real.test.ts").write_text("test\n")
        (r / "lib" / "RESULT.md").write_text("nested docs are not root artifacts\n")
        git(r, "add", "-A")
        staged = set(git(r, "diff", "--cached", "--name-only").stdout.split())
        self.assertEqual(staged, {"lib/real.test.ts", "lib/RESULT.md"})
        text = (r / ".git" / "info" / "exclude").read_text()
        self.assertEqual(text.count("/error.log"), 1)

    def test_pre_commit_guard_blocks_error_log_and_marker(self):
        r = self.repo()
        git(r, "config", "core.hooksPath", str(AQ / "tools" / "git-hooks"))
        for name in ("error.log", ".metadata_never_index"):
            (r / name).write_text("x\n")
            git(r, "add", "-f", name)
            res = git(r, "commit", "-qm", "artifact")
            self.assertNotEqual(res.returncode, 0, name + " must be refused")
            git(r, "reset", "-q")
            (r / name).unlink()
        (r / "app.ts").write_text("ok\n")
        git(r, "add", "app.ts")
        self.assertEqual(git(r, "commit", "-qm", "real").returncode, 0)


if __name__ == "__main__":
    run()
