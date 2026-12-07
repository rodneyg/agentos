#!/usr/bin/env python3
"""Dec 4 2026: a handoff whose conversation was live-resolved after creation is not 'stalled' (Ingrid Green, Person-26)."""
from __future__ import annotations

import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stage_linkedin_instinct_replies as s  # noqa: E402

ET = ZoneInfo("America/Detroit")
KEY = "linkedin:https://www.linkedin.com/messaging/thread/2-ABC/"


def mk(q: Path, created="2026-12-02 08:10:18 ET"):
    f = q / "held" / "T-1-linkedin-reply-and-book-x-instinct"
    f.mkdir(parents=True)
    (f / "CREATED").write_text(created)
    (f / "CONVERSATION_KEY").write_text(KEY)


def res(q: Path, verdict, when):
    (q / "state").mkdir(exist_ok=True)
    (q / "state" / "linkedin-resolutions.tsv").write_text(
        "resolved_at_et\tconversation_key\tperson\tverdict\tevidence\ttask_id\n%s\t%s\tX\t%s\tlive\tT-1\n" % (when, KEY, verdict))


class Stalled(unittest.TestCase):
    NOW = dt.datetime(2026, 12, 4, 21, 0, tzinfo=ET)

    def test_unresolved_is_stalled(self):
        with tempfile.TemporaryDirectory() as d:
            q = Path(d); mk(q)
            self.assertEqual(len(s.stalled_handoffs(q, now=self.NOW)), 1)

    def test_resolved_after_creation_is_not_stalled(self):
        for v in ("replied-verified", "no-reply-needed"):
            with tempfile.TemporaryDirectory() as d:
                q = Path(d); mk(q); res(q, v, "2026-12-02 11:31 ET")
                self.assertEqual(s.stalled_handoffs(q, now=self.NOW), [], v)

    def test_resolution_older_than_task_does_not_hide_it(self):
        with tempfile.TemporaryDirectory() as d:
            q = Path(d); mk(q, "2026-12-04 13:53:49 ET"); res(q, "no-reply-needed", "2026-12-02 11:31 ET")
            self.assertEqual(len(s.stalled_handoffs(q, now=self.NOW)), 1)


if __name__ == "__main__":
    unittest.main()
