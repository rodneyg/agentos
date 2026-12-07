import sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import demand_log as d


class DemandLogTest(unittest.TestCase):
    def setUp(self):
        self.q = tempfile.mkdtemp()

    def test_add_update_query(self):
        r = d.add(self.q, action="Draft reply", why="warm intro", owner="Chief of Staff",
                  target="John, Starpilot", channel="email", status="drafted", followup_due="2026-11-25")
        self.assertTrue(r["id"].startswith("D-"))
        d.add(self.q, action="Send ADA email", why="sued store", owner="Rodney", target="Baronfig",
              channel="email")
        d.update(r["id"], self.q, status="sent", result="sent 3:30 PM")
        self.assertEqual(len(d.latest(self.q)), 2)
        sent = d.query(self.q, status="sent")
        self.assertEqual([x["target"] for x in sent], ["John, Starpilot"])
        self.assertEqual(len(d.query(self.q, owner="rodney")), 1)
        self.assertEqual(len(d.query(self.q, due_before="2026-11-30")), 1)

    def test_validation(self):
        with self.assertRaises(ValueError):
            d.add(self.q, action="x", why="y", owner="z", target="t", channel="c", status="bogus")
        with self.assertRaises(ValueError):
            d.add(self.q, action="x", why="", owner="z", target="t", channel="c")


if __name__ == "__main__":
    unittest.main()
