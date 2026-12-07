"""run_audits.py crashed on every run once audits/state.json was corrupt (JSONDecodeError at load),
so no audit was ever staged again. Now it rebuilds state from AUDIT_LOG.tsv, never re-stages an audit
already staged this period, moves the bad file aside on stage, and writes state.json atomically."""
import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from _rt import AQ  # noqa: F401  (puts the code under test on sys.path)
import run_audits as r

SCHEDULE = """audits:
  - id: github
    system: GitHub
    cadence: weekly
    weekday: 0
    owner: Security
    runner: mini
    checks: [repos, tokens]
    finding: stale token
  - id: threat-watch
    system: Threats
    cadence: daily
    owner: Security
    runner: mini
    checks: [advisories]
    finding: new advisory
"""


class RunAuditsCorruptState(unittest.TestCase):
    def setUp(self):
        self.q = Path(tempfile.mkdtemp(prefix="aq-audits-"))
        (self.q / "config").mkdir()
        (self.q / "ready").mkdir()
        (self.q / "config" / "audit_schedule.yaml").write_text(SCHEDULE)
        self.sp = self.q / "audits" / "state.json"

    def tearDown(self):
        shutil.rmtree(self.q, ignore_errors=True)

    def run_cmd(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = r.main([*args, "--queue", str(self.q)])
        return rc, out.getvalue(), err.getvalue()

    def staged(self, day):
        return sorted(x.name for x in (self.q / "ready").iterdir() if x.name.endswith(day))

    def test_truncated_state_does_not_crash_or_restage(self):
        rc, _, _ = self.run_cmd("stage", "--date", "2026-12-06")  # Sunday: weekly github + daily threat-watch
        self.assertEqual(rc, 0)
        self.assertEqual(self.staged("20261206"), ["T-AUDIT-github-20261206", "T-AUDIT-threat-watch-20261206"])
        self.sp.write_text('{"github": "W2026-12-06", "threat-')  # interrupted write

        rc, out, err = self.run_cmd("due", "--date", "2026-12-07")
        self.assertEqual(rc, 0)
        self.assertEqual(out.split(), ["threat-watch"])  # github already staged this week, from the log
        self.assertIn("unreadable", err)
        self.assertTrue(self.sp.exists(), "due is read-only and must not move the file")

        rc, out, err = self.run_cmd("stage", "--date", "2026-12-07")
        self.assertEqual(rc, 0)
        self.assertEqual(self.staged("20261207"), ["T-AUDIT-threat-watch-20261207"])
        self.assertIn("moved bad file", err)
        self.assertEqual(len(list(self.sp.parent.glob("state.json.corrupt-*"))), 1)
        state = json.loads(self.sp.read_text())
        self.assertEqual(state, {"github": "W2026-12-06", "threat-watch": "2026-12-07"})
        self.assertFalse((self.sp.parent / "state.json.tmp").exists())

    def test_non_object_state_is_rebuilt(self):
        self.run_cmd("stage", "--date", "2026-12-06")
        self.sp.write_text("[]")
        rc, out, err = self.run_cmd("due", "--date", "2026-12-06")
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), "")
        self.assertIn("not an object", err)

    def test_missing_log_and_corrupt_state_starts_fresh(self):
        self.sp.parent.mkdir(parents=True)
        self.sp.write_text("\x00\x00")
        rc, out, _ = self.run_cmd("due", "--date", "2026-12-06")
        self.assertEqual(rc, 0)
        self.assertEqual(sorted(out.split()), ["github", "threat-watch"])

    def test_good_state_still_used_and_no_warning(self):
        self.run_cmd("stage", "--date", "2026-12-06")
        rc, out, err = self.run_cmd("due", "--date", "2026-12-06")
        self.assertEqual((rc, out.strip(), err), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
