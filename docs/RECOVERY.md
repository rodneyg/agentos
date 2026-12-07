# Recovery

## Restore a known-good snapshot

On a live Mini, inspect `tools/safe_change.sh list`, then restore with `tools/safe_change.sh restore <snapshot>`. Snapshots contain code, not queue state. Verify the operating-loop heartbeat and run the offline regressions after recovery.

## Rebuild a Mini

1. Install a supported macOS version, Python 3, Bash, Git, and the clients for enabled lanes.
2. Clone this private repository into the configured agent-queue location. Create private runtime directories with owner-only permissions.
3. Copy `config/private.example.json` to ignored `config/private.local.json` and `config/private.example.env` to ignored `private.env`; enter only values required by enabled integrations.
4. Review each `launchd/` template, replace `__HOME__`, check every executable and secret path, then bootstrap services one at a time.
5. Run offline regressions before enabling dispatch. Verify service status and heartbeat after each launch.

## Local secret paths

An installation may need `~/.config/gcloud/application_default_credentials.json`, `~/.config/gh/hosts.yml`, Claude and Antigravity CLI authentication state, Google service credentials, Slack credentials, and private queue configuration. These files are machine-specific and excluded. Use provider login flows; never copy browser cookies.


See [PRIVATE_DATA.md](PRIVATE_DATA.md) for the private-file paths and schema templates.
