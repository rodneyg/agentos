"""t1553u (Nov 26 2026): machine-guard deferrals must not burn the 3-attempt cap.

After the claude.sh exec-bit fix, dispatcher launches start and then exit 75 with DEFERRED.md when
load is over the hard throttle line. finish() still recorded those as MISSING/FAIL, so three
deferrals (58716, 58831) became NEEDS_ATTENTION without the job ever running.
"""
from __future__ import annotations

import datetime as dt
import os
import time
from pathlib import Path

from _rt import AQ, Base, run

import attempts


def _task(root: Path, name="T-99002-defer-guard"):
    d = root / name
    d.mkdir()
    (d / "LANE").write_text("claude\n")
    (d / "TASK.md").write_text("Hunt the next batch.\n")
    (d / "ATTEMPT").write_text("1\n")
    (d / "DEFERRED.md").write_text("DEFERRED by machine guard, not started: load 30.59 on 12 cores\n")
    return d


def _iso():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


class DeferredDoesNotBurnAttempts(Base):
    def test_deferred_status_is_not_run_failed(self):
        self.assertEqual(attempts.stage_for("DEFERRED", "FAIL"), "DEFERRED")
        self.assertEqual(attempts.stage_for("DEFERRED", "DEFERRED"), "DEFERRED")
        self.assertEqual(attempts.stage_for("MISSING", "FAIL"), "RUN_FAILED")

    def test_three_deferrals_requeue_without_needs_attention(self):
        q = self.root / "queue"
        (q / "ready").mkdir(parents=True)
        (q / "dispatch").mkdir()
        (q / "state").mkdir()
        name = "T-99002-defer-guard"
        d = _task(self.root, name)
        home = self.root / "runhome"
        home.mkdir()
        launched = _iso()
        stage = attempts.after_finish(q, "T-99002", d, launched, _iso(), "DEFERRED", "none", 0, "DEFERRED", "throttled")
        self.assertEqual(stage, "REQUEUED")
        parked = q / "ready" / name
        self.assertTrue(parked.is_dir(), "deferred ticket must return to ready/")
        self.assertFalse((parked / "NEEDS_ATTENTION").exists())
        # Further deferrals, including a fourth: still not NEEDS_ATTENTION.
        for i, key in enumerate(("T-99002.a2", "T-99002.a3", "T-99002.a4"), start=2):
            live = home / name
            if live.exists():
                raise AssertionError(f"home copy still present before attempt {i}")
            parked.rename(live)
            (live / "DEFERRED.md").write_text(f"DEFERRED again {i}\n")
            stage = attempts.after_finish(q, key, live, _iso(), _iso(), "DEFERRED", "none", 0, "DEFERRED", "throttled")
            self.assertEqual(stage, "REQUEUED", f"attempt {i} {stage}")
            parked = q / "ready" / name
            self.assertTrue(parked.is_dir())
            self.assertFalse((parked / "NEEDS_ATTENTION").exists(), f"attempt {i} went to NEEDS_ATTENTION")
        data = attempts.load_json(parked)
        failed = [a for a in data.get("attempts", []) if a.get("stage") in ("RUN_FAILED", "VERIFY_FAILED")]
        self.assertEqual(failed, [])
        deferred = [a for a in data.get("attempts", []) if a.get("stage") == "DEFERRED"]
        self.assertGreaterEqual(len(deferred), 3)

    def test_finish_overrides_missing_when_deferred_md_is_fresh(self):
        text = (AQ / "dispatch_pass.py").read_text(encoding="utf-8")
        self.assertIn("def fresh_deferral(", text)
        self.assertIn('status = "DEFERRED"', text)
        self.assertIn('verdict = "DEFERRED"', text)
        # after_finish must see DEFERRED, not the earlier MISSING default
        idx_status = text.find('status = "DEFERRED"')
        idx_after = text.find("task_attempts.after_finish")
        self.assertGreater(idx_status, 0)
        self.assertGreater(idx_after, idx_status)


if __name__ == "__main__":
    run()
