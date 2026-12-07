#!/bin/bash
# Install the low-priority Slack retention sweep (Rodney t1409u).
# Deletes the system's own Slack messages after the bot-side TTL.
# Idempotent; --print writes the plist to stdout only.
QUEUE="${AQ_ROOT:-$HOME/agent-queue}"
LABEL="com.exampleowner.agentqueue.slack-retention"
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
    <string>$QUEUE/tools/slack_retention.py</string>
    <string>--queue</string>
    <string>$QUEUE</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>AGENT_QUEUE</key><string>$QUEUE</string>
    <key>HOME</key><string>$HOME</string>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin</string>
    <key>TZ</key><string>America/Detroit</string>
  </dict>
  <key>StartInterval</key><integer>900</integer>
  <key>RunAtLoad</key><false/>
  <key>Nice</key><integer>15</integer>
  <key>LowPriorityIO</key><true/>
  <key>WorkingDirectory</key><string>$QUEUE</string>
  <key>StandardOutPath</key><string>$QUEUE/slack-retention.stdout.log</string>
  <key>StandardErrorPath</key><string>$QUEUE/slack-retention.stderr.log</string>
</dict>
</plist>
EOF
}
if [[ "$1" == "--print" ]]; then render; exit 0; fi
mkdir -p "$(dirname "$PLIST")"
render > "$PLIST.tmp" && plutil -lint "$PLIST.tmp" >/dev/null && mv "$PLIST.tmp" "$PLIST"
# Keep a copy next to the other agent-queue plists.
mkdir -p "$QUEUE/tools/launchd"
cp "$PLIST" "$QUEUE/tools/launchd/$LABEL.plist"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null
launchctl bootstrap "gui/$(id -u)" "$PLIST"
launchctl print "gui/$(id -u)/$LABEL" >/dev/null && echo "installed $LABEL"
