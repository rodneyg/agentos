#!/bin/zsh
# Read-only status read of Instinct and Dots iMessage threads.
# Full Disk Access may be required. Never writes to chat.db.
# Usage:
#   imsg-read.sh <since>
#   imsg-read.sh --last-inbound <since>
# <since> is a unix epoch, or "YYYY-MM-DD HH:MM" in local time (America/Detroit on this Mac).

emulate -L zsh
QUEUE="${IMSG_QUEUE:-$HOME/agent-queue}"
CONTACTS="$QUEUE/.contacts"
AUDIT="$QUEUE/fda-audit.log"
DB="$HOME/Library/Messages/chat.db"

usage() {
  print -u2 "usage: $0 [--last-inbound] <since-epoch-or-YYYY-MM-DD HH:MM>"
  exit 1
}

log_audit() {
  # time, script, mode, outcome. No phone numbers, no message bodies, no secrets.
  print -- "$(date '+%Y-%m-%d %H:%M:%S ET')	imsg-read.sh	read-only	$1" >> "$AUDIT"
}

mode="list"
since=""
if [[ "$1" == "--last-inbound" ]]; then
  mode="last-inbound"
  shift
fi
[[ -n "$1" ]] || usage
if [[ "$1" == [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9] || "$1" == [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9] ]]; then
  since_epoch="$1"
else
  since_epoch=$(date -j -f '%Y-%m-%d %H:%M' "$*" +%s 2>/dev/null) || {
    log_audit "error=bad-since"
    print -u2 "could not parse since time: $*"
    exit 1
  }
fi

load_contact() {
  local key="$1" line
  [[ -f "$CONTACTS" ]] || { print -- ""; return }
  line="$(grep "^${key}=" "$CONTACTS" 2>/dev/null | head -1)"
  print -- "${line#*=}"
}

# Only + and digits may be interpolated into SQL.
sanitize_handle() {
  local n="$1"
  print -- "${n//[^0-9+]/}"
}

instinct="$(sanitize_handle "$(load_contact instinct)")"
dots="$(sanitize_handle "$(load_contact dots)")"
if [[ -z "$instinct" || -z "$dots" ]]; then
  log_audit "error=missing-contacts"
  print -u2 "missing Instinct/Dots entries in .contacts"
  exit 1
fi

if [[ ! -e "$DB" ]]; then
  log_audit "error=db-missing"
  print -u2 "chat.db not found"
  exit 2
fi

# Apple Messages date: nanoseconds since 2001-01-01 UTC.
apple_since=$(python3 -c "print(int((${since_epoch}-978307200)*1000000000))")

# Read-only path that works in Terminal (Full Disk Access):
# sqlite3 -readonly with a mode=ro URI. Never omit these. Never write.
readonly_query() {
  local sql="$1"
  local sql_out="$2"
  local sql_err="$3"
  sqlite3 -readonly "file:${DB}?mode=ro" "$sql" >"$sql_out" 2>"$sql_err"
}

fail_from_sqlite() {
  local err
  err="$(tr '\n' ' ' < "$1")"
  rm -f "$1" "$2"
  if print -- "$err" | grep -qi 'authoriz\|not permitted\|operation not permitted\|unable to open'; then
    log_audit "error=db-denied"
    print -u2 "authorization denied reading chat.db"
    exit 2
  fi
  log_audit "error=query-failed"
  print -u2 "sqlite3 query failed"
  exit 2
}

# --last-inbound: one MAX(date) query, no message bodies, no per-row loops.
if [[ "$mode" == "last-inbound" ]]; then
  sql_err=$(mktemp)
  sql_out=$(mktemp)
  sql="SELECT h.id, MAX(m.date) FROM message m JOIN handle h ON m.handle_id = h.ROWID WHERE h.id IN ('${instinct}', '${dots}') AND m.is_from_me = 0 AND m.date > ${apple_since} GROUP BY h.id;"
  if ! readonly_query "$sql" "$sql_out" "$sql_err"; then
    fail_from_sqlite "$sql_err" "$sql_out"
  fi
  rm -f "$sql_err"

  inst_last=0
  dots_last=0
  inst_in=0
  dots_in=0
  while IFS='|' read -r handle apple_date; do
    [[ -n "$apple_date" && "$apple_date" != "0" ]] || continue
    unix=$(python3 -c "print(int(${apple_date})//1000000000 + 978307200)" 2>/dev/null) || continue
    if [[ "$handle" == "$instinct" ]]; then
      inst_last=$unix
      inst_in=1
    elif [[ "$handle" == "$dots" ]]; then
      dots_last=$unix
      dots_in=1
    fi
  done < "$sql_out"
  rm -f "$sql_out"

  log_audit "since=${since_epoch} instinct_inbound=${inst_in} dots_inbound=${dots_in} mode=${mode} status=ok"
  print -- "instinct ${inst_last}"
  print -- "dots ${dots_last}"
  exit 0
fi

# list mode: still read-only, still limited to these two handles and the since filter.
sql_err=$(mktemp)
sql_out=$(mktemp)
sql="SELECT m.date, h.id, m.is_from_me, replace(coalesce(m.text,''), char(9), ' ') FROM message m JOIN handle h ON m.handle_id = h.ROWID WHERE h.id IN ('${instinct}', '${dots}') AND m.date > ${apple_since} ORDER BY m.date ASC;"
if ! readonly_query "$sql" "$sql_out" "$sql_err"; then
  fail_from_sqlite "$sql_err" "$sql_out"
fi
rm -f "$sql_err"

label_for() {
  local n="$1"
  if [[ "$n" == "$instinct" ]]; then
    print -- Instinct
  elif [[ "$n" == "$dots" ]]; then
    print -- Dots
  else
    print -- unknown
  fi
}

inst_in=0
dots_in=0
count=0

while IFS='|' read -r apple_date handle from_me text; do
  [[ -n "$apple_date" ]] || continue
  unix=$(python3 -c "print(int(${apple_date})//1000000000 + 978307200)" 2>/dev/null) || continue
  label="$(label_for "$handle")"
  if [[ "$from_me" == "0" ]]; then
    if [[ "$label" == "Instinct" ]]; then
      inst_in=$((inst_in + 1))
    elif [[ "$label" == "Dots" ]]; then
      dots_in=$((dots_in + 1))
    fi
  fi
  count=$((count + 1))
  dir="me"
  [[ "$from_me" == "0" ]] && dir="$label"
  stamp=$(date -j -f '%s' "$unix" '+%Y-%m-%d %H:%M:%S ET' 2>/dev/null || print -- "$unix")
  # Do not emit raw phone numbers. Redact obvious secret-looking tokens.
  safe="$(print -- "$text" | sed -E 's/[0-9]{6,}/[redacted]/g')"
  print -- "$stamp	$dir	$safe"
done < "$sql_out"
rm -f "$sql_out"

log_audit "since=${since_epoch} messages=${count} instinct_inbound=${inst_in} dots_inbound=${dots_in} mode=${mode} status=ok"
exit 0
