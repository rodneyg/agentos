#!/usr/bin/env python3
"""Generate deterministic, sanitized architecture and onboarding facts for Agent OS."""
from __future__ import annotations
import argparse, json, os, re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT

def safe(s: str) -> str:
    s = s.replace(str(Path.home()), '$AQ_ROOT')
    s = re.sub(r'/Users/[^/\s]+', '$AQ_ROOT', s)
    s = re.sub(r'(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b', '[redacted-email]', s)
    s = re.sub(r'(?<!\w)(?:\+?\d[\d ()-]{8,}\d)(?!\w)', '[redacted-phone]', s)
    return s

def generate():
    tools = sorted(p.relative_to(ROOT).as_posix() for p in ROOT.glob('tools/*') if p.is_file() and p.suffix in {'.py','.sh','.js','.mjs'})
    labels = []
    for p in sorted((ROOT/'launchd').glob('*.plist.template')):
        txt=p.read_text(errors='ignore')
        m=re.search(r'<key>Label</key>\s*<string>([^<]+)</string>',txt)
        if m: labels.append(m.group(1))
    lanes = ['headless','screen','browser-parallel','cloud','gemini','claude']
    kill = {'PAUSED':'queue pause sentinel','PAUSE_WINDOWS':'pause scheduled operating windows','BP_CAP':'browser-parallel concurrency cap','OBJECTIVES_OFF':'disable objective progression','state/operating-loop/OFF':'stop the operating loop'}
    config={}
    for p in sorted((ROOT/'config').glob('*.json')):
        if p.name.startswith('private'): continue
        try: config[p.name]=sorted(json.loads(p.read_text()).keys())
        except Exception: continue
    policies=sorted(
        p.relative_to(ROOT).as_posix()
        for p in ROOT.glob('**/*policy*.py')
        if p.is_file() and not any(part.startswith('.') for part in p.relative_to(ROOT).parts)
    )
    policies += sorted(p.relative_to(ROOT).as_posix() for p in ROOT.glob('constraints/*.py'))
    manifest={'tools':tools,'launchd_labels':sorted(labels),'lanes':lanes,'config_keys':config,'policies':sorted(set(policies)),'kill_switches':kill}
    components=[('Operating loop','tools/operating_loop.py','allocates capacity and records decisions','every loop tick'),('Dispatcher','dispatch_pass.py','routes eligible work to execution lanes','continuous'),('Capacity guardian','tools/capacity_guardian.py','sets safe concurrency from machine health','each dispatch pass'),('AI decision layer','tools/ai_decide.py','makes bounded, offline-testable tie or anomaly decisions','on eligible decision'),('Constraint loop','tools/constraints.py','detects and works on bottlenecks','scheduled'),('Objectives','tools/objectives.py','stages approved objective work','inside operating loop'),('Workflow ownership','dispatch_pass.py, tools/attempts.py','tracks claims, verification, and outcomes','each job'),('Agents','headless.sh, claude.sh, gemini.sh, browser-parallel.sh','runs Codex, Claude, Antigravity, and isolated browser jobs','per ticket'),('Messaging and digests','tools/ + launchd/','prepares governed handoffs and Slack digests','scheduled')]
    arch='''# Architecture\n\n```mermaid\nflowchart TD\n  S[Sources and constraints] --> O[Operating loop]\n  O --> C[Capacity guardian]\n  C --> D[Dispatcher]\n  D --> H[Headless Codex]\n  D --> CL[Claude]\n  D --> GE[Antigravity]\n  D --> BP[Browser parallel]\n  D --> SC[Screen lane]\n  O --> A[AI decision layer]\n  O --> OB[Objectives and workflow ownership]\n  OB --> D\n  D --> V[Verify and learn]\n  V --> O\n  O --> SD[Slack digests and handoffs]\n```\n\n## System design\n\n### How it runs today\n\nThe Chief of Staff is the orchestration layer. It takes the owner's goals, routes work to the queue or specialist agents, makes routing decisions, escalates blockers and decisions, and prepares user-facing review and approval requests.\n\nThe Mac Mini runs the queue and dispatcher continuously. Tickets move from `ready/` to `dispatch/claimed/` while running, then to `completed/` when complete, or to `held/` when a guard blocks them. A launchd dispatcher runs passes that launch local Codex and Claude Code, plus other eligible lanes. Concurrency caps and template mix caps keep one kind of work from crowding out the rest. A no-LLM, revenue-first auto-refill stages fresh, net-new deliverable tickets into `ready/` when runnable work drops below 3, topping it back up to 6. Every staged ticket must pass stage lint and the ready gate.\n\nEvery 30 minutes, a no-LLM launchd heartbeat records memory, swap, load, free disk, live jobs, ready count, last launch, last verified finish and its result path, and board-drift status. It writes one snapshot to a private status document. If runnable work is waiting with no live jobs, it restarts a stalled dispatcher, limited to one restart per 30 minutes.\n\nStage lint checks each ticket before dispatch. Offline tests and CI run on changes. A ticket closes only with a verified artifact such as a link, screenshot, receipt or tracker row. Queued, claimed or an open pull request is not done.\n\nInstinct owns job applications, contract and revenue leads, and outreach drafts. Work moves to and from Instinct through a structured shared handoff document and approved handoff messaging. The Mac Mini queue excludes those lanes.\n\nExternal sends start as drafts and wait for approval. Spending, destructive actions and sensitive personal data have hard stops. Deterministic pre-flight guards check binaries, credits, memory and policy before a job launches.\n\n```mermaid\nflowchart TD\n  OWNER[The owner] --> COS[Chief of Staff]\n  COS -->|route eligible work| READY[ready/]\n  COS -->|review or approval request| APPROVE{Approval gate}\n  APPROVE -->|approved| READY\n  READY --> DISP[Mac Mini launchd dispatcher]\n  DISP --> CLAIMED[dispatch/claimed/]\n  DISP --> CODEX[Local Codex]\n  DISP --> CLAUDE[Claude Code]\n  DISP --> OTHER[Other eligible lanes]\n  CODEX --> VERIFY{Verification gate}\n  CLAUDE --> VERIFY\n  OTHER --> VERIFY\n  VERIFY -->|verified artifact| DONE[completed/]\n  VERIFY -->|blocked or held| HELD[held/]\n  HEART[30-minute no-LLM heartbeat] --> DISP\n  HEART --> STATUS[Private status document]\n  COS <-->|structured handoff and approved messages| INST[Instinct]\n  INST -. job, contract, revenue and outreach lanes excluded from Mini queue .-> COS\n```\n\n## Components\n\n| Component | File | Role | Schedule |\n|---|---|---|---|\n'''
    arch+=''.join(f'| {n} | `{f}` | {r} | {s} |\n' for n,f,r,s in components)
    arch+='\n## Queue lanes\n\n'+', '.join(f'`{x}`' for x in lanes)+'.\n\n## Kill switches\n\n'+'\n'.join(f'- `{k}`: {v}.' for k,v in kill.items())+'\n'
    facts={'schema_version':1,'repository':'agent-os','queue_lanes':lanes,'kill_switches':kill,'launchd_labels':sorted(labels),'config_keys':config,'tools':tools,'policies':sorted(set(policies))}
    onboarding='''---\nsource: tools/gen_docs.py\nformat: json\n---\n\n# Onboarding facts\n\nGenerated machine-readable system map. Paths are repository-relative; no account values are included.\n\n```json\n'''+json.dumps(facts,indent=2,sort_keys=True)+'\n```\n'
    return {'docs/ARCHITECTURE.md':arch,'docs/generated/components.json':json.dumps(manifest,indent=2,sort_keys=True)+'\n','docs/generated/onboarding-facts.md':onboarding}

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--check',action='store_true'); ap.add_argument('--no-live',action='store_true'); ap.add_argument('--stamp',action='store_true'); a=ap.parse_args()
    outputs=generate(); stale=[]
    for rel,data in outputs.items():
        data=safe(data)
        p=OUT/rel
        if a.check:
            if not p.exists() or p.read_text()!=data: stale.append(rel)
        else:
            p.parent.mkdir(parents=True,exist_ok=True); p.write_text(data)
    if stale:
        print('stale generated files: '+', '.join(stale)); return 1
    if a.check: print('generated docs are current')
    return 0
if __name__=='__main__': raise SystemExit(main())
