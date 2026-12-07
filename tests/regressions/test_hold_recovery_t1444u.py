"""Incident t1444u (Nov 26 2026 12:42 PM ET): 64 of 70 ready tasks were held while 18 of 20 headless slots sat idle.
Holds were treated as endpoints: finished handoffs, accidental seeds, one-night holds and met resume conditions sat for
days; 14 Claude-lane tickets waited at the Claude stop line with Codex idle; holiday NB_HARD pacing kept product work
for Fri-Sun. Fix: tools/hold_resolver.py track() classifies every hold by cause, recovers artificial ones (moves only,
never sends), keeps legitimate ones, tracks held_since / attempts / advanced_at, and writes the held-work metric;
dispatch_pass reroutes Claude-quota tickets to headless.sh; headless_guard pulls holiday pacing forward."""
import datetime as dt
import json
import os
import time
import unittest
from _rt import Base, make_task, dispatch_harness
import hold_resolver as hr
import headless_guard as hg


def _future(hours=30):
    return (dt.datetime.now() + dt.timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M")


def _age(path, hours):
    t = time.time() - hours * 3600
    os.utime(path, (t, t))


class HoldRecovery(Base):
    def _track(self, **kw):
        base = dict(pr_state=lambda repo, n: "MERGED", messages=lambda: [], free_headless=10, jobs_gate_closed=True)
        base.update(kw)
        return hr.track(self.queue, **base)

    def test_artificial_holds_recovered_and_legit_kept(self):
        ready, held = self.queue / "ready", self.queue / "held"
        # artificial
        seed = make_task(held, "T-10615", "apply-src-greenhouse", approved=True)
        (seed / "HELD.md").write_text("Held 2026-11-21. Accidentally seeded by seed_next_queue.py. Do not delete.\n")
        _age(seed / "HELD.md", 120)
        done = make_task(held, "T-11081", "linkedin-reply-person-49-instinct", result="# T-11081 RESULT\nSTATUS: SUCCESS\n")
        (done / "HOLD").write_text("HOLD until Instinct replies DONE for T-11081. Do not start a second send.\n")
        pr = make_task(ready, "T-994841231394", "safe-readme-screenshots-open-pr")
        (pr / "HOLD").write_text("Held so attempt 2 does not open a second PR. rodneyg/Safe PR #21 is being rebased. "
                                 "Release or close this ticket after PR #21 is MERGED.\n")
        night = make_task(ready, "T-1075", "apply-t1071-authorized-rerun", lane="screen")
        (night / "HOLD").write_text("HOLD: signed-in browser work is going to Instinct. Do not start this on screen.sh tonight.\n")
        _age(night / "HOLD", 48)
        # legitimate
        sec = make_task(ready, "T-1284", "linkedin-alumni-safe", lane="screen")
        (sec / "HOLD").write_text("LinkedIn security checkpoint hit at 3:17 PM Nov 20; paused until Rodney clears it\n")
        mrg = make_task(ready, "T-13784", "phantom-audio-lab-live-verify-fix-merge")
        (mrg / "HOLD").write_text("Held out of Claude scheduled windows: this lane must not merge PRs.\n")
        gate = make_task(ready, "T-2098", "screenhawk-awesome-chrome-pr")
        (gate / "HOLD").write_text("HOLD until ScreenHawk Chrome Web Store 1.0.1 is public. Lift this HOLD only after T-2096 reports.\n")
        wait = make_task(held, "T-18092", "linkedin-reply-and-book-person-26-instinct")
        (wait / "HOLD").write_text("HOLD until Instinct replies DONE for T-18092. Do not start a second send.\n")
        m = self._track()
        self.assertTrue((self.queue / "superseded" / seed.name).is_dir())
        self.assertTrue((self.queue / "completed" / done.name).is_dir())
        self.assertTrue((self.queue / "completed" / pr.name).is_dir())
        self.assertTrue((self.queue / "superseded" / night.name).is_dir())
        self.assertTrue((self.queue / "completed" / pr.name / "HOLD-RESOLVED.md").is_file())
        for d in (sec, mrg, gate, wait):
            self.assertTrue(d.is_dir(), d.name)
        self.assertEqual(m["unnecessary_unresolved"], 0, m)
        self.assertEqual(m["legitimate"], 4, m)
        self.assertEqual(m["by_cause_before"].get("ACCIDENTAL_SEED"), 1)
        self.assertEqual(m["by_cause_after"].get("SECURITY_BLOCK"), 1)
        self.assertEqual(m["by_cause_after"].get("MERGE_APPROVAL"), 1)
        trk = json.loads((self.queue / hr.TRACKER_REL).read_text())
        closed = {r["task"]: r for r in trk["closed"]}
        self.assertIn(pr.name, closed)
        self.assertTrue(closed[pr.name]["advanced_at"])
        self.assertEqual(closed[pr.name]["attempts"][-1]["action"], "archive-completed")
        live = trk["tasks"][wait.name]
        for k in ("held_since", "cause", "attempts", "advanced_at"):
            self.assertIn(k, live)
        self.assertTrue((self.queue / hr.METRICS_JSON_REL).is_file())
        self.assertIn("unnecessary unresolved=0", hr.metric_line(self.queue))

    def test_fresh_accidental_seed_waits_for_review(self):
        d = make_task(self.queue / "held", "T-10700", "apply-src-fresh")
        (d / "HELD.md").write_text("Accidentally seeded by seed_next_queue.py; under review.\n")
        self._track()
        self.assertTrue(d.is_dir())

    def test_abandoned_sweep_aged_by_staging_files_not_dir(self):
        d = self.queue / "ready" / "OS-20261120-2000-opportunity-sweep"
        d.mkdir(parents=True)
        for n in ("TASK.md", "APPROVED", "LANE", "VERIFY.sh"):
            (d / n).write_text("x\n")
        _age(d / "APPROVED", 100)
        _age(d / "LANE", 100)
        _age(d / "VERIFY.sh", 100)
        (d / "note.txt").write_text("fresh write bumps the dir mtime\n")
        self._track()
        self.assertTrue((self.queue / "superseded" / d.name).is_dir())

    def test_open_pr_stays_dependency(self):
        pr = make_task(self.queue / "ready", "T-500", "safe-readme-open-pr")
        (pr / "HOLD").write_text("Release or close this ticket after rodneyg/Safe PR #21 is MERGED.\n")
        m = self._track(pr_state=lambda repo, n: "OPEN")
        self.assertTrue(pr.is_dir())
        self.assertEqual(m["by_cause_after"], {"DEPENDENCY": 1})

    def test_agent_reply_settles_handoff(self):
        wait = make_task(self.queue / "held", "T-9001", "linkedin-reply-and-book-person-41-healthcare-digital-instinct")
        (wait / "HOLD").write_text("HOLD until Instinct replies DONE for T-9001. Do not start a second send.\n")
        now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
        msgs = hr.parse_agent_messages(f"{now}:00 ET\tme\t1\tcheck Person-41, confirmed?\n"
                                       f"{now}:30 ET\tInstinct\t2\tDONE sweep\n• Person-41: already calendared.\n")
        self.assertEqual(len(msgs), 1)
        self._track(messages=lambda: msgs)
        self.assertTrue(wait.is_dir(), "agent confirmation alone must not archive an unverified LinkedIn reply")
        (wait / "VERIFIED.txt").write_text("Live LinkedIn thread reread confirmed delivery.\n")
        self._track(messages=lambda: msgs)
        self.assertTrue((self.queue / "completed" / wait.name).is_dir())

    def test_yield_hold_follows_supply_gate(self):
        y = make_task(self.queue / "ready", "T-19548", "econ-decline-claude-job-discovery", lane="claude")
        (y / "HOLD").write_text("PM-098: job-discovery theme verified 6 of 74; held so Codex slots go to themes that verify. "
                                "Release by deleting this file once yield recovers.\n")
        self._track(jobs_gate_closed=True)
        self.assertTrue((y / "HOLD").exists())
        self._track(jobs_gate_closed=False)
        self.assertFalse((y / "HOLD").exists())
        self.assertTrue(list(y.glob("HOLD.released-*")))

    def test_release_by_other_worker_is_recorded(self):
        y = make_task(self.queue / "ready", "T-17097", "econ-decline-qualifying-job-discovery", lane="claude")
        (y / "HOLD.released-t1444u").write_text("PM-098 (2026-11-25 21:3x ET preflight): low yield.\n"
                                                "2026-11-26 13:06 ET RELEASED by t1444u reconcile.\n")
        self._track()
        trk = json.loads((self.queue / hr.TRACKER_REL).read_text())
        rec = [r for r in trk["closed"] if r["task"] == y.name][0]
        self.assertEqual(rec["held_since"], "2026-11-25 21:30")
        self.assertIn("released", rec["outcome"])

    def test_holiday_pacing_vs_outreach_blackout(self):
        ready = self.queue / "ready"
        (self.queue / "config").mkdir(exist_ok=True)
        end = (dt.datetime.now() + dt.timedelta(days=3)).strftime("%Y-%m-%dT06:00:00")
        (self.queue / "config" / "policy_rules.json").write_text(json.dumps({"blackout_windows": [{"end": end}]}))
        h = make_task(ready, "T-17254", "holiday-27-codex-product-safedose-fix", not_before=_future(20),
                      extra={"NB_HARD": "holiday-day:2026-11-27\n"})
        mon = make_task(ready, "T-17277", "holiday-29-codex-verify-monday-readiness", not_before=_future(60),
                        extra={"NB_HARD": "holiday-day:2026-11-29\n"})
        o = make_task(ready, "T-30000", "ada-outreach-send-batch", not_before=_future(40))
        m = self._track(free_headless=1)
        self.assertEqual(m["by_cause_after"].get("HOLIDAY_PACING"), 1, m)
        self.assertEqual(m["by_cause_after"].get("DATE_BOUND_SCHEDULE"), 1, m)
        self.assertEqual(m["by_cause_after"].get("OUTREACH_BLACKOUT"), 1, m)
        self.assertTrue(hg.holiday_pacing_only(h))
        self.assertFalse(hg.holiday_pacing_only(mon))
        m0 = self._track(free_headless=0)
        self.assertEqual(m0["by_cause_after"].get("QUEUED_FOR_CAPACITY"), 1, m0)

    def test_guard_pulls_holiday_pacing_forward_not_monday(self):
        ready = self.queue / "ready"
        h = make_task(ready, "T-17254", "holiday-27-codex-product-safedose-fix", not_before=_future(20),
                      extra={"NB_HARD": "holiday-day:2026-11-27\n"})
        mon = make_task(ready, "T-17277", "holiday-29-codex-verify-monday-readiness", not_before=_future(60),
                        extra={"NB_HARD": "holiday-day:2026-11-29\n"})
        snap = {"free": 5, "eligible": 0, "live": 0, "cloud_cap": 0, "cloud_live": 0, "paused": False}
        pulled = hg.pull_forward(self.queue, snap, lambda *a: None, dry_run=False)
        self.assertIn("T-17254", pulled)
        self.assertNotIn("T-17277", pulled)
        self.assertNotEqual((mon / "NOT_BEFORE").read_text().strip(), dt.datetime.now().strftime("%Y-%m-%d %H:%M"))


class ClaudeReroute(Base):
    def _harness(self):
        (self.queue / "claude.sh").write_text("#!/bin/bash\nexit 0\n")
        (self.queue / "claude.sh").chmod(0o755)
        mod, events, launched, real = dispatch_harness(self.queue, self.home)

        class _Codex:
            def is_blocked(self, queue):
                return False, None, ""

            def launch_allowance(self, queue):
                return 99, "ok"

            def budget_allows(self, *a, **k):
                return True, "ok"

            def record_launch(self, *a, **k):
                return None

            def mark_probe(self, *a, **k):
                return None

        mod.codex_quota = _Codex()
        mod.claude_quota_blocked = lambda entry=None: (True, "Claude 5-hour session usage 97% is at or above the 90% stop line")
        return mod, events, launched

    def test_claude_quota_ticket_runs_on_codex(self):
        mod, events, launched = self._harness()
        t = make_task(self.queue / "ready", "T-19753", "econ-decline-claude-product-improve-safedose", lane="claude")
        mod.dispatch()
        self.assertEqual([(k, r) for k, _, r in launched], [("T-19753", "headless.sh")], events)
        self.assertEqual((t / "LANE").read_text().strip(), "headless")
        self.assertEqual((t / "LANE.original").read_text().strip(), "claude")
        self.assertTrue(any(e[1] == "dispatch-claude-rerouted-codex" for e in events), events)

    def test_claude_only_ticket_waits(self):
        mod, events, launched = self._harness()
        t = make_task(self.queue / "ready", "T-19754", "econ-claude-only", lane="claude", extra={"CLAUDE_ONLY": "1\n"})
        mod.dispatch()
        self.assertEqual(launched, [])
        self.assertEqual((t / "LANE").read_text().strip(), "claude")
        self.assertTrue(any(e[1] == "dispatch-claude-quota-deferred" for e in events), events)



class CodexReroute(Base):
    """Inverse of ClaudeReroute: when Codex is exhausted, eligible headless tickets run on claude.sh."""

    def _harness(self, claude_blocked=False, cap=3):
        (self.queue / "claude.sh").write_text("#!/bin/bash\nexit 0\n")
        (self.queue / "claude.sh").chmod(0o755)
        mod, events, launched, real = dispatch_harness(self.queue, self.home)

        class _Codex:
            def is_blocked(self, queue):
                return True, "2026-12-02 20:55", "codex usage limit until 2026-12-02 20:55 ET"

            def launch_allowance(self, queue):
                return 0, "codex usage limit until 2026-12-02 20:55 ET"

            def budget_allows(self, *a, **k):
                return False, "codex usage limit"

            def record_launch(self, *a, **k):
                return None

            def mark_probe(self, *a, **k):
                return None

        class _Claude:
            def record_launch(self, *a, **k):
                return None

        mod.codex_quota = _Codex()
        mod.claude_quota = _Claude()
        if claude_blocked:
            mod.claude_quota_blocked = lambda entry=None: (True, "Claude 5-hour session usage 97% is at or above the 90% stop line")
        else:
            mod.claude_quota_blocked = lambda entry=None: (False, "")
        mod.claude_cap = lambda: cap
        return mod, events, launched

    def test_codex_quota_ticket_runs_on_claude(self):
        mod, events, launched = self._harness()
        t = make_task(self.queue / "ready", "T-232189", "econ-decline-product-verify-vouch")
        mod.dispatch()
        self.assertEqual([(k, r) for k, _, r in launched], [("T-232189", "claude.sh")], events)
        self.assertEqual((t / "LANE").read_text().strip(), "claude")
        self.assertEqual((t / "LANE.original").read_text().strip(), "headless")
        self.assertTrue((t / "REROUTED.md").is_file())
        self.assertIn("Relaunched on claude.sh", (t / "REROUTED.md").read_text())
        self.assertTrue(any(e[1] == "dispatch-codex-rerouted-claude" for e in events), events)

    def test_original_claude_ticket_returns_to_claude(self):
        mod, events, launched = self._harness()
        t = make_task(self.queue / "ready", "T-19550", "econ-decline-claude-product-improve-vouch",
                      extra={"LANE.original": "claude\n"})
        mod.dispatch()
        self.assertEqual([(k, r) for k, _, r in launched], [("T-19550", "claude.sh")], events)
        self.assertEqual((t / "LANE").read_text().strip(), "claude")
        self.assertEqual((t / "LANE.original").read_text().strip(), "claude")
        self.assertTrue(any(e[1] == "dispatch-codex-rerouted-claude" for e in events), events)

    def test_phantom_merge_stays_on_codex_hold(self):
        mod, events, launched = self._harness()
        t = make_task(self.queue / "ready", "T-232287", "phantom-audio-lab-live-verify-fix-merge")
        mod.dispatch()
        self.assertEqual(launched, [])
        self.assertEqual((t / "LANE").read_text().strip(), "headless")
        self.assertFalse((t / "LANE.original").exists())
        self.assertTrue(any(e[1] == "dispatch-codex-quota-deferred" for e in events), events)

    def test_when_claude_also_blocked_stays_deferred(self):
        mod, events, launched = self._harness(claude_blocked=True)
        t = make_task(self.queue / "ready", "T-232189", "econ-decline-product-verify-vouch")
        mod.dispatch()
        self.assertEqual(launched, [])
        self.assertEqual((t / "LANE").read_text().strip(), "headless")
        self.assertTrue(any(e[1] == "dispatch-codex-quota-deferred" for e in events), events)

    def test_overflow_keeps_claude_lane_for_later_slot(self):
        mod, events, launched = self._harness(cap=1)
        a = make_task(self.queue / "ready", "T-232282", "pipeline-ahead-product-deps-security")
        b = make_task(self.queue / "ready", "T-232288", "safedose-open-pr-ci-triage")
        mod.dispatch()
        launched_ids = [k for k, _, r in launched]
        self.assertEqual(len(launched_ids), 1, events)
        self.assertIn(launched_ids[0], ("T-232282", "T-232288"), events)
        self.assertEqual((a / "LANE").read_text().strip(), "claude")
        self.assertEqual((b / "LANE").read_text().strip(), "claude")
        self.assertTrue(any(e[1] == "dispatch-codex-rerouted-claude" for e in events), events)
        self.assertTrue(any(e[1] == "dispatch-waiting" and "claude cap" in e[2] for e in events), events)
        held_back = "T-232282" if launched_ids[0] == "T-232288" else "T-232288"
        self.assertTrue(any(e[0] == held_back and e[1] == "dispatch-waiting" for e in events), events)

    def test_flag_disables_reroute(self):
        os.environ["AQ_NO_CODEX_REROUTE"] = "1"
        try:
            mod, events, launched = self._harness()
            t = make_task(self.queue / "ready", "T-232189", "econ-decline-product-verify-vouch")
            mod.dispatch()
            self.assertEqual(launched, [])
            self.assertEqual((t / "LANE").read_text().strip(), "headless")
            self.assertTrue(any(e[1] == "dispatch-codex-quota-deferred" for e in events), events)
        finally:
            os.environ.pop("AQ_NO_CODEX_REROUTE", None)



if __name__ == "__main__":
    unittest.main(verbosity=1)
