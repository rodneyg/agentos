"""T-13604: Claude Max dispatcher lane.

A LANE=claude ticket must run on claude.sh, must not increment Codex launches,
and tools/claude_quota.py must block new launches above the configured weekly
ceiling or when the 5-hour session is at the 90% stop line. The weekly curve is
informational and does not throttle launches.
Linear work is not routed to Claude. Experimental PRs stay drafts when DRAFT_PR is set.
Ordinary green-CI PRs may be merged except Phantom Audio Lab. No extra usage credits.
"""
from __future__ import annotations

import datetime as dt
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from _rt import Base, dispatch_harness, make_task, run

import claude_quota as cq
import stage_lint

ET = ZoneInfo("America/Detroit")


def _write_limits(queue: Path, weekly=0.0, session=0.0, resets_at=None, window=10080):
    data = {
        "weekly_used_percent": weekly,
        "session_used_percent": session,
        "window_minutes": window,
    }
    if resets_at is not None:
        data["resets_at"] = resets_at.isoformat()
    cq.write_limits(queue, data)


class ClaudeQuotaPacing(Base):
    def test_ceiling_blocks_above_90(self):
        _write_limits(self.queue, weekly=91.0)
        ok, why = cq.budget_allows(self.queue)
        self.assertFalse(ok, why)
        self.assertIn("90%", why)
        self.assertEqual(cq.preflight(self.queue, self.queue / "ready"), 3)

    def test_ceiling_file_is_persistent_and_70_is_allowed(self):
        self.assertEqual(cq.PACE_CEILING_PCT, 90.0)
        cq.write_ceiling_file(self.queue, 90)
        self.assertEqual(cq._pace_ceiling(self.queue), 90.0)
        self.assertLess(70.0, cq._pace_ceiling(self.queue))

    def test_curve_is_informational_when_ahead_of_target(self):
        # This week's reset from /usage is Sat Nov 28 6:00 AM ET.
        now = dt.datetime(2026, 11, 24, 12, 0, tzinfo=ET)
        reset = dt.datetime(2026, 11, 28, 6, 0, tzinfo=ET)
        _write_limits(self.queue, weekly=40.0, session=10.0, resets_at=reset)
        ok, why = cq.budget_allows(self.queue, now=now)
        self.assertTrue(ok, why)

    def test_under_curve_in_afternoon_window_allows(self):
        now = dt.datetime(2026, 11, 24, 14, 0, tzinfo=ET)
        reset = dt.datetime(2026, 11, 28, 6, 0, tzinfo=ET)
        _write_limits(self.queue, weekly=2.0, session=22.0, resets_at=reset)
        ok, why = cq.budget_allows(self.queue, now=now)
        self.assertTrue(ok, why)

    def test_session_stop_line_blocks_at_90(self):
        now = dt.datetime(2026, 11, 24, 14, 0, tzinfo=ET)
        reset = dt.datetime(2026, 11, 28, 6, 0, tzinfo=ET)
        _write_limits(self.queue, weekly=2.0, session=90.0, resets_at=reset)
        task = make_task(self.queue / "ready", "T-13641", "ops-brief")
        ok, why = cq.budget_allows(self.queue, task, now=now)
        self.assertFalse(ok, why)
        self.assertIn("90%", why)
        self.assertIn("session", why.lower())
        # Leave headroom: even URGENT must not push the 5-hour session over the line.
        (task / "URGENT").write_text("urgent\n")
        ok, why = cq.budget_allows(self.queue, task, now=now)
        self.assertFalse(ok, why)

    def test_hard_weekly_flag_blocks(self):
        (self.queue / "state").mkdir(parents=True, exist_ok=True)
        (self.queue / "state" / "CLAUDE_LIMIT_WEEK").write_text(
            "2026-11-24 12:00 ET weekly limit hit\nresets at 2026-11-30 05:53 ET\n"
        )
        now = dt.datetime(2026, 11, 30, 5, 52, tzinfo=ET)
        ok, why = cq.budget_allows(self.queue, now=now)
        self.assertFalse(ok, why)
        self.assertIn("weekly", why.lower())


class ClaudeDispatchLane(Base):
    def _harness(self):
        (self.queue / "claude.sh").write_text("#!/bin/bash\nexit 0\n")
        (self.queue / "claude.sh").chmod(0o755)
        mod, events, launched, real = dispatch_harness(self.queue, self.home)
        # Spy on Codex record_launch / budget_allows without changing live state files.
        recorded = []

        def record_launch(*args, **kwargs):
            recorded.append((args, kwargs))

        class _Codex:
            def is_blocked(self, queue):
                return False, None, ""

            def launch_allowance(self, queue):
                return 99, "ok"

            def budget_allows(self, *a, **k):
                return True, "ok"

            def record_launch(self, *a, **k):
                record_launch(*a, **k)

            def mark_probe(self, *a, **k):
                return None

        mod.codex_quota = _Codex()
        return mod, events, launched, recorded

    def test_lane_claude_selects_claude_sh_and_skips_codex_record(self):
        mod, events, launched, recorded = self._harness()
        make_task(self.queue / "ready", "T-13642", "ops-auth-brief", lane="claude")
        make_task(self.queue / "ready", "T-13643", "headless-docs-note", lane="headless")
        mod.dispatch()
        by_key = {k: r for k, _, r in launched}
        self.assertEqual(by_key.get("T-13642"), "claude.sh", launched)
        self.assertEqual(by_key.get("T-13643"), "headless.sh", launched)
        # Only the headless ticket may increment Codex launches.
        self.assertEqual(len(recorded), 1, recorded)
        joined = " ".join(str(x) for x in recorded)
        self.assertIn("T-13643", joined)
        self.assertNotIn("T-13642", joined)

    def test_quota_gate_blocks_launch_above_ceiling(self):
        # t1444u: with headless room the ticket now reroutes to Codex (test_hold_recovery_t1444u). This test pins
        # the gate itself, so the reroute is switched off here: Claude never launches above the ceiling.
        _write_limits(self.queue, weekly=91.0)
        mod, events, launched, recorded = self._harness()
        make_task(self.queue / "ready", "T-13644", "ops-auth-brief", lane="claude")
        os.environ["AQ_NO_CLAUDE_REROUTE"] = "1"
        try:
            mod.dispatch()
        finally:
            os.environ.pop("AQ_NO_CLAUDE_REROUTE", None)
        self.assertEqual(launched, [])
        self.assertTrue(
            any(e[1] == "dispatch-claude-quota-deferred" for e in events),
            events,
        )
        self.assertEqual(recorded, [])

    def test_linear_posts_are_not_routed_to_claude(self):
        mod, events, launched, recorded = self._harness()
        folder = make_task(self.queue / "ready", "T-13645", "linear-comment-saf-183", lane="claude")
        (folder / "TASK.md").write_text(
            "Board row: T-13645 on the Agent Task Board (Sheet x, tab Tasks).\n"
            "Post a comment on Linear issue SAF-183 with the onboarding status.\n"
        )
        mod.dispatch()
        self.assertEqual(launched, [])
        self.assertTrue(
            any(e[1] == "dispatch-claude-linear-skipped" for e in events),
            events,
        )
        self.assertTrue(mod.is_linear_post(folder))

    def test_stage_lint_accepts_claude_lane(self):
        folder = make_task(self.queue / "ready", "T-13646", "ops-auth-brief", lane="claude")
        issues = stage_lint.lint(folder, self.queue)
        self.assertEqual(issues, [], issues)

    def test_wrapper_defaults_sonnet_and_drafts_experiments(self):
        # The installed wrapper (or AQ_ROOT copy) must keep these contracts.
        from _rt import AQ
        text = (AQ / "claude.sh").read_text(encoding="utf-8")
        self.assertIn("MODEL_ARGS=(--model sonnet)", text)
        self.assertIn("claude_difficulty.py", text)
        self.assertIn("RETRIED_OPUS", text)
        self.assertIn("gh pr create --draft", text)
        self.assertIn('if [ -f "$DIR/DRAFT_PR" ]', text)
        self.assertIn("except Phantom Audio Lab PRs", text)
        self.assertIn('if [ -f "$DIR/DRAFT_PR" ]', text)
        self.assertNotIn("Linear reads and writes are allowed when TASK.md asks", text)
        self.assertIn("Do not use Linear", text)
        self.assertNotIn("mcp__linear", text)
        self.assertIn("mcp__claude_ai_Google_Drive__share_file", text)
        self.assertIn("mcp__claude_ai_Google_Drive__create_file", text)
        self.assertIn("WebSearch", text)
        self.assertIn("WebFetch", text)
        self.assertNotIn("mcp__claude_ai_Gmail__send", text)
        self.assertIn("mcp__claude_ai_Gmail__search_threads", text)
        self.assertNotIn("--strict-mcp-config", text)
        self.assertIn("Phantom Audio Lab", text)
        self.assertIn("unset ANTHROPIC_API_KEY", text)
        self.assertIn('"$CLAUDE" -p', text)
        # Comments may forbid --bare; the invocation must never pass it.
        invoke = [ln for ln in text.splitlines() if '"$CLAUDE"' in ln or "CLAUDE_BIN" in ln]
        self.assertTrue(any(' -p ' in ln or ' -p"' in ln or "-p " in ln for ln in invoke), invoke)
        self.assertFalse(any("--bare" in ln and not ln.strip().startswith("#") for ln in text.splitlines()),
                         "wrapper must not pass --bare")
        auto = (AQ / "autopause.sh").read_text(encoding="utf-8")
        self.assertIn("for dir in headless claude", auto)
        self.assertIn('"$Q"/$dir/*.pid', auto)


if __name__ == "__main__":
    run()
