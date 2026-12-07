#!/usr/bin/env python3
"""Regression tests for comms_scorecard.py, imsg_metadata.py and platform_check_record.py (Dec 4 2026 live coverage check).
Each test pins a failure found when the live channels were diffed against the watchers."""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import comms_scorecard as S          # noqa: E402
import imsg_metadata as IM           # noqa: E402
import platform_check_record as PC   # noqa: E402

ET = ZoneInfo("America/Detroit")
NOW = dt.datetime(2026, 12, 4, 21, 0, tzinfo=ET)


def mkq() -> Path:
    q = Path(tempfile.mkdtemp())
    (q / "state").mkdir()
    return q


def fresh(q: Path, minutes_ago: float = 1) -> None:
    """Fresh Mini evidence for the Mini-watched channels."""
    ts = NOW.timestamp() - minutes_ago * 60
    for rel in ("state/linkedin-last-read.txt",):
        (q / rel).write_text("x")
        os.utime(q / rel, (ts, ts))
    (q / "state" / "calendar-busy.json").write_text(json.dumps({"fetched_at": (NOW - dt.timedelta(minutes=minutes_ago)).isoformat(), "busy": []}))
    (q / "state" / "linkedin-inbox-live.json").write_text(json.dumps({"threads": 40, "unanswered": []}))


def get(sc: dict, cid: str) -> dict:
    return [c for c in sc["channels"] if c["id"] == cid][0]


IMSG_OK = {"readable": True, "classes": {"person": {"active_72h": 3, "awaiting_reply": 0, "oldest_wait_h": 0.0}}}


class Rag(unittest.TestCase):
    def test_platform_channel_without_a_record_is_red_not_assumed_fine(self):
        q = mkq(); fresh(q)
        sc = S.build(q, NOW, IMSG_OK)
        for cid in ("slack", "x_dms", "calendly"):
            self.assertEqual(get(sc, cid)["rag"], "red", cid)
            self.assertIn("no watcher", get(sc, cid)["reasons"])

    def test_platform_record_makes_it_green_then_red_when_stale_over_2x(self):
        q = mkq(); fresh(q)
        PC.record(q, "slack", 0, 0, "ok", now=NOW - dt.timedelta(minutes=5))
        self.assertEqual(get(S.build(q, NOW, IMSG_OK), "slack")["rag"], "green")
        PC.record(q, "slack", 0, 0, "ok", now=NOW - dt.timedelta(minutes=S.CHANNELS["slack"][1] * 2 + 5))
        sc = S.build(q, NOW, IMSG_OK)
        self.assertEqual(get(sc, "slack")["rag"], "red")
        self.assertTrue(any("2x" in r for r in get(sc, "slack")["reasons"]))

    def test_313_is_red_no_watcher(self):
        q = mkq(); fresh(q)
        c = get(S.build(q, NOW, IMSG_OK), "number_313")
        self.assertEqual(c["rag"], "red"); self.assertIn("no watcher", c["reasons"])

    def test_goal_thread_over_12h_is_red_and_listed_first(self):
        q = mkq(); fresh(q)
        live = {"threads": 40, "unanswered": [
            {"name": "A Person", "headline": "Friend", "gist": "how are you", "waiting_hours": "30", "reply_needed": True},
            {"name": "R Cruiter", "headline": "Technical Recruiter", "gist": "role at Acme", "waiting_hours": "13", "reply_needed": True}]}
        (q / "state" / "linkedin-inbox-live.json").write_text(json.dumps(live))
        c = get(S.build(q, NOW, IMSG_OK), "linkedin")
        self.assertEqual(c["rag"], "red")
        self.assertEqual(c["goal_threads"][0]["who"], "R Cruiter")      # only the goal thread is listed as a goal
        self.assertEqual(c["goal_waiting"], 1)

    def test_goal_thread_under_12h_is_not_red(self):
        q = mkq(); fresh(q)
        live = {"threads": 40, "unanswered": [{"name": "R", "headline": "Recruiter", "gist": "interview", "waiting_hours": "5", "reply_needed": True}]}
        (q / "state" / "linkedin-inbox-live.json").write_text(json.dumps(live))
        self.assertNotEqual(get(S.build(q, NOW, IMSG_OK), "linkedin")["rag"], "red")

    def test_imessage_waiting_threads_never_green_because_content_is_unread(self):
        """Repeat class of the LinkedIn heartbeat bug: a fresh read must not mean covered when threads await a reply."""
        q = mkq(); fresh(q)
        im = {"readable": True, "classes": {"person": {"active_72h": 24, "awaiting_reply": 19, "oldest_wait_h": 48.0}}}
        c = get(S.build(q, NOW, im), "imessage")
        self.assertEqual(c["rag"], "amber"); self.assertEqual(c["waiting"], 19)

    def test_imessage_unreadable_db_is_red(self):
        q = mkq(); fresh(q)
        self.assertEqual(get(S.build(q, NOW, {"readable": False}), "imessage")["rag"], "red")

    def test_linkedin_ok_but_stale_heartbeat_over_2x_is_red(self):
        q = mkq(); fresh(q, minutes_ago=S.CHANNELS["linkedin"][1] * 2 + 10)
        self.assertEqual(get(S.build(q, NOW, IMSG_OK), "linkedin")["rag"], "red")


class EvidenceKinds(unittest.TestCase):
    def test_every_channel_declares_an_allowed_kind_of_proof(self):
        q = mkq(); fresh(q)
        for c in S.build(q, NOW, IMSG_OK)["channels"]:
            self.assertIn(c["evidence_kind"], S.ALLOWED_EVIDENCE, c["id"])

    def test_no_channel_proves_liveness_from_a_job_log_mtime(self):
        self.assertEqual(sorted(S.ALLOWED_EVIDENCE), ["complete_read_heartbeat", "data_as_of", "live_metadata_read", "none", "platform_record"])


class GmailInputs(unittest.TestCase):
    def test_quiet_thread_where_they_owe_us_is_not_a_reply_owed(self):
        q = mkq(); fresh(q)
        hdr = "person\temail\tcompany\tkind\tsubject\tlast_from_them\tour_last_reply\twaiting_hours\towner\tstatus\troute\tescalated_at\tthread_id\tproposed_reply\tnotes\n"
        row = "jc\tj#x.com\tAcme\twarm-intro\tIntro\t\t2026-11-24 15:30:00 ET\t243\tRodney\twaiting\t\t\tid\t\tquiet\n".replace("#", "@")
        (q / "email-reply-sla.tsv").write_text(hdr + row)
        self.assertEqual(get(S.build(q, NOW, IMSG_OK), "gmail")["waiting"], 0)

    def test_gmail_freshness_is_the_snapshot_age_not_the_job_heartbeat(self):
        """The SLA job ran a minute ago but over a snapshot that is 3 h old: that is a stale Gmail answer."""
        q = mkq(); fresh(q)
        (q / "email-reply-sla.stdout.log").write_text("ran")
        (q / "funnels" / "inputs").mkdir(parents=True)
        (q / "funnels" / "inputs" / "gmail_threads_detail.json").write_text(json.dumps({"as_of": (NOW - dt.timedelta(hours=3)).isoformat(), "threads": []}))
        self.assertEqual(get(S.build(q, NOW, IMSG_OK), "gmail")["rag"], "red")

    def test_newer_message_from_same_sender_supersedes_old_interview_item(self):
        q = mkq(); fresh(q)
        (q / "dispatch").mkdir()
        (q / "funnels" / "inputs").mkdir(parents=True)
        (q / "funnels" / "inputs" / "gmail_threads_detail.json").write_text(json.dumps({"as_of": NOW.isoformat(), "threads": [
            {"id": "1", "date": "Wed, Dec 2, 2026, 7:46\u202fPM", "subject": "Important information about your application", "senders": [{"name": "Sean", "email": "s#h.com".replace("#", "@")}]}]}))
        (q / "dispatch" / "advance-first.json").write_text(json.dumps({"awaiting_action": [
            {"tier": 0, "from": "Person-08", "subject": "Interview with Company-14", "date": "Tue, Dec 1, 2026, 7:04 PM"}]}))
        c = get(S.build(q, NOW, IMSG_OK), "gmail")
        self.assertEqual(c["goal_waiting"], 0); self.assertEqual(c["superseded_not_counted"], ["Person-08"])


class HandledMarks(unittest.TestCase):
    def _q(self, marked_at):
        q = mkq(); fresh(q); (q / "dispatch").mkdir()
        (q / "funnels" / "inputs").mkdir(parents=True)
        (q / "funnels" / "inputs" / "gmail_threads_detail.json").write_text(json.dumps({"as_of": NOW.isoformat(), "threads": []}))
        (q / "dispatch" / "advance-first.json").write_text(json.dumps({"awaiting_action": [
            {"tier": 0, "from": "Company-04", "subject": "Your link to swe-trial-r2", "date": "Mon, Nov 30, 2026, 2:04 PM", "thread_id": "T9"}]}))
        (q / "state" / "comms-no-reply-needed.tsv").write_text("thread_id\twho\treason\tmarked_at_et\tverified_by\nT9\tCompany-04\tautomated link\t%s\tdirect read\n" % marked_at)
        return q

    def test_marked_thread_is_not_waiting_and_is_listed_for_audit(self):
        c = get(S.build(self._q("2026-12-04 20:30 ET"), NOW, IMSG_OK), "gmail")
        self.assertEqual(c["goal_waiting"], 0); self.assertEqual(c["marked_no_reply_needed"], ["Company-04"])

    def test_a_newer_message_than_the_mark_reopens_it(self):
        c = get(S.build(self._q("2026-11-30 10:00 ET"), NOW, IMSG_OK), "gmail")
        self.assertEqual(c["goal_waiting"], 1)


class Tagging(unittest.TestCase):
    def test_goal_tags(self):
        self.assertEqual(S.goal_tag("Interview with Company-13"), "active_interview")
        self.assertEqual(S.goal_tag("Technical Recruiter at Acme"), "jobs_recruiters")
        self.assertEqual(S.goal_tag("RFP response and pricing"), "revenue_buyers")
        self.assertEqual(S.goal_tag("Intro to a seed round investor"), "investors")
        self.assertEqual(S.goal_tag("Bamboo undies for Aussie blokes"), "")
        self.assertEqual(S.goal_tag("x", kind="investor"), "investors")


class Alerts(unittest.TestCase):
    def test_only_a_transition_to_red_is_newly_red(self):
        q = mkq(); fresh(q)
        sc1 = S.build(q, NOW, IMSG_OK)
        self.assertIn("slack", [c["id"] for c in S.newly_red(None, sc1)])
        self.assertEqual(S.newly_red(sc1, sc1), [])               # still red: no repeat post
        PC.record(q, "slack", 0, 0, now=NOW)
        sc2 = S.build(q, NOW, IMSG_OK)
        self.assertNotIn("slack", [c["id"] for c in S.newly_red(sc1, sc2)])

    def test_run_writes_atomically_and_public_view_has_no_names(self):
        q = mkq(); fresh(q)
        live = {"threads": 40, "unanswered": [{"name": "Secret Name", "headline": "Recruiter", "gist": "private gist", "waiting_hours": "2", "reply_needed": True}]}
        (q / "state" / "linkedin-inbox-live.json").write_text(json.dumps(live))
        sc = S.run(q, now=NOW, imsg=IMSG_OK)
        self.assertTrue((q / "state" / "comms_scorecard.json").exists())
        pub = (q / "state" / "comms_scorecard_public.json").read_text()
        self.assertNotIn("Secret Name", pub); self.assertNotIn("private gist", pub)
        self.assertEqual([p.name for p in (q / "state").glob("*.new.*")], [])   # no half-written files left behind
        self.assertIn("percent_green", sc["summary"])

    def test_goal_ledger_counts_answered_when_a_thread_leaves_the_waiting_list(self):
        q = mkq(); fresh(q)
        live = {"threads": 40, "unanswered": [{"name": "R", "headline": "Recruiter", "gist": "x", "waiting_hours": "2", "reply_needed": True}]}
        (q / "state" / "linkedin-inbox-live.json").write_text(json.dumps(live))
        S.run(q, now=NOW, imsg=IMSG_OK)
        (q / "state" / "linkedin-inbox-live.json").write_text(json.dumps({"threads": 40, "unanswered": []}))
        sc = S.run(q, now=NOW + dt.timedelta(minutes=15), imsg=IMSG_OK)
        self.assertEqual(sc["goal_threads_today"]["answered_today"], 1)


class ImsgMetadata(unittest.TestCase):
    def test_kind_from_identifier_shape_only(self):
        self.assertEqual(IM._kind("+13135551234"), "person")
        self.assertEqual(IM._kind("someone#icloud.com".replace("#", "@")), "person")
        self.assertEqual(IM._kind("32665"), "short_code")
        self.assertEqual(IM._kind("chat123456789"), "group")

    def test_module_returns_no_text_or_handles(self):
        for forbidden in ("text", "attributedBody", "attachment", "handle"):
            self.assertNotIn(forbidden, IM.SQL)   # the only query touches ids, direction and dates


class ImsgCache(unittest.TestCase):
    def test_cache_is_used_when_live_read_is_blocked_and_expires_after_2x(self):
        q = mkq()
        (q / "state" / "imsg-metadata.json").write_text(json.dumps({"readable": True, "written_epoch": int(time.time()) - 60,
                                                                    "classes": {"person": {"awaiting_reply": 2, "oldest_wait_h": 3.0}}}))
        self.assertTrue(IM.read_cache(q, 1800)["from_cache"])
        self.assertIsNone(IM.read_cache(q, 30))                 # older than the allowed age: never trusted

    def test_blocked_read_and_no_cache_is_red_with_the_fix_named(self):
        q = mkq(); fresh(q)
        c = get(S.build(q, NOW, {"readable": False}), "imessage")
        self.assertEqual(c["rag"], "red"); self.assertIn("Full Disk Access", c["note"])


class GuardHeartbeat(unittest.TestCase):
    """Dec 4 20:16 ET false alarm: meeting_guard logs only while an event is in its window, so its log mtime is not a heartbeat."""

    def _q(self, hb_age_min):
        import comms_coverage as C
        q = mkq(); (q / "tools").mkdir()
        (q / "tools" / "meeting_guard.log").write_text("old")
        old = time.time() - 3600
        os.utime(q / "tools" / "meeting_guard.log", (old, old))                    # log is an hour old: idle, not dead
        (q / "state" / "calendar-busy.json").write_text(json.dumps({"fetched_at": dt.datetime.now(ET).isoformat()}))
        if hb_age_min is not None:
            hb = q / "state" / "meeting-guard-last-run"; hb.write_text("x")
            t = time.time() - hb_age_min * 60; os.utime(hb, (t, t))
        return C, q

    def test_fresh_heartbeat_with_idle_log_is_not_stale(self):
        C, q = self._q(1)
        info, findings = C.check_calendar(q, dt.datetime.now(ET))
        self.assertNotIn("meeting-guard-stale", [f["key"] for f in findings])

    def test_old_heartbeat_is_stale(self):
        C, q = self._q(30)
        info, findings = C.check_calendar(q, dt.datetime.now(ET))
        self.assertIn("meeting-guard-stale", [f["key"] for f in findings])

    def test_the_guard_script_writes_the_heartbeat(self):
        src = (Path(__file__).resolve().parent / "meeting_guard.sh").read_text()
        self.assertIn("meeting-guard-last-run", src)


if __name__ == "__main__":
    unittest.main()
