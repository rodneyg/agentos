"""Incident: test_sysintel_1120 and test_headless_guard depended on the wall
clock, so overnight quiet (8 PM to 8 AM ET) made them fail at night and
chrome_pressure.is_heavy was called with a retired signature. Guard: alert
and idle helpers accept a pinned now=, and is_heavy(queue, metrics) is the
current API.
"""
import datetime as dt
import inspect

from _rt import Base, run
import chrome_pressure
import headless_guard as hg
import raise_alert as ra

NOON = dt.datetime(2026, 11, 20, 12, 0, tzinfo=ra.ET)
NIGHT = dt.datetime(2026, 11, 20, 22, 30, tzinfo=ra.ET)


class ClockDeterministicAlerts(Base):
    def test_raise_alert_honors_pinned_now(self):
        mock = self.queue / "mock_imessage.sh"
        mock.write_text("#!/bin/bash\necho SENT\nexit 0\n", encoding="utf-8")
        mock.chmod(0o755)
        day = ra.raise_alert(self.queue, "DEAD", "pinned noon", send_imsg=True, imsg_send=mock, now=NOON)
        self.assertTrue(day.get("wrote"))
        self.assertTrue(str(day.get("imsg")).startswith("rc=0"), day)
        night_q = self.queue / "night"
        night_q.mkdir()
        night = ra.raise_alert(night_q, "DEAD", "pinned night", send_imsg=True, imsg_send=mock, now=NIGHT)
        self.assertTrue(night.get("wrote"))
        self.assertEqual(night.get("imsg"), "overnight-quiet")

    def test_send_idle_imessage_honors_pinned_now(self):
        log = []
        mock = self.queue / "mock_imessage.sh"
        mock.write_text("#!/bin/bash\necho SENT\nexit 0\n", encoding="utf-8")
        mock.chmod(0o755)
        orig = hg.IMSG_SEND
        try:
            hg.IMSG_SEND = mock
            day = hg.send_idle_imessage(self.queue, 0, 16, 12, lambda *a: log.append(a), now=NOON)
            self.assertTrue(day)
            night_q = self.queue / "idle-night"
            night_q.mkdir()
            night = hg.send_idle_imessage(night_q, 0, 16, 12, lambda *a: log.append(a), now=NIGHT)
            self.assertFalse(night)
            self.assertTrue(any("overnight-quiet" in str(a) for a in log))
        finally:
            hg.IMSG_SEND = orig

    def test_is_heavy_current_signature_accepts_injected_metrics(self):
        params = list(inspect.signature(chrome_pressure.is_heavy).parameters)
        self.assertEqual(params[:2], ["queue", "metrics"])
        heavy, metrics = chrome_pressure.is_heavy(self.queue, {"heavy": True, "tabs": 51})
        self.assertTrue(heavy)
        self.assertEqual(metrics["tabs"], 51)
        heavy, _metrics = chrome_pressure.is_heavy(self.queue, {"heavy": False, "tabs": 12})
        self.assertFalse(heavy)


if __name__ == "__main__":
    run()
