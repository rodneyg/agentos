# Apply note: live econ_refresh.py is still behind main (ECON-DATA alert, Dec 2 2026 3:42 PM ET)

Alert: `wrong_stage:jobs 1 interview flag(s) with no inbound evidence: Company-24; missing_receipt:sent-ledger 40 ledger send(s) have no Gmail Sent record`.

## Cause
Both fixes are already merged in main (PR #71 Company-24 skip code and CDP retry, PR #73 empty Gmail day). The live files in `~/agent-queue/tools` were never replaced, so the alert repeats.
- Company-24: status `SKIP-PAY/DEGREE/ONSITE`, stage `Not submitted`. The live pattern reads ONSITE as an interview.
- 40 missing receipts: all dated Nov 30. The live cache holds `2026-11-30 sent` as complete with total None and 0 rows (a page that had not rendered). The 40 ledger sends from that day therefore look unsent. Main treats a read with no rows and no total of 0 as failed and refetches it.

## Evidence (read-only, live inputs copied to a scratch dir)
- Live tools: audit shows both problems (1 Company-24 flag, 40 missing).
- Main tools on the same inputs: Company-24 problem gone; `gmail_read_complete` is False for the Nov 30 sent entry, so the next refresh refetches it. The 40 clear once that refetch returns the real rows.
- `test_econ_alert_false_positives_1130` and `test_econ_refresh_integrity`: 31 of 31 pass.
- Patch applies cleanly to a copy of the live files and gives files identical to main.

## Apply (Mini, from ~/agent-queue)
    cp tools/econ_refresh.py tools/econ_refresh.py.bak-20261202-sync
    cp tools/econ_fetch_google.mjs tools/econ_fetch_google.mjs.bak-20261202-sync
    patch -p1 --dry-run < econ-refresh-live-sync-gmail-empty-day-20261202.patch && patch -p1 < econ-refresh-live-sync-gmail-empty-day-20261202.patch
    python3 tools/econ_refresh.py   # next scheduled refresh also works; refetches Nov 30 sent

No money, send, legal or signature step is involved. Do not expect the 40 to clear if Gmail truly returns none for Nov 30; then run `tools/gmail_sent_verify.py audit` on them.
