import json, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import buyer_signals as bs

REL = {"url": "https://x/1", "date": "2026-12-01", "author": "dev1", "title": "LangGraph agent stuck in a loop in production",
       "text": "Our agent fails silently and we have no evals. Can someone review our setup? Any advice welcome."}
ACC = {"url": "https://x/2", "date": "2026-12-01", "author": "dev2", "title": "How do I transition into AI engineer roles?",
       "text": "I have 6 years of experience as a backend engineer and want to move into AI. Where do I start?"}
NOISE = {"url": "https://x/3", "date": "2026-12-01", "author": "dev3", "title": "Best pizza", "text": "Looking for pizza places."}

class T(unittest.TestCase):
    def test_scoring_reliability(self):
        s = {o: (sc, w, q) for o, sc, w, q in bs.score(REL)}
        self.assertGreaterEqual(s["agent-reliability"][0], 4)
        self.assertLessEqual(len(s["agent-reliability"][2].split()), 29)
        self.assertIn(s["agent-reliability"][2], " ".join((REL["title"] + " . " + REL["text"]).split()))

    def test_scoring_accelerator(self):
        s = {o: sc for o, sc, w, q in bs.score(ACC)}
        self.assertGreaterEqual(s["accelerator"], 4)

    def test_noise_scores_zero(self):
        self.assertEqual(bs.score(NOISE), [])

    def test_accelerator_needs_ai_move(self):
        it = dict(ACC, title="Backend career", text="I have 8 years of experience and want advice on my path.")
        self.assertTrue(all(sc <= 1 for o, sc, w, q in bs.score(it) if o == "accelerator"))

    def test_dedupe_seen_and_within_batch(self):
        rows, new, st = bs.qualify([REL, dict(REL)], {"https://x/2"}, [])
        self.assertEqual(len({r["url"] for r in rows}), 1)
        self.assertEqual(st["seen"], 1)
        rows2, _, st2 = bs.qualify([ACC], {"https://x/2"}, [])
        self.assertEqual(rows2, [])
        self.assertEqual(st2["seen"], 1)

    def test_hold_list_skip(self):
        hold = bs.load_hold()
        for needle in ("company-06", "company-01", "Person-02", "formerco"):
            self.assertIn(needle, hold)
        bad = dict(REL, url="https://x/9", text=REL["text"] + " I work at Company-06.")
        rows, _, st = bs.qualify([bad], set(), hold)
        self.assertEqual(rows, [])
        self.assertEqual(st["hold"], 1)
        person = dict(REL, url="https://x/10", author="Person-02")
        self.assertEqual(bs.qualify([person], set(), hold)[0], [])

    def test_hold_word_boundary(self):
        self.assertIsNone(bs.on_hold({"title": "slated for release", "text": "", "author": ""}, ["company-02"]))

DISC_RAW = json.dumps({"data": {"search": {"nodes": [
    {"url": "https://github.com/microsoft/autogen/discussions/1", "title": "Agent loops in prod", "body": "We are looking for help: our agent is stuck in a loop in production.",
     "createdAt": "2026-12-01T10:00:00Z", "author": {"login": "u1"}, "category": {"name": "Q&A"}, "repository": {"nameWithOwner": "microsoft/autogen"}},
    {"url": "https://github.com/microsoft/autogen/discussions/2", "title": "My demo", "body": "agent demo",
     "createdAt": "2026-12-01T10:00:00Z", "author": {"login": "u2"}, "category": {"name": "Show and tell"}, "repository": {"nameWithOwner": "microsoft/autogen"}}]}}})
SAM_RAW = json.dumps({"_embedded": {"results": [{"_id": "abc123", "publishDate": "2026-12-01T20:00:00+00:00", "title": "AI agent software reliability testing services",
    "type": {"value": "Solicitation"}, "descriptions": [{"content": "Request for proposal for LLM agent reliability evaluation in production."}],
    "organizationHierarchy": [{"name": "DEPT OF TEST"}]}]}})
RSS_RAW = """<?xml version="1.0"?><rss><channel><item><title>RFP: AI chatbot reliability audit</title><link>https://city.example/bid/7</link>
<pubDate>Mon, 30 Nov 2026 12:00:00 GMT</pubDate><description>The city is looking for a vendor with a budget of $50k to audit an LLM agent in production.</description></item></channel></rss>"""
PAIN_ONLY = {"url": "https://x/20", "date": "2026-12-01", "author": "d", "title": "LangGraph agent stuck in a loop in production",
             "text": "Our agent fails silently, flaky and inconsistent, hallucinating tool calls. Unreliable."}


class NewSources(unittest.TestCase):
    def test_two_run_zero_3plus_sources_are_rotated(self):
        self.assertEqual(bs.DISABLED_SOURCES,
                         {"github", "hn", "reddit", "gh-discussions", "sam", "procurement-rss"})

    def test_discussions_qa_only(self):
        items = bs.parse_discussions(DISC_RAW)
        self.assertEqual([i["url"] for i in items], ["https://github.com/microsoft/autogen/discussions/1"])
        self.assertEqual(items[0]["source"], "gh-discussions")
        s = {o: sc for o, sc, w, q in bs.score(items[0])}
        self.assertGreaterEqual(s["agent-reliability"], 3)

    def test_sam_parse_and_score(self):
        items = bs.parse_sam(SAM_RAW)
        self.assertEqual(items[0]["url"], "https://sam.gov/opp/abc123/view")
        self.assertEqual(items[0]["date"], "2026-12-01")
        s = {o: sc for o, sc, w, q in bs.score(items[0])}
        self.assertGreaterEqual(s["agent-reliability"], 3)

    def test_rss_parse_and_score(self):
        items = bs.parse_rss(RSS_RAW)
        self.assertEqual((items[0]["url"], items[0]["date"]), ("https://city.example/bid/7", "2026-11-30"))
        s = {o: sc for o, sc, w, q in bs.score(items[0])}
        self.assertGreaterEqual(s["agent-reliability"], 3)

    def test_score_rule_pain_without_ask_capped_at_2(self):
        s = {o: sc for o, sc, w, q in bs.score(PAIN_ONLY)}
        self.assertLessEqual(s["agent-reliability"], 2)
        asked = dict(PAIN_ONLY, text=PAIN_ONLY["text"] + " We have a budget and are willing to pay a contractor.")
        self.assertGreaterEqual({o: sc for o, sc, w, q in bs.score(asked)}["agent-reliability"], 3)

    def test_every_3plus_row_has_ask_and_short_quote(self):
        for it in [REL, ACC] + bs.parse_discussions(DISC_RAW) + bs.parse_sam(SAM_RAW) + bs.parse_rss(RSS_RAW) + [PAIN_ONLY]:
            for o, sc, w, q in bs.score(it):
                self.assertLess(len(q.split()), 30)
                if sc >= 3:
                    txt = f"{it['title']} . {it['text']}"
                    self.assertTrue(bs.ASK_RE.search(txt) or bs.ASK_ACC_RE.search(txt))

    def test_no_posting_or_login_in_source(self):
        src = Path(bs.__file__).read_text().lower()
        for bad in ("method=\"post\"", "login(", "password"):
            self.assertNotIn(bad, src)


if __name__ == "__main__":
    unittest.main()
