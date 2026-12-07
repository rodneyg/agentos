"""T-15407: nine Claude tickets exited MISSING in seconds before claude.sh logged "claude start".

The dispatcher filed each as RUN_FAILED (no retry for non-repo work) until Grok requeued them an hour
later. A claude.sh run that never reached its first step did no work: it is INFRA_FAIL and is requeued.
"""
from __future__ import annotations

import datetime as dt
import os
import time
from pathlib import Path

from _rt import AQ, Base, run

import lane_breaker as lb


def _folder(root: Path, touched_after_launch: bool, extra=()):
    d = root / "T-99001-rerouted-claude"
    d.mkdir()
    (d / "LANE").write_text("claude\n")
    (d / "MODEL.headless-orig").write_text("gpt-6.2-sol\n")
    (d / "REROUTED.md").write_text("rerouted headless->claude by monitor\n")
    marker = d / ".metadata_never_index"
    marker.write_text("")
    launched = dt.datetime.now().astimezone()
    stage_time = time.time() - 3600
    os.utime(marker, (stage_time, stage_time))
    if touched_after_launch:
        os.utime(marker, (time.time() + 5, time.time() + 5))
    for name in extra:
        (d / name).write_text("x\n")
    return d, launched.isoformat(timespec="seconds")


class PrestartExit(Base):
    def test_never_started_run_is_prestart_exit(self):
        d, launched = _folder(self.root, touched_after_launch=False)
        self.assertTrue(lb.prestart_exit(d, "claude", "MISSING", launched))

    def test_missing_marker_file_also_counts(self):
        d, launched = _folder(self.root, touched_after_launch=False)
        (d / ".metadata_never_index").unlink()
        self.assertTrue(lb.prestart_exit(d, "claude", "MISSING", launched))

    def test_started_runs_are_not_prestart_exits(self):
        d, launched = _folder(self.root, touched_after_launch=True)
        self.assertEqual(lb.prestart_exit(d, "claude", "MISSING", launched), "")
        for name in ("claude.log", "claude-auth-status.json", "RESULT.md"):
            self.setUp()
            d2, l2 = _folder(self.root, touched_after_launch=False, extra=(name,))
            self.assertEqual(lb.prestart_exit(d2, "claude", "MISSING", l2), "", name)

    def test_other_lanes_and_statuses_untouched(self):
        d, launched = _folder(self.root, touched_after_launch=False)
        self.assertEqual(lb.prestart_exit(d, "headless", "MISSING", launched), "")
        self.assertEqual(lb.prestart_exit(d, "claude", "FAILED", launched), "")
        self.assertEqual(lb.prestart_exit(d, "claude", "MISSING", "not-a-time"), "")

    def test_dispatcher_marks_infra_fail_and_attempts_requeue_it(self):
        text = (AQ / "dispatch_pass.py").read_text(encoding="utf-8")
        self.assertIn("lane_breaker.prestart_exit(", text)
        self.assertIn("dispatch-runner-prestart-exit", text)
        att = (AQ / "tools" / "attempts.py").read_text(encoding="utf-8")
        self.assertIn('(directory / "INFRA_FAIL").is_file()', att)

    def test_claude_sh_logs_early_exit_and_survives_stripe_read_failure(self):
        text = (AQ / "claude.sh").read_text(encoding="utf-8")
        self.assertIn("CLAUDE_STARTED=0", text)
        self.assertIn("claude prestart exit rc=", text)
        self.assertIn("CLAUDE_STARTED=1", text)
        stripe = [ln for ln in text.splitlines() if "STRIPE_API_KEY=\"$(" in ln]
        self.assertTrue(stripe and all('|| STRIPE_API_KEY=""' in ln for ln in stripe), stripe)
        # the pid-file trap must keep logging too (it replaces the first EXIT trap)
        pid_trap = [ln for ln in text.splitlines() if ln.startswith("trap ") and ".pid" in ln]
        self.assertTrue(pid_trap and all("prestart exit" in ln for ln in pid_trap), pid_trap)
        # The dispatcher can classify missing runs, but it cannot recover the wrapper's
        # exit code/line. Persist both in the task receipt before the process disappears.
        self.assertIn('>> "$DIR/INFRA_FAIL"', text)
        self.assertIn('>> "$DIR/INFRA_FAIL"', pid_trap[0])
        self.assertIn('claude prestart exit rc=$_rc line=${BASH_LINENO[0]:-?}', text)

    def test_prestart_receipt_is_append_only_and_classifiable(self):
        d, launched = _folder(self.root, touched_after_launch=False)
        receipt = d / "INFRA_FAIL"
        detail = "claude prestart exit rc=2 line=44"
        with receipt.open("a") as f:
            f.write(detail + "\n")
        self.assertIn(detail, receipt.read_text())
        self.assertTrue(lb.prestart_exit(d, "claude", "MISSING", launched))


if __name__ == "__main__":
    run()
