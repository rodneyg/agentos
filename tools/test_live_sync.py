#!/usr/bin/env python3
"""Regression: live_sync detects stale live copies and applies main without losing owner values."""
import sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import live_sync as ls

ENV = {"AQ_OWNER_DOMAIN": "real.test", "AQ_OWNER_EMAIL": "me@real.test"}


def tree(texts):
    d = Path(tempfile.mkdtemp())
    for rel, t in texts.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(t, encoding="utf-8")
    return d


class LiveSync(unittest.TestCase):
    def setUp(self):
        body = "url=https://x.exampleowner.com\nmail=owner@example.com\nfix=1\n"
        self.main = tree({f: body for f in ls.FILES})
        self.live = tree({f: "url=https://x.real.test\nmail=me@real.test\nfix=0\n" for f in ls.FILES})

    def test_detects_stale_live(self):
        self.assertEqual(sorted(ls.drifted(self.main, self.live, ENV)), sorted(ls.FILES))

    def test_apply_keeps_owner_values_and_backs_up(self):
        ls.apply(self.main, self.live, ENV)
        t = (self.live / ls.FILES[0]).read_text()
        self.assertIn("fix=1", t); self.assertIn("me@real.test", t); self.assertNotIn("example.com", t)
        self.assertEqual(ls.drifted(self.main, self.live, ENV), [])
        self.assertTrue(list((self.live / "tools").glob("funnels.py.bak-*-live-sync")))

    def test_apply_refuses_without_owner_env(self):
        with self.assertRaises(SystemExit):
            ls.apply(self.main, self.live, {})

    def test_wrong_live_root_is_not_drift(self):
        self.assertEqual(ls.main(["check", "--main", str(self.main), "--live", str(self.live / "tools")]), 2)
        self.assertEqual(ls.main(["apply", "--main", str(self.main), "--live", str(self.live / "tools")]), 2)
        self.assertEqual(ls.main(["check", "--main", str(self.main), "--live", str(self.live)]), 1)


if __name__ == "__main__":
    unittest.main()
