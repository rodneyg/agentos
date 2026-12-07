#!/usr/bin/env python3
"""Tests for tools/task_handoff.py: write, prompt-line pickup, route Codex <-> Muse, secrets redacted, no deletes."""
import json, subprocess, sys, tempfile, unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import task_handoff as th  # noqa: E402


class HandoffTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name) / "T-1-write-launch-post"
        self.d.mkdir()
        (self.d / "LANE").write_text("headless\n")
        (self.d / "TASK.md").write_text("# Draft the SafeDose launch post\n\nWrite a 300 word post.\n")
        (self.d / "CHECKPOINT.md").write_text("- outline done\n- intro drafted in draft.md\n- Next: write body and CTA\n")
        (self.d / "draft.md").write_text("intro")
        (self.d / "codex.log").write_text("working...\napi_key=sk-abcdefghijklmnopqrstuvwxyz\nstream disconnected\n")
        subprocess.run(["git", "init", "-q", "-b", "feat/post", str(self.d / "repo")], check=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_write_and_render(self):
        h = th.write(self.d, "codex", "stall 20 min")
        md = (self.d / "HANDOFF.md").read_text()
        for part in ("## Goal", "Draft the SafeDose launch post", "## Done so far", "intro drafted", "## Current state",
                     "## Next step", "write body and CTA", "## Files touched", "draft.md", "## Branch", "feat/post"):
            self.assertIn(part, md)
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz", md)
        self.assertEqual(h["to"], "muse")  # writing task -> Muse
        self.assertEqual(h["branch"], "feat/post")

    def test_prompt_line_marks_pickup(self):
        th.write(self.d, "codex", "stall", to="codex")
        line = th.prompt_line(self.d, "codex")
        self.assertIn("RESUME FROM HANDOFF", line)
        self.assertIn("HANDOFF.md", line)
        self.assertEqual(th.load(self.d)["picked_up_by"][0]["tool"], "codex")
        th.resolve(self.d)
        self.assertEqual(th.prompt_line(self.d, "codex"), "")

    def test_route_to_muse_and_back_keeps_backups(self):
        th.write(self.d, "codex", "stall")
        th.route(self.d, "muse")
        self.assertEqual((self.d / "LANE").read_text().strip(), "screen")
        self.assertEqual((self.d / "PLAYBOOK").read_text().strip(), "muse-writing.md")
        self.assertEqual((self.d / "LANE.original").read_text().strip(), "headless")
        self.assertEqual(th.tool_of(self.d), "muse")
        th.write(self.d, "muse", "muse stalled")
        th.route(self.d, "codex")
        self.assertEqual((self.d / "LANE").read_text().strip(), "headless")
        self.assertFalse((self.d / "PLAYBOOK").exists())
        self.assertTrue(list(self.d.glob("PLAYBOOK.muse-handoff-*")))
        self.assertTrue(list(self.d.glob("HANDOFF.md.bak-*")))
        self.assertEqual(len(th.load(self.d)["chain"]), 2)

    def test_cli_stall_route(self):
        out = subprocess.run([sys.executable, str(TOOLS / "task_handoff.py"), "stall", str(self.d), "--from", "codex",
                              "--reason", "no output 30 min", "--route"], capture_output=True, text=True, check=True).stdout
        r = json.loads(out)
        self.assertEqual((r["to"], r["lane"]), ("muse", "screen"))

    def test_non_writing_codex_goes_to_codex(self):
        (self.d / "TASK.md").write_text("Fix the failing CI build in the repo.\n")
        d2 = Path(self.tmp.name) / "T-2-fix-ci"
        d2.mkdir()
        (d2 / "TASK.md").write_text("Fix the failing CI build.\n")
        self.assertEqual(th.write(d2, "codex", "x")["to"], "codex")


if __name__ == "__main__":
    unittest.main()
