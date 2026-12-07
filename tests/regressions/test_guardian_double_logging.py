"""Incident: guardian events written twice plus blank-event rows (Nov 20 2026: 154 capacity-retried
lines for 77 retries at 7:53 PM; 82 rows whose event column held a whole summary line).
Root cause: capacity_guardian.py appended each event to events.log AND echoed it to stdout, and
watchdog.sh run_guardian re-logged every stdout line (including the untabbed summary).
Fix: watchdog sets AQ_GUARDIAN_NO_ECHO=1 and relays only lines with an id and an event; the guardian
then appends once. (The relay itself stays, so COS-23's test_launchd_modes stub still works.)
"""
import os
import re
import subprocess
from _rt import Base, AQ, TOOLS, _REAL_POPEN, run


class GuardianLogsOnce(Base):
    def test_watchdog_relay_filters_and_disables_echo(self):
        text = (AQ / "watchdog.sh").read_text()
        m = re.search(r"run_guardian\(\) \{(.*?)\n\}", text, re.S)
        self.assertIsNotNone(m, "run_guardian function missing")
        body = m.group(1)
        self.assertIn("AQ_GUARDIAN_NO_ECHO=1", body)
        self.assertIn('-n "$cg_event"', body, "blank-event lines must not be relayed")

    def test_guardian_logs_each_event_once(self):
        env = dict(os.environ, AQ_GUARDIAN_NO_ECHO="1", HOME=str(self.home))
        helper = self.root / "run_cg.py"
        helper.write_text(
            "import sys\n"
            f"sys.path.insert(0, {str(TOOLS)!r})\n"
            "import capacity_guardian as cg\n"
            "def fake(q, log, d, now=None, force=False):\n"
            "    log('watchdog', 'capacity-test-event', 'once')\n"
            "    return {'action': 'ok'}\n"
            "cg.maybe_morning_proof = fake\n"
            f"sys.argv = ['capacity_guardian.py', '--queue', {str(self.queue)!r}, '--morning-proof']\n"
            "sys.exit(cg.main())\n")
        p = _REAL_POPEN(["/usr/bin/python3", str(helper)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
        out, _ = p.communicate(timeout=60)
        out = out.decode()
        self.assertNotIn("capacity-test-event", out, "event echoed to stdout would be relayed a second time")
        ev = (self.queue / "events.log").read_text()
        self.assertEqual(ev.count("capacity-test-event"), 1, ev)


if __name__ == "__main__":
    run()
