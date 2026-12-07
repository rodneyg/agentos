"""Incident class: ineligible work launched or counted (HOLD with a restored APPROVED, NOT_BEFORE
waves drained early). Nov 19 8:30 PM ET and Nov 20 3:45 PM ET rules.
Guard: approval_time returns None for HOLD and for a future NOT_BEFORE; a past NOT_BEFORE launches.
"""
import datetime as dt
from _rt import Base, dispatch_harness, make_task, run


class Ineligible(Base):
    def test_hold_and_future_not_before_never_launch(self):
        future = (dt.datetime.now() + dt.timedelta(hours=3)).strftime("%Y-%m-%d %H:%M")
        past = (dt.datetime.now() - dt.timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
        make_task(self.queue / "ready", "T-6301", "held", hold=True)
        make_task(self.queue / "ready", "T-6302", "later", not_before=future)
        make_task(self.queue / "ready", "T-6303", "now", not_before=past)
        make_task(self.queue / "ready", "T-6304", "unapproved", approved=False)
        mod, events, launched, _ = dispatch_harness(self.queue, self.home)
        mod.dispatch()
        self.assertEqual(sorted(l[0] for l in launched), ["T-6303"])


if __name__ == "__main__":
    run()
