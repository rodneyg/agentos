"""Incident COS-42 (Nov 22 2026): qualified applications stalled. (1) Instinct handoff tickets ran on the
Codex headless lane, so the Codex limit (12:42 ET, reset Nov 28) stopped every batch. (2) The capacity
guardian called an idle Instinct "unresponsive" at 15:59 and rerouted T-12003 to headless (Codex). (3)
"Agent busy" counted Instinct's long LinkedIn sweep (T-11764) as an open batch, so T-11881 and T-11971 sent
nothing. Fix: deterministic tools/handoff_runner.py launched on handoff_runner.sh even while Codex is held;
the guardian never reroutes handoffs; busy means an open APPLY batch only.
"""
import datetime as dt
from _rt import Base, dispatch_harness, make_task, run
import handoff_runner as hr


class HandoffRouting(Base):
    def test_handoff_launches_on_deterministic_runner_while_codex_held(self):
        import codex_quota
        mod, events, launched, real = dispatch_harness(self.queue, self.home)
        codex_quota.write_flag(self.queue, codex_quota.now_et() + dt.timedelta(days=3), "limit")
        (self.queue / "handoff_runner.sh").write_text("#!/bin/bash\nexit 0\n")
        make_task(self.queue / "ready", "T-7801", "handoff-instinct-apply-1122-1600")
        make_task(self.queue / "ready", "T-7802", "vouch-changelog-and-docs-drift-1122-1600")
        mod.dispatch()
        keys = {k: r for k, _, r in launched}
        self.assertEqual(keys.get("T-7801"), "handoff_runner.sh", launched)
        self.assertNotIn("T-7802", keys, "Codex work stays held during the limit")
        rw = self.queue / "ready" / "T-7802-vouch-changelog-and-docs-drift-1122-1600" / "RESUME_WHEN"
        self.assertTrue(rw.exists() and "DEFERRED" in rw.read_text(), "held Codex task is DEFERRED with a resume-when")

    def test_long_sweep_is_not_an_open_apply_batch(self):
        t = dt.datetime(2026, 11, 22, 12, 35).astimezone()
        thread = [{"who": "me", "time": "2026-11-22 09:00:00 ET", "text": "T-11764: LinkedIn sweep, reply to recruiters"},
                  {"who": "Instinct", "time": "2026-11-22 11:17:25 ET", "text": "130 replies sent so far."}]
        sent = [["2026-11-22 07:54:33 ET", "T-11732", "dots", "SpruceID", "x", "u", "sent"]]
        self.assertEqual(hr.open_apply_batches("instinct", thread, sent, t), [])

    def test_recent_apply_batch_without_done_is_open_and_done_closes_it(self):
        t = dt.datetime(2026, 11, 22, 12, 30).astimezone()
        sent = [["2026-11-22 12:00:00 ET", "T-9001", "instinct", "Co", "Role", "u", "sent"]]
        self.assertEqual(hr.open_apply_batches("instinct", [], sent, t), ["T-9001"])
        done = [{"who": "Instinct", "time": "2026-11-22 12:20:00 ET", "text": "DONE T-9001: 3 applied"}]
        self.assertEqual(hr.open_apply_batches("instinct", done, sent, t), [])
        tap = [{"who": "Instinct", "time": "2026-11-22 12:01:00 ET", "text": "Reacted \U0001F440 to \u201cT-9001: 8 applications ... Reply DONE T-9001 with company\u201d"}]
        self.assertEqual(hr.open_apply_batches("instinct", tap, sent, t), ["T-9001"], "a tapback quoting our message is not DONE")
        later = dt.datetime(2026, 11, 22, 13, 5).astimezone()
        self.assertEqual(hr.open_apply_batches("instinct", [], sent, later), [], "stale after 60 min")

    def test_message_has_no_local_paths_and_honors_rules(self):
        msg = hr.render("instinct", "T-9002", [{"company": "Co", "role": "Senior Engineer", "url": "https://jobs.lever.co/co/1"}], True)
        self.assertFalse(hr.LOCAL_PATH_RE.search(msg))
        self.assertIn("$170k", msg)
        self.assertIn("intro video", msg)
        self.assertIn("Never mention any side company", msg)
        self.assertNotIn("LLC", msg)
        self.assertIn("finish the current item, do this batch", msg)
        self.assertNotIn("\u2014", msg)

    def test_guardian_never_reroutes_handoffs(self):
        src = (hr.TOOLS / "capacity_guardian.py").read_text()
        self.assertIn('re.search(r"handoff-(instinct|dots|muse)", folder.name)', src)


if __name__ == "__main__":
    run()
