# Apply note: live econ_refresh.py is behind main (ECON-DATA alert, Dec 2 2026)

Alert: `failed_sync:jobs 1 failed sync(s): own tab not found` and `wrong_stage:jobs 1 interview flag(s) with no inbound evidence: Company-24`.

## Cause
Both fixes are already merged in agent-os main (PR #64 CDP retry, and the Company-24 skip-code fix via `funnels.interview_blob`
plus `stage_audit`). The live copies in `~/agent-queue/tools` (`econ_refresh.py` dated Dec 1 13:23, `funnels.py`) do not have them.
So the live generator still reads `SKIP-PAY/DEGREE/ONSITE` as an onsite interview and does not retry a one-off browser attach failure.

## Evidence
Run against a scratch copy of the live tools, `test_econ_alert_false_positives_1130.py`: before 1 failure and 2 errors, after 7 of 7 pass.
All `test_econ_*.py` in the scratch copy after the patch: 30 of 31 pass. The one failure is `test_active_opportunities_blocked_from_outreach`,
a fixture mismatch with other live modules, not touched by this patch.

## Apply (Mini, from ~/agent-queue)
    cp tools/econ_refresh.py tools/econ_refresh.py.bak-20261202-sync
    cp tools/funnels.py tools/funnels.py.bak-20261202-sync
    patch -p1 --dry-run < econ-refresh-live-sync-20261202.patch && patch -p1 < econ-refresh-live-sync-20261202.patch
    python3 -m unittest discover -s tests/regressions -p "test_econ_alert_false_positives_1130.py"

The patch keeps the live Vouch admin URL. Do not copy `tools/funnels.py` from main wholesale: the export sanitizer rewrote that URL
to `vouch.exampleowner.com`. Also copy `tests/regressions/test_econ_alert_false_positives_1130.py` from main.
No money, send, legal or signature step is involved.
