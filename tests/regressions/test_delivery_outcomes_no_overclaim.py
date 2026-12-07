#!/usr/bin/env python3
"""Reporting must not treat an opened PR or a merge as a live deployment.

Overnight reports marked GitHub PRs status=live after STATUS: SUCCESS, and
mapped the word merged to live, without evidence of a default-branch merge,
a production READY deploy, or a working production URL. Four states are
recorded separately and each needs evidence.
"""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from _rt import AQ, TOOLS, make_env, make_task

sys.path.insert(0, str(TOOLS))
import delivery_outcomes as d  # noqa: E402
import distribution_log as dl  # noqa: E402
import batch_report as br  # noqa: E402
import capacity_guardian as cg  # noqa: E402
import check_task_evidence as ev  # noqa: E402


PR = "https://github.com/rodneyg/vouch/pull/126"


class DeliveryOutcomesNoOverclaim(unittest.TestCase):
    def test_pr_url_alone_is_opened_only(self):
        states = d.classify(f"STATUS: SUCCESS\n\nOpened {PR}\n")
        self.assertTrue(states["pr_opened"])
        self.assertEqual(states["pr_url"], PR)
        self.assertFalse(states["pr_merged"])
        self.assertFalse(states["deploy_ready"])
        self.assertFalse(states["live_works"])

    def test_prose_squash_merged_is_claim_not_evidence(self):
        text = f"STATUS: SUCCESS\nSquash-merged {PR} at abcdef0. Vercel deployment succeeded.\n"
        states = d.classify(text)
        self.assertTrue(states["pr_opened"])
        self.assertFalse(states["pr_merged"])
        self.assertFalse(states["deploy_ready"])
        self.assertFalse(states["live_works"])
        self.assertTrue(any("merged" in x for x in states["overclaims"]))
        self.assertTrue(any("deployment" in x for x in states["overclaims"]))

    def test_merge_on_default_branch_needs_sha_and_base(self):
        states = d.classify(
            f"STATUS: SUCCESS\n{PR}\n",
            evidence={
                "pr": {
                    "url": PR,
                    "merged": True,
                    "merge_sha": "7e3bcf5d4d5f",
                    "base": "main",
                    "default_branch": "main",
                }
            },
        )
        self.assertTrue(states["pr_merged"])
        self.assertEqual(states["merge_sha"], "7e3bcf5d4d5f")
        self.assertFalse(states["deploy_ready"])
        self.assertFalse(states["live_works"])

    def test_merge_to_feature_branch_is_not_default_branch_merge(self):
        states = d.classify(
            f"STATUS: SUCCESS\nSquash-merged {PR} at b4309b9bff0e.\n",
            evidence={
                "pr": {
                    "url": PR,
                    "merged": True,
                    "merge_sha": "b4309b9bff0e",
                    "base": "t-vouch-embeddable-badge",
                    "default_branch": "main",
                }
            },
        )
        self.assertFalse(states["pr_merged"])
        self.assertIn("t-vouch-embeddable-badge", " ".join(states["notes"]))
        self.assertTrue(states["overclaims"])

    def test_preview_deploy_is_not_production_ready(self):
        states = d.classify(
            f"{PR}\nVercel deployment completed\n",
            evidence={
                "pr": {
                    "url": PR,
                    "merged": True,
                    "merge_sha": "7e3bcf5d4d5f",
                    "base": "main",
                    "default_branch": "main",
                },
                "deploy": {
                    "environment": "Preview",
                    "state": "SUCCESS",
                    "sha": "7e3bcf5d4d5f",
                    "contains_commit": True,
                },
            },
        )
        self.assertTrue(states["pr_merged"])
        self.assertFalse(states["deploy_ready"])
        self.assertTrue(any("deployment" in x for x in states["overclaims"]))

    def test_production_ready_containing_commit_counts(self):
        states = d.classify(
            f"{PR}\n",
            evidence={
                "pr": {
                    "url": PR,
                    "merged": True,
                    "merge_sha": "7e3bcf5d4d5f",
                    "base": "main",
                    "default_branch": "main",
                },
                "deploy": {
                    "environment": "Production",
                    "state": "READY",
                    "sha": "1dc3be020d1f",
                    "contains_commit": True,
                },
            },
        )
        self.assertTrue(states["deploy_ready"])
        self.assertFalse(states["live_works"])

    def test_live_requires_production_url_http_and_deploy(self):
        ev = {
            "pr": {
                "url": PR,
                "merged": True,
                "merge_sha": "7e3bcf5d4d5f",
                "base": "main",
                "default_branch": "main",
            },
            "deploy": {
                "environment": "production",
                "state": "success",
                "sha": "1dc3be020d1f",
                "contains_commit": True,
            },
        }
        rejected = d.classify(
            f"{PR}\nlive at {PR}\n",
            evidence={**ev, "live": {"url": PR, "http_status": 200, "body_ok": True}},
        )
        self.assertFalse(rejected["live_works"])
        preview = d.classify(
            f"{PR}\n",
            evidence={
                **ev,
                "live": {
                    "url": "https://vouch-ambwd0yoz-rodneygs-projects.vercel.app/",
                    "http_status": 200,
                    "body_ok": True,
                },
            },
        )
        self.assertFalse(preview["live_works"])
        ok = d.classify(
            f"{PR}\n",
            evidence={
                **ev,
                "live": {
                    "url": "https://vouch.exampleowner.com/",
                    "http_status": 200,
                    "body_ok": True,
                },
            },
        )
        self.assertTrue(ok["live_works"])
        self.assertEqual(ok["live_http"], "200")

    def test_live_http_200_without_deploy_is_not_this_commit(self):
        states = d.classify(
            f"{PR}\nverified live\n",
            evidence={
                "pr": {
                    "url": PR,
                    "merged": True,
                    "merge_sha": "7e3bcf5d4d5f",
                    "base": "main",
                    "default_branch": "main",
                },
                "live": {
                    "url": "https://vouch.exampleowner.com/",
                    "http_status": 200,
                    "body_ok": True,
                },
            },
        )
        self.assertTrue(states["pr_merged"])
        self.assertFalse(states["deploy_ready"])
        self.assertFalse(states["live_works"])

    def test_format_block_round_trips_as_evidence(self):
        first = d.classify(
            PR,
            evidence={
                "pr": {
                    "url": PR,
                    "merged": True,
                    "merge_sha": "7e3bcf5d4d5f",
                    "base": "main",
                    "default_branch": "main",
                },
                "deploy": {
                    "environment": "production",
                    "state": "READY",
                    "sha": "1dc3be020d1f",
                    "contains_commit": True,
                },
                "live": {
                    "url": "https://vouch.exampleowner.com/",
                    "http_status": 200,
                    "body_ok": True,
                },
            },
        )
        block = d.format_result_block(first)
        again = d.classify("STATUS: SUCCESS\n" + block)
        self.assertTrue(again["pr_opened"])
        self.assertTrue(again["pr_merged"])
        self.assertTrue(again["deploy_ready"])
        self.assertTrue(again["live_works"])

    def test_distribution_status_does_not_call_a_pr_live(self):
        result = f"STATUS: SUCCESS\n\nOpened {PR}\n"
        self.assertEqual(d.distribution_status_from_result(result, PR, "VERDICT: PASS"), "queued")
        listed = "STATUS: SUCCESS\n\nListed at https://www.uneed.best/tool/vouch-hacker-news\n"
        self.assertEqual(
            d.distribution_status_from_result(
                listed, "https://www.uneed.best/tool/vouch-hacker-news", "VERDICT: PASS"
            ),
            "live",
        )

    def test_status_map_merged_is_not_live(self):
        self.assertEqual(dl.normalize_status("merged"), "queued")
        self.assertEqual(dl.normalize_status("live"), "live")

    def test_ticket_folder_success_with_pr_url_is_queued(self):
        root, home, queue = make_env()
        folder = make_task(
            home,
            "T-1260",
            slug="vouch-open-pr",
            result=f"STATUS: SUCCESS\n\nOpened {PR}\n",
        )
        (folder / "VERIFIED.md").write_text("VERDICT: PASS\nMethod: script\nSeconds: 1\n")
        self.assertEqual(dl.ticket_status_from_dir(folder), "queued")

    def test_ticket_folder_listing_url_still_live(self):
        root, home, queue = make_env()
        folder = make_task(
            home,
            "T-9002",
            slug="vouch-uneed-submit",
            result="STATUS: SUCCESS\n\nListed at https://www.uneed.best/tool/vouch-hacker-news\n",
        )
        (folder / "VERIFIED.md").write_text("VERDICT: PASS\nMethod: script\nSeconds: 1\n")
        self.assertEqual(dl.ticket_status_from_dir(folder), "live")

    def test_batch_report_columns_separate_states(self):
        root, home, queue = make_env()
        folder = make_task(
            home,
            "T-1260",
            slug="vouch-open-pr",
            result=f"STATUS: SUCCESS\n\nOpened {PR}\nVercel deployment succeeded.\n",
        )
        (folder / "VERIFIED.md").write_text("VERDICT: PASS\n")
        # batch_report looks under Path.home() / T-N-* and superseded. Point HOME at our fixture home.
        import os
        old = os.environ.get("HOME")
        try:
            # batch_report.HOME is already bound; call report after patching.
            br.HOME = home
            br.SUPERSEDED = home / "agent-queue" / "superseded"
            br.SUPERSEDED.mkdir(parents=True, exist_ok=True)
            row = br.report(1260)
        finally:
            if old is not None:
                os.environ["HOME"] = old
        self.assertEqual(row[2], "SUCCESS")
        self.assertEqual(row[4], PR)
        self.assertEqual(row[5], "tests_infra")  # category (five-state)
        self.assertEqual(row[6], PR)  # pr_opened
        self.assertEqual(row[7], "no")  # pr_merged
        self.assertEqual(row[8], "no")  # deploy_ready
        self.assertEqual(row[9], "no")  # live_works (HTTP only)
        self.assertEqual(row[10], "unverified")  # functional
        self.assertIn("deployment", row[12])  # overstated

    def test_morning_proof_lists_four_states_separately(self):
        text = cg.format_morning_proof(
            {
                "generated": "2026-11-21 04:50:05 ET",
                "window_start": "2026-11-20 22:00 ET",
                "window_end": "2026-11-21 04:50 ET",
                "launched": 1,
                "verified": 1,
                "failed_count": 0,
                "parked_count": 0,
                "busy_pct_live_gt_2": 0,
                "busy_pct_at_floor": 0,
                "idle_min_live_le_2": 0,
                "below_floor_min": 0,
                "unsampled_min": 0,
                "low_utilization": False,
                "hung_killed_count": 0,
                "lanes": {},
                "failures": [],
                "idle": [],
                "overnight_logs": [],
                "docs": {},
                "delivery": {
                    "reported": 4,
                    "counts": {"opened": 4, "merged": 2, "deployed": 1, "live": 1},
                    "overstated": [
                        {"pr": "rodneyg/SafeDose#551", "reason": "claimed live; PR still open"}
                    ],
                    "sheet": "https://docs.google.com/spreadsheets/d/example",
                },
            }
        )
        self.assertIn("Delivery outcomes", text)
        self.assertIn("PR opened (with URL): 4", text)
        self.assertIn("PR merged onto default branch: 2", text)
        self.assertIn("Production deployment READY for that commit: 1", text)
        self.assertIn("Production reachable, HTTP only (not proof a feature works): 1", text)
        self.assertIn("claimed live; PR still open", text)
        self.assertIn("Docs", text)

    def test_verify_helper_rejects_success_overclaim(self):
        text = f"STATUS: SUCCESS\nSquash-merged {PR}. Production deployment succeeded. Verified live.\n"
        fails = d.success_claim_failures(text)
        self.assertTrue(fails)
        self.assertTrue(any("merged" in x for x in fails))
        self.assertTrue(any("deployment" in x for x in fails))
        self.assertTrue(any("live" in x for x in fails))

    def test_check_task_evidence_flags_delivery_overclaim(self):
        root, home, queue = make_env()
        folder = make_task(
            home,
            "T-1260",
            slug="vouch-claimed-live",
            result=f"STATUS: SUCCESS\nSquash-merged {PR}. Verified live at {PR}.\n",
        )
        failures = ev.check(folder)
        self.assertTrue(any("SUCCESS-WITHOUT-EVIDENCE" in f for f in failures), failures)


if __name__ == "__main__":
    unittest.main()
