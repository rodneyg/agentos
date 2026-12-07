"""Incident class: ~250 GiB filled in two weeks (Rodney t1394u, Nov 25 2026 8:01 PM ET; PM-005
disk-floor-hover recurrence). 149 GiB sat in finished job folders because disk_cleanup only saw a
job as finished when RESULT.md had STATUS: (cloud jobs write RESULT.cloud.md + VERIFIED.md), mkdtemp
scratch trees (.work.XXXXXX) matched no prune pattern, and nothing ran at job completion.
Guard: tools/disk_hygiene.py completion hook in dispatch_pass.finish, sweep with VERIFIED/cloud/
outcomes finish detection, git and open-file safety, per-job budget, retention, growth alert.
"""
from _rt import Base, AQ, run_unit


class DiskHygieneT1394u(Base):
    def test_pinned_unit_guards(self):
        run_unit(self, "test_disk_hygiene", [
            "FinishedDetection.test_cloud_and_verified_and_result_count_as_finished",
            "FinishedDetection.test_freeform_result_counts_after_three_idle_days",
            "ReapJob.test_completion_hook_removes_rebuildable_and_keeps_evidence",
            "ReapJob.test_open_file_holds_the_dir",
            "ReapJob.test_budget_row_and_over_budget_flag",
            "Sweep.test_scratch_with_clean_pushed_repo_is_removed",
            "Sweep.test_scratch_with_unsaved_work_is_kept",
            "Sweep.test_protected_trees_untouched",
            "Retention.test_imsg_copies_retired_after_six_hours",
            "Growth.test_alert_when_free_under_floor_plus_twice_worst_day",
            "Growth.test_cooldown_suppresses_repeat_posts",
            "Growth.test_preview_does_not_start_cooldown",
            "Lock.test_second_sweep_is_skipped_while_one_runs",
            "Wiring.test_dispatch_finish_calls_reap_job",
            "Wiring.test_launchd_runs_cron",
        ])

    def test_floor_unchanged(self):
        src = (AQ / "tools" / "disk_hygiene.py").read_text()
        self.assertRegex(src, r"(?m)^MIN_FREE_GIB = 10\.0\b")

    def test_rules_and_lessons_carry_the_audit(self):
        rules = (AQ / "TASK_RULES.md").read_text()
        self.assertIn("Disk hygiene (Rodney t1394u", rules)
        self.assertIn("tools/disk_hygiene.py", rules)
        self.assertIn("disk-audit-20261125.md", (AQ / "LESSONS.md").read_text())
