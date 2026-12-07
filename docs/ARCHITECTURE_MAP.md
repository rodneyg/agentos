# Agent OS architecture map: stores, owners, writers, readers, canonical source

Written Dec 4 2026, 7:55 PM ET, for Rodney's 7:35 PM directive (area 2, architectural consistency; area 3,
learning and resourcefulness). Covers everything added on Dec 4 and maps it onto the pre-existing Agent OS
(objectives, attempts, verification, postmortem and Reflexion learning, Task Board, capabilities).
Paths are relative to `~/agent-queue` unless noted. Exported to `rodneyg/agent-os` as `docs/ARCHITECTURE_MAP.md`.

Rule of the map: one fact has one canonical store. Everything else is a VIEW (rebuilt from the canonical store),
a FEED (an input that an adapter promotes into the canonical store) or DEPRECATED (kept, read-only, with a pointer).
Do not add a new store for a fact that already has a row here. Add a column, a view or a feed instead.

## 1. Canonical stores by fact

| Fact | Canonical store | Owner (only writer) | Other writers (through the owner) | Main readers |
|---|---|---|---|---|
| Goals and their progress | `objectives/*.json` | `tools/objectives.py` | cloud_fill.py | operating_loop, cloud_fill, morning report |
| Queue ticket and its attempts | T-* folder (`TASK.md`, `LANE`, `RESULT.md`, `attempts.json`, `ATTEMPTS.md`) + `dispatch/launched.tsv` | `dispatch_pass.py` (claim, launch) and `tools/attempts.py` (retry, requeue) | self_recovery.py (rename-only requeue, LANE.original kept), session_batch.py (shared session, per-ticket ledger) | verify_gate, docs_index, self_recovery, health_sweep |
| Ticket index | `docs/TASK_INDEX.tsv` (VIEW of the T-* folders) | `tools/docs_index.py` | none | taskboard_drift, board_task_update, gen_agents_md |
| "Is it done?" verdict | verify gate result in the ticket + `tools/proof_of_work.py` evidence in `state/proof/` | `tools/verify_gate.py` (tickets), `tools/proof_of_work.py` via `delegation_log.py update` (delegations) | none | attempts, postmortem.evaluate_trial, delegation_log |
| Delegation to a bot or tool outside the dispatcher (Chief of Staff, executors, Instinct, Dots, Codex Cloud, Claude Code, connectors) | `state/delegation_log.tsv` (append-only revisions) | `tools/delegation_log.py` | self_recovery.py, work_feeder.py, incident_log.py (link column), overload_experiment.py | reliability_report, taskboard_drift, route_advisor, learning_bridge, Notion mirror |
| Lessons (what to do next time, proven paths, failed routes) | `state/postmortems.jsonl` lesson rows (`generalized_rule`) | `tools/postmortem.py` | learning_bridge.py (feeds below), attempts.py, operating_loop, needs_rodney_guard | dispatch_pass preaction (TASK.md), route_lane, capability_routes, needs_rodney_guard, attempts, route_advisor, self_recovery ladder |
| Incident narrative (5 fields: root cause, prior attempts, new fix, confidence, verification) | `state/learning_log.tsv` | `tools/incident_log.py` | none | incident_log history/patterns, learning_bridge (promotes verified rows to lessons) |
| Routine decisions made without asking (ESCALATION_SEVERITY_RULE) | `state/decision_log.tsv` | any bot, one line per decision (date_et, bot, decision, why, undo) | overload_experiment.py | digest, incident_log prior search |
| Automated policy gate decisions | `state/policy-decisions.tsv` | `tools/policy.py` | none | policy audits |
| Escalations to Rodney | `#needs-rodney` via `tools/needs_rodney_guard.py` (+ `ESCALATIONS.md`, `needs-rodney.tsv`) | needs_rodney_guard.py | reliability_report.py, raise_alert.py | Rodney, morning report |
| Capabilities and routes | `CAPABILITIES.tsv` (registry) rendered to `docs/CAPABILITIES.md` (VIEW plus the CURATED routes block, canonical for routes) | `tools/capabilities.py`, `render_capabilities_md.py`; routes block by hand | refresh_capabilities.py | capability_routes, needs_rodney_guard, onboarding_sync |
| Per-approach effort, reliability, recovery | `state/approach_scores.json` (VIEW, rebuild with `route_advisor.py scores --write`) | `tools/route_advisor.py` | none | Chief of Staff, reliability review |
| Recurring audits and checks | `config/audit_schedule.yaml` (AUDIT_CADENCE_RULE) | `tools/run_audits.py` stages tickets | health_sweep registered there | run_audits, gen_agents_md |
| Live health and severe alerting | `state/health-sweep/` | `tools/health_sweep.py` (15 min) | any bot can drop a JSON item in `state/health-sweep/inbox/`; folds every `ALERT-*.flag` | Rodney only for the 5 severe conditions |
| Self-recovery incidents | `state/self_recovery/incidents.json` (operational state) | `tools/self_recovery.py` | none | self_recovery only |
| Task Board | Board Sheet = VIEW of `state/taskboard/cos_tasks.tsv` + `docs/TASK_INDEX.tsv` + `state/delegation_log.tsv` (TASK_BOARD_SYNC_RULE, BOARD_STATUS_MAPPING) | `google_outbox` drain of `pending-board-update.tsv` (board_task_update.py enqueues) | many lanes enqueue | taskboard_drift (drift check), Rodney |
| Access register | `state/access_register.csv` (people), `state/bot_access_register.csv` (bots) | by hand under ADAPTIVE_SECURITY_RULE | onboarding_sync reads | action_log_check, offboard_check |
| Onboarding docs | Google Docs rendered from `docs/onboarding/*.md` + live facts | `tools/onboarding_sync.py` | none | new people, agents |
| Future wants | Notion Future Plans page (FUTURE_PLANS_RULE) | any bot | none | Chief of Staff |
| Standing behavior rules | `rules/*.md` + `TASK_RULES.md`, compiled into `AGENTS.md` by `tools/gen_agents_md.py` | rule authors with a `.bak` first | none | every lane |

## 2. Dec 4 additions mapped to the pre-existing system

| Dec 4 item | Maps onto | Status after this review |
|---|---|---|
| Delegation log (`delegation_log.py`, Notion mirror) | Attempts cover dispatcher tickets; the delegation log covers handoffs outside the dispatcher | Kept canonical for delegations. For T-* tickets it is an index row (must name the T-id); the ticket folder and attempts.json stay canonical for execution. route_advisor counts only finished rows, so a ticket is not double counted |
| Hit and miss log (`hitmiss_log.py`, `state/hitmiss.jsonl`) | Postmortem lessons with success/failure counts | Now a FEED. learning_bridge promotes every hit or miss into a lesson row (`rule: <rule>` loop key, counts accumulate) |
| Post-incident learning (`incident_log.py`, `state/learning_log.tsv`) | Postmortem entries (also an incident record) | Kept canonical for the 5-field narrative. Verified rows with keywords are promoted to lessons by learning_bridge; incident_log already searches postmortems for prior attempts |
| Self-recovery (`self_recovery.py`, ladders) | attempts.py retries (repo tasks) and needs_rodney_guard escalation | Boundary: attempts.py owns repo RUN_FAILED retries; self_recovery owns BLOCKED, non-repo RUN_FAILED, unparsed, dead PID and watched external jobs. Its ladder is now ordered by route_advisor from lessons; its `lessons.jsonl` is a FEED bridged into postmortems |
| Proof-of-work gate | verify_gate | Extends verify_gate to delegation rows; same "evaluator, not the actor's word" principle as Reflexion t1807u |
| Decision log | policy-decisions.tsv (automatic gates) | Different fact (human-style judgment calls vs automatic gate verdicts). Both kept |
| Audit schedule (`run_audits.py`) | Launchd watchdogs | Single registry for recurring audits. Health sweep is registered there |
| Health sweep | needs_rodney_guard, raise_alert, ALERT flags | Folds ALERT flags. Open item 1 below: it posts severe items with slack_post.py directly instead of through needs_rodney_guard |
| Task tracking (cos_tasks.tsv, Board sync, status mapping, Linear migration) | TASKS.tsv (legacy), TASK_INDEX | Board is a view. Linear migration (docs/LINEAR_MIGRATION.md) must name ONE record when it lands; until then cos_tasks.tsv is the CoS record |
| Onboarding sync | docs_sync, CAPABILITIES.md | Reads canonical sources only. No new store |
| Work feeder | cloud_fill, overnight_topup, capacity guardian | Calls cloud_fill first and stages through overnight_topup. No new queue |
| Overload experiment | capacity guardian caps | Cap files stay canonical; experiment state is its own run record |
| Efficiency: session batching, lookup cache, Codex/Muse handoff | dispatcher, attempts | Batching keeps per-ticket ledger and verify (no new outcome store). Cache is a cache (rebuildable) |
| Escalation severity, adaptive security, haircut, future plans, time value rules | TASK_RULES, CONSEQUENTIAL_DECISIONS_RULE | Rules only. Routing honors the time value rule (Rodney cost 9 in route_advisor) and severity (self_recovery.severity) |

## 3. Duplicates found and how each was resolved

1. Four lesson stores (postmortems.jsonl, hitmiss.jsonl, self_recovery/lessons.jsonl, learning_log.tsv). Only postmortems.jsonl was read by routing. Measured 7:50 PM ET: 0 of 199 live lessons covered Arclab, Squire, Slack, modal, browser host or 313. Resolution: postmortems.jsonl is the one lesson store; `tools/learning_bridge.py` promotes the other three (and finished delegation rows) into it, idempotently, every self_recovery pass (5 min). Cursor only: `state/learning_bridge_cursor.json`.
2. Delegation log vs attempts for T-* tickets (work_feeder and self_recovery write D rows for queue tickets). Resolution: ticket folder/attempts.json canonical for execution; D row is the cross-agent index and must carry the T-id; route_advisor ignores pending-only rows.
3. Three success-rate calculators (reliability_report.py per bot, routing_report.py per model, postmortem lane_evidence per lane). Resolution: route_advisor.py is the one scoring function used for decisions (reuses Wilson lower bound and postmortem evidence); the two reports stay monthly or daily views.
4. Two retry engines (attempts.py and self_recovery.py). Resolution: boundary written above; both now read the same lessons (attempts via postmortem.failed_routes, self_recovery via route_advisor.order_ladder).
5. `LEARNING_LOG.md` (Nov 20 to 24 narrative, stale) vs `state/learning_log.tsv`. Resolution: deprecated with a pointer header; file kept.
6. Two severe-alert posters (needs_rodney_guard and health_sweep via slack_post). Not changed tonight because health_sweep is being edited live by its owner. Open item 1.

## 4. How routing uses history now (area 3)

- Queue tickets: dispatch_pass claims a ticket, then `postmortem.preaction` writes the top lessons (proven paths and do-not-repeat routes) into TASK.md, and `postmortem.route_lane` swaps headless and claude on proven evidence. Because the bridge now feeds Dec 4 outcomes into postmortems, these existing hooks see them.
- Delegations: `delegation_log.py add` prints `route_advisor` advice on stderr before work starts: the simplest authorized path with the strongest evidence, its fallback order, routes to avoid, and the authorization note (money, signatures and sends stay with Rodney unless a standing rule pre-approves the spend; a read-back receipt is still required).
- Failures: `self_recovery.py` asks `route_advisor.ordered_rungs` for the ladder order once per incident (frozen in incidents.json): a proven lesson path not already in the ladder goes first, rungs whose route already failed under these conditions go last. Only after the ladder is exhausted, and only for one of the 5 severe conditions in ESCALATION_SEVERITY_RULE, does anything reach Rodney.
- Effort, reliability, recovery per approach: `route_advisor.py scores --write` renders `state/approach_scores.json` (median minutes first to final revision, mean revisions, Wilson lower bound, recovered share).
- Proof: `route_advisor.py replay` (4 historical cases). Saved runs: `state/arch-area23/replay_before_seed.json` (history mode, before the bridge: no change in any case) and `state/arch-area23/replay_after.json`.

## 5. Open items (not done tonight, with owner)

1. health_sweep severe posts should go through `needs_rodney_guard.py append` (the one escalation gate) instead of slack_post directly. Owner: health-sweep worker.
2. Linear migration must declare whether Linear replaces cos_tasks.tsv as the CoS record and update this map. Owner: Task Board (area 1).
3. `TASKS.tsv` (legacy, 96 lines) still has 11 readers; candidate for deprecation once TASK_INDEX covers them. Owner: Chief of Staff.
4. learning_bridge auto lessons from delegation rows derive `applies_to` from task words; review weekly that they do not attach to unrelated work (postmortem.consolidate retires duplicates).
