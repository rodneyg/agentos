"""Incident: Nov 21 2026 the 9:30 PM top-up dry run predicted about 1 job. Trace: every pool it read
(TOPUP.md, lessons, tasks, failures, discover) was an internal list already staged within the 36h
slug dedupe, and the opportunity engine's live results never reached it. Rodney (t1105u): "An
exhausted search strategy is not an exhausted opportunity market." Fix: tools/discovery_strategies.py
gives every search a stable strategy ID with a ledger (yield TSV columns strategy, dup, reasons),
generates materially different strategies when a family's yield declines, bounds exploration by
evidence instead of a retry count, never blacklists, turns low coverage into a coverage
investigation, and queues a daily Discovery Strategies summary through google_outbox.
"""
import json
import time
from pathlib import Path
from _rt import Base, run
import opportunity_engine as oe
import discovery_strategies as ds

NOW = time.time()

def opp(kind="buying", **kw):
    base = dict(source="hn-freelance", family="hn-freelance", kind=kind,
                title="SEEKING FREELANCER: iOS work",
                url="https://news.ycombinator.com/item?id=9", company="Acme",
                posted=NOW - 86400, text="SEEKING FREELANCER: I need an iOS engineer.",
                evidence=["https://news.ycombinator.com/item?id=9"], signals={"direct": True})
    base.update(kw)
    return base



def yrow(q, fam, arm, qualified, epoch, strategy="", dup=0, reasons=""):
    p = oe.p_yield(q)
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_text("when_et\tepoch\tfamily\tarm\tfetched\tnew\tqualified\tsecs\terror\tstrategy\tdup\treasons\n")
    with p.open("a") as fh:
        fh.write(f"x\t{epoch:.0f}\t{fam}\t{arm}\t10\t5\t{qualified}\t1.0\t\t{strategy}\t{dup}\t{reasons}\n")


class StrategyIds(Base):
    def test_every_arm_maps_to_a_stable_strategy(self):
        self.assertEqual(ds.strategy_of("ats|probe:acme", {"family": "ats", "query": "probe:acme"}), "DS-ATS-YC")
        self.assertEqual(ds.strategy_of("ats|ashby:x", {"family": "ats", "query": "ashby:x", "origin": "hn"}), "DS-ATS-HN")
        self.assertEqual(ds.strategy_of("ats|ashby:x", {"family": "ats", "query": "ashby:x", "origin": "fit"}), "DS-ATS-FIT")
        self.assertEqual(ds.strategy_of("ats|ashby:x", {"family": "ats", "query": "ashby:x", "origin": "history"}),
                         "DS-ATS-PIPELINE")
        self.assertEqual(ds.strategy_of("hn-freelance|seeking-freelancer", None), "DS-HN-FREELANCE")
        self.assertEqual(ds.strategy_of("hn-freelance|who-is-hiring-contract", None), "DS-HN-CONTRACT")
        self.assertEqual(ds.strategy_of("harvest|leads", None), "DS-HARVEST")
        self.assertEqual(ds.strategy_of("hn-pain|x::clinic", {"family": "hn-pain", "strategy": "DS-HN-PAIN-ADJ"}),
                         "DS-HN-PAIN-ADJ")
        self.assertEqual(ds.strategy_from_source("ats-ashby"), "DS-ATS-PIPELINE")
        self.assertEqual(ds.strategy_from_source("remote-jobicy"), "DS-JOB-AGG")
        for sid in ("DS-JOB-AGG", "DS-HN-PAIN", "DS-GH-BOUNTY", "DS-APPSTORE-GAPS"):
            self.assertIn(sid, ds.META)

    def test_generated_pain_arm_searches_phrase_with_topic(self):
        seen = []

        def get(url):
            seen.append(url)
            return {"hits": [{"objectID": "5", "comment_text": "Our clinic is drowning. I am looking for a tool to "
                              "handle patient intake scheduling, would pay for it.", "created_at_i": int(NOW) - 3600,
                              "author": "a", "story_title": "Ask HN: clinic software"}]}
        got = oe.fetch_hn_pain("looking for a tool::clinic", {"get": get})
        self.assertIn("%22looking%20for%20a%20tool%22%20clinic", seen[0])
        self.assertTrue(got[0]["signals"]["ask"])
        self.assertEqual(oe.kill_reason(got[0], NOW), "")


class Adaptive(Base):
    def test_decline_generates_materially_different_strategies_bounded_by_evidence(self):
        for i in range(6):
            yrow(self.queue, "hn-pain", f"hn-pain|p{i}", 0, NOW - 3600 * (i + 1))
        rows = ds.read_yield(self.queue)
        dec, why = ds.family_declining(rows, "hn-pain", NOW)
        self.assertTrue(dec, why)
        st = {"arms": {}}
        added = ds.evolve(st, rows, {}, NOW)
        fams = {a["family"] for a in added}
        self.assertEqual(fams, {"hn-pain"})
        self.assertEqual({a["strategy"] for a in added}, {"DS-HN-PAIN-PRODUCT", "DS-HN-PAIN-ADJ"})
        self.assertEqual(len({a["query"].split("::")[1] for a in added}), len(added))  # all different topics
        # untested generated arms block more generation (test before generating again)
        st["arms"]["hn-pain|extra"] = {"family": "hn-pain", "origin": "generated", "runs": 0}
        self.assertEqual(ds.evolve(st, rows, {}, NOW + 60), [])
        # 12 tested, 0 wins: diminishing returns slows to 1 per 12h but never stops
        st["arms"] = {f"hn-pain|g{i}": {"family": "hn-pain", "origin": "generated", "runs": 2, "qualified": 0}
                      for i in range(12)}
        st["generator"]["hn-pain"]["last_epoch"] = NOW
        self.assertEqual(ds.evolve(st, rows, {}, NOW + 3600), [])
        self.assertEqual(len(ds.evolve(st, rows, {}, NOW + 13 * 3600)), 1)

    def test_winning_generated_arm_is_promoted_and_steady_family_is_left_alone(self):
        for i in range(6):
            yrow(self.queue, "appstore-gaps", f"appstore-gaps|a{i}", 1, NOW - 3600 * (i + 1))
        rows = ds.read_yield(self.queue)
        st = {"arms": {"appstore-gaps|x": {"family": "appstore-gaps", "origin": "generated", "runs": 1, "qualified": 2}}}
        self.assertEqual(ds.evolve(st, rows, {}, NOW), [])
        self.assertTrue(st["arms"]["appstore-gaps|x"]["promoted"])

    def test_never_blacklisted_rules_change_and_new_thread_revisit(self):
        st = {"arms": {"hn-pain|x": {"family": "hn-pain", "qualified": 0, "next_due": NOW + 6 * 86400},
                       "ats|greenhouse:y": {"family": "ats", "qualified": 0, "next_due": NOW + 6 * 86400},
                       "hn-freelance|seeking-freelancer": {"family": "hn-freelance", "next_due": NOW + 86400}}}
        n = ds.revisit_on_change(st, NOW, hn_thread_id="123")
        self.assertEqual(st["arms"]["hn-pain|x"]["next_due"], NOW)
        self.assertGreater(st["arms"]["ats|greenhouse:y"]["next_due"], NOW)  # 1,000+ boards keep their cooldown
        self.assertEqual(st["arms"]["hn-freelance|seeking-freelancer"]["next_due"], NOW)
        self.assertGreaterEqual(n, 2)
        self.assertEqual(ds.revisit_on_change(st, NOW), 0)
        a = {"family": "hn-pain", "zero_streak": 40}
        oe.reschedule(a, 0, NOW)
        self.assertLessEqual(a["next_due"] - NOW, oe.MAX_COOLDOWN)


class LedgerAndCoverage(Base):
    def test_run_records_strategy_duplicates_and_reasons_and_investigates_low_coverage(self):
        iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 86400))
        jobs = {"jobs": [{"title": "Senior iOS Engineer", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/1",
                          "location": {"name": "Remote - US"}, "updated_at": iso},
                         {"title": "Engineering Manager", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/3",
                          "location": {"name": "Remote"}, "updated_at": iso}]}
        st = {"arms": {"ats|greenhouse:acme": {"family": "ats", "query": "greenhouse:acme", "runs": 0, "qualified": 0,
                                                "zero_streak": 0, "next_due": 0, "origin": "hn"}}}
        oe.save_json(oe.p_state(self.queue), st)

        def get(url):
            if "greenhouse" in url:
                return jobs
            raise RuntimeError("HTTP Error 404")
        res = oe.run(self.queue, home=self.home, get=get, gh=lambda a: {"items": []}, max_arms=1, now=NOW, stage=False,
                     budget_sec=20)
        self.assertTrue(res["investigating"])
        self.assertGreaterEqual(res["arms_run"], 1)
        rows = ds.read_yield(self.queue)
        r = [x for x in rows if x["arm"] == "ats|greenhouse:acme"][0]
        self.assertEqual(r["strategy"], "DS-ATS-HN")
        self.assertEqual((r["new"], r["dup"]), (1, 0))
        led = oe.load_ledger(self.queue)
        self.assertTrue(all(v["strategy"] for v in led.values()))
        cov = json.loads((self.queue / "dispatch" / "discovery-coverage.json").read_text())
        self.assertIn("not a no-work verdict", cov["conclusion"])
        self.assertIn("DS-ATS-HN", cov["searched_24h_by_strategy"])
        # second run: the same content is a duplicate, counted as such
        st = oe.load_json(oe.p_state(self.queue), {})
        st["arms"]["ats|greenhouse:acme"]["next_due"] = 0
        oe.save_json(oe.p_state(self.queue), st)
        oe.run(self.queue, home=self.home, get=get, gh=lambda a: {"items": []}, max_arms=1, now=NOW + 60, stage=False,
               only_arms=["ats|greenhouse:acme"])
        r2 = [x for x in ds.read_yield(self.queue) if x["arm"] == "ats|greenhouse:acme"][-1]
        self.assertGreaterEqual(r2["dup"], 1)
        self.assertIn("dup-known", r2["reasons"])

    def test_strategy_cli_with_no_matching_arm_runs_nothing(self):
        oe.save_json(oe.p_state(self.queue), {"arms": {}})
        res = oe.run(self.queue, home=self.home, get=lambda u: {}, gh=lambda a: {}, now=NOW, stage=False,
                     only_arms=["none"])
        self.assertEqual(res["arms_run"], 0)


class TopupCoordination(Base):
    def test_item_already_staged_by_the_topup_is_not_staged_again(self):
        item = {"source": "appstore-gaps", "family": "appstore-gaps", "kind": "product-gap",
                "title": "PeptideKit: complaints", "url": "https://apps.apple.com/us/app/id1", "company": "Peptide Tracker - PeptideKit",
                "text": "History lost after update, cannot export logs", "posted": NOW - 86400,
                "evidence": ["https://apps.apple.com/us/app/id1"], "signals": {"complaints": 3}, "found": NOW, "fp": "fpx"}
        item["score"] = oe.score(item, NOW)
        slug = oe.build_specs([item])[0]["slug"]
        (self.home / f"T-90000-{slug}").mkdir()
        oe.save_json(oe.p_backlog(self.queue), {"fpx": item})
        oe.save_json(oe.p_state(self.queue), {"arms": {}})
        res = oe.run(self.queue, home=self.home, get=lambda u: {}, gh=lambda a: {}, now=NOW, only_arms=["none"],
                     alloc_fn=lambda k: list(range(93000, 93000 + k)))
        self.assertEqual(res["staged"], [])
        self.assertEqual(res["backlog"], 0)
        self.assertEqual(list((self.queue / "next-queue").glob("T-93*")), [])


class DailySummary(Base):
    def test_summary_table_and_outbox_op_once_per_day_after_evening(self):
        yrow(self.queue, "hn-pain", "hn-pain|a", 2, NOW - 600, "DS-HN-PAIN", 1, "dup-known:1;not first-person:3")
        yrow(self.queue, "gh-bounty", "gh-bounty|b", 0, NOW - 500, "DS-GH-BOUNTY", 0, "bounty farm:5")
        yrow(self.queue, "gh-bounty", "gh-bounty|c", 0, NOW - 400, "DS-GH-BOUNTY", 0, "bounty farm:4")
        yrow(self.queue, "gh-bounty", "gh-bounty|d", 0, NOW - 300, "DS-GH-BOUNTY", 0, "bounty farm:2")
        led = {"f1": {"epoch": NOW - 100, "state": "staged", "strategy": "DS-HN-PAIN", "title": "t"},
               "f2": {"epoch": NOW - 100, "state": "qualified", "strategy": "DS-HN-PAIN", "title": "t"}}
        d = self.home / "T-10200-opp-pain-x"
        (d / "evidence").mkdir(parents=True)
        (d / "TASK.md").write_text("Source: opportunity_engine.hn-pain\nStrategy: DS-HN-PAIN\n")
        (d / "RESULT.md").write_text("STATUS: DONE\n")
        table = ds.strategy_table(self.queue, self.home, led, {}, NOW)
        top = table[0]
        self.assertEqual(top["id"], "DS-HN-PAIN")
        self.assertEqual((top["unique_qualified"], top["staged"], top["dup"], top["done"]), (2, 1, 1, 1))
        bounty = [t for t in table if t["id"] == "DS-GH-BOUNTY"][0]
        self.assertEqual(bounty["trend"], "failed today")
        self.assertIn("bounty farm 11", bounty["top_rejections"])
        ops = []
        evening = ds.now_et(NOW).replace(hour=21, minute=0).timestamp()
        morning = ds.now_et(NOW).replace(hour=9, minute=0).timestamp()
        st = {}
        self.assertIsNone(ds.queue_daily_summary(self.queue, self.home, led, st, morning, enqueue=lambda q, o: ops.append(o)))
        op = ds.queue_daily_summary(self.queue, self.home, led, st, evening, enqueue=lambda q, o: ops.append(o))
        self.assertEqual(op["kind"], "sheet_values")
        self.assertEqual(op["spreadsheet_id"], ds.PROOF_SHEET)
        self.assertTrue(op["key"].startswith("proof-sheet:"))
        self.assertEqual(op["range"], "'Discovery Strategies'!A1:K80")
        self.assertEqual(len(op["values"]), 80)
        self.assertTrue(all(len(r) == 11 for r in op["values"]))
        flat = json.dumps(op["values"])
        for label in ("1. Most qualified", "2. New strategies tested", "3. Declined or failed",
                      "4. What the system learned", "5. Tomorrow's priorities"):
            self.assertIn(label, flat)
        self.assertNotIn("\\u2014", flat)
        self.assertIsNone(ds.queue_daily_summary(self.queue, self.home, led, st, evening + 60,
                                                 enqueue=lambda q, o: ops.append(o)))
        self.assertEqual(len(ops), 1)
        self.assertTrue((self.queue / "funnels" / "discovery-strategies-daily.tsv").exists())

    def test_op_is_accepted_by_google_outbox(self):
        import google_outbox
        led = {}
        yrow(self.queue, "hn-pain", "hn-pain|a", 1, NOW - 600, "DS-HN-PAIN")
        op = ds.queue_daily_summary(self.queue, self.home, led, {}, NOW, force=True)
        self.assertTrue(any(r.get("key") == "proof-sheet:discovery-strategies" for r in google_outbox.pending(self.queue)))
        self.assertEqual(op["kind"], "sheet_values")



class BudgetSignal(Base):
    def test_hn_freelancer_without_budget_is_killed_t10111(self):
        no_budget = opp(kind="buying", source="hn-freelance", family="hn-freelance",
                        title="SEEKING FREELANCER: iOS engineer for an app",
                        text="SEEKING FREELANCER: I need an iOS engineer to build an app. Remote US.")
        self.assertIn("budget signal", oe.kill_reason(no_budget, NOW))
        ok, why, sc = oe.qualify(no_budget, 0.5, NOW)
        self.assertFalse(ok)
        self.assertIn("budget signal", why)
        with_budget = opp(kind="buying", source="hn-contract", family="hn-freelance",
                          title="Native | Founding Builder-in-Residence | 3-month contract, $3,000-6,000/month",
                          text="SEEKING FREELANCER: We need a Native Founding Builder-in-Residence for our iOS app. 3-month contract, $3,000-6,000/month. Remote.")
        self.assertEqual(oe.kill_reason(with_budget, NOW), "")
        ok, why, sc = oe.qualify(with_budget, 0.5, NOW)
        self.assertTrue(ok, why)


class Relationships(Base):
    def test_gmail_inbound_becomes_a_draft_and_cos30_and_instinct_are_deduped(self):
        (self.queue / "funnels" / "inputs").mkdir(parents=True)
        (self.queue / "funnels" / "inputs" / "gmail-relationship-threads.json").write_text(
            json.dumps({"threads": [
                {"thread_id": "abc123", "subject": "Re: Congrats on Yotpo", "last_from": "contact-f266faed@example.com",
                 "last_inbound": True, "last_at": NOW - 3600, "snippet": "Thanks, lets find a time next week",
                 "url": "https://mail.google.com/mail/u/0/#inbox/abc123"},
                {"thread_id": "skipme", "subject": "Re: already drafted", "last_from": "contact-1f1cecd2@example.com",
                 "last_inbound": True, "url": "https://example.com/already"}
            ]}))
        (self.queue / "handoffs").mkdir(parents=True)
        (self.queue / "handoffs" / "buying-signal-drafts.tsv").write_text(
            "task_id\turl\tdecision\treason\nT-1\thttps://example.com/already\tskip\tx\n")
        (self.queue / "linkedin-instinct-staged.tsv").write_text(
            "staged_at_et\ttask_id\tconversation_key\tperson\tcompany\tsource\tlink\tstatus\n"
            "t\tT-9116\tlinkedin:thread-1\tPerson-32\tCompany-12\tLinkedIn\t"
            "https://www.linkedin.com/messaging/thread/1\tcovered-by-inbox-sweep\n"
            "t\t\tlinkedin:thread-2\tAda Doe\tAcme\tLinkedIn\thttps://www.linkedin.com/messaging/thread/2\tpending\n")
        # COS-30 followup already exists for a slug; fetcher should not crash if plan_followups is absent
        (self.home / "T-90001-followup-pr-refresh-demo").mkdir()
        (self.home / "T-90001-followup-pr-refresh-demo" / "TASK.md").write_text("followup key followup:demo\n")
        got = oe.fetch_relationships("gmail-threads", {"queue": self.queue, "home": self.home, "now": NOW})
        urls = {o["url"] for o in got}
        self.assertIn("https://mail.google.com/mail/u/0/#inbox/abc123", urls)
        self.assertNotIn("https://example.com/already", urls)
        self.assertTrue(all(o["family"] == "relationships" for o in got))
        li = oe.fetch_relationships("linkedin-logged", {"queue": self.queue, "home": self.home, "now": NOW})
        li_urls = {o["url"] for o in li}
        self.assertIn("https://www.linkedin.com/messaging/thread/2", li_urls)
        self.assertNotIn("https://www.linkedin.com/messaging/thread/1", li_urls)
        # tickets are draft-only
        for o in got + li:
            o["score"] = oe.score(o, NOW)
        specs = oe.build_specs(got + li)
        self.assertTrue(specs)
        blob = " ".join((sp.get("title") or "") + " " + (sp.get("extra") or "") + " " + (sp.get("outcome") or "") + " " + (sp.get("body") or "") for sp in specs).lower()
        self.assertTrue(all("do not send" in (sp.get("title") or "").lower() for sp in specs), [sp.get("title") for sp in specs])
        self.assertIn("do not post", blob)


class MergePaceCap(Base):
    def test_safedose_cap_rises_only_when_recent_merges_are_clean(self):
        for i, num in enumerate(("632", "633")):
            d = self.home / f"T-1012{i}-opp-gap-demo{i}"
            (d / "evidence").mkdir(parents=True)
            (d / "evidence" / "fix.md").write_text(f"https://github.com/rodneyg/SafeDose/pull/{num}\nAlready opened.\n")
        import datetime as dt
        merged = dt.datetime.fromtimestamp(NOW - 3600, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        def gh_clean(args):
            num = args[-1].rsplit("/", 1)[-1]
            return {"number": int(num), "merged_at": merged, "state": "closed", "mergeable": True,
                    "html_url": f"https://github.com/rodneyg/SafeDose/pull/{num}"}

        def gh_conflict(args):
            return {"number": 1, "merged_at": None, "state": "open", "mergeable": False,
                    "mergeable_state": "dirty", "html_url": "https://github.com/rodneyg/SafeDose/pull/1"}

        self.assertEqual(oe.product_outstanding_cap(self.home, gh=gh_clean, now=NOW), 5)
        self.assertEqual(oe.product_outstanding_cap(self.home, gh=gh_conflict, now=NOW), 3)
        self.assertEqual(oe.product_outstanding_cap(self.home, gh=lambda a: (_ for _ in ()).throw(RuntimeError("no")), now=NOW), 3)


class DownstreamAttribution(Base):
    def test_jobs_sheet_dist_log_and_merged_pr_join_to_strategy(self):
        (self.queue / "funnels" / "inputs").mkdir(parents=True)
        (self.queue / "funnels" / "inputs" / "jobs.csv").write_text(
            "Company,Role,URL,Status,Stage,Recruiter reply,Interview process\n"
            "Doit,Senior iOS Engineer,https://jobs.ashbyhq.com/doit/abc,Submitted,Applied,"
            "\"Thanks, can we schedule a call?\",TRUE\n")
        (self.queue / "distribution-log.tsv").write_text(
            "date_et\tproduct\tchannel\taction_type\tstatus\tlive_url\tticket_id\towner_agent\tcost\t"
            "result_metrics\tnotes\tsource\tlog_key\n"
            "2026-11-21 10:00 ET\tSafeDose\tgithub\tmerge\tlive\thttps://safedose.app\tT-10128\tengine\t\t\t\tfix.md\tk\n")
        d = self.home / "T-10128-opp-gap-peptidepal-peptide-tracker"
        (d / "evidence").mkdir(parents=True)
        (d / "TASK.md").write_text("Source: opportunity_engine.appstore-gaps\nStrategy: DS-APPSTORE-GAPS\n"
                                   "https://jobs.ashbyhq.com/doit/abc\n")
        (d / "RESULT.md").write_text("STATUS: SUCCESS\nMerged and on production: https://safedose.app\n")
        (d / "evidence" / "fix.md").write_text("https://github.com/rodneyg/SafeDose/pull/632\n")
        (d / "evidence" / "roles.tsv").write_text("url\tdecision\treason\nhttps://jobs.ashbyhq.com/doit/abc\tfit\tok\n")
        merged = __import__("datetime").datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")

        def gh(args):
            return {"merged_at": merged, "state": "closed", "html_url": "https://github.com/rodneyg/SafeDose/pull/632"}
        out = ds.strategy_outcomes(self.home, NOW - 86400, q=self.queue, gh=gh)
        o = out["DS-APPSTORE-GAPS"]
        self.assertGreaterEqual(o["prs_merged"], 1)
        self.assertGreaterEqual(o["replies"], 1)
        self.assertGreaterEqual(o["interviews"], 1)
        self.assertGreaterEqual(o["dist_live"], 1)
        # merge alone does not count as live without production evidence; this RESULT has safedose.app
        self.assertGreaterEqual(o["prs_live"], 1)


class HoursMeasured(Base):
    def test_headless_hours_count_staged_and_completed_in_the_window(self):
        d = self.home / "T-10900-opp-roles-ats-ashby-demo"
        d.mkdir()
        (d / "TASK.md").write_text("Source: opportunity_engine.ats-ashby\nStrategy: DS-ATS-PIPELINE\n")
        (d / "LANE").write_text("headless\n")
        (d / "ESTIMATE_MIN").write_text("20\n")
        (d / "RESULT.md").write_text("STATUS: SUCCESS\n")
        dropped = self.queue / "next-queue" / "dropped" / "T-10901-opp-gap-junk"
        dropped.mkdir(parents=True)
        (dropped / "TASK.md").write_text("Source: opportunity_engine.appstore-gaps\nStrategy: DS-APPSTORE-GAPS\n")
        (dropped / "LANE").write_text("headless\n")
        (dropped / "ESTIMATE_MIN").write_text("30\n")
        snap = oe.headless_hours(self.queue, self.home, NOW - 3600, NOW + 60)
        self.assertEqual(snap["staged_n"], 1)
        self.assertEqual(snap["completed_n"], 1)
        self.assertEqual(snap["staged_min"], 20)
        self.assertNotIn("T-10901-opp-gap-junk", snap["staged_ids"])



if __name__ == "__main__":
    run()
