"""Regression tests for Nov 24 2026 evening learning-loop audit (t1237u item 5)."""
import datetime as dt
import json
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

from _rt import Base, run
import discovery_strategies as ds
import opportunity_engine as oe
import lead_scout as ls
import outreach_stager as os_

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))
import check_offer_receipts as cor

ET = ZoneInfo("America/Detroit")


class SearchRotationLearning(Base):
    def test_exhausted_debate_phrases_retired_and_arms_replaced(self):
        for stale in ("manual process", "spreadsheet for", "struggling with", "how do you track"):
            self.assertNotIn(stale, ds.PHRASES)
        for stale_arm in ("is there a tool", "looking for a tool", "wish there was", "how do you manage", "alternative to"):
            self.assertNotIn(stale_arm, oe.HN_PAIN_ARMS)
        st = {"arms": {
            "hn-pain|is there a tool": {"family": "hn-pain", "query": "is there a tool", "origin": "registry", "runs": 15, "qualified": 0},
            "hn-pain|alternative to": {"family": "hn-pain", "query": "alternative to", "origin": "registry", "runs": 12, "qualified": 0},
        }}
        oe.ensure_arms(st, set())
        self.assertNotIn("hn-pain|is there a tool", st["arms"])
        self.assertNotIn("hn-pain|alternative to", st["arms"])
        self.assertIn("hn-pain|vibe coded", st["arms"])
        self.assertIn("hn-pain|need help fixing", st["arms"])


class AutoAckDetection(Base):
    def test_yield_report_catches_cx_helpdesk_auto_acks_from_thread_detail(self):
        now = time.time()
        when = dt.datetime.fromtimestamp(now - 3600, tz=ET).strftime("%Y-%m-%d %H:%M")
        (self.queue / "sent-ledger.tsv").write_text(
            "sent_at_et\tto_norm\tsubject\tsubject_norm\tthread_id\tsource\tstatus\n"
            f"{when}\contact-465bd3b8@example.com\tBikes contrast issue\tbikes contrast issue\tt_auto1\ta11y\tsent\n"
            f"{when}\contact-4ab6f245@example.com\tCatching up\tcatching up\tt_human1\tmanual\tsent\n"
        )
        (self.queue / "email-reply-sla.tsv").write_text(
            "thread_id\tsubject\tstatus\n"
            "t_auto1\tRe: Bikes contrast issue\treplied\n"
            "t_human1\tRe: Catching up\treplied\n"
        )
        (self.queue / "funnels" / "inputs").mkdir(parents=True, exist_ok=True)
        (self.queue / "funnels" / "inputs" / "gmail_threads_detail.json").write_text(json.dumps({
            "t_auto1": {"messages": [{"body": "Thanks for contacting BikesOnline! Your request has been successfully received!"}]},
            "t_human1": {"messages": [{"body": "Hey Rodney, happy to chat Thursday at 2pm."}]},
        }))
        rep = ds.yield_report(self.queue, now=now, days=3.0)
        by_t = {r["template"]: r for r in rep["outreach"]}
        self.assertEqual(by_t["a11y-audit"]["auto_acks"], 1)
        self.assertEqual(by_t["a11y-audit"]["human_replies"], 0)
        self.assertEqual(by_t["investor-catchup"]["human_replies"], 1)


class OutreachTargetingAndAllocation(Base):
    def test_lead_scout_prefers_non_cx_role_addresses_over_support_or_orders(self):
        html = "Contact contact-74230ff7@example.com or contact-9a4fba59@example.com or contact-0c3e85db@example.com or contact-6306f1b0@example.com"
        saved = ls.get
        ls.get = lambda url, timeout=12: (200, url, html)
        self.addCleanup(setattr, ls, "get", saved)
        picked = ls.emails("acme.com")
        self.assertIsNotNone(picked)
        self.assertEqual(picked[0], "contact-0c3e85db@example.com")
        self.assertTrue(ls.is_cx_email("contact-9a4fba59@example.com"))
        self.assertFalse(ls.is_cx_email("contact-0c3e85db@example.com"))

    def test_outreach_stager_filters_cx_queues_and_caps_from_experiment_config(self):
        (self.queue / "config").mkdir(parents=True, exist_ok=True)
        (self.queue / "config" / "outreach-experiment.json").write_text(json.dumps({
            "cx_queue_prefixes": ["support", "orders"],
            "templates": {"a11y-audit": {"max_daily": 4, "batch_size": 2, "exclude_cx_queues": True}},
        }))
        d = self.home / "T-10796-ada-outreach-send-remaining-1122" / "evidence"
        d.mkdir(parents=True)
        (d / "sends.tsv").write_text(
            "company\tdomain\tto\tsubject\tstatus\tskip_reason\n"
            "Support Co\tsup.com\contact-6cf5090a@example.com\tIssue\tskipped\tdaily-cap-reached\n"
            "Founder Co\tfnd.com\contact-7ec04aae@example.com\tIssue\tskipped\tdaily-cap-reached\n"
        )
        cands = os_.candidates(self.queue, self.home)
        self.assertEqual([c["to"] for c in cands], ["contact-0cab05ce@example.com"])


class OfferExposureGate(Base):
    def test_self_generated_checkouts_do_not_trigger_offer_kill(self):
        (self.queue / "funnels" / "inputs").mkdir(parents=True, exist_ok=True)
        t0 = "2026-11-24T10:00:00-05:00"
        t1 = "2026-11-24T10:00:10-05:00"
        (self.queue / "funnels" / "inputs" / "checkout-sessions.json").write_text(json.dumps([
            {"id": "cs_1", "payment_link": "plink_1UdzdRHt9IYnE5Io3NkVFsTX", "created_et": t0, "status": "open", "payment_status": "unpaid", "customer_email": None},
            {"id": "cs_2", "payment_link": "plink_1UdzdRHt9IYnE5Io3NkVFsTX", "created_et": t1, "status": "open", "payment_status": "unpaid", "customer_email": None},
        ]))
        state = cor.default_state()
        cor.record_placement(state, dt.datetime(2026, 11, 20, 17, 11, tzinfo=ET), ["https://www.reddit.com/r/forhire/comments/1y1gc5x/"])
        exp = cor.exposure_for_plinks(self.queue, ["plink_1UdzdRHt9IYnE5Io3NkVFsTX"], state)
        self.assertEqual(exp["possible_real"], 0)
        self.assertEqual(exp["self_generated"], 2)
        self.assertEqual(cor.verdict_for(state, 0, dt.datetime(2026, 11, 25, 17, 5, tzinfo=ET), exposure=exp),
                         "INSUFFICIENT_EXPOSURE")


class RulesEncoding(Base):
    def test_task_rules_and_agents_md_encode_learning_loop_rules(self):
        q = Path(__file__).resolve().parents[2]
        tr = (q / "TASK_RULES.md").read_text(encoding="utf-8")
        self.assertIn("Free-text application questions (L0260)", tr)
        self.assertIn("Ask Rodney, never hedge on intent", tr)
        self.assertIn("Offer kill exposure gate", tr)
        self.assertIn("Outreach inbox targeting and auto-ack hygiene", tr)


if __name__ == "__main__":
    run()
