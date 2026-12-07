#!/bin/bash
# Non-destructive live test: headless isolated browse + signed-in profile
# read-only check + guarded GUI job must queue, without changing Rodney's
# frontmost app, focus, mouse, clipboard, or personal Chrome windows.
# Usage: desktop_guard_live_test.sh [--out DIR]
set -u
Q="${AGENT_QUEUE:-$HOME/agent-queue}"
STAMP="$(TZ=America/Detroit date '+%Y%m%d-%H%M%S')"
OUT="${1:-}"
if [ "${1:-}" = "--out" ]; then OUT="${2:-}"; fi
if [ -z "$OUT" ]; then OUT="$Q/handoffs/desktop-guard-live-$STAMP"; fi
mkdir -p "$OUT"
GUARD="$Q/tools/desktop_guard.py"
BP="$Q/tools/bp_browser.mjs"
SNAP() { /usr/bin/python3 "$GUARD" snapshot --json; }

fail() { echo "FAIL: $*" | tee -a "$OUT/RESULT.txt"; exit 1; }

echo "live test starting $(TZ=America/Detroit date '+%Y-%m-%d %H:%M:%S ET')" | tee "$OUT/run.log"
SNAP > "$OUT/before.json" || fail "before snapshot failed"
/usr/bin/python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$OUT/before.json" || fail "before.json invalid"

# 1) Headless isolated throwaway profile: public page. No Chrome.app, no focus.
SMOKE_DIR="$OUT/bp-smoke"
mkdir -p "$SMOKE_DIR"
NODE="$(command -v node 2>/dev/null || true)"
[ -n "$NODE" ] || NODE="/opt/homebrew/bin/node"
[ -x "$NODE" ] || fail "node not found (tried PATH and /opt/homebrew/bin/node)"
if ! "$NODE" "$BP" --smoke "$SMOKE_DIR" > "$OUT/bp-smoke.txt" 2>&1; then
  fail "isolated headless smoke failed (see bp-smoke.txt)"
fi
grep -q "SMOKE PASS" "$OUT/bp-smoke.txt" || fail "isolated headless smoke did not report SMOKE PASS"

# 2) Signed-in agent-parallel profile, read-only: start headless if needed,
#    query CDP, open a background about:blank tab, close only that tab.
#    Never opens a window and never reads cookies.
PROF_STATUS="$(/bin/bash "$Q/profiles/agent-parallel.sh" status 2>&1)" || true
echo "$PROF_STATUS" > "$OUT/agent-parallel-status-before.txt"
if ! echo "$PROF_STATUS" | grep -q RUNNING; then
  /bin/bash "$Q/profiles/agent-parallel.sh" headless >> "$OUT/run.log" 2>&1 || fail "could not start agent-parallel headless"
  # Give CDP a moment.
  for i in 1 2 3 4 5 6 7 8 9 10; do
    if curl -sf --max-time 2 "http://127.0.0.1:$(tr -d '[:space:]' < "$Q/profiles/agent-parallel.port")/json/version" >/dev/null; then
      break
    fi
    sleep 0.3
  done
fi
PORT="$(tr -d '[:space:]' < "$Q/profiles/agent-parallel.port")"
if ! curl -sf --max-time 5 "http://127.0.0.1:${PORT}/json/version" > "$OUT/cft-version.json"; then
  echo "SIGNED-IN CHECK SKIPPED: agent-parallel CDP not reachable" | tee -a "$OUT/run.log"
  echo "skipped" > "$OUT/signed-in-check.txt"
else
  # Read-only CDP HTTP: version + tab list. Do not connect Playwright, create
  # tabs, or close tabs in the standing signed-in profile (it may already be
  # in window mode on a second display).
  if curl -sf --max-time 5 "http://127.0.0.1:${PORT}/json/list" > "$OUT/cft-tabs.json"; then
    /usr/bin/python3 -c "import json,sys; ver=json.load(open(sys.argv[1])); tabs=json.load(open(sys.argv[2])); pages=[t for t in tabs if t.get('type')=='page']; print('SIGNED-IN READ-ONLY PASS browser=%s pages=%d (no tabs created or closed)' % (ver.get('Browser','unknown'), len(pages)))" "$OUT/cft-version.json" "$OUT/cft-tabs.json" > "$OUT/signed-in-check.txt"
  else
    echo "SIGNED-IN CHECK FAILED: /json/list not reachable" > "$OUT/signed-in-check.txt"
  fi
  grep -q "SIGNED-IN READ-ONLY PASS" "$OUT/signed-in-check.txt" || fail "signed-in read-only check failed (see signed-in-check.txt)"
fi

# 3) Guarded GUI job must queue while the Mac is being used (no FORCE).
#    Do not invoke screen.sh or Codex. Ask the live guard.
set +e
/usr/bin/python3 "$GUARD" check --json > "$OUT/guard-check.json" 2>"$OUT/guard-check.stderr"
GRC=$?
set -e
echo "desktop_guard check exit=$GRC" | tee -a "$OUT/run.log"
if [ "$GRC" -ne 3 ]; then
  # If he stepped away and the Mac is actually idle, record that honestly.
  echo "NOTE: desktop_guard did not queue (exit $GRC). The Mac may have been idle." | tee -a "$OUT/run.log"
  echo "queued=no" > "$OUT/gui-job.txt"
else
  echo "queued=yes reason=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("reason"))' "$OUT/guard-check.json")" > "$OUT/gui-job.txt"
fi

# 4) After snapshot. Compare fields that must not change.
SNAP > "$OUT/after.json" || fail "after snapshot failed"

/usr/bin/python3 - "$OUT" << 'PY'
import json, sys
from pathlib import Path
out = Path(sys.argv[1])
before = json.loads((out / "before.json").read_text())
after = json.loads((out / "after.json").read_text())
keys = [
    ("frontmost", "frontmost app"),
    ("frontmost_bundle", "frontmost bundle"),
    ("focused_window", "focused window"),
    ("clipboard_hash", "clipboard hash"),
    ("chrome_windows", "personal Chrome window count"),
]
# Mouse: allow a tiny jitter of 2px in case of trackpad noise, but treat a
# real move as a failure.
changed = []
for key, label in keys:
    if before.get(key) != after.get(key):
        changed.append(f"{label}: {before.get(key)!r} -> {after.get(key)!r}")
bm, am = before.get("mouse") or {}, after.get("mouse") or {}
try:
    dx = abs(float(bm.get("x")) - float(am.get("x")))
    dy = abs(float(bm.get("y")) - float(am.get("y")))
    if dx > 2 or dy > 2:
        changed.append(f"mouse: {bm} -> {am}")
except (TypeError, ValueError):
    if bm != am:
        changed.append(f"mouse: {bm} -> {am}")
queued = (out / "gui-job.txt").read_text()
(out / "compare.txt").write_text(
    "BEFORE " + json.dumps(before, indent=2) + "\n\nAFTER " + json.dumps(after, indent=2)
    + "\n\nGUI " + queued + "\n"
    + ("CHANGES\n" + "\n".join(changed) + "\n" if changed else "NO CHANGES\n"),
    encoding="utf-8",
)
if changed:
    print("STATE CHANGED:\n" + "\n".join(changed))
    sys.exit(1)
print("STATE UNCHANGED")
sys.exit(0)
PY
CMP=$?

if [ "$CMP" -ne 0 ]; then
  fail "desktop state changed during the live test (see compare.txt)"
fi
if ! grep -q "queued=yes" "$OUT/gui-job.txt"; then
  echo "PARTIAL: desktop state unchanged and headless checks passed, but the GUI job was not queued (desktop may have been idle)." | tee "$OUT/RESULT.txt"
  echo "evidence: $OUT"
  exit 2
fi
cat > "$OUT/RESULT.txt" << EOF
PASS
isolated headless smoke: PASS
signed-in profile read-only: $(head -1 "$OUT/signed-in-check.txt")
GUI job queued: yes
desktop state: unchanged (frontmost, focused window, mouse, clipboard, personal Chrome windows)
evidence: $OUT
EOF
cat "$OUT/RESULT.txt"
echo "evidence written to $OUT"
exit 0
