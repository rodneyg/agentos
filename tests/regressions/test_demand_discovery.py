"""Incident class: demand discovery that repeats the same dead queries, re-counts the same threads, or
advances an opportunity with no product fit, no buyer path, or a saturated market (Workstream 5,
t1466u, Nov 26 2026: hn-pain 0 of 236 and gh-bounty 6 of 612 staged, 0 attempted). Guard:
demand_discovery dedupes by url, rejects saturated and no-fit items with a reason, qualifies a
product match, stages at most one ticket per day, and widens rotation after a 'less' verdict.
Fixture fetcher only, no network.
"""
import json
from _rt import Base, run
import demand_discovery as dd

HITS = {
    "AI generated": [{"objectID": "1", "title": "Don't post generated/AI-edited comments. HN is for conversation between humans",
                      "points": 4229, "num_comments": 1628, "created_at": "2026-11-20T00:00:00Z", "url": ""}],
    "reddit": [{"objectID": "2", "title": "Best time to post on Reddit, by subreddit", "points": 300,
                "num_comments": 120, "created_at": "2026-11-20T00:00:00Z", "url": ""}],
    "privacy": [{"objectID": "3", "title": "Ask HN: Which TV do you recommend for privacy?", "points": 733,
                 "num_comments": 885, "created_at": "2026-11-20T00:00:00Z", "url": ""}],
}


def fake_get(url):
    for k, v in HITS.items():
        if "query=" + k.replace(" ", "+") + "&" in url:
            return {"hits": v}
    return {"hits": []}


class DemandDiscovery(Base):
    def test_judge_and_dedupe_and_one_ticket(self):
        r1 = dd.run(self.queue, home=self.home, get=fake_get)
        self.assertEqual(r1["evidence"], 3)
        rows = dd.read_log(self.queue)
        q = [r for r in rows if r["type"] == "qualified"]
        rj = {r["url"]: r["reason"] for r in rows if r["type"] == "rejected"}
        self.assertEqual([x["product"] for x in q], ["vouch"])
        self.assertIn("saturated", rj["https://news.ycombinator.com/item?id=2"])
        self.assertIn("no product or skills fit", rj["https://news.ycombinator.com/item?id=3"])
        self.assertTrue(r1["staged"])
        staged = list((self.queue / "ready").glob("T-*-demand-qualify-*"))
        self.assertEqual(len(staged), 1)
        t = (staged[0] / "TASK.md").read_text()
        self.assertNotIn("\u2014", t)
        self.assertNotIn("\u2013", t)
        r2 = dd.run(self.queue, home=self.home, get=fake_get)
        self.assertEqual(r2["evidence"], 0)
        self.assertIsNone(r2["staged"])
        self.assertEqual(len(list((self.queue / "ready").glob("T-*-demand-qualify-*"))), 1)

    def test_less_verdict_widens_rotation(self):
        dd.append(self.queue, [{"type": "verdict", "ts_et": dd.now_et(), "verdict": "less"},
                               {"type": "evidence", "ts_et": dd.now_et(), "url": "x"}])
        dd.run(self.queue, home=self.home, get=lambda u: {"hits": []}, stage=False)
        m = [r for r in dd.read_log(self.queue) if r["type"] == "metrics"][-1]
        self.assertEqual(m["width"], dd.ROTATE * 2)
        v = [r for r in dd.read_log(self.queue) if r["type"] == "verdict"][-1]
        self.assertEqual(v["verdict"], "less")

    def test_network_error_is_not_fatal(self):
        def boom(u):
            raise OSError("down")
        r = dd.run(self.queue, home=self.home, get=boom, stage=False)
        self.assertGreater(r["errors"], 0)
        self.assertEqual(r["evidence"], 0)


if __name__ == "__main__":
    run()
