"""Incident: Nov 25 to 26 2026 overnight run (reports/night-2026-11-25/INDEPENDENT_REVIEW.md).
1. Discovery was not coupled to execution: 1,265 new entities (473 EU tenders, 521+ held networking drafts) while
   1 application was ATS-confirmed. Fix: tools/supply_gate.py backlog-capacity gate in claude_feed, econ_supply,
   pipeline_ahead and headless_guard.
2. lead-discovery drifted to EU public tenders. Fix: tools/lead_fit.py (US or English-speaking buyers), used by
   econ_stage_ledger and stated in the lead-discovery goal.
3. Dots and Instinct handoffs counted as execution with 1 confirmation in about 140 roles. Fix:
   tools/handoff_reconcile.py (ATS mail 2 h after send, pause under 20%, stall-detector alert).
4. Templates were 79% of tasks and 81% of Codex hours. Fix: tools/value_dispatch.py (execute > qualify > product >
   template order; templates capped at 15% of Codex launches while the weekly window is over 70%).
5. Pathway maturity counted handoff sends as "execute". Fix: night_watch counts external confirmations only.
6. The 07:15 check overwrote the 07:00 final night report (final=false). Fix: write_report keeps a final report.
"""
import datetime as dt
import json
import time
from pathlib import Path
from zoneinfo import ZoneInfo

from _rt import Base, run
import supply_gate as sg
import lead_fit
import handoff_reconcile as hr
import value_dispatch as vd

ET = ZoneInfo("America/Detroit")


def _w(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class SupplyGate(Base):
    def test_pathway_of(self):
        self.assertEqual(sg.pathway_of("T-1-econ-decline-claude-lead-discovery-20261126-r33"), "consulting")
        self.assertEqual(sg.pathway_of("lead-discovery"), "consulting")
        self.assertEqual(sg.pathway_of("T-2-pipeline-ahead-jobs-hunt"), "jobs")
        self.assertEqual(sg.pathway_of("econ-decline-claude-creative-networking-20261126-r02"), "networking")
        self.assertEqual(sg.pathway_of("econ-scout-funded-company-consulting-leads"), "consulting")
        self.assertIsNone(sg.pathway_of("econ-buyer-intent-leads-qualify-and-draft-replies"))
        self.assertIsNone(sg.pathway_of("T-3-handoff-dots-apply-1126-0817"))
        self.assertIsNone(sg.pathway_of("T-4-fix-pr-vouch-12"))

    def test_jobs_closed_when_backlog_exceeds_two_bdays(self):
        rows = "queued_at\ttask\tcompany\trole\turl\tstatus\n" + "".join(
            f"x\tT\tC{i}\tR\thttps://jobs.ashbyhq.com/c{i}/1\tpending\n" for i in range(31))
        _w(self.queue / "handoffs" / "ashby-captcha.tsv", rows)
        st = sg.state(self.queue, self.home, fresh=True)
        self.assertTrue(st["pathways"]["jobs"]["closed"], st)
        self.assertTrue(sg.closed(self.queue, "jobs", self.home)[0])
        self.assertEqual(sg.closed_themes(self.queue, ["job-discovery", "funding-news-careers", "conversion-analysis"],
                                          self.home), {"job-discovery", "funding-news-careers"})

    def test_open_when_backlog_small_and_config_off(self):
        rows = "queued_at\ttask\tcompany\trole\turl\tstatus\n" + "".join(
            f"x\tT\tC{i}\tR\thttps://jobs.ashbyhq.com/c{i}/1\tdone\n" for i in range(50))
        _w(self.queue / "handoffs" / "ashby-captcha.tsv", rows)
        self.assertFalse(sg.state(self.queue, self.home, fresh=True)["pathways"]["jobs"]["closed"])
        _w(self.queue / "config" / "supply_gate.json", json.dumps({"enabled": False}))
        _w(self.queue / "handoffs" / "ashby-captcha.tsv", rows.replace("\tdone", "\tpending"))
        self.assertFalse(sg.state(self.queue, self.home, fresh=True)["pathways"]["jobs"]["closed"])

    def test_networking_drafts_close_networking(self):
        for i in range(25):
            _w(self.home / f"T-{i}-econ-decline-claude-creative-networking-20261126-r{i:02d}" / "evidence" / "a.meta.json",
               json.dumps({"to": f"p{i}@x.com"}))
        st = sg.state(self.queue, self.home, fresh=True)
        self.assertEqual(st["pathways"]["networking"]["backlog"], 25)
        self.assertTrue(st["pathways"]["networking"]["closed"])

    def test_claude_feed_skips_gated_themes(self):
        import claude_feed as cf
        rows = "queued_at\ttask\tcompany\trole\turl\tstatus\n" + "".join(
            f"x\tT\tC{i}\tR\thttps://jobs.ashbyhq.com/c{i}/1\tpending\n" for i in range(40))
        _w(self.queue / "handoffs" / "ashby-captcha.tsv", rows)
        sg.state(self.queue, self.home, fresh=True)
        out = cf._supply_decline_catalog(set(), 600, queue=self.queue)
        slugs = " ".join(x["slug"] for x in out)
        self.assertNotIn("job-discovery", slugs)
        self.assertNotIn("funding-news-careers", slugs)
        self.assertIn("conversion-analysis", slugs)
        ev = (self.queue / "events.log").read_text()
        self.assertIn("supply-gate-skip", ev)

    def test_econ_supply_stage_scout_gated(self):
        import econ_supply as es
        for i in range(25):
            _w(self.home / f"T-{i}-econ-decline-claude-creative-networking-20261126-r{i:02d}" / "evidence" / "a.meta.json", "{}")
        _w(self.queue / "state" / "econ-stage-ledger.tsv", "opp_id\tstage\n" + "".join(f"{i}\tqualified\n" for i in range(200)))
        sg.state(self.queue, self.home, fresh=True)
        self.assertEqual(es.stage_scout(self.queue, {"slug": "econ-scout-contract-fractional-ai-mobile-leads", "title": "t",
                                                     "work": "w", "id": "X"}, dry_run=True), [])


class LeadFit(Base):
    def test_rejects_eu_tenders_keeps_us(self):
        self.assertTrue(lead_fit.reject_reason({"buyer": "Region Halland", "country": "SWE",
                                                "public_email": "contact-84dfa847@example.com"}))
        self.assertTrue(lead_fit.reject_reason({"buyer": "KVB", "notice_url": "https://ted.europa.eu/x",
                                                "public_email": "contact-a4808e00@example.com"}))
        self.assertTrue(lead_fit.reject_reason({"buyer": "X", "country": "DEU", "bid_languages": "DEU"}))
        self.assertEqual(lead_fit.reject_reason({"buyer": "Acme", "public_email": "contact-247235d7@example.com"}), "")
        self.assertEqual(lead_fit.reject_reason({"buyer": "Acme", "country": "USA"}), "")
        self.assertEqual(lead_fit.reject_reason({"buyer": "UKCo", "country": "United Kingdom", "bid_languages": "ENG"}), "")
        self.assertEqual(lead_fit.reject_reason({"buyer": "Y", "location": "Austin, TX"}), "")

    def test_ledger_skips_unfit_rows(self):
        import econ_stage_ledger as esl
        _w(self.home / "T-9-econ-decline-claude-lead-discovery-20261126-r01" / "evidence" / "qualified.tsv",
           "buyer\tcountry\tpublic_email\tfit\nRegion Halland\tSWE\contact-8116c481@example.com\t5\nAcme\tUSA\contact-ce406185@example.com\t5\n")
        names = [r["name"] for r in esl.scan_leads(self.home)]
        self.assertIn("Acme", names)
        self.assertNotIn("Region Halland", names)

    def test_lead_discovery_goal_states_fit_rule(self):
        import claude_feed as cf
        goal = dict((k, g) for k, _t, g in cf.DECLINE_THEMES)["lead-discovery"]
        self.assertIn("English-speaking buyers only", goal)


def _sent(queue, rows):
    _w(queue / "handoffs" / "sent.tsv", "".join("\t".join(r) + "\n" for r in rows))


class Reconcile(Base):
    def _mail(self, company, when):
        return {"id": f"m-{company}", "subject": f"Thank you for applying to {company}!", "snippet": "",
                "senders": [{"name": f"{company} Hiring Team", "email": "contact-ea53e4ff@example.com"}],
                "date": when.strftime("%a, %b %d, %Y, %I:%M %p")}

    def test_low_batch_tunes_and_keeps_channel_open(self):
        now = dt.datetime(2026, 11, 26, 9, 0, tzinfo=ET)
        sent = now - dt.timedelta(hours=3)
        s = sent.strftime("%Y-%m-%d %H:%M:%S ET")
        _sent(self.queue, [[s, "T-100", "dots", f"Co{i}", "Eng", f"https://jobs.ashbyhq.com/co{i}/1", "sent"] for i in range(6)])
        done = ("DONE T-100\n"
                "5 submitted, 1 skipped.\n"
                "1. SKIP-ADDRESS-OR-PHONE Canals: Senior Software Engineer, Brazil. Phone required.\n"
                "2. SKIP-ADDRESS-OR-PHONE Co0: phone required.\n"
                "Co1 submitted. Co2 submitted. Co3 submitted. Co4 submitted. Co5 submitted.\n")
        res = hr.run(self.queue, now=now, mail=[self._mail("Unrelated", sent)], dones={"T-100": done})
        self.assertIn(("tune", "dots", "T-100"), res["actions"])
        self.assertFalse(hr.paused(self.queue, "dots", now)[0])
        self.assertFalse(hr.pause_path(self.queue, "dots").exists())
        self.assertEqual(hr.batch_limit(self.queue, "dots", 10), 2)
        self.assertTrue(hr.company_skipped(self.queue, "dots", "Canals"))
        ev = (self.queue / "events.log").read_text()
        self.assertIn("stall-detector-handoff-yield-tune", ev)
        self.assertNotIn("handoff-reconcile-pause", ev)
        self.assertTrue((self.queue / "state" / "stall-alerts.jsonl").read_text().strip())

    def test_confirmed_batch_counts_and_clears(self):
        now = dt.datetime(2026, 11, 26, 9, 0, tzinfo=ET)
        sent = now - dt.timedelta(hours=3)
        s = sent.strftime("%Y-%m-%d %H:%M:%S ET")
        _sent(self.queue, [[s, "T-200", "dots", "EngFlow", "Eng", "https://jobs.ashbyhq.com/engflow/1", "sent"],
                           [s, "T-200", "dots", "Canals", "Eng", "https://jobs.ashbyhq.com/canals/1", "sent"],
                           [s, "T-200", "dots", "Optivolt", "Eng", "https://jobs.ashbyhq.com/optivolt-labs/1", "sent"]])
        _w(hr.pause_path(self.queue, "dots"), json.dumps({"batch": "T-1", "probe_after": now.isoformat()}))
        res = hr.run(self.queue, now=now, mail=[self._mail("EngFlow", sent + dt.timedelta(minutes=3))])
        self.assertEqual(res["confirmed"], 1)
        self.assertIn(("clear", "dots", "T-200"), res["actions"])
        self.assertFalse(hr.pause_path(self.queue, "dots").exists())
        self.assertFalse(hr.tune_path(self.queue, "dots").exists())
        self.assertEqual(hr.batch_limit(self.queue, "dots", 10), 10)
        conf = (self.queue / "state" / "external_confirmations.tsv").read_text()
        self.assertIn("T-200", conf)

    def test_not_judged_before_two_hours_and_security_code_ignored(self):
        now = dt.datetime(2026, 11, 26, 9, 0, tzinfo=ET)
        sent = now - dt.timedelta(minutes=50)
        s = sent.strftime("%Y-%m-%d %H:%M:%S ET")
        _sent(self.queue, [[s, "T-300", "instinct", f"Co{i}", "Eng", f"https://x.com/{i}", "sent"] for i in range(5)])
        res = hr.run(self.queue, now=now, mail=[])
        self.assertEqual(res["actions"], [])
        m = {"subject": "Security code for your application to Ethos Life", "snippet": "", "senders": []}
        self.assertFalse(hr.matches(hr.company_tokens("Ethos Life"), m))

    def test_incomplete_gmail_read_never_judges(self):
        import sys, types
        fake = types.ModuleType("gmail_read")
        fake.read_gmail = lambda *a, **k: {"ok": True, "results": {"ats": {"rows": [], "complete": False,
                                           "error": "page.goto: Target page, context or browser has been closed"}}}
        saved = sys.modules.get("gmail_read")
        sys.modules["gmail_read"] = fake
        try:
            with self.assertRaises(RuntimeError):
                hr.fetch_mail(self.queue)
        finally:
            if saved is not None:
                sys.modules["gmail_read"] = saved
            else:
                sys.modules.pop("gmail_read", None)

    def test_apply_stager_keeps_channel_open_and_migrates_pause(self):
        import apply_stager as a
        now = dt.datetime(2026, 11, 26, 9, 0, tzinfo=ET)
        _w(hr.pause_path(self.queue, "dots"), json.dumps({"batch": "T-1", "roles": 5, "confirmed": 0, "ratio": 0,
                                                          "probe_after": (now + dt.timedelta(hours=5)).isoformat()}))
        out = a.maybe_stage_dots(self.queue, self.home, now, dry_run=True)
        self.assertFalse(str(out.get("reason") or "").startswith("paused:"), out)
        self.assertFalse(hr.pause_path(self.queue, "dots").exists())
        self.assertEqual(hr.batch_limit(self.queue, "dots", 10), 2)
        self.assertFalse(hr.paused(self.queue, "dots", now)[0])

    def test_stall_detector_never_pauses_a_channel(self):
        import stall_detector as sd
        acts = sd.decide({"agents": {}, "handoff_tune": {"dots": "low confirm share, batch size 2"},
                          "handoff_paused": {"dots": "should be ignored"}}, {})
        self.assertNotIn("handoff-yield-low", [a["action"] for a in acts])
        self.assertFalse(any("pause" in a["action"] for a in acts), acts)
        self.assertIn("handoff-yield-tune", [a["action"] for a in acts])

    def test_parse_done_skips_from_today(self):
        text = ("DONE T-21546\n0 submitted, 5 skipped.\n"
                "1. SKIP-ADDRESS-OR-PHONE Canals: Senior Software Engineer, Brazil. Phone required. "
                "The remote posting is for Sao Paulo or Porto Alegre, not the US.\n"
                "4. Cerebras, Senior Software Engineer: Hybrid in Sunnyvale or Toronto, not US remote.\n")
        rows = hr.parse_done_skips(text)
        variants = {r["variant"] for r in rows}
        companies = {r["company"] for r in rows}
        self.assertIn("phone-or-address", variants)
        self.assertIn("location-non-us", variants)
        self.assertTrue(any("Canals" in c or "canals" in c.lower() for c in companies), companies)


class ValueDispatch(Base):
    def test_classes(self):
        c = vd.classify
        self.assertEqual(c("T-1-handoff-dots-apply-1126-0817"), "execute")
        self.assertEqual(c("T-2-econ-apply-prep-dots-20261124-1922-2"), "qualify")
        self.assertEqual(c("T-3-fix-pr-vouch-12"), "product")
        self.assertEqual(c("T-4-econ-decline-claude-lead-discovery-20261126-r33"), "template")
        self.assertEqual(c("T-5-pipeline-ahead-jobs-x"), "template")
        self.assertEqual(c("T-6-econ-scout-x-consult-leads-slice-20261125-s10"), "template")
        self.assertLess(vd.rank("T-1-handoff-dots-apply-1"), vd.rank("T-2-econ-apply-prep-dots-1"))
        self.assertLess(vd.rank("T-2-econ-apply-prep-dots-1"), vd.rank("T-3-fix-pr-vouch-12"))
        self.assertLess(vd.rank("T-3-fix-pr-vouch-12"), vd.rank("T-4-econ-decline-claude-x-20261126-r01"))
        self.assertEqual(vd.rank("T-7-opportunity-sweep-x", tier_rank=0), 0)

    def test_reply_and_triage_keywords_do_not_misclassify(self):
        c = vd.classify
        self.assertEqual(c("T-994841231275-jobs-sheet-reply-rate-analysis-1126-0910"), "other")
        self.assertEqual(c("T-994841231273-safedose-open-pr-ci-triage-1126-0910"), "product")
        self.assertEqual(c("T-994841231274-templetoss-open-pr-ci-triage-1126-0910"), "product")
        self.assertEqual(c("T-10-recruiter-reply-acme"), "execute")
        self.assertEqual(c("T-21782-handoff-dots-apply-1126-0817"), "execute")
        self.assertEqual(c("T-4-econ-apply-prep-dots-20261124-1922-2"), "qualify")

    def test_brazil_title_is_not_us_remote(self):
        import build_batch as bb
        self.assertFalse(bb.us_remote_ok("", title="Senior Software Engineer - Brazil"))
        self.assertTrue(bb.us_remote_ok("Remote - US", title="Staff Software Engineer"))

    def _limits(self, pct):
        _w(self.queue / "state" / "codex-rate-limits.json", json.dumps(
            {"primary": {"used_percent": pct, "window_minutes": 10080, "resets_at": time.time() + 86400}}))

    def test_template_mix_cap_ignores_weekly_pct(self):
        now = time.time()
        # 17 product + 3 templates = 15%; a 4th template would be 4/21 > 15%, blocked at 20% weekly too.
        for i in range(17):
            vd.record_launch(self.queue, f"T-{100+i}", f"T-{100+i}-fix-pr-x-{i}", now=now - 60)
        for i in range(3):
            vd.record_launch(self.queue, f"T-{200+i}", f"T-{200+i}-econ-decline-claude-x-20261126-r{i:02d}", now=now - 60)
        self._limits(20)
        self.assertTrue(vd.template_blocked(self.queue, "T-99-econ-decline-claude-y-20261126-r01", now)[0])
        self.assertFalse(vd.template_blocked(self.queue, "T-98-handoff-dots-apply-1", now)[0])
        self.assertFalse(vd.template_blocked(self.queue, "T-97-fix-pr-vouch-1", now)[0])
        # A window of only templates (or an empty window) does not idle Codex.
        q2 = self.queue / "state" / "value-dispatch-launches.tsv"
        q2.write_text("")
        for i in range(5):
            vd.record_launch(self.queue, f"T-{300+i}", f"T-{300+i}-econ-decline-claude-z-20261126-r{i:02d}", now=now - 60)
        self.assertFalse(vd.template_blocked(self.queue, "T-96-pipeline-ahead-jobs-x", now)[0])
        _w(self.queue / "config" / "value_dispatch.json", json.dumps({"template_cap_enabled": False}))
        # restore a competing mix and prove the switch turns the cap off
        q2.write_text("")
        for i in range(17):
            vd.record_launch(self.queue, f"T-{400+i}", f"T-{400+i}-fix-pr-x-{i}", now=now - 30)
        for i in range(4):
            vd.record_launch(self.queue, f"T-{500+i}", f"T-{500+i}-pipeline-ahead-jobs-{i}", now=now - 30)
        self.assertFalse(vd.template_blocked(self.queue, "T-95-econ-decline-claude-y-20261126-r01", now)[0])

    def test_share_allows_some_templates(self):
        now = time.time()
        # At 83% weekly Codex, a template is not blocked when the mix share stays under 15%.
        self._limits(83)
        for i in range(17):
            vd.record_launch(self.queue, f"T-{i}", f"T-{i}-fix-pr-x-{i}", now=now - 60)
        blocked, why = vd.template_blocked(self.queue, "T-99-pipeline-ahead-jobs-x", now)
        self.assertFalse(blocked, why)  # 1/18 < 15%, weekly 83% must not block

    def test_dispatch_orders_execute_before_template(self):
        from _rt import dispatch_harness, make_task
        mod, events, launched, _real = dispatch_harness(self.queue, self.home)
        make_task(self.queue / "ready", "T-501", "econ-decline-claude-lead-discovery-20261126-r01")
        make_task(self.queue / "ready", "T-502", "fix-pr-vouch-12")
        make_task(self.queue / "ready", "T-503", "econ-apply-prep-dots-20261126-0900-1")
        ranks = sorted([mod._dispatch_rank(p) for p in (self.queue / "ready").iterdir()])
        names = sorted((self.queue / "ready").iterdir(), key=mod._dispatch_rank)
        self.assertTrue(names[0].name.startswith("T-503"))
        self.assertTrue(names[-1].name.startswith("T-501"))


class NightWatch(Base):
    def test_final_report_not_overwritten(self):
        import night_watch as nw
        rd = nw.report_dir(self.queue)
        _w(rd / "night_report.json", json.dumps({"final": True}))
        _w(rd / "NIGHT_REPORT.md", "# final\n")
        nw.write_report(self.queue, final=False)
        self.assertEqual((rd / "NIGHT_REPORT.md").read_text(), "# final\n")
        self.assertTrue(json.loads((rd / "night_report.json").read_text())["final"])

    def test_execute_requires_external_confirmation(self):
        import night_watch as nw
        self.assertFalse(nw._execute_confirmed(str(self.home / "T-1-handoff-dots-apply-x"), "T-1", set()))
        self.assertTrue(nw._execute_confirmed(str(self.home / "T-1-handoff-dots-apply-x"), "T-1.a2", {"T-1"}))
        _w(self.queue / "state" / "external_confirmations.tsv", "confirmed_at\ttask\n2026-11-25 21:38\tT-20142\n")
        self.assertEqual(nw.external_confirmed(self.queue), {"T-20142"})


if __name__ == "__main__":
    run()
