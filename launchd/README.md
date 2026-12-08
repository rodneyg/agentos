# LaunchAgent templates

Templates use `__HOME__` for the installation home. Review service arguments, privacy placeholders, and referenced secret files before installation. Install one service at a time with `sed s#__HOME__#$HOME# launchd/<name>.plist.template > "$HOME/Library/LaunchAgents/<name>.plist" && launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/<name>.plist"`. Do not load an unreviewed template.

## AgentOS core routine schedule

For an isolated AgentOS clone, copy `com.agentos.routines-and-run.plist.template` to a plist outside the repository, replace every `__AGENTOS_ROOT__` token with the absolute clone path, and review the rendered file before loading it. The job runs `./agentos routines` followed by `./agentos run --once` every five minutes and at login. Due routines create queued tickets, then one queued ticket can run; existing runner, approval, verification and resource gates still apply. Keep the clone and its `.agentos/` state separate from any live system. Validate template changes with `python3 -m unittest tests.test_launchd_template`.
