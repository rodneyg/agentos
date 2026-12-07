#!/usr/bin/env python3
"""Lease manager for the backup Chief of Staff coordinator."""
from __future__ import annotations
import time, re
import argparse, datetime as dt, fcntl, json, os, subprocess, sys, tempfile
from pathlib import Path

QUEUE = Path(os.environ.get('AGENT_QUEUE') or Path.home()/'agent-queue')
WORKSTREAMS = ('cos','jobs','products','launch-lead','mini-ops')
CHAIN = ('codex','instinct','dots','claude','qwen','script')

def now(): return dt.datetime.now().astimezone()
def iso(t): return t.isoformat(timespec='seconds')
def state(): return QUEUE/'state'
def lease_path(ws):
    if ws not in WORKSTREAMS: raise ValueError('unknown workstream')
    return state()/'coordinator-lease'/f'{ws}.json'
def lock():
    p=state()/'coordinator-lease'/'lock'; p.parent.mkdir(parents=True,exist_ok=True)
    f=open(p,'a'); fcntl.flock(f,fcntl.LOCK_EX); return f

def read_lease(ws):
    try: return json.loads(lease_path(ws).read_text())
    except (OSError,ValueError): return {'ws':ws,'holder':'grok','epoch':0,'expires_at':'1970-01-01T00:00:00+00:00'}
def valid(lease, holder=None, epoch=None, at=None):
    try: expires=dt.datetime.fromisoformat(lease['expires_at'])
    except Exception: return False
    at=at or now()
    return expires > at and (holder is None or lease.get('holder')==holder) and (epoch is None or int(lease.get('epoch',-1))==int(epoch))
def write_lease(ws, holder, epoch, reason, hours=6):
    p=lease_path(ws); p.parent.mkdir(parents=True,exist_ok=True); t=now()
    rec={'ws':ws,'holder':holder,'epoch':epoch,'acquired_at':iso(t),'expires_at':iso(t+dt.timedelta(hours=hours)),'reason':reason}
    fd,tmp=tempfile.mkstemp(prefix=p.name+'.',dir=p.parent)
    with os.fdopen(fd,'w') as f: json.dump(rec,f,sort_keys=True); f.write('\n'); f.flush(); os.fsync(f.fileno())
    os.replace(tmp,p); return rec

def event(kind, detail):
    p=QUEUE/'events.log'; p.parent.mkdir(parents=True,exist_ok=True)
    fields=[iso(now()),'coordinator',kind,detail]
    line='\t'.join(str(x).replace('\t',' ').replace('\n',' ') for x in fields)+'\n'
    lp=state()/'coordinator-lease'/'events.lock'; lp.parent.mkdir(parents=True,exist_ok=True)
    with open(lp,'a') as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        with open(p,'a') as out: out.write(line); out.flush(); os.fsync(out.fileno())

def health():
    out={}
    for name in CHAIN:
        try:
            down=state()/'coordinator-down'/name
            if down.exists():
                out[name]=(False,'marked down: '+down.read_text(errors='replace').strip()[:80]); continue
            if name=='codex':
                ok=subprocess.run([os.environ.get('CODEX_BIN','/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'),'--version'],capture_output=True,timeout=8).returncode==0
                limits=json.loads((state()/'codex-rate-limits.json').read_text())
                used=float(limits.get('primary',{}).get('used_percent',100))
                ok=ok and used<90 and not (state()/'CODEX_QUOTA.txt').exists(); why=f'used={used:g}%'
            elif name in ('dots','instinct'):
                if os.environ.get('COORDINATOR_HEADLESS_NO_MESSAGES')=='1':
                    ok=False; why='disabled by headless no-Messages constraint'
                else:
                    handle='+15555550102' if name=='dots' else '+15555550101'
                    raw=subprocess.run([sys.executable,str(QUEUE/'tools/imsg_read.py'),handle,'1440','--json'],capture_output=True,text=True,timeout=12)
                    rows=json.loads(raw.stdout) if raw.returncode==0 else []
                    who='Dots' if name=='dots' else 'Instinct'
                    mine=[float(r.get('epoch',0)) for r in rows if r.get('who')=='me']
                    theirs=[float(r.get('epoch',0)) for r in rows if r.get('who')==who]
                    if not mine or not theirs: ok=False; why='no exchange in 24 h'
                    else:
                        last_me=max(mine); replies=[t for t in theirs if t>=last_me]
                        waited=time.time()-last_me
                        # healthy if it answered the Mini's last message within 10 min, or that message is under 10 min old
                        ok=bool(replies and min(replies)-last_me<=600) or (waited<=600 and bool(theirs))
                        why=(f'replied in {int(min(replies)-last_me)}s' if replies else f'no reply for {int(waited)}s')
            elif name=='claude':
                p=state()/'CLAUDE_QUOTA.txt'; txt=p.read_text() if p.exists() else ''
                import re
                m=re.search(r'(\d+(?:\.\d+)?)\s*%',txt); pct=float(m.group(1)) if m else 0
                ok=not re.search(r'limit hit',txt,re.I) and pct<95; why=f'weekly={pct:g}%'
            elif name=='qwen':
                import urllib.request
                with urllib.request.urlopen('http://127.0.0.1:11434/api/tags',timeout=10) as r: ok=r.status==200
                why='ollama tags reachable'
            else: ok=True; why='fixed template'
        except Exception as e: ok=False; why=type(e).__name__
        out[name]=(ok,why)
    return out

def takeover(candidate, reason='manual takeover', workstreams=WORKSTREAMS):
    if candidate not in CHAIN: raise ValueError('unknown candidate')
    f=lock()
    try:
        if candidate!='script' and not health().get(candidate,(False,''))[0]: raise RuntimeError(f'{candidate} is unhealthy')
        flag=state()/'GROK_COORDINATOR_DOWN'; flag.parent.mkdir(parents=True,exist_ok=True); flag.write_text(f'holder={candidate}\nreason={reason}\n')
        changed=[]
        for ws in workstreams:
            old=read_lease(ws); rec=write_lease(ws,candidate,int(old.get('epoch',0))+1,reason); changed.append(f'{ws}@{rec["epoch"]}')
        takeover=state()/'coordinator-lease'/'takeover.json'
        takeover.write_text(json.dumps({'at':iso(now()),'holder':candidate,'workstreams':list(workstreams),'reason':reason})+'\n')
        event('coordinator-takeover',f'holder={candidate} leases={",".join(changed)} reason={reason}')
        return changed
    finally: fcntl.flock(f,fcntl.LOCK_UN); f.close()

def release():
    f=lock()
    try:
        old={ws:read_lease(ws) for ws in WORKSTREAMS}; ts=now().strftime('%Y%m%d-%H%M')
        out=state()/'coordinator-resync'/f'{ts}.md'; out.parent.mkdir(parents=True,exist_ok=True)
        try: takeover=json.loads((state()/'coordinator-lease'/'takeover.json').read_text())
        except Exception: takeover={}
        try: all_events=(QUEUE/'events.log').read_text(errors='replace').splitlines()
        except OSError: all_events=[]
        since=[]
        started=str(takeover.get('at') or '')
        started_cmp=started[:19].replace('T',' ')
        # window = everything after the previous release (covers chained failovers), not just the last takeover
        last_rel=max([i for i,l in enumerate(all_events) if '\tcoordinator-release\t' in l] or [-1])
        for line in all_events[last_rel+1:]:
            cols=line.split('\t',3)
            if len(cols)>=3 and (cols[1]=='coordinator' or cols[2].startswith('coordinator-')) and cols[2]!='coordinator-lease': since.append(line)
        first=next((l for l in since if '\tcoordinator-takeover\t' in l),'')
        if first: started=first.split('\t',1)[0]
        completed=[x for x in since if any('	'+e+'	' in x for e in ('coordinator-completed','coordinator-staged','coordinator-reply'))]
        decisions=[x for x in since if any('	'+e+'	' in x for e in ('coordinator-model-fallback','coordinator-auto-takeover','coordinator-takeover'))]
        open_items=[]
        for base in ('ready','held','parked'):
            root=QUEUE/base
            if root.exists():
                for p in root.iterdir():
                    if p.is_dir() and (p/'WORKSTREAM').is_file() and (p/'WORKSTREAM').read_text().strip() in WORKSTREAMS:
                        open_items.append(f'{p.name} ({p.joinpath("WORKSTREAM").read_text().strip()})')
        no_rerun=[]
        keys=set()
        for line in completed:
            cols=line.split('\t',3); detail=cols[3] if len(cols)>3 else ''
            m=re.search(r'(cos-inbox:[^ ]+)',detail)
            if m: keys.add(m.group(1))
            no_rerun.append(detail[:260])
        lines=['# Coordinator resync','',f'Takeover: {takeover.get("holder","unknown")} at {started or "unknown"}.','',
          '## Completed','']+[f'- {x}' for x in completed]
        lines += ['', '## Decisions','']+[f'- {x}' for x in decisions]
        lines += ['', '## Ownership changes','']+[f'- {ws}: {r.get("holder")} epoch {r.get("epoch")}' for ws,r in old.items()]
        lines += ['', '## Open tasks','']+[f'- {x}' for x in open_items]
        lines += ['', '## Do not re-run','']+[f'- {x}' for x in sorted(keys)] + [f'- {x}' for x in no_rerun]
        out.write_text('\n'.join(lines)+'\n')
        # The event stream is the durable dedupe ledger; record a release marker for every completed action.
        for key in sorted(keys): event('coordinator-completed',f'{key} release-dedupe=recorded')
        for ws,r in old.items(): write_lease(ws,'grok',int(r.get('epoch',0))+1,'release to Grok')
        (state()/'GROK_COORDINATOR_DOWN').unlink(missing_ok=True)
        (state()/'coordinator-lease'/'takeover.json').unlink(missing_ok=True)
        event('coordinator-release',f'resync={out.name}')
        return out
    finally: fcntl.flock(f,fcntl.LOCK_UN); f.close()

def renew(ws,holder,epoch):
    f=lock()
    try:
        old=read_lease(ws)
        if not valid(old,holder,epoch): raise RuntimeError('expired or stale lease')
        rec=write_lease(ws,holder,epoch,'renewed by coordinator pass'); event('coordinator-lease',f'{ws} holder={holder} epoch={epoch} expires={rec["expires_at"]}'); return rec
    finally: fcntl.flock(f,fcntl.LOCK_UN); f.close()

def init_grok():
    f=lock()
    try:
        for ws in WORKSTREAMS:
            p=lease_path(ws)
            if not p.exists(): write_lease(ws,'grok',0,'initial released state')
    finally: fcntl.flock(f,fcntl.LOCK_UN); f.close()

def main(argv=None):
    argv=list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0]=='--takeover': argv=['takeover']+argv[1:]
    elif argv and argv[0]=='--release': argv=['release']+argv[1:]
    elif argv and argv[0]=='--failover': argv=['failover']+argv[1:]
    p=argparse.ArgumentParser(); sub=p.add_subparsers(dest='cmd',required=True)
    s=sub.add_parser('status'); s.add_argument('--health',action='store_true')
    t=sub.add_parser('takeover'); t.add_argument('candidate'); t.add_argument('--reason',default='manual takeover')
    sub.add_parser('release'); sub.add_parser('failover'); sub.add_parser('health'); sub.add_parser('init-grok')
    v=sub.add_parser('validate'); v.add_argument('holder'); v.add_argument('epoch',type=int); v.add_argument('workstream')
    a=p.parse_args(argv)
    try:
        if a.cmd=='status':
            for ws in WORKSTREAMS:
                r=read_lease(ws); print(f'{ws}\t{r.get("holder")}\t{r.get("epoch")}\t{"live" if valid(r) else "expired"}\t{r.get("expires_at")}')
            if a.health: print_health(health())
        elif a.cmd=='health': print_health(health())
        elif a.cmd=='init-grok': init_grok()
        elif a.cmd=='takeover': takeover(a.candidate,a.reason)
        elif a.cmd=='release': print(release())
        elif a.cmd=='failover':
            current=read_lease('cos').get('holder'); start=CHAIN.index(current)+1 if current in CHAIN else 0
            checks=health(); cand=next((x for x in CHAIN[start:] if checks[x][0]),None)
            if not cand: raise RuntimeError('no healthy candidate below current holder')
            takeover(cand,'failover'); event('coordinator-failover',f'{current}->{cand}')
        elif a.cmd=='validate':
            r=read_lease(a.workstream)
            if not valid(r,a.holder,a.epoch): print('stale or expired coordinator lease',file=sys.stderr); return 1
        return 0
    except Exception as e: print(f'coordinator: {e}',file=sys.stderr); return 1

def print_health(rows):
    print('candidate\thealth\tdetail')
    for n in CHAIN: print(f'{n}\t{"healthy" if rows[n][0] else "unhealthy"}\t{rows[n][1]}')
if __name__=='__main__': raise SystemExit(main())
