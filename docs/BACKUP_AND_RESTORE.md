# Backup and Restore (Agent OS on the Mac Mini)

Owner: Mini Ops. Created Dec 4 2026 for Rodney's directive (area 4): "Complete the automated backup system ...
Verify backups through an isolated restoration test. A private GitHub repository alone is not a complete backup
of our operating environment."

This is the one runbook for backups. It covers two layers that work together. Neither replaces the other.

| Layer | Tool | When (ET) | What | Where | Secrets |
|---|---|---|---|---|---|
| 1. Git mirror | tools/system_backup.py | 3:00 AM daily (com.exampleowner.agentqueue.system-backup) | Code, rules, docs, config, small state text, launchd plists. Full history, diffable | Private repo rodneyg/agent-system-backup (tags backup-YYYYMMDD-HHMM) | Excluded and scanned for (secret_scan + gitleaks). Details: runbooks/RESTORE_FROM_BACKUP.md |
| 2. Encrypted snapshot | tools/system_snapshot.py | 2:30 AM daily (com.exampleowner.agentqueue.system-snapshot), then an isolated restore test | Everything needed to bring the operating environment back, including runtime state and credentials | ~/Backups/agentos/<YYYYMMDD-HHMM>/ on the Mini and Drive "06 Agent OS and Operations/System Backups (encrypted)/<id>/" | Included, encrypted only |

## What layer 2 covers

- ~/agent-queue root files: TASKS.tsv, *_CAP files, AGENTS.md, TASK_RULES.md, LESSONS.md, LEARNING_LOG.md,
  ESCALATIONS.md, ledgers (send-queue, sent-ledger, needs-rodney, routing), shell entry points.
- Runtime state: agent-queue/state/** (delegation log, learning log, backup log, board op ledgers, postmortems,
  constraints, operating loop), dispatch/ (attempts.tsv, task_states.tsv and run records, one level deep).
- Task records: ticket metadata for ready, completed, parked, canceled, cancelled, held and failed (TASK.md,
  CHECKPOINT.md, ATTEMPTS.md, attempts.json, RESULT.md, VERIFIED.md, STATES.json and similar, 64 KB max each),
  tickets/, inbox/, tasks/, handoffs/, taskboard-recovery/, the newest Task Board export
  (state/taskboard/board-live-*.csv) plus board-snapshot.csv and cos_tasks.tsv.
- rules/, runbooks/, docs/, tools/, config/, agents/, objectives/, coordination/, templates/, playbooks/, style/,
  reports/, constraints/, known-good/, lab/ (no build output or browser profiles), muse-out/, WatchdogRunner.app.
- Logs: last 64 KB of every *.log in agent-queue, agent-queue/logs, agent-queue/dispatch and agent-queue/tools
  (stored under logs-tail/).
- launchd: every ~/Library/LaunchAgents/com.exampleowner.* plist, including disabled ones; system/launchctl-list.txt
  (what was loaded); system/crontab.txt (no crontab on Dec 4 2026); brew formula and cask lists; sw_vers.
- Bot config and memory: ~/.codex (AGENTS.md, config.toml, high.config.toml, version.json, skills, memories and goals
  databases as SQL dumps), ~/.claude (CLAUDE.md, settings, skills, every projects/*/memory note), ~/.gemini/config,
  ~/.local/bin scripts, ~/.config/gh/config.yml, ~/.config/configstore.
- Organisational knowledge in ~/Work (LEARNING_LOG.md, which agent-queue/LEARNING_LOG.md links to, Agents, Jobs,
  Products, Content, Income-Experiments, offer sites; files up to 5 MB, no media, no .git).
- Symlinks: every link met is listed in system/symlinks.tsv (link, target); a link to a regular file inside the home
  folder is stored with the target's content at the link path.
- Credentials, in the separate secrets archive: ~/.config/rclone/rclone.conf (under an active incident, COS-285;
  encrypted only), ~/.config/gh/hosts.yml, ~/.config/*.env, ~/.config/safedose current keys, ~/.config/stripe/config.toml,
  ~/.config/vouch/stats_token, ~/.codex/auth.json, agent-queue/.stripe-api-key and any other *.env two levels deep.

## What is deliberately left out

- Bulk ticket output (ready/ and completed/ hold about 6 GB of worktrees and build output; it is reproducible from
  GitHub and the ticket TASK.md files that are kept).
- Caches, browser profiles and cookies (.bp, Default, profiles), node_modules, __pycache__, build output, media files,
  *.bak / *.pre-* / *.snap.* copies, ALERT-* flags (runtime only), SQLite databases other than the Codex memory and
  goals dumps (Codex thread history is 5.6 GB and session logs are disposable), Claude session transcripts.
- ~/Work/Archive (759 MB of retired material, already moved out of active use).
- Saved third party web pages in the agent-queue root (*.html, including sp.html from COS-309).
- Rotated credentials (*.old.*), state/tranco-top-1m.csv and state/discovery-dirs.json (public, re-downloadable),
  older dated board-live exports, postmortems.jsonl.* copies.
- Muse is the Meta desktop app; its settings live in the app and its sign in, not on disk in a form worth keeping.
  Its drafts in agent-queue/muse-out are kept.
- Any file over 25 MB (logged as too-large in the manifest's skipped counts).

## Encryption

- Each snapshot has two archives: `agentos-<id>.main.tar.zst.gpg` and `agentos-<id>.secrets.tar.zst.gpg`.
- Pipeline: files are read into memory, hashed (sha256) and streamed tar -> zstd -9 -> gpg --symmetric
  (AES256, iterated and salted SHA512 S2K, 65011712 rounds). No plaintext is ever written to disk.
- Passphrase: random 36 byte value created by `system_snapshot.py init-key`, stored only in the Mini's login
  Keychain as a generic password, service `agentos-backup-key`, account `agentos-backup`. The tool reads it with
  /usr/bin/security and hands it to gpg on a private pipe (never argv, never printed, never in git or Drive).
- ESCROW (needs Rodney): if the Mini is lost, the Keychain copy is lost with it and the Drive copies cannot be
  opened. Rodney must copy the passphrase once into his password manager (Keychain Access on the Mini, search
  "AgentOS backup encryption passphrase", Show password). Agents never read or move it.
- Each archive ends with MANIFEST.tsv (path, bytes, sha256, mode). manifest.json next to the archives holds the
  archive sha256 and md5, byte counts, file counts, coverage by area and skipped counts. It never lists file paths
  or values.

## Rotation and retention

- The newest 14 snapshots stay in ~/Backups/agentos/. Older ones are moved to ~/Backups/agentos/archive/ (never
  deleted). Expect about 1 to 2 GB a month in archive/; Mini Ops decides when to prune with Rodney's OK.
- Drive: `rclone copy` (never sync, never delete) into a dated folder, then `rclone check --one-way` (md5).
  Remote: rclone `gdrive` with --drive-root-folder-id set to the folder that docs/drive_filing_map.json lists for
  kind "system backup" (also in rules/DRIVE_FILING_RULE.md), so the filing map stays the one source of truth.
- Results go to state/backup_log.tsv (status snapshot-ok, snapshot-failed, restore-test-pass, restore-test-FAIL)
  and state/backup_restore_tests.jsonl. Failures raise ALERT-SNAPSHOT-FAILED through tools/raise_alert.py.

## Isolated restore test (runs every night after the snapshot)

`python3 ~/agent-queue/tools/system_snapshot.py verify-restore [--snapshot ~/Backups/agentos/<id>]`

The whole test runs in a child process under `sandbox-exec`: it may read, but it may write only inside its own
fresh /private/tmp/agentos-restore-<id>-XXXX dir (mode 700, own GNUPGHOME), and it has no network.
1. sha256 of both encrypted archives against manifest.json.
2. Decrypts the main archive into <restore dir>/home and checks every file against MANIFEST.tsv.
3. Decrypts the secrets archive in memory only and checks every sha256; nothing is written.
4. Required paths exist (TASKS.tsv, caps, delegation and learning logs, LEARNING_LOG.md, rules, this runbook, the
   snapshot and backup tools, launchd plists, Codex config, crontab, launchctl and symlink listings).
5. Every restored TSV parses; key TSVs have rows. Every restored plist passes plutil -lint. Every restored python
   file compiles (with the Homebrew python for the few tools that need it).
6. Key tools run `--help` from the restored tree with HOME and AGENT_QUEUE pointed at the restored tree.
7. Isolation proof: a write into live agent-queue/state from inside the sandbox must be refused.
8. Live untouched: guaranteed by the sandbox (step 7). The parent also fingerprints live launchd plists, rules,
   runbooks, caps, Codex and rclone config before and after and reports any change; on a busy night other agents
   edit rules while the test runs, so a change there is reported, not treated as a failure.
The result is in RESTORE_TEST_RESULT.json in the restore dir. macOS clears /private/tmp on its own.

## Manual commands

- Snapshot now: `python3 ~/agent-queue/tools/system_snapshot.py run --verify` (add --no-upload to stay local).
- See what would be included: `python3 ~/agent-queue/tools/system_snapshot.py run --dry-run`.
- Restore the main archive somewhere safe: `python3 ~/agent-queue/tools/system_snapshot.py restore --snapshot
  ~/Backups/agentos/<id> --dest /tmp/agentos-restore`.
- Restore credentials (real recovery only, Rodney's OK): `system_snapshot.py restore-secrets --snapshot ... --dest ...`.
- Without the tool (fresh Mac, gpg and zstd from Homebrew, passphrase from the escrow copy):
  `gpg -d agentos-<id>.main.tar.zst.gpg | zstd -d | tar -x -C /path/to/new/home`
- Fresh Mac recovery order: install Homebrew and the formulae in system/brew-formulae.txt; restore main into $HOME;
  restore secrets (chmod 600); re-run `system_snapshot.py init-key` only if the old passphrase is not being reused;
  `launchctl bootstrap gui/$(id -u)` each plist listed in system/launchctl-list.txt; re-sign in apps that keep their
  own login (Chrome profiles, Claude, Muse, Codex if auth.json was rotated). Then run the restore test.

## Change log

- 2026-12-04: layer 2 added (system_snapshot.py, 2:30 AM job, Drive copy, nightly isolated restore test).

## When the 3 AM secret scan fails

The git mirror scans every staged file (secret_scan patterns, then gitleaks) and aborts before the push on any hit.
The values are never printed: the log shows path, line and pattern name only (first 20 of N).

- Find it: `grep secret-scan dispatch/system-backup.log`, or run `python3 tools/system_backup.py --dry-run --no-alert`.
- Dec 5 2026 case: 416 hits, all under `state/batches/<id>/shared/<project>/`. Batch runs clone whole product repos
  there (Safe, SafeDose, vouch, agent-os). Those repos have their own remotes, so they are not mirrored: the pattern
  `state/batches/*/shared/*` is built into `BUILTIN_EXCLUDE`. Batch metadata beside them (manifest.json, state.json,
  leader.log) is still backed up. The hits were test fixtures, doc placeholders, a public Firebase web key and one
  made-up `ghp_` test string. No stored credential was found.
- Real secret in a tracked file: move it to the gitignored secrets store, keep a `.bak` outside the backup tree, and
  flag it for rotation (rotation is the owner's call). Do not allowlist it.
- Confirmed fake test data only: add an exact `path:line` entry to `config/backup_scan_allowlist.txt` with a comment
  saying why. No wildcards, no directories.
- Guard: `python3 tools/test_system_backup_scan.py` checks the exclusion, that the allowlist stays narrow, that the
  allowlisted `ghp_` string fails GitHub's token checksum, that a planted token is still caught, and that the live
  tree scans clean.
