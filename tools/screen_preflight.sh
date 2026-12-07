#!/bin/bash
# Check the current console session and Chrome's on-screen windows.
set -u
dry_run=0
case "${1:-}" in
  --dry-run) dry_run=1; shift ;;
  "") ;;
  *) echo 'Usage: screen_preflight.sh [--dry-run]' >&2; exit 64 ;;
esac
[ "$#" -eq 0 ] || { echo 'Usage: screen_preflight.sh [--dry-run]' >&2; exit 64; }
launched=0
opened_window=0
probe() {
  if [ "$dry_run" -eq 1 ]; then
    case "$1" in
      locked) printf '%s\n' "${TEST_LOCKED:-no}" ;;
      running) if [ "$launched" -eq 1 ]; then printf '%s\n' "${TEST_RUNNING_AFTER:-yes}"; else printf '%s\n' "${TEST_RUNNING:-yes}"; fi ;;
      window) if [ "$opened_window" -eq 1 ]; then printf '%s\n' "${TEST_WINDOW_AFTER:-yes}"; else printf '%s\n' "${TEST_WINDOW:-yes}"; fi ;;
    esac
    return
  fi
  swift - "$1" <<'SWIFT'
import AppKit
import CoreGraphics
let mode = CommandLine.arguments[1]
switch mode {
case "locked":
    guard let session = CGSessionCopyCurrentDictionary() as? [String: Any] else { exit(3) }
    print((session["CGSSessionScreenIsLocked"] as? Bool) == true ? "yes" : "no")
case "running":
    print(NSRunningApplication.runningApplications(withBundleIdentifier: "com.google.Chrome").isEmpty ? "no" : "yes")
case "window":
    guard let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else { exit(3) }
    let found = windows.contains { ($0[kCGWindowOwnerName as String] as? String) == "Google Chrome" && ($0[kCGWindowLayer as String] as? Int) == 0 && ($0[kCGWindowBounds as String] as? [String: Any]).map { (($0["Width"] as? Double) ?? 0) > 0 && (($0["Height"] as? Double) ?? 0) > 0 } == true }
    print(found ? "yes" : "no")
default: exit(3)
}
SWIFT
}
# desktop_guard (t1107u): never launch or focus personal Chrome. Launching
# with `open -a Google Chrome` steals keyboard focus from Rodney.
Q="${AGENT_QUEUE:-$HOME/agent-queue}"
if [ -f "$Q/tools/desktop_guard.py" ]; then
  if ! /usr/bin/python3 "$Q/tools/desktop_guard.py" check >/dev/null 2>&1; then
    echo 'QUEUED: user is active or the screen is locked; not touching Google Chrome.'
    exit 3
  fi
fi
locked=$(probe locked) || { echo 'BLOCKED: Cannot determine console lock state.'; exit 2; }
if [ "$locked" != no ]; then echo 'QUEUED: Console screen is locked.'; exit 3; fi
running=$(probe running) || { echo 'BLOCKED: Cannot determine whether Google Chrome is running.'; exit 2; }
if [ "$running" = no ]; then
  echo 'QUEUED: Google Chrome is not running. Will not launch the personal profile (that steals focus). Use the isolated agent-parallel profile or wait until Chrome is already open and the desktop is idle.'
  exit 3
fi
window=$(probe window) || { echo 'BLOCKED: Cannot inspect Chrome windows.'; exit 2; }
if [ "$window" = no ]; then
  echo 'QUEUED: no personal Chrome window is open. Will not open one (that steals focus).'
  exit 3
fi
echo 'OK: Console unlocked and Chrome window found.'
