# Core vs pack

Written Dec 8, 2026. This splits AgentOS into a generic **core** anyone can run and a **pack** that holds everything specific to one person or team. The legacy tree is not moved or deleted in this change; it keeps working exactly as before and CI still runs it.

## New layout

| Path | What it is | Lines |
|---|---|---|
| `core/` plus `./agentos` | Generic runtime, stdlib only | 1,228 |
| `packs/example/` | Demo pack (GitHub digest with a fake send) | 120 |
| `tests/core/` | Core and pack tests, mock runner, no personal files | 293 |

| Core module | Job | Legacy source it generalizes |
|---|---|---|
| `core/ticketqueue.py` | File-based ticket queue, locked transitions | `dispatch_pass.py`, `ready/` `completed/` `failed/` folders |
| `core/dispatch.py` | Gate, claim, run, verify, stage outbound, record outcome | `dispatch_pass.py`, `headless.sh` |
| `core/lanes.py` | Lane caps, total cap, resource hold on memory pressure, load and free disk (swap is a hint) | `tools/capacity_guardian.py`, `tools/delegation_throttle.py`, throttle env caps |
| `core/breaker.py` | Per-lane outcome circuit breaker with half-open probe | `tools/lane_outcome_breaker.py` (live only), `tools/lane_breaker.py` |
| `core/approvals.py` | Fail-closed approval record, one fresh id per send, hash bound, single use | `tools/send_queue.py` approval ledger |
| `core/verify.py` | Done only with proof (PASS, FAIL, BLOCKED, EMPTY) | `tools/verify_gate.py`, `tools/proof_of_work.py` |
| `core/orchestrator.py` | Orchestrator registry and handoff snapshot | `tools/orchestrator_handoff.py`, `config/orchestrators.yaml` (live only) |
| `core/routines.py` | Interval routines that create tickets | launchd jobs, bot routines |
| `core/runners.py` | Codex CLI, Claude Code CLI, mock | `headless.sh`, `claude.sh`, `cloud.sh`, `gemini.sh` |
| `core/export.py` | Compatibility export of core state to the legacy Dashboard ledgers | `tools/verify_gate.py` (`task_states.tsv`), `tools/attempts.py` (`attempts.tsv`) |
| `core/pack.py` | Pack loader: playbooks, copy rules, targets, lanes, guards, actions | `playbooks/`, `tools/copy_gate.py`, `tools/presend_gate.py`, `config/policy_rules.json` |

## What belongs in a pack

- Playbooks (job boards, outreach, content) and ticket templates.
- Copy rules (banned phrases, no em dashes, length) and guards (suppression lists, domain caps, quiet hours, contact exclusions).
- Targets and allow lists. Real contacts and lead data live only in a private pack.
- Lane config (which lanes exist, caps, preferred runner).
- Actions: the only code that sends, posts or pays (Gmail, Slack, form submits).
- Routines, deadlines and handoff rules.

## Legacy inventory (main at 177d041)

Heuristic, from `python3 tools/core_pack_inventory.py 177d041`. **core** means generic mechanics with few personal references, **pack** means personal by name or purpose, **mixed** means a generic mechanism with personal rules baked in (these need surgery, not a move).

| Class | Files | Lines | Share |
|---|---|---|---|
| core | 235 | 40,121 | 16% |
| mixed | 291 | 121,764 | 48% |
| pack | 139 | 42,039 | 17% |
| tests | 352 | 45,658 | 18% |
| docs | 35 | 3,818 | 2% |
| total | 1052 | 253,400 | 100% |

Reading it plainly: about 16% of the legacy lines are already generic, about 17% are clearly personal, and about half are generic mechanisms with personal rules mixed in. The new `core/` reimplements the generic half of those mixed files in about 1,200 lines, so a new user never has to read the 120k mixed lines.

### Largest core files

| File | Lines |
|---|---|
| `tools/postmortem.py` | 2121 |
| `tools/grok_budget.py` | 1323 |
| `tools/attempts.py` | 1304 |
| `tools/pr_sweep.py` | 1292 |
| `tools/proof_of_work.py` | 1008 |
| `tools/codex_quota.py` | 947 |
| `tools/system_snapshot.py` | 855 |
| `tools/agent_health.py` | 832 |
| `tools/objectives.py` | 666 |
| `tools/disk_guard.py` | 657 |
| `tools/incident_log.py` | 631 |
| `tools/while_grok_away_hourly.py` | 579 |

### Largest mixed files

| File | Lines |
|---|---|
| `tools/operating_loop.py` | 3806 |
| `tools/headless_guard.py` | 3453 |
| `tools/results_report.py` | 3379 |
| `dispatch_pass.py` | 3089 |
| `agents/capabilities.json` | 2937 |
| `tools/capacity_guardian.py` | 2509 |
| `tools/needs_rodney_guard.py` | 2354 |
| `tools/google_outbox.py` | 2193 |
| `tools/chrome_reaper.py` | 1913 |
| `tools/opportunity_engine.py` | 1875 |
| `tools/completeness_audit.py` | 1839 |
| `tools/send_queue.py` | 1811 |

### Largest pack files

| File | Lines |
|---|---|
| `tools/overnight_topup.py` | 2323 |
| `tools/econ_supply.py` | 1759 |
| `tools/email_reply_sla.py` | 1623 |
| `tools/distribution_log.py` | 1434 |
| `tools/linkedin_reply_sla.py` | 1396 |
| `tools/apply_stager.py` | 1358 |
| `tools/apply_guard.py` | 1213 |
| `tools/bak-20261120-1658-chrome-reaper/chrome_reaper.py` | 1154 |
| `tools/apply_receipt_reconcile.py` | 1101 |
| `tools/econ_refresh.py` | 1044 |
| `tools/offered_slots.py` | 1015 |
| `tools/resume_tailor_gate.py` | 942 |

## Rules for what goes public

- `.gitignore` ignores every folder under `packs/` except `packs/example/`, so a private pack dropped in by mistake is not committed.
- Runtime state lives in `.agentos/` and `agentos.json` is local; both are ignored.
- Real recipients, contact lists, lead data, credentials and private playbooks never go in this repo. Keep them in a private pack repo and point `AGENTOS_PACK_DIR` at it.
