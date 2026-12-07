#!/usr/bin/env python3
"""Watchdog must not mark held/sent iMessage handoffs DEAD.

Runs the real watchdog.sh against a temporary WATCHDOG_QUEUE. The live
queue, live TASKS.tsv, and live raise_alert text path are never used.
"""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path


WATCHDOG = Path(__file__).resolve().parents[1] / "watchdog.sh"
HDR = (
    "id\tlinear_issue\towner\ttype\tsuccess_condition\tproof_required\t"
    "next_action\tdeadline\tattempts\tmax_attempts\tapproaches_tried\t"
    "fallback_owner\tverifier\tstatus\tjob_dir\tlast_checked\tdeadline_misses"
)


class HeldHandoffWatchdogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.queue = Path(self.tmp.name)
        (self.queue / "held").mkdir()
        (self.queue / "tools").mkdir()
        (self.queue / "events.log").write_text("")
        (self.queue / "ESCALATIONS.md").write_text("")
        self._write_stub_imsg()
        self._write_stub_alert()

    def _write_stub_imsg(self):
        path = self.queue / "imsg-read.sh"
        path.write_text("#!/bin/zsh\nprint -- \"instinct -1\"\nprint -- \"dots -1\"\nexit 0\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def _write_stub_alert(self):
        path = self.queue / "tools" / "raise_alert.py"
        path.write_text(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "from pathlib import Path\n"
            "log = Path(__file__).resolve().parents[1] / \"alerts.log\"\n"
            "log.parent.mkdir(parents=True, exist_ok=True)\n"
            "with log.open(\"a\", encoding=\"utf-8\") as fh:\n"
            "    fh.write(\" \".join(sys.argv[1:]) + \"\\n\")\n"
        )
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def _held(self, ticket: str, name_suffix: str) -> Path:
        folder = self.queue / "held" / f"{ticket}-{name_suffix}"
        folder.mkdir()
        (folder / "HOLD").write_text("HOLD until Instinct replies.\n")
        (folder / "message.txt").write_text("handoff body\n")
        (folder / "SENT.txt").write_text("SENT to Instinct at 2026-11-20 16:56:18 ET sha=test\n")
        (folder / "LANE").write_text("instinct-handoff\n")
        return folder

    def _aligned(self, ticket: str, owner: str, typ: str, deadline: str, status: str, job_dir: str) -> str:
        return "\t".join(
            [
                ticket,
                "",
                owner,
                typ,
                "success",
                "proof",
                "next",
                deadline,
                "1",
                "2",
                "imessage-handoff",
                "Codex",
                "hourly monitor",
                status,
                job_dir,
                "2026-11-20 17:11:00 ET",
                "0",
            ]
        )

    def _misaligned_submit(self, ticket: str, deadline: str, status: str) -> str:
        # 16 columns: empty linear_issue omitted, so owner is read as "submit".
        return "\t".join(
            [
                ticket,
                "Instinct",
                "submit",
                "success",
                "proof",
                "next",
                deadline,
                "1",
                "2",
                "imessage-handoff",
                "Codex",
                "hourly monitor",
                status,
                "/not-a-real-job-dir",
                "2026-11-20 17:11:00 ET",
                "0",
            ]
        )

    def _run(self) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        env["WATCHDOG_QUEUE"] = str(self.queue)
        return subprocess.run(
            ["/bin/zsh", str(WATCHDOG), "--once"],
            env=env,
            cwd=str(self.queue),
            capture_output=True,
            text=True,
            timeout=60,
        )

    def _events(self) -> str:
        return (self.queue / "events.log").read_text()

    def _alerts(self) -> str:
        path = self.queue / "alerts.log"
        return path.read_text() if path.exists() else ""

    def _status_map(self) -> dict:
        lines = (self.queue / "TASKS.tsv").read_text().splitlines()
        hdr = lines[0].split("\t")
        out = {}
        for line in lines[1:]:
            cols = line.split("\t")
            row = {hdr[i]: (cols[i] if i < len(cols) else "") for i in range(len(hdr))}
            out[row.get("id") or cols[0]] = {"cols": len(cols), "raw": line, **row}
        return out

    def test_held_sent_handoffs_are_not_marked_dead(self):
        held_ok = self._held("T-2033", "fiverr-150-300-publish-instinct")
        self._held("T-1829", "fiverr-forhire-offers-instinct")
        held_deadline = self._held("T-1681", "antigravity-github-oauth-instinct")
        local_dir = self.queue / "ready" / "T-LOCAL-real-dead-job"
        local_dir.mkdir(parents=True)
        (local_dir / "TASK.md").write_text("local job with no process\n")

        rows = [
            HDR,
            self._misaligned_submit("T-1829", "2026-11-21 20:00", "OPEN"),
            self._aligned(
                "T-2033",
                "Instinct",
                "submit",
                "2026-11-21 20:00",
                "OPEN",
                str(held_ok),
            ),
            self._aligned(
                "T-1681",
                "Instinct",
                "submit",
                "2026-11-20 12:00",
                "OPEN",
                str(held_deadline),
            ),
            self._aligned(
                "T-LOCAL",
                "Codex",
                "code",
                "2026-11-21 20:00",
                "OPEN",
                str(local_dir),
            ),
        ]
        (self.queue / "TASKS.tsv").write_text("\n".join(rows) + "\n")

        proc = self._run()
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        events = self._events()
        alerts = self._alerts()
        status = self._status_map()

        for tid in ("T-1829", "T-2033", "T-1681"):
            self.assertNotIn(f"\t{tid}\tDEAD\t", events, events)
            self.assertNotRegex(alerts, rf"\bDEAD\b.*\b{tid}\b")

        self.assertIn("\tT-LOCAL\tDEAD\t", events)
        self.assertIn("DEAD", alerts)
        self.assertIn("T-LOCAL", alerts)
        self.assertEqual(status["T-LOCAL"]["status"], "DEAD")

        self.assertEqual(status["T-2033"]["status"], "OPEN")
        self.assertEqual(status["T-2033"]["owner"], "Instinct")
        self.assertEqual(status["T-2033"]["cols"], 17)
        self.assertEqual(status["T-2033"]["linear_issue"], "")
        # Misaligned row must not be rewritten into a DEAD status field.
        self.assertEqual(status["T-1829"]["cols"], 16)
        self.assertNotIn("DEAD", status["T-1829"]["raw"])

        self.assertIn("\tT-1681\tdeadline\t", events)
        self.assertNotIn("\tT-1681\tDEAD\t", events)

    def test_approved_ready_job_is_not_marked_dead(self):
        # T-2064..T-2068 were marked DEAD at 17:50 ET while still queued in ready/.
        queued = self.queue / "ready" / "T-2068-investor-reply-drafts"
        queued.mkdir(parents=True)
        (queued / "TASK.md").write_text("draft only\n")
        (queued / "APPROVED").write_text(
            "Approved by: Example Owner\nApproved at: 2026-11-20 17:46\nBoard row: T-2068\n"
        )
        rows = [
            HDR,
            self._aligned(
                "T-2068",
                "Codex",
                "draft",
                "2026-11-20 19:30",
                "OPEN",
                str(queued),
            ),
        ]
        (self.queue / "TASKS.tsv").write_text("\n".join(rows) + "\n")
        proc = self._run()
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        events = self._events()
        alerts = self._alerts()
        status = self._status_map()
        self.assertNotIn("\tT-2068\tDEAD\t", events, events)
        self.assertNotRegex(alerts, r"\bDEAD\b.*\bT-2068\b")
        self.assertEqual(status["T-2068"]["status"], "OPEN")

    def test_live_headless_pid_is_not_marked_dead_with_stale_job_dir(self):
        # After launch, the folder moves to $HOME but TASKS.tsv may still point at ready/.
        stale = self.queue / "ready" / "T-2064-safedose-412-dosing-fixture-answers"
        # Leave the stale path missing, as after shutil.move.
        sleep = subprocess.Popen(["/bin/sleep", "60"])
        def _stop():
            sleep.terminate()
            try:
                sleep.wait(timeout=2)
            except Exception:
                sleep.kill()
        self.addCleanup(_stop)
        headless = self.queue / "headless"
        headless.mkdir()
        (headless / "T-2064-safedose-412-dosing-fixture-answers.pid").write_text(str(sleep.pid) + "\n")
        rows = [
            HDR,
            self._aligned(
                "T-2064",
                "Codex",
                "code",
                "2026-11-20 19:00",
                "DEAD",
                str(stale),
            ),
        ]
        (self.queue / "TASKS.tsv").write_text("\n".join(rows) + "\n")
        proc = self._run()
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        events = self._events()
        alerts = self._alerts()
        status = self._status_map()
        self.assertNotIn("\tT-2064\tDEAD\t", events, events)
        self.assertNotRegex(alerts, r"\bDEAD\b.*\bT-2064\b")
        self.assertEqual(status["T-2064"]["status"], "OPEN")



    def _write_imsg_old(self):
        # Readable Messages DB with a stale inbound, so a live Dots row would stall.
        path = self.queue / "imsg-read.sh"
        path.write_text("#!/bin/zsh\nprint -- \"instinct 1\"\nprint -- \"dots 1\"\nexit 0\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def test_cancelled_dots_rows_are_not_stalled(self):
        """Cancelled filler (D-1902 and next_action Cancelled) must leave the stall watch."""
        self._write_imsg_old()
        rows = [
            HDR,
            self._aligned(
                "D-1902",
                "Dots",
                "research",
                "2026-11-16 21:00",
                "CANCELLED",
                "0",
            ),
            self._aligned(
                "T4",
                "Dots",
                "research",
                "2026-11-17 21:00",
                "STALLED",
                "imsg thread",
            ).replace("\tnext\t", "\tCancelled 2026-11-18 13:05 ET: filler work, no outcome\t"),
            self._aligned(
                "SAF-303",
                "Dots",
                "research",
                "2026-11-16 21:00",
                "STALLED",
                "imsg thread",
            ).replace("\tnext\t", "\tCancelled 2026-11-18 13:05 ET: filler work, no outcome\t"),
            self._aligned(
                "LIVE-DOTS",
                "Dots",
                "research",
                "2026-11-21 21:00",
                "OPEN",
                "imsg thread",
            ),
        ]
        (self.queue / "TASKS.tsv").write_text("\n".join(rows) + "\n")
        proc = self._run()
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        events = self._events()
        status = self._status_map()
        self.assertEqual(status["D-1902"]["status"], "CANCELLED")
        self.assertEqual(status["T4"]["status"], "CANCELLED")
        self.assertEqual(status["SAF-303"]["status"], "CANCELLED")
        self.assertNotIn("\tD-1902\tSTALLED\t", events)
        self.assertNotIn("\tT4\tSTALLED\t", events)
        self.assertNotIn("\tSAF-303\tSTALLED\t", events)
        # A still-open Dots row with no recent reply must still stall.
        self.assertEqual(status["LIVE-DOTS"]["status"], "STALLED")
        self.assertIn("\tLIVE-DOTS\tSTALLED\t", events)
        alerts = self._alerts()
        self.assertNotIn("D-1902", alerts)
        self.assertIn("LIVE-DOTS", alerts)


if __name__ == "__main__":
    unittest.main()
