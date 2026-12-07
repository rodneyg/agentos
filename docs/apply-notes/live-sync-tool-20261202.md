# Apply note: live_sync tool (ALERT ECON-DATA, Company-24 wrong_stage, repeat)

Cause of the repeats: the fix is on main (#51, #55, #71, #74, #77, #80) but ~/agent-queue/tools/funnels.py and
econ_refresh.py were never replaced. Read-only check on a copy of live inputs (Dec 2 2026): main stage_audit
returns 0 unsupported; the live copy returns Company-24. Earlier tickets only wrote notes, so the drift stayed.

This PR adds tools/live_sync.py (check and apply) and tools/test_live_sync.py (3 cases, in CI).

Apply on the Mini (outside agent task isolation):
  git -C <agent-os clone> pull
  export AQ_OWNER_DOMAIN=<owner domain> AQ_OWNER_EMAIL=<owner email>   # from config/private.env, not Git
  python3 tools/live_sync.py check      # lists drifted files, exit 1
  python3 tools/live_sync.py apply      # backs up each file as .bak-<stamp>-live-sync, writes main with owner values
  python3 ~/agent-queue/tools/econ_refresh.py   # ALERT-ECON-DATA wrong_stage should clear
