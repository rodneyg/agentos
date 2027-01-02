<div align="center">

# Agent OS

**A safety-gated operating system that lets a small team of AI agents do real work on one Mac mini, around the clock, without anyone babysitting it.**

[![CI](https://github.com/rodneyg/agentos/actions/workflows/ci.yml/badge.svg)](https://github.com/rodneyg/agentos/actions/workflows/ci.yml)
![License: MIT](https://img.shields.io/badge/license-MIT-green)
![Platform](https://img.shields.io/badge/platform-macOS-lightgrey)
![Python](https://img.shields.io/badge/python-3-blue)
![Tests](https://img.shields.io/badge/tests-offline%2C%20no%20secrets-brightgreen)

[Architecture](docs/ARCHITECTURE.md) · [Recovery](docs/RECOVERY.md) · [Private data](docs/PRIVATE_DATA.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [CI runs](https://github.com/rodneyg/agentos/actions/workflows/ci.yml)

</div>

## What it is

Work goes into a **queue**. An **operating loop** decides what runs next, **agents** do it, and a **verification gate** checks the result before anything counts as done. Every goal keeps its own record, so progress survives restarts and handoffs. A human stays in charge: the loop can allocate and verify work, but it never sends, posts, spends or overrides a rule on its own.

## Quickstart (generic core, any Mac or Linux box)

AgentOS is now split into a small generic **core** (`core/`, stdlib Python, no personal data) and **packs** that hold one person's playbooks, rules, targets and send actions. See [Core vs pack](docs/CORE_VS_PACK.md). You need Python 3.9+ and either the Codex CLI or Claude Code CLI signed in. Nothing else.

```bash
git clone https://github.com/rodneyg/agentos.git && cd agentos
./agentos init --pack example            # writes agentos.json, checks for codex/claude
./agentos new --template github-digest   # queue one ticket from the example pack
./agentos run --once                     # agent runs it, the gate verifies proof
./agentos approvals                      # the drafted email waits here, nothing sent
./agentos approve <O-id>                 # prints a fresh, single-use approval id
./agentos send <O-id> <A-id>             # sends through a configured pack provider action
./agentos status                         # handoff snapshot any orchestrator can read
```

No CLI installed yet? `./agentos init --runner mock` runs the same loop with a model-free runner. `./agentos doctor` shows the runner it found (the Codex CLI inside the ChatGPT macOS app counts), memory pressure, load and free disk. The example pack reads `gh api notifications` when `gh` is signed in and a fixture otherwise. Its send action intentionally refuses because no provider is configured. Real pack actions must return a provider message id, never a local file path, as send proof. To make your own pack, copy `packs/example/` to a private repo and set `AGENTOS_PACK_DIR`. The live system's move onto this core is a plan only: [Migration](docs/MIGRATION.md).

## System design

Each box links to the code or doc that implements it.

```mermaid
flowchart LR
  OP([Operator]) -->|goals, approvals| Q
  OP -. read-only view .-> MC[Dashboard]

  subgraph CORE[Operating core]
    direction TB
    Q[(Task queue<br/>lanes)]
    LOOP[Operating loop]
    DEC[ai_decide<br/>model-assisted choices]
    CON[Constraint loop]
    OBJ[Objectives<br/>goal ownership]
    CAP[Capacity guardian]
    Q --> LOOP
    LOOP <--> DEC
    LOOP --> CON
    LOOP <--> OBJ
    CAP --> LOOP
  end

  subgraph AGENTS[Agents]
    direction TB
    CLA[Claude]
    CDX[Codex]
    GEM[Gemini<br/>Antigravity CLI]
    INS[Instinct]
    DOT[Dots]
    MUS[Muse]
  end

  LAUNCHD[[launchd schedules]] --> LOOP
  LAUNCHD --> CAP
  LOOP -->|dispatch| AGENTS
  AGENTS --> GATE{Verification gate}
  GATE -->|verified| MEM[(Memory and ledgers)]
  GATE -->|failed or blocked| REC[Recovery]
  REC --> Q
  MEM --> OBJ
  MEM --> MC
  LOOP -->|digests| SLK[Slack]

  click Q "tools/" "queue tools"
  click LOOP "tools/operating_loop.py" "operating loop"
  click DEC "tools/ai_decide.py" "ai_decide"
  click CON "tools/constraints.py" "constraint loop"
  click OBJ "tools/objectives.py" "objectives"
  click CAP "tools/capacity_guardian.py" "capacity guardian"
  click GATE "tools/verify_gate.py" "verification gate"
  click MEM "tools/ledger.py" "ledger"
  click LAUNCHD "launchd/" "launchd templates"
  click CLA "claude.sh" "Claude lane"
  click CDX "agents/" "agents"
  click GEM "gemini.sh" "Gemini lane"
  click INS "handoffs/" "handoffs"
  click DOT "handoffs/" "handoffs"
  click MUS "agents/" "agents"
  click REC "docs/RECOVERY.md" "recovery"
```

### How it runs today

The Chief of Staff is the orchestration layer. It takes the owner's goals, routes work to the queue or specialist agents, makes routing decisions, escalates blockers and decisions, and prepares user-facing review and approval requests.

The Mac Mini runs the queue and dispatcher continuously. Tickets move from `ready/` to `dispatch/claimed/` while running, then to `completed/` when complete, or to `held/` when a guard blocks them. A launchd dispatcher runs passes that launch local Codex and Claude Code, plus other eligible lanes. Concurrency caps and template mix caps keep one kind of work from crowding out the rest. A no-LLM, revenue-first auto-refill stages fresh, net-new deliverable tickets into `ready/` when runnable work drops below 3, topping it back up to 6. Every staged ticket must pass stage lint and the ready gate.

Every 30 minutes, a no-LLM launchd heartbeat records memory, swap, load, free disk, live jobs, ready count, last launch, last verified finish and its result path, and board-drift status. It writes one snapshot to a private status document. If runnable work is waiting with no live jobs, it restarts a stalled dispatcher, limited to one restart per 30 minutes.

Stage lint checks each ticket before dispatch. Offline tests and CI run on changes. A ticket closes only with a verified artifact such as a link, screenshot, receipt or tracker row. Queued, claimed or an open pull request is not done.

Instinct owns job applications, contract and revenue leads, and outreach drafts. Work moves to and from Instinct through a structured shared handoff document and approved handoff messaging. The Mac Mini queue excludes those lanes.

External sends start as drafts and wait for approval. Spending, destructive actions and sensitive personal data have hard stops. Deterministic pre-flight guards check binaries, credits, memory and policy before a job launches.

```mermaid
flowchart TD
  OWNER[The owner] --> COS[Chief of Staff]
  COS -->|route eligible work| READY[ready/]
  COS -->|review or approval request| APPROVE{Approval gate}
  APPROVE -->|approved| READY
  READY --> DISP[Mac Mini launchd dispatcher]
  DISP --> CLAIMED[dispatch/claimed/]
  DISP --> CODEX[Local Codex]
  DISP --> CLAUDE[Claude Code]
  DISP --> OTHER[Other eligible lanes]
  CODEX --> VERIFY{Verification gate}
  CLAUDE --> VERIFY
  OTHER --> VERIFY
  VERIFY -->|verified artifact| DONE[completed/]
  VERIFY -->|blocked or held| HELD[held/]
  HEART[30-minute no-LLM heartbeat] --> DISP
  HEART --> STATUS[Private status document]
  COS <-->|structured handoff and approved messages| INST[Instinct]
  INST -. job, contract, revenue and outreach lanes excluded from Mini queue .-> COS
```

## Task lifecycle and recovery

```mermaid
stateDiagram-v2
  [*] --> Queued: goal creates a task
  Queued --> Held: blackout, pause window or quota
  Held --> Queued: window opens
  Queued --> Running: loop dispatches to an agent
  Running --> Verifying: agent reports a result
  Verifying --> Done: independent check passes
  Verifying --> Retry: check fails
  Running --> Stalled: no heartbeat
  Stalled --> Rerouted: another agent or lane
  Rerouted --> Running
  Retry --> Queued: under retry limit
  Retry --> NeedsHuman: limit reached or approval needed
  NeedsHuman --> Queued: human decision recorded
  Done --> FollowUp: goal not yet satisfied
  FollowUp --> Queued: next authorized step
  Done --> [*]: goal satisfied
```

Rules the lifecycle enforces: a self-reported pass is not a completion, external actions are never retried blindly, and a goal only advances on verified evidence. Details in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/RECOVERY.md](docs/RECOVERY.md).

## Components

| Component | What it does | Where |
|---|---|---|
| Task queue and lanes | Holds ready, held and finished work per agent lane | [`tools/`](tools/), [`dispatch_pass.py`](dispatch_pass.py) |
| Operating loop | Chooses and allocates work each tick | [`tools/operating_loop.py`](tools/operating_loop.py) |
| ai_decide | Model-assisted choices for hard calls, with cost caps and fallbacks | [`tools/ai_decide.py`](tools/ai_decide.py) |
| Constraint loop | Finds, ranks and removes the biggest bottlenecks | [`tools/constraints.py`](tools/constraints.py) |
| Objectives | Keeps each goal's stage, evidence and next step | [`tools/objectives.py`](tools/objectives.py) |
| Capacity guardian | Keeps agent slots, quotas and load in bounds | [`tools/capacity_guardian.py`](tools/capacity_guardian.py) |
| Agents and handoffs | Claude, Codex, Gemini, Instinct, Dots, Muse and how work moves between them | [`agents/`](agents/), [`handoffs/`](handoffs/), [`claude.sh`](claude.sh), [`gemini.sh`](gemini.sh) |
| Verification gate | Separates "ran" from "worked" | [`tools/verify_gate.py`](tools/verify_gate.py) |
| Memory and ledgers | Durable record of decisions, outcomes and sends | [`tools/ledger.py`](tools/ledger.py), [`docs/AGENT_MEMORY.md`](docs/AGENT_MEMORY.md) |
| Schedules | Reviewed launchd templates, secrets by path only | [`launchd/`](launchd/) |
| Dashboard | Read-only localhost view of the whole operation (runs on the Mini, not in this repo) | [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) |
| Tests | Offline regression, fault injection and unit suites | [`tests/`](tests/) |

## Quick start

```sh
git clone https://github.com/rodneyg/agentos && cd agentos
AQ_ROOT="$PWD" HOME="$(mktemp -d)" bash tests/regressions/run_regressions.sh --quiet
```

This runs the offline incident regression suite in [`tests/regressions/`](tests/regressions/) with no credentials; tests that need private records report SKIP. Add `--unit` to also run the `tools/test_*.py` unit tests. CI runs the regression suite plus a named set of core unit tests (see [`.github/workflows/ci.yml`](.github/workflows/ci.yml)). To stand up a real install, follow [docs/RECOVERY.md](docs/RECOVERY.md), then create your private values from the templates as described in [docs/PRIVATE_DATA.md](docs/PRIVATE_DATA.md).

## Requirements

Python 3, Bash and Git. macOS is needed for desktop and launchd features. Optional lanes use Codex, Claude, Antigravity, an isolated Chrome profile, Google APIs and Slack, each with its own local sign-in. CI runs offline.

## Configuration and kill switches

Machine-only values live in ignored `config/private.local.json` or `private.env`; schemas are in [`config/private.example.json`](config/private.example.json) and [`config/private.example.env`](config/private.example.env).

| Switch | Effect |
|---|---|
| `PAUSED` | Stops queue work |
| `PAUSE_WINDOWS` | Gates scheduled work |
| `BP_CAP` | Limits browser concurrency |
| `state/operating-loop/OFF` | Stops the operating loop |
| `OBJECTIVES_OFF` | Disables goal progression |

## Safety

- No sends, posts, spending or applications without existing approvals.
- Credentials, contacts, account data and runtime state never enter Git. See [SECURITY.md](SECURITY.md).
- GUI work waits for the desktop idle gate.
- Shared-infrastructure changes use a branch, a pull request and passing CI. Live hot fixes use [`tools/safe_change.sh`](tools/safe_change.sh) and are back-ported by pull request. See [CONTRIBUTING.md](CONTRIBUTING.md).

## More

[Generated architecture](docs/ARCHITECTURE.md) · [Onboarding facts](docs/generated/onboarding-facts.md) · [Capabilities](docs/CAPABILITIES.md) · [Playbooks](playbooks/)

## License

MIT. See [LICENSE](LICENSE).

## Status

<!-- STATUS:START -->
Pull requests follow the PR standard (rules/PR_STANDARD_RULE.md in agent-queue).
<!-- STATUS:END -->

## What's new

<!-- WHATS-NEW:START -->
- 2026-12-28 docs(architecture): update the system design to the current Chief of Staff, queue, heartbeat, verification, Instinct handoff and approval flow
- 2026-12-13 feat(core): reject terminal BLOCKED, gate user alerts on a verified artifact, and preempt lower lanes for high-RAM jobs
- 2026-12-08 feat(launchd): schedule routines and one run pass
- 2026-12-08 fix(core): hold launches on memory pressure, load and free disk instead of static swap, and find the Codex CLI bundled in the ChatGPT macOS app
- 2026-12-08 refactor(core): split a generic core and pack interface from the personal tree, with an example pack and quickstart
- 2026-12-07 test(mini-watch-common): cover events.log tab safety, dry-run suffix and queue root fallback
- 2026-12-07 fix(advisor-loop): clear typing warnings
- 2026-12-07 fix(work-bank): surface unreadable attempt history
- 2026-12-07 fix(work-bank): surface unreadable work bank source
- 2026-12-07 docs(private-data): say only policy.py reads private.local.json and name the seven keys it takes
- 2026-12-07 fix(work-bank): reject malformed state instead of resetting budget
- 2026-12-07 fix(lane-breaker): keep the outage breaker working when breaker.json is malformed
- 2026-12-07 fix(operating-loop): skip malformed decision and history rows instead of crashing tick and watchdog
- 2026-12-11 feat(core): require provider message ids as send proof
<!-- WHATS-NEW:END -->
