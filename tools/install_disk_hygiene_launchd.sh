#!/bin/bash
# Install the launchd job that runs tools/disk_hygiene.py cron every 30 minutes (Rodney t1394u, PM-005).
# sweep (finished-job rebuildable output + scratch), retention (logs, imsg tmp copies, old media),
# growth-check (Slack #alerts). Idempotent; --print writes the plist to stdout only.
QUEUE="${AQ_ROOT:-$HOME/agent-queue}"
LABEL="com.exampleowner.agentqueue.disk-hygiene"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
render() {
cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>$QUEUE/tools/disk_hygiene.py</string>
    <string>cron</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>AGENT_QUEUE</key><string>$QUEUE</string>
    <key>HOME</key><string>$HOME</string>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin</string>
    <key>TZ</key><string>America/Detroit</string>
  </dict>
  <key>StartInterval</key><integer>1800</integer>
  <key>RunAtLoad</key><true/>
  <key>Nice</key><integer>15</integer>
  <key>LowPriorityIO</key><true/>
  <key>WorkingDirectory</key><string>$QUEUE</string>
  <key>StandardOutPath</key><string>$QUEUE/state/disk-hygiene.launchd.log</string>
  <key>StandardErrorPath</key><string>$QUEUE/state/disk-hygiene.launchd.log</string>
</dict>
</plist>
EOF
}
if [[ "$1" == "--print" ]]; then render; exit 0; fi
mkdir -p "$(dirname "$PLIST")"
render > "$PLIST.tmp" && plutil -lint "$PLIST.tmp" >/dev/null && mv "$PLIST.tmp" "$PLIST"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null
launchctl bootstrap "gui/$(id -u)" "$PLIST"
launchctl print "gui/$(id -u)/$LABEL" >/dev/null && echo "installed $LABEL"
