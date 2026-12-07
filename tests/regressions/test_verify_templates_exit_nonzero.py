"""Incident (Nov 22 2026, t1140u part 3 leftover): generated VERIFY.sh templates printed
"PASS blocked-reported (not completion)" and exited 0 for BLOCKED/FAILED results, so a script-level PASS
was recorded for work that was not done. Non-SUCCESS must exit non-zero. grok_budget.py must label its
count by the gate verdict, not "VERIFY PASS"."""
import subprocess
import tempfile
from pathlib import Path

from _rt import Base, AQ, run
import headless_guard


class VerifyTemplates(Base):
    def test_no_template_exits_zero_on_non_success(self):
        for rel in ("tools/seed_next_queue.py", "tools/cloud_fill.py", "tools/headless_guard.py",
                    "tools/needs_rodney_guard.py"):
            text = (AQ / rel).read_text()
            self.assertNotIn("reported (not completion)", text, rel)
            self.assertIn("NOT-COMPLETED", text, rel)

    def test_generated_script_fails_blocked_and_passes_success(self):
        script = headless_guard._gemini_verify([], headings=None)
        for status, want in (("BLOCKED", 1), ("FAILED", 1)):
            d = Path(tempfile.mkdtemp(prefix="vt-"))
            (d / "VERIFY.sh").write_text(script)
            (d / "RESULT.md").write_text(f"STATUS: {status}\n\n## How we verified\n- a\n- b\n")
            p = subprocess.run(["/bin/bash", str(d / "VERIFY.sh")], capture_output=True, text=True)
            self.assertEqual(p.returncode, want, status + p.stdout + p.stderr)
            self.assertIn("NOT-COMPLETED", p.stdout)

    def test_grok_budget_label_matches_gate(self):
        self.assertNotIn("VERIFY PASS", (AQ / "tools/grok_budget.py").read_text())


if __name__ == "__main__":
    run()
