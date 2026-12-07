"""Guardian hang Dec 6 2026: load_all must not re-parse the log on every call."""
import json, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import postmortem


class LoadCache(unittest.TestCase):
    def test_cache_hits_and_invalidates(self):
        with tempfile.TemporaryDirectory() as d:
            q = Path(d)
            (q / "state").mkdir()
            p = postmortem.log_path(q)
            p.write_text(json.dumps({"id": "PM-1", "status": "open"}) + "\n")
            a = postmortem.load_all(q)
            a[0]["status"] = "mutated"
            self.assertEqual(postmortem.load_all(q)[0]["status"], "open")  # copies, cache intact
            calls = []
            orig = postmortem._read_lines
            postmortem._read_lines = lambda path: calls.append(1) or orig(path)
            try:
                for _ in range(50):
                    postmortem.load_latest(q, shared=True)
                self.assertEqual(len(calls), 0)  # served from cache
                with p.open("a") as fh:
                    fh.write(json.dumps({"id": "PM-2", "status": "open"}) + "\n")
                self.assertEqual(len(postmortem.load_all(q)), 2)  # appended file re-read
                self.assertEqual(len(calls), 1)
            finally:
                postmortem._read_lines = orig


if __name__ == "__main__":
    unittest.main()
