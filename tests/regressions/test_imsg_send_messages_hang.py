"""Incident: Instinct looked unresponsive for about 8 hours starting 10:03 PM ET
Nov 20 2026, and imsg_send failed with osascript exit 124 from 4:52 AM until
Messages.app was restarted at 8:05:57 AM. The default 124 explanation
(WatchdogRunner Automation consent) was unverified: log show had no
kTCCServiceAppleEvents lines, and the same launchd path sent successfully
after the restart with no permission click. Root cause of the 124s: Messages
did not answer AppleEvents (reproduced by SIGSTOP + account-id probe -> 124).
A shallow get-name probe is insufficient. Guard: on 124, probe with an
iMessage account-id lookup, restart Messages if the probe fails, retry once,
and never treat 124 as a consent prompt by default. Also, capacity_guardian
must read last inbound times so leftover held tickets are not reported as
"unresponsive" when Instinct has just replied (imsg-last.tsv was missing).
"""
from _rt import Base, run_unit, run


class ImsgSendMessagesHang(Base):
    def test_timeout_restarts_and_retries(self):
        run_unit(self, "test_imsg_send_recover", [
            "ImsgSendRecoverTests.test_timeout_restarts_messages_and_retries_send",
            "ImsgSendRecoverTests.test_consent_prompt_is_not_the_default_124_explanation",
            "ImsgSendRecoverTests.test_successful_first_send_does_not_restart",
        ])

    def test_imsg_age_uses_cache_and_helper(self):
        run_unit(self, "test_capacity_guardian", [
            "ImsgAgeTests.test_missing_cache_is_unknown",
            "ImsgAgeTests.test_cache_epoch_becomes_age",
            "ImsgAgeTests.test_stale_cache_refreshed_from_helper",
        ])


if __name__ == "__main__":
    run()
