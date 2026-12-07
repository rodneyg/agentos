"""Incident COS-42 (Nov 22 2026): sending an already-written outreach draft was deferred behind the Codex limit
(T-11972 Brumate, 3 INFRA_FAIL attempts) although sending is mechanical. tools/outreach_sender.py sends a
finished draft through Gmail web with no Codex, never writes copy, keeps the daily cap, never resends,
and records the Gmail id and thread id. Stubs only: nothing here sends mail or opens a browser.
"""
import datetime as dt
import unittest
from pathlib import Path
from _rt import Base, run

import business_footer  # noqa: E402
CLOSE = business_footer.close()
BODY = ("Hi Acme team,\n\nI did a short WCAG review of acme.example and found a Shopify theme issue. On the cart page, the "
        "button that removes an item is 20 pixels wide and sits too close to the neighboring controls, so it is easy to miss "
        "with a finger or a keyboard focus ring. The gift card field also has a label that does not match its visible text.\n\n"
        "Those changes are the scope of this offer. I can apply them in a duplicate Shopify theme and leave you dated "
        "before-and-after checks for $1,500, paid only after you confirm the issues are gone.\n\n"
        "If this is useful, reply and I will send the exact pages and the proposed theme changes.\n\n"
        "Example Owner Jr.\n\n" + CLOSE)
GOOD = {"company": "Acme", "to": "contact-5255f23d@example.com", "subject": "Cart remove button size", "body": BODY, "task": "T-1"}
APPROVED = {"contact-5255f23d@example.com": {}}


class OutreachSender(Base):
    def setUp(self):
        super().setUp()
        import outreach_sender as o
        self.o = o
        self._real_pace = o.pace_block
        o.pace_block = lambda q, w=None: ""   # pacing has its own tests below; keep these clock-independent
        self.addCleanup(setattr, o, "pace_block", self._real_pace)
        self._real_process = o.process_draft
        _et = dt.datetime.now().astimezone().tzinfo
        def _proc(queue, draft, task_dir, approved, dry_run=False, send=o.gmail, check=o.sq, when=None, lint_fn=None):
            if when is None:
                when = dt.datetime(2026, 11, 25, 12, 0, tzinfo=_et)
            return self._real_process(queue, draft, task_dir, approved, dry_run=dry_run, send=send, check=check, when=when, lint_fn=lint_fn)
        o.process_draft = _proc
        self.addCleanup(setattr, o, "process_draft", self._real_process)
        self.task = self.home / "T-1"
        self.task.mkdir(parents=True, exist_ok=True)
        self.calls = []

    def _stubs(self, sent_rows=None, check_rc=0, send_result=None):
        def send(req, timeout=0):
            self.calls.append(("gmail", req["mode"]))
            if req["mode"] == "sent-search":
                return {"ok": True, "rows": sent_rows or []}
            return send_result or {"ok": True, "sent": True, "id": "abc123", "thread_id": "thr456"}

        def check(cmd, *a, body_file=None):
            self.calls.append(("sq", cmd))
            return (check_rc if cmd == "check" else 0), "stub"
        return send, check

    def test_lint_accepts_good_draft_and_rejects_bad(self):
        o = self.o
        self.assertEqual(o.lint(GOOD, set(APPROVED)), [])
        bad = lambda **k: o.lint({**GOOD, **k}, set(APPROVED))
        self.assertTrue(bad(body=BODY.replace("scope", "scope \u2014")))
        self.assertTrue(bad(body=BODY.replace("Shopify theme", "Shopify theme LLC")))
        self.assertTrue(bad(body=BODY.replace(CLOSE, "Thanks")))
        self.assertTrue(bad(to="contact-581743d1@example.com"))  # not a published, screened address
        self.assertTrue(bad(body=BODY.replace("$1,500", "$900")))
        self.assertTrue(bad(subject="Hi"))

    def test_send_order_and_ids_recorded(self):
        send, check = self._stubs()
        r = self.o.process_draft(self.queue, dict(GOOD), self.task, APPROVED, send=send, check=check)
        self.assertEqual(r["status"], "sent", r)
        self.assertEqual((r["message_id"], r["thread_id"]), ("abc123", "thr456"))
        self.assertEqual(self.calls, [("sq", "check"), ("gmail", "sent-search"), ("sq", "reserve"), ("gmail", "send"), ("sq", "record-sent")])

    def test_never_resends(self):
        send, check = self._stubs(sent_rows=[{"id": "old1", "subject": "x", "date": "d"}])
        r = self.o.process_draft(self.queue, dict(GOOD), self.task, APPROVED, send=send, check=check)
        self.assertEqual(r["skip_reason"], "already-in-gmail-sent")
        self.assertNotIn(("gmail", "send"), self.calls)
        # ledger hit
        (self.queue / "sent-ledger.tsv").write_text("sent_at_et\tto_norm\tstatus\tgmail_message_id\n2026-11-20 10:00\contact-05afe3ea@example.com\tsent\tzz\n")
        self.calls.clear()
        send, check = self._stubs()
        r = self.o.process_draft(self.queue, dict(GOOD), self.task, APPROVED, send=send, check=check)
        self.assertEqual(r["skip_reason"], "already-in-ledger")
        self.assertEqual(self.calls, [])

    def test_check_failure_and_unconfirmed_send_do_not_send_or_record(self):
        send, check = self._stubs(check_rc=6)
        r = self.o.process_draft(self.queue, dict(GOOD), self.task, APPROVED, send=send, check=check)
        self.assertEqual(r["status"], "skipped")
        self.assertNotIn(("gmail", "send"), self.calls)
        self.calls.clear()
        send, check = self._stubs(send_result={"ok": False, "sent": "unknown", "error": "not in Sent"})
        r = self.o.process_draft(self.queue, dict(GOOD), self.task, APPROVED, send=send, check=check)
        self.assertEqual(r["status"], "skipped")
        self.assertIn("do not retry blindly", r["skip_reason"])
        self.assertNotIn(("sq", "record-sent"), self.calls)

    def test_retry_after_unsent_reservation_skips_check_but_still_checks_sent(self):
        day = "2026-11-25"  # the fixed `when` process_draft is given above; never the live clock (t1415u)
        (self.queue / "sent-ledger.tsv").write_text(
            "sent_at_et\tto_norm\tsubject_norm\tbody_hash\tto\tsubject\tgmail_message_id\tthread_id\tsource\ttask\tstatus\n"
            f"{day} 09:00\contact-05afe3ea@example.com\tcart remove button size\th\contact-05afe3ea@example.com\tCart remove button size\t\t\treserve\tT-1\tpending\n")
        send, check = self._stubs()
        r = self.o.process_draft(self.queue, dict(GOOD), self.task, APPROVED, send=send, check=check)
        self.assertEqual(r["status"], "sent", r)
        # Nov 24: check still runs for a held retry (exclusions, suppression); only our own pending row may be ignored
        self.assertEqual(self.calls, [("sq", "check"), ("gmail", "sent-search"), ("gmail", "send"), ("sq", "record-sent")])
        # an unconfirmed send leaves a marker that blocks any blind retry
        self.calls.clear()
        send, check = self._stubs(send_result={"ok": False, "sent": "unknown", "error": "x"})
        self.o.process_draft(self.queue, dict(GOOD), self.task, APPROVED, send=send, check=check)
        self.calls.clear()
        send, check = self._stubs()
        r = self.o.process_draft(self.queue, dict(GOOD), self.task, APPROVED, send=send, check=check)
        self.assertIn("uncertain", r["skip_reason"])
        self.assertEqual(self.calls, [("gmail", "sent-search")])   # fresh marker: re-read Sent, never send

    # ---- Nov 24 2026 (Rodney t1169u): Sent check outage, midnight burst, uncertain sends that blocked forever
    def test_pacing_window_holiday_and_hourly(self):
        o = self.o
        o.pace_block = self._real_pace
        et = dt.datetime.now().astimezone().tzinfo
        self.assertIn("outside-send-window", o.pace_block(self.queue, dt.datetime(2026, 11, 25, 0, 30, tzinfo=et)))
        self.assertEqual(o.pace_block(self.queue, dt.datetime(2026, 11, 25, 10, 0, tzinfo=et)), "")
        self.assertEqual(o.pace_block(self.queue, dt.datetime(2026, 11, 26, 10, 0, tzinfo=et)), "us-federal-holiday")
        rows = ["sent_at_et\tto_norm\tstatus\tgmail_message_id\tsource"] + [f"2026-11-25 09:{10 + i:02d}\tx{i}@e.example\tsent\tid{i}\tgmail-sent" for i in range(o.HOURLY_CAP)]
        (self.queue / "sent-ledger.tsv").write_text("\n".join(rows) + "\n")
        self.assertIn("hourly-pace", o.pace_block(self.queue, dt.datetime(2026, 11, 25, 9, 50, tzinfo=et)))
        self.assertEqual(o.pace_block(self.queue, dt.datetime(2026, 11, 25, 11, 0, tzinfo=et)), "")
        send, check = self._stubs()
        # 00:30 is outside 6 AM-5 PM ET: hours gate holds it (does not call Gmail).
        r = o.process_draft(self.queue, dict(GOOD), self.task, APPROVED, send=send, check=check, when=dt.datetime(2026, 11, 25, 0, 30, tzinfo=et))
        self.assertIn("deferred until 2026-11-25 06:01", r["skip_reason"], r)
        self.assertEqual(self.calls, [])
        # 9:50 is inside hours; the hourly cap is full, so pacing blocks before Gmail.
        r = o.process_draft(self.queue, dict(GOOD), self.task, APPROVED, send=send, check=check, when=dt.datetime(2026, 11, 25, 9, 50, tzinfo=et))
        self.assertTrue(r["skip_reason"].startswith("paced: "), r)
        self.assertEqual(self.calls, [])

    def test_subject_form_topic_dash_name(self):
        o = self.o
        self.assertEqual(o.subject_form("Text contrast", "Huk"), "Text contrast - Huk")
        self.assertEqual(o.subject_form("Reliability review - PhysicsX", "PhysicsX"), "Reliability review - PhysicsX")
        self.assertEqual(o.subject_form("Text contrast \u2014 Huk", "Huk"), "Text contrast - Huk")
        send, check = self._stubs()
        r = o.process_draft(self.queue, dict(GOOD), self.task, APPROVED, send=send, check=check)
        self.assertEqual(r["subject"], "Cart remove button size - Acme")

    def test_held_block_only_own_pending_row(self):
        o = self.o
        own = "relationship-blocked\nemail contact-5255f23d@example.com already in relationships (sent-ledger) [contact-5255f23d@example.com]\ndomain acme.example already in relationships (sent-ledger) [contact-5255f23d@example.com]"
        self.assertTrue(o.held_block_is_own(6, own, "contact-5255f23d@example.com"))
        self.assertTrue(o.held_block_is_own(3, "duplicate-blocked", "contact-5255f23d@example.com"))
        self.assertFalse(o.held_block_is_own(6, "relationship-blocked\nname Person-02 matches across domains (exclusion) [-]", "contact-5255f23d@example.com"))
        self.assertFalse(o.held_block_is_own(6, "relationship-blocked\ndomain acme.example already in relationships (gmail-sent-index) [contact-efbedeec@example.com]", "contact-5255f23d@example.com"))
        self.assertFalse(o.held_block_is_own(5, "suppressed", "contact-5255f23d@example.com"))

    def test_uncertain_marker_is_global_and_self_reconciles(self):
        o = self.o
        m = o.uncertain_marker(self.queue, "contact-5255f23d@example.com")
        m.parent.mkdir(parents=True, exist_ok=True)
        m.write_text("x")
        # another ticket folder still sees it
        other = self.home / "T-2"; other.mkdir()
        send, check = self._stubs()
        r = o.process_draft(self.queue, dict(GOOD), other, APPROVED, send=send, check=check)
        self.assertIn("uncertain", r["skip_reason"])
        self.assertNotIn(("gmail", "send"), self.calls)
        # Sent shows it went out: never resend, report the id
        import os, time
        old = time.time() - 3600
        os.utime(m, (old, old))
        self.calls.clear()
        send, check = self._stubs(sent_rows=[{"id": "found1", "subject": "s", "date": "d"}])
        r = o.process_draft(self.queue, dict(GOOD), other, APPROVED, send=send, check=check)
        self.assertEqual(r["message_id"], "found1")
        self.assertNotIn(("gmail", "send"), self.calls)
        # Old marker and two clean empty Sent reads: cleared, logged, then a normal guarded send
        self.calls.clear()
        send, check = self._stubs()
        r = o.process_draft(self.queue, dict(GOOD), other, APPROVED, send=send, check=check)
        self.assertEqual(r["status"], "sent", r)
        self.assertFalse(m.exists())
        self.assertIn("not-in-sent-cleared", (self.queue / "state" / "send-reconcile.tsv").read_text())
        # Sent unreadable: wait, never send
        m.write_text("x"); os.utime(m, (old, old)); self.calls.clear()
        def bad(req, timeout=0):
            self.calls.append(("gmail", req["mode"])); return {"ok": False, "error": "gmail search did not load"}
        r = o.process_draft(self.queue, dict(GOOD), other, APPROVED, send=bad, check=check)
        self.assertIn("uncertain", r["skip_reason"])
        self.assertNotIn(("gmail", "send"), self.calls)

    def test_definite_unsent_sets_no_marker(self):
        o = self.o
        send, check = self._stubs(send_result={"ok": False, "sent": False, "stage": "pre-send-check", "error": "pre-send Sent check failed, nothing sent"})
        r = o.process_draft(self.queue, dict(GOOD), self.task, APPROVED, send=send, check=check)
        self.assertIn("not sent (definite)", r["skip_reason"])
        self.assertFalse(o.uncertain_marker(self.queue, "contact-5255f23d@example.com").exists())
        # a crash with no sent flag at all is treated as uncertain
        send, check = self._stubs(send_result={"ok": False, "error": "gmail_web_send no output rc=1"})
        r = o.process_draft(self.queue, dict(GOOD), self.task, APPROVED, send=send, check=check)
        self.assertTrue(o.uncertain_marker(self.queue, "contact-5255f23d@example.com").exists())

    def test_bounced_address_never_resent(self):
        (self.queue / "sent-ledger.tsv").write_text("sent_at_et\tto_norm\tto\tstatus\tgmail_message_id\n2026-11-24 00:10\contact-05afe3ea@example.com\contact-05afe3ea@example.com\tbounced\tzz\n")
        send, check = self._stubs()
        r = self.o.process_draft(self.queue, dict(GOOD), self.task, APPROVED, send=send, check=check)
        self.assertIn("bounced", r["skip_reason"])
        self.assertEqual(self.calls, [])

    def test_daily_cap_blocks(self):
        day = "2026-11-25"  # the fixed `when` process_draft is given above, never the live clock (t1415u)
        rows = ["sent_at_et\tto_norm\tstatus\tgmail_message_id"] + [f"{day} 09:00\tx{i}@e.example\tsent\tid{i}" for i in range(self.o.DAILY_CAP)]
        (self.queue / "sent-ledger.tsv").write_text("\n".join(rows) + "\n")
        send, check = self._stubs()
        r = self.o.process_draft(self.queue, dict(GOOD), self.task, APPROVED, send=send, check=check)
        self.assertEqual(r["skip_reason"], "daily-cap-reached")
        self.assertEqual(self.calls, [])

    def test_parse_drafts_and_no_codex_or_copy_in_code(self):
        t = "DONE T-1\nDRAFT contact-5255f23d@example.com\nSUBJECT: Cart remove button size\nBODY:\n" + BODY + "\nEND DRAFT\n"
        d = self.o.parse_drafts(t)
        self.assertEqual(len(d), 1)
        self.assertEqual(d[0]["to"], "contact-5255f23d@example.com")
        self.assertEqual(self.o.lint({**GOOD, **d[0]}, set(APPROVED)), [])
        src = (Path(self.o.__file__)).read_text()
        for banned in ("codex exec", "codex.sh", "gemini.sh"):
            self.assertNotIn(banned, src)
        self.assertNotIn("Hi Brumate", src)  # the sender never carries email copy


class WriterRequestWait(Base):
    """COS-43: T-12103 exited at once while Rodney was active; now the runner waits, and sends while locked."""
    def _run(self, states, wait_s=600):
        import subprocess
        import outreach_sender as o
        seq, calls, sleeps = list(states), [], []
        def run(args, **k):
            calls.append(k.get("env", {}).get("IMSG_SKIP_DESKTOP_GUARD"))
            return subprocess.CompletedProcess(args, 0, "SENT to Dots", "")
        mf = self.home / "req.txt"
        mf.write_text("x")
        p = o.send_writer_request(mf, self.home, wait_s=wait_s, sleep=lambda s: sleeps.append(s),
                                  state=lambda: seq.pop(0) if len(seq) > 1 else seq[0], run=run)
        return p, calls, sleeps

    def test_waits_while_active_then_sends_when_idle(self):
        p, calls, sleeps = self._run([{"ok": False, "reason": "active"}, {"ok": False, "reason": "active"}, {"ok": True}])
        self.assertEqual(p.returncode, 0)
        self.assertEqual(len(sleeps), 2)
        self.assertEqual(calls, [None])

    def test_locked_screen_sends_text_only_request(self):
        p, calls, _ = self._run([{"ok": False, "reason": "locked", "locked": True}])
        self.assertEqual(calls, ["1"])

    def test_falls_back_to_instinct_when_rodney_stays_active(self):
        import subprocess
        import outreach_sender as o
        sent = []
        old = (o.FALLBACK_AFTER_S, o.instinct_ok, dict(o.WRITER))
        try:
            o.FALLBACK_AFTER_S = 0
            o.instinct_ok = lambda: True
            mf = self.home / "req.txt"
            mf.write_text("x")
            p = o.send_writer_request(mf, self.home, wait_s=600, sleep=lambda s: None, state=lambda: {"ok": False, "reason": "active"},
                                      run=lambda args, **k: sent.append(args[1]) or subprocess.CompletedProcess(args, 0, "SENT to Instinct", ""))
            self.assertEqual(sent, [o.INSTINCT["handle"]])  # never Dots while he is active
            self.assertEqual(o.WRITER["name"], "instinct")
        finally:
            o.FALLBACK_AFTER_S, o.instinct_ok = old[0], old[1]
            o.WRITER.clear(); o.WRITER.update(old[2])

    def test_no_fallback_when_rodney_is_in_the_instinct_thread(self):
        import outreach_sender as o
        old = (o.FALLBACK_AFTER_S, o.instinct_ok)
        try:
            o.FALLBACK_AFTER_S = 0
            o.instinct_ok = lambda: False
            p, calls, _ = self._run([{"ok": False, "reason": "active"}], wait_s=0)
            self.assertEqual(calls, [])
        finally:
            o.FALLBACK_AFTER_S, o.instinct_ok = old

    def test_never_sends_while_active_and_gives_up_cleanly(self):
        p, calls, _ = self._run([{"ok": False, "reason": "active"}], wait_s=0)
        self.assertEqual(p.returncode, 75)
        self.assertEqual(calls, [])


class OutreachRouting(Base):
    def test_outreach_ticket_runs_on_codex_free_runner_only_while_codex_held(self):
        import datetime as dt
        import codex_quota
        from _rt import dispatch_harness, make_task
        mod, events, launched, real = dispatch_harness(self.queue, self.home)
        real_sched = mod.schedule_closed_outreach
        mod.schedule_closed_outreach = lambda *a, **k: None
        self.addCleanup(setattr, mod, "schedule_closed_outreach", real_sched)
        codex_quota.write_flag(self.queue, codex_quota.now_et() + dt.timedelta(days=3), "limit")
        (self.queue / "outreach_runner.sh").write_text("#!/bin/bash\nexit 0\n")
        make_task(self.queue / "ready", "T-7811", "ada-outreach-send-1122-1700")
        make_task(self.queue / "ready", "T-7812", "vouch-changelog-and-docs-drift-1122-1700")
        mod.dispatch()
        keys = {k: r for k, _, r in launched}
        self.assertEqual(keys.get("T-7811"), "outreach_runner.sh", launched)
        self.assertNotIn("T-7812", keys)


if __name__ == "__main__":
    run()


class ReportTsvForVerify(unittest.TestCase):
    def test_sent_rows_also_land_in_evidence_report(self):
        import tempfile
        import outreach_sender as o
        d = Path(tempfile.mkdtemp())
        o.write_sent_tsv(d, [{"company": "OluKai", "to": "contact-669a3c6e@example.com", "subject": "s", "message_id": "1a00000000000019",
                              "status": "sent", "skip_reason": "", "sent_at_et": "2026-11-22 18:06:00 ET"}])
        self.assertEqual((d / "sent.tsv").read_text(), (d / "evidence" / "report.tsv").read_text())
        self.assertIn("1a00000000000019", (d / "evidence" / "report.tsv").read_text())
