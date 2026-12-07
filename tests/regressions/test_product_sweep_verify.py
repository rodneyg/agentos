"""A product-sweep SUCCESS with a zero-test-suite reading must verify.

T-10407 was marked BLOCKED because verify_system required fix.tsv or report.tsv
on SUCCESS. The ticket asked for a test-suite reading and evidence/test.log, and
said not to invent tests. A log that records a missing test script is a valid
successful reading.
"""
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
import sys

TOOLS = Path("~/agent-queue/tools")
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
import seed_next_queue as seed


class ProductSweepVerify(unittest.TestCase):
    def _run(self, folder: Path) -> subprocess.CompletedProcess:
        script = folder / "VERIFY.sh"
        script.write_text(seed.verify_system())
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        return subprocess.run(["bash", str(script)], cwd=str(folder), capture_output=True, text=True)

    def test_success_with_test_log_and_no_fix_passes(self):
        with tempfile.TemporaryDirectory() as raw:
            d = Path(raw)
            (d / "evidence").mkdir()
            (d / "RESULT.md").write_text(
                "STATUS: SUCCESS\n\n"
                "Zero tests ran. The default branch has no test script or test files.\n\n"
                "## How we verified\n"
                "- npm test reported a missing test script.\n"
                "- The GitHub tree confirmed no test files.\n"
            )
            (d / "evidence" / "test.log").write_text("npm error Missing script: test\n")
            out = self._run(d)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertIn("PASS", out.stdout)

    def test_success_without_test_log_or_report_fails(self):
        with tempfile.TemporaryDirectory() as raw:
            d = Path(raw)
            (d / "evidence").mkdir()
            (d / "RESULT.md").write_text(
                "STATUS: SUCCESS\n\n## How we verified\n- none\n"
            )
            out = self._run(d)
            self.assertNotEqual(out.returncode, 0, out.stdout + out.stderr)


if __name__ == "__main__":
    unittest.main()
