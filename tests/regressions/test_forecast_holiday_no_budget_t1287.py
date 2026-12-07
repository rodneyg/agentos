"""t1287u: the readiness forecast counted 149 outreach sends for a Thanksgiving night (outreach closed until
Mon Nov 30 09:00) and capped Codex by the retired daily count. Closed windows forecast 0 sends; Codex supply
is gated only by a real provider error."""
import datetime as dt, unittest
from _rt import Base
import readiness_forecast as rf
import holidays as hol
import codex_quota as cq

class ForecastHoliday(Base):
    def test_outreach_closed_over_thanksgiving_open_monday(self):
        self.assertFalse(rf.outreach_open(dt.datetime(2026, 11, 25, 20, 30, tzinfo=hol.ET), 630))
        self.assertFalse(rf.outreach_open(dt.datetime(2026, 11, 28, 20, 0, tzinfo=hol.ET), 630))
        self.assertTrue(rf.outreach_open(dt.datetime(2026, 11, 29, 23, 0, tzinfo=hol.ET), 630))

    def test_codex_supply_not_capped_by_daily_count(self):
        for i in range(60):
            (self.queue / "ready" / f"T-{i}-work").mkdir(parents=True)
        sup = rf.current_supply(self.queue, now=dt.datetime(2026, 11, 25, 20, 30, tzinfo=hol.ET))
        self.assertEqual(sup["headless"], 60)
        self.assertEqual(sup["outreach"], 0)
        cq.write_flag(self.queue, cq.now_et() + dt.timedelta(minutes=30), "429 Too Many Requests", source="t")
        self.assertEqual(rf.current_supply(self.queue)["headless"], 0)

if __name__ == "__main__": unittest.main()
