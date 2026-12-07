"""Incident COS-42/43 (Nov 22 2026): an agy probe at 15:45 ET with an expired Antigravity sign-in opened an OAuth
window on Rodney's desktop for 60 s. Fix: state/AGY_AUTH_EXPIRED is a hard stop. The dispatcher treats the Gemini lane
as blocked, and gemini.sh exits before any agy call, even after the quota reset date passes."""
from _rt import AQ, Base, dispatch_harness, run


class AgyAuthExpired(Base):
    def test_dispatcher_treats_gemini_lane_as_blocked(self):
        mod, events, launched, real = dispatch_harness(self.queue, self.home)
        (self.queue / "state").mkdir(exist_ok=True)
        blocked, why = mod.gemini_quota_blocked()
        if not (self.queue / "state" / "AGY_AUTH_EXPIRED").exists():
            (self.queue / "state" / "AGY_AUTH_EXPIRED").write_text("x")
            blocked, why = mod.gemini_quota_blocked()
        self.assertTrue(blocked)
        self.assertIn("AGY_AUTH_EXPIRED", why)

    def test_wrapper_checks_marker_before_any_agy_call(self):
        src = (AQ / "gemini.sh").read_text()
        guard = src.index('state/AGY_AUTH_EXPIRED" ]')
        first_call = src.index('"$AGY" -p')
        self.assertLess(guard, first_call)
        self.assertIn("exit 6", src[guard:guard + 400])


if __name__ == "__main__":
    run()
