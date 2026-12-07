"""Nov 24 2026: the accessibility template had 10 human replies on 250 threads and 0 paid, flagged LOW, yet the stager
kept staging full 20-send batches against the full daily cap. A ZERO flag now pauses the template, LOW halves the daily
cap and caps batches at 8; stale flags (>36 h) are ignored."""
import datetime as dt
import json
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import Base  # noqa: E402


class StagerYieldRouting(Base):
    def setUp(self):
        super().setUp()
        for m in ("outreach_stager", "outreach_cap"):
            sys.modules.pop(m, None)
        import outreach_stager
        self.st = outreach_stager
        (self.queue / "state").mkdir(exist_ok=True)
        (self.queue / "state" / "outreach-cap.json").write_text(json.dumps({"cap": 10}))
        self.when = dt.datetime.now(outreach_stager.ET) if hasattr(outreach_stager, "ET") else dt.datetime.now()
        day = self.st.now_et(self.when).strftime("%Y-%m-%d")
        rows = ["sent_at_et\tto_norm\tsubject_norm\tbody_hash\tto\tsubject\tgmail_message_id\tthread_id\tsource\ttask\tstatus"]
        rows += [f"{day} 09:0{i}\ta{i}@x.com\ttext contrast\t\ta{i}@x.com\tText contrast\tm{i}\tt{i}\tgmail-sent\tT-1\tsent" for i in range(5)]
        (self.queue / "sent-ledger.tsv").write_text("\n".join(rows) + "\n")

    def flags(self, state, age=0):
        (self.queue / "state" / "yield-flags.json").write_text(json.dumps(
            {"updated": time.time() - age, "flags": [{"kind": "outreach", "source": "a11y-audit", "state": state}]}))

    def stage(self):
        return self.st.stage(self.queue, self.home, when=self.when, dry_run=True)

    def test_zero_pauses_template(self):
        self.flags("ZERO")
        r = self.stage()
        self.assertIn("flagged ZERO", r["reason"])
        self.assertEqual(r["staged"], [])

    def test_low_halves_daily_cap(self):
        self.flags("LOW")
        r = self.stage()
        self.assertEqual(r["yield_state"], "LOW")
        self.assertIn("halved to 5", r["reason"])

    def test_no_or_stale_flag_keeps_full_cap(self):
        for age in (None, 40 * 3600):
            if age is not None:
                self.flags("LOW", age=age)
            r = self.stage()
            self.assertNotIn("daily cap used", r["reason"], r)
            self.assertEqual(r["yield_state"], "ok")


if __name__ == "__main__":
    unittest.main(verbosity=1)
