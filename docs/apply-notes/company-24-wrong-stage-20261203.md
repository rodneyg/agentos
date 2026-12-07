# Apply note: Company-24 wrong_stage alert, Dec 3 2026 (T-99484123229959212179551551)

Fresh read-only check on copies of the live inputs (jobs.csv and gmail_threads_detail.json, as of Dec 2 23:20 ET):
- Installed ~/agent-queue/tools stage_audit: 9 interview flags, unsupported = Company-24.
- main stage_audit, same inputs: 6 interview flags, unsupported = none.
- Company-24 row: Status SKIP-PAY/DEGREE/ONSITE, Stage Not submitted.
- live_sync check --live ~/agent-queue: DRIFT tools/funnels.py tools/econ_refresh.py.

Cause: nothing runs live_sync apply, so the merged fix never reaches the live tree. The alert repeats every refresh.

This PR: live_sync now exits 2 with a clear message when --live has none of the tools (for example ~/agent-queue/tools
instead of ~/agent-queue). Before, that wrong path printed DRIFT and apply would have written a second tools/ tree.

Apply on the Mini (owner values come from config/private.env, never Git):
  git -C <agent-os clone> pull
  export AQ_OWNER_DOMAIN=... AQ_OWNER_EMAIL=...
  python3 tools/live_sync.py check --live ~/agent-queue    # expect DRIFT, exit 1
  python3 tools/live_sync.py apply --live ~/agent-queue    # backs up each file, writes main
  python3 ~/agent-queue/tools/econ_refresh.py              # wrong_stage Company-24 should clear
