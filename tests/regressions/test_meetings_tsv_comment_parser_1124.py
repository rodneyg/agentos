"""Nov 24, 2026: MEETINGS.tsv starts with '#' comment lines (and may include indented comments,
blank lines, and the header row). Ensure both meeting_slots.calendar_busy and
tools/meeting_guard.sh skip comments/blank/header lines cleanly and fire pause windows for
Wed Nov 25 meetings including overlapping windows."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

QUEUE = Path(os.environ.get("AQ_ROOT", str(Path(__file__).resolve().parents[2])))
sys.path.insert(0, str(QUEUE / "tools"))
import meeting_slots as ms  # noqa: E402

SAMPLE = (
    "# Meeting windows for meeting_guard.sh.\n"
    "  # Indented comment with\ttabs\tignored\n"
    "\n"
    "start_iso\tend_iso\ttitle\n"
    "2026-11-25T12:00:00-05:00\t2026-11-25T12:20:00-05:00\tPerson-11 recruiter intro call\n"
    "2026-11-25T12:30:00-05:00\t2026-11-25T12:45:00-05:00\tCompany-18 AI call (Person-67, moved from noon)\n"
    "2026-11-25T14:30:00-05:00\t2026-11-25T14:45:00-05:00\tCompany-05 Senior Backend Engineer call (Person-05)\n"
    "2026-11-25T16:00:00-05:00\t2026-11-25T16:20:00-05:00\tRob Kaufman intro call (Quantum Talent)\n"
    "2026-11-25T19:00:00-05:00\t2026-11-25T20:15:00-05:00\tBeat The Odds podcast recording\n"
)


class MeetingsTsvCommentParserTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.q = Path(self.tmp.name)
        (self.q / "MEETINGS.tsv").write_text(SAMPLE, encoding="utf-8")

    def test_meeting_slots_skips_comments_and_parses_all_rows(self):
        busy, _ = ms.calendar_busy(self.q)
        self.assertEqual(len(busy), 5)
        starts = [b[0].isoformat(timespec="minutes") for b in busy]
        self.assertIn("2026-11-25T12:00-05:00", starts)
        self.assertIn("2026-11-25T12:30-05:00", starts)

    def test_meeting_guard_dry_run_skips_comments_and_handles_overlap(self):
        guard = QUEUE / "tools" / "meeting_guard.sh"
        # Overlap time 12:22 PM ET falls in both Brian (11:50-12:25) and Company-18 (12:20-12:50); must pick Company-18 (later end)
        p = subprocess.run(
            ["/bin/bash", str(guard), "--dry-run", "--queue", str(self.q),
             "--meetings", str(self.q / "MEETINGS.tsv"), "--now", "2026-11-25T12:22:00-05:00"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stderr.strip(), "", f"unexpected stderr: {p.stderr}")
        self.assertIn("Company-18 AI call", p.stdout)

        # Outside any window (12:51 PM ET) must not trigger pause and emit no parse warnings
        p2 = subprocess.run(
            ["/bin/bash", str(guard), "--dry-run", "--queue", str(self.q),
             "--meetings", str(self.q / "MEETINGS.tsv"), "--now", "2026-11-25T12:51:00-05:00"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(p2.returncode, 0, p2.stderr)
        self.assertEqual(p2.stderr.strip(), "", f"unexpected stderr: {p2.stderr}")
        self.assertEqual(p2.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
