"""Incident: dispatch_pass.py crashed on every pass (UnboundLocalError typo, 4:50 PM ET Nov 20 2026).
watchdog logged one dispatch-error per minute and nothing else, and because the pass exits 0,
launchd's KeepAlive could not help. Dispatch and most discovery (headless_guard runs inside the
dispatcher) both stopped: the dispatcher is the real single point of failure.
Fix: watchdog.sh counts a failure streak; from the 2nd consecutive failure it runs dispatch_pass.py
from the known-good snapshot (live files untouched); the 3rd raises ALERT-DISPATCH-CRASH once;
recovery logs dispatch-recovered and clears the streak.
This test runs the real watchdog.sh functions under zsh against a temp queue.
"""
import re
import shutil
import subprocess
import tarfile
import unittest
from _rt import Base, AQ, TOOLS, _REAL_POPEN, run

ZSH = shutil.which("zsh") or ("/bin/zsh" if __import__("os").path.exists("/bin/zsh") else None)


@unittest.skipUnless(ZSH, "zsh not installed (runs on the Mini)")
class DispatchCrashFallback(Base):
    def _script(self):
        text = (AQ / "watchdog.sh").read_text()
        m = re.search(r'(DISPATCH_FAIL_MARK=.*?\nrun_dispatch\(\) \{.*?\n\})\n', text, re.S)
        self.assertIsNotNone(m, "watchdog.sh has no dispatch failure streak / known-good fallback")
        body = m.group(1)
        s = self.root / "wd_dispatch.zsh"
        s.write_text(
            "#!/bin/zsh\nQUEUE=\"$1\"\n"
            "log_event() { print -r -- \"$1\t$2\t$3\" >> \"$QUEUE/events.log\" }\n"
            + body + "\nrun_dispatch\n")
        return s

    def _pass(self, script):
        p = _REAL_POPEN([ZSH, str(script), str(self.queue)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out, _ = p.communicate(timeout=60)
        return out.decode()

    def _events(self):
        f = self.queue / "events.log"
        return f.read_text() if f.exists() else ""

    def test_streak_fallback_alert_recovery(self):
        script = self._script()
        (self.queue / "tools").mkdir(exist_ok=True)
        shutil.copy(TOOLS / "raise_alert.py", self.queue / "tools" / "raise_alert.py")
        (self.queue / "dispatch_pass.py").write_text("raise RuntimeError('typo')\n")
        kg_src = self.root / "kgsrc"
        kg_src.mkdir()
        (kg_src / "dispatch_pass.py").write_text("print('watchdog\\tkg-ran\\tknown-good pass')\n")
        kg = self.queue / "known-good"
        kg.mkdir()
        with tarfile.open(kg / "snap1.tgz", "w:gz") as tf:
            tf.add(kg_src / "dispatch_pass.py", arcname="dispatch_pass.py")
        (kg / "LATEST").write_text("snap1.tgz\n")

        self._pass(script)
        ev = self._events()
        self.assertIn("dispatch-error", ev)
        self.assertNotIn("kg-ran", ev, "one failure alone does not switch to known-good")
        self._pass(script)
        ev = self._events()
        self.assertIn("dispatch-fallback-known-good", ev)
        self.assertIn("kg-ran", ev)
        self._pass(script)
        self.assertTrue((self.queue / "ALERT-DISPATCH-CRASH.txt").exists(), "3rd failure raises ALERT-DISPATCH-CRASH")
        self.assertEqual((self.queue / "dispatch_pass.py").read_text(), "raise RuntimeError('typo')\n",
                         "live file is never overwritten by the fallback")
        (self.queue / "dispatch_pass.py").write_text("print('watchdog\\tlive-ok\\tfixed')\n")
        self._pass(script)
        ev = self._events()
        self.assertIn("dispatch-recovered", ev)
        self.assertFalse((self.queue / "dispatch" / "dispatch-fail-streak").exists())
        self.assertFalse((self.queue / "ALERT-DISPATCH-CRASH.flag").exists(), "recovery clears the alert flag")


if __name__ == "__main__":
    run()
