#!/usr/bin/env python3
"""Tests for tools/postmortem.sh and auto-append hook (dedupe + resolve)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ET_OFFSET = "-05:00"
TOOLS = Path(__file__).resolve().parents[2] / "tools"
# When this file lives in tests/regressions, parents[2] is the queue root.
if not (TOOLS / "postmortem.py").exists():
    # Staging or AQ_ROOT copy: allow override.
    alt = Path(os.environ.get("PM_TOOLS", str(Path(__file__).resolve().parents[2] / "tools")))
    TOOLS = alt

if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import postmortem as pm  # noqa: E402


def sh(*args: str, env: dict, check: bool = True) -> subprocess.CompletedProcess:
    script = env.get("PM_SH", str(TOOLS / "postmortem.sh"))
    cmd = ["bash", script, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if check and proc.returncode != 0:
        raise AssertionError(
            f"cmd {cmd} rc={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}"
        )
    return proc


class PostmortemCliTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="pm-cli-"))
        (self.root / "state").mkdir()
        (self.root / "tools").mkdir()
        self.log = self.root / "state" / "postmortems.jsonl"
        self.env = os.environ.copy()
        self.env["AQ_ROOT"] = str(self.root)
        self.env["PM_PATH"] = str(self.log)
        self.env["PM_SH"] = str(TOOLS / "postmortem.sh")
        # Isolate from the real queue.
        self.env.pop("PM_SUSTAIN_CLEAR", None)

    def test_add_search_resolve_on_temp_file(self):
        added = sh(
            "add",
            "--component", "auto-refill/capacity watchdog",
            "--symptom", "lanes idle, refill returned 0 tickets",
            "--prediction", "auto-refill would find work for idle lanes",
            "--actual", "came back empty",
            "--tag", "capacity-refill-empty",
            "--attempt", "re-ran refill: still empty",
            env=self.env,
        )
        obj = json.loads(added.stdout)
        self.assertEqual(obj["id"], "PM-001")
        self.assertEqual(obj["status"], "open")
        self.assertTrue(self.log.exists())
        lines = [l for l in self.log.read_text().splitlines() if l]
        self.assertEqual(len(lines), 1)

        found = sh("search", "refill", env=self.env)
        self.assertIn("PM-001", found.stdout)
        self.assertIn("auto-refill/capacity watchdog", found.stdout)

        # Unrelated term misses.
        miss = sh("search", "xyz-no-such-term", env=self.env, check=False)
        self.assertEqual(miss.returncode, 1)
        self.assertEqual(miss.stdout.strip(), "")

        resolved = sh(
            "resolve",
            "PM-001",
            "--fix", "generate from standing goals and tools",
            "--guard-test", "tests/regressions/test_postmortem.py",
            env=self.env,
        )
        obj2 = json.loads(resolved.stdout)
        self.assertEqual(obj2["id"], "PM-001")
        # t1392u: a fix soaks first; only promote_soaked() marks it resolved.
        self.assertEqual(obj2["status"], "fixed_pending_soak")
        self.assertEqual(obj2["fix"], "generate from standing goals and tools")
        self.assertEqual(obj2["guard_test"], "tests/regressions/test_postmortem.py")
        self.assertTrue(obj2["soak_until"])
        self.assertFalse(obj2["resolved_at"])
        # Append-only: two lines, last wins.
        lines = [l for l in self.log.read_text().splitlines() if l]
        self.assertEqual(len(lines), 2)
        listed = sh("list", "--open", env=self.env)
        self.assertEqual(listed.stdout.strip(), "")

    def test_add_json_and_list_open(self):
        payload = {
            "component": "claude-feed",
            "symptom": "no unused economic Claude specs left",
            "tags": ["claude-feed-exhausted"],
            "status": "open",
        }
        sh("add", "--json", json.dumps(payload), env=self.env)
        out = sh("list", "--open", env=self.env)
        self.assertIn("PM-001", out.stdout)
        self.assertIn("claude-feed", out.stdout)


class PostmortemHookDedupeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="pm-hook-"))
        (self.root / "state").mkdir()
        self.log = self.root / "state" / "postmortems.jsonl"
        self.events = self.root / "events.log"
        os.environ["PM_PATH"] = str(self.log)
        os.environ["AQ_ROOT"] = str(self.root)
        self._old_path = os.environ.get("PM_PATH")

    def tearDown(self):
        os.environ.pop("PM_PATH", None)
        os.environ.pop("AQ_ROOT", None)

    def _event(self, when: datetime, event: str, detail: str = "detail") -> str:
        stamp = when.strftime("%Y-%m-%d %H:%M:%S") + " ET"
        return f"{stamp}\twatchdog\t{event}\t{detail}\n"

    def test_observe_opens_once_and_dedupes(self):
        t0 = datetime(2026, 11, 25, 16, 29, 6)
        self.events.write_text(
            self._event(t0, "capacity-refill-empty", "sources produced nothing; no filler")
            + self._event(t0 + timedelta(minutes=2), "capacity-refill-empty", "sources produced nothing; no filler"),
            encoding="utf-8",
        )
        # First call initializes cursor from tail (last_seen only, no auto-open).
        r0 = pm.observe_queue(queue=self.root, now=t0 + timedelta(minutes=2), sustain_clear_seconds=900)
        self.assertEqual(r0["opened"], [])
        self.assertTrue((self.root / "state" / "postmortem-hook.json").exists())

        # New events after the cursor should open exactly one entry, then dedupe.
        t1 = t0 + timedelta(minutes=4)
        with self.events.open("a", encoding="utf-8") as fh:
            fh.write(self._event(t1, "capacity-refill-empty", "sources produced nothing; no filler"))
        r1 = pm.observe_queue(queue=self.root, now=t1, sustain_clear_seconds=900)
        self.assertEqual(len(r1["opened"]), 1)
        self.assertEqual(r1["opened"][0], "PM-001")
        latest = pm.load_latest(self.root)
        self.assertEqual(len(latest), 1)

        t2 = t1 + timedelta(minutes=2)
        with self.events.open("a", encoding="utf-8") as fh:
            fh.write(self._event(t2, "capacity-refill-empty", "sources produced nothing; no filler"))
        r2 = pm.observe_queue(queue=self.root, now=t2, sustain_clear_seconds=900)
        self.assertEqual(r2["opened"], [])
        self.assertIn("PM-001", r2["skipped"])
        latest = pm.load_latest(self.root)
        self.assertEqual(len([o for o in latest if o["id"] == "PM-001"]), 1)
        # Still a single open id (appended evidence versions are ok).
        self.assertEqual(pm.list_open(self.root)[0]["id"], "PM-001")

    def test_observe_resolves_after_sustained_clear(self):
        t0 = datetime(2026, 11, 25, 16, 0, 0)
        self.events.write_text("", encoding="utf-8")
        # Initialize hook, then open via a new event.
        pm.observe_queue(queue=self.root, now=t0, sustain_clear_seconds=60)
        with self.events.open("a", encoding="utf-8") as fh:
            fh.write(self._event(t0, "dispatch-low-disk", "free_gib=9.35 below 10.0 GiB"))
        r1 = pm.observe_queue(queue=self.root, now=t0, sustain_clear_seconds=60)
        self.assertEqual(r1["opened"], ["PM-001"])

        # 30s later, still within sustain window: stays open.
        r2 = pm.observe_queue(queue=self.root, now=t0 + timedelta(seconds=30), sustain_clear_seconds=60)
        self.assertEqual(r2["resolved"], [])
        self.assertEqual(pm.list_open(self.root)[0]["id"], "PM-001")

        # 90s later with no new low-disk event: t1392u, a quiet symptom is NOT resolved. It stays open with
        # a one-time quiet_since note until a real fix and guard test exist.
        r3 = pm.observe_queue(queue=self.root, now=t0 + timedelta(seconds=90), sustain_clear_seconds=60)
        self.assertNotIn("PM-001", r3["resolved"])
        latest = pm.get("PM-001", self.root)
        self.assertEqual(latest["status"], "open")
        self.assertTrue(latest.get("quiet_since"))
        self.assertFalse(latest["resolved_at"])

    def test_tick_source_calls_observe(self):
        # The capacity tick hook must be present in capacity_guardian.py.
        src = (TOOLS / "capacity_guardian.py").read_text(encoding="utf-8")
        self.assertIn("postmortem.observe_from_tick", src)


if __name__ == "__main__":
    unittest.main()
