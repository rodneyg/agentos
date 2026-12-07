"""Guardian hang Dec 6 2026: load_all caches parsed entries without stale reads."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[2] / "tools"
sys.path.insert(0, str(TOOLS))
import postmortem


class LoadCache(unittest.TestCase):
    def test_cache_returns_copies_and_reloads_after_append(self):
        with tempfile.TemporaryDirectory(prefix="postmortem-cache-") as temp:
            queue = Path(temp)
            state = queue / "state"
            state.mkdir()
            log = state / "postmortems.jsonl"
            log.write_text(json.dumps({"id": "PM-1", "status": "open"}) + "\n", encoding="utf-8")

            first = postmortem.load_all(queue)
            first[0]["status"] = "mutated"
            self.assertEqual(postmortem.load_all(queue)[0]["status"], "open")

            with log.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"id": "PM-2", "status": "open"}) + "\n")
            self.assertEqual([entry["id"] for entry in postmortem.load_all(queue)], ["PM-1", "PM-2"])


if __name__ == "__main__":
    unittest.main()
