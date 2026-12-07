"""Incident: ALERT-DISCOVERY never appeared when discovery came up empty (tools/test_discover.py
failing on the Mini, Nov 20 2026). needs_rodney_guard.gate_alert passes only SYSTEM_ALERT_KINDS;
DISCOVERY and DOCS-STALE were missing, their reasons read like asks, so raise_alert returned
"gated" and wrote no flag. A conflicting-rule interaction: the ask gate swallowed system alarms.
Fix: every alert kind raised by the system is listed in SYSTEM_ALERT_KINDS (checked here by scanning
the code for raise_alert kinds), and an empty discovery writes its flag.
"""
import re
from _rt import Base, TOOLS, AQ, run
import needs_rodney_guard as nrg
import raise_alert


class SystemAlertsNotGated(Base):
    def test_every_raised_kind_is_a_system_kind(self):
        kinds = set()
        for f in list(TOOLS.glob("*.py")) + [AQ / "dispatch_pass.py"]:
            if f.name.startswith("test_"):
                continue
            text = f.read_text(errors="replace")
            kinds |= set(re.findall(r'raise_alert\([^,()]+,\s*"([A-Z][A-Z-]+)"', text))
            kinds |= set(re.findall(r'(?m)^ALERT_KIND\s*=\s*"([A-Z][A-Z-]+)"', text))
        missing = sorted(k for k in kinds if k not in nrg.SYSTEM_ALERT_KINDS)
        self.assertEqual(missing, [], f"alert kinds the ask gate would swallow: {missing}")

    def test_discovery_alert_writes_flag(self):
        r = raise_alert.raise_alert(self.queue, "DISCOVERY",
                                    "Discovery found nothing to auto-queue: no signals from any source",
                                    send_imsg=False)
        self.assertNotEqual(r.get("imsg"), "gated", r)
        self.assertTrue((self.queue / "ALERT-DISCOVERY.flag").exists())


if __name__ == "__main__":
    run()
