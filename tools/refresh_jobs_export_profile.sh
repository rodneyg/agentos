#!/bin/bash
# R2 (Nov 23 2026): refresh verify/jobs-all-*.csv from the live Jobs tab through the agent-parallel profile
# (existing Mini Google sign-in, no new credential). Spawned by apply_stager.maybe_refresh_jobs_export.
set -euo pipefail
Q="$HOME/agent-queue"; tmp="$Q/state/jobs-values-latest.json"
NODE="${NODE_BIN:-/opt/homebrew/bin/node}"
/usr/bin/timeout 900 "$NODE" "$Q/tools/jobs_export_profile.mjs" > "$tmp.tmp" 2>> "$Q/logs/jobs-export.err" || { echo "$(date '+%F %T ET') export failed" >> "$Q/logs/jobs-export.err"; exit 1; }
mv "$tmp.tmp" "$tmp"
/usr/bin/python3 "$Q/tools/refresh_jobs_export.py" --values-json "$tmp" >> "$Q/logs/jobs-export.log" 2>&1
