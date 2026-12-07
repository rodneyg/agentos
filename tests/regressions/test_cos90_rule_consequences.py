"""COS-90 Part B: Two-sided rule-consequence tests for all 8 Nov 24-25 gates + hold reason/resume audit."""
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

from _rt import Base, TOOLS, run
import apply_guard as ag
import build_batch as bb
import codex_quota as cq
import handoff_runner as hr
import holidays
import hold_resolver as hz
import offered_slots as os_mod
import outreach_sender as osend
import send_queue as sq


class TwoSidedRuleConsequences(Base):
    def test_1_meeting_guard_blocks_inside_and_resumes_outside_preserving_manual_pause(self):
        q = self.queue
        (q / "autopause.sh").write_text("#!/bin/bash\ntouch \"$(dirname \"$0\")/PAUSED\"\n", encoding="utf-8")
        (q / "resume.sh").write_text("#!/bin/bash\nrm -f \"$(dirname \"$0\")/PAUSED\"\n", encoding="utf-8")
        (q / "autopause.sh").chmod(0o755)
        (q / "resume.sh").chmod(0o755)
        meetings = q / "MEETINGS.tsv"
        meetings.write_text("2026-11-25T11:00:00-05:00\t2026-11-25T11:30:00-05:00\tInvestor Call\n", encoding="utf-8")

        mg = str(TOOLS / "meeting_guard.sh")
        # Inside [10:50, 11:35] -> must pause + write MEETING_PAUSE
        r_in = subprocess.run(["bash", mg, "--queue", str(q), "--meetings", str(meetings), "--now", "2026-11-25T10:51:00-05:00"],
                              capture_output=True, text=True, check=True)
        self.assertTrue((q / "PAUSED").exists(), r_in.stdout)
        self.assertTrue((q / "MEETING_PAUSE").exists(), r_in.stdout)

        # Outside window (11:36) -> must auto-resume and clear MEETING_PAUSE + PAUSED
        r_out = subprocess.run(["bash", mg, "--queue", str(q), "--meetings", str(meetings), "--now", "2026-11-25T11:36:00-05:00"],
                               capture_output=True, text=True, check=True)
        self.assertFalse((q / "PAUSED").exists(), r_out.stdout)
        self.assertFalse((q / "MEETING_PAUSE").exists(), r_out.stdout)

        # Manual PAUSED (no MEETING_PAUSE) outside window -> must NOT be removed
        (q / "PAUSED").write_text("manual pause\n", encoding="utf-8")
        subprocess.run(["bash", mg, "--queue", str(q), "--meetings", str(meetings), "--now", "2026-11-25T11:40:00-05:00"],
                       capture_output=True, text=True, check=True)
        self.assertTrue((q / "PAUSED").exists(), "manual PAUSED without MEETING_PAUSE must stay")

    def test_2_codex_quota_allows_high_pct_and_blocks_real_error_with_auto_resume(self):
        import time as _time
        now_ts = _time.time()
        # 97% quota with no real usage-limit error MUST still be allowed
        lim_ok = {"primary": {"used_percent": 97.0, "window_minutes": 10080, "resets_at": now_ts + 3600},
                  "rate_limit_reached_type": None, "_seen_mtime": now_ts}
        ok, why = cq.budget_allows(self.queue, 1, economic=True, limits=lim_ok, now=now_ts)
        self.assertTrue(ok, why)
        # Real provider limit error MUST block
        lim_err = {"primary": {"used_percent": 40.0, "window_minutes": 10080, "resets_at": now_ts + 3600},
                   "rate_limit_reached_type": "primary", "_seen_mtime": now_ts}
        ok_err, why_err = cq.budget_allows(self.queue, 1, economic=True, limits=lim_err, now=now_ts)
        self.assertFalse(ok_err)
        self.assertIn("provider", why_err)
        # Active CODEX_QUOTA.txt blocks, expired CODEX_QUOTA.txt auto-resumes
        past = cq.now_et() - dt.timedelta(minutes=5)
        cq.write_flag(self.queue, past, "429 Too Many Requests", source="test")
        blocked, _, _ = cq.is_blocked(self.queue)
        self.assertFalse(blocked, "expired CODEX_QUOTA.txt must auto-resume")

    def test_3_offered_slots_blocks_clash_and_allows_clean_offer(self):
        now = os_mod.now_et("2026-11-25 10:30")
        cal = self.queue / "state" / "calendar-busy.json"
        cal.parent.mkdir(parents=True, exist_ok=True)
        cal.write_text(json.dumps({"fetched_at": os_mod.fmt(now), "busy": [
            {"start": "2026-12-01 14:00", "end": "2026-12-01 14:30", "summary": "Company-10"}
        ]}), encoding="utf-8")
        # Blocked: clashes with calendar
        ok_bad, why_bad = os_mod.reserve(self.queue, "A <contact-381e9b6e@example.com>", "t1", "email", "codex", ["2026-12-01 14:00"], now=now)
        self.assertFalse(ok_bad)
        self.assertIn("Company-10", str(why_bad))
        # Allowed: clean slot >= 2 business days out
        ok_good, why_good = os_mod.reserve(self.queue, "A <contact-381e9b6e@example.com>", "t1", "email", "codex", ["2026-12-01 11:00"], now=now)
        self.assertTrue(ok_good, why_good)
        # Blocked: second person cannot double-book the same slot
        ok_dup, _ = os_mod.reserve(self.queue, "B <contact-58db0097@example.com>", "t2", "email", "claude", ["2026-12-01 11:00"], now=now)
        self.assertFalse(ok_dup)

    def test_4_gsync_status_no_regress_blocks_backward_and_allows_forward(self):
        js = (
            "import { statusRegresses, dropStatusRegressions } from './tools/sheets_code_writer.mjs';"
            "const g = [['ID','Status'],['T-1','Done'],['T-2','Todo']];"
            "const w = [[2,2,'Ready (staged)'],[3,2,'Done']];"
            "const r = dropStatusRegressions(w, g, 2);"
            "if (!statusRegresses('Done','Todo') || statusRegresses('Todo','Done')) process.exit(2);"
            "if (r.keep.length !== 1 || r.keep[0][0] !== 3 || r.dropped.length !== 1) process.exit(3);"
        )
        proc = subprocess.run(["node", "-e", js], cwd=str(TOOLS.parent), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_5_address_and_phone_application_skip_two_sided(self):
        # Required phone field -> MUST block
        def fake_post_phone(_body):
            return {"data": {"jobPosting": {"id": "1", "applicationForm": {"sections": [{"fieldEntries": [
                {"isRequired": True, "field": {"title": "Phone Number"}},
                {"isRequired": True, "field": {"title": "Full Name"}},
            ]}]}}}}
        self.assertEqual(bb.ashby_form_blockers("co", "1", post=fake_post_phone), ["Phone Number"])

        # Required street address -> MUST block
        def fake_post_addr(_body):
            return {"data": {"jobPosting": {"id": "2", "applicationForm": {"sections": [{"fieldEntries": [
                {"isRequired": True, "field": {"title": "Home Address"}},
            ]}]}}}}
        self.assertEqual(bb.ashby_form_blockers("co", "2", post=fake_post_addr), ["Home Address"])

        # Optional phone/address + normal required fields -> MUST allow
        def fake_post_ok(_body):
            return {"data": {"jobPosting": {"id": "3", "applicationForm": {"sections": [{"fieldEntries": [
                {"isRequired": True, "field": {"title": "Full Name"}},
                {"isRequired": True, "field": {"title": "Email"}},
                {"isRequired": False, "field": {"title": "Phone Number"}},
                {"isRequired": False, "field": {"title": "Street Address"}},
            ]}]}}}}
        self.assertEqual(bb.ashby_form_blockers("co", "3", post=fake_post_ok), [])
        self.assertTrue(ag.form_skip_reason([{"required": True, "label": "Mobile Phone"}]))
        self.assertEqual(ag.form_skip_reason([{"required": True, "label": "LinkedIn URL"}, {"required": False, "label": "Phone"}]), "")

        # Handoff message must NOT leak Rodney's phone or street address and MUST instruct skipping them
        msg = hr.render("dots", "T-9001", [{"company": "Co", "role": "Senior Engineer", "url": "https://jobs.ashbyhq.com/co/1"}], False)
        self.assertNotIn("555-010-0100", msg)
        self.assertNotIn("55555", msg)
        self.assertIn("street address, or a phone number", msg)

    def test_6_exclusions_block_all_active_and_allow_clean(self):
        import apply_stager as astg
        import discover_expand as de
        ex = ag.active_exclusions(ag.EXCLUSIONS, dt.date(2026, 11, 25))
        for bad in ("Company-01", "Company-02", "Company-03", "Company-04", "Company-05", "Company-06", "Company-07", "Company-08"):
            self.assertTrue(any(k in ex for k in ag.company_keys(bad)), f"missing apply exclusion: {bad}")
        for bad in ("Company-01", "Company-02", "Company-03", "Company-04", "Company-05", "Company-06", "Company-07", "Company-08",
                    "FormerCo", "PartnerCo", "Person-01", "Person-02"):
            self.assertTrue(de.excluded(bad) and any(k in bad.lower() for k in astg.EXCLUDED), f"missing exclusion: {bad}")
        for good in ("Acme Robotics", "Zzqx Software"):
            self.assertFalse(any(k in ex for k in ag.company_keys(good)), f"false apply exclusion: {good}")
            self.assertFalse(de.excluded(good) or any(k in good.lower() for k in astg.EXCLUDED), f"false exclusion: {good}")

    def test_7_day_after_holiday_allows_wednesday_and_blocks_thu_through_sun_with_mon_resume(self):
        # Wednesday Nov 25 2026 MUST allow cold outreach AND meeting scheduling
        wed = dt.datetime(2026, 11, 25, 10, 30, tzinfo=holidays.ET)
        self.assertTrue(holidays.is_business_day(wed.date()))
        g_wed = holidays.contact_gate(wed, kind="outreach")
        self.assertTrue(g_wed.allow, g_wed)

        # Thu Nov 26 (Thanksgiving), Fri Nov 27 (Day after Thanksgiving), Sat Nov 28, Sun Nov 29 MUST block cold outreach until Mon Nov 30
        for day in (26, 27, 28, 29):
            when = dt.datetime(2026, 11, day, 10, 0, tzinfo=holidays.ET)
            self.assertFalse(holidays.is_business_day(when.date()), f"Nov {day} must not be a meeting business day")
            g = holidays.contact_gate(when, kind="outreach")
            self.assertFalse(g.allow, f"Nov {day} must block cold outreach")
            self.assertEqual(g.defer_until.date(), dt.date(2026, 11, 30), f"Nov {day} must resume Mon Nov 30")
            # Replies and applications continue even during the blackout
            self.assertTrue(holidays.contact_gate(when, is_reply=True, kind="email").allow)
            self.assertTrue(holidays.contact_gate(when, kind="application").allow)

        # Mon Nov 30 resumes automatically
        mon = dt.datetime(2026, 11, 30, 9, 0, tzinfo=holidays.ET)
        self.assertTrue(holidays.is_business_day(mon.date()))
        self.assertTrue(holidays.contact_gate(mon, kind="outreach").allow)

    def test_8_duplicate_send_blocks_resend_and_allows_distinct_reply_or_recipient(self):
        os.environ["SEND_QUEUE_PATH"] = str(self.queue / "send-queue.tsv")
        os.environ["SENT_LEDGER_PATH"] = str(self.queue / "sent-ledger.tsv")
        os.environ["GMAIL_SENT_INDEX_PATH"] = str(self.queue / "gmail-sent-index.tsv")
        os.environ["SEND_QUEUE_LOCK"] = str(self.queue / "send-queue.lock")
        import importlib
        importlib.reload(sq)
        row = sq.ledger_row(to="contact-39755984@example.com", subject="Quick WCAG note - Acme",
                            body="Original outreach body about button target.", message_id="m1", thread_id="th1",
                            task="T-1", source="test", status="sent", sent_at=sq.fmt_et(sq.now_et()))
        sq._upsert_ledger_and_index(row, also_index=True)

        # Duplicate cold send or identical body -> MUST block
        self.assertTrue(sq.find_duplicates("contact-39755984@example.com", "Quick WCAG note - Acme", "Original outreach body about button target."))
        self.assertTrue(sq.find_duplicates("contact-39755984@example.com", "Re: Quick WCAG note - Acme", "Original outreach body about button target."))

        # Genuine follow-up reply with new body OR different recipient -> MUST allow
        self.assertEqual(sq.find_duplicates("contact-39755984@example.com", "Re: Quick WCAG note - Acme", "Thanks, Tuesday at 11am ET works!",
                                            reply=True, thread_id="th1"), [])
        self.assertEqual(sq.find_duplicates("contact-d193b332@example.com", "Quick WCAG note - Beta", "Fresh outreach body."), [])

    def test_9_hold_audit_flags_missing_reason_or_resume_and_passes_complete_holds(self):
        (self.queue / "ready" / "T-1-good").mkdir(parents=True)
        (self.queue / "ready" / "T-1-good" / "HOLD").write_text(
            "LinkedIn security checkpoint hit at 3:17 PM Nov 20; paused until Rodney clears it.\n", encoding="utf-8"
        )
        (self.queue / "ready" / "T-2-no-resume").mkdir(parents=True)
        (self.queue / "ready" / "T-2-no-resume" / "HOLD").write_text(
            "Held out of Claude scheduled windows: this lane must not merge PRs.\n", encoding="utf-8"
        )
        (self.queue / "ready" / "T-3-no-reason").mkdir(parents=True)
        (self.queue / "ready" / "T-3-no-reason" / "HOLD").write_text("HOLD\n", encoding="utf-8")

        res = hz.audit_holds(self.queue)
        self.assertEqual(res["total"], 3)
        self.assertEqual(res["valid"], 1)
        by_task = {x["task"]: x["missing"] for x in res["flagged"]}
        self.assertNotIn("T-1-good", by_task)
        self.assertEqual(by_task["T-2-no-resume"], ["resume_condition"])
        self.assertEqual(by_task["T-3-no-reason"], ["reason", "resume_condition"])


if __name__ == "__main__":
    run()
