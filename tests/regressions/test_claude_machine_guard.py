"""Machine-pressure guard for the Claude lane (Rodney 2026-11-24 12:55 ET).

Local Claude jobs must not freeze the Mini: 10 GiB disk floor, load and
memory throttles, and a concurrent local cap. Cloud parts belong on CI.
"""
from pathlib import Path
from _rt import Base, run
import claude_machine_guard as g


class ClaudeMachineGuard(Base):
    def test_disk_under_10_gib_throttles(self):
        code, why = g.evaluate(self.queue, load=0.2, free_gib=9.4, mem_pct=40.0, live=0)
        self.assertEqual(code, 3)
        self.assertIn("10 GiB", why)

    def test_hard_load_throttles(self):
        # ncpu is the real machine; ratio uses that. Force a huge load.
        code, why = g.evaluate(self.queue, load=(g.ncpu() * 2.0), free_gib=20.0, mem_pct=40.0, live=0)
        self.assertEqual(code, 3)
        self.assertIn("hard throttle", why)

    def test_cap_blocks_when_live_at_limit(self):
        (self.queue / "CLAUDE_CAP").write_text("3\n")
        code, why = g.evaluate(self.queue, load=0.2, free_gib=20.0, mem_pct=40.0, live=3)
        self.assertEqual(code, 3)
        self.assertIn("concurrent cap 3", why)

    def test_healthy_machine_allows(self):
        (self.queue / "CLAUDE_CAP").write_text("3\n")
        code, why = g.evaluate(self.queue, load=0.2, free_gib=20.0, mem_pct=40.0, live=1)
        self.assertEqual(code, 0)
        self.assertIn("ok", why)

    def test_wrapper_and_rules_name_the_split(self):
        from _rt import AQ
        sh = (AQ / "claude.sh").read_text(encoding="utf-8")
        self.assertIn("claude_machine_guard.py", sh)
        self.assertIn("taskpolicy", sh)
        self.assertIn("nice", sh)
        rules = (AQ / "TASK_RULES.md").read_text(encoding="utf-8")
        self.assertIn("Cloud parts run remotely", rules)
        self.assertIn("must not freeze", rules.lower())


if __name__ == "__main__":
    run()
