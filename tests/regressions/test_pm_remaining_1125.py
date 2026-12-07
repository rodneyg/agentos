#!/usr/bin/env python3
"""Guard tests for remaining open post-mortems (PM-003, 011-013, 024, 026-028, 031, 034, 035, 037, 038)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import datetime as dt

from _rt import AQ, Base, run

import apply_form_gate
import delivery_outcomes as do
import econ_stage_ledger as L
import seed_next_queue as seed
import source_coverage as sc
import verify_gate
import verify_script_guard as vsg
from discover_expand import HUNT_PRODUCT_AFFIRM_RE, _hunt_rejected_urls, src_hunt_evidence


ET = L.ET


class EqualFitSourceBacked(Base):
    def test_source_backed_row_wins_equal_fit_and_advances(self):
        ev = self.home / "T-18559-econ-advance" / "evidence"
        ev.mkdir(parents=True)
        # Two rows, same email and fit: first has no source URL, second is source-backed.
        (ev / "qualified.tsv").write_text(
            "company\tfit\tbusiness_email\temail_source_url\turl\n"
            "Acme\t5\contact-f8660a23@example.com\t\thttps://acme.example\n"
            "Acme\t5\contact-f8660a23@example.com\thttps://acme.example/team\thttps://acme.example\n",
            encoding="utf-8",
        )
        rows = {r["name"]: r for r in L.build(self.queue, self.home)}
        self.assertEqual(rows["Acme"]["stage"], "contactable")
        self.assertEqual(rows["Acme"]["email_source"], "https://acme.example/team")


class SourceCoverageClaims(Base):
    def test_second_ticket_cannot_claim_same_employer(self):
        first = sc.claim(self.queue, "T-18504", ["Snapp", "Charta Health"], kind="employer")
        self.assertEqual(set(first["claimed"]), {"Snapp", "Charta Health"})
        self.assertEqual(first["rejected"], [])
        second = sc.claim(self.queue, "T-18615", ["Snapp", "Nevis"], kind="employer")
        self.assertEqual(second["claimed"], ["Nevis"])
        self.assertEqual(second["rejected"], ["Snapp"])
        self.assertEqual(second["rejected_by"]["Snapp"], "T-18504")
        self.assertTrue(sc.is_covered(self.queue, "Snapp", ticket="T-18615"))
        self.assertFalse(sc.is_covered(self.queue, "Nevis", ticket="T-18615"))


class AnnouncementDate(unittest.TestCase):
    def test_later_coverage_date_does_not_revive_old_issuer_date(self):
        now = dt.datetime(2026, 11, 25, 18, 0, tzinfo=ET)
        ok, why = sc.announcement_eligible("2026-10-13", "2026-11-20", now=now, max_age_days=30)
        self.assertFalse(ok)
        self.assertIn("ignored", why)
        ok, _ = sc.announcement_eligible("2026-11-10", "2026-11-25", now=now, max_age_days=30)
        self.assertTrue(ok)


class MailtoSpanEmails(unittest.TestCase):
    def test_python_org_style_mailto_spans(self):
        html = '<a href="mailto:jobs<span>@</span>example.com">jobs<span>@</span>example.com</a>'
        self.assertEqual(sc.emails_from_html(html), ["jobs@example.com"])
        self.assertEqual(sc.emails_from_html("plain contact-b9842c10@example.com thanks"), ["contact-b9842c10@example.com"])


class LinkedInSearchBudget(unittest.TestCase):
    def test_stops_after_two_consecutive_failures(self):
        self.assertFalse(sc.search_should_stop(1))
        self.assertTrue(sc.search_should_stop(2))
        self.assertTrue(sc.search_should_stop(3))


class VerifyTemplateAndSeal(unittest.TestCase):
    def test_generic_template_requires_nonempty_evidence_and_sealed_copy(self):
        script = seed.verify_system()
        self.assertIn("test -s", script)
        self.assertIn("verify_script_guard.py", script)
        self.assertIn("FAIL evidence artifacts missing or empty", script)
        with tempfile.TemporaryDirectory() as raw:
            d = Path(raw)
            (d / "VERIFY.sh").write_text(script)
            (d / "VERIFY.sh.sealed").write_text(script)
            self.assertEqual(vsg.check(d), [])
            (d / "VERIFY.sh").write_text("#!/bin/bash\ntest -f RESULT.md\necho PASS\n")
            fails = vsg.check(d)
            self.assertTrue(fails)
            self.assertIn("sealed", fails[0])

    def test_wiped_hunt_evidence_is_fail_not_empty(self):
        with tempfile.TemporaryDirectory() as raw:
            d = Path(raw) / "T-18635-econ-decline-claude-job-discovery-r50"
            ev = d / "evidence"
            ev.mkdir(parents=True)
            (d / "RESULT.md").write_text("STATUS: SUCCESS\n\n## How we verified\nzero roles\n")
            (ev / "qualified.tsv").write_bytes(b"")
            (ev / "test.log").write_bytes(b"")
            g = verify_gate.assess(d, network=False)
            self.assertEqual(g["verdict"], "FAIL")
            self.assertTrue(any("empty" in f for f in g["failures"]))


class HuntRejectedProduct(Base):
    def test_rejected_hn_competitor_is_not_a_product_candidate(self):
        rejected = "https://news.ycombinator.com/item?id=38896063"
        urls = _hunt_rejected_urls(
            "STATUS: SUCCESS\nRejected competitor signal, not a product candidate: " + rejected
        )
        self.assertIn(rejected, urls)
        folder = self.home / "T-18841-pipeline-ahead-product-hunt"
        ev = folder / "evidence"
        ev.mkdir(parents=True)
        (folder / "RESULT.md").write_text(
            "STATUS: SUCCESS\nRejected competitor signal, not a product candidate: " + rejected + "\n",
            encoding="utf-8",
        )
        (ev / "findings.md").write_text(
            f"- [Vouch competitor]({rejected}) mentioned in passing\n",
            encoding="utf-8",
        )
        out = src_hunt_evidence(self.queue, home=self.home, now=dt.datetime(2026, 11, 25, 18, tzinfo=ET))
        self.assertEqual(out, [])

    def test_affirmative_product_line_is_kept(self):
        folder = self.home / "T-19000-pipeline-ahead-product-ux"
        ev = folder / "evidence"
        ev.mkdir(parents=True)
        (folder / "RESULT.md").write_text("STATUS: SUCCESS\nFound a product fix.\n", encoding="utf-8")
        url = "https://github.com/rodneyg/vouch/issues/12"
        # github.com/rodneyg/ is a skip host; use a public issue on another repo
        url = "https://github.com/acme/vouch/issues/12"
        (ev / "findings.md").write_text(
            f"- [Login drop-off]({url}) product fix for the signup conversion gap\n",
            encoding="utf-8",
        )
        out = src_hunt_evidence(self.queue, home=self.home, now=dt.datetime(2026, 11, 25, 18, tzinfo=ET))
        self.assertTrue(out)
        self.assertEqual(out[0]["url"], url)


class FormGates(unittest.TestCase):
    def test_turnstile_and_workday_account_are_blocked(self):
        html = '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script><div class="cf-turnstile">'
        why = apply_form_gate.form_challenge_reason(html, "https://app.rippling.com/jobs/abc")
        self.assertIn("Turnstile", why)
        wd = '<h1>Sign in to apply</h1><a href="/create-account">Create account</a>'
        why = apply_form_gate.form_challenge_reason(wd, "https://pax8inc.wd12.myworkdayjobs.com/Pax8Careers/job/x")
        self.assertIn("workday-account-gate", why)
        self.assertEqual(apply_form_gate.form_challenge_reason("<form>name</form>", "https://jobs.ashbyhq.com/x"), "")


class RateLimitRecord(Base):
    def test_429_is_recorded(self):
        sc.record_rate_limit(self.queue, "workable", "https://apply.workable.com/api/v1/widget/accounts/resourceinnovations", 429)
        log = (self.queue / "state" / "ats-rate-limits.jsonl").read_text()
        self.assertIn("429", log)
        self.assertIn("workable", log)


class ForwardDeployedSlug(unittest.TestCase):
    def test_hyphenated_forward_deployed_url_is_not_a_deploy_claim(self):
        url = "https://evercommerce.wd1.myworkdayjobs.com/EverCommerce_Careers/job/Remote--US/EverHealth---Lead-Forward-Deployed-Engineer--Remote--US-_R-106623"
        self.assertIsNone(do.CLAIM_DEPLOY_RE.search(url))
        self.assertIsNone(do.CLAIM_DEPLOY_RE.search("Hired as a Forward Deployed Engineer"))
        self.assertIsNotNone(do.CLAIM_DEPLOY_RE.search("Vercel deployment succeeded"))


class FundingAndJobPrompt(unittest.TestCase):
    def test_feed_asks_for_claim_issuer_date_and_429_handling(self):
        blob = " ".join(p for _k, _t, p in __import__("claude_feed").DECLINE_THEMES)
        self.assertIn("source_coverage.py", blob)
        self.assertIn("issuer announcement date", blob)
        self.assertIn("HTTP 429", blob)
        self.assertIn("Turnstile", blob)
        self.assertIn("mailto hrefs", blob)


class SweepSearchRule(unittest.TestCase):
    def test_playbook_and_task_stop_after_consecutive_search_failures(self):
        play = (AQ / "playbooks" / "opportunity-sweep.md").read_text()
        task = (AQ / "templates" / "opportunity-sweep" / "TASK.md").read_text()
        self.assertIn("two consecutive HTTP failures", play)
        self.assertIn("two consecutive HTTP failures", task)


if __name__ == "__main__":
    run()
