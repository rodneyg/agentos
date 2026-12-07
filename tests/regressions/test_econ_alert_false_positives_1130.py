"""Nov 28-30, 2026: ECON-DATA kept alerting on two false findings. (1) The Company-24 row, skipped as
SKIP-PAY/DEGREE/ONSITE and never submitted, was an "interview" because ONSITE matched the interview pattern.
(2) Two inbound threads returned by a Gmail Sent read were backfilled into sent-ledger.tsv as sends, then
reported as "ledger send(s) have no Gmail Sent record"."""
import csv, datetime as dt, json, unittest
from _rt import Base
import econ_refresh as er
import funnels as fn

NOW = dt.datetime(2026, 11, 28, 12, 0, tzinfo=er.now_et().tzinfo)
HDR = "sent_at_et\tto_norm\tsubject_norm\tbody_hash\tto\tsubject\tgmail_message_id\tthread_id\tsource\ttask\tstatus\n"
DATE = "Fri, Nov 27, 2026, 10:45 AM"
TID = "1a0000000000001d"


def inbound(tid=TID, date=DATE):
    return {"id": tid, "thread_id": tid, "subject": "Re: Support chat", "date": date,
            "senders": [{"email": "help@vendor.example", "name": "Help"}]}


class InterviewFlag(Base):
    def audit(self, **row):
        inp = er.inputs_dir(self.queue)
        base = {"Company": "Company-24", "URL": "https://jobs.example/1", "Status": "", "Stage": "",
                "Last update": "2026-11-28", "Recruiter reply": "", "Interview process": ""}
        base.update(row)
        with (inp / "jobs.csv").open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(base)); w.writeheader(); w.writerow(base)
        (inp / "gmail_threads_detail.json").write_text(json.dumps(
            {"as_of": er.stamp(NOW), "complete": True, "threads": []}))
        return er.stage_audit(self.queue, NOW)

    def test_skip_code_is_not_an_interview(self):
        out = self.audit(Status="SKIP-PAY/DEGREE/ONSITE", Stage="Not submitted")
        self.assertTrue(out["checked"])
        self.assertEqual((out["interview_flags"], out["unsupported"]), (0, []))

    def test_real_flags_still_reported(self):
        for row in ({"Status": "Onsite scheduled"}, {"Status": "SKIP-ONSITE", "Stage": "Phone screen"},
                    {"Status": "SKIP-ONSITE", "Interview process": "TRUE"}):
            self.assertEqual(len(self.audit(**row)["unsupported"]), 1, row)

    def test_shared_predicate(self):
        self.assertIsNone(fn.INTERVIEW_RE.search(fn.interview_blob("Skipped: onsite only", "Not submitted")))
        self.assertTrue(fn.INTERVIEW_RE.search(fn.interview_blob("Applied", "Assessment")))


class InboundCopy(Base):
    def days(self, sent_rows, inbound_rows):
        (er.inputs_dir(self.queue) / "gmail-days.json").write_text(json.dumps({"days": {"2026-11-27": {
            "inbound": {"complete": True, "rows": inbound_rows}, "sent": {"complete": True, "rows": sent_rows}}}}))

    def ledger(self):
        return list(csv.DictReader((self.queue / "sent-ledger.tsv").open(), delimiter="\t"))

    def test_backfill_skips_inbound_row_in_sent_results(self):
        (self.queue / "sent-ledger.tsv").write_text(HDR)
        self.days([inbound()], [inbound()])
        self.assertEqual(er.sent_backfill(self.queue, NOW), 0)
        self.assertEqual(self.ledger(), [])

    def test_backfill_skips_idless_row_without_me_even_at_new_time(self):
        # COS-224 on main: an id-less row is a send only when Gmail shows "me" as the last participant.
        (self.queue / "sent-ledger.tsv").write_text(HDR)
        self.days([inbound(date="Fri, Nov 27, 2026, 11:02 AM")], [inbound()])
        self.assertEqual(er.sent_backfill(self.queue, NOW), 0)

    def test_backfill_keeps_send_with_me(self):
        (self.queue / "sent-ledger.tsv").write_text(HDR)
        row = inbound(date="Fri, Nov 27, 2026, 11:02 AM")
        row["senders"].append({"email": "owner@example.com", "name": "me"})
        self.days([row], [inbound()])
        self.assertEqual(er.sent_backfill(self.queue, NOW), 1)

    def test_receipt_audit_separates_only_backfilled_inbound_rows(self):
        def line(tid, source, mid=""):
            return f"2026-11-27 10:45\ta@vendor.example\ts\t\ta@vendor.example\ts\t{mid}\t{tid}\t{source}\t\tsent\n"
        other, third = "1a0000000000001e", "1a0000000000001f"
        (self.queue / "sent-ledger.tsv").write_text(
            HDR + line(TID, "gmail-sent-backfill") + line(other, "gmail-sent") + line(third, "gmail-sent-backfill"))
        self.days([], [inbound(), inbound(other)])
        (er.inputs_dir(self.queue) / "gmail_sent_threads.json").write_text(json.dumps(
            {"as_of": er.stamp(NOW), "complete": True, "thread_ids": []}))
        out = er.receipt_audit(self.queue, NOW)
        self.assertEqual(out["inbound_rows_in_ledger"], [TID])
        self.assertEqual([r["thread_id"] for r in out["sends_missing_sent_record"]], [other, third])


if __name__ == "__main__":
    unittest.main()
