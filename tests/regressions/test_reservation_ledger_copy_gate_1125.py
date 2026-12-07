#!/usr/bin/env python3
"""t1392u items 4 and 6: central reservation ledger + shared findings on every discovery path,
refill diversity and weighted mix, and the pre-send copy gate.

Guards PM-011/012/026/028/057/058 (duplicate discovery) and PM-059 (outreach failure patterns)."""
from __future__ import annotations

import datetime as dt
import inspect
import json
import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

from _rt import AQ, Base, run

import source_coverage as sc

ET = sc.ET


class EntityKeys(unittest.TestCase):
    def test_same_company_collides_however_spelled(self):
        a = set(sc.entity_keys("company", "https://www.acme.com/careers"))
        b = set(sc.entity_keys("company", "Acme Inc"))
        c = set(sc.entity_keys("employer", "contact-2ed8d5f9@example.com"))
        self.assertTrue(a & b)
        self.assertTrue(a & c)
        self.assertEqual(sc.entity_keys("company", "contact-ed6bfab5@example.com"), [])

    def test_person_keys(self):
        self.assertEqual(sc.entity_keys("person", "https://www.linkedin.com/in/jane-doe/?trk=x"), ["person:li:jane-doe"])
        self.assertEqual(sc.entity_keys("person", "contact-9fb1e256@example.com"), ["person:email:contact-13556931@example.com"])

    def test_opportunity_url_canonical(self):
        a = sc.entity_keys("lead", "https://www.forum.example/t/123/")
        b = sc.entity_keys("opportunity", "http://forum.example/t/123#reply")
        self.assertEqual(a, b)

    def test_unknown_kind_rejected(self):
        with self.assertRaises(ValueError):
            sc.entity_keys("planet", "mars")


class Reservations(Base):
    def test_second_agent_blocked_until_release_or_expiry(self):
        now = dt.datetime(2026, 11, 25, 19, 0, tzinfo=ET)
        r1 = sc.reserve(self.queue, "company", "acme.com", "T-1", ttl_hours=2, now=now)
        self.assertTrue(r1["ok"])
        r2 = sc.reserve(self.queue, "company", "Acme", "T-2", now=now)
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["status"], "held-by-other")
        self.assertEqual(r2["owner"], "T-1")
        self.assertEqual(sc.reserved_by_other(self.queue, "company", "ACME LLC", agent="T-2", now=now), "T-1")
        # same agent renews
        self.assertEqual(sc.reserve(self.queue, "company", "acme.com", "T-1", ttl_hours=2, now=now)["status"], "renewed")
        # expiry frees it (crashed agent never blocks forever)
        later = now + dt.timedelta(hours=3)
        self.assertTrue(sc.reserve(self.queue, "company", "acme.com", "T-2", ttl_hours=1, now=later)["ok"])
        self.assertEqual(sc.release(self.queue, "company", "acme.com", "T-2"), 2)
        self.assertTrue(sc.reserve(self.queue, "company", "acme.com", "T-3", now=later)["ok"])

    def test_fresh_findings_are_reused_not_re_researched(self):
        now = dt.datetime(2026, 11, 25, 19, 0, tzinfo=ET)
        sc.reserve(self.queue, "person", "https://linkedin.com/in/jane-doe", "T-1", now=now)
        sc.record_findings(self.queue, "person", "https://linkedin.com/in/jane-doe", "T-1", "CTO, hiring mobile lead",
                           sources=["https://acme.com/team"], data={"sector": "fintech", "source": "wellfound"}, now=now)
        r = sc.reserve(self.queue, "person", "https://www.linkedin.com/in/jane-doe/", "T-2", now=now)
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], "fresh-findings")
        self.assertEqual(r["findings"][-1]["summary"], "CTO, hiring mobile lead")
        self.assertTrue(sc.reserve(self.queue, "person", "https://linkedin.com/in/jane-doe", "T-2", refresh=True, now=now)["ok"])
        old = now + dt.timedelta(days=sc.FINDINGS_FRESH_DAYS + 1)
        self.assertTrue(sc.reserve(self.queue, "person", "https://linkedin.com/in/jane-doe", "T-3", now=old)["ok"])
        cov = sc.recent_coverage(self.queue, days=7, now=now)
        self.assertEqual(cov["sectors"].get("fintech"), 1)
        self.assertEqual(cov["sources"].get("wellfound"), 1)

    def test_reserve_many_skips_held_and_researched(self):
        sc.reserve(self.queue, "company", "beta.io", "T-1")
        sc.record_findings(self.queue, "company", "gamma.dev", "T-1", "no roles")
        out = sc.reserve_many(self.queue, "company", ["Beta", "gamma.dev", "delta.ai"], "T-2")
        self.assertEqual(out["reserved"], ["delta.ai"])
        self.assertIn("held-by-other", out["skipped"]["Beta"])
        self.assertIn("fresh-findings", out["skipped"]["gamma.dev"])

    def test_claim_and_reserve_share_one_ledger(self):
        sc.reserve(self.queue, "company", "nevis.com", "T-A")
        out = sc.claim(self.queue, "T-B", ["Nevis", "Snapp"], kind="employer")
        self.assertEqual(out["claimed"], ["Snapp"])
        self.assertEqual(out["rejected_by"]["Nevis"], "T-A")
        r = sc.reserve(self.queue, "company", "snapp.com", "T-C")
        self.assertFalse(r["ok"])
        self.assertEqual(r["owner"], "T-B")
        lead = "https://forum.example/t/9"
        sc.claim(self.queue, "T-D", [lead], kind="lead")
        self.assertEqual(sc.reserve(self.queue, "opportunity", lead + "/", "T-E")["status"], "held-by-other")

    def test_two_concurrent_agents_race_for_the_same_entity(self):
        code = textwrap.dedent(f"""
            import sys, json
            sys.path.insert(0, {str(AQ / 'tools')!r})
            import source_coverage as sc
            r = sc.reserve({str(self.queue)!r}, "person", "contact-13556931@example.com", sys.argv[1])
            print(json.dumps(r["ok"]))
        """)
        procs = [subprocess.Popen([sys.executable, "-c", code, f"T-{i}"], stdout=subprocess.PIPE, text=True)
                 for i in range(8)]
        wins = [json.loads(p.communicate(timeout=60)[0].strip()) for p in procs]
        self.assertEqual(sum(1 for w in wins if w), 1, wins)
        data = json.loads((self.queue / sc.RES_REL).read_text())
        self.assertEqual(len([k for k in data if k == "person:email:contact-13556931@example.com"]), 1)


class DiscoveryPathsWired(Base):
    def test_funded_ats_reserves_and_shares_findings(self):
        import econ_supply as es
        sc.reserve(self.queue, "company", "Heldco", "T-SIBLING")
        saved = {n: getattr(es, n) for n in ("_fetch", "parse_funding_titles", "_probe_boards", "_route_roles",
                                            "_write_rejections", "FUND_FEEDS")}
        try:
            es.FUND_FEEDS = ["https://feed.example/rss"]
            es._fetch = lambda u, ua=None, **k: "<rss/>"
            es.parse_funding_titles = lambda x: [
                {"company": "Heldco", "amount": "$5M", "headline": "Heldco raises", "url": "https://news.example/h"},
                {"company": "Freshco", "amount": "$9M", "headline": "Freshco raises", "url": "https://news.example/f"}]
            probed = []
            es._probe_boards = lambda slug: (probed.append(slug) or ([], ""))
            es._route_roles = lambda q, roles, label, dry_run=False: {"clean": 0, "rejected": []}
            es._write_rejections = lambda *a, **k: None
            out = es.feed_funded_ats(self.queue, dry_run=False)
        finally:
            for n, v in saved.items():
                setattr(es, n, v)
        self.assertEqual(out["new_companies"], 1)
        self.assertFalse(any("heldco" in p for p in probed))
        f = sc.get_findings(self.queue, "company", "Freshco")
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["data"]["source"], "funding-news")

    def test_lead_scout_reserves_domains(self):
        import lead_scout as ls
        sc.reserve(self.queue, "company", "taken.shop", "T-SIBLING")
        saved = {n: getattr(ls, n) for n in ("Q", "HOME", "known", "dockets", "resolve")}
        try:
            ls.Q, ls.HOME = self.queue, self.home
            ls.known = lambda: (set(), set())
            ls.dockets = lambda: {"a": {"name": "A"}, "b": {"name": "B"}}
            ls.resolve = lambda d: {"domain": {"A": "taken.shop", "B": "free.shop"}[d["name"]],
                                    "email": (f"owner@{d['name'].lower()}.shop", "https://x.example/contact"),
                                    "source": "https://suitcast.example", "caption": "X V Y", "docket": "https://cl.example/1"}
            hits, _ = ls.run(10, dry=False, today="t")
        finally:
            for n, v in saved.items():
                setattr(ls, n, v)
        self.assertEqual([h["domain"] for h in hits], ["free.shop"])
        self.assertEqual(len(sc.get_findings(self.queue, "company", "free.shop")), 1)

    def test_agent_tickets_carry_the_protocol(self):
        import claude_feed as cf
        self.assertIn("source_coverage.py reserve", cf.RULES)
        self.assertIn("findings-put", cf.RULES)
        self.assertIn("never from a list taken at the start", cf.RULES)
        self.assertIn("copy_gate.py check", cf.RULES)
        tpl = (AQ / "templates" / "opportunity-sweep" / "TASK.md").read_text()
        self.assertIn("source_coverage.py reserve", tpl)


class RefillDiversityAndMix(Base):
    def test_guaranteed_streams_and_unexplored_first(self):
        import claude_feed as cf
        now = dt.datetime(2026, 11, 25, 22, 0, tzinfo=ET)
        day = now.strftime("%Y%m%d")
        have = {f"econ-decline-claude-lead-discovery-{day}-r{i:02d}" for i in range(1, 30)}
        pending = [dict(slug="verified-followup-x", score=4.5, estimate=30)]
        pending += cf._supply_decline_catalog(have, 600, now=now)
        pending.append(dict(slug=f"econ-decline-claude-lead-discovery-{day}-r30", score=3.8, estimate=30))
        self.assertTrue(any(p["slug"].startswith("econ-decline-claude-creative-networking") for p in pending))
        self.assertTrue(any(p["slug"].startswith("econ-decline-claude-independent-income") for p in pending))
        order = cf.diversify(pending, have, 300, now=now)
        self.assertEqual(len(order), len(pending))
        first_two_streams = {cf.STREAM_OF_THEME.get(cf.theme_of(o["slug"])[0] or "") for o in order[:4]}
        self.assertTrue({"networking", "independent-income"} <= first_two_streams)
        pos = {o["slug"]: i for i, o in enumerate(order)}
        lead = min(i for s, i in pos.items() if "lead-discovery" in s)
        conv = min(i for s, i in pos.items() if "conversion-analysis" in s)
        self.assertLess(conv, lead, "a theme covered 29 times in 7 days must rank below an unexplored one")
        self.assertGreater(cf.diversity_score({"slug": f"econ-decline-claude-conversion-analysis-{day}-r01", "score": 3.8}, {}),
                           cf.diversity_score({"slug": f"econ-decline-claude-lead-discovery-{day}-r40", "score": 3.8},
                                              cf.theme_counts(have, now)))

    def test_decline_catalog_does_not_starve_old_themes(self):
        import claude_feed as cf
        now = dt.datetime(2026, 11, 25, 22, 0, tzinfo=ET)
        day = now.strftime("%Y%m%d")
        have = {f"econ-decline-claude-{k}-{day}-r{i:02d}" for k, _t, _g in cf.DECLINE_THEMES
                if k not in cf.STREAM_OF_THEME for i in range(1, 80)}
        items = cf._supply_decline_catalog(have, 300, now=now)
        themes = {cf.theme_of(i["slug"])[0] for i in items}
        self.assertGreaterEqual(len(themes), 6, themes)
        self.assertIn(f"econ-decline-claude-lead-discovery-{day}-r80", {i["slug"] for i in items})

    def test_stocked_stream_work_counts_toward_the_guarantee(self):
        import claude_feed as cf
        now = dt.datetime(2026, 11, 25, 22, 0, tzinfo=ET)
        day = now.strftime("%Y%m%d")
        for i in range(1, 5):
            (self.queue / "ready" / f"T-{i}-econ-decline-claude-creative-networking-{day}-r{i:02d}").mkdir(parents=True)
        stocked = cf.ready_stream_minutes(self.queue)
        self.assertEqual(stocked.get("networking"), 120)
        pending = cf._supply_decline_catalog(set(), 300, now=now)
        order = cf.diversify(pending, set(), 240, now=now, stocked=stocked)
        self.assertNotEqual(cf.STREAM_OF_THEME.get(cf.theme_of(order[0]["slug"])[0] or ""), "networking")

    def test_decline_catalog_theme_filter(self):
        import claude_feed as cf
        items = cf._supply_decline_catalog(set(), 90, themes=["independent-income"])
        self.assertTrue(items)
        self.assertTrue(all("independent-income" in i["slug"] for i in items))


def _good_cold():
    # t1415u: reason first, no recap of the recipient's own post (the old fixture opened "Your Nov 18 post on ... said").
    body = ("Hi Dana,\n\nI'm writing to offer a one-week review of the Acme checkout retries that double charge some Android users. "
            "I build React Native payment flows and have fixed that exact retry race twice this year.\n\n"
            "I offer a one-week reliability review for $2,500 that leaves regression tests in a pull request covering the retry path. "
            "Would that help before your December release?\n\nRodney")
    return {"to": "contact-1a61cf30@example.com", "subject": "Checkout retry review - Dana", "body": body, "company": "Acme",
            "recipient": {"name": "Dana Lee", "title": "CTO", "title_source_url": "https://acme.com/about"},
            "offer": {"summary": "one-week reliability review", "price_usd": 2500},
            "facts": [{"text": "checkout retries double charge some Android users", "url": "https://acme.com/blog/retries"}],
            "when": "2026-11-25T12:00:00-05:00"}


class CopyGate(unittest.TestCase):
    def setUp(self):
        import copy_gate
        self.g = copy_gate

    def test_good_cold_passes(self):
        r = self.g.evaluate(_good_cold())
        self.assertTrue(r["passed"], r)
        self.assertGreaterEqual(r["score"], self.g.PASS_SCORE)

    def test_generic_inbox_and_unsourced_personalization_held(self):
        it = _good_cold(); it["to"] = "contact-6ca84429@example.com"
        self.assertIn("cold first touch to generic_role inbox", self.g.evaluate(it)["hard_fails"])
        it = _good_cold(); it["facts"] = [{"text": "checkout retries double charge some Android users", "url": ""}]
        self.assertFalse(self.g.evaluate(it)["passed"])
        it = _good_cold(); it["facts"][0]["url"] = "https://othercompany.io/blog"
        r = self.g.evaluate(it)
        self.assertFalse(r["passed"])
        self.assertTrue(any("does not match" in x for x in r["reasons"]))
        it = _good_cold(); it["facts"] = [{"text": "series B led by Sequoia last week", "url": "https://acme.com/news"}]
        self.assertTrue(any("not used" in x for x in self.g.evaluate(it)["reasons"]))

    def test_dash_subject_filler_and_title(self):
        it = _good_cold(); it["body"] = it["body"].replace("twice this year.", "twice this year \u2014 really.")
        self.assertIn("em or en dash in copy", self.g.evaluate(it)["hard_fails"])
        it = _good_cold(); it["subject"] = "Quick question about checkout"
        r = self.g.evaluate(it)
        self.assertIn("subject is not 'Topic - Name'", r["reasons"])
        it = _good_cold(); it["body"] = "I hope this email finds you well. " + it["body"]
        self.assertLess(self.g.evaluate(it)["components"]["no_filler"], 10)
        it = _good_cold(); it["recipient"] = {"name": "Dana Lee", "title": "Software Engineer", "title_source_url": ""}
        self.assertFalse(self.g.evaluate(it)["passed"])

    def test_followup_must_add_value_and_replies_flow(self):
        r = self.g.evaluate({"to": "contact-1c41fe90@example.com", "subject": "Recommendation swap follow-up - Brian",
                             "body": "Hi Brian,\n\nChecking back on the recommendation swap I emailed last week. Still glad to trade a mention.\n\nRodney",
                             "task": "cold-followup-20261130"})
        self.assertEqual(r["mode"], "followup")
        self.assertFalse(r["passed"])
        self.assertIn("follow-up adds no new fact or offer", r["hard_fails"])
        ok = self.g.evaluate({"to": "contact-7bf4fb31@example.com", "subject": "Re: Interview times", "body": "Tuesday at 2 works. Thanks!"})
        self.assertTrue(ok["passed"])
        bad = self.g.evaluate({"to": "contact-7bf4fb31@example.com", "subject": "Re: Interview times", "body": "Tuesday \u2013 2 PM works."})
        self.assertFalse(bad["passed"])

    def test_excluded_recipient_held_even_as_reply(self):
        r = self.g.evaluate({"to": "contact-3485ee2d@example.com", "subject": "Re: engineering contract", "body": "Sounds good."})
        self.assertFalse(r["passed"])
        r = self.g.evaluate({**_good_cold(), "to": "contact-81805d95@example.com", "company": "Company-11"})
        self.assertFalse(r["passed"])

    def test_target_score_prefers_budget_owners_and_margin(self):
        cto = self.g.target_score({"email": "contact-1a61cf30@example.com", "title": "CTO", "title_source_url": "https://acme.com/about",
                                   "offer_value_usd": 5000, "buyer_evidence_age_days": 3, "fit": 5})
        inbox = self.g.target_score({"email": "contact-9a4fba59@example.com", "offer_value_usd": 300, "fit": 3})
        self.assertEqual(cto["tier"], "A")
        self.assertGreater(cto["score"], inbox["score"] + 50)


class PolicyHook(Base):
    """The single policy entry point (tools/policy.py) holds bad outreach copy through copy_gate."""

    def _check(self, **kw):
        import policy
        act = {"kind": "email", "queue": str(self.queue), "when": "2026-11-24T12:00:00-05:00", "caller": "send_queue"}
        act.update(kw)
        return policy.check(act, log=False)

    def test_policy_quality_uses_copy_gate(self):
        g = _good_cold()
        bodies = self.queue / "send-queue-bodies"
        bodies.mkdir(parents=True, exist_ok=True)
        meta = {k: v for k, v in g.items() if k not in ("to", "subject", "body")}
        (bodies / "T-77-dana_at_acme.com.meta.json").write_text(json.dumps(meta))
        good = self._check(to=g["to"], subject=g["subject"], body=g["body"], name="Dana Lee", company="Acme")
        self.assertNotEqual(good.rule, "quality", good.reason)
        bad = self._check(to="contact-357b2733@example.com", subject="Partnership", body="Hi team, checking back on my note. Thanks.")
        self.assertEqual((bad.verdict, bad.rule), ("hold", "quality"), bad.reason)
        self.assertIn("copy gate", bad.reason)
        reply = self._check(to="contact-7bf4fb31@example.com", subject="Re: Interview times", body="Tuesday at 2 works.", reply=True)
        self.assertNotEqual(reply.rule, "quality", reply.reason)

    def test_send_queue_routes_through_policy(self):
        sys.modules.pop("send_queue", None)
        import send_queue as sq
        self.assertIn("preflight_policy(", inspect.getsource(sq.cmd_check))
        self.assertIn("preflight_policy(", inspect.getsource(sq.cmd_reserve))


if __name__ == "__main__":
    run()
