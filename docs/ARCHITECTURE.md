# Architecture

```mermaid
flowchart TD
  S[Sources and constraints] --> O[Operating loop]
  O --> C[Capacity guardian]
  C --> D[Dispatcher]
  D --> H[Headless Codex]
  D --> CL[Claude]
  D --> GE[Antigravity]
  D --> BP[Browser parallel]
  D --> SC[Screen lane]
  O --> A[AI decision layer]
  O --> OB[Objectives and workflow ownership]
  OB --> D
  D --> V[Verify and learn]
  V --> O
  O --> SD[Slack digests and handoffs]
```

## System design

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

## Components

| Component | File | Role | Schedule |
|---|---|---|---|
| Operating loop | `tools/operating_loop.py` | allocates capacity and records decisions | every loop tick |
| Dispatcher | `dispatch_pass.py` | routes eligible work to execution lanes | continuous |
| Capacity guardian | `tools/capacity_guardian.py` | sets safe concurrency from machine health | each dispatch pass |
| AI decision layer | `tools/ai_decide.py` | makes bounded, offline-testable tie or anomaly decisions | on eligible decision |
| Constraint loop | `tools/constraints.py` | detects and works on bottlenecks | scheduled |
| Objectives | `tools/objectives.py` | stages approved objective work | inside operating loop |
| Workflow ownership | `dispatch_pass.py, tools/attempts.py` | tracks claims, verification, and outcomes | each job |
| Agents | `headless.sh, claude.sh, gemini.sh, browser-parallel.sh` | runs Codex, Claude, Antigravity, and isolated browser jobs | per ticket |
| Messaging and digests | `tools/ + launchd/` | prepares governed handoffs and Slack digests | scheduled |

## Queue lanes

`headless`, `screen`, `browser-parallel`, `cloud`, `gemini`, `claude`.

## Kill switches

- `PAUSED`: queue pause sentinel.
- `PAUSE_WINDOWS`: pause scheduled operating windows.
- `BP_CAP`: browser-parallel concurrency cap.
- `OBJECTIVES_OFF`: disable objective progression.
- `state/operating-loop/OFF`: stop the operating loop.
