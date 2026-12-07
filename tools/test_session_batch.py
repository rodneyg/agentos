#!/usr/bin/env python3
"""Tests for tools/session_batch.py: grouping, cap, shared session, per-ticket results, failure isolation."""
import json, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import session_batch as sb  # noqa: E402

FAKE_HEADLESS = r'''#!/bin/bash
# fake headless.sh: records env, writes a session id and a result; FAIL file -> exit 1 with no result
DIR="$1"
echo "resume=${CODEX_RESUME_SESSION:-} batch=${BATCH_ID:-} idx=${BATCH_INDEX:-} shared=${BATCH_SHARED_DIR:-}" > "$DIR/env.txt"
if [ -n "${CODEX_RESUME_SESSION:-}" ]; then echo "session id: $CODEX_RESUME_SESSION" > "$DIR/codex.log"
else echo "session id: 11111111-2222-3333-4444-555555555555" > "$DIR/codex.log"; fi
if [ -f "$DIR/FAIL" ]; then exit 1; fi
if [ -f "$DIR/CLOBBER" ]; then echo "STATUS: FAILED wrong folder" > "$(cat "$DIR/CLOBBER")/RESULT.md"; fi
echo "STATUS: SUCCESS $(basename "$DIR")" > "$DIR/RESULT.md"
'''


def ticket(root, name, repo="SafeDose", lane="headless", extra=None):
    d = root / name
    d.mkdir()
    (d / "LANE").write_text(lane + "\n")
    (d / "TASK.md").write_text(f"Fix a thing in https://github.com/rodneyg/{repo} please.\n")
    for k, v in (extra or {}).items():
        (d / k).write_text(v)
    return d


class SessionBatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.q = Path(self.tmp.name) / "q"
        (self.q / "state").mkdir(parents=True)
        (self.q / "headless.sh").write_text(FAKE_HEADLESS)
        (self.q / "session_batch.sh").write_text("#!/bin/bash\n")
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_group_key_and_exclusions(self):
        a = ticket(self.home, "T-1-a")
        b = ticket(self.home, "T-2-b", lane="screen")
        c = ticket(self.home, "T-3-c", extra={"CLAUDE_ONLY": ""})
        d = ticket(self.home, "T-4-d", extra={"TASK.md": "no repo here"})
        self.assertTrue(sb.group_key(a).startswith("headless|repo:safedose"))
        self.assertEqual(sb.group_key(b), "")
        self.assertEqual(sb.group_key(c), "")
        self.assertEqual(sb.group_key(d), "")

    def test_plan_caps_and_groups(self):
        ts = [ticket(self.home, f"T-{i}-s") for i in range(5)] + [ticket(self.home, "T-9-v", repo="Vouch")]
        got = sb.plan(self.q, ts, log=lambda *a: None)
        self.assertEqual(len(got), 5)  # 3 + 2 SafeDose; lone Vouch not batched
        self.assertNotIn("T-9-v", got)
        self.assertEqual(len(set(got.values())), 2)
        sizes = sorted(len(json.loads((sb.batches_dir(self.q) / b / "manifest.json").read_text())["members"]) for b in set(got.values()))
        self.assertEqual(sizes, [2, 3])
        self.assertEqual(sb.runner_for(ts[0], "headless.sh", self.q), "session_batch.sh")
        self.assertEqual(sb.runner_for(ts[5], "headless.sh", self.q), "headless.sh")
        # idempotent: a second pass keeps the same batches
        self.assertEqual(sb.plan(self.q, ts, log=lambda *a: None), got)

    def test_off_switch(self):
        ts = [ticket(self.home, f"T-{i}-s") for i in range(2)]
        (self.q / "state" / "SESSION_BATCH_OFF").write_text("")
        self.assertEqual(sb.plan(self.q, ts, log=lambda *a: None), {})

    def _run_batch(self, ts):
        got = sb.plan(self.q, ts, log=lambda *a: None)
        env = dict(os.environ, AGENT_QUEUE=str(self.q))
        procs = [subprocess.Popen([sys.executable, str(TOOLS / "session_batch.py"), "member", str(t)], env=env) for t in ts]
        rcs = [p.wait(timeout=60) for p in procs]
        return got, rcs

    def test_shared_session_and_failure_isolation(self):
        ts = [ticket(self.home, "T-1-a"), ticket(self.home, "T-2-b", extra={"FAIL": ""}), ticket(self.home, "T-3-c")]
        got, rcs = self._run_batch(ts)
        self.assertEqual(rcs, [0, 1, 0])
        self.assertTrue((ts[0] / "RESULT.md").read_text().startswith("STATUS: SUCCESS T-1-a"))
        self.assertFalse((ts[1] / "RESULT.md").exists())
        self.assertTrue((ts[2] / "RESULT.md").read_text().startswith("STATUS: SUCCESS T-3-c"))
        self.assertIn("resume=batch=", (ts[0] / "env.txt").read_text().replace(" ", ""))  # first: fresh session
        self.assertIn("resume=11111111-2222-3333-4444-555555555555", (ts[2] / "env.txt").read_text())
        st = sb.status(list(set(got.values()))[0], self.q)
        self.assertEqual(len(st[list(st)[0]]["state"]["results"]), 3)

    def test_wrong_folder_write_is_restored(self):
        a = ticket(self.home, "T-1-a")
        b = ticket(self.home, "T-2-b")
        (b / "CLOBBER").write_text(str(a))
        _, rcs = self._run_batch([a, b])
        self.assertEqual(rcs, [0, 0])
        self.assertTrue((a / "RESULT.md").read_text().startswith("STATUS: SUCCESS T-1-a"))

    def test_prompt_line(self):
        a = ticket(self.home, "T-1-a")
        os.environ.update(BATCH_ID="B-x", BATCH_INDEX="2", BATCH_SIZE="3", BATCH_SHARED_DIR="/tmp/shared")
        try:
            line = sb.prompt_line(a)
        finally:
            for k in ("BATCH_ID", "BATCH_INDEX", "BATCH_SIZE", "BATCH_SHARED_DIR"):
                os.environ.pop(k, None)
        self.assertIn("ticket 2 of 3", line)
        self.assertIn(str(a.resolve()), line)
        self.assertEqual(sb.prompt_line(a), "")


if __name__ == "__main__":
    unittest.main()
