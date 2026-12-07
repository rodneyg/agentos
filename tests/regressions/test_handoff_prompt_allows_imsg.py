#!/usr/bin/env python3
"""Regression (t1140u part 7, Nov 22 2026): headless agent-handoff tickets must be allowed to use imsg tools.

The runner prompt's "no Messages" made T-10031, T-11664 and T-11873 write BLOCKED with no Instinct/Dots batch
sent, so applications only moved when Grok sent the handoff by hand (T-11705).
"""
import subprocess
import tempfile
import unittest
from pathlib import Path

Q = Path.home() / "agent-queue"
BASE = "This is a HEADLESS job: no screen, no Chrome GUI, no computer-use, no Messages. Isolation: rest."


def adjust(folder: Path) -> str:
    return subprocess.run(["bash", "-c", f'. "{Q}/tools/handoff_prompt.sh"; handoff_prompt_adjust "$1" "$2"', "x",
                           str(folder), BASE], capture_output=True, text=True, check=True).stdout


class HandoffPrompt(unittest.TestCase):
    def test_handoff_slug_gets_narrow_exception(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "T-11873-handoff-instinct-apply-1122-1112"
            d.mkdir()
            out = adjust(d)
            self.assertIn("AUTHORIZED AGENT HANDOFF", out)
            self.assertIn("imsg_send.sh", out)
            self.assertNotIn("no Messages.", out)
            self.assertIn("Isolation: rest.", out)

    def test_task_md_rule_triggers(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "T-1-dots-morning-packs"
            d.mkdir()
            (d / "TASK.md").write_text("This handoff is allowed by the standing Mini handoff rule.")
            self.assertIn("AUTHORIZED AGENT HANDOFF", adjust(d))

    def test_ordinary_ticket_unchanged(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "T-2-pr-ci-triage"
            d.mkdir()
            (d / "TASK.md").write_text("Fix CI.")
            self.assertEqual(adjust(d), BASE)

    def test_headless_sources_it(self):
        self.assertIn("handoff_prompt_adjust", (Q / "headless.sh").read_text())


if __name__ == "__main__":
    unittest.main()
