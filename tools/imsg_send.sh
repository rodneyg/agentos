#!/bin/bash
# Send one iMessage to an allowlisted handle. Usage: imsg_send.sh <handle> <message-file>
# Allowlisted handles:
#   +15555550101  Instinct (handoffs)
#   +15555550102  Dots (handoffs)
#   +15555550103  rodney-self, idle and system-failure alerts only
# Refuses an identical message already sent to the same handle
# (permanent duplicate guard: same handle + same message hash). Logs every send to
# ~/agent-queue/handoffs/imsg-send.log (no message bodies). Prints SENT, ERROR, or duplicate-blocked.
#
# If osascript exits 124 (timeout), probe whether Messages answers AppleEvents
# with an iMessage account-id lookup. "tell application Messages to get name"
# is not a valid probe: it succeeds even when the Messages process is stopped.
# If the probe fails, restart Messages.app (kill, then open; do not osascript
# quit, which can hang the same way), wait until the probe succeeds, and retry
# the send once. Exit 124 is not assumed to be a macOS Automation consent prompt.
Q="${AGENT_QUEUE:-$HOME/agent-queue}"
H="$1"; F="$2"
case "$H" in
  +15555550101) NAME=Instinct ;;
  +15555550102) NAME=Dots ;;
  +15555550103) NAME=rodney-self ;;  # idle alerts only (Rodney, Nov 20 2026 4:21 PM ET: number corrected to +15555550103)
  *) echo "ERROR: handle not allowlisted (only Instinct +15555550101, Dots +15555550102, and rodney-self +15555550103 for idle and system-failure alerts)"; exit 2 ;;
esac
[ -s "$F" ] || { echo "ERROR: message file missing or empty: $F"; exit 2; }

# Rodney t1392u: one shared policy entry point (tools/policy.py) for every iMessage: privacy (no local paths,
# address, phone, LLC), duplicates, pauses. Instinct and Dots handoffs are kind imessage; rodney-self is alert.
# Fails closed: a missing or broken policy.py stops the send.
POLICY_PY="$(cd "$(dirname "$0")" && pwd)/policy.py"
[ -f "$POLICY_PY" ] || POLICY_PY="$Q/tools/policy.py"
[ -f "$POLICY_PY" ] || POLICY_PY="$HOME/agent-queue/tools/policy.py"
case "$NAME" in rodney-self) PKIND=alert ;; *) PKIND=imessage ;; esac
POUT="$(/usr/bin/python3 "$POLICY_PY" check --kind "$PKIND" --queue "$Q" --to "$NAME" --body-file "$F" --caller imsg_send 2>/dev/null)"; PRC=$?
if [ "$PRC" -ne 0 ]; then
  mkdir -p "$Q/handoffs"
  printf '%s\t%s\t%s\t%s\n' "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M:%S ET')" "$NAME" "policy-$PRC" "$(echo "$POUT" | tr '\t\n' '  ' | cut -c1-300)" >> "$Q/handoffs/imsg-policy.log"
  echo "policy-blocked: $(echo "$POUT" | tr '\n' ' ' | cut -c1-300)"
  exit 16
fi

# Dec 5 2026 t2337u escalation gate: a text to Rodney that asks him to act must carry proof the fallbacks were tried
# (IMSG_ESCALATION_JSON=<json or file>, IMSG_TASK=<T-id>). System status texts pass. Fails closed for handback text.
if [ "$NAME" = "rodney-self" ] && [ -f "$Q/tools/escalation_gate.py" ]; then
  EG_ARGS=(--queue "$Q" text-check --to rodney-self --body-file "$F")
  [ -n "${IMSG_ESCALATION_JSON:-}" ] && EG_ARGS+=(--escalation-json "$IMSG_ESCALATION_JSON")
  [ -n "${IMSG_TASK:-}" ] && EG_ARGS+=(--task "$IMSG_TASK")
  EGOUT="$(/usr/bin/python3 "$Q/tools/escalation_gate.py" "${EG_ARGS[@]}" 2>&1)"; EGRC=$?
  if [ "$EGRC" -ne 0 ]; then
    mkdir -p "$Q/handoffs"
    printf '%s\t%s\t%s\t%s\n' "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M:%S ET')" "$NAME" "escalation-gate-$EGRC" "$(echo "$EGOUT" | tr '\t\n' '  ' | cut -c1-300)" >> "$Q/handoffs/imsg-escalation-gate.log"
    echo "escalation-gate-blocked: handback to Rodney rejected, rerouted to the queue: $(echo "$EGOUT" | tr '\n' ' ' | cut -c1-300)"
    exit 17
  fi
fi

# desktop_guard (t1107u): Dots drives Rodney's real browser. Do not send a
# Dots browsing handoff while he is using the Mac. Instinct uses a cloud
# browser and may still be messaged. Check before taking a send reservation.
if [ "$H" = "+15555550102" ] && [ "${IMSG_SKIP_DESKTOP_GUARD:-}" != "1" ] && [ -f "$Q/tools/desktop_guard.py" ]; then
  if ! /usr/bin/python3 "$Q/tools/desktop_guard.py" check >/dev/null 2>&1; then
    echo "QUEUED: user is active or the screen is locked; not sending a Dots real-browser handoff"
    exit 75
  fi
fi
# t1278u hard pre-send gate: any handoff proposing meeting times must name only times already cleared in
# state/offered_slots.tsv for the person it names, and free on the live calendar. Fails closed.
if [ "$NAME" != "rodney-self" ] && grep -qiE '\b[0-9]{1,2}(:[0-9]{2})? ?(am|pm|a\.m\.|p\.m\.)' "$F"; then
  GATE_OUT="$(/usr/bin/python3 "$Q/tools/offered_slots.py" --queue "$Q" gate-handoff --text-file "$F" 2>&1)"; GRC=$?
  if [ "$GRC" -ne 0 ]; then
    mkdir -p "$Q/handoffs"
    printf '%s\t%s\t%s\t%s\n' "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M:%S ET')" "$NAME" "slot-gate-blocked" "$(echo "$GATE_OUT" | tr '\t\n' '  ' | cut -c1-300)" >> "$Q/handoffs/imsg-slot-gate.log"
    echo "slot-gate-blocked: proposed times not cleared in state/offered_slots.tsv (run offered_slots.py gate first): $(echo "$GATE_OUT" | tr '\n' ' ' | cut -c1-300)"
    exit 4
  fi
fi
LOG="$Q/handoffs/imsg-send.log"; touch "$LOG"
SHA="$(shasum -a 256 "$F" | cut -c1-16)"; NOW=$(date +%s)
if awk -F'\t' -v h="$H" -v s="$SHA" '$3==h && $4==s && $6=="SENT" {f=1} END{exit !f}' "$LOG"; then
  echo "duplicate-blocked: identical message already sent to $NAME (sha=$SHA)"; exit 3
fi

# Send reservation (fault test Nov 20 2026, idempotency): a sender killed after Messages
# delivered but before the SENT line was written resent the same message on restart.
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

TIMEOUT_BIN="${IMSG_TIMEOUT_BIN:-/usr/bin/timeout}"
OSA_BIN="${IMSG_OSA_BIN:-/usr/bin/osascript}"
SEND_TIMEOUT="${IMSG_SEND_TIMEOUT:-90}"
PROBE_TIMEOUT="${IMSG_PROBE_TIMEOUT:-8}"
RESTART_WAIT="${IMSG_RESTART_WAIT:-20}"
RETRY_BACKOFF="${IMSG_RETRY_BACKOFF:-2}"

stamp_et() { TZ=America/Detroit date '+%Y-%m-%d %H:%M:%S ET'; }

log_line() {
  local st="$1" note="$2"
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$NOW" "$(stamp_et)" "$H" "$SHA" "$(wc -c < "$F" | tr -d ' ')" "$st" "$(echo "$note" | tr '\t\n' '  ' | cut -c1-200)" >> "$LOG"
}

probe_messages() {
  # Must reach the Messages process. App "get name" is not sufficient.
  "$TIMEOUT_BIN" "$PROBE_TIMEOUT" "$OSA_BIN" -e 'tell application "Messages"' \
    -e 'set s to 1st account whose service type is iMessage' \
    -e 'return id of s' -e 'end tell' >/dev/null 2>&1
}

restart_messages() {
  if [ -n "${IMSG_MESSAGES_RESTART:-}" ]; then
    "$IMSG_MESSAGES_RESTART"
    return $?
  fi
  [ "${IMSG_DISABLE_RESTART:-}" = "1" ] && return 1
  # Do not kill or activate Messages while Rodney is at the Mac.
  if [ -f "$Q/tools/desktop_guard.py" ] && ! /usr/bin/python3 "$Q/tools/desktop_guard.py" check >/dev/null 2>&1; then
    echo "skip Messages restart: user is active" >&2
    return 1
  fi
  # osascript quit can hang the same way a send hangs; kill the process instead.
  /usr/bin/killall Messages >/dev/null 2>&1 || true
  sleep 1
  if /usr/bin/pgrep -f '/System/Applications/Messages.app/Contents/MacOS/Messages' >/dev/null 2>&1; then
    /usr/bin/killall -9 Messages >/dev/null 2>&1 || true
    sleep 1
  fi
  /usr/bin/open -g -a Messages
  local i=0
  while [ "$i" -lt "$RESTART_WAIT" ]; do
    sleep 1
    if probe_messages; then
      return 0
    fi
    i=$((i+1))
  done
  return 1
}

send_once() {
  OUT="$("$TIMEOUT_BIN" "$SEND_TIMEOUT" "$OSA_BIN" - "$F" "$H" 2>&1 <<'AS'
on run argv
  set f to POSIX file (item 1 of argv)
  set msg to read f as «class utf8»
  tell application "Messages"
    set s to 1st account whose service type = iMessage
    send msg to participant (item 2 of argv) of s
  end tell
end run
AS
)"
  RC=$?
}

send_once
RECOVERED=0
if [ $RC -eq 124 ]; then
  TIMEOUT_EXPLAIN="timed out after ${SEND_TIMEOUT}s (Messages did not answer AppleEvents within the timeout; this is not assumed to be a macOS permission dialog that needs a click)"
  log_line ERROR "$TIMEOUT_EXPLAIN $OUT"
  if ! probe_messages; then
    if restart_messages; then
      RECOVERED=1
    fi
  fi
  if [ "${IMSG_DISABLE_RETRY:-}" != "1" ]; then
    if [ "${RETRY_BACKOFF}" -gt 0 ] 2>/dev/null; then
      sleep "$RETRY_BACKOFF"
    fi
    send_once
    if [ $RC -eq 124 ]; then
      OUT="$TIMEOUT_EXPLAIN $OUT"
    fi
    if [ $RECOVERED -eq 1 ]; then
      OUT="after Messages restart: $OUT"
    fi
  else
    OUT="$TIMEOUT_EXPLAIN $OUT"
  fi
fi

STAMP="$(stamp_et)"
if [ $RC -eq 0 ]; then ST=SENT; else ST="ERROR"; fi
log_line "$ST" "$OUT"
rm -rf "$RESV"  # SENT is now in the log (blocks resends); ERROR means not delivered, so a retry is allowed
if [ $RC -eq 0 ]; then echo "SENT to $NAME at $STAMP sha=$SHA"; exit 0; fi
echo "ERROR: osascript exit $RC: $OUT"; exit 1
