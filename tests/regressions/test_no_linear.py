"""Incident: contradictory rule. Rodney said do not use Linear (Nov 20 9:17 PM ET), but discovery
still queried Linear, speed.py wrote Linear, and the watchdog said "Linear remains source of truth".
Fix at the source: discover.fetch_linear and speed.linear_apply are disabled; watchdog text fixed.
"""
from _rt import Base, AQ, run
import discover


class NoLinear(Base):
    def test_discover_does_not_call_linear(self):
        rows, note = discover.fetch_linear()
        self.assertEqual(rows, [])
        self.assertIn("disabled", note)

    def test_speed_linear_apply_disabled(self):
        text = (AQ / "speed.py").read_text()
        self.assertIn("linear-disabled", text)

    def test_watchdog_no_linear_source_of_truth(self):
        self.assertNotIn("Linear remains source of truth", (AQ / "watchdog.sh").read_text())


if __name__ == "__main__":
    run()
