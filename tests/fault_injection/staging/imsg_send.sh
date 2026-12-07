#!/bin/bash
# Send one iMessage to an allowlisted handle. Usage: imsg_send.sh <handle> <message-file>
# Allowlisted handles:
#   +15555550101  Instinct (handoffs)
#   +15555550102  Dots (handoffs)
#   +15555550103  rodney-self, idle and system-failure alerts only
# Refuses an identical message already sent to the same handle
# (permanent duplicate guard: same handle + same message hash). Logs every send to
# ~/agent-queue/handoffs/imsg-send.log (no message bodies). Prints SENT, ERROR, or duplicate-blocked.
Q="${AGENT_QUEUE:-$HOME/agent-queue}"
H="$1"; F="$2"
case "$H" in
  +15555550101) NAME=Instinct ;;
  +15555550102) NAME=Dots ;;
  +15555550103) NAME=rodney-self ;;  # idle alerts only (Rodney, Nov 20 2026 4:21 PM ET: number corrected to +15555550103)
  *) echo "ERROR: handle not allowlisted (only Instinct +15555550101, Dots +15555550102, and rodney-self +15555550103 for idle and system-failure alerts)"; exit 2 ;;
esac
[ -s "$F" ] || { echo "ERROR: message file missing or empty: $F"; exit 2; }
LOG="$Q/handoffs/imsg-send.log"; touch "$LOG"
SHA="$(shasum -a 256 "$F" | cut -c1-16)"; NOW=$(date +%s)
if awk -F'\t' -v h="$H" -v s="$SHA" '$3==h && $4==s && $6=="SENT" {f=1} END{exit !f}' "$LOG"; then
  echo "duplicate-blocked: identical message already sent to $NAME (sha=$SHA)"; exit 3
fi

# Send reservation (fault test Nov 20 2026, tests/fault_injection idempotency): a sender killed
# after Messages delivered but before the SENT line was written resent the same message on restart.
# Reserve handle+hash first. A live holder or a holder that died mid-send blocks a resend; a holder
# that died before reaching osascript is taken over. Definite failures release the reservation.
RESV_DIR="$Q/handoffs/imsg-pending"; mkdir -p "$RESV_DIR"
RESV="$RESV_DIR/${H#+}-$SHA"
if ! mkdir "$RESV" 2>/dev/null; then
  opid="$(cat "$RESV/pid" 2>/dev/null)"; ostage="$(cat "$RESV/stage" 2>/dev/null)"
  if [ -n "$opid" ] && kill -0 "$opid" 2>/dev/null; then
    echo "duplicate-blocked: the same message to $NAME is being sent now by pid $opid (sha=$SHA)"; exit 3
  fi
  if [ "$ostage" = "sending" ]; then
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$NOW" "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M:%S ET')" "$H" "$SHA" "$(wc -c < "$F" | tr -d ' ')" "UNCERTAIN" "earlier sender pid $opid died mid-send; not resending" >> "$LOG"
    echo "duplicate-blocked: an earlier send of this message to $NAME was interrupted mid-send and may have been delivered (sha=$SHA). Not resending. Check Messages, then remove $RESV to allow one resend."; exit 3
  fi
  rm -rf "$RESV"; mkdir "$RESV" 2>/dev/null || { echo "duplicate-blocked: reservation race for $NAME (sha=$SHA)"; exit 3; }
fi
echo $$ > "$RESV/pid"; echo sending > "$RESV/stage"
OUT="$(/usr/bin/timeout 90 /usr/bin/osascript - "$F" "$H" 2>&1 <<'AS'
on run argv
  set f to POSIX file (item 1 of argv)
  set msg to read f as «class utf8»
  tell application "Messages"
    set s to 1st account whose service type = iMessage
    send msg to participant (item 2 of argv) of s
  end tell
end run
AS
)"; RC=$?
STAMP="$(TZ=America/Detroit date '+%Y-%m-%d %H:%M:%S ET')"
if [ $RC -eq 0 ]; then ST=SENT; else ST="ERROR"; fi
printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$NOW" "$STAMP" "$H" "$SHA" "$(wc -c < "$F" | tr -d ' ')" "$ST" "$(echo "$OUT" | tr '\t\n' '  ' | cut -c1-200)" >> "$LOG"
rm -rf "$RESV"  # SENT is now in the log (blocks resends); ERROR means not delivered, so a retry is allowed
if [ $RC -eq 0 ]; then echo "SENT to $NAME at $STAMP sha=$SHA"; exit 0; fi
[ $RC -eq 124 ] && OUT="timed out after 90s (likely a macOS Automation consent prompt: WatchdogRunner wants to control Messages; needs Rodney to click Allow) $OUT"
echo "ERROR: osascript exit $RC: $OUT"; exit 1
