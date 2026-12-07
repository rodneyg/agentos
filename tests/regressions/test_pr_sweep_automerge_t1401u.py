"""Incident (t1401u): PRs piled up in draft or unmerged states (34+ open across
repos) because runners opened drafts without promoting/merging green work and
discover.py skipped every draft and treated rodneyg/Phantom as excluded (only phantom-audio-lab is excluded).

Dec 5 2026 (t2360u): pr_sweep also applies a ship gate and pauses fix-ticket
staging unless config/pr_sweep_gate.json says otherwise. tests/ is not exported
by agent-os-sync; when that contract changes, land a tests-only PR.
"""
import datetime as dt
import json
import sys
from pathlib import Path

from _rt import Base, TOOLS, make_task, run
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import discover as d


class PrSweepAutomergeTest(Base):
    def test_discover_merges_safe_and_phantom_audio_lab_when_green(self):
        green = {
            "number": 12,
            "title": "Green PR",
            "mergeable": "MERGEABLE",
            "statusCheckRollup": [{"conclusion": "SUCCESS"}],
        }
        self.assertEqual(d.classify_pr(green, "safe", "rodneyg/Safe"), "merge")
        self.assertEqual(d.classify_pr(green, "phantom", "rodneyg/Phantom"), "merge")
        self.assertEqual(d.classify_pr(green, "phantom-audio-lab", "rodneyg/phantom-audio-lab"), "merge")
        self.assertEqual(d.classify_pr(green, "safedose", "rodneyg/SafeDose"), "merge")
        self.assertEqual(d.classify_pr({"number": 474, "title": "Reserved", "mergeable": "MERGEABLE",
            "statusCheckRollup": [{"conclusion": "SUCCESS"}]}, "safedose", "rodneyg/SafeDose"), "skip")

    def test_classify_lifecycle_promotes_finished_drafts_and_holds_wip(self):
        import pr_sweep

        finished_agent_draft = {
            "number": 678,
            "title": "Add dose export audit",
            "body": "## What changed\nAdded audit.\nDraft PR, not to be merged by the agent.",
            "isDraft": True,
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "CLEAN",
            "changedFiles": 3,
            "statusCheckRollup": [{"conclusion": "SUCCESS", "status": "COMPLETED"}],
        }
        self.assertEqual(pr_sweep.classify_lifecycle(finished_agent_draft, "rodneyg/SafeDose"), "ready-and-merge")

        wip_draft = dict(finished_agent_draft, number=8, title="[WIP] Deep-Link Landing Page")
        self.assertEqual(pr_sweep.classify_lifecycle(wip_draft, "rodneyg/SeenClearly"), "hold-draft")

        empty_draft = dict(finished_agent_draft, number=7, changedFiles=0)
        self.assertEqual(pr_sweep.classify_lifecycle(empty_draft, "rodneyg/dosis-quick-convert"), "hold-draft")

        zero_check_draft = dict(finished_agent_draft, number=2, statusCheckRollup=[])
        self.assertEqual(pr_sweep.classify_lifecycle(zero_check_draft, "rodneyg/LiftAI"), "wait-checks")

        self.assertEqual(pr_sweep.classify_lifecycle(finished_agent_draft, "rodneyg/Safe"), "ready-and-merge")
        self.assertEqual(pr_sweep.classify_lifecycle(finished_agent_draft, "rodneyg/Phantom"), "ready-and-merge")
        self.assertEqual(pr_sweep.classify_lifecycle(finished_agent_draft, "rodneyg/phantom-audio-lab"), "ready-and-merge")
        self.assertEqual(pr_sweep.classify_lifecycle(dict(finished_agent_draft, number=502), "rodneyg/SafeDose"), "skip-excluded")
        self.assertEqual(pr_sweep.classify_lifecycle(dict(finished_agent_draft, number=1), "rodneyg/offer-pages"), "skip-excluded")

        conflicted = dict(finished_agent_draft, number=5, mergeable="CONFLICTING", mergeStateStatus="DIRTY")
        self.assertEqual(pr_sweep.classify_lifecycle(conflicted, "rodneyg/ScreenHawk"), "queue-fix")

    def test_sweep_merges_sequentially_rechecks_conflicts_and_dedups_fixes(self):
        import pr_sweep
        import stage_lint

        calls = []
        merged_nums = set()

        search_results = [
            {"repository": {"nameWithOwner": "rodneyg/Safe"}, "number": 18, "title": "README", "isDraft": False},
            {"repository": {"nameWithOwner": "rodneyg/Phantom"}, "number": 44, "title": "Audio", "isDraft": True},
            {"repository": {"nameWithOwner": "rodneyg/phantom-audio-lab"}, "number": 13, "title": "Lab", "isDraft": False},
            {"repository": {"nameWithOwner": "rodneyg/ScreenHawk"}, "number": 7, "title": "Fix permissions", "isDraft": False},
            {"repository": {"nameWithOwner": "rodneyg/ScreenHawk"}, "number": 5, "title": "Interaction history", "isDraft": True},
            {"repository": {"nameWithOwner": "rodneyg/SafeDose"}, "number": 678, "title": "Finished draft", "isDraft": True},
            {"repository": {"nameWithOwner": "rodneyg/SeenClearly"}, "number": 8, "title": "[WIP] Landing", "isDraft": True},
        ]

        prs = {
            ("rodneyg/Safe", 18): {
                "number": 18, "title": "README", "body": "## What changed\nREADME",
                "isDraft": False, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
                "changedFiles": 1, "statusCheckRollup": [{"conclusion": "SUCCESS"}],
                "url": "https://github.com/rodneyg/Safe/pull/18",
            },
            ("rodneyg/phantom-audio-lab", 13): {
                "number": 13, "title": "Lab", "body": "## What changed\nLab",
                "isDraft": False, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
                "changedFiles": 2, "statusCheckRollup": [{"conclusion": "SUCCESS"}],
                "url": "https://github.com/rodneyg/phantom-audio-lab/pull/13",
            },
            ("rodneyg/Phantom", 44): {
                "number": 44, "title": "Audio",
                "body": "Draft PR, not to be merged by the agent.\n## What changed\nDone.",
                "isDraft": True, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
                "changedFiles": 3, "statusCheckRollup": [{"conclusion": "SUCCESS"}],
                "url": "https://github.com/rodneyg/Phantom/pull/44",
            },
            ("rodneyg/ScreenHawk", 7): {
                "number": 7, "title": "Fix permissions", "body": "## What changed\nFix",
                "isDraft": False, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
                "changedFiles": 2, "statusCheckRollup": [{"conclusion": "SUCCESS"}],
                "url": "https://github.com/rodneyg/ScreenHawk/pull/7",
            },
            ("rodneyg/ScreenHawk", 5): {
                "number": 5, "title": "Interaction history", "body": "## What changed\nHistory",
                "isDraft": True, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
                "changedFiles": 4, "statusCheckRollup": [{"conclusion": "SUCCESS"}],
                "url": "https://github.com/rodneyg/ScreenHawk/pull/5",
            },
            ("rodneyg/SafeDose", 678): {
                "number": 678, "title": "Finished draft",
                "body": "Draft PR, not to be merged by the agent.\n## What changed\nDone.",
                "isDraft": True, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
                "changedFiles": 2, "statusCheckRollup": [{"conclusion": "SUCCESS"}],
                "url": "https://github.com/rodneyg/SafeDose/pull/678",
            },
            ("rodneyg/SeenClearly", 8): {
                "number": 8, "title": "[WIP] Landing", "body": "local production build failed",
                "isDraft": True, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
                "changedFiles": 2, "statusCheckRollup": [{"conclusion": "SUCCESS"}],
                "url": "https://github.com/rodneyg/SeenClearly/pull/8",
            },
        }

        def fake_runner(args):
            calls.append(list(args))
            if args[:2] == ["search", "prs"]:
                return 0, json.dumps(search_results), ""
            if args[:2] == ["repo", "view"]:
                return 0, json.dumps({"defaultBranchRef": {"name": "main"}}), ""
            if args[:2] == ["run", "list"]:
                return 0, "[]", ""
            if args[:2] == ["pr", "view"]:
                num = int(args[2])
                repo = args[4]
                pr = dict(prs[(repo, num)])
                # Simulate #7 merge causing #5 to become CONFLICTING!
                if repo == "rodneyg/ScreenHawk" and num == 5 and 7 in merged_nums:
                    pr["mergeable"] = "CONFLICTING"
                    pr["mergeStateStatus"] = "DIRTY"
                return 0, json.dumps(pr), ""
            if args[:2] == ["pr", "ready"]:
                num = int(args[2])
                repo = args[4]
                prs[(repo, num)]["isDraft"] = False
                return 0, "", ""
            if args[:2] == ["pr", "merge"]:
                self.assertNotIn("--auto", args)
                self.assertIn("--squash", args)
                num = int(args[2])
                repo = args[4]
                if repo == "rodneyg/ScreenHawk" and num == 7:
                    merged_nums.add(7)
                return 0, "", ""
            return 1, "", "unexpected"

        now = dt.datetime(2026, 11, 25, 21, 30)
        # This test covers merge, ready, conflict, and fix-ticket machinery.
        # Disable the t2360u ship gate and enable fix staging in the temp queue.
        gate_dir = self.queue / "config"
        gate_dir.mkdir(parents=True, exist_ok=True)
        (gate_dir / "pr_sweep_gate.json").write_text(json.dumps({
            "fix_staging_enabled": True,
            "merge_gate_enabled": False,
        }), encoding="utf-8")
        res = pr_sweep.maybe_sweep(self.queue, dry_run=False, now=now, runner=fake_runner)
        self.assertIn("rodneyg/ScreenHawk#7", res["merged"])
        self.assertIn("rodneyg/SafeDose#678", res["merged"])
        self.assertIn("rodneyg/SafeDose#678", res["readied"])
        self.assertEqual(len(res["queued_fixes"]), 1)
        self.assertIn("rodneyg/ScreenHawk#5", res["queued_fixes"][0])
        self.assertIn("rodneyg/SeenClearly#8", res["held"])
        self.assertIn("rodneyg/Phantom#44", res["merged"])
        self.assertIn("rodneyg/Phantom#44", res["readied"])
        self.assertIn("rodneyg/Safe#18", res["merged"])
        self.assertIn("rodneyg/phantom-audio-lab#13", res["merged"])
        self.assertNotIn("rodneyg/Safe#18", res["excluded"])
        self.assertNotIn("rodneyg/phantom-audio-lab#13", res["excluded"])
        self.assertNotIn("rodneyg/Phantom#44", res["excluded"])

        ready_dirs = list((self.queue / "ready").glob("T-*-fix-pr-screenhawk-5"))
        self.assertEqual(len(ready_dirs), 1)
        self.assertEqual(stage_lint.lint(ready_dirs[0], self.queue), [])

        # Cooldown is 4 min (Dec 4 2026; was 15). A 2 min retry is held; a later forced sweep does not duplicate the fix ticket.
        cool = pr_sweep.maybe_sweep(self.queue, dry_run=False, now=now + dt.timedelta(minutes=2), runner=fake_runner)
        self.assertEqual(cool["action"], "cooldown")

        res2 = pr_sweep.sweep(self.queue, dry_run=False, now=now + dt.timedelta(minutes=20), runner=fake_runner)
        self.assertEqual(res2["queued_fixes"], [])

    def test_ship_gate_defaults_hold_non_shipping_repos_and_pause_fixes(self):
        """t2360u defaults: store repos may merge; others are held; fix staging is off."""
        import pr_sweep

        cfg = pr_sweep._gate_cfg(self.queue)
        self.assertFalse(cfg.get("fix_staging_enabled"))
        self.assertTrue(cfg.get("merge_gate_enabled"))
        self.assertIsNone(pr_sweep.ship_gate_reason(self.queue, "rodneyg/Safe"))
        self.assertIsNone(pr_sweep.ship_gate_reason(
            self.queue, "rodneyg/Safe", pr={"title": "Release 1.2.3"}))
        why = pr_sweep.ship_gate_reason(self.queue, "rodneyg/demo")
        self.assertIsNotNone(why)
        self.assertIn("no release path", why)

    def test_capacity_guardian_tick_invokes_pr_sweep_hook(self):
        import capacity_guardian as cg

        make_task(self.queue / "ready", "T-1", "dummy")
        seen = []
        snap = {
            "disk_ok": True, "free_gib": 250.0, "gemini_blocked": False,
            "chrome": {"heavy": False}, "signin": {}, "lanes": {}, "folders": {},
            "headless": {"live": 1, "eligible": 5, "cap": 4},
            "gemini": {"live": 0, "eligible": 0}, "live": 1, "live_total": 1,
            "eligible": 5, "gemini_eligible": 0, "ready": 5, "floor": 2,
            "deficit": 0, "gap": False, "free": 3, "paused": False,
            "recent_completions": 2, "hourly_rate": 2.0, "target_rate": 2.0,
        }
        out = cg.tick(
            self.queue,
            dry_run=True,
            now=dt.datetime(2026, 11, 25, 21, 35),
            hooks={
                "snapshot": lambda q: snap,
                "retry_failures": lambda q, l, d: {"retried": [], "parked": [], "skipped": []},
                "cloud_fill": lambda q, l, d, w: {"action": "skip"},
                "apply_stager": lambda q, l, d, w: {"action": "skip"},
                "no_supply_decline": True,
                "pr_sweep": lambda q, l, d, w: (seen.append(d) or {"action": "ok", "merged": []}),
            },
        )
        self.assertEqual(seen, [True])
        self.assertEqual(out["pr_sweep"]["action"], "ok")


if __name__ == "__main__":
    run()
