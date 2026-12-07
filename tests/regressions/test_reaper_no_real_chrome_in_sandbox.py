"""Incident (Nov 22 2026): test_desktop_yield timed out at 90s. After each screen-lane job,
run_with_timeout calls chrome_reaper.run, whose inventory AppleScripted Rodney's real Google Chrome
(osascript, 60s timeout) because the sandbox let personal_chrome_osascript_allowed() return True.
The sandbox must never script the real Chrome, and the osascript call must be bounded well below 60s."""
import os
from _rt import Base, AQ, run
import chrome_reaper


class ReaperSandbox(Base):
    def test_sandbox_never_scripts_real_chrome(self):
        os.environ["AQ_TEST_NO_IMSG"] = "1"
        self.assertFalse(chrome_reaper.personal_chrome_osascript_allowed())

    def test_opt_out_env(self):
        old = os.environ.pop("AQ_TEST_NO_IMSG", None)
        try:
            os.environ["CHROME_REAPER_NO_OSASCRIPT"] = "1"
            self.assertFalse(chrome_reaper.personal_chrome_osascript_allowed())
        finally:
            os.environ.pop("CHROME_REAPER_NO_OSASCRIPT", None)
            if old is not None:
                os.environ["AQ_TEST_NO_IMSG"] = old

    def test_osascript_timeout_bounded(self):
        text = (AQ / "tools" / "chrome_reaper.py").read_text()
        self.assertNotIn("timeout=60,", text)
        self.assertIn("timeout=15,", text)


if __name__ == "__main__":
    run()
