from pathlib import Path
import os
import unittest

ROOT = Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))
POLICY = "Shared infrastructure changes"


class SharedInfrastructurePolicyTests(unittest.TestCase):
    def test_rules_and_task_generators_publish_pr_policy(self):
        rules = (ROOT / "TASK_RULES.md").read_text()
        self.assertIn("## Shared infrastructure changes", rules)
        self.assertIn("safe_change.sh", rules)
        self.assertIn("back-ported by pull request", rules)
        for rel in (
            "tools/seed_next_queue.py",
            "templates/apply-task-rules.md",
            "templates/jobs-daily-TASK.tmpl",
        ):
            self.assertIn(POLICY, (ROOT / rel).read_text(), rel)
        self.assertIn("TASK_RULES.md", (ROOT / "AGENTS.md").read_text())


if __name__ == "__main__":
    unittest.main()
