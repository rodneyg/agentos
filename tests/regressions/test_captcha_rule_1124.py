"""Nov 24 2026: Rodney's rule is "Do not bypass CAPTCHAs, authentication checks, or security controls." Old lessons
said "click it and retry" and "captcha retries ... without asking", and the Dots handoff said "please solve it and
submit". Consolidated: one plain checkbox click, no solvers, no retries, no puzzle workarounds, otherwise escalate."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import Base  # noqa: E402


class CaptchaRule(Base):
    def read(self, rel):
        return (self.queue / rel).read_text(errors="ignore") if (self.queue / rel).exists() else \
            (Path(self._old_home) / "agent-queue" / rel).read_text(errors="ignore")

    def test_dots_handoff_text(self):
        sys.modules.pop("handoff_runner", None)
        import handoff_runner
        src = Path(handoff_runner.__file__).read_text()
        self.assertNotIn("solve it and submit", src)
        self.assertIn("CAPTCHA-FOR-RODNEY", src)
        self.assertIn("click it once", src)
        stager = (Path(handoff_runner.__file__).parent / "apply_stager.py").read_text()
        self.assertNotIn("Dots clears them", stager)

    def test_rules_and_lessons(self):
        root = Path(__import__("handoff_runner").__file__).resolve().parent.parent
        rules = (root / "TASK_RULES.md").read_text()
        self.assertIn("Do not bypass CAPTCHAs, authentication checks, or security controls.", rules)
        self.assertIn("No solver services, no repeated retries, no puzzle-solving", rules)
        lessons = (root / "LESSONS.md").read_text()
        self.assertNotIn("Click it and retry; block only", lessons.replace('"Click it and retry; block only', ""))
        self.assertIn('"captcha retries" is removed', lessons)
        self.assertNotIn("Clears Ashby CAPTCHAs.", (root / "playbooks" / "agent-handoff.md").read_text())


if __name__ == "__main__":
    unittest.main(verbosity=1)
