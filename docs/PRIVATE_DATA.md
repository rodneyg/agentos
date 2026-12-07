# Private data on a Mini

This repository contains schema templates only. Keep runtime values outside Git under `$AQ_ROOT`:

| Path | Contents | Recreate |
|---|---|---|
| `config/private.local.json` | Private policy overrides. Only `load_rules()` in `tools/policy.py` reads it (path override: `AQ_PRIVATE_CONFIG`), and it takes only `always_block_names`, `always_block_orgs`, `interview_hold`, `outreach_extra_exclude`, `bcc_only_names`, `blackout_windows` and `scheduled_send`. No reply tool reads it, and no tool reads the other keys in the example file | Copy `config/private.example.json`, then restore approved values from the existing private source of truth |
| `config/private.env` | Owner contact values for local workflows | Copy `config/private.example.env`, then restore approved values from the existing private source of truth |
| `profile.env` | Local profile settings, when needed | Recreate locally from the approved profile source; never commit |
| `config/policy_rules.json` | Sanitized baseline policy | Restore from this repository |
| `THREAD_ID` file in the relay task folder (`TASK_DIR`) | ChatGPT thread id for the delegation-learnings relay, read by `tools/chatgpt_relay_post.mjs`. The script reads only this file; it does not read a `CHATGPT_RELAY_THREAD_ID` environment variable. Without the file it falls back to the default thread id written in the script | Write it in the task folder; never commit a live thread id |
| `AGENT_MEMORY_ALLOWED_PHONES` environment variable | Optional comma-separated allowlist of agent phone numbers used by `tools/agent_memory_sync.py` when scrubbing snapshots. Default empty | Set in the environment; never commit real numbers |

Set restrictive file permissions (`chmod 600`) on private values. The example files contain placeholders only.
