"""Incident: Nov 21 2026 the discovery pipeline ran dry (backlog about 0.3h, then 4 minutes)
while agents sat idle. Root causes found in the Mini's own data: every discover_expand source
was one fixed endpoint deduped by URL forever, so all 10 sources were 'exhausted (resting)';
hn-buying tickets were 7 of 7 skip and launch-list submissions 14 of 14 Blocked with nothing
feeding those outcomes back; job tickets were 14-22% fit. Fix: tools/opportunity_engine.py,
a Grok-free registry of source families with rotating arms, snowball growth, evidence
scoring with kill checks, outcome feedback, content dedupe with expiry, and a qualified
backlog staged only toward coverage.
"""
import json
import time
from pathlib import Path
from _rt import Base, run
import opportunity_engine as oe

NOW = time.time()
ISO_RECENT = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 2 * 86400))


def fake_get(payloads):
    def get(url):
        for key, val in payloads.items():
            if key in url:
                return val
        raise RuntimeError(f"unexpected url {url}")
    return get


GH_JOBS = {"jobs": [
    {"title": "Senior iOS Engineer", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/1",
     "location": {"name": "Remote - US"}, "updated_at": ISO_RECENT},
    {"title": "Senior iOS Engineer", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/1?gh_src=x2",
     "location": {"name": "Remote - US"}, "updated_at": ISO_RECENT},
    {"title": "Staff AI Engineer", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/2",
     "location": {"name": "Remote (UK)"}, "updated_at": ISO_RECENT},
    {"title": "Engineering Manager, Mobile", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/3",
     "location": {"name": "Remote"}, "updated_at": ISO_RECENT},
    {"title": "Senior Full Stack Engineer", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/4",
     "location": {"name": "Remote"}, "updated_at": ISO_RECENT},
]}


def opp(kind="pain", **kw):
    base = dict(source="hn-pain", family="hn-pain", kind=kind, title="Ask: tool for iOS app review analytics",
                url="https://news.ycombinator.com/item?id=1", company="", posted=NOW - 86400,
                text="I am looking for a tool to track App Store reviews for my iOS app, I would pay for it.",
                evidence=["https://news.ycombinator.com/item?id=1"], signals={"points": 20, "comments": 9})
    base.update(kw)
    if base["source"] == "hn-pain":
        base["signals"] = dict(base["signals"], ask=base["signals"].get("ask", base["text"]))
    return base


class KillChecks(Base):
    def test_kill_checks_reject_with_reasons(self):
        self.assertEqual(oe.kill_reason(opp()), "")
        self.assertIn("excluded", oe.kill_reason(opp(text="We at Company-01 need a tool, I would pay")))
        self.assertNotIn("excluded", oe.kill_reason(opp(text="We at Company-11 need a tool, I would pay")) or "")
        self.assertEqual(oe.kill_reason(opp(posted=None)), "no source date")
        self.assertIn("stale", oe.kill_reason(opp(posted=NOW - 60 * 86400)))
        self.assertIn("temporary", oe.kill_reason(opp(text="I need a tool because GitHub outage today, I'd pay")))
        self.assertIn("solved", oe.kill_reason(opp(text="I need a tool for this. Edit: solved, there's a setting")))
        self.assertIn("maker launch", oe.kill_reason(opp(title="Show HN: my tool", text="I was looking for a tool")))
        self.assertTrue(oe.kill_reason(opp(text="People generally are looking for a tool for this")))
        self.assertIn("existing named tool", oe.kill_reason(opp(text="I want an alternative to Notion for notes")))
        self.assertEqual(oe.kill_reason(opp(text="I want an alternative to Notion for our workflow, it is too expensive for us")), "")

    def test_bounty_spam_crypto_cheats_and_tiny_amounts_are_killed(self):
        b = dict(kind="bounty", source="gh-bounty", family="gh-bounty", url="https://github.com/o/r/issues/1")
        self.assertIn("farm", oe.kill_reason(opp(title="o/r: Propuesta: Risk layer", text="bounty $500", **b,
                                                 signals={"amount": 500})))
        self.assertIn("farm", oe.kill_reason(opp(title="o/r: [Wave 3: 2 x $20 USDC]", text="bounty $20", **b,
                                                 signals={"amount": 20})))
        self.assertIn("farm", oe.kill_reason(opp(title="o/r: module to hide active mouse from PUBG anti-cheat",
                                                 text="Bounty ($400)", **b, signals={"amount": 400})))
        self.assertIn("$50", oe.kill_reason(opp(title="o/r: fix parser", text="bounty $10 algora", **b,
                                                signals={"amount": 10})))
        self.assertEqual(oe.kill_reason(opp(title="o/r: fix parser crash", text="algora bounty $300 for the fix", **b,
                                            signals={"amount": 300})), "")

    def test_roles_need_senior_fit_and_us_remote(self):
        self.assertTrue(oe._role_ok("Senior iOS Engineer", "Remote - US"))
        self.assertTrue(oe._role_ok("Staff AI Engineer", "Remote", True))
        self.assertFalse(oe._role_ok("Staff AI Engineer", "Remote (UK)"))
        self.assertFalse(oe._role_ok("Senior C++/iOS Engineer", "Sweden, UK remote", True))
        self.assertFalse(oe._role_ok("Engineering Manager, Mobile", "Remote"))
        self.assertFalse(oe._role_ok("iOS Engineer", "Remote"))  # not senior
        self.assertFalse(oe._role_ok("Senior iOS Engineer", "New York, NY"))  # onsite
        self.assertTrue(oe._role_ok("Senior iOS Engineer", "Remote - Austin, TX"))


class RotationAndFeedback(Base):
    def test_zero_yield_arm_backs_off_and_yielding_arm_returns_sooner(self):
        a = {"family": "remote-api", "query": "jobicy:ios", "runs": 1, "qualified": 0, "zero_streak": 0}
        oe.reschedule(a, 0, NOW)
        first = a["next_due"] - NOW
        oe.reschedule(a, 0, NOW)
        second = a["next_due"] - NOW
        self.assertGreater(second, first)
        self.assertLessEqual(second, oe.MAX_COOLDOWN)
        oe.reschedule(a, 3, NOW)
        self.assertEqual(a["zero_streak"], 0)
        self.assertLess(a["next_due"] - NOW, first)

    def test_round_robin_keeps_every_family_in_rotation(self):
        st = {}
        oe.ensure_arms(st, {f"greenhouse:co{i}" for i in range(300)})
        picked = oe.pick_arms(st, NOW, 12, {})
        fams = {st["arms"][k]["family"] for k in picked}
        self.assertGreaterEqual(len(fams), 5, fams)  # 300 company boards cannot crowd out other sources

    def test_fit_role_promotes_company_board_and_lead_lines_harvest(self):
        d = self.home / "T-100-opp-roles"
        (d / "evidence").mkdir(parents=True)
        (d / "evidence" / "roles.tsv").write_text(
            "url\tdecision\treason\nhttps://jobs.ashbyhq.com/newco/abc\tfit\tsenior ios remote\n")
        (d / "RESULT.md").write_text("STATUS: SUCCESS\nOpportunity: clinic asks for an iOS intake app "
                                     "https://news.ycombinator.com/item?id=77\n")
        st = {}
        slugs, leads = oe.harvest(self.queue, self.home, st)
        self.assertIn("ashby:newco|fit", slugs)
        oe.ensure_arms(st, slugs)
        self.assertEqual(st["arms"]["ats|ashby:newco"]["origin"], "fit")
        self.assertEqual([l["url"] for l in leads], ["https://news.ycombinator.com/item?id=77"])

    def test_outcomes_graded_from_evidence_raise_the_bar_for_a_missing_source(self):
        for i in range(8):
            d = self.home / f"T-20{i}-opp-pain"
            (d / "evidence").mkdir(parents=True)
            (d / "TASK.md").write_text("Source: opportunity_engine.hn-pain. Overnight top-up\n")
            (d / "evidence" / "decision.md").write_text("Decision: skip, not a buyer\n")
            (d / "RESULT.md").write_text("STATUS: SUCCESS\n")  # agent SUCCESS is not a good outcome
        outc = oe.outcomes(self.home)
        self.assertEqual(outc["hn-pain"]["bad"], 8)
        prec = oe.precision("hn-pain", ["hn-pain"], outc)
        self.assertLess(prec, 0.2)
        o = opp(signals={"points": 0, "comments": 0},
                text="I am looking for a tool to track reviews for my iOS app, I would pay for it.")
        ok_good, _, sc = oe.qualify(o, 0.7, NOW)
        ok_bad, why, _ = oe.qualify(o, prec, NOW)
        self.assertTrue(oe.QUALIFY_MIN <= sc["total"] < oe.QUALIFY_MIN + 0.12, sc)
        self.assertTrue(ok_good)
        self.assertFalse(ok_bad, why)  # a source that keeps missing must clear a higher bar


class EndToEnd(Base):
    def _run(self, **kw):
        payloads = {"boards-api.greenhouse.io/v1/boards/acme": GH_JOBS}
        payloads.update(kw.pop("payloads", {}))
        st = {"arms": {"ats|greenhouse:acme": {"family": "ats", "query": "greenhouse:acme", "runs": 0,
                                                 "qualified": 0, "zero_streak": 0, "next_due": 0}}}
        oe.save_json(oe.p_state(self.queue), st)
        n = iter(range(91000, 92000))
        return oe.run(self.queue, home=self.home, get=fake_get(payloads), gh=lambda a: {"items": []},
                      max_arms=1, now=NOW, only_arms=["ats|greenhouse:acme"], alloc_fn=lambda k: [next(n) for _ in range(k)], **kw)

    def test_live_shape_run_stages_qualified_roles_with_evidence_and_dedupes_by_content(self):
        (self.queue / "funnels" / "inputs").mkdir(parents=True)
        (self.queue / "funnels" / "inputs" / "jobs.csv").write_text(
            "Company,Role,URL\nacme,Senior Full Stack Engineer,https://example.com/old\n")
        res = self._run()
        self.assertEqual(res["qualified"], 1, res)  # dup URL variant, UK, manager, already-applied all dropped
        self.assertEqual(len(res["staged"]), 1)
        folder = next((self.queue / "next-queue").glob("T-91000-*"))
        task = (folder / "TASK.md").read_text()
        self.assertIn("Source: opportunity_engine.ats-greenhouse", task)
        self.assertIn("https://job-boards.greenhouse.io/acme/jobs/1", task)
        self.assertIn("score", task)
        self.assertIn("jobs/1", (folder / "VERIFY.sh").read_text())
        led = oe.load_ledger(self.queue)
        self.assertTrue(any(r["state"] == "staged" and r["task"] == "T-91000" for r in led.values()))
        y = oe.p_yield(self.queue).read_text().splitlines()
        self.assertEqual(len(y), 2)
        # second run, same content under a new URL: not staged again (content fingerprint, 30-day TTL)
        GH_JOBS["jobs"].append({"title": "Senior iOS Engineer (Remote)",
                                "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/99",
                                "location": {"name": "Remote - US"}, "updated_at": ISO_RECENT})
        res2 = self._run()
        GH_JOBS["jobs"].pop()
        self.assertEqual(res2["staged"], [])

    def test_rejected_items_become_eligible_again_after_expiry(self):
        led = {"abc": {"first": "x", "epoch": NOW - 15 * 86400, "source": "s", "kind": "pain", "state": "rejected",
                       "score": "0.4", "task": "", "url": "u", "title": "t", "reason": "r"}}
        self.assertFalse(oe.blocked_by_ledger(led, "abc", NOW))
        led["abc"]["state"] = "staged"
        self.assertTrue(oe.blocked_by_ledger(led, "abc", NOW))

    def test_no_staging_without_dispatch_on_and_backlog_is_kept(self):
        (self.queue / "DISPATCH_ON").unlink()
        res = self._run()
        self.assertEqual(res["staged"], [])
        self.assertGreaterEqual(res["backlog"], 1)
        self.assertEqual(list((self.queue / "next-queue").glob("T-*")), [])

    def test_source_error_is_recorded_not_fatal(self):
        def boom(url):
            raise RuntimeError("HTTP Error 403")
        st = {"arms": {"ats|greenhouse:acme": {"family": "ats", "query": "greenhouse:acme", "runs": 0,
                                                 "qualified": 0, "zero_streak": 0, "next_due": 0}}}
        oe.save_json(oe.p_state(self.queue), st)
        res = oe.run(self.queue, home=self.home, get=boom, gh=lambda a: {}, max_arms=1, now=NOW, stage=False,
                     only_arms=["ats|greenhouse:acme"])
        self.assertIn("403", res["yields"][0]["error"])
        st = oe.load_json(oe.p_state(self.queue), {})
        self.assertGreater(st["arms"]["ats|greenhouse:acme"]["next_due"], NOW)


class SourceDetails(Base):
    def test_algora_amount_read_from_bot_comment(self):
        item = {"title": "Fix crash in parser", "labels": [{"name": "💎 Bounty"}], "body": "Steps to reproduce",
                "repository_url": "https://api.github.com/repos/acme/lib", "number": 7, "created_at": ISO_RECENT,
                "html_url": "https://github.com/acme/lib/issues/7", "comments": 1}

        def gh(args):
            if "search/issues" in args:
                return {"items": [item]}
            return [{"body": "## 💎 $250 bounty • Acme\nSteps to solve: algora"}]
        got = oe.fetch_gh_bounty('label:"💎 Bounty" state:open is:issue', {"gh": gh})
        self.assertEqual(got[0]["signals"]["amount"], 250.0)
        self.assertEqual(oe.kill_reason(got[0]), "")

    def test_appstore_only_real_competitors_and_feature_complaints(self):
        recent = time.strftime("%Y-%m-%dT%H:%M:%S-07:00", time.localtime(NOW - 3 * 86400))

        def review(r, title, body):
            return {"im:rating": {"label": str(r)}, "title": {"label": title}, "content": {"label": body},
                    "updated": {"label": recent}}
        payloads = {
            "itunes.apple.com/search": {"results": [
                {"trackId": 1, "trackName": "Peptide Calc", "trackViewUrl": "https://apps.apple.com/app/id1"},
                {"trackId": 3, "trackName": "GLP-1 Tracker for Pets", "trackViewUrl": "https://apps.apple.com/app/id3"},
                {"trackId": 2, "trackName": "Medical Dictionary", "primaryGenreName": "Reference",
                 "trackViewUrl": "https://apps.apple.com/app/id2"}]},
            "id=1/": {"feed": {"entry": [review(1, "No units", "It doesn't show units to draw anymore"),
                                         review(2, "Missing", "I wish it had a reminder for my next dose"),
                                         review(5, "Great", "love it")]}},
            "id=2/": {"feed": {"entry": [review(1, "bad", "doesn't work"), review(1, "bad", "can't search")]}},
        }
        got = oe.fetch_appstore("peptide calculator", {"get": fake_get(payloads)})
        self.assertEqual([g["company"] for g in got], ["Peptide Calc"])
        self.assertEqual(got[0]["signals"]["complaints"], 2)

    def test_stream_cap_limits_pr_tickets_per_run(self):
        specs = [{"stream": "product", "score": 3 - i * 0.1, "slug": f"g{i}"} for i in range(5)]
        specs += [{"stream": "revenue", "score": 2.0, "slug": "b"}]
        out = oe.interleave(specs, 16)
        self.assertEqual(sum(1 for s in out if s["stream"] == "product"), 2)
        self.assertEqual(len(out), 3)
        busy = oe.interleave(specs, 16, {"product": 3})
        self.assertEqual(sum(1 for s in busy if s["stream"] == "product"), 0)  # 3 already outstanding

    def test_outstanding_counts_unfinished_engine_tickets(self):
        (self.queue / "ready" / "T-1-opp-gap-injectly").mkdir(parents=True)
        done = self.home / "T-2-opp-gap-optipin"
        done.mkdir()
        (done / "RESULT.md").write_text("STATUS: SUCCESS\n")
        (self.home / "T-3-opp-buyer-x").mkdir()
        self.assertEqual(oe.outstanding(self.queue, self.home), {"product": 1, "revenue": 1})


class HnPainPrecision(Base):
    def _hits(self, text, title="Some news story"):
        return {"hits": [{"objectID": "9", "comment_text": text, "story_title": title, "story_id": 5,
                          "created_at_i": int(NOW - 3600), "author": "a"}]}

    def test_debate_comments_using_the_phrase_are_rejected(self):
        for text in ("Most people are willing to pay for convenience, that's the bear case for AI.",
                     "I wish there was more of it, but in my experience most regulators are slow.",
                     "If the SaaS model is dead, who is willing to pay for software at all?"):
            arm = "willing to pay" if "willing" in text else "wish there was"
            got = oe.fetch_hn_pain(arm, {"get": lambda url, t=text: self._hits(t)})
            o = got[0]
            self.assertTrue(oe.kill_reason(o), (text, o["signals"]))

    def test_first_person_on_topic_ask_survives(self):
        text = ("We run a small clinic. We are looking for a tool that reminds patients about injection sites. "
                "We are willing to pay for an iOS app that does this well.")
        got = oe.fetch_hn_pain("willing to pay", {"get": lambda url: self._hits(text, "Ask HN: patient tools")})
        self.assertEqual(oe.kill_reason(got[0]), "")


class BacklogRecheck(Base):
    def test_backlog_items_failing_new_rules_are_dropped_before_staging(self):
        bad = {"source": "hn-pain", "family": "hn-pain", "kind": "pain", "title": "Italy fines Meta",
               "url": "https://news.ycombinator.com/item?id=50499510", "company": "", "posted": NOW - 86400,
               "text": "I wish there was more of it, but regulators are slow.", "evidence": [], "signals": {},
               "fp": "deadbeef", "found": NOW - 600, "score": {"total": 0.56}}
        oe.save_json(oe.p_backlog(self.queue), {"deadbeef": bad})
        oe.save_json(oe.p_state(self.queue), {"arms": {}})
        res = oe.run(self.queue, home=self.home, get=lambda u: {}, gh=lambda a: {}, max_arms=0, now=NOW,
                     only_arms=["none"], alloc_fn=lambda k: list(range(93000, 93000 + k)))
        self.assertEqual(res["staged"], [])
        self.assertEqual(oe.load_json(oe.p_backlog(self.queue), {}), {})


class YcSnowball(Base):
    def test_yc_hiring_remote_companies_become_probe_arms_and_probe_finds_board(self):
        yc = [{"slug": "acme", "name": "Acme", "regions": ["United States of America", "Remote"], "status": "Active"},
              {"slug": "euco", "name": "EuCo", "regions": ["Germany", "Europe"], "status": "Active"},
              {"slug": "company-04", "name": "Company-04", "regions": ["Remote"], "status": "Active"}]
        slugs = oe.yc_probe_slugs(self.queue, fake_get({"yc-oss.github.io": yc}), NOW)
        self.assertEqual(slugs, {"probe:acme"})

        def get(url):
            if "ashbyhq.com" in url:
                raise RuntimeError("HTTP Error 404")
            return GH_JOBS
        ctx = {"get": get}
        got = oe.fetch_ats("probe:acme", ctx)
        self.assertTrue(got)
        self.assertEqual(ctx["probe_hits"]["probe:acme"], "greenhouse:acme")

    def test_probe_with_no_board_backs_off_exponentially(self):
        with self.assertRaises(RuntimeError):
            oe.fetch_ats("probe:nobody", {"get": lambda u: (_ for _ in ()).throw(RuntimeError("404"))})
        a = {"family": "ats", "zero_streak": 0}
        oe.reschedule(a, 0, NOW, error=True)
        d1 = a["next_due"] - NOW
        oe.reschedule(a, 0, NOW, error=True)
        self.assertGreater(a["next_due"] - NOW, d1)


if __name__ == "__main__":
    run()
