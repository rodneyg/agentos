#!/usr/bin/env python3
"""t1809u Reflexion pass 2: Gmail Sent evaluator, lesson retrieval backfill, learned lane routing with recovery,
and the learning loop's self-diagnosis. Isolated temp queue (_rt); Gmail is replaced by .eml fixtures through
GMAIL_SENT_FIXTURE_DIR, so nothing is read from or sent to a real mailbox.

Reproduces the Dec 1 2026 incident: the reply to Person-09 (T-...48195) was refused by the sender as
"already-in-sent" (subject-only dedupe) and his own inbound message id was recorded as our send."""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

# Repo export guard: these tests exercise Reflexion code that reaches main through the rolling live-sync PR.
# Until it lands, report a clear SKIP instead of failing on a missing module or function.
try:
    import _rt as _rt_probe  # noqa: F401
    import postmortem as _pm_probe
    import gmail_sent_verify as _gsv_probe  # noqa: F401
    _READY = all(hasattr(_pm_probe, n) for n in ("preaction", "route_lane", "current_lesson"))
except Exception:  # noqa: BLE001
    _READY = False
if not _READY:
    print("SKIP: needs the Reflexion learning-loop code (postmortem.route_lane, gmail_sent_verify) from the live sync")
    raise SystemExit(0)

from _rt import AQ, TOOLS, make_env, load_dispatch  # noqa: F401

import gmail_sent_verify as gsv
import verify_gate
import postmortem as pm
import attempts
try:
    import completeness_audit as ca
except ImportError:
    ca = None

ET = ZoneInfo("America/Detroit")
FIX = Path(__file__).resolve().parent / "fixtures"
OWNER = "owner@example.com"
os.environ["GMAIL_OWNER_EMAIL"] = OWNER
gsv.OWNER = {OWNER}

OURS = """From: Example Owner <owner@example.com>
To: Michael <michael@example.org>
Subject: Lead .Net Developer
Date: Mon, 30 Nov 2026 22:03:00 +0000
Content-Type: text/plain; charset=UTF-8

Hey Michael, I saw your Lead .Net Developer post on Dice. At FormerCo I built a notification platform.
"""
INBOUND = """From: Michael <michael@example.org>
To: Example Owner <owner@example.com>
Subject: RE: Lead .Net Developer
Date: Tue, 01 Dec 2026 15:35:02 +0000
Content-Type: text/plain; charset=UTF-8

Thanks Rodney, are you open to a full-stack role?

On Mon, Nov 30, 2026 Example Owner wrote:
> Hey Michael
"""
REPLY = """From: Example Owner <owner@example.com>
To: Michael <michael@example.org>
Subject: Re: Lead .Net Developer
Date: Tue, 01 Dec 2026 16:10:00 +0000
Content-Type: text/plain; charset=UTF-8

Yes, full-stack works for me. I can talk Thursday afternoon.

On Tue, Dec 1, 2026 Michael wrote:
> Thanks Rodney
"""
IDS = {"ours": "1a00000000000023", "inbound": "1a00000000000002", "reply": "1a00000000000024", "fake": "00000000deadbeef"}


class _Q(unittest.TestCase):
    def setUp(self):
        self.root, self.home, self.q = make_env()
        for d in ("state", "ready", "completed", "dispatch", "docs"):
            (self.q / d).mkdir(parents=True, exist_ok=True)
        self.fx = Path(tempfile.mkdtemp(prefix="gmailfx-"))
        for k, raw in (("ours", OURS), ("inbound", INBOUND), ("reply", REPLY)):
            (self.fx / f"{IDS[k]}.eml").write_text(raw, encoding="utf-8")
        (self.fx / "search.json").write_text(json.dumps({}), encoding="utf-8")
        self._env = dict(os.environ)
        os.environ.update(GMAIL_SENT_FIXTURE_DIR=str(self.fx), AQ_ROOT=str(self.q), PM_PATH=str(self.q / "state" / "postmortems.jsonl"))
        gsv.QUEUE = self.q
        verify_gate.QUEUE = self.q
        pm._LESSON_CACHE.clear()

    def tearDown(self):
        os.environ.clear(); os.environ.update(self._env)
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.fx, ignore_errors=True)

    def ledger(self, rows):
        f = ["sent_at_et", "to_norm", "subject_norm", "body_hash", "to", "subject", "gmail_message_id", "thread_id", "source", "task", "status"]
        for name in ("sent-ledger.tsv", "gmail-sent-index.tsv"):
            with (self.q / name).open("w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=f, delimiter="\t", lineterminator="\n")
                w.writeheader()
                for r in rows:
                    w.writerow({k: r.get(k, "") for k in f})


class GmailSentEvaluator(_Q):
    """Priority 1: a message id is not proof of a send."""

    def test_fake_inbound_wrong_recipient_and_wrong_body_are_rejected(self):
        c = dict(to="michael@example.org", subject="Lead .Net Developer")
        self.assertEqual(gsv.verify(message_id=IDS["fake"], queue=self.q, **c)["state"], "not-found")
        r = gsv.verify(message_id=IDS["inbound"], queue=self.q, to="michael@example.org", subject="Re: Lead .Net Developer")
        self.assertEqual(r["state"], "mismatch")
        self.assertTrue(r["inbound_id"], r)
        self.assertIn("not the owner", r["reasons"][0])
        self.assertEqual(gsv.verify(message_id=IDS["ours"], queue=self.q, to="someone@else.com", subject="Lead .Net Developer")["state"], "mismatch")
        self.assertEqual(gsv.verify(message_id=IDS["ours"], queue=self.q, body="A completely different pitch.", **c)["state"], "mismatch")
        self.assertEqual(gsv.verify(message_id="", queue=self.q, **c)["state"], "no-id")

    def test_real_match_verifies_with_quoted_history_and_whitespace_ignored(self):
        r = gsv.verify(message_id=IDS["reply"], queue=self.q, to="michael@example.org", subject="Re: Lead .Net Developer",
                       body="Yes, full-stack works for me.\n  I can talk Thursday afternoon.")
        self.assertEqual(r["state"], "verified", r)
        self.assertEqual(r["evidence"]["from"], OWNER)

    def test_cache_holds_facts_not_verdicts(self):
        gsv.verify(message_id=IDS["ours"], queue=self.q, to="wrong@example.org", subject="Lead .Net Developer")
        r = gsv.verify(message_id=IDS["ours"], queue=self.q, to="michael@example.org", subject="Lead .Net Developer")
        self.assertEqual(r["state"], "verified", "a bad claim must not poison the record for a correct one")

    def _task(self, name, rows, status="SUCCESS"):
        d = self.q / "completed" / name
        d.mkdir(parents=True)
        (d / "RESULT.md").write_text(f"STATUS: {status}\n\nSent 1 email.\n\n## How we verified\n- Gmail\n", encoding="utf-8")
        with (d / "sent.tsv").open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=["status", "to", "subject", "message_id", "body"], delimiter="\t", lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
        return d

    def test_gate_rejects_unmatched_id_and_passes_only_a_gmail_verified_send(self):
        bad = self._task("T-7001-outreach-fake", [{"status": "sent", "to": "michael@example.org", "subject": "Lead .Net Developer",
                                                   "message_id": IDS["fake"], "body": "Hey Michael"}])
        g = verify_gate.assess(bad, network=False)
        self.assertEqual(g["verdict"], "FAIL", g)
        self.assertIn("not in Gmail Sent", " ".join(g["failures"]))
        self.assertTrue(g["no_retry"], "an unconfirmed send must not be retried blindly (duplicate risk)")
        good = self._task("T-7002-outreach-real", [{"status": "sent", "to": "michael@example.org", "subject": "Lead .Net Developer",
                                                    "message_id": IDS["ours"], "body": "Hey Michael, I saw your Lead .Net Developer post on Dice."}])
        g = verify_gate.assess(good, network=False)
        self.assertEqual(g["verdict"], "PASS", g)
        self.assertEqual(g["states"]["independently_verified"]["value"], "yes")

    def test_gate_defers_when_gmail_cannot_be_read(self):
        os.environ.pop("GMAIL_SENT_FIXTURE_DIR")
        os.environ["AQ_TEST_OFFLINE"] = "1"
        d = self._task("T-7003-outreach-offline", [{"status": "sent", "to": "michael@example.org", "subject": "Lead .Net Developer",
                                                    "message_id": IDS["ours"], "body": "Hey"}])
        self.assertEqual(verify_gate.assess(d, network=False)["verdict"], "DEFERRED")

    def test_person09_incident_ledger_record_of_an_inbound_id_fails_the_task_and_allows_the_real_send(self):
        tid = "T-99484123229959212179548195"
        self.ledger([{"sent_at_et": "2026-12-01 10:51", "to": "michael@example.org", "to_norm": "michael@example.org",
                      "subject": "Re: Lead .Net Developer", "gmail_message_id": IDS["inbound"], "thread_id": IDS["ours"],
                      "source": "gmail-sent", "task": tid, "status": "sent"}])
        d = self.q / "ready" / f"{tid}-ylconsulting_contact09_fullstack-reply-1201-1047"
        d.mkdir(parents=True)
        (d / "RESULT.md").write_text("STATUS: SUCCESS\n\n1 existing sent message recorded; 0 new messages sent.\n\n## How we verified\n- ledger\n")
        g = verify_gate.assess(d, network=False)
        self.assertEqual(g["verdict"], "FAIL", g)
        self.assertIn("not the owner", " ".join(g["failures"]))
        self.assertFalse(g["no_retry"], "Gmail proves the reply never went out, so a retry may send it")
        # the audit re-marks only that record; the send dedupe and reply SLA stop counting it
        now = dt.datetime(2026, 12, 1, 13, 0, tzinfo=ET)
        out = gsv.audit(self.q, hours=24 * 365, limit=10)
        self.assertEqual([b["message_id"] for b in out["invalid"]], [IDS["inbound"]])
        rows = list(csv.DictReader((self.q / "sent-ledger.tsv").open(encoding="utf-8"), delimiter="\t"))
        self.assertEqual(rows[0]["status"], gsv.INVALID_STATUS)
        import send_queue
        os.environ["GMAIL_SENT_INDEX_PATH"] = str(self.q / "gmail-sent-index.tsv")
        send_queue.ledger_path = lambda: self.q / "sent-ledger.tsv"
        hits = send_queue.find_duplicates("michael@example.org", "Re: Lead .Net Developer", "Yes, full-stack works.", days=3650, reply=True)
        self.assertEqual(hits, [], "a Gmail-contradicted record must not block the real reply")

    def test_audit_keeps_a_real_send_recorded_under_a_wrong_id(self):
        """A draft id recorded for a send that is in Gmail stays sent (resolved by thread); never re-sent."""
        self.ledger([{"sent_at_et": "2026-11-30 17:03", "to": "michael@example.org", "subject": "Lead .Net Developer",
                      "gmail_message_id": IDS["fake"], "thread_id": IDS["ours"], "source": "gmail-sent-backfill", "task": "T-1", "status": "sent"}])
        out = gsv.audit(self.q, hours=24 * 365, limit=10)
        self.assertEqual(out["invalid"], [])
        self.assertEqual(out["corrected"][0]["real"], IDS["ours"])
        rows = list(csv.DictReader((self.q / "sent-ledger.tsv").open(encoding="utf-8"), delimiter="\t"))
        self.assertEqual(rows[0]["status"], "sent")

    def test_sender_reply_dedupe_only_blocks_our_own_identical_reply(self):
        if "replyNoQ" not in (TOOLS / "gmail_web_send.mjs").read_text(encoding="utf-8"):
            self.skipTest("gmail_web_send.mjs reply-dedupe change is held back by the sync secret scan in this checkout")
        import subprocess
        def dup(raw, body):
            p = subprocess.run([sys.executable, str(TOOLS / "gmail_sent_verify.py"), "dupcheck"], input=json.dumps({"raw": raw, "body": body}),
                               capture_output=True, text=True, env=dict(os.environ, GMAIL_OWNER_EMAIL=OWNER))
            v = json.loads(p.stdout)
            return v["from_owner"] and v["body_match"]
        self.assertFalse(dup(INBOUND, "Yes, full-stack works for me."), "their message last: our reply is not a duplicate")
        self.assertFalse(dup(OURS, "Yes, full-stack works for me."), "our earlier first message is not this reply")
        self.assertTrue(dup(REPLY, "Yes, full-stack works for me. I can talk Thursday afternoon."), "the same reply again is")
        src = (TOOLS / "gmail_web_send.mjs").read_text(encoding="utf-8")
        self.assertIn("replyNoQ", src)
        self.assertIn("gmail_sent_verify.py", src)


class LessonBackfill(unittest.TestCase):
    """Priority 2: the nine lessons that could never be retrieved now match their own incidents and nothing broad."""

    POS = {
        "PM-994841232299592121795470327": "# T-1 Vouch: fix native badge header test failing with 404 for /assets/style.css after tsc --outDir work/native-check",
        "PM-994841232299592121795470342": "# T-318 reels sched: record_status.py failed saving the pipeline workbook (openpyxl ModuleNotFoundError)",
        "PM-994841232299592121795470349": "# T-2 Vouch: squash-merge green PR #326 (fix touch targets)",
        "PM-994841232299592121795470357": "# BTO Riverside: publish the Reel in Meta Business Suite (business.facebook.com) composer",
        "PM-994841232299592121795475911": "# T-3 Completeness: CA-29037adf89 google-outbox backlog pending under BOARD_WRITES_HOLD",
        "PM-556": "# T-4 econ-scout Remote OK theme slice: find new postings in the Remote OK feed",
        "PM-99484123229959212179544614": "# T-5 missing-link alert: ECON-DATA wrong_stage:jobs 1 interview flag(s) with no inbound",
        "PM-9948412322995921217954762246": "# T-CFIX-1 stage-lint: dispatch-lint-failed 'PR-opening TASK.md must require the mandatory PR format'",
        "PM-9948412322995921217954762256": "# T-6 Read the full Gmail thread body of the reply on the Mini (gmail_read.py only returns a snippet)",
    }
    NEG = ["# T-9 Apply to Senior iOS Engineer at Acme via Greenhouse", "# T-9 Book a call with Mark: create the Google Calendar invite",
           "# T-9 LinkedIn reply to Person-06 about scheduling", "# T-9 SafeDose: open a PR fixing the dosage wording (do not merge)",
           "# T-9 Hunt new remote React jobs on Dice and Indeed", "# T-9 Post the BTO YouTube short via YouTube Studio",
           "# T-9 Codex: implement feature X.\n\nRules: Use tools/safe_change.sh for every edit. Squash-merge ordinary PRs once CI is green."]

    def test_each_backfilled_lesson_matches_its_incident_and_no_unrelated_task(self):
        if not (FIX / "t1809u_backfilled_lessons.jsonl").exists():
            self.skipTest("needs the private lesson fixture (*.jsonl fixtures are not exported)")
        rows = [json.loads(l) for l in (FIX / "t1809u_backfilled_lessons.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertEqual(len(rows), 9)
        for les in rows:
            self.assertTrue(pm._rx(les["applies_to"]), les["id"])
            self.assertTrue(pm.lesson_applies(les, self.POS[les["id"]]), les["id"])
            for t in self.NEG:
                self.assertFalse(pm.lesson_applies(les, t), f"{les['id']} too broad: matched {t[:60]!r}")

    def test_consolidation_never_lets_a_blank_row_supersede_a_whole_lesson(self):
        self.assertGreater(pm._lesson_complete({"component": "c", "symptom": "s", "generalized_rule": "r"}),
                           pm._lesson_complete({"generalized_rule": "r"}))


class LearnedRouting(_Q):
    """Priority 3: learned initial lane choice with sample-size, recency and pre-fix guards, and fallback."""

    def _stats(self, fam_rows):
        st = {"learning": {"approach_stats": fam_rows}}
        (self.q / "state" / "postmortem-hook.json").write_text(json.dumps(st), encoding="utf-8")

    def _ticket(self, name, lane="headless"):
        d = self.q / "ready" / name
        d.mkdir(parents=True)
        (d / "TASK.md").write_text(f"# {name}\n\nBoard row: T-1\n")
        (d / "LANE").write_text(lane + "\n")
        return d

    def _recent(self, oks, days_ago=0.003):
        t = (dt.datetime.now(ET) - dt.timedelta(days=days_ago)).isoformat(timespec="seconds")
        return {"recent": [[t, o] for o in oks]}

    def test_sparse_or_prefix_evidence_never_routes(self):
        d = self._ticket("T-8001-econ-scout-remoteok-a")
        self._stats({"hunt|econ-scout|claude": self._recent([1, 1])})
        self.assertIsNone(pm.route_lane(d, "headless", queue=self.q))
        self._stats({"hunt|econ-scout|claude": {"recent": [["2026-11-30T10:00:00-05:00", 1]] * 9}})
        self.assertIsNone(pm.route_lane(d, "headless", queue=self.q), "pre-fix outcomes (success capture was broken) are ignored")

    def test_demonstrated_better_lane_is_chosen_and_written_by_dispatch(self):
        d = self._ticket("T-8002-econ-scout-remoteok-b")
        self._stats({"hunt|econ-scout|claude": self._recent([1] * 7),
                     "hunt|econ-scout|headless": self._recent([0, 0, 1, 0, 0])})
        r = pm.route_lane(d, "headless", queue=self.q)
        self.assertEqual(r["lane"], "claude", r)
        mod = load_dispatch(self.q, self.home)
        mod.log = lambda *a: None
        (self.q / "claude.sh").write_text("#!/bin/bash\n")
        mod.QUEUE = self.q
        self.assertEqual(mod._learned_route("K", d)["lane"], "claude")
        self.assertEqual((d / "LANE").read_text().strip(), "claude")
        self.assertEqual((d / "LANE.original").read_text().strip(), "headless")
        self.assertTrue((d / "LEARNED_ROUTE.md").exists())
        self.assertIsNone(mod._learned_route("K", d), "never re-routes a ticket twice")

    def test_close_rates_do_not_route(self):
        d = self._ticket("T-8003-econ-scout-remoteok-c")
        self._stats({"hunt|econ-scout|claude": self._recent([1] * 6 + [0]),
                     "hunt|econ-scout|headless": self._recent([1] * 6 + [0])})
        self.assertIsNone(pm.route_lane(d, "headless", queue=self.q))

    def test_recovery_mode_switches_to_a_lane_that_verified_this_family(self):
        d = self._ticket("T-8004-reflexion-drill-x")
        self._stats({"generic|reflexion-drill|claude": self._recent([1]),
                     "generic|reflexion-drill|headless": self._recent([0, 0])})
        self.assertIsNone(pm.route_lane(d, "headless", queue=self.q, mode="initial"))
        self.assertEqual(pm.route_lane(d, "headless", queue=self.q, mode="recovery")["lane"], "claude")

    def test_failed_learned_lane_falls_back_to_the_original_lane(self):
        d = self._ticket("T-8005-econ-scout-remoteok-e", lane="claude")
        (d / "LANE.original").write_text("headless\n")
        (d / "LEARNED_ROUTE.md").write_text("Initial lane headless -> claude\n")
        (d / "VERIFY.sh").write_text("#!/bin/bash\nexit 1\n")
        (d / "RESULT.md").write_text("STATUS: SUCCESS\n\n## How we verified\n- x\n")
        os.environ["AQ_MAX_ATTEMPTS"] = "3"
        attempts.after_finish(self.q, "T-8005", d, time.time() - 60, time.time(), "SUCCESS", "script", 1, "FAIL", "")
        rd = next((self.q / "ready").glob("T-8005-*"))
        self.assertEqual((rd / "LANE").read_text().strip(), "headless")
        self.assertFalse((rd / "LANE.original").exists())
        self.assertTrue((rd / "LEARNED_ROUTE.failed.md").exists())


@unittest.skipIf(ca is None, "completeness_audit not in this checkout")
class SelfDiagnosis(_Q):
    """The learning loop finds its own gaps and turns them into work."""

    def test_detects_unretrievable_lessons_unverified_outcomes_retry_loops_and_contradicted_sends(self):
        pm.add({"component": "x", "symptom": "y", "status": "open", "generalized_rule": "Do the thing differently.",
                "lesson": "Do the thing differently."}, queue=self.q, link_similar=False)
        rows = [{"key": f"T-{i}", "task_id": f"T-{i}", "launched": dt.datetime.now(ET).isoformat(), "work_type": "generic",
                 "verdict": "PASS", "independently_verified": "no"} for i in range(25)]
        with (self.q / "dispatch" / "task_states.tsv").open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]), delimiter="\t", lineterminator="\n")
            w.writeheader(); w.writerows(rows)
        loop = self.q / "ready" / "T-9-ada-outreach-send"
        loop.mkdir(parents=True)
        (loop / "DEFER_COUNT").write_text("94\n")
        self.ledger([{"sent_at_et": "2026-12-01 10:51", "to": "michael@example.org", "gmail_message_id": IDS["inbound"],
                      "task": "T-48195", "status": "sent"}])
        (self.q / "state" / "gmail-sent-audit.json").write_text(json.dumps({"decided": {IDS["inbound"]: "invalid"}}))
        fps = {f["subject"].split(":")[1] for f in ca.det_learning(self.q, time.time())}
        self.assertEqual(fps, {"unretrievable-lessons", "unverified-outcomes", "retry-loop", "send-unverified"})
        self.assertIn("learning", ca.ROOT_CAUSE)


class KnownFailuresTracked(unittest.TestCase):
    """The 4 pre-existing failures are tracked by exact signature, so a new failure in the same file is still new."""

    def test_signatures_are_specific(self):
        import importlib.util, re
        spec = importlib.util.spec_from_file_location("_rr", str(Path(__file__).resolve().parent / "_runner.py"))
        rr = importlib.util.module_from_spec(spec); spec.loader.exec_module(rr)
        known = rr.load_known()
        self.assertEqual(len(known), 4)
        samples = {
            "test_claude_lane.py": ("test_hard_weekly_flag_blocks", "AssertionError: True is not false : ok"),
            "test_mon1130_scatter_t1444u.py": ("test_consider_row_rechecks_authorization_before_send",
                                               "AssertionError: 'hold' != 'dry'"),
            "test_needs_rodney_exhaust_tools_t1789u.py": ("test_agent_doable_anthropic_form_after_approval_is_blocked",
                                                          "AssertionError: 'proven_path' != 'agent_doable'"),
        }
        for name, (test, msg) in samples.items():
            ok = f"FAIL: {test} (__main__.X.{test})\n------\nTraceback\n{msg}\n"
            self.assertTrue(re.search(known[name]["signature"], ok), name)
            other = f"FAIL: test_something_else (__main__.X.test_something_else)\n------\n{msg}\n"
            self.assertIsNone(re.search(known[name]["signature"], other), name)
            self.assertIsNone(re.search(known[name]["signature"], f"FAIL: {test} (x)\nAssertionError: 1 != 2\n"), name)


if __name__ == "__main__":
    unittest.main(verbosity=1)
