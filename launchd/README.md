# LaunchAgent templates

Templates use `__HOME__` for the installation home. Review service arguments, privacy placeholders, and referenced secret files before installation. Install one service at a time with `sed s#__HOME__#$HOME# launchd/<name>.plist.template > "$HOME/Library/LaunchAgents/<name>.plist" && launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/<name>.plist"`. Do not load an unreviewed template.

## Schedule AgentOS routines

`org.agentos.routines.plist.template` runs `./agentos routines` and then one `./agentos run --once` pass at load and every five minutes. This creates tickets only for due pack routines, then processes at most one queued ticket per pass. It uses the generic `__AGENTOS_DIR__` placeholder and writes logs under `.agentos/logs/`.

From the AgentOS checkout, set `agentos_dir` to its absolute path, create the log and LaunchAgents directories, replace the placeholder, and bootstrap the result:

```sh
agentos_dir="$(pwd)"
mkdir -p "$agentos_dir/.agentos/logs" "$HOME/Library/LaunchAgents"
sed "s#__AGENTOS_DIR__#$agentos_dir#g" launchd/org.agentos.routines.plist.template \
  > "$HOME/Library/LaunchAgents/org.agentos.routines.plist"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/org.agentos.routines.plist"
```

The template is opt-in. The offline core test suite parses the plist and checks its schedule, command chain, generic paths, and log paths. Do not install it during migration shadow checks; keep the core clone, state directory, and launchd label separate from any existing AgentOS or queue installation.
