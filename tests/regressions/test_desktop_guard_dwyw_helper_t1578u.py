"""Incident: Nov 27 2026 8:25 to 8:40 AM ET (Rodney t1578u). The Do What You Want screen-control job was parked three
times with reason=user_input right after its own click: the guard did not recognise DWYW's synthetic-input helper as
agent input. The helper name is now in the agent-helper list. Real human input must still yield.
"""
import unittest
from _rt import run
import desktop_guard as dg


class DwywHelperIsAgentInput(unittest.TestCase):
    def test_helper_process_line_is_recognised(self):
        line = "4242 /Users/x/agent-queue/projects/do-what-you-want/dwyw-macos-helper click --x 5 --y 6"
        self.assertTrue(dg._AGENT_HELPER_RE.search(line))

    def test_existing_helpers_still_recognised(self):
        for name in ("click.swift", "peekaboo", "cliclick", "osascript -e x"):
            self.assertTrue(dg._AGENT_HELPER_RE.search("1 /usr/bin/" + name), name)

    def test_unrelated_process_not_recognised(self):
        for line in ("1 /Applications/Safari.app/Contents/MacOS/Safari", "2 node dwyw.js do thing"):
            self.assertFalse(dg._AGENT_HELPER_RE.search(line), line)

    def test_real_human_input_still_yields(self):
        # No agent stamp, HID just reset after a quiet period: that is a person.
        self.assertEqual(dg.should_yield(hid_idle=0.2, prev_hid_idle=30.0, agent_age=None, critical_active=False), "yield")
        # An agent stamp older than the grace window does not hide a person.
        self.assertEqual(dg.should_yield(hid_idle=0.2, prev_hid_idle=30.0, agent_age=60.0, critical_active=False), "yield")

    def test_fresh_agent_stamp_suppresses_yield(self):
        self.assertEqual(dg.should_yield(hid_idle=0.2, prev_hid_idle=30.0, agent_age=0.5, critical_active=False), "no")


if __name__ == "__main__":
    run()
