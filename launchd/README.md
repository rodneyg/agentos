# LaunchAgent templates

Templates use `__HOME__` for the installation home. Review service arguments, privacy placeholders, and referenced secret files before installation. Install one service at a time with `sed s#__HOME__#$HOME# launchd/<name>.plist.template > "$HOME/Library/LaunchAgents/<name>.plist" && launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/<name>.plist"`. Do not load an unreviewed template.
