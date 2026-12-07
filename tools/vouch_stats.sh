#!/bin/bash
set -euo pipefail

resting() {
  printf 'Vouch stats resting: vercel-paused\n'
}

if [[ -f "${AGENT_QUEUE:-$HOME/agent-queue}/state/VERCEL_PAUSED.flag" ]]; then
  resting
  exit 0
fi

token_file="$HOME/.config/vouch/stats_token"
if [[ ! -r "$token_file" || ! -s "$token_file" ]]; then
  printf 'Vouch stats token is missing or unreadable at %s\n' "$token_file" >&2
  exit 1
fi

response_dir=$(mktemp -d "${TMPDIR:-/tmp}/vouch-stats.XXXXXXXX")
trap 'rm -rf -- "$response_dir"' EXIT

# Feed the authorization header through stdin so the token stays out of argv.
code=$(printf 'Authorization: Bearer %s\n' "$(<"$token_file")" |
  curl -sS --max-time 20 --header @- --dump-header "$response_dir/headers" \
    --output "$response_dir/body" --write-out '%{http_code}' \
    'https://vouch.exampleowner.com/api/admin/stats')

if [[ "$code" == 402 ]] || { [[ "$code" == [45]* ]] &&
    grep -Fq 'DEPLOYMENT_DISABLED' "$response_dir/headers" "$response_dir/body"; }; then
  resting
  exit 0
fi
if [[ "$code" == [45]* ]]; then
  printf 'Vouch stats API error HTTP %s\n' "$code" >&2
  exit 22
fi

jq -er '
    "As of \(.asOf) (UTC) • Tracking since \(.trackingSince)",
    "Active browsers/installs  today \(.unique.dau)  last 7 days \(.unique.wau)",
    "Real totals  HN accounts \(.totals.accountsLinked)  comments \(.totals.commentsSigned)  vouches \(.totals.vouchesCreated) (\(.totals.activeVouches) active)",
    "",
    ("Event                            Today     7d   All time   Since deploy"),
    (.events | to_entries[] | [.key, .value.today, .value.last7Days, .value.allTime, .value.sinceDeploy] | @tsv)
  ' "$response_dir/body" | awk -F '\t' 'NF == 5 {printf "%-31s %6s %6s %10s %14s\n", $1, $2, $3, $4, $5; next} {print}'
