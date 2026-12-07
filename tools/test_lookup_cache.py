#!/usr/bin/env python3
"""Tests for tools/lookup_cache.py using a fake gh: hits, TTL, bypass, write invalidation, secrets never cached."""
import os, stat, subprocess, sys, tempfile, time, unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
FAKE_GH = """#!/bin/bash
echo "$@" >> "$FAKE_GH_LOG"
if [ "$1" = "api" ] && [ "$2" = "leak" ]; then echo "ghp_abcdefghijklmnopqrstuvwxyz0123456789"; exit 0; fi
echo "out:$*"
"""


class LookupCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.gh = t / "gh"
        self.gh.write_text(FAKE_GH)
        self.gh.chmod(self.gh.stat().st_mode | stat.S_IEXEC)
        self.log = t / "calls.log"
        self.env = dict(os.environ, AQ_CACHE_DB=str(t / "c.sqlite"), AQ_REAL_GH=str(self.gh), FAKE_GH_LOG=str(self.log))
        self.env.pop("AQ_CACHE_BYPASS", None)
        self.cwd = str(t)

    def tearDown(self):
        self.tmp.cleanup()

    def run_gh(self, *args, env=None):
        p = subprocess.run([str(TOOLS / "cache-bin" / "gh"), *args], capture_output=True, text=True,
                           env=env or self.env, cwd=self.cwd)
        return p.returncode, p.stdout

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_hit_on_second_read(self):
        a = self.run_gh("pr", "list", "-R", "o/r")
        b = self.run_gh("pr", "list", "-R", "o/r")
        self.assertEqual(a, b)
        self.assertEqual(len(self.calls()), 1)

    def test_bypass(self):
        self.run_gh("pr", "view", "1", "-R", "o/r")
        self.run_gh("--no-cache", "pr", "view", "1", "-R", "o/r")
        self.run_gh("pr", "view", "1", "-R", "o/r", env=dict(self.env, AQ_CACHE_BYPASS="1"))
        self.assertEqual(len(self.calls()), 3)

    def test_write_passes_through_and_invalidates(self):
        self.run_gh("pr", "list", "-R", "o/r")
        self.run_gh("pr", "merge", "1", "-R", "o/r")
        self.run_gh("pr", "list", "-R", "o/r")
        self.assertEqual(len(self.calls()), 3)

    def test_never_cached(self):
        for _ in range(2):
            self.run_gh("auth", "status")
            self.run_gh("api", "repos/o/r/actions/secrets")
            self.run_gh("api", "-X", "POST", "repos/o/r/issues")
            self.run_gh("api", "leak")  # output looks like a token
            self.run_gh("pr", "checks", "1", "--watch")
        self.assertEqual(len(self.calls()), 10)

    def test_classify_ttls(self):
        sys.path.insert(0, str(TOOLS))
        import lookup_cache as lc
        self.assertEqual(lc.classify_gh(["pr", "view", "3"])[2], 300)
        self.assertEqual(lc.classify_gh(["repo", "view", "o/r"])[2], 3600)
        self.assertEqual(lc.classify_gh(["api", "repos/o/r"])[2], 3600)
        self.assertEqual(lc.classify_gh(["api", "repos/o/r/pulls/3"])[2], 300)
        self.assertFalse(lc.classify_gh(["api", "repos/o/r/issues", "-f", "title=x"])[0])
        self.assertTrue(lc.classify_gh(["api", "repos/o/r/issues", "-f", "title=x"])[3])


if __name__ == "__main__":
    unittest.main()
