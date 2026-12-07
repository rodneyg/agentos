"""Incident: automated browsing stole focus from Rodney's interactive desktop (t1107u).

The shared desktop_guard must queue GUI work while he is active, leave headless
and browser-parallel work free to run, and fail the suite if a new unguarded
osascript/cliclick/pbcopy/activate/open -a path appears.
"""
import os
from _rt import AQ, Base, dispatch_harness, make_task, run

import desktop_guard as dg


class DesktopGuardEnforced(Base):
    def test_active_user_blocks_screen_not_headless_or_bp(self):
        make_task(self.queue / "ready", "T-7101", "screen-job", lane="screen")
        make_task(self.queue / "ready", "T-7102", "code-job", lane="headless")
        make_task(self.queue / "ready", "T-7103", "public-page", lane="browser-parallel")
        os.environ["DESKTOP_GUARD_FORCE"] = "active"
        try:
            mod, events, launched, _ = dispatch_harness(self.queue, self.home)
            mod.dispatch()
        finally:
            os.environ.pop("DESKTOP_GUARD_FORCE", None)
        runners = [item[2] for item in launched]
        self.assertNotIn("screen.sh", runners, f"screen launched while user was active: {launched}")
        self.assertIn("headless.sh", runners)
        self.assertIn("browser-parallel.sh", runners)
        waiting = [ev for ev in events if ev[1] == "dispatch-waiting" and "desktop busy" in ev[2]]
        self.assertTrue(waiting, f"expected desktop-busy wait event, got {events}")

    def test_idle_user_still_launches_screen(self):
        make_task(self.queue / "ready", "T-7104", "screen-job", lane="screen")
        os.environ["DESKTOP_GUARD_FORCE"] = "idle"
        try:
            mod, events, launched, _ = dispatch_harness(self.queue, self.home)
            mod.dispatch()
        finally:
            os.environ.pop("DESKTOP_GUARD_FORCE", None)
        self.assertEqual([item[2] for item in launched if item[2] == "screen.sh"], ["screen.sh"])

    def test_lint_clean_on_live_tree_or_explains(self):
        findings = dg.lint_unguarded(AQ)
        self.assertEqual(findings, [], f"unguarded GUI primitives: {findings}")


if __name__ == "__main__":
    run()
