"""Nov 24, 2026, 7:40 PM ET: T-14084's post-merge verifier failed because production health reported
4b73e14, two changelog-only commits after merge 70706ee. Accept a deployed SHA that equals the merge
or has it as an ancestor on the repo's main (git merge-base --is-ancestor). Fail when it does not
contain the merge, and fail closed on git/gh lookup errors (never a silent pass)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

QUEUE = Path(os.environ.get("AQ_ROOT", str(Path(__file__).resolve().parents[2])))
sys.path.insert(0, str(QUEUE / "tools"))
import post_merge_sha as pms  # noqa: E402


def _git(repo, *args, check=True):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(r.stderr or r.stdout)
    return r


def _commit(repo, message):
    (repo / "log.txt").write_text((repo / "log.txt").read_text() + message + "\n")
    _git(repo, "add", "log.txt")
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


class PostMergeSha(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-b", "main")
        _git(self.repo, "config", "user.email", "test@example.com")
        _git(self.repo, "config", "user.name", "Test")
        (self.repo / "log.txt").write_text("base\n")
        _git(self.repo, "add", "log.txt")
        _git(self.repo, "commit", "-m", "base")
        self.base = _git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def test_equal_sha_on_main_passes(self):
        merge = _commit(self.repo, "merge")
        self.assertTrue(pms.contains_merge(merge, merge, git_dir=self.repo))
        self.assertTrue(pms.contains_merge(merge, merge[:7], git_dir=self.repo))
        self.assertEqual(
            pms.check_health_commit(merge, {"ok": True, "commit": merge[:7]}, {"ok": True, "commit": merge[:7]}, git_dir=self.repo).split()[0],
            "health",
        )

    def test_descendant_on_main_passes(self):
        merge = _commit(self.repo, "merge-pr")
        _commit(self.repo, "changelog-1")
        deployed = _commit(self.repo, "changelog-2")
        self.assertTrue(pms.contains_merge(merge, deployed, git_dir=self.repo))
        self.assertTrue(pms.contains_merge(merge, deployed[:7], git_dir=self.repo))
        reason = pms.check_health_commit(
            merge, {"ok": True, "commit": deployed[:7]}, {"ok": True, "commit": deployed[:7]}, git_dir=self.repo
        )
        self.assertIn("contains merge", reason)

    def test_unrelated_or_older_sha_fails(self):
        merge = _commit(self.repo, "merge-pr")
        _commit(self.repo, "later")
        # Older SHA (the base) does not contain the merge.
        self.assertFalse(pms.contains_merge(merge, self.base, git_dir=self.repo))
        # A commit on another branch that does not have the merge.
        _git(self.repo, "checkout", "-b", "other", self.base)
        other = _commit(self.repo, "side")
        _git(self.repo, "checkout", "main")
        self.assertFalse(pms.contains_merge(merge, other, git_dir=self.repo))
        with self.assertRaises(AssertionError):
            pms.check_health_commit(merge, {"ok": True, "commit": self.base[:7]}, git_dir=self.repo)

    def test_lookup_errors_fail_closed(self):
        merge = _commit(self.repo, "merge-pr")
        missing = Path(self.tmp.name) / "no-repo"
        missing.mkdir()
        with self.assertRaises(pms.LookupErrorClosed):
            pms.contains_merge(merge, merge, git_dir=missing)
        with self.assertRaises(pms.LookupErrorClosed):
            pms.contains_merge(merge, "deadbeef" * 5, git_dir=self.repo)
        with self.assertRaises(pms.LookupErrorClosed):
            pms.contains_merge(merge, merge)  # no git_dir or gh_repo
        # gh API error must not pass
        def boom(args):
            return SimpleNamespace(returncode=1, stdout="", stderr="HTTP 404")
        with self.assertRaises(pms.LookupErrorClosed):
            pms.contains_merge(merge, merge, gh_repo="rodneyg/SafeDose", gh_runner=boom)
        # CLI
        self.assertEqual(pms.main(["--merge", merge, "--deployed", "deadbeefdead", "--git-dir", str(self.repo)]), 2)
        self.assertEqual(pms.main(["--merge", merge, "--deployed", self.base, "--git-dir", str(self.repo)]), 1)
        self.assertEqual(pms.main(["--merge", merge, "--deployed", merge, "--git-dir", str(self.repo)]), 0)

    def test_gh_ancestor_on_main(self):
        merge, deployed = "aaa1111" + "a" * 33, "bbb2222" + "b" * 33

        def fake(args):
            url = args[-1]
            if f"{deployed}...main" in url or f"{deployed[:7]}...main" in url:
                body = {"status": "ahead", "behind_by": 0, "ahead_by": 4}
            elif f"{merge}...{deployed}" in url or f"{merge[:7]}...{deployed}" in url:
                body = {"status": "ahead", "behind_by": 0, "ahead_by": 2}
            else:
                return SimpleNamespace(returncode=1, stdout="", stderr="unexpected " + url)
            return SimpleNamespace(returncode=0, stdout=json.dumps(body), stderr="")

        self.assertTrue(pms.contains_merge(merge, deployed, gh_repo="rodneyg/SafeDose", gh_runner=fake))

        def diverged(args):
            return SimpleNamespace(returncode=0, stdout=json.dumps({"status": "diverged", "behind_by": 3, "ahead_by": 1}), stderr="")

        self.assertFalse(pms.contains_merge(merge, deployed, gh_repo="rodneyg/SafeDose", gh_runner=diverged))

        def bad_json(args):
            return SimpleNamespace(returncode=0, stdout="<html>nope", stderr="")

        with self.assertRaises(pms.LookupErrorClosed):
            pms.contains_merge(merge, deployed, gh_repo="rodneyg/SafeDose", gh_runner=bad_json)


if __name__ == "__main__":
    unittest.main()
