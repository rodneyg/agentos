# Migration plan: running the live Mini on the new core

Status: **plan only, nothing switched.** Written Dec 8, 2026. The live system (`~/agent-queue` on the Mac Mini, its launchd jobs and the Dashboard) keeps running unchanged until every check below passes and the owner says go.

## Goal

The owner's day does not change. The same tickets, approvals and reports keep flowing, but the engine underneath is the public `core/` plus a private pack, so the public repo stops carrying personal code.

## Where the private pack lives

- A private repo (for example `agentos-pack-private`) cloned to `~/agent-queue/packs/rodney`, or anywhere outside this public repo with `AGENTOS_PACK_DIR` pointing at it.
- It is never pushed to the public repo. `.gitignore` here already ignores every `packs/*` folder except `packs/example/`, and CI's secret scan stays on.
- Credentials stay where they are today (keychain, `private.local.json`, connector sign-ins). The pack reads them at run time and never copies them.

## What moves into the private pack

| Pack piece | Comes from (legacy) |
|---|---|
| `playbooks/` | `playbooks/*.md`, `templates/*`, job board and outreach playbooks |
| `pack.json` copy rules | `tools/copy_gate.py` rules, the no em dash rule, banned phrases |
| `guards.py` | `tools/presend_gate.py`, suppression, relationship and contact exclusion lists, domain caps, holiday deferral, commitment and privacy blocks from `tools/send_queue.py` |
| `targets.json` and private data | contact lists, lead data, active interview list (private only) |
| `actions.py` | Gmail send and Sent-folder proof (`tools/gmail_sent_verify.py`), Slack, form submits |
| `pack.json` lanes | lane caps and preferred runners from the throttle env (local, Claude, Gemini, cloud caps) |
| `pack.json` routines | launchd schedules and exported bot routines (`state/grokbot_routines.json`) |
| `pack.json` deadlines and handoff rules | standing constraints and deadlines from the orchestrator handoff |

The **mixed** files in `docs/CORE_VS_PACK.md` (about 122k lines) are the real work: each one is split into a generic call into `core/` plus a pack hook. Do it one module at a time, biggest risk first: `tools/send_queue.py`, `dispatch_pass.py`, `tools/verify_gate.py`, `tools/capacity_guardian.py`, `tools/operating_loop.py`.

## Gaps to close in core before a switch

1. Gmail and other real senders as pack actions that return provider proof (message id), not a file.
2. A per-recipient and per-day duplicate guard in `core/approvals.py` (the legacy ledger has it).
3. Provider-outage breaker by log text (legacy `tools/lane_breaker.py`) next to the outcome breaker.
4. Gemini (Antigravity) and Codex Cloud CLI adapters now exist behind `core.runners.run`. They are opt-in runner names (`gemini` / `antigravity` and `codex_cloud` / `cloud`), separate from local `auto` selection. The default adapters call `agy -p` and `codex cloud exec --attempts 1`; runner argv can be overridden in config. CI exercises both adapters with fake executables and does not need credentials or network access. A successful CLI exit is still subject to the normal RESULT.json verifier. Cloud work requires the Codex CLI's configured cloud environment and may create a remote task, so offline CI never launches it.
5. A launchd template that runs `./agentos routines` and `./agentos run` on a schedule.
6. Dashboard read path from `.agentos/` (or a compatibility export to the legacy state files).

## Side-by-side check (required before any switch)

Run the new core in **shadow mode** on the Mini for at least 7 days, with these limits:

- Separate clone (for example `~/agentos-split`), separate state dir, its own launchd label. It never touches `~/agent-queue`, its jobs or the Dashboard.
- Shadow runs use the mock runner or a dry-run action, so **nothing is sent, posted or submitted**. Every outbound item stops at the approval ledger.
- Counts against the same Mini load cap: at most one shadow job at a time, and it waits while memory pressure is warn or critical, the 1-minute load is 12 or more, or free disk is under 50 GB (standing rule, Dec 7). Static swap used is a hint only.

Each day compare the two systems on the same input tickets:

| Check | Pass bar |
|---|---|
| Ticket routing (lane and runner chosen) | same as live on at least 95% of tickets, every difference explained |
| Verification verdicts | no ticket marked PASS by core that live marked FAIL, BLOCKED or EMPTY |
| Outbound staged for approval | same items, same recipients, same block reasons; zero items that live would block |
| Guards | every live send-blocking exit code (duplicate, suppression, privacy, domain cap, holiday, commitment, contact exclusion) reproduced by a pack guard test |
| Breaker and resource hold | trips at the same points on a replay of the last 7 days of attempts |
| Handoff snapshot | contains every open ticket, pending approval, deadline and standing rule the live handoff has |
| Load | shadow never runs while pressure is not normal, load is 12 or more, or free disk is under 50 GB, and never pushes the local job count over the cap |

## Switch steps (only after the owner approves)

1. Back up `~/agent-queue` state and launchd plists (copy, do not move).
2. Pause the legacy dispatcher with its own pause switch, not by unloading jobs.
3. Load the new launchd label pointed at the private pack, with real actions enabled.
4. Watch one full day of reports and the approval ledger.
5. Rollback: unload the new label and resume the legacy dispatcher. Legacy state is untouched, so rollback is one step.

Nothing in this document has been executed.
