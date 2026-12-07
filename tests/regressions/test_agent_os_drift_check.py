"""Offline tests for tools/agent_os_drift_check.py (live-to-repo drift reporter)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from _rt import AQ, Base, run


class AgentOsDriftCheck(Base):
    def _write(self, root: Path, rel: str, text: str):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def _run(self, live: Path, repo: Path):
        script = Path(AQ) / "tools" / "agent_os_drift_check.py"
        private = Path(self.root) / "private.sanitize.json"
        private.write_text(json.dumps({"export_sanitize": [["com\\.fakeowner", "com.exampleowner"]]}))
        env = dict(os.environ, AQ_PRIVATE_SANITIZE=str(private))
        proc = subprocess.run(
            [sys.executable, str(script), "--live-dir", str(live), "--repo-dir", str(repo), "--json"],
            capture_output=True, text=True, check=False, env=env,
        )
        self.assertTrue(proc.stdout.strip(), proc.stderr)
        return proc.returncode, json.loads(proc.stdout)

    def test_owner_token_only_is_not_drift(self):
        root = Path(self.root)
        repo = root / "repo"
        live = root / "live"
        (repo / ".git").mkdir(parents=True)  # not a real git repo; walker still works via fallback
        # Avoid git ls-files on an empty bogus .git: don't create .git
        (repo / ".git").rmdir()
        self._write(repo, "tools/hello.py", "print('com.exampleowner')\n")
        self._write(live, "tools/hello.py", "print('com.fakeowner')\n")
        self._write(repo, "playbooks/secret.md", "sanitized\n")
        self._write(live, "playbooks/secret.md", "private records go here\n")
        rc, data = self._run(live, repo)
        self.assertEqual(rc, 0, data)
        self.assertTrue(data["clean"], data)
        self.assertEqual(data["drifted"], [])

    def test_logic_change_is_drift_and_live_only_is_reported(self):
        root = Path(self.root)
        repo = root / "repo"
        live = root / "live"
        self._write(repo, "tools/hello.py", "def n():\n    return 1\n")
        self._write(live, "tools/hello.py", "def n():\n    return 2\n")
        self._write(live, "tools/new_hotfix.py", "print('live only')\n")
        rc, data = self._run(live, repo)
        self.assertEqual(rc, 1, data)
        paths = [d["path"] for d in data["drifted"]]
        self.assertIn("tools/hello.py", paths)
        self.assertIn("tools/new_hotfix.py", data["live_only"])

    def test_script_does_not_write_live_tree(self):
        root = Path(self.root)
        repo = root / "repo"
        live = root / "live"
        self._write(repo, "tools/hello.py", "x = 1\n")
        self._write(live, "tools/hello.py", "x = 1\n")
        marker = live / "untouched.txt"
        marker.write_text("ok\n")
        before = {p: p.stat().st_mtime for p in live.rglob("*") if p.is_file()}
        rc, data = self._run(live, repo)
        self.assertEqual(rc, 0, data)
        after = {p: p.stat().st_mtime for p in live.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_home_path_spelling_is_not_drift(self):
        root = Path(self.root)
        repo = root / "repo2"
        live = root / "live2"
        self._write(repo, "WatchdogRunner.c", '#define SCRIPT "~/agent-queue/watchdog.sh"\n')
        self._write(live, "WatchdogRunner.c", '#define SCRIPT "/Users/someone/agent-queue/watchdog.sh"\n')
        rc, data = self._run(live, repo)
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["drifted"], [])

    def test_runtime_dispatch_state_is_ignored(self):
        root = Path(self.root)
        repo = root / "repo3"
        live = root / "live3"
        self._write(repo, "tools/hello.py", "x = 1\n")
        self._write(live, "tools/hello.py", "x = 1\n")
        self._write(live, "dispatch/claimed/T-10000/control.json", '{"pid": 1}\n')
        rc, data = self._run(live, repo)
        self.assertEqual(rc, 0, data)
        self.assertNotIn("dispatch/claimed/T-10000/control.json", data["live_only"])


if __name__ == "__main__":
    run()
