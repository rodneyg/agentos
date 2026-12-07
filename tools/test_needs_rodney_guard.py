#!/usr/bin/env python3
"""Tests for tools/needs_rodney_guard.py."""
from __future__ import annotations

import csv
import os
import tempfile
import unittest
from unittest import mock
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import needs_rodney_guard as guard


PH_DOC = "https://docs.google.com/document/d/EXAMPLE_DOC_ID_07/edit"
MAIL = "https://mail.google.com/mail/u/0/#all/1a00000000000009"
GH_PR = "https://github.com/rodneyg/Vouch/pull/82"
LIVE = "https://www.producthunt.com/products/vouch-16?launch=vouch-18"
TOS = "https://www.alignerr.com/jobs/d4e72406-684b-452b-ab70-e98e2b2bafb5"
STORE = "https://docs.google.com/spreadsheets/d/EXAMPLE_DOC_ID_08/edit"


class DeliveryTests(unittest.TestCase):
    def test_local_only_kit_fails(self):
        text = (
            "Product Hunt kits are in ~/T-2065/kits/vouch.md and "
            "~/T-2065/kits/templetoss.md"
        )
        d = guard.check_delivery(text)
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "local_only")
        self.assertIn("Google Doc", d.default)

    def test_local_users_path_fails(self):
        text = "See /Users/exampleowner/T-2065-ph-kits/kits/vouch.md"
        d = guard.check_delivery(text)
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "local_only")

    def test_doc_linked_kit_passes_delivery(self):
        text = f"Product Hunt kits index: {PH_DOC}"
        d = guard.check_delivery(text)
        self.assertEqual(d.action, "ALLOW")
        self.assertEqual(d.reason, "shareable_link")
        self.assertIn("docs.google.com", d.exact_ask)

    def test_pr_or_live_url_passes_delivery(self):
        self.assertEqual(guard.check_delivery(f"Opened {GH_PR}").action, "ALLOW")
        self.assertEqual(guard.check_delivery(f"Live: {LIVE}").action, "ALLOW")
        self.assertEqual(guard.check_delivery(f"Board: {STORE}").action, "ALLOW")

    def test_local_plus_doc_passes_delivery(self):
        text = f"Source ~/T-2065/kits/vouch.md published at {PH_DOC}"
        d = guard.check_delivery(text)
        self.assertEqual(d.action, "ALLOW")


class ClassifyAllowedTests(unittest.TestCase):
    def test_purchase(self):
        d = guard.classify(
            "Should Rodney purchase a DevHunt launch week?",
            "$19 Basic, $49 Boosted. https://devhunt.org/launch",
        )
        self.assertEqual(d.action, "ALLOW")
        self.assertEqual(d.reason, "purchase")
        self.assertIn("https://", d.exact_ask)

    def test_legal_signature(self):
        d = guard.classify(
            "Will you sign the IACET Phase 2 bid cover letter after reviewing the scope?",
            "https://iacet.org/rfp Deadline December 21.",
        )
        self.assertEqual(d.action, "ALLOW")
        self.assertEqual(d.reason, "legal_signature")

    def test_optional_enrollment_is_rejected(self):
        d = guard.classify(
            "Review Alignerr Terms of Service and Release Agreement before registration.",
            TOS,
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "optional_enrollment")

    def test_pii_gated_application_is_rejected(self):
        d = guard.classify(
            "Say yes or no to using his street address on those two applications.",
            "HiringCafe BVM and NSI postings.",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "pii_gated_application")

    def test_held_task_approve_or_skip_is_rejected(self):
        d = guard.classify(
            "Approve or skip held task T-16991-linkedin-reply-and-book-person-15-fts-inc-instinct.",
            "Unapproved held folder.",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "held_task_not_an_ask")

    def test_ordinary_draft_review_is_left_as_draft(self):
        d = guard.classify(
            "Review the Hacker News reply draft to xiaoyu2006 and use your own wording for any reply.",
            "https://docs.google.com/document/d/EXAMPLE_DOC_ID_09/edit",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "leave_as_draft")

    def test_metered_vercel_analytics_uses_free_tier(self):
        d = guard.classify(
            "Do you authorize metered Vercel Web Analytics for ScreenHawk and TempleToss at $0.03 per 1,000 events?",
            "https://vercel.com/docs/analytics/limits-and-pricing#pro",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "free_vercel_analytics")

    def test_id_or_passkey(self):
        d = guard.classify(
            "Can you revoke and rotate the leaked Stripe and OpenAI keys? This needs a passkey.",
            "About 2 minutes. https://dashboard.stripe.com/apikeys",
        )
        self.assertEqual(d.action, "ALLOW")
        self.assertEqual(d.reason, "id_or_passkey")

    def test_send_in_his_name(self):
        d = guard.classify(
            "investor reply draft ready",
            f"Andrea Mitchell. Review the draft and approve sending. {MAIL}",
        )
        self.assertEqual(d.action, "ALLOW")
        self.assertEqual(d.reason, "send_in_his_name")

    def test_fact_only_he_knows(self):
        d = guard.classify(
            "Which company or job link did you mean when you asked Person-32 about the Founding Forward Deployed Engineer role?",
            f"The Jobs export has a Glean title match without a link. {MAIL}",
        )
        self.assertEqual(d.action, "ALLOW")
        self.assertEqual(d.reason, "fact_only_he_knows")

    def test_active_interview_company(self):
        d = guard.classify(
            "A Company-04 recruiter asked if you can talk Thursday. How should we handle this?",
            "https://www.linkedin.com/messaging/thread/abc",
        )
        self.assertEqual(d.action, "ALLOW")
        self.assertEqual(d.reason, "active_interview_company")


    def test_purchase_with_price_but_no_url_is_allowed(self):
        d = guard.classify(
            "Should Rodney purchase a DevHunt launch week?",
            "$19 Basic with dofollow and no boost, $49 Boosted. Earliest picker option Nov 24, 2026.",
        )
        self.assertEqual(d.action, "ALLOW")
        self.assertEqual(d.reason, "purchase")

    def test_founder_application_draft_is_send_review(self):
        d = guard.classify(
            "Review the SafeDose founder application draft, confirm highlighted fields and provide the required pitch deck.",
            "https://docs.google.com/document/d/EXAMPLE_DOC_ID_10/edit Deadline December 1, 2026.",
        )
        self.assertEqual(d.action, "ALLOW")
        self.assertEqual(d.reason, "send_in_his_name")

    def test_approve_passing_reply_is_send_review(self):
        d = guard.classify(
            "Approve passing on Person-62's hybrid role and staying in touch about remote roles?",
            "https://mail.google.com/mail/u/0/#all/1a0000000000000a Draft included.",
        )
        self.assertEqual(d.action, "ALLOW")
        self.assertEqual(d.reason, "send_in_his_name")

class ClassifyRejectedTests(unittest.TestCase):
    def test_safedose_answers_missing_link(self):
        d = guard.classify(
            "Review the 78 SafeDose dosing answers and confirm them.",
            "Tied to SafeDose #412. The answers are not linked in this row.",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "missing_link")

    def test_product_hunt_kits_keep_move_skip(self):
        d = guard.classify(
            "Review Product Hunt launch kits. Each kit needs a keep, move, or skip decision.",
            f"Index: {PH_DOC}",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "product_hunt_kits")
        self.assertIn("Vouch", d.default)
        self.assertIn("cancelled", d.default)

    def test_local_only_kit_is_rejected_before_anything_else(self):
        d = guard.classify(
            "Review the Product Hunt kits and tell me if they look right.",
            "~/T-2065/kits/vouch.md and ~/T-2065/kits/templetoss.md",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "local_only")
        self.assertIn("Distribution Log", d.default)

    def test_vouch_pr_publish_now_vs_wait(self):
        d = guard.classify(
            "Vouch PR 82 publication order: publish now vs wait?",
            f"Choice between publishing T-1201 now or waiting for {GH_PR} to merge.",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "vouch_pr_82")
        self.assertIn("T-1201", d.default)

    def test_work_with_me_placement(self):
        d = guard.classify(
            "T-1294 Work with me experiment: homepage Projects section or each project card, and which analytics?",
            "https://exampleowner.com",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "work_with_me")
        self.assertIn("free Vercel Analytics", d.default)

    def test_bjak_marketing_consent(self):
        d = guard.classify(
            "Do you consent to BJAK recruitment marketing?",
            "https://bjak.example/apply",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "marketing_consent")
        self.assertIn("Decline", d.default)

    def test_missing_link_generic(self):
        d = guard.classify("Should we change the homepage headline?", "No file or URL attached.")
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "missing_link")

    def test_fiverr_dropped(self):
        d = guard.classify(
            "Complete Fiverr identity verification and Form W-9.",
            "T-1309 Fiverr gig was dropped, so this gate is moot. https://www.fiverr.com",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "fiverr_dropped")

    def test_person_01_nogo(self):
        d = guard.classify(
            "Person-01 on LinkedIn Messaging",
            "Proposed reply offering thanks. https://www.linkedin.com/messaging/thread/abc",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "no_go")

    def test_former_coworker_flag_is_rejected_not_needs_rodney(self):
        d = guard.classify(
            "Former-coworker flag only: Person-42, old-employer, not contacted",
            "LinkedIn social check-in from a former Company-25 coworker now at Company-08 Health. "
            "No role or proposed reply, and no decision requested. "
            "https://www.linkedin.com/messaging/thread/2-MDcxYzZhMTItZjFmMi00ZDE0LWEwNzItY2U4ZTFjMTZiMThlXzEwMA==/",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "former_coworker_flag")

    def test_formerco_former_coworker_flag_is_nogo(self):
        d = guard.classify(
            "Former-coworker flag only: Person-61, old-employer, not contacted",
            "FormerCo. Gmail thread abc.",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "no_go")

    def test_real_company_08_question_still_allowed(self):
        d = guard.classify(
            "A Company-08 Health recruiter asked if you can talk Thursday. How should we handle this?",
            "https://www.linkedin.com/messaging/thread/abc",
        )
        self.assertEqual(d.action, "ALLOW")
        self.assertEqual(d.reason, "active_interview_company")

    def test_green_pr_merge(self):
        d = guard.classify(
            "Rodney: merge Phantom #36, #38, #40, #41 when ready.",
            "All clean locally. https://github.com/rodneyg/phantom/pull/36",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "green_pr")

    def test_formerco_past_job_in_draft_is_not_nogo(self):
        d = guard.classify(
            "Approve the Person-69 screening reply?",
            "Draft mentions work at FormerCo on production AI agents. " + MAIL,
        )
        self.assertEqual(d.action, "ALLOW")
        self.assertEqual(d.reason, "send_in_his_name")

    def test_relocation_uses_standing_default(self):
        d = guard.classify(
            "Rodney: Curri asks Would you be open to relocating to Ventura, CA? (approved default is No).",
            "https://jobs.curri.com/apply",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertIn("not open to relocating", d.default)


    def test_linkedin_account_notice_is_admin_noise(self):
        d = guard.classify(
            "Review the LinkedIn account notice before the next sweep.",
            "LinkedIn Messaging showed a high-volume profile access notice. https://www.linkedin.com/messaging/",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "admin_noise")

    def test_full_disk_access_with_app_path_is_allowed(self):
        d = guard.classify(
            "Toggle Full Disk Access ON for WatchdogRunner.",
            "Where: Mac Mini, System Settings > Privacy & Security > Full Disk Access. App: ~/agent-queue/WatchdogRunner.app",
        )
        self.assertEqual(d.action, "ALLOW")
        self.assertEqual(d.reason, "id_or_passkey")

    def test_install_cases_is_only_he_can_do(self):
        d = guard.classify(
            "Install the 2 Seeed acrylic cases (bought Nov 14).",
            "They arrived and only Rodney can physically install them on the devices.",
        )
        self.assertEqual(d.action, "ALLOW")
        self.assertEqual(d.reason, "only_he_can_do")

class WriterAndSweepTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.queue = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_append_allowed_writes_open_row(self):
        result = guard.append_ask(
            "Should Rodney purchase a DevHunt launch week?",
            "https://devhunt.org/launch $19 Basic",
            task="T-1070",
            agent="test",
            queue=self.queue,
            stage=False,
        )
        self.assertTrue(result["wrote"])
        rows = guard.read_rows(self.queue)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "open")
        self.assertEqual(rows[0]["task"], "T-1070")

    def test_append_rejected_does_not_write_open_row(self):
        result = guard.append_ask(
            "Do you consent to BJAK recruitment marketing?",
            "https://bjak.example/apply",
            task="T-1345",
            agent="test",
            queue=self.queue,
            stage=False,
        )
        self.assertFalse(result["wrote"])
        self.assertEqual(result["decision"]["action"], "REJECT")
        self.assertEqual(guard.read_rows(self.queue), [])

    def test_sweep_resolves_rejected_and_keeps_allowed(self):
        guard.append_ask(
            "Should Rodney purchase a BetaList listing?",
            "https://betalist.com/submit $39 Lite",
            task="T-1070",
            agent="test",
            queue=self.queue,
            stage=False,
        )
        # Inject a rejected open row directly to simulate a pre-gate write.
        path = guard.tsv_path(self.queue)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(
                "2026-11-20 19:00 ET\tT-1345\ttest\t"
                "Do you consent to BJAK recruitment marketing?\t"
                "https://bjak.example/apply\topen\n"
            )
        out = guard.sweep_tsv(self.queue, stage=False, dry_run=False)
        self.assertEqual(out["rejected_count"], 1)
        self.assertEqual(out["open_allowed"], 1)
        rows = guard.read_rows(self.queue)
        statuses = {r["task"]: r["status"] for r in rows}
        self.assertEqual(statuses["T-1070"], "open")
        self.assertTrue(statuses["T-1345"].startswith("resolved"))
        self.assertIn("marketing_consent", statuses["T-1345"])


class GateHookTests(unittest.TestCase):
    def test_system_alert_passes(self):
        d = guard.gate_alert("IDLE", "headless live stayed under the floor for 3 passes")
        self.assertEqual(d.action, "ALLOW")
        self.assertEqual(d.reason, "system_alert")

    def test_ask_alert_is_gated(self):
        d = guard.gate_alert(
            "CUSTOM",
            "Should Rodney approve the Work with me placement and analytics choice? https://exampleowner.com",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "work_with_me")

    def test_board_blocker_rejected(self):
        d = guard.gate_board_update(
            "Tasks",
            "Blocker / needs Rodney",
            "Needs a keep, move, or skip on the Product Hunt kits " + PH_DOC,
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "product_hunt_kits")

    def test_board_clear_allowed(self):
        d = guard.gate_board_update("Tasks", "Blocker / needs Rodney", "")
        self.assertEqual(d.action, "ALLOW")

    def test_open_items_local_only_rejected(self):
        d = guard.gate_board_update(
            "Open Items",
            "next step",
            "Kits ready for review at ~/T-2065/kits/vouch.md",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "local_only")




class ExistingAuthPathTests(unittest.TestCase):
    def test_credential_ask_without_auth_search_is_rejected(self):
        d = guard.classify(
            "The Mini cannot log in to Google. Please authorize OAuth and create a token.",
            "docs_freshness has no GOOGLE_SHEETS_ACCESS_TOKEN",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "unchecked_existing_auth")
        self.assertIn("existing auth path", d.default)

    def test_linear_key_ask_without_auth_search_is_rejected(self):
        d = guard.classify(
            "Please create a Linear API key named docs-freshness-guard and authorize access.",
            "missing credential for the freshness checker",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "unchecked_existing_auth")
        self.assertIn("don't use Linear", d.default)

    def test_passkey_ask_is_allowed_only_after_auth_paths_are_cited(self):
        cited = (
            "Checked ~/.codex, ~/.config, ~/Library/Application Support, "
            "gcloud and gws, Google MCP token files, Chrome's signed-in profile, "
            "and earlier RESULT.md / LEARNING_LOG Mini writes to Sheets and Docs."
        )
        blocked = guard.classify(
            "Google showed a passkey prompt. Need Rodney to complete 2FA.",
            "No other notes.",
        )
        self.assertEqual(blocked.action, "REJECT")
        self.assertEqual(blocked.reason, "unchecked_existing_auth")
        allowed = guard.classify(
            "Google showed a passkey prompt at https://accounts.google.com/signin/challenge. Need Rodney to complete 2FA.",
            cited,
        )
        self.assertEqual(allowed.action, "ALLOW")
        self.assertEqual(allowed.reason, "id_or_passkey")

    def test_reply_in_his_name_is_never_defaulted(self):
        # Nov 21 2026: an interview scheduling reply was rejected and staged as an auto-execute ticket.
        d = guard.classify(
            "Send this reply in your name to Person-05 at Company-05? 'Hi Person-05, Wednesday works for me.'",
            "Company-05 offered a 15-minute call.",
        )
        self.assertEqual(d.action, "ALLOW")
        # Deconflict 1126: Company-05 is now recognized as an active-interview thread (policy interview_hold); both reasons are allowed asks.
        self.assertIn(d.reason, ("send_in_his_name", "active_interview_company"))




class RodneyPermissionRulesTests(unittest.TestCase):
    def test_standing_economic_outreach_is_rejected_not_held(self):
        d = guard.classify(
            "Approve sending Shopify accessibility consulting outreach emails via outreach_sender?",
            "10 non-CX store leads ready in send_queue.py.",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "standing_economic_outreach")

    def test_investor_catchup_still_allowed(self):
        d = guard.classify(
            "Should Rodney approve this investor catch-up email?",
            f"Investor catch-up draft ready. {MAIL}",
        )
        self.assertEqual(d.action, "ALLOW")
        self.assertEqual(d.reason, "send_in_his_name")

    def test_routine_recruiter_scheduling_goes_out(self):
        # t1417s7094: routine recruiter scheduling/logistics replies do not come to Rodney.
        d = guard.classify(
            "Approve the recruiter reply draft?",
            f"Recruiter asked for times. {MAIL}",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "routine_recruiter_scheduling")

    def test_recruiter_pay_or_contract_still_held(self):
        d = guard.classify(
            "Approve the recruiter reply about the salary range and the contract?",
            f"Recruiter asked what salary he wants and sent an employment contract. {MAIL}",
        )
        self.assertEqual(d.action, "ALLOW")
        self.assertEqual(d.reason, "send_in_his_name")

    def test_company_04_always_goes_to_rodney(self):
        d = guard.classify(
            "Should we send economic outreach or reply to Company-04?",
            "https://www.linkedin.com/messaging/thread/company-04-1",
        )
        self.assertEqual(d.action, "ALLOW")
        self.assertEqual(d.reason, "active_interview_company")

    def test_green_pr_merge_defaulted(self):
        d = guard.classify(
            "Approve merging the green PR #671 in SafeDose?",
            "All checks passed on https://github.com/rodneyg/SafeDose/pull/671",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "green_pr")



import datetime as dt
try:
    from zoneinfo import ZoneInfo
    _ET = ZoneInfo("America/Detroit")
except Exception:
    _ET = dt.timezone(dt.timedelta(hours=-5))

def _slot(hour, day=26, month=11, year=2026):
    return dt.datetime(year, month, day, hour, 0, tzinfo=_ET)

class SlackNotifyHookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.queue = Path(self.tmp.name)
        self.prev = os.environ.get("AQ_SLACK_NOTIFY")
        os.environ["AQ_SLACK_NOTIFY"] = "1"

    def tearDown(self):
        if self.prev is None:
            os.environ.pop("AQ_SLACK_NOTIFY", None)
        else:
            os.environ["AQ_SLACK_NOTIFY"] = self.prev
        self.tmp.cleanup()

    def test_accepted_row_posts_once_by_row_id(self):
        posted = []

        def fake_post(channel, text, **kwargs):
            posted.append((channel, text))
            return 200

        with mock.patch.dict("sys.modules"):
            pass
        with mock.patch("slack_post.post", fake_post):
            result = guard.append_ask(
                "Should Rodney purchase a DevHunt launch week?",
                "https://devhunt.org/launch $19 Basic at /Users/exampleowner/agent-queue/notes.md",
                task="T-1070",
                agent="test",
                queue=self.queue,
                stage=False,
                now=_slot(7),
            )
            self.assertTrue(result["wrote"])
            self.assertEqual(result["slack"]["status"], "queued")
            self.assertFalse(result["slack"]["posted"])
            self.assertEqual(posted, [])
            # Second hook call is still a duplicate even while queued.
            again = guard.notify_needs_rodney_slack(result["row"], self.queue, exact_ask=result.get("exact_ask") or "")
            self.assertEqual(again["status"], "duplicate")
            # Evening flush: one digest, no task or agent ids, second person.
            import slack_rate
            flushed = slack_rate.flush_due(self.queue, now=_slot(18), poster=fake_post, channels=["needs-rodney"])
        self.assertIn("needs-rodney", flushed)
        self.assertEqual(len(posted), 1)
        channel, text = posted[0]
        self.assertEqual(channel, "needs-rodney")
        self.assertIn("Waiting on you", text)
        self.assertIn("Would you like to purchase", text)
        self.assertNotIn("/Users/", text)
        self.assertNotIn("agent-queue/notes.md", text)
        self.assertNotIn("T-1070", text)
        self.assertNotIn("agent test", text)
        self.assertLessEqual(len(text.splitlines()), 6)

    def test_rejected_row_does_not_post(self):
        posted = []

        def fake_post(channel, text, **kwargs):
            posted.append((channel, text))
            return 200

        with mock.patch("slack_post.post", fake_post):
            result = guard.append_ask(
                "Do you consent to BJAK recruitment marketing?",
                "https://bjak.example/apply",
                task="T-1345",
                agent="test",
                queue=self.queue,
                stage=False,
            )
        self.assertFalse(result["wrote"])
        self.assertNotIn("slack", result)
        self.assertEqual(posted, [])

    def test_disabled_on_temp_queue_by_default(self):
        os.environ["AQ_SLACK_NOTIFY"] = "0"
        posted = []

        def fake_post(channel, text, **kwargs):
            posted.append((channel, text))
            return 200

        with mock.patch("slack_post.post", fake_post):
            result = guard.append_ask(
                "Should Rodney purchase a BetaList listing?",
                "https://betalist.com/submit $39 Lite",
                task="T-1070",
                agent="test",
                queue=self.queue,
                stage=False,
            )
        self.assertTrue(result["wrote"])
        self.assertEqual(result["slack"]["status"], "disabled")
        self.assertEqual(posted, [])



class SalaryFloorT1761uTests(unittest.TestCase):
    def test_pay_range_above_floor_is_standing_answer_not_purchase(self):
        d = guard.classify("Finni's pay range is $140k to $210k, which dips under your $170k floor. Apply anyway?", "instinct job application")
        self.assertFalse(d.allowed)
        self.assertEqual(d.reason, "standing_answer")
        self.assertIn("Apply", d.default)
        self.assertIn("$200k", d.default)

    def test_pay_range_top_below_floor_is_skip(self):
        d = guard.classify("Acme pay range is $120k to $160k, under your $170k floor. Apply anyway?", "")
        self.assertFalse(d.allowed)
        self.assertIn("Skip", d.default)

    def test_real_purchase_still_allowed(self):
        d = guard.classify("Should Rodney purchase an earlier Uneed launch for $39.99?", "T-1070")
        self.assertTrue(d.allowed)


class KeyedTabSyncT1765uTests(unittest.TestCase):
    def test_keyed_rows_never_index_rewrite(self):
        import json as _j, tempfile as _tf
        q = Path(_tf.mkdtemp()); (q / "state").mkdir()
        ask = {"category": "legal_signature", "exact_ask": "Sign the NDA", "link": "https://x", "cost": "", "deadline": "", "source": "T-1"}
        (q / guard.TAB_ROWMAP).write_text(_j.dumps({"last_row": 78, "rows": {
            guard.tab_row_key(ask): {"row": 6, "status": "Open"},
            "T-2|old ask": {"row": 2, "status": "Open"}}}))
        ops = []
        guard.push_tab_rows_keyed(q, [ask, dict(ask, exact_ask="New ask", source="T-3")], enqueue=ops.append)
        ranges = sorted(o["range"] for o in ops)
        self.assertEqual(ranges, ["Needs Rodney!A79", "Needs Rodney!G2"])
        self.assertFalse(any(o["range"].endswith("!A2") for o in ops))
        ops2 = []
        guard.push_tab_rows_keyed(q, [ask, dict(ask, exact_ask="New ask", source="T-3")], enqueue=ops2.append)
        self.assertEqual(ops2, [])

    def test_missing_rowmap_writes_nothing(self):
        import tempfile as _tf
        q = Path(_tf.mkdtemp())
        ops = []
        self.assertEqual(guard.push_tab_rows_keyed(q, [{"exact_ask": "x", "source": "T-1"}], enqueue=ops.append), 0)
        self.assertEqual(ops, [])




class BoardSweepFieldLimitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.queue = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_raise_csv_field_size_limit_is_above_default(self):
        limit = guard.raise_csv_field_size_limit(10_000_000)
        self.assertGreaterEqual(limit, 10_000_000)

    def test_sweep_pending_board_survives_nul_and_oversized_field(self):
        path = self.queue / "pending-board-update.tsv"
        header = "task_id\tsheet\ttab\trow_or_key\tfield\tvalue\trecorded_at_et\n"
        good = "T-1\tboard\tTasks\tT-1\tStatus\tDone\t2026-11-26 10:48:27\n"
        later = "T-2\tboard\tTasks\tT-2\tStatus\tDone\t2026-11-29 04:55:46\n"
        # 200k NULs between two valid rows, plus one oversized text field.
        huge = "T-3\tboard\tTasks\tT-3\tNotes\t" + ("x" * 200_000) + "\t2026-11-29 05:00:00\n"
        path.write_bytes((header + good).encode() + (b"\x00" * 200_000) + (later + huge).encode())
        with self.assertRaises(Exception):
            import csv as _csv
            # Confirm the default cap would have failed on this file.
            old = _csv.field_size_limit(131072)
            try:
                with path.open(newline="", encoding="utf-8") as fh:
                    list(_csv.DictReader(fh, delimiter="\t"))
            finally:
                _csv.field_size_limit(old)
        out = guard.sweep_pending_board(self.queue, dry_run=True)
        self.assertNotIn("error", out)
        self.assertEqual(out["rewritten"], 0)
        rows = guard.read_tsv_dicts(path)
        ids = [r.get("task_id") for r in rows]
        self.assertIn("T-1", ids)
        self.assertIn("T-2", ids)
        self.assertIn("T-3", ids)

    def test_sweep_pending_board_is_idempotent_after_rewrite(self):
        path = self.queue / "pending-board-update.tsv"
        path.write_text(
            "task_id\tsheet\ttab\trow_or_key\tfield\tvalue\trecorded_at_et\n"
            "T-22002\tboard\tTasks\tT-22002\tBlocker / needs Rodney\t"
            "Resolved by needs_rodney_guard (missing_link): attach a link\t2026-11-30 18:05 ET\n",
            encoding="utf-8",
        )
        out = guard.sweep_pending_board(self.queue, dry_run=False)
        self.assertEqual(out["rewritten"], 0)
        # value unchanged
        rows = guard.read_tsv_dicts(path)
        self.assertTrue(rows[0]["value"].startswith("Resolved by needs_rodney_guard"))
        self.assertEqual(rows[0]["recorded_at_et"], "2026-11-30 18:05 ET")



class AgentQuestionAlertGateTests(unittest.TestCase):
    def test_finni_agent_question_is_rejected_not_system_alert(self):
        reason = (
            "Uncovered instinct question needs a human or Grok decision: "
            "Finni's pay range is $140k to $210k, which dips under your $170k floor. Apply anyway?"
        )
        d = guard.gate_alert("AGENT-QUESTION", reason)
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "standing_answer")
        self.assertIn("Apply", d.default)
        self.assertNotEqual(d.reason, "system_alert")

    def test_raise_alert_does_not_write_text_rodney_now_for_finni(self):
        import raise_alert
        tmp = tempfile.TemporaryDirectory()
        queue = Path(tmp.name)
        reason = (
            "Uncovered instinct question needs a human or Grok decision: "
            "Finni's pay range is $140k to $210k, which dips under your $170k floor. Apply anyway?"
        )
        result = raise_alert.raise_alert(queue, "AGENT-QUESTION", reason, send_imsg=False)
        self.assertEqual(result.get("imsg"), "gated")
        self.assertFalse(result.get("wrote"))
        self.assertFalse((queue / "ALERT-AGENT-QUESTION.flag").exists())
        tmp.cleanup()



# Isolation (capability status audit, Dec 4 2026): classify() consults the LIVE lesson store through
# postmortem.proven_path, so a lesson learned tonight re-labelled two fixed expectations (green_pr, vouch_pr_82) as
# "proven_path". These tests pin the guard's own rules, so the live lesson lookup is stubbed out for the module.
_PATCH_PROVEN = None


def setUpModule():
    global _PATCH_PROVEN
    import postmortem
    _PATCH_PROVEN = mock.patch.object(postmortem, "proven_path", lambda *a, **k: None)
    _PATCH_PROVEN.start()


def tearDownModule():
    if _PATCH_PROVEN:
        _PATCH_PROVEN.stop()


class PhysicalMailRouteTests(unittest.TestCase):
    """PostGrid (rules/PHYSICAL_MAIL_RULE.md): an ask that Rodney print or mail a letter is rejected and routed to tools/send_letter."""

    def test_print_and_mail_ask_is_routed_to_send_letter(self):
        d = guard.classify("Rodney: please print and mail the hardship letter to the creditor.", "PDF is ready in Drive.")
        self.assertEqual(d.action, "REJECT")
        self.assertIn("send_letter", d.default)

    def test_letter_stamp_ask_is_routed(self):
        d = guard.classify("Can you stamp and post the certified mail letter?", "")
        self.assertEqual(d.action, "REJECT")
        self.assertIn("send_letter", d.default)


def _load_scheduler_guard():
    """L-0147: the first dedupe test passed on a patched copy and failed on the copy the Mini scheduler loads.
    Import the guard from the path launchd runs (AGENT_QUEUE/tools, the health-sweep plist WorkingDirectory),
    falling back to this file's folder only when that path does not exist (CI checkout of the repo)."""
    import importlib.util
    root = Path(os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue") / "tools"
    path = root / "needs_rodney_guard.py"
    if not path.is_file():
        path = Path(__file__).resolve().parent / "needs_rodney_guard.py"
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location("needs_rodney_guard_scheduler", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, path


F0007_Q = ("*Needs you: 2 severe health items*\n"
           ":warning: Security: Follow-up F-0007 overdue 24 h: Save the Twilio API key from config/sms_provider.env "
           "into LastPass for the agent-sms role; verify by item name only, never print the secret\n"
           "• Security: Follow-up F-0010 overdue 24 h: Save the Linear personal API key (item name e.g. Linear API "
           "(agent-os-import / Income Lab)) from config/linear.env into LastPass once lpass")
F0010_Q = ("*Needs you: 3 severe health items*\n"
           ":warning: Security: Backup blocked: gitleaks flagged a possible secret in the latest backup\n"
           "• Security: Follow-up F-0007 overdue 42 h: Save the Twilio API key from config/sms_provider.env "
           "into LastPass for the agent-sms role; verify by item name only, never print the secret\n"
           "• Security: Follow-up F-0010 overdue 42 h: Save the Linear personal API key (item name e.g. Linear API "
           "(agent-os-import / Income Lab)) from config/linear.env into LastPass once lpass")
REROUTED = "escalation_gate_failing_step_missing (rerouted)"


class RerouteDedupeSchedulerPathTests(unittest.TestCase):
    """L-0147/F-0117: one F-0007/F-0010 health-sweep ask re-fired 94 'Execute default' tickets because the
    dedupe read back only line 1 of the question and cut the reason at the ')' of '(rerouted)'."""

    def setUp(self):
        self.g, self.path = _load_scheduler_guard()
        self.tmp = tempfile.TemporaryDirectory()
        self.q = Path(self.tmp.name)
        self.n = [9000000]

        def fake_ids(_queue, n):
            self.n[0] += 1
            return [self.n[0]]
        self.ids = mock.patch.object(self.g, "_allocate_ids", side_effect=fake_ids)
        self.ids.start()

    def tearDown(self):
        self.ids.stop()
        self.tmp.cleanup()

    def stage(self, question):
        return self.g.stage_default_ticket(self.q, question, "failing_step_missing (rerouted)", "Route to Codex: x",
                                           REROUTED, lane="headless")

    def tickets(self):
        return sorted(p.name for p in (self.q / "next-queue").glob("T-*"))

    def test_loaded_from_scheduler_path(self):
        self.assertEqual(Path(self.g.__file__).resolve(), self.path.resolve())

    def test_reason_keeps_rerouted_suffix(self):
        first = self.stage(F0007_Q)
        body = (Path(first["folder"]) / "TASK.md").read_text()
        self.assertEqual(self.g._parse_default_ticket(body), (REROUTED, F0007_Q))

    def test_unchanged_replay_returns_original_id(self):
        for q in (F0007_Q, F0010_Q):
            with self.subTest(q=q[:40]):
                first = self.stage(q)
                before = self.tickets()
                for _ in range(2):  # replay twice, hours change (digits are normalized)
                    again = self.stage(q.replace("overdue 24 h", "overdue 25 h").replace("overdue 42 h", "overdue 43 h"))
                    self.assertTrue(again.get("duplicate"), again)
                    self.assertEqual(again["folder"], first["folder"])
                self.assertEqual(self.tickets(), before)

    def test_line_two_change_creates_one_then_reuses(self):
        self.stage(F0007_Q)
        lines = F0007_Q.split("\n")
        changed = "\n".join([lines[0], ":warning: Security: Backup blocked: gitleaks flagged a secret", *lines[1:]])
        one = self.stage(changed)
        self.assertNotIn("duplicate", one)
        two = self.stage(changed)
        self.assertEqual(two["folder"], one["folder"])
        self.assertEqual(len(self.tickets()), 2)

    def test_change_past_120_chars_is_not_merged(self):
        first = self.stage(F0007_Q)
        tail = self.stage(F0007_Q.replace("Linear personal API key", "Stripe restricted API key"))
        self.assertNotEqual(tail["folder"], first["folder"])

    def test_different_reason_is_not_merged(self):
        first = self.stage(F0007_Q)
        other = self.g.stage_default_ticket(self.q, F0007_Q, "ctx", "Route to Codex: x",
                                            "escalation_gate_failing_step_missing", lane="headless")
        self.assertNotEqual(other["folder"], first["folder"])


class RerouteSigIgnoresMarkdownTests(unittest.TestCase):
    """T-483706: the health sweep sent one ask as Slack markdown and as a stripped copy; the raw
    punctuation made two signatures, so an open ticket never deduped and 56 tickets fired in a day."""

    REASON = "escalation_gate_failing_step_missing (rerouted)"
    MARKDOWN = ("*Needs you: 3 severe health items*\n"
                ":warning: Security: Backup blocked: gitleaks flagged a possible secret in the latest backup\n"
                "\u2022 Security: Follow-up F-0007 overdue 42 h: Save the Twilio API key into the vault")
    STRIPPED = ("Needs you 3 severe health items\n"
                "warning Security Backup blocked gitleaks flagged a possible secret in the latest backup\n"
                "\u2022 Security Follow-up F-0007 overdue 43 h Save the Twilio API key into the vault\n")
    CHANGED = STRIPPED + "\u2022 Security Follow-up F-0200 overdue 1 h Rotate the Stripe key\n"

    def _body(self, q):
        return ("default\n\nThis ticket exists because an ask to Rodney was rejected by "
                f"tools/needs_rodney_guard.py ({self.REASON}). Source task: n/a.\n\n"
                f"Original question: {q}\n\nContext: x\n")

    def test_markdown_and_stripped_share_sig(self):
        self.assertEqual(guard._full_question_sig(self.MARKDOWN, self.REASON),
                         guard._full_question_sig(self.STRIPPED, self.REASON))

    def test_changed_content_still_differs(self):
        self.assertNotEqual(guard._full_question_sig(self.CHANGED, self.REASON),
                            guard._full_question_sig(self.STRIPPED, self.REASON))

    def test_open_ticket_reused_across_formats(self):
        with tempfile.TemporaryDirectory() as d:
            t = Path(d) / "ready" / "T-1-escalation-gate-failing-step-missing-rerouted-ask"
            t.mkdir(parents=True)
            (t / "TASK.md").write_text(self._body(self.MARKDOWN), encoding="utf-8")
            self.assertEqual(guard.open_default_ticket_for(Path(d), self.STRIPPED, self.REASON), t)
            self.assertIsNone(guard.open_default_ticket_for(Path(d), self.CHANGED, self.REASON))


if __name__ == "__main__":
    unittest.main(verbosity=2)
