#!/usr/bin/env python3
"""Offline tests for tools/route_advisor.py and tools/learning_bridge.py (t2210u areas 2+3). Temp queue only."""
import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import learning_bridge as lb  # noqa: E402
import route_advisor as ra  # noqa: E402
try:
    import self_recovery as sr  # noqa: E402
except ImportError:  # the public export may not carry self_recovery.py yet
    sr = None


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.q = Path(self.tmp.name)
        (self.q / "state").mkdir()
        (self.q / "state" / "postmortems.jsonl").write_text("")
        subprocess.run([sys.executable, str(HERE / "delegation_log.py"), "--queue", str(self.q), "migrate"], capture_output=True)

    def tearDown(self):
        self.tmp.cleanup()

    def ladder(self, cls):
        if sr is None:
            self.skipTest("self_recovery.py not present")
        return [dict(name=r.name, lane=r.lane, brief=r.brief, backoff=r.backoff) for r in sr.LADDERS[cls]]

    def test_no_history_keeps_static(self):
        txt = "computer-use browser host reported unavailable, no browsers"
        out = ra.order_ladder("BROWSER_HOST", txt, self.ladder("BROWSER_HOST"), self.q)
        self.assertEqual([r["name"] for r in out], [r.name for r in sr.LADDERS["BROWSER_HOST"]])

    def test_seed_changes_browser_host_ladder(self):
        lb.seed(self.q)
        txt = "COS-290: computer-use browser host reported unavailable, no browsers listed"
        out = ra.order_ladder("BROWSER_HOST", txt, self.ladder("BROWSER_HOST"), self.q)
        self.assertTrue(out[0]["name"].startswith("lesson-PM-"), out[0])
        self.assertEqual(out[-1]["name"], "computer-use-claude-code")

    def test_seed_demotes_isolated_retry_for_slack_modal(self):
        lb.seed(self.q)
        txt = "slack cleanup archive channel; Slack Pro promo modal in the isolated profile"
        out = ra.order_ladder("MODAL", txt, self.ladder("MODAL"), self.q)
        self.assertEqual(out[0]["name"], "dismiss-in-everyday-chrome")
        self.assertEqual(out[-1]["name"], "dismiss-and-retry")

    def test_advise_google_signin_prefers_applescript(self):
        lb.seed(self.q)
        res = ra.advise("Sign up with Continue with Google on a new site", "account/signup", "Codex|isolated agent browser", self.q)
        self.assertEqual(res["chosen"]["family"], "chrome-applescript")
        self.assertIn("isolated-browser", res["avoid"])

    def test_squire_keeps_instinct_adds_fallback_and_readback(self):
        lb.seed(self.q)
        res = ra.advise("Book haircut on Squire, pay pre-approved usual price", "booking/appointment",
                        "Instinct|Squire via iMessage handoff", self.q)
        self.assertEqual(res["chosen"]["bot"], "Instinct")
        self.assertIn("chrome-applescript", res["fallbacks"])
        self.assertIn("read-back", res["authorization"])

    def test_unapproved_money_stays_with_rodney(self):
        res = ra.advise("Purchase a new domain", "purchase", "Codex|regular Chrome", self.q)
        self.assertIn("stays with Rodney", res["authorization"])

    def test_ordered_rungs_frozen_per_incident(self):
        if sr is None:
            self.skipTest("self_recovery.py not present")
        lb.seed(self.q)
        inc = {}
        f = dict(evidence="browser host unavailable, no browsers", dir=str(self.q))
        a = ra.ordered_rungs(self.q, "BROWSER_HOST", f, inc, sr.LADDERS["BROWSER_HOST"], sr.Rung)
        b = ra.ordered_rungs(self.q, "BROWSER_HOST", dict(evidence="something else", dir=str(self.q)), inc,
                             sr.LADDERS["BROWSER_HOST"], sr.Rung)
        self.assertEqual([r.name for r in a], [r.name for r in b])

    def test_bridge_idempotent(self):
        (self.q / "state" / "hitmiss.jsonl").write_text(json.dumps(dict(kind="miss", rule="Write the Board at create", note="drift 23 percent", agent="x")) + "\n")
        r1 = lb.sync(self.q)
        r2 = lb.sync(self.q)
        self.assertEqual(r1["hitmiss"], 1)
        self.assertEqual(r2["hitmiss"], 0)
        lb.seed(self.q)
        self.assertTrue(all(": already PM-" in line for line in lb.seed(self.q)))  # a second seed writes nothing


if __name__ == "__main__":
    unittest.main()
