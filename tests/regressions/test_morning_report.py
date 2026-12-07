import os, sys, tempfile, unittest, json, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import morning_report as mr

class T(unittest.TestCase):
    def test_fallback_and_facts(self):
        fx = {"finished": [{"task": "T-123-safedose-onboarding-fix", "evidence": [{"links": ["https://github.com/x/y/pull/1"]}]}]}
        txt = mr.fallback(fx)
        self.assertIn("safedose onboarding fix", txt)
        self.assertIn("pull/1", txt)
        with tempfile.TemporaryDirectory() as d:
            q = Path(d) / "agent-queue"; (q / "completed" / "T-1-x" / "evidence").mkdir(parents=True)
            (q / "completed" / "T-1-x" / "evidence" / "a.md").write_text("see https://example.com/pr/1")
            mr.Q = q
            f = mr.facts(time.time() - 3600)
        self.assertEqual(f["finished"][0]["evidence"][0]["links"], ["https://example.com/pr/1"])
        self.assertIn("finished", f)

if __name__ == "__main__":
    unittest.main()
