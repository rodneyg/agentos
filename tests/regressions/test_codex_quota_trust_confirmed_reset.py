"""Incident COS-42 (Nov 22 2026): Codex said "try again Nov 28 09:05" on every hit from 12:42 ET, yet the
breaker re-armed a probe every 30 minutes (13:14, 13:46, 14:18, 14:51, 15:27 ET) and each probe burned a
task into the known limit. Fix: a stated reset seen on two hits is trusted; the pause runs to that time.
A single (possibly misleading, Nov 20) stated date still caps at MAX_PAUSE_MIN.
"""
import datetime as dt
import os
import time
from _rt import Base, run


LIMIT = "ERROR: You\u2019ve hit your usage limit. Visit https://chatgpt.com/codex/settings/usage to purchase more credits or try again at Nov 28th, 2026 9:05 AM.\n"


class TrustConfirmedReset(Base):
    def _hit(self, cq, name, now):
        d = self.home / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "codex.log").write_text(LIMIT)
        os.utime(d / "codex.log", (now.timestamp(), now.timestamp()))
        return cq.record_from_dir(self.queue, d, now=now)

    def test_second_hit_with_same_date_pauses_until_stated(self):
        import codex_quota as cq
        if not cq.hits_limit(LIMIT) or cq.parse_reset(LIMIT) is None:
            self.skipTest("limit fixture not recognised by this codex_quota build")
        t0 = cq.now_et(dt.datetime(2026, 11, 22, 12, 42))
        hit, until = self._hit(cq, "T-1", t0)
        self.assertTrue(hit)
        self.assertLessEqual((until - t0).total_seconds(), cq.MAX_PAUSE_MIN * 60 + 1, "one stated date is not trusted")
        t1 = t0 + dt.timedelta(minutes=32)
        hit, until = self._hit(cq, "T-2", t1)
        self.assertTrue(hit)
        self.assertEqual(until.strftime("%Y-%m-%d %H:%M"), "2026-11-28 09:05")
        allowed, why = cq.launch_allowance(self.queue, now=t1 + dt.timedelta(hours=3))
        self.assertEqual(allowed, 0, why)  # no probe for days into the same limit
        stated, confirms = cq.stated_info(self.queue)
        self.assertEqual(confirms, 2)

    def test_old_flag_reason_counts_as_first_confirmation(self):
        import codex_quota as cq
        t0 = cq.now_et(dt.datetime(2026, 11, 22, 15, 27))
        cq.write_flag(self.queue, t0 - dt.timedelta(minutes=1),
                      "Codex usage limit reached; Codex says try again 2026-11-28 09:05 ET", now=t0)
        hit, until = self._hit(cq, "T-3", t0)
        self.assertEqual(until.strftime("%Y-%m-%d %H:%M"), "2026-11-28 09:05")


if __name__ == "__main__":
    run()
