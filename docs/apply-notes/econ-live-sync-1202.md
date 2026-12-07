# Apply note: sync live ~/agent-queue econ tools to main (ALERT ECON-DATA, Dec 2 2026)

Alert: failed_sync jobs (connectOverCDP Timeout 30000ms) and wrong_stage Company-24 (interview flag, no inbound evidence).

Cause: both fixes are merged on main (#77 skip codes with ONSITE are not interview flags, #73/#74 empty Gmail day and CDP retry), but the live copies of tools/funnels.py and tools/econ_refresh.py were never replaced, so the live audit still flags Company-24 and has no CDP retry.

Apply (from ~/agent-queue): patch -p0 < docs/apply-notes/econ-live-sync-1202.patch
The patch keeps the live Vouch domain string; it changes logic only.

Checked: patch dry-run applies to a copy of live files; regression tests test_econ_alert_false_positives_1130, test_econ_interview_updates_category_1201, test_econ_refresh_integrity pass (33 tests) on main.
