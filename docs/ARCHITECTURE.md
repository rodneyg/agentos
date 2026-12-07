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
