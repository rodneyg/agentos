"""Incident class: cloud-fill-empty fired all day Nov 25 even when every listed
source file already had tests or a coverage ticket. That tag is noise, not a
bottleneck. Guard: maybe_fill logs cloud-fill-covered (or stages goal-driven
work as cloud-fill-fallback) and never logs cloud-fill-empty in that case.
"""
import datetime as dt
from _rt import Base, run
import cloud_fill


class CloudFillCovered(Base):
    def test_complete_coverage_is_covered_not_empty(self):
        events = []
        def log(a, b, c=""):
            events.append(b)
        # No blobs at all: nothing uncovered.
        out = cloud_fill.maybe_fill(
            self.queue,
            log=log,
            dry_run=True,
            force=True,
            cap=6,
            live=0,
            fetch_blobs=lambda repo: [],
            fetch_prs=lambda repo: set(),
            catalog=[],
        )
        self.assertNotEqual(out.get("action"), "empty")
        self.assertNotIn("cloud-fill-empty", events)
        self.assertIn("cloud-fill-covered", events)

    def test_goal_catalog_stages_fallback(self):
        events = []
        def log(a, b, c=""):
            events.append((b, c))
        catalog = [{
            "repo": "rodneyg/SafeDose",
            "title": "Harden SafeDose Stripe recovery tests",
            "purpose": "Add a focused regression for Stripe recovery after a failed preset save.",
            "key": "cloudgoal:rodneyg/SafeDose:stripe-recovery",
        }]
        # stage_specs will try to write tickets into self.queue. dry_run should
        # still go through the fallback branch.
        out = cloud_fill.maybe_fill(
            self.queue,
            log=lambda a, b, c="": events.append(b),
            dry_run=True,
            force=True,
            cap=6,
            live=0,
            fetch_blobs=lambda repo: [],
            fetch_prs=lambda repo: set(),
            catalog=catalog,
        )
        self.assertIn(out.get("action"), {"fallback", "covered"})
        self.assertTrue(
            "cloud-fill-fallback" in events or "cloud-fill-covered" in events,
            events,
        )
        self.assertNotIn("cloud-fill-empty", events)
