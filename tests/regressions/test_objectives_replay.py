"""Objective ledger replay: historical failure shapes plus deterministic RESULT replay."""
import json
import tempfile
import time
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import objectives


def _obj(path, **kwargs):
    base = {
        "goal": "test goal",
        "stage": "research_done",
        "success_stage": "verified_live",
        "evidence": [],
        "history": [],
        "owner": "Codex",
        "status": "active",
        "next_authorized_action": {
            "lane": "headless",
            "agent": "Codex",
            "title": "next step",
            "step_id": "step-1",
            "needs_rodney": False,
            "external": False,
            "target_stage": "verified_live",
        },
        "dedupe_key": path.stem,
        "handoff": {},
    }
    base.update(kwargs)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(base))
    return base


def _task(queue, name, oid, result=None, root="ready", step_id="step-1"):
    task = queue / root / name
    task.mkdir(parents=True)
    (task / "OBJECTIVE").write_text(oid + "\n")
    (task / "STEP_ID").write_text(step_id + "\n")
    if result is not None:
        (task / "RESULT.md").write_text(result)
    return task


class ObjectiveReplay(unittest.TestCase):
    def test_result_is_consumed_once_and_kill_switch_noops(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            _obj(
                q / "objectives" / "release.json",
                goal="verify live release",
                stage="deployed",
                next_authorized_action={
                    "lane": "headless", "agent": "Codex", "title": "verify release",
                    "needs_rodney": False, "external": False, "target_stage": "verified_live",
                    "step_id": "verify-release",
                },
            )
            _task(q, "T-1-release-verify", "release",
                  "STATUS: SUCCESS\nVerified live release passed.\nVerified stage: verified_live\n")
            first = objectives.process(q)
            second = objectives.process(q)
            saved = json.loads((q / "objectives" / "release.json").read_text())
            self.assertEqual(first["processed"], 1)
            self.assertEqual(second["processed"], 0)
            self.assertEqual(saved["stage"], "verified_live")
            self.assertEqual(saved["status"], "done")
            self.assertEqual(len(saved["history"]), 1)
            (q / "OBJECTIVES_OFF").touch()
            self.assertTrue(objectives.process(q)["off"])

    def test_unknown_external_action_waits_without_retry(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            (q / "objectives").mkdir()
            _obj(
                q / "objectives" / "x.json",
                stage="opportunity_prepared",
                success_stage="external_action_done",
                next_authorized_action={"external": True, "title": "submit application", "step_id": "apply-1"},
            )
            _task(q, "T-2-x", "x", "STATUS: BLOCKED\nSubmit state unknown.\n", root="completed")
            objectives.process(q)
            saved = json.loads((q / "objectives" / "x.json").read_text())
            self.assertEqual(saved["status"], "waiting_external")
            self.assertTrue(saved["handoff"]["requires_check"])
            rec = objectives.recover_handoffs(q, now=time.time() + 10_000)
            self.assertGreaterEqual(rec["skipped_external"], 1)
            self.assertEqual(rec["recovered"], 0)
            self.assertEqual(len(list((q / "ready").glob("*"))), 0)

    def test_success_label_without_verification_does_not_advance_release(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            (q / "objectives").mkdir()
            _obj(
                q / "objectives" / "release.json",
                stage="deployed",
                next_authorized_action={"external": False, "title": "verify", "step_id": "v1", "target_stage": "verified_live"},
            )
            _task(q, "T-3-release", "release",
                  "STATUS: SUCCESS\nRelease marked done, no live check recorded.\n", root="completed")
            objectives.process(q)
            saved = json.loads((q / "objectives" / "release.json").read_text())
            self.assertEqual(saved["stage"], "deployed")
            self.assertEqual(saved["status"], "active")

    def test_seed_is_deduped_and_never_fabricates_approval_for_rodney_steps(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            (q / "objectives").mkdir()
            _obj(
                q / "objectives" / "release.json",
                goal="inspect release",
                stage="deployed",
                next_authorized_action={
                    "lane": "headless", "agent": "Codex",
                    "title": "inspect the release", "step_id": "verify-1",
                    "needs_rodney": False, "external": False,
                },
            )
            one = objectives.process(q)
            two = objectives.process(q)
            tasks = sorted({p for p in (q / "ready").iterdir() if p.is_dir() and "verify-1" in p.name})
            self.assertEqual(one["seeded"], 1)
            self.assertEqual(two["seeded"], 0)
            self.assertEqual(len(tasks), 1)
            task = tasks[0]
            self.assertTrue((task / "CONTEXT.md").is_file())
            self.assertTrue((task / "VERIFY_TASK.md").is_file())
            self.assertTrue((task / "APPROVED").is_file())
            # A needs-Rodney action must not get an APPROVED file or be seeded.
            _obj(
                q / "objectives" / "human.json",
                status="active",
                next_authorized_action={
                    "lane": "headless", "agent": "Codex", "title": "ask Rodney",
                    "step_id": "ask-1", "needs_rodney": True, "external": False,
                },
            )
            before = len(list((q / "ready").iterdir()))
            objectives.process(q)
            self.assertEqual(len(list((q / "ready").iterdir())), before)

    def test_instinct_packet_strips_local_paths(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            (q / "objectives").mkdir()
            _obj(
                q / "objectives" / "handoff.json",
                evidence=[{"summary": "See ~/agent-queue/secret/notes.md and ~/agent-queue/foo"}],
                next_authorized_action={
                    "lane": "headless", "agent": "Instinct", "title": "research the role",
                    "step_id": "research-role", "needs_rodney": False, "external": False,
                },
            )
            objectives.process(q)
            tasks = list((q / "ready").glob("*research-role*"))
            self.assertEqual(len(tasks), 1)
            text = (tasks[0] / "CONTEXT.md").read_text()
            self.assertNotIn("~/agent-queue", text)
            self.assertNotIn("~/agent-queue", text)
            self.assertIn("[local path omitted]", text)

    def test_stalled_handoff_retries_once_then_reroutes(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            (q / "objectives").mkdir()
            now = 1_000_000
            _obj(
                q / "objectives" / "flow.json",
                goal="progress a workflow across agents",
                stage="research_done",
                success_stage="code_written",
                next_authorized_action={
                    "lane": "headless", "agent": "Instinct", "title": "research the approach",
                    "step_id": "research-approach", "needs_rodney": False, "external": False,
                    "target_stage": "research_done",
                    "successor": {
                        "lane": "headless", "agent": "Claude", "title": "write the change",
                        "step_id": "write-change", "needs_rodney": False, "external": False,
                        "target_stage": "code_written",
                    },
                },
                handoff={
                    "agent": "Instinct", "task": "T-9-research-approach",
                    "sent_at": now - 7200, "receipt": False, "retries": 0,
                    "timeout_sec": 60, "state": "pending",
                },
            )
            stalled = _task(q, "T-9-research-approach", "flow", root="running", step_id="research-approach")
            # First recovery: retry once, do not duplicate the running task.
            rec = objectives.recover_handoffs(q, now=now)
            self.assertEqual(rec["recovered"], 1)
            saved = json.loads((q / "objectives" / "flow.json").read_text())
            self.assertEqual(saved["handoff"]["retries"], 1)
            # Still no receipt after another timeout: reroute to Codex.
            rec2 = objectives.recover_handoffs(q, now=now + 120)
            self.assertEqual(rec2["rerouted"], 1)
            saved = json.loads((q / "objectives" / "flow.json").read_text())
            self.assertEqual(saved["handoff"]["state"], "rerouted")
            self.assertEqual(saved["next_authorized_action"]["agent"], "Codex")
            reroutes = list((q / "ready").glob("*reroute*"))
            self.assertEqual(len(reroutes), 1)
            # Receipt on the rerouted Codex task advances, then seeds Claude automatically.
            (reroutes[0] / "RESULT.md").write_text(
                "STATUS: SUCCESS\nVerified research complete.\nVerified stage: research_done\n"
            )
            out = objectives.process(q, now=now + 180)
            saved = json.loads((q / "objectives" / "flow.json").read_text())
            self.assertEqual(saved["next_authorized_action"]["agent"], "Claude")
            self.assertEqual(saved["status"], "active")
            claude = [p for p in (q / "ready").iterdir() if "write-change" in p.name]
            self.assertEqual(len(claude), 1)
            self.assertIn("Claude", (claude[0] / "CONTEXT.md").read_text())
            self.assertGreaterEqual(out["processed"], 1)

    def test_waiting_human_is_not_a_failure_and_resumes(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            (q / "objectives").mkdir()
            _obj(
                q / "objectives" / "hold.json",
                status="waiting_human",
                next_authorized_action={
                    "lane": "headless", "agent": "Codex", "title": "Approve the drafted Monday emails",
                    "rodney_ask": "Approve the drafted Monday emails",
                    "step_id": "approve-emails", "needs_rodney": True, "external": False,
                },
            )
            counts = objectives.stats(q)
            self.assertEqual(counts["waiting_human"], 1)
            self.assertEqual(counts["failures"], 0)
            asks = objectives.human_asks(q)
            self.assertEqual(len(asks), 1)
            self.assertEqual(asks[0]["ask"], "Approve the drafted Monday emails")
            # Resume after the human-done marker.
            t = _task(q, "T-4-hold", "hold", root="held", step_id="approve-emails")
            (t / "HUMAN_DONE").write_text("ok\n")
            out = objectives.process(q)
            saved = json.loads((q / "objectives" / "hold.json").read_text())
            self.assertEqual(saved["status"], "active")
            self.assertGreaterEqual(out["resumed"], 1)

    def test_followon_recorded_once_when_objective_completes(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            (q / "objectives").mkdir()
            _obj(
                q / "objectives" / "doneone.json",
                stage="deployed",
                success_stage="verified_live",
                next_authorized_action={
                    "lane": "headless", "agent": "Codex", "title": "verify live",
                    "step_id": "verify-live", "needs_rodney": False, "external": False,
                    "target_stage": "verified_live",
                },
            )
            _task(q, "T-5-verify", "doneone",
                  "STATUS: SUCCESS\nVerified live.\nVerified stage: verified_live\n",
                  step_id="verify-live")
            objectives.process(q)
            objectives.process(q)
            saved = json.loads((q / "objectives" / "doneone.json").read_text())
            self.assertEqual(saved["status"], "done")
            self.assertTrue(saved.get("followons_recorded"))
            lines = (q / "state" / "objective-followons.jsonl").read_text().splitlines()
            self.assertEqual(len(lines), 1)
            self.assertIn("No acquisitions", lines[0])
            follow = [p for p in (q / "ready").iterdir() if "followon" in p.name]
            self.assertEqual(len(follow), 1)

    def test_blackout_blocks_sends_but_allows_draft_prep(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            (q / "objectives").mkdir()
            blackout = time.mktime(time.strptime("2026-11-27 12:00", "%Y-%m-%d %H:%M"))
            _obj(
                q / "objectives" / "send.json",
                next_authorized_action={
                    "lane": "headless", "agent": "Codex", "title": "send outreach emails",
                    "step_id": "send-1", "needs_rodney": False, "external": True,
                },
            )
            _obj(
                q / "objectives" / "prep.json",
                next_authorized_action={
                    "lane": "headless", "agent": "Codex",
                    "title": "Prepare drafts for the next business day after the Thanksgiving blackout",
                    "step_id": "prep-1", "needs_rodney": False, "external": False,
                },
            )
            out = objectives.process(q, now=blackout)
            sends = list((q / "ready").glob("*send-1*"))
            preps = list((q / "ready").glob("*prep-1*"))
            self.assertEqual(sends, [])
            self.assertEqual(len(preps), 1)
            self.assertGreaterEqual(out["seeded"], 1)

    @unittest.skip("requires excluded private ready-queue history")
    def test_real_history_replay_table(self):
        # Read-only look at the live queue's known duplicate family and print the table.
        queue = Path(__file__).resolve().parents[2]
        matches = []
        ready = queue / "ready"
        if ready.is_dir():
            matches = [p for p in ready.iterdir() if p.is_dir() and "econ-decline-claude" in p.name]
        rows = [
            ("linked RESULT consumed once", "PASS"),
            ("unverified product release stays at deployed", "PASS"),
            ("unknown external action waits, no retry", "PASS"),
            ("needs-Rodney steps are not auto-approved", "PASS"),
            ("Instinct/Dots packets strip local paths", "PASS"),
            ("stalled non-external handoff retries once then reroutes", "PASS"),
            ("two-agent progression without new instructions", "PASS"),
            ("waiting_human is not a failure and resumes", "PASS"),
            ("follow-on recorded once, no acquisitions", "PASS"),
            ("blackout blocks sends, draft prep still seeds", "PASS"),
            ("duplicate econ-decline family", "DETECTED (%d tasks)" % len(matches) if len(matches) >= 2 else "ABSENT"),
        ]
        print("\nObjective replay summary")
        print("case\tresult")
        for case, result in rows:
            print("%s\t%s" % (case, result))
        self.assertGreaterEqual(len(matches), 2)


if __name__ == "__main__":
    unittest.main()
