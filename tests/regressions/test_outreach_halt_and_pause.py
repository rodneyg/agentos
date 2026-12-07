"""Regression test for OUTREACH_HALT.flag, PAUSED/MEETING_PAUSE/CUTOFF cold-send blocking,
release_at holds, and pre-send bad-copy lint across outreach_sender, direct_send, send_queue,
gmail_web_send.mjs, and outreach_stager (Nov 25 2026 T-16977 incident)."""
import datetime as dt
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from _rt import Base

TOOLS = Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue")) / "tools"


class OutreachHaltAndPause(Base):
    def setUp(self):
        super().setUp()
        self._env_prev = {
            k: os.environ.get(k)
            for k in ("SEND_QUEUE_PATH", "SENT_LEDGER_PATH", "GMAIL_SENT_INDEX_PATH", "SEND_QUEUE_LOCK", "SUPPRESSION_PATH", "AQ_ROOT", "AQ_CONTACT_AS_OF")
        }
        def _restore_env():
            for k, v in self._env_prev.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(_restore_env)
        os.environ["SEND_QUEUE_PATH"] = str(self.queue / "send-queue.tsv")
        os.environ["SENT_LEDGER_PATH"] = str(self.queue / "sent-ledger.tsv")
        os.environ["GMAIL_SENT_INDEX_PATH"] = str(self.queue / "gmail-sent-index.tsv")
        os.environ["SEND_QUEUE_LOCK"] = str(self.queue / "send-queue.lock")
        os.environ["SUPPRESSION_PATH"] = str(self.queue / "suppression.tsv")
        os.environ["AQ_ROOT"] = str(self.queue)
        for mod in ("consulting_copy", "outreach_sender", "direct_send", "send_queue", "outreach_stager"):
            sys.modules.pop(mod, None)
        import consulting_copy as cc
        import outreach_sender as osender
        import direct_send as dsend
        import send_queue as sq
        import outreach_stager as stager
        self.cc = cc
        self.o = osender
        self.ds = dsend
        self.sq = sq
        self.stager = stager
        self._real_pace = osender.pace_block
        osender.pace_block = lambda q, w=None: ""
        self.addCleanup(setattr, osender, "pace_block", self._real_pace)
        self.task = self.home / "T-99999"
        self.task.mkdir(parents=True, exist_ok=True)
        self.clean_draft = {
            **cc.render_consulting_draft(
                "CleanScan",
                "CleanScan",
                "let a crew member scan a room code, tick off tasks and snap a photo, even with a weak signal",
            ),
            "to": "contact-efb75003@example.com",
            "task": "T-99999",
        }
        self.approved = {"contact-efb75003@example.com": {}}

    def _stubs(self):
        calls = []
        def send(req, timeout=0):
            calls.append(("gmail", req["mode"]))
            if req["mode"] == "sent-search":
                return {"ok": True, "rows": []}
            return {"ok": True, "sent": True, "id": "m1", "thread_id": "t1"}
        def check(cmd, *a, body_file=None):
            calls.append(("sq", cmd))
            return 0, "ok"
        return calls, send, check

    def test_pause_and_halt_flags_block_all_cold_send_paths(self):
        et = dt.datetime.now().astimezone().tzinfo
        wed_noon = dt.datetime(2026, 11, 25, 12, 0, tzinfo=et)
        # t1415u: policy reads the live clock for the Thanksgiving blackout, which reported itself before the pause
        # flag on Nov 26 to 29. Freeze it to the same Wednesday noon the test passes as `when`.
        old_as_of = os.environ.get("AQ_CONTACT_AS_OF")
        os.environ["AQ_CONTACT_AS_OF"] = wed_noon.isoformat()
        self.addCleanup(lambda: os.environ.pop("AQ_CONTACT_AS_OF", None) if old_as_of is None else os.environ.__setitem__("AQ_CONTACT_AS_OF", old_as_of))
        # setUp rendered this draft against today's clock (inside the holiday window). Re-apply at
        # Wednesday noon so the body does not carry the in-season greeting, and the halt reason is
        # what this test is checking.
        import holiday_greeting as hg
        draft_body = hg.apply(self.clean_draft["body"], subject=self.clean_draft.get("subject") or "",
                              mode="cold", when=wed_noon)
        self.clean_draft = dict(self.clean_draft, body=draft_body)
        for rel in ("state/OUTREACH_HALT.flag", "PAUSED", "MEETING_PAUSE", "CUTOFF"):
            flag = self.queue / rel
            flag.parent.mkdir(parents=True, exist_ok=True)
            flag.write_text("active\n")
            try:
                calls, send, check = self._stubs()
                r = self.o.process_draft(
                    self.queue, dict(self.clean_draft), self.task, self.approved,
                    send=send, check=check, when=wed_noon, lint_fn=lambda d, a: [],
                )
                self.assertEqual(r["status"], "skipped", rel)
                self.assertIn("paused-or-halted", r["skip_reason"], rel)
                self.assertEqual(calls, [], f"{rel} should block before any check/send")

                gr = self.o.gmail({
                    "mode": "send", "to": "contact-efb75003@example.com",
                    "subject": self.clean_draft["subject"], "body": self.clean_draft["body"],
                    "queue_root": str(self.queue),
                })
                self.assertFalse(gr["ok"], rel)
                self.assertIn("paused-or-halted", gr["error"], rel)

                # send_queue cmd_check and cmd_reserve both block (exit 13)
                rc_chk = self.sq.cmd_check("contact-efb75003@example.com", self.clean_draft["subject"], self.clean_draft["body"], commercial=True, company="CleanScan")
                rc_res = self.sq.cmd_reserve("contact-efb75003@example.com", self.clean_draft["subject"], self.clean_draft["body"], "T-99999", "", commercial=True, company="CleanScan")
                self.assertEqual(rc_chk, 13, rel)
                self.assertEqual(rc_res, 13, rel)

                # gmail_web_send.mjs refuses cold send immediately without touching Chrome
                node_bin = os.environ.get("NODE_BIN") or "/opt/homebrew/bin/node"
                p = subprocess.run(
                    [node_bin, str(TOOLS / "gmail_web_send.mjs")],
                    input=json.dumps({
                        "mode": "send", "to": "contact-efb75003@example.com",
                        "subject": self.clean_draft["subject"], "body": self.clean_draft["body"],
                        "queue_root": str(self.queue),
                    }),
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(p.returncode, 0, p.stderr)
                out = json.loads(p.stdout.strip().splitlines()[-1])
                self.assertFalse(out["ok"], rel)
                self.assertIn("paused-or-halted", out["error"], rel)

                # direct_send.main aborts before processing
                dj = self.task / "direct.json"
                dj.write_text(json.dumps([self.clean_draft]))
                self.assertEqual(self.ds.main(["direct_send.py", str(dj)]), 13, rel)

                # outreach_stager skips
                st = self.stager.stage(self.queue, self.home, when=wed_noon, dry_run=True)
                self.assertEqual(st["action"], "skip", rel)
            finally:
                flag.unlink()

    def test_replies_still_allowed_during_pause(self):
        (self.queue / "PAUSED").write_text("user active\n")
        self.assertEqual(self.o.halt_or_pause_block(self.queue, is_reply=True), "")
        self.assertTrue(self.sq.preflight_halt_or_pause(reply=True, subject="Re: Quick question"))

    def test_release_at_blocks_early_and_allows_at_release(self):
        et = dt.datetime.now().astimezone().tzinfo
        d = dict(self.clean_draft, release_at="2026-11-30 09:00 ET")
        calls, send, check = self._stubs()
        wed_noon = dt.datetime(2026, 11, 25, 12, 0, tzinfo=et)
        r_early = self.o.process_draft(self.queue, dict(d), self.task, self.approved, send=send, check=check, when=wed_noon, lint_fn=lambda dr, a: [])
        self.assertEqual(r_early["status"], "skipped")
        self.assertIn("held-until", r_early["skip_reason"])

        mon_9am = dt.datetime(2026, 11, 30, 9, 0, tzinfo=et)
        r_due = self.o.process_draft(self.queue, dict(d), self.task, self.approved, send=send, check=check, when=mon_9am, lint_fn=lambda dr, a: [])
        self.assertEqual(r_due["status"], "sent", r_due)

    def test_presend_lint_blocks_bad_copy_across_send_paths(self):
        et = dt.datetime.now().astimezone().tzinfo
        wed_noon = dt.datetime(2026, 11, 25, 12, 0, tzinfo=et)
        bad_draft = {
            "company": "Hoplite",
            "to": "contact-4818a242@example.com",
            "subject": "Hoplite - Hoplite",
            "body": (
                "Hi Hoplite team,\n\n"
                "I saw you're building a Hoplite. I help small teams ship mobile features like that.\n\n"
                "Example Owner Jr.\n\n" + self.cc.OPT_OUT + "\n"
            ),
            "task": "T-99999",
        }
        calls, send, check = self._stubs()
        # Even if a custom lint_fn returns [], process_draft's pre-send copy lint blocks it
        r = self.o.process_draft(self.queue, dict(bad_draft), self.task, {"contact-4818a242@example.com": {}}, send=send, check=check, when=wed_noon, lint_fn=lambda dr, a: [])
        self.assertEqual(r["status"], "skipped")
        self.assertIn("lint:", r["skip_reason"])
        self.assertEqual(calls, [])

        # send_queue.cmd_check and cmd_reserve block bad commercial copy with exit 14
        os.environ["AQ_CONTACT_AS_OF"] = "2026-11-25T12:00:00-05:00"
        self.assertEqual(self.sq.cmd_check("contact-4818a242@example.com", bad_draft["subject"], bad_draft["body"], commercial=True, company="Hoplite"), 14)
        self.assertEqual(self.sq.cmd_reserve("contact-4818a242@example.com", bad_draft["subject"], bad_draft["body"], "T-99999", "", commercial=True, company="Hoplite"), 14)


if __name__ == "__main__":
    unittest.main(verbosity=2)
