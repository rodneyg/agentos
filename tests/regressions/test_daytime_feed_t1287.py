"""t1287u: daytime Claude had no economic supply because feed stopped at 06:00. Refill a live daytime window
before 120 minutes of executable economic supply drains; ended/stale windows do not trigger daytime work."""
import datetime as dt
import os
import unittest
from _rt import Base
import claude_feed as cf
import headless_guard as hg

class DaytimeFeed(Base):
    def window(self, now, stop="2026-11-25 11:00:00"):
        w = self.queue / "projects" / "claude-onboarding" / "window-20261125-0850"
        w.mkdir(parents=True)
        (w / "START.txt").write_text("stop_launch_planned=" + stop + " ET\n")
        (w / "supervisor.log").write_text("waiting for work\n")
        os.utime(w / "supervisor.log", (now.timestamp(), now.timestamp()))
        return w

    def test_daytime_window_opens_but_expired_or_stale_does_not(self):
        now = dt.datetime(2026,11,25,10,0,tzinfo=cf.ET)
        w = self.window(now)
        self.assertTrue(cf.feed_open(self.queue,now))
        self.assertFalse(cf.feed_open(self.queue,now+dt.timedelta(hours=2)))
        self.assertFalse(cf.feed_open(self.queue,now+dt.timedelta(minutes=16)))
        self.assertTrue(cf.feed_open(self.queue,now.replace(hour=22)))

    def test_early_refill_not_only_when_empty_and_idempotent(self):
        now = dt.datetime(2026,11,25,10,0,tzinfo=cf.ET)
        self.window(now)
        orig = cf.ready_minutes
        calls = []
        stage = cf._stage
        cf.ready_minutes = lambda q: (90, [self.queue / "economic-job"])
        cf._stage = lambda q, specs, need, *a: calls.append((need,specs)) or []
        try:
            r=cf.check(self.queue,now=now,home=self.home)
            self.assertEqual(r["action"],"nothing-staged")
            self.assertEqual(calls[0][0],150)
            self.assertTrue(all(s.get("model") == "claude" for s in calls[0][1]))
            cf.ready_minutes = lambda q: (240, [])
            self.assertEqual(cf.check(self.queue,now=now,home=self.home)["action"],"stocked")
            self.assertEqual(len(calls),1)
        finally:
            cf.ready_minutes=orig;cf._stage=stage

    def test_guard_ticks_every_ten_minutes_in_daytime_window(self):
        now=dt.datetime(2026,11,25,10,0,tzinfo=cf.ET)
        self.window(now)
        calls=[]
        pop=lambda *a, **kw:calls.append(a)
        self.assertTrue(hg.claude_feed_tick(self.queue,now=now.timestamp(),popen=pop))
        (self.queue/"state"/"claude-feed.running").unlink()
        self.assertFalse(hg.claude_feed_tick(self.queue,now=(now+dt.timedelta(minutes=9)).timestamp(),popen=pop))
        self.assertTrue(hg.claude_feed_tick(self.queue,now=(now+dt.timedelta(minutes=11)).timestamp(),popen=pop))
        self.assertEqual(len(calls),2)

if __name__ == "__main__":unittest.main()
