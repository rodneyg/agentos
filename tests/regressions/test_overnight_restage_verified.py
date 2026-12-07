"""Incident: Nov 20 2026 8:50 PM ET, a second overnight top-up re-staged 52 tasks the 6:19 PM top-up had
already verified (same slug, new ID). 9:31 PM: a finished pipeline-ahead hunt was recycled from TASKS.tsv.
Guard: gather_candidates skips slugs made in the last 36 h and recycled pipeline-ahead hunts.
"""
import datetime as dt
from _rt import Base, make_task, run
import overnight_topup as ot


class RestageVerified(Base):
    def test_recent_slug_and_recycled_hunt_skipped(self):
        make_task(self.queue / "completed", "T-6901", "vouch-test-gap-map")
        when = dt.datetime.now(ot.ET) if hasattr(ot, "ET") else dt.datetime.now().astimezone()
        extra = [
            {"slug": "vouch-test-gap-map", "title": "Vouch test gap map", "lane": "headless", "keys": []},
            {"slug": "pipeline-ahead-jobs-hunt", "title": "hunt", "lane": "headless", "keys": [], "source": "tasks-tsv"},
            {"slug": "fresh-idea-1120", "title": "Fresh idea", "lane": "headless", "keys": []},
        ]
        ordered, blocked, notes = ot.gather_candidates(self.queue, self.home, when,
                                                       discover_fn=lambda *a, **k: [], extra=extra)
        slugs = [s.get("slug") for s in ordered]
        self.assertNotIn("vouch-test-gap-map", slugs)
        self.assertNotIn("pipeline-ahead-jobs-hunt", slugs)
        self.assertIn("fresh-idea-1120", slugs)


if __name__ == "__main__":
    run()
