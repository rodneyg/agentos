"""Incident class: Instinct/Dots stall alerts repeated every pass (alert storms to Rodney). Rule: one
iMessage per alert kind, then a 30 minute cooldown; overnight (8 PM to 8 AM) writes the flag only.
Guard: raise_alert sends once per kind inside the cooldown, never overnight. Uses a fake notifier.
"""
import datetime as dt
from _rt import Base, run
import raise_alert


class AlertOnce(Base):
    def test_one_send_then_cooldown_and_quiet_overnight(self):
        calls = self.queue / "calls.txt"
        fake = self.queue / "fake_notify.sh"
        fake.write_text(f"#!/bin/bash\necho \"$@\" >> {calls}\nexit 0\n")
        fake.chmod(0o755)
        noon = dt.datetime(2026, 11, 20, 12, 0, tzinfo=raise_alert.ET)
        for i in range(4):
            raise_alert.raise_alert(self.queue, "STALL", "Instinct idle 30 min with work pending",
                                    imsg_send=fake, now=noon + dt.timedelta(minutes=i))
        sent = calls.read_text().splitlines() if calls.exists() else []
        self.assertEqual(len(sent), 1, "stall alert: exactly one iMessage, then cooldown")
        night = dt.datetime(2026, 11, 20, 23, 0, tzinfo=raise_alert.ET)
        r = raise_alert.raise_alert(self.queue, "DEAD", "Dots dead", imsg_send=fake, now=night)
        self.assertIn(r["imsg"], ("overnight-quiet", "gated"))
        self.assertTrue(r.get("wrote") or r["imsg"] == "gated")


if __name__ == "__main__":
    run()
