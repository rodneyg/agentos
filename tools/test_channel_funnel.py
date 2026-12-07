#!/usr/bin/env python3
"""Tests for tools/channel_funnel.py (t1499u). Run: python3 tools/test_channel_funnel.py"""
import datetime as dt, json, os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import channel_funnel as cf

ET = cf.ET
NOW = dt.datetime(2026, 11, 30, 12, tzinfo=ET)
HDR = "date_et\tproduct\tchannel\taction_type\tstatus\tlive_url\tticket_id\towner_agent\tcost\tresult_metrics\tnotes\tsource\tlog_key\n"


def queue(rows):
    d = Path(tempfile.mkdtemp())
    (d / "distribution-log.tsv").write_text(HDR + "".join("\t".join(r) + "\n" for r in rows))
    return d


def row(when, ref, status="live", product="Vouch"):
    return [when, product, "X", "reply", status, "https://x.com/rg2official/status/1", "T-1", "LL", "", "",
            f"link https://vouch.exampleowner.com/?utm_source=x&ref={ref}", "", "k"]


class T(unittest.TestCase):
    def test_link_and_ref(self):
        self.assertEqual(cf.make_link("vouch", "x", "Mac Mini!", "1127"),
                         "https://vouch.exampleowner.com/?utm_source=x&ref=x-1127-mac-mini")
        self.assertEqual(cf.make_link("screenhawk", "awesome-list", "a", "1127"),
                         "https://screenhawk.exampleowner.com/?utm_source=awesome_chrome&ref=awesome-list-1127-a")
        self.assertTrue(len(cf.make_ref("community", "x" * 80, "1127")) <= 48)
        with self.assertRaises(ValueError):
            cf.make_ref("linkedin", "a")
        self.assertEqual(cf.channel_of("awesome-list-1127-a"), "awesome-list")

    def test_rule_expand_replace_wait(self):
        q = queue([row("2026-11-27 10:00", "x-1127-a"), row("2026-11-27 10:00", "reddit-1127-b"),
                   row("2026-11-29 20:00", "hn-1129-c"), row("2026-11-27 10:00", "x-1127-z", status="draft")])
        stats = {"events": {}, "refFunnel": [
            {"ref": "x-1127-a", "visitors": 5, "storeClickers": 1, "demoSuccesses": 0, "linkedInstalls": 0, "activations": 0, "repeat7d": 0},
            {"ref": "reddit-1127-b", "visitors": 9, "storeClickers": 0, "linkedInstalls": 0, "activations": 0, "repeat7d": 0},
            {"ref": "test-1126-trace", "visitors": 1, "storeClickers": 1, "linkedInstalls": 1, "activations": 1, "repeat7d": 0},
        ]}
        card = cf.build(q, NOW, vouch=(stats, ""))
        v = {r["ref"]: r["verdict"] for r in card["refs"]}
        self.assertEqual(v["x-1127-a"], "EXPAND")
        self.assertEqual(v["reddit-1127-b"], "REPLACE")
        self.assertTrue(v["hn-1129-c"].startswith("WAIT"))
        self.assertNotIn("test-1126-trace", v)       # internal tests never count
        self.assertNotIn("x-1127-z", v)              # drafts are not posts
        self.assertEqual(card["channels"]["x"]["verdict"], "EXPAND")
        self.assertEqual(card["channels"]["reddit"]["verdict"], "REPLACE")
        self.assertIn("EXPAND", cf.text(card)); self.assertIn("| x |", cf.markdown(card))

    def test_unknown_when_vouch_unreadable(self):
        card = cf.build(queue([row("2026-11-27 10:00", "x-1127-a")]), NOW, vouch=(None, "Vouch stats token missing"))
        r = card["refs"][0]
        self.assertIsNone(r["visitors"]); self.assertEqual(r["verdict"], "WAIT (no data)")
        self.assertIn("unknown", cf.text(card))

    def test_legacy_src_and_alltime_shape(self):
        r = row("2026-11-27 10:00", "x")
        r[10] = "D02 reply https://vouch.exampleowner.com/?src=vouch_d02"
        stats = {"events": {}, "refFunnel": [{"ref": "vouch-d02", "allTime": {"ref": "vouch-d02", "visitors": 2,
                 "storeClickers": 1, "demoSuccesses": 0, "linkedInstalls": 0, "activations": 0, "repeat7d": 0}, "last7Days": {}}]}
        card = cf.build(queue([r]), NOW, vouch=(stats, ""))
        got = {x["ref"]: x for x in card["refs"]}["vouch-d02"]
        self.assertEqual(got["channel"], "x")
        self.assertEqual(got["visitors"], 2)
        self.assertEqual(got["verdict"], "EXPAND")


if __name__ == "__main__":
    unittest.main()
