#!/bin/bash
# One Terminal step for Agent User (t1113u / t1122u, approved by Rodney).
# Run in Terminal.app on the Mini, with no backticks:
#   bash ~/agent-queue/handoffs/agentuser/enable_agentuser_session.sh
#
# This script:
#  1. Sets a simple, easy-to-type password for agentuser and updates the
#     LastPass entry "Mac Mini - agentuser". The password is never printed.
#  2. Turns on Screen Sharing for agentuser and exampleowner only (keeps
#     the existing access group; does not open it to all users). Prefers the
#     screensharingd service, not full Remote Management.
#  3. Ensures agentuser's home folder exists.
#  4. Installs a job runner LaunchAgent in agentuser's GUI session. It only
#     runs scripts that exampleowner drops in /Users/Shared/agentuser/jobs.
#
# Does not sign agentuser into Google, Workday, or LastPass, and does not
# change FileVault or grant TCC prompts (those stay in agentuser's session).
set -euo pipefail
set +x
export LPASS_DISABLE_PINENTRY=1
export PATH="/opt/homebrew/bin:/usr/sbin:/usr/bin:/bin:$PATH"

NAME="agentuser"
FULL="Agent User"
LPASS_NAME="Mac Mini - agentuser"
LPASS_BIN="${LPASS_BIN:-/opt/homebrew/bin/lpass}"
SS_PLIST="/System/Library/LaunchDaemons/com.apple.screensharing.plist"
HOME_M="/Users/agentuser"
SH="/Users/Shared/agentuser"

die() { echo "ERROR: $*" >&2; exit 1; }

if [[ ! -t 0 || ! -t 1 ]]; then
  die "run this directly in Terminal.app, with no backticks around the command."
fi

id "$NAME" >/dev/null 2>&1 || die "$NAME does not exist"
if dseditgroup -o checkmember -m "$NAME" admin 2>/dev/null | grep -q '^yes'; then
  die "$NAME is an admin. That was not requested. Stop and review."
fi
command -v "$LPASS_BIN" >/dev/null || die "LastPass CLI is not at $LPASS_BIN"
if ! "$LPASS_BIN" status -q 2>/dev/null; then
  echo "LastPass CLI is not logged in."
  echo "In this same Terminal window run:"
  echo "  LPASS_DISABLE_PINENTRY=1 $LPASS_BIN login --trust contact-65c7aa04@example.com"
  echo "Then run this script again."
  exit 2
fi

PASS=""
cleanup() {
  if [[ -n "${PASS:-}" ]]; then
    PASS="$(dd if=/dev/urandom bs=32 count=1 2>/dev/null | base64 | tr -d '\n' || true)"
  fi
  PASS=""
  unset PASS
}
trap cleanup EXIT

# Two common words (title case) plus 3 digits. No 0/O, 1/l/I or other
# ambiguous characters, so it is easy to type from the MacBook.
PASS="$(/usr/bin/python3 -c '
import secrets
words = [
    "amber","beach","bread","brick","candy","cedar","charm","crane",
    "dance","earth","farm","fern","flag","garden","grape","grass",
    "green","happy","herb","hunt","jade","jazz","jump","karma",
    "keen","mask","maze","nest","park","peach","pear","quest",
    "ranch","safe","sage","sand","scarf","seed","shade","shark",
    "shed","shrub","snap","spare","spark","spend","stamp","star",
    "steam","stem","step","straw","stream","sunny","surf","swamp",
    "swan","tank","tape","tart","tent","trade","tram","trap",
    "tray","tree","trend","tuba","tuna","turf","turn","vase",
    "vast","verb","vest","wafer","wage","wave","west","wheat",
    "yard","yarn","year","yell","zebra","zest",
]
a, b = secrets.choice(words), secrets.choice(words)
while b == a:
    b = secrets.choice(words)
digits = "".join(secrets.choice("23456789") for _ in range(3))
print(a.title() + b.title() + digits)
')"
[[ -n "$PASS" && ${#PASS} -ge 10 ]] || die "failed to generate a simple password."

echo "Saving the new password to LastPass as '$LPASS_NAME' (not printed)."
printf '%s\n' "$PASS" | "$LPASS_BIN" edit --sync=now --non-interactive --password "$LPASS_NAME"
stored="$("$LPASS_BIN" show --sync=now --password "$LPASS_NAME")"
if [[ "$stored" != "$PASS" ]]; then
  unset stored
  die "LastPass entry '$LPASS_NAME' did not update. The macOS password was not changed."
fi
unset stored
# Keep the username field accurate without printing the secret.
printf 'agentuser\n' | "$LPASS_BIN" edit --sync=now --non-interactive --username "$LPASS_NAME" >/dev/null
echo "LastPass entry updated."

echo "sudo will ask for your Mac admin password once."
sudo -v

echo "Setting the agentuser login password from the LastPass value."
sudo /usr/sbin/sysadminctl -resetPasswordFor "$NAME" -newPassword "$PASS"
cleanup
trap - EXIT

# Screen Sharing: specified users only. Do not enable all-users access,
# and do not activate full Remote Management (ARD) unless it is already
# the service in use. Prefer screensharingd.
echo "Enabling Screen Sharing for agentuser and exampleowner only."
sudo dseditgroup -o edit -a exampleowner -t user com.apple.access_screensharing
sudo dseditgroup -o edit -a agentuser -t user com.apple.access_screensharing
sudo defaults write /Library/Preferences/com.apple.RemoteManagement ScreenSharingOn -bool true
# Allow a second GUI session (virtual display) while Rodney stays on the console.
sudo defaults write /Library/Preferences/.GlobalPreferences MultipleSessionEnabled -bool true
sudo launchctl enable system/com.apple.screensharing
if ! sudo launchctl print system/com.apple.screensharing >/dev/null 2>&1; then
  sudo launchctl bootstrap system "$SS_PLIST"
fi
sudo launchctl kickstart -k system/com.apple.screensharing >/dev/null 2>&1 || true

sudo createhomedir -c -u "$NAME" >/dev/null 2>&1 || true
[[ -d "$HOME_M" ]] || die "home folder was not created at $HOME_M"

sudo mkdir -p "$SH/jobs" "$SH/out"
sudo chown exampleowner:staff "$SH" "$SH/jobs"
sudo chmod 755 "$SH" "$SH/jobs"
sudo chown agentuser:staff "$SH/out"
sudo chmod 755 "$SH/out"
sudo tee "$SH/runner.sh" >/dev/null <<'RUN'
#!/bin/bash
# Runs inside agentuser's GUI session. Executes each new job script once, logs output.
J=/Users/Shared/agentuser/jobs; O=/Users/Shared/agentuser/out
echo "runner up $(date '+%F %T') user=$(id -un)" >> "$O/runner.log"
while true; do
  for f in "$J"/*.sh; do
    [ -f "$f" ] || continue
    n=$(basename "$f" .sh); [ -e "$O/$n.done" ] && continue
    : > "$O/$n.started"; /bin/bash "$f" > "$O/$n.log" 2>&1; echo "rc=$?" > "$O/$n.done"
  done
  sleep 2
done
RUN
sudo chown exampleowner:staff "$SH/runner.sh"
sudo chmod 755 "$SH/runner.sh"
sudo -u agentuser mkdir -p "$HOME_M/Library/LaunchAgents"
sudo -u agentuser tee "$HOME_M/Library/LaunchAgents/com.example.agentuser.runner.plist" >/dev/null <<'PL'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>com.example.agentuser.runner</string>
<key>ProgramArguments</key><array><string>/bin/bash</string><string>/Users/Shared/agentuser/runner.sh</string></array>
<key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
<key>LimitLoadToSessionType</key><string>Aqua</string>
</dict></plist>
PL

echo "----- checks -----"
if dseditgroup -o checkmember -m agentuser com.apple.access_screensharing 2>/dev/null | grep -q 'yes'; then
  echo "access group: agentuser is a member"
else
  die "agentuser is not in com.apple.access_screensharing"
fi
if dseditgroup -o checkmember -m exampleowner com.apple.access_screensharing 2>/dev/null | grep -q 'yes'; then
  echo "access group: exampleowner is still a member"
else
  die "exampleowner was dropped from com.apple.access_screensharing"
fi
if nc -z -G 2 127.0.0.1 5900 2>/dev/null; then
  echo "port 5900: listening on this Mac"
else
  echo "port 5900: not listening yet (System Settings toggle may still be needed)"
fi
if "$LPASS_BIN" show --sync=now --name "$LPASS_NAME" >/dev/null 2>&1; then
  echo "LastPass: entry '$LPASS_NAME' is present (password not printed)"
else
  die "LastPass entry '$LPASS_NAME' is missing after the update"
fi

echo "OK: agentuser password was reset and stored in LastPass as '$LPASS_NAME'."
echo "OK: Screen Sharing is enabled for agentuser and exampleowner only."
echo "OK: home folder and job runner are in place."
echo "Not signed into Google, Workday, or LastPass inside that account, and not added to FileVault."
echo
echo "Next, on the MacBook (not this Mini):"
echo "  1. Open Finder, choose Go > Connect to Server, and enter vnc://192.168.1.132"
echo "     (or open Screen Sharing from /System/Applications/Utilities)."
echo "  2. Sign in as agentuser. The password is in LastPass, entry '$LPASS_NAME'."
echo "  3. If it offers 'Log in to a virtual display' or 'Log in as a different user', pick that."
echo "     Do not control Rodney's current screen."
echo "  4. In the agentuser window, click Allow on Accessibility and Screen Recording prompts."
echo "  5. Tell Grok Bot you are connected, and the isolation tests will start."
echo
echo "If Connect to Server still fails, open System Settings > General > Sharing on this Mini,"
echo "turn Screen Sharing On, set access to 'Only these users', and make sure both"
echo "Example Owner Jr and Agent User are in that list. That is the only GUI toggle."
