"""Incident t1166u (Nov 23 2026): T-12608 submitted 0 of 4 live Greenhouse roles because submit-greenhouse.mjs routed
them to screen solely for posting age, while apply-auto tickets forbid age-only skips and age is not one of
Rodney's application requirements. The runner's freshness self-test now expects age never to block."""
import shutil
import subprocess
import unittest
from pathlib import Path


class NoAgeScreen(unittest.TestCase):
    def test_self_test(self):
        node = shutil.which("node") or "/opt/homebrew/bin/node"
        flow = Path.home() / "playwright-flows" / "submit-greenhouse.mjs"
        out = subprocess.run([node, str(flow), "--self-test-freshness"], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("old but live: age never blocks", out.stdout)
        self.assertNotIn("freshness window", flow.read_text())


if __name__ == "__main__":
    unittest.main()
