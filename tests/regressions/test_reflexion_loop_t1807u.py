#!/usr/bin/env python3
"""t1807u Reflexion (Shinn et al. 2023): Actor -> Evaluator -> Reflection -> Memory -> Improved action,
end to end through the real Agent OS entry points, against a copy of the LIVE lesson memory.

Isolated temp queue + temp HOME (see _rt). The live state/postmortems.jsonl and docs/CAPABILITIES.md are
copied in, so the lessons under test are the ones the Mini uses right now. Real dispatch_pass.launch() runs a
stub lane runner, real verify()/finish()/verify_gate/attempts decide the outcome. Never sends, posts, opens a
browser or calls a model (the completeness verifier is injected; _rt blocks imsg/model/network subprocesses).

Covers the seven incidents Rodney named in t1807u:
  1 Mark calendar invite missing its attendee        5 previously authorized emails left held
  2 BTO YouTube failing under Instinct (Codex path)   6 stale Needs Rodney entries resurfacing
  3 Vouch escalated instead of regular Chrome         7 completed work missing from the live Task Board
  4 Government portal task escalated without checking Instinct
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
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

import postmortem as pm
import attempts
import needs_rodney_guard as nrg
import agent_auto_answer as aaa
try:
    import completeness_audit as ca
except ImportError:  # the public agent-os export does not ship the completeness audit
    ca = None
import stage_lint

ET = ZoneInfo("America/Detroit")
LIVE = Path.home() / "agent-queue"
if os.environ.get("AQ_TEST_FAKE_HOME") or not (LIVE / "state" / "postmortems.jsonl").exists():
    LIVE = AQ
# Default: the exact live lessons under test, frozen as a fixture so other lessons recorded later cannot
# change the outcome. T1807U_LIVE_MEMORY=1 runs the same tests against a copy of the whole live memory.
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "t1807u_live_lessons.jsonl"
USE_LIVE_MEMORY = os.environ.get("T1807U_LIVE_MEMORY") == "1" and (LIVE / "state" / "postmortems.jsonl").exists()
CAL_LESSON = "PM-9948412322995921217954762314"
BTO_LESSON = "PM-994841232299592121795470317"

RUNNER = """#!/bin/bash
# stub lane runner (t1807u regression): behaves like a runner that finished its work
D="$1"
if [ -f "$D/FAIL_WITH" ]; then printf 'STATUS: SUCCESS\\n\\n## How we verified\\n- claimed\\n' > "$D/RESULT.md"; exit 0; fi
mkdir -p "$D/evidence"
printf '{"attendees":[{"email":"mark@example.net"}],"hangoutLink":"https://meet.google.com/x"}\\n' > "$D/evidence/calendar-readback.json"
printf 'STATUS: SUCCESS\\n\\nInvite sent and read back: evidence/calendar-readback.json https://calendar.google.com/calendar/event?eid=x\\n\\n## Lessons applied\\n- used the retrieved lesson\\n\\n## How we verified\\n- VERIFY.sh\\n- calendar_invite_guard read-back\\n' > "$D/RESULT.md"
"""


class _Live(unittest.TestCase):
    """Temp queue seeded with the live lesson memory and capability registry."""

    def setUp(self):
        self.root, self.home, self.q = make_env()
        for d in ("state", "docs", "dispatch", "headless", "completed"):
            (self.q / d).mkdir(parents=True, exist_ok=True)
        src = LIVE / "state" / "postmortems.jsonl" if USE_LIVE_MEMORY else FIXTURE
        if not src.exists() or not (LIVE / "docs" / "CAPABILITIES.md").exists():
            self.skipTest("needs the private lesson fixture and CAPABILITIES.md (*.jsonl fixtures are not exported)")
        shutil.copy(src, self.q / "state" / "postmortems.jsonl")
        shutil.copy(LIVE / "docs" / "CAPABILITIES.md", self.q / "docs" / "CAPABILITIES.md")
        (self.q / "pending-board-update.tsv").write_text("task_id\tsheet\ttab\trow_or_key\tfield\tvalue\trecorded_at_et\n")
        self._env = dict(os.environ)
        os.environ["PM_PATH"] = str(self.q / "state" / "postmortems.jsonl")  # every pm call hits the copy
        pm._LESSON_CACHE.clear()

    def tearDown(self):
        os.environ.clear(); os.environ.update(self._env)
        shutil.rmtree(self.root, ignore_errors=True)

    def metrics(self):
        return pm.learning_metrics(self.q)

    def ticket(self, base, name, task, lane="headless", verify="#!/bin/bash\nexit 0\n", extra=None):
        d = self.q / base / name
        d.mkdir(parents=True)
        tid = "-".join(name.split("-")[:2])
        (d / "TASK.md").write_text(f"# {tid} {task}\n\nBoard row: {tid} on the Agent Task Board.\n\n{task}\n")
        (d / "LANE").write_text(lane + "\n")
        (d / "VALUE").write_text("B\n")
        (d / "APPROVED").write_text(f"Approved by: Example Owner\nApproved at: 2026-12-01 09:00 ET\nBoard row: {tid}\n")
        (d / "VERIFY.sh").write_text(verify)
        (d / "VERIFY.sh").chmod(0o755)
        for k, v in (extra or {}).items():
            (d / k).write_text(v)
        return d


class ReflexionLoopThroughDispatcher(_Live):
    """The actual dispatcher path: launch -> runner -> VERIFY.sh -> verify_gate -> attempts -> memory."""

    def _mod(self):
        (self.q / "headless.sh").write_text(RUNNER)
        mod = load_dispatch(self.q, self.home)
        mod.allowed = lambda key, directory: True
        self.events = []
        mod.log = lambda task, event, detail: self.events.append((str(task), str(event), str(detail)))
        return mod

    def _run_once(self, mod, folder):
        tid = "-".join(folder.name.split("-")[:2])
        key = attempts.attempt_key(tid, folder)
        dest = self.q / "headless" / folder.name
        ledger = []
        self.assertTrue(mod.launch(key, folder, dest, ledger, "headless.sh"), self.events[-3:])
        pid = int(ledger[-1][3])
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass
        for _ in range(100):
            if (dest / "RESULT.md").exists():
                break
            time.sleep(0.05)
        mod.verify(ledger, 0)
        return key, dest

    def test_loop_retrieves_before_acting_and_evaluator_scores_the_lesson(self):
        """Incident 1 at the actor: a calendar booking ticket gets the Mark attendee lesson before it runs,
        and the independent verify outcome is written back to that lesson's counts."""
        mod = self._mod()
        before = pm.get(CAL_LESSON, self.q)
        folder = self.ticket("ready", "T-5001-book-call-person-39-company-22",
                             "Book a call with Person-39 (COMPANY-22): create the Google Calendar invite with a Google Meet link.")
        key, dest = self._run_once(mod, folder)
        task = (dest / "TASK.md").read_text()
        self.assertIn(pm.PREACTION_HEADER, task)
        self.assertIn(CAL_LESSON, task)
        self.assertIn(CAL_LESSON, json.loads((dest / pm.PREACTION_FILE).read_text())["ids"])
        self.assertTrue(any(e[1] == "dispatch-lessons-retrieved" for e in self.events))
        self.assertEqual(json.loads((dest / "attempts.json").read_text())["state"], "VERIFIED")
        after = pm.get(CAL_LESSON, self.q)
        self.assertEqual(int(after.get("applied_success") or 0), int(before.get("applied_success") or 0) + 1)
        self.assertEqual(after["status"], before["status"])  # counter updates never change lifecycle status
        m = self.metrics()
        self.assertGreaterEqual(m["totals"]["lessons_retrieved"], 1)
        self.assertEqual(m["totals"]["lessons_applied_succeeded"], m["totals"]["lessons_retrieved"])
        self.assertEqual(m["behavior"]["lesson_applied_success_rate"], 1.0)
        self.assertEqual(m["behavior"]["median_attempts_to_verified"], 1)

    def test_runner_claim_without_evidence_is_not_success_and_counts_against_the_lesson(self):
        """The executing agent is never the sole judge: a bare SUCCESS claim is VERIFY_FAILED by verify_gate,
        and the lesson retrieved for that run records a repeat failure instead of a success."""
        mod = self._mod()
        folder = self.ticket("ready", "T-5005-book-call-person-39-company-22", "Send Person-39 (COMPANY-22) a Google Calendar invite.",
                             extra={"FAIL_WITH": "1\n"})
        self._run_once(mod, folder)
        again = self.q / "ready" / folder.name
        self.assertIn("no independent outcome evidence", (again / "attempt-1" / "VERIFIED.md").read_text())
        self.assertGreaterEqual(int(pm.get(CAL_LESSON, self.q).get("applied_failure") or 0), 1)
        self.assertGreaterEqual(self.metrics()["totals"]["repeat_failures_after_lesson"], 1)
        self.assertEqual(self.metrics()["totals"]["lessons_applied_succeeded"], 0)

    def test_identical_failure_switches_to_a_proven_lane(self):
        """Every retry changes strategy: the second identical failure moves the ticket to the lane a lesson
        proved for this situation, instead of replaying the same trajectory."""
        pm.record_recovery_loop(route="claude", outcome="succeeded", evidence="T-1 VERIFIED on claude",
                                situation="widget build fix", agent="Claude", prefer_lane="claude",
                                component="attempts", queue=self.q, refresh_digest=False)
        mod = self._mod()
        fail = "#!/bin/bash\necho 'FAIL: dist/widget.js missing'\nexit 1\n"
        folder = self.ticket("ready", "T-5002-widget-build-fix", "Fix the widget build.", verify=fail,
                             extra={"REPO": "x\n", "FAIL_WITH": "1\n"})
        self._run_once(mod, folder)
        again = self.q / "ready" / folder.name
        self.assertEqual((again / "ATTEMPT").read_text().strip(), "2")
        self.assertEqual((again / "LANE").read_text().strip(), "headless")  # first failure: ordinary retry
        self._run_once(mod, again)
        third = self.q / "ready" / folder.name
        self.assertTrue(third.exists(), "expected a requeue on a different lane")
        self.assertEqual((third / "LANE").read_text().strip(), "claude")
        self.assertEqual((third / "LANE.original").read_text().strip(), "headless")
        self.assertEqual(self.metrics()["totals"]["strategy_changes"], 1)

    def test_identical_failure_without_alternative_is_not_replayed(self):
        mod = self._mod()
        fail = "#!/bin/bash\necho 'FAIL: dist/gadget.js missing'\nexit 1\n"
        folder = self.ticket("ready", "T-5003-gadget-build-fix", "Fix the gadget build.", verify=fail,
                             extra={"REPO": "x\n", "FAIL_WITH": "1\n"})
        self._run_once(mod, folder)
        self._run_once(mod, self.q / "ready" / folder.name)
        self.assertFalse((self.q / "ready" / folder.name).exists())
        dest = self.q / "headless" / folder.name
        self.assertEqual(json.loads((dest / "attempts.json").read_text())["state"], "NEEDS_ATTENTION")
        self.assertIn("failed identically", (dest / "NEEDS_ATTENTION").read_text())
        self.assertEqual(self.metrics()["totals"]["identical_retries_blocked"], 1)

    def test_retry_success_is_learned_with_the_real_agent(self):
        """Successes are captured too: a VERIFIED retry records a working path credited to the lane's agent."""
        d = self.ticket("headless", "T-5004-report-fix.a2", "Fix the report.", lane="claude")
        entry = {"attempt": 2, "stage": "VERIFIED", "lane": "claude", "cause": "", "run_result": "RUN_OK", "verify_result": "PASS"}
        attempts._record_recovery_loop_safe(self.q, d, entry)
        rows = [x for x in pm.lessons(self.q) if x.get("loop_key") and x.get("route") == "claude" and "report" in str(x.get("working_path"))]
        self.assertTrue(rows)
        self.assertEqual(rows[0]["agent"], "Claude")
        self.assertEqual(rows[0]["success_count"], 1)


class SevenIncidents(_Live):
    def test_1_mark_calendar_invite_requires_attendee_and_readback(self):
        g = [sys.executable, str(TOOLS / "calendar_invite_guard.py")]
        r = subprocess.run(g + ["--mode", "validate", "--title", "Call - Person-39 (COMPANY-22)", "--send-updates", "all"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2, r.stdout)
        live = self.q / "live.json"
        live.write_text(json.dumps({"attendees": [{"email": "owner@example.com"}], "hangoutLink": "https://meet.google.com/x"}))
        r = subprocess.run(g + ["--mode", "readback", "--expected", "mark@example.net", "--live-json", str(live)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2, r.stdout)  # the agent's "invited" claim is not the outcome
        live.write_text(json.dumps({"attendees": [{"email": "mark@example.net"}], "hangoutLink": "https://meet.google.com/x"}))
        r = subprocess.run(g + ["--mode", "readback", "--expected", "mark@example.net", "--live-json", str(live)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout)
        hits = pm.preaction(self.ticket("ready", "T-5101-schedule-meeting-mark", "Send Mark a calendar invite for Thursday."), self.q)
        self.assertIn(CAL_LESSON, [h["id"] for h in hits])

    def test_2_bto_instinct_failure_is_delegated_to_the_proven_codex_path(self):
        sent = []
        rows = [{"rowid": "r1", "who": "Instinct",
                 "text": "T-777 I couldn't schedule the BTO Shorts: YouTube Studio asked for a passkey when I tried to switch channel to Beat the Odds."}]
        out = aaa.tick(self.q, send=True, reader=lambda h, l: rows, send_fn=lambda h, b: sent.append(b), handles={"Instinct": "x"})
        self.assertEqual(out["escalated"], [])
        self.assertEqual(len(out["rerouted"]), 1)
        self.assertEqual(out["rerouted"][0]["lane"], "browser-parallel")
        staged = next((self.q / "next-queue").glob("T-*"))
        self.assertIn("Route to Codex", (staged / "TASK.md").read_text())
        self.assertEqual(stage_lint.lint(staged, self.q), [])
        self.assertIn("Mini is taking this one", sent[0])
        self.assertIn(BTO_LESSON, sent[0])
        # The Instinct failure is now memory: the same situation will not be handed back to Instinct.
        self.assertIn("instinct", pm.failed_routes(rows[0]["text"], queue=self.q))
        again = aaa.tick(self.q, send=False, reader=lambda h, l: [dict(rows[0], rowid="r2")], handles={"Instinct": "x"})
        self.assertEqual(len(list((self.q / "next-queue").glob("T-*"))), 1)  # deduped, not a second ticket
        self.assertEqual(again["escalated"], [])

    def _asks(self, rows):
        nrg._write_rows(nrg.tsv_path(self.q), [dict({"asked_at_et": "2026-12-01 06:00 ET", "agent": "Codex", "context": "",
                                                    "status": "open"}, **r) for r in rows])

    def test_3_vouch_agent_browser_wall_goes_to_regular_chrome_not_rodney(self):
        self._asks([{"task": "T-21355", "question": "Need Rodney to complete Google Verify it's you for the Vouch 0.5.5 Chrome Web Store "
                     "dashboard. The agent-parallel profile (CDP 9460) is blocked at accounts.google.com sign-in."}])
        res = nrg.sweep_tsv(self.q, stage=True)
        self.assertEqual(len(res["rejected"]), 1)
        self.assertTrue(nrg.read_rows(self.q)[0]["status"].startswith("resolved"))
        staged = next((self.q / "next-queue").glob("T-*"))
        self.assertEqual((staged / "LANE").read_text().strip(), "screen")
        body = (staged / "TASK.md").read_text()
        self.assertIn("regular Chrome", body)
        self.assertNotIn("No everyday Chrome", body)  # the legacy contradiction at this decision point is gone
        self.assertEqual(stage_lint.lint(staged, self.q), [])

    def test_4_government_portal_is_checked_with_instinct_before_any_escalation(self):
        self._asks([{"task": "government portal", "question": "Sign in to the government portal and confirm the account is verified.",
                     "context": "https://example.com/government-portal"}])
        self.assertEqual(nrg.classify(self._q_text(), "https://example.com/government-portal", self.q).reason, "instinct_unqueried")
        nrg.sweep_tsv(self.q, stage=True)
        self.assertTrue(nrg.read_rows(self.q)[0]["status"].startswith("resolved"))
        staged = next((self.q / "next-queue").glob("T-*"))
        self.assertIn("Instinct", (staged / "TASK.md").read_text())

    def _q_text(self):
        return "Sign in to the government portal and confirm the account is verified."

    def test_5_authorized_held_email_is_released_not_reapproved(self):
        import send_queue
        mon = dt.datetime(2026, 11, 30, 6, 30, tzinfo=ET)
        row = {"hold_reason": "Thanksgiving blackout; standing authorization t1758u", "resume_condition": "auto at release_at",
               "release_at_et": "2026-11-30 06:20"}
        self.assertTrue(send_queue.should_release_hold(row, mon))
        self._asks([{"task": "MON-1130", "question": "Re-approve the authorized CharlotteWorks RFP email that stayed held after the blackout?"}])
        nrg.sweep_tsv(self.q, stage=False)
        self.assertTrue(nrg.read_rows(self.q)[0]["status"].startswith("resolved"))
        d = nrg.classify("Re-approve the authorized IACET question that stayed held? deadline missed", "manual-release", self.q)
        self.assertNotEqual(d.reason, "proven_path")  # the no-auto-release exception survives

    def test_6_stale_needs_rodney_entry_is_resolved_once_and_does_not_resurface(self):
        self._asks([{"task": "T-21355", "question": "Need Rodney to complete Google passkey on the Chrome Web Store dashboard; "
                     "agent-parallel profile blocked at accounts.google.com sign-in."}])
        nrg.sweep_tsv(self.q, stage=True)
        first = nrg.read_rows(self.q)[0]["status"]
        nrg.sweep_tsv(self.q, stage=True)
        self.assertEqual(nrg.read_rows(self.q)[0]["status"], first)
        self.assertEqual(len(list((self.q / "next-queue").glob("T-*"))), 1)
        self.assertEqual([r for r in nrg.build_tab_rows(self.q) if "Chrome Web Store" in json.dumps(r)], [])
        (self.q / "state" / "needs-rodney-tab-rowmap.json").write_text(json.dumps(
            {"last_row": 2, "rows": {"T-21355|stale ask": {"row": 2, "status": "Open"}}}))
        ops = []
        nrg.push_tab_rows_keyed(self.q, [], enqueue=ops.append)
        self.assertEqual([o["values"][0][0] for o in ops], ["Resolved"])

    @unittest.skipIf(ca is None, "completeness_audit not in this checkout")
    def test_7_completed_work_reaches_the_board_and_the_miss_is_reflected(self):
        d = self.q / "completed" / "T-501-finished"
        d.mkdir(parents=True)
        (d / "TASK.md").write_text("# T-501 test\n\nBoard row: T-501\n")
        (d / "VALUE").write_text("B\n"); (d / "LANE").write_text("headless\n")
        (d / "RESULT.md").write_text("STATUS: SUCCESS\nMerged PR https://github.com/rodneyg/x/pull/7\n## How we verified\nok\n")
        (d / "VERIFIED.md").write_text("VERDICT: PASS\nMethod: script\n")
        old = time.time() - 5 * 3600
        for p in (d, *d.iterdir()):
            os.utime(p, (old, old))
        now = time.time()
        out = ca.tick(self.q, now=now, force=True, send_brief=False, model=lambda pack: ("VERIFIED", "rows present"))
        self.assertEqual(len(out["auto_resolved"]), 1)
        done = self.q / "dispatch" / "google-outbox-done.jsonl"
        done.write_text(json.dumps({"kind": "sheet_bulk_update_by_key", "key": "board-bulk", "rows": [["T-501", "Done"]],
                                    "done_at": "2099-01-01 00:00:00 ET", "detail": "wrote 1 row, read back matched"}) + "\n")
        ca.tick(self.q, now=now + 5, send_brief=False, model=lambda pack: ("VERIFIED", "rows present"))
        rec = ca.load_state(self.q)["findings"][out["auto_resolved"][0]]
        self.assertEqual(rec["status"], "verified")
        self.assertIn("Board write", rec["root_cause"])
        les = [x for x in pm.lessons(self.q) if x.get("route") == "completeness-unrecorded-auto"]
        self.assertEqual(len(les), 1)
        self.assertEqual(les[0]["success_count"], 1)
        self.assertGreaterEqual(self.metrics()["totals"]["missed_discovered"], 1)


class MemoryHygiene(_Live):
    def test_consolidation_retires_duplicate_rules_and_keeps_the_better_one(self):
        res = pm.consolidate(self.q, dry_run=True)
        for old, keep in res["retired"]:
            self.assertNotEqual(old, keep)
        pm.consolidate(self.q)
        ids = {x["id"] for x in pm.lessons(self.q)}
        for old, keep in res["retired"]:
            self.assertNotIn(old, ids)
            self.assertIn(keep, ids)
        self.assertEqual(pm.consolidate(self.q)["retired"], [])  # idempotent

    def test_a_path_that_stopped_working_is_no_longer_proven(self):
        les = pm.record_recovery_loop(route="browser-parallel", outcome="succeeded", evidence="ok", situation="zeta portal upload",
                                      prefer_lane="browser-parallel", queue=self.q, refresh_digest=False)
        self.assertTrue(pm.proven_path("zeta portal upload blocked", "route", self.q))
        for _ in range(2):
            pm.record_recovery_loop(route="browser-parallel", outcome="failed", evidence="wall", situation="zeta portal upload",
                                    queue=self.q, refresh_digest=False)
        self.assertIsNone(pm.proven_path("zeta portal upload blocked", "route", self.q))
        self.assertIn("browser-parallel", pm.failed_routes("zeta portal upload blocked", queue=self.q))


if __name__ == "__main__":
    unittest.main(verbosity=2)
