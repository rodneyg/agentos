"""Tests for LinkedIn 24h reply SLA tracking and escalation."""

from __future__ import annotations

import csv
import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import holidays  # noqa: E402
import linkedin_reply_sla as sla  # noqa: E402

ET = ZoneInfo("America/Detroit")
NOW = dt.datetime(2026, 11, 24, 10, 50, tzinfo=ET)


def write_tsv(path: Path, fields: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, delimiter="\t", extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fields})


class HoursWaitingTest(unittest.TestCase):
    def test_no_inbound_timestamp(self):
        self.assertIsNone(sla.hours_waiting("", "", NOW))

    def test_we_already_replied(self):
        self.assertEqual(
            sla.hours_waiting("2026-11-23 09:00:00 ET", "2026-11-24 08:46:00 ET", NOW),
            0.0,
        )

    def test_ten_hours_is_under_warn(self):
        hours = sla.hours_waiting("2026-11-24 00:50:00 ET", "", NOW)
        self.assertEqual(hours, 10.0)
        self.assertFalse(hours >= sla.SLA_WARN_HOURS)

    def test_twenty_one_hours_warns(self):
        hours = sla.hours_waiting("2026-11-23 13:50:00 ET", "", NOW)
        self.assertEqual(hours, 21.0)
        self.assertTrue(hours >= sla.SLA_WARN_HOURS)
        self.assertFalse(hours >= sla.SLA_LIMIT_HOURS)

    def test_twenty_five_hours_passes_limit(self):
        hours = sla.hours_waiting("2026-11-23 09:39:20 ET", "", NOW)
        self.assertEqual(hours, 25.2)
        self.assertTrue(hours >= sla.SLA_LIMIT_HOURS)


class ClassifyTest(unittest.TestCase):
    def test_person_02_excluded(self):
        self.assertEqual(sla.classify_kind("Person-02", "Acme"), "excluded")

    def test_company_06_excluded(self):
        self.assertEqual(sla.classify_kind("Person-06", "Company-06", role="Senior macOS"), "excluded")

    def test_inmail_job_is_hiring(self):
        self.assertEqual(
            sla.classify_kind("Person-59", "Kibu", "Remote Full-Stack SWE", "LinkedIn InMail"),
            "recruiter-hiring",
        )

    def test_cto_funding_is_high_stakes(self):
        self.assertEqual(
            sla.classify_kind("Person-13", "Company-17", notes="needs a CTO and funding"),
            "high-stakes",
        )

    def test_catch_up_is_economic(self):
        self.assertEqual(sla.classify_kind("Person-66", "Company-25", notes="holiday catch-up"), "economic")


class HolidayReplyTest(unittest.TestCase):
    def test_replies_allowed_on_thanksgiving(self):
        thanksgiving = dt.datetime(2026, 11, 26, 11, 0, tzinfo=ET)
        self.assertTrue(holidays.is_holiday(thanksgiving.date()))
        outreach = holidays.contact_gate(thanksgiving, is_reply=False, kind="linkedin-message")
        self.assertFalse(outreach.allow)
        self.assertTrue(sla.reply_allowed_on_holiday(thanksgiving))
        reply = holidays.contact_gate(thanksgiving, is_reply=True, kind="linkedin-message")
        self.assertTrue(reply.allow)
        self.assertEqual(reply.reason, "reply exception")


class LedgerAndEscalateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="li-sla-"))
        (self.tmp / "tools").mkdir()
        (self.tmp / "dispatch").mkdir()
        (self.tmp / "held").mkdir()
        write_tsv(self.tmp / "opportunities-seen.tsv", [
            "first_seen_et", "task", "source", "person", "company", "role", "date", "link", "action",
        ], [])
        write_tsv(self.tmp / "linkedin-instinct-staged.tsv", [
            "staged_at_et", "task_id", "conversation_key", "person", "company", "source", "link", "status",
        ], [])

    def _run(self, extra_rows, dry_run=False, enqueue=False):
        extra = self.tmp / "extra.tsv"
        write_tsv(extra, sla.LEDGER_FIELDS, extra_rows)
        return sla.run_sla(self.tmp, extra_paths=[extra], now=NOW, dry_run=dry_run, enqueue=enqueue)

    def test_economic_21h_is_staged(self):
        report = self._run([{
            "person": "Pat Example",
            "company": "Example Co",
            "kind": "economic",
            "last_from_them": "2026-11-23 13:50:00 ET",
            "our_last_reply": "",
            "conversation_key": "linkedin:https://www.linkedin.com/messaging/thread/test-pat",
            "link": "https://www.linkedin.com/messaging/thread/test-pat",
            "notes": "seeded test row",
        }])
        self.assertEqual(len(report["actions"]["staged"]), 1)
        self.assertTrue(report["actions"]["staged"][0]["report"]["staged"])
        task_id = report["actions"]["staged"][0]["report"]["staged"][0]["task_id"]
        # Live-style readback: the staged task exists on disk with the conversation key.
        folders = list((self.tmp / "held").glob(f"{task_id}-*"))
        self.assertEqual(len(folders), 1)
        text = (folders[0] / "TASK.md").read_text(encoding="utf-8")
        brief = (folders[0] / "message.txt").read_text(encoding="utf-8")
        self.assertIn("Pat Example", text)
        self.assertIn("linkedin:https://www.linkedin.com/messaging/thread/test-pat", text)
        self.assertIn("may go out on a US federal holiday", brief)
        with (self.tmp / sla.LEDGER_TSV).open(encoding='utf-8') as fh:
            ledger = list(csv.DictReader(fh, delimiter='\t'))
        match = [r for r in ledger if r["person"] == "Pat Example"][0]
        self.assertEqual(match["waiting_hours"], "21.0")
        self.assertEqual(match["owner"], "Instinct")
        self.assertEqual(match["status"], "escalated")

    def test_recruiter_21h_goes_to_instinct(self):
        report = self._run([{
            "person": "Person-59",
            "company": "Kibu",
            "kind": "recruiter-hiring",
            "last_from_them": "2026-11-23 13:50:00 ET",
            "our_last_reply": "",
            "conversation_key": "linkedin:https://www.linkedin.com/messaging/thread/test-seth",
            "link": "https://www.linkedin.com/messaging/thread/test-seth",
            "notes": "InMail about a role",
        }])
        self.assertEqual(report["actions"]["flagged"], [])
        self.assertEqual(len(report["actions"]["staged"]), 1)
        self.assertTrue(report["actions"]["staged"][0]["report"]["staged"])
        task_id = report["actions"]["staged"][0]["report"]["staged"][0]["task_id"]
        folders = list((self.tmp / "held").glob(f"{task_id}-*"))
        self.assertEqual(len(folders), 1)
        brief = (folders[0] / "message.txt").read_text(encoding="utf-8")
        self.assertIn("concise, warm, friendly", brief)
        self.assertIn("Do not attach a resume unless they asked for one", brief)
        row = [r for r in report["rows"] if r["person"] == "Person-59"][0]
        self.assertEqual(row["owner"], "Instinct")
        self.assertEqual(row["status"], "escalated")
        self.assertEqual(row["waiting_hours"], "21.0")
        cos = (self.tmp / sla.COS_REPORT).read_text(encoding="utf-8")
        self.assertIn("None waiting on a reply from Rodney right now", cos)
        self.assertNotIn("Person-59", cos)

    def test_approved_high_stakes_stays_with_instinct(self):
        report = self._run([{
            "person": "Person-13",
            "company": "Company-17",
            "kind": "high-stakes",
            "last_from_them": "2026-11-23 13:50:00 ET",
            "our_last_reply": "",
            "status": "escalated",
            "owner": "Instinct",
            "conversation_key": "linkedin:Person-13|company-17",
            "notes": "Rodney approved send 2026-11-24 11:13 ET",
        }], dry_run=True, enqueue=False)
        row = [r for r in report["rows"] if r["person"] == "Person-13"][0]
        self.assertEqual(row["status"], "escalated")
        self.assertEqual(row["owner"], "Instinct")
        self.assertEqual(report["actions"]["flagged"], [])
        self.assertEqual(report["actions"]["staged"], [])
        cos = (self.tmp / sla.COS_REPORT).read_text(encoding="utf-8")
        self.assertIn("None waiting on a reply from Rodney right now", cos)
        self.assertNotIn("Person-13", cos)

    def test_high_stakes_21h_still_flags_rodney(self):
        report = self._run([{
            "person": "Casey Investor",
            "company": "Fund Co",
            "kind": "high-stakes",
            "last_from_them": "2026-11-23 13:50:00 ET",
            "our_last_reply": "",
            "conversation_key": "linkedin:casey investor|fund co",
            "notes": "funding conversation",
        }])
        self.assertEqual(report["actions"]["staged"], [])
        self.assertEqual(len(report["actions"]["flagged"]), 1)
        self.assertEqual(report["actions"]["flagged"][0]["owner"], "Rodney")
        self.assertEqual([r for r in report["rows"] if r["person"] == "Casey Investor"][0]["status"], "held-for-Rodney")
        cos = (self.tmp / sla.COS_REPORT).read_text(encoding="utf-8")
        self.assertIn("Casey Investor", cos)
        self.assertIn("Draft only", cos)

    def test_sent_verified_staged_row_counts_as_our_reply(self):
        write_tsv(self.tmp / "linkedin-instinct-staged.tsv", [
            "staged_at_et", "task_id", "conversation_key", "person", "company", "source", "link", "status",
        ], [{
            "staged_at_et": "2026-11-21 19:51:22 ET",
            "task_id": "T-11081",
            "conversation_key": "linkedin:Person-49|yai capital",
            "person": "Person-49",
            "company": "Yai Capital",
            "source": "LinkedIn Messaging",
            "link": "",
            "status": "sent-verified-19:52-ET",
        }])
        report = sla.run_sla(self.tmp, now=NOW, dry_run=True, enqueue=False)
        nik = [r for r in report["rows"] if r["person"] == "Person-49"][0]
        self.assertEqual(nik["status"], "replied")
        self.assertEqual(nik["waiting_hours"], "0.0")
        self.assertEqual(nik["our_last_reply"], "2026-11-21 19:51:22 ET")
        self.assertEqual(report["actions"]["staged"], [])
        self.assertEqual(report["actions"]["flagged"], [])

    def test_ten_hours_not_escalated(self):
        report = self._run([{
            "person": "Sam Fresh",
            "company": "Fresh Co",
            "kind": "economic",
            "last_from_them": "2026-11-24 00:50:00 ET",
            "conversation_key": "linkedin:sam|fresh co",
        }], dry_run=True, enqueue=False)
        self.assertEqual(report["actions"]["staged"], [])
        self.assertEqual(report["actions"]["flagged"], [])
        row = [r for r in report["rows"] if r["person"] == "Sam Fresh"][0]
        self.assertEqual(row["waiting_hours"], "10.0")
        self.assertEqual(row["status"], "waiting")
        self.assertEqual(row["owner"], "Instinct")

    def test_already_replied_is_zero(self):
        report = self._run([{
            "person": "Person-31",
            "company": "Company-18 AI",
            "kind": "recruiter-hiring",
            "last_from_them": "2026-11-23 00:00:00 ET",
            "our_last_reply": "2026-11-24 08:46:40 ET",
            "conversation_key": "linkedin:Person-31|company-18 ai",
        }], dry_run=True, enqueue=False)
        row = [r for r in report["rows"] if r["person"] == "Person-31"][0]
        self.assertEqual(row["waiting_hours"], "0.0")
        self.assertEqual(row["status"], "replied")
        self.assertEqual(report["actions"]["flagged"], [])
        self.assertEqual(report["actions"]["staged"], [])

    def test_seth_over_24h_from_opportunity_row(self):
        write_tsv(self.tmp / "opportunities-seen.tsv", [
            "first_seen_et", "task", "source", "person", "company", "role", "date", "link", "action",
        ], [{
            "first_seen_et": "2026-11-23 09:39:20 ET",
            "task": "OS-20261123-0914",
            "source": "LinkedIn InMail",
            "person": "Person-59",
            "company": "Kibu",
            "role": "Remote Full-Stack SWE (Mobile)",
            "date": "2026-11-23",
            "link": "https://www.linkedin.com/messaging/thread/2-ZGUxZTRkNDctOGFkNS00MTNhLWFlM2ItZDljMDVjY2I5ZDExXzEwMA==/",
            "action": "recorded",
        }])
        report = sla.run_sla(self.tmp, now=NOW, dry_run=False, enqueue=False)
        over = [r for r in report["over_24"] if r["person"] == "Person-59"]
        self.assertEqual(len(over), 1)
        self.assertEqual(over[0]["waiting_hours"], "25.2")
        self.assertEqual(over[0]["owner"], "Instinct")
        self.assertEqual(over[0]["kind"], "recruiter-hiring")
        self.assertEqual(report["actions"]["flagged"], [])
        self.assertEqual(len(report["actions"]["staged"]), 1)

    def test_sheet_values_include_required_columns(self):
        rows = [sla.refresh_computed(sla.empty_row(
            person="Pat Example",
            company="Example Co",
            kind="economic",
            last_from_them="2026-11-23 13:50:00 ET",
            owner="Instinct",
            status="waiting",
        ), NOW)]
        values = sla.sheet_values(rows)
        self.assertEqual(values[0], sla.SHEET_HEADER)
        self.assertIn("Last reply from them", values[0])
        self.assertIn("Our last reply", values[0])
        self.assertIn("Waiting hours", values[0])
        self.assertIn("Owner", values[0])
        self.assertEqual(values[1][0], "Pat Example")
        self.assertEqual(values[1][5], "21.0")

    def test_later_inbound_after_our_send_reopens_wait(self):
        hours = sla.hours_waiting("2026-11-24 08:37:00 ET", "2026-11-24 08:20:00 ET", NOW)
        self.assertEqual(hours, 2.2)

    def test_person_merge_keeps_our_reply_and_exclusions(self):
        write_tsv(self.tmp / "opportunities-seen.tsv", [
            "first_seen_et", "task", "source", "person", "company", "role", "date", "link", "action",
        ], [{
            "first_seen_et": "2026-11-24 09:13:55 ET",
            "task": "OS-20261124-0910",
            "source": "LinkedIn InMail",
            "person": "Person-31",
            "company": "Company-18 AI",
            "role": "Founding engineer",
            "date": "2026-11-23",
            "link": "https://www.linkedin.com/messaging/thread/2-ZTQxZDBiMDktYTNlMC00NTY2LWFkMGEtNzgwMzUxYmJmNTZiXzEwMA==/",
            "action": "recorded",
        }, {
            "first_seen_et": "2026-11-23 13:13:37 ET",
            "task": "OS-20261123-1310",
            "source": "LinkedIn Messaging",
            "person": "Person-47",
            "company": "",
            "role": "Software engineering",
            "date": "2026-11-23",
            "link": "https://www.linkedin.com/messaging/thread/2-NzhhNDY3MzktYzlhOS01MGUyLWJkZmItNWI3MTdiMjZmNzFlXzAwMA==/",
            "action": "recorded",
        }, {
            "first_seen_et": "2026-11-21 13:27:35 ET",
            "task": "OS-20261121-1315",
            "source": "LinkedIn invitations",
            "person": "Person-39",
            "company": "COMPANY-22",
            "role": "General Partner",
            "date": "",
            "link": "",
            "action": "recorded",
        }])
        write_tsv(self.tmp / "linkedin-sweep-latest.tsv", sla.LEDGER_FIELDS, [
            {
                "person": "Person-31", "company": "Company-18 AI", "kind": "recruiter-hiring",
                "last_from_them": "2026-11-23 00:00:00 ET",
                "our_last_reply": "2026-11-24 08:46:40 ET",
                "conversation_key": "linkedin:Person-31|company-18 ai",
                "status": "replied", "notes": "roles that could fit",
            },
            {
                "person": "Person-47", "company": "Company-07", "kind": "excluded",
                "last_from_them": "2026-11-23 13:13:37 ET",
                "conversation_key": "linkedin:Person-47|company-07",
                "status": "skipped", "notes": "active interview; call already set",
            },
        ])
        report = sla.run_sla(self.tmp, now=NOW, dry_run=True, enqueue=False)
        names = {r["person"]: r for r in report["rows"]}
        self.assertNotIn("Person-39", names)
        jon = names["Person-31"]
        self.assertEqual(jon["waiting_hours"], "0.0")
        self.assertEqual(jon["status"], "replied")
        self.assertIn("linkedin.com/", jon["conversation_key"])
        trevor = names["Person-47"]
        self.assertEqual(trevor["kind"], "excluded")
        self.assertEqual(trevor["status"], "excluded")
        self.assertEqual(report["actions"]["staged"], [])




RESULT_FIXTURE = """# T-13567 RESULT
STATUS: SUCCESS

Verified from Instinct's DONE T-13567 report at 11:19:59 AM ET on Tue Nov 24, 2026 (America/Detroit), confirmed again at 11:20:10 AM ET. No meetings booked from these three. No exclusion flags. No resume attached.

1. Person-59 at Kibu: already covered. Instinct opened the live thread and found Rodney's message already last, so nothing was sent.

2. Person-13 at Company-17, sent 11:17 AM ET:
Thanks Person-13, glad to hear from you. A catch-up after Thanksgiving works for me. Would Mon Nov 30 at 11:30 AM or 3:00 PM ET work?

3. Person-41 (company not shown), sent 11:17 AM ET. Wednesday noon was dropped because Person-11 had already confirmed that slot:
Thanks Person-41, appreciate the context. Happy to hear what you are working on now. Would a quick call work? I'm free Eastern on Tue Nov 24 at 3:30 PM or Mon Nov 30 at 11:30 AM or 3:00 PM.
"""

RECONCILE_NOW = dt.datetime(2026, 11, 25, 17, 0, tzinfo=ET)


class InstinctResultReconcileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="li-instinct-"))
        (self.tmp / "tools").mkdir()
        (self.tmp / "dispatch").mkdir()
        (self.tmp / "held" / "T-13567-linkedin-approved-replies-seth-person-13-person-41-instinct").mkdir(parents=True)
        write_tsv(self.tmp / "opportunities-seen.tsv", [
            "first_seen_et", "task", "source", "person", "company", "role", "date", "link", "action",
        ], [])
        write_tsv(self.tmp / "linkedin-instinct-staged.tsv", [
            "staged_at_et", "task_id", "conversation_key", "person", "company", "source", "link", "status",
        ], [])
        write_tsv(self.tmp / sla.SWEEP_TSV, sla.LEDGER_FIELDS, [
            {
                "person": "Person-13",
                "company": "Company-17",
                "kind": "high-stakes",
                "last_from_them": "",
                "our_last_reply": "",
                "waiting_hours": "",
                "owner": "",
                "status": "held-for-Rodney",
                "escalated_at": "",
                "conversation_key": "linkedin:Person-13|company-17",
                "link": "",
                "notes": "CTO and funding; free after Thanksgiving. Draft ready, not sent.",
            },
        ])
        result = self.tmp / "held" / "T-13567-linkedin-approved-replies-seth-person-13-person-41-instinct" / "RESULT.md"
        result.write_text(RESULT_FIXTURE, encoding="utf-8")

    def test_parse_skips_covered_and_records_sends(self):
        rows = sla.parse_instinct_result_md(RESULT_FIXTURE, source=str(self.tmp / "held" / "T-13567-x" / "RESULT.md"))
        people = {r["person"]: r for r in rows}
        self.assertNotIn("Person-59", people)
        self.assertIn("Person-13", people)
        self.assertIn("Person-41", people)
        self.assertEqual(people["Person-13"]["company"], "Company-17")
        self.assertEqual(people["Person-13"]["status"], "replied")
        self.assertTrue(people["Person-13"]["our_last_reply"].startswith("2026-11-24 11:17"))
        self.assertEqual(people["Person-41"]["company"], "")
        self.assertTrue(people["Person-41"]["our_last_reply"].startswith("2026-11-24 11:17"))

    def test_stale_sweep_is_reconciled_and_rewritten(self):
        report = sla.run_sla(self.tmp, now=RECONCILE_NOW, dry_run=False, enqueue=False)
        by_person = {r["person"]: r for r in report["rows"]}
        self.assertEqual(by_person["Person-13"]["status"], "replied")
        self.assertTrue(by_person["Person-13"]["our_last_reply"].startswith("2026-11-24 11:17"))
        self.assertNotIn("Draft ready, not sent", by_person["Person-13"].get("notes") or "")
        self.assertIn("Person-41", by_person)
        self.assertEqual(by_person["Person-41"]["status"], "replied")
        self.assertTrue(by_person["Person-41"]["our_last_reply"].startswith("2026-11-24 11:17"))
        with (self.tmp / sla.SWEEP_TSV).open(encoding="utf-8") as fh:
            sweep = {r["person"]: r for r in csv.DictReader(fh, delimiter="\t")}
        self.assertEqual(sweep["Person-13"]["status"], "replied")
        self.assertTrue(sweep["Person-13"]["our_last_reply"].startswith("2026-11-24 11:17"))
        self.assertEqual(sweep["Person-41"]["status"], "replied")

    def test_stale_sweep_cannot_overwrite_instinct_truth_on_rerun(self):
        sla.run_sla(self.tmp, now=RECONCILE_NOW, dry_run=False, enqueue=False)
        write_tsv(self.tmp / sla.SWEEP_TSV, sla.LEDGER_FIELDS, [
            {
                "person": "Person-13",
                "company": "Company-17",
                "kind": "high-stakes",
                "last_from_them": "",
                "our_last_reply": "",
                "waiting_hours": "",
                "owner": "",
                "status": "held-for-Rodney",
                "escalated_at": "",
                "conversation_key": "linkedin:Person-13|company-17",
                "link": "",
                "notes": "Draft ready, not sent.",
            },
        ])
        report = sla.run_sla(self.tmp, now=RECONCILE_NOW, dry_run=False, enqueue=False)
        person_13 = [r for r in report["rows"] if r["person"] == "Person-13"][0]
        self.assertEqual(person_13["status"], "replied")
        self.assertTrue(person_13["our_last_reply"].startswith("2026-11-24 11:17"))



class LinkedInFreshnessHeartbeatTest(unittest.TestCase):
    """A successful LinkedIn inbox check with 0 new seen-rows must still mark the source fresh."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="li-fresh-"))
        write_tsv(self.tmp / "opportunities-seen.tsv", [
            "first_seen_et", "task", "source", "person", "company", "role", "date", "link", "action",
        ], [{
            "first_seen_et": "2026-12-02 17:18 ET",
            "task": "OS-20261202-1416",
            "source": "LinkedIn InMail",
            "person": "Person-19",
            "company": "AI venture",
            "role": "Senior Full Stack",
            "date": "2026-12-02",
            "link": "https://www.linkedin.com/messaging/",
            "action": "no-action",
        }])
        self.now = dt.datetime(2026, 12, 3, 11, 50, tzinfo=ET)

    def _write_sweep(self, name, status, sources, checkpoint="", result_extra=""):
        folder = self.tmp / "ready" / name
        folder.mkdir(parents=True)
        (folder / "RESULT.md").write_text(
            f"STATUS: {status}\n\n## Sources\n\n{result_extra}\n\n## How we verified\nDone.\n",
            encoding="utf-8",
        )
        (folder / "SOURCES.md").write_text(sources, encoding="utf-8")
        if checkpoint:
            (folder / "CHECKPOINT.md").write_text(checkpoint, encoding="utf-8")
        return folder

    def test_zero_new_items_without_later_evidence_is_stale(self):
        info = sla.linkedin_freshness(self.tmp, self.now)
        self.assertFalse(info["fresh"])
        self.assertEqual(info["newest_read"], "2026-12-02 17:18 ET")
        self.assertEqual(info["age_hours"], 18.5)

    def test_successful_linkedin_check_with_zero_new_seen_rows_is_fresh(self):
        self._write_sweep(
            "OS-20261203-1037-opportunity-sweep",
            "SUCCESS",
            "LinkedIn Messaging: checked; Focused loaded; checking Other, Unread, InMail, Message requests.\n",
            checkpoint=(
                "# Checkpoints\n"
                "- 2026-12-03 10:43 ET: Started; isolated browser smoke.\n"
                "- 2026-12-03 10:44 ET: LinkedIn Messaging loaded. Investigating filters.\n"
            ),
            result_extra=(
                "| LinkedIn Messaging | Checked Focused, Unread, InMail, and Other. "
                "No new undeduplicated item. |\n"
            ),
        )
        info = sla.linkedin_freshness(self.tmp, self.now)
        self.assertTrue(info["fresh"])
        self.assertEqual(info["newest_read"], "2026-12-03 10:44 ET")
        self.assertEqual(info["age_hours"], 1.1)
        # Item history is unchanged: still only the prior person row.
        people = [r for r in sla.load_tsv(self.tmp / "opportunities-seen.tsv") if (r.get("person") or "").strip()]
        self.assertEqual([r["person"] for r in people], ["Person-19"])

    def test_blocked_sweep_does_not_mark_fresh(self):
        self._write_sweep(
            "OS-20261203-0811-opportunity-sweep",
            "BLOCKED",
            "LinkedIn Messaging: blocked (browser host unavailable).\n",
            checkpoint="- 2026-12-03 08:20 ET: LinkedIn Messaging blocked.\n",
        )
        info = sla.linkedin_freshness(self.tmp, self.now)
        self.assertFalse(info["fresh"])
        self.assertEqual(info["newest_read"], "2026-12-02 17:18 ET")

    def test_last_read_file_alone_is_honored(self):
        path = self.tmp / "state" / "linkedin-last-read.txt"
        path.parent.mkdir(parents=True)
        path.write_text(
            "2026-12-03 10:45 ET\ntask=OS-20261203-1037\nsource=LinkedIn Messaging\naction=inbox-checked\n",
            encoding="utf-8",
        )
        info = sla.linkedin_freshness(self.tmp, self.now)
        self.assertTrue(info["fresh"])
        self.assertEqual(info["newest_read"], "2026-12-03 10:45 ET")

    def test_record_inbox_read_heartbeat_honored_without_invented_people(self):
        info = sla.record_linkedin_inbox_read(
            self.tmp,
            when=dt.datetime(2026, 12, 3, 10, 45, tzinfo=ET),
            task="OS-20261203-1037",
            source="LinkedIn Messaging",
        )
        self.assertEqual(info["newest_read"], "2026-12-03 10:45 ET")
        self.assertTrue(info["appended_heartbeat"])
        self.assertTrue((self.tmp / "state" / "linkedin-last-read.txt").is_file())
        rows = sla.load_tsv(self.tmp / "opportunities-seen.tsv")
        heartbeats = [r for r in rows if (r.get("action") or "") == "inbox-checked"]
        self.assertEqual(len(heartbeats), 1)
        self.assertEqual(heartbeats[0]["person"], "")
        self.assertEqual(heartbeats[0]["company"], "")
        self.assertEqual(heartbeats[0]["task"], "OS-20261203-1037")
        self.assertEqual(heartbeats[0]["source"], "LinkedIn Messaging")
        self.assertIsNone(sla.from_opportunity(heartbeats[0]))
        people = [r for r in rows if (r.get("person") or "").strip()]
        self.assertEqual([r["person"] for r in people], ["Person-19"])
        fresh = sla.linkedin_freshness(self.tmp, self.now)
        self.assertTrue(fresh["fresh"])
        self.assertEqual(fresh["newest_read"], "2026-12-03 10:45 ET")
        again = sla.record_linkedin_inbox_read(
            self.tmp,
            when=dt.datetime(2026, 12, 3, 10, 45, tzinfo=ET),
            task="OS-20261203-1037",
            source="LinkedIn Messaging",
        )
        self.assertFalse(again["appended_heartbeat"])
        rows2 = sla.load_tsv(self.tmp / "opportunities-seen.tsv")
        self.assertEqual(sum(1 for r in rows2 if (r.get("action") or "") == "inbox-checked"), 1)

    def test_stale_flag_clears_and_does_not_fire_when_fresh(self):
        sla.record_linkedin_inbox_read(
            self.tmp,
            when=dt.datetime(2026, 12, 3, 10, 45, tzinfo=ET),
            task="OS-20261203-1037",
        )
        flag = self.tmp / "ALERT-LINKEDIN-STALE.flag"
        flag.write_text("2026-12-03 10:37 ET\n")
        (self.tmp / "ALERT-LINKEDIN-STALE.flag.cleared").write_text("old\n")
        info = sla.ensure_fresh_linkedin(self.tmp, now=self.now, launch=True)
        self.assertTrue(info["fresh"])
        self.assertFalse(flag.exists())
        self.assertEqual((self.tmp / "ALERT-LINKEDIN-STALE.flag.cleared").read_text(), "old\n")
        self.assertTrue((self.tmp / "ALERT-LINKEDIN-STALE.flag.cleared-20261203-1150").exists())
        self.assertFalse((self.tmp / "state" / "linkedin-sla-refresh-last").exists())




if __name__ == "__main__":
    unittest.main()
