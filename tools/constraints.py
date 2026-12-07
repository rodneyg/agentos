"""Deterministic constraint inventory and bounded fix-task lifecycle."""
from __future__ import annotations
import datetime as dt, json, os, re, time
from pathlib import Path

TAIL=800_000

GENERIC_VERIFY_CAUSE='verify failed after RUN_OK'
def _specific_verify_cause(cols):
    """Attempts cause for a failed row. A generic 'verify failed after RUN_OK' is split by the first real line of the
    verify.log of the attempt that row belongs to (key suffix .aN; latest log when no suffix), so distinct root
    causes stop collapsing into one 536-occurrence constraint. A log with no meaningful line is named
    'verify printed nothing' instead of staying generic; an unreadable or missing folder keeps the generic text."""
    cause=cols[10] if len(cols)>10 and cols[10] else (cols[9] if len(cols)>9 else '') or 'dispatch attempt failed'
    if cause.strip()!=GENERIC_VERIFY_CAUSE or len(cols)<12: return cause
    try:
        d=Path(cols[11])
        if not d.is_dir(): return cause  # folder gone: keep the historical generic symptom
        m=re.search(r'\.a(\d+)$',(cols[1] if len(cols)>1 else '').strip())
        n=int(m.group(1)) if m else 1
        log=d/f'attempt-{n}'/'verify.log'
        if not log.is_file():
            logs=sorted(d.glob('attempt-*/verify.log'),key=lambda x:x.stat().st_mtime); log=logs[-1] if logs else None
        if log is None: return cause
        for line in log.read_text(errors='replace').splitlines():
            line=line.strip()
            if line and not re.match(r'^(VERDICT|Method|Seconds):',line) and not line.startswith('---') and not line.startswith('PASS'):
                return f'{GENERIC_VERIFY_CAUSE}: {line[:100]}'
        return f'{GENERIC_VERIFY_CAUSE}: verify printed nothing'
    except OSError: pass
    return cause

def _tail(path, limit=TAIL):
    try:
        with open(path,'rb') as f:
            f.seek(0,2); n=f.tell(); f.seek(max(0,n-limit)); s=f.read().decode('utf-8','replace')
        rows=s.splitlines(); return rows[1:] if n>limit else rows
    except OSError: return []

def _signal_text(s):
    # Healthy counter lines ("sent=1 done=1 failed=0 pending=3") are not failures: drop zero-valued failure counters before keyword matching.
    t=re.sub(r'\b[a-z][a-z_]*=\d+(?:\.\d+)?s\b',' ',str(s or '').lower())  # phase timings ("retry_failures=0.2s total=8.3s") are durations, not failures
    return re.sub(r'\b(?:failed|failures|errors?|blocked|killed|retry|retries)=0\b',' ',t)

def _norm(s):
    s=str(s or '').lower()
    s=re.sub(r'\b(?:t-|task[-_ ]?)?[0-9a-f]{5,}(?:-[a-z0-9][a-z0-9-]*)?\b',' ',s)
    s=re.sub(r'\b\d{4}-\d\d-\d\d(?:[ t]\d\d:\d\d(?::\d\d)?(?:\.\d+)?)?(?:\s?(?:et|utc|est|edt))?',' ',s)
    s=re.sub(r'\b\d{1,2}:\d\d(?::\d\d)?\s?(?:et|utc|est|edt)?\b',' ',s)
    s=re.sub(r'(?:~|/)?(?:users|tmp|var|private|home)/[^\s,:;]+',' <path> ',s)
    s=re.sub(r'\b[0-9a-f]{7,}\b',' ',s)
    s=re.sub(r'\b\d+(?:\.\d+)?\b',' ',s)
    s=re.sub(r'\b(t-[a-z0-9-]+|[a-z0-9-]*\d{5,}[a-z0-9-]*)\b',' ',s)
    return re.sub(r'[^a-z<>]+',' ',s).strip()[:180] or 'unclassified constraint'

def _classify(key):
    if re.search(r'2fa|login|api key|openai key|safeapi|phantom audio lab|purchase|merge|approval|human escalation needs rodney|needs rodney to sign in|sign in expired',key): return 'human_step'
    if re.search(r'quota|outage|rate limit|session usage.*stop line',key): return 'external'
    if re.search(r'pause|screen|browser|chrome|cpu|load|config',key): return 'config'
    return 'fixable_code'

def _jsonl(path):
    out=[]
    for line in _tail(path):
        try:
            x=json.loads(line)
            if isinstance(x,dict): out.append(x)
        except ValueError: pass
    return out

def _load(path, default):
    try: return json.loads(path.read_text())
    except (OSError,ValueError): return default

def _launchability(q, obs):
    ready=q/'ready'; claimed=q/'dispatch'/'claimed'; queue=obs.get('queue') or {}; cap=obs.get('capacity') or {}
    dirs=[p for p in ready.iterdir() if p.is_dir() and p.name.startswith('T-')] if ready.is_dir() else []
    reason={'claimed':0,'held_lane_or_hold_file':0,'dependencies':0,'not_before':0,'unsupported_lane':0,'missing_approval':0,'invalid_approval':0,'missing_task_or_verify':0,'prohibitions':0,'cpu_staging_cap':0,'finished_in_place':0,'budget_or_provider_blocked':0,'other_dispatch_eligibility':0}
    launch=[]
    for p in dirs:
        match=re.match(r'^(?:T|OS)-[0-9A-Za-z]+',p.name)
        # Claimed folders still get every gate below: a claimed folder that is also held/finished/unapproved is
        # outside dispatch's eligible_ready, and must be named there, not left as the 'other' residual.
        is_claimed=bool(match and (claimed/match.group(0)).exists())
        if is_claimed: reason['claimed']+=1
        if (p/'HOLD').exists(): reason['held_lane_or_hold_file']+=1; continue
        if (p/'RESULT.md').is_file(): reason['finished_in_place']+=1; continue
        deps=p/'DEPENDS_ON'
        if deps.exists() and deps.read_text(errors='ignore').strip(): reason['dependencies']+=1; continue
        if not (p/'TASK.md').is_file() or not (p/'VERIFY.sh').is_file() and not (p/'VERIFY_TASK.md').is_file(): reason['missing_task_or_verify']+=1; continue
        lane=(p/'LANE').read_text(errors='ignore').strip().lower() if (p/'LANE').is_file() else ''
        if lane not in ('headless','gemini','claude'): reason['unsupported_lane']+=1; continue
        if not (p/'APPROVED').is_file(): reason['missing_approval']+=1; continue
        approval=(p/'APPROVED').read_text(errors='replace')
        task_id=re.match(r'^(T-CFIX-\d+|T-\d+|OS-\d+)',p.name)
        if not task_id or not re.search(r'(?mi)^Approved at:[ \t]*\d{4}-\d\d-\d\d[ T]\d\d:\d\d',approval) or not re.search(r'\b'+re.escape(task_id.group(1))+r'\b',approval) or not re.search(r'(?mi)^Approved by:[ \t]*\S',approval): reason['invalid_approval']+=1; continue
        nb=p/'NOT_BEFORE'
        if nb.exists():
            stamp=re.search(r'(\d{4}-\d\d-\d\d[ T]\d\d:\d\d)',nb.read_text(errors='replace'))
            try:
                if not stamp or dt.datetime.fromisoformat(stamp.group(1))>dt.datetime.now(): reason['not_before']+=1; continue
            except ValueError: reason['not_before']+=1; continue
        try:
            import sys as _sys; _sys.path.insert(0,str(Path(__file__).resolve().parent)) if str(Path(__file__).resolve().parent) not in _sys.path else None
            import capacity_guardian as _cg
            if _cg._not_launchable_now(q,p): reason['budget_or_provider_blocked']+=1; continue
        except Exception: pass
        # Dispatch's measured eligible_ready is authoritative when observer APIs differ.
        if not is_claimed: launch.append(p)
    eligible=int(queue.get('eligible',0)); dispatch=int(cap.get('eligible_ready',0)); delta=eligible-dispatch
    gap=max(0,len(dirs)-dispatch)
    # Claimed tasks remain in dispatch's eligible_ready count; CPU saturation blocks launching
    # eligible work, so report those as a separate current-capacity count, not part of the gap.
    gap_reasons=sum(reason[k] for k in reason if k not in ('claimed','cpu_staging_cap','other_dispatch_eligibility'))
    reason['other_dispatch_eligibility']=max(0,gap-gap_reasons)
    reason['cpu_staging_cap']=dispatch if cap.get('cpu_saturated') and int(cap.get('free',0))<=0 else 0
    return {'ready_folders':len(dirs),'obs_queue_eligible':eligible,'dispatch_eligible_ready':dispatch,'launchable_count_measured':dispatch,
            'unlaunchable_count_estimated':gap,'gap_reason_count':gap_reasons,'gap_reason_overflow':max(0,gap_reasons-gap),
            'obs_dispatch_delta':delta,'capacity_blocked_eligible_measured':reason['cpu_staging_cap'],
            'capacity_free':int(cap.get('free',0)),'reasons':reason}

def _latest_postmortems(q, now):
    # postmortems.jsonl is append-only: each update repeats the id, so only the newest row per id counts.
    latest={}
    for i,row in enumerate(_jsonl(q/'state'/'postmortems.jsonl')): latest[row.get('id') or ('row',i)]=row
    for row in latest.values():
        status=str(row.get('status','open')).lower()
        if status in ('resolved','closed','verified'): continue
        # A shipped fix inside its soak window is not an open constraint; an ended or unreadable window still counts.
        if status=='fixed_pending_soak' and _epoch(row.get('soak_until'))>now: continue
        yield row

def _historical(q, now=None):
    groups={}; now=float(now or time.time())
    def add(text, task='', source='', count=1, ts=None):
        if not text: return
        key=_norm(text)
        if key in ('<path>','<time>','<n>','unclassified constraint'): return
        x=groups.setdefault(key,{'key':key,'name':key[:80],'classification':_classify(key),'occurrences':0,'first_seen':ts or 0,'last_seen':ts or 0,'affected_tasks':[],'symptoms':[],'sources':[],'_times':[]})
        x['occurrences']+=count
        if task and task not in x['affected_tasks']: x['affected_tasks'].append(task)
        symptom=str(text)[:240]
        if symptom not in x['symptoms']: x['symptoms'].append(symptom)
        if source and source not in x['sources']: x['sources'].append(source)
        if ts: x['_times'].append(ts); x['first_seen']=min(filter(None,(x['first_seen'],ts))); x['last_seen']=max(x['last_seen'],ts)
    for row in _latest_postmortems(q,now):
        add(row.get('symptom') or row.get('lesson') or row.get('title') or row.get('cause'),row.get('task') or row.get('id'),'postmortems',ts=row.get('created_at_epoch') or 0)
    for line in _tail(q/'events.log'):
        low=_signal_text(line)
        if '\tsession-batch-done\t' in line or '"rc": 0,' in line: low=re.sub(r'"status":\s*"status:\s*(?:blocked|failed)"',' ',low)  # a task's own STATUS result inside a completed batch (rc 0) is a task outcome, not a pipeline constraint
        if any(w in low for w in ('failed','killed','quota','blocked','paused','saturated','browser','chrome_pressure','retry','claimed','dependency')):
            cols=line.split('\t'); task=cols[1] if len(cols)>3 and re.match(r'^(?:T|OS)-',cols[1]) else ''; add(cols[-1] if cols else line,task=task,source='events.log',ts=_epoch(cols[0]) if cols else None)
    att_lines=_tail(q/'dispatch'/'attempts.tsv')
    def _att_base(t): return re.sub(r'\.[ad]\d+$','',t)
    verified_after={}  # base task -> last line index of a VERIFIED attempt; a later pass resolves earlier verify/run failures
    for i,line in enumerate(att_lines):
        c=line.split('\t')
        if len(c)>9 and c[9].strip().upper()=='VERIFIED': verified_after[_att_base(c[0])]=i
    for i,line in enumerate(att_lines):
        cols=line.split('\t')
        if cols and verified_after.get(_att_base(cols[0]),-1)>i: continue  # recovered on a later attempt: history, not a live constraint
        if len(cols)>9 and cols[9].strip().upper()=='DEFERRED': continue  # CFIX deferred: a deferral is not a failure; folder names containing fail/error/retry must not count it
        if len(cols)>9 and any(w in '\t'.join(cols[8:]).lower() for w in ('fail','error','killed','retry','blocked')):
            add(_specific_verify_cause(cols), task=cols[0], source='dispatch/attempts.tsv')
    for row in _jsonl(q/'state'/'operating-loop'/'decisions.jsonl'):
        if str(row.get('status','')).lower() in ('failed','deferred','blocked'):
            add(row.get('situation') or row.get('result') or row.get('key'), row.get('task') or row.get('id'), 'operating_loop/decisions')
    try:
        import csv
        with (q/'needs-rodney.tsv').open(encoding='utf-8',errors='replace',newline='') as fh:
            rows=list(csv.DictReader(fh,delimiter='\t'))
        for row in rows:
            status=(row.get('status') or row.get('state') or '').strip().lower()
            if status in ('open','pending') or status.startswith(('tracked in ','pending:','open:')):
                add('open human escalation needs Rodney', row.get('task') or row.get('task_id') or '', 'needs-rodney.tsv')
    except OSError:
        pass
    breaker=_load(q/'dispatch'/'breaker.json',{})
    if isinstance(breaker,dict):
        for lane,state in breaker.items():
            if isinstance(state,dict) and (state.get('state') in ('open','tripped') or state.get('trips')):
                add(f'{lane} dispatch breaker {state.get("state") or "tripped"}', source='dispatch/breaker.json', count=max(1,int(state.get('trips',0) or 0)))
    for folder in ('failed','held','parked'):
        root=q/folder
        for p in sorted(root.glob('T-*'))[-200:] if root.is_dir() else []:
            txt=''
            for nm in ('RESULT.md','HOLD','TASK.md'):
                try: txt=(p/nm).read_text(errors='ignore')[:800]; break
                except OSError: pass
            add(txt or f'{folder} task',p.name,folder)
    for p in q.glob('ALERT-*.flag'):
        if '.cleared' not in p.name:
            try: add(p.read_text(errors='ignore')[:300] or p.stem,source=p.name)
            except OSError: add(p.stem,source=p.name)
    return groups

def _open_fixes(q):
    out=[]
    for root in (q/'ready',q/'claimed',q/'dispatch'/'claimed',q/'headless',q/'cloud',q/'claude',q/'gemini',q/'bp-slots',q/'screen'):
        if not root.is_dir(): continue
        for p in root.glob('T-*'):
            try: task=(p/'TASK.md').read_text(errors='ignore').lower()
            except OSError: task=''
            if 'constraint fix' in task and not (p/'RESULT.md').exists() and not (p/'HOLD').exists(): out.append(p)
    return out

def _create_fix(q, item, now, data, config):
    if item['classification']!='fixable_code' or _open_fixes(q): return None
    launched=[r for r in _tail(q/'dispatch'/'launched.tsv',600000) if len(r.split('\t'))>2]
    cutoff=now-86400; n24=sum(1 for r in launched if _epoch(r.split('\t')[2])>=cutoff)
    fixes24=sum(1 for f in data.get('fix_history',[]) if _epoch(f.get('started'))>=cutoff)
    cap=float(config.get('capacity_share_24h',.10)); cap=min(.10,max(0,cap))
    if fixes24+1>int(n24*cap): return None
    if int((data.get('launchability') or {}).get('capacity_free',0))<=0 or data.get('value_lanes_starved'): return None
    hypothesis='smallest permanent fix for '+item['key']
    if any(h.get('hypothesis')==hypothesis and h.get('result') in ('failed','not_reduced','recurred') for h in data.get('fix_history',[])): return None
    tid='T-CFIX-'+str(int(now)); slug=re.sub(r'[^a-z0-9]+','-',item['key']).strip('-')[:55] or 'constraint'; folder=q/'ready'/f'{tid}-{slug}'
    if folder.exists(): return None
    folder.mkdir(parents=True); (folder/'evidence').mkdir(); (folder/'APPROVED').write_text(f'Approved by: operating-loop constraint lifecycle\nApproved at: {time.strftime("%Y-%m-%d %H:%M:%S ET",time.localtime(now))}\nBoard row: {tid}\n')
    (folder/'LANE').write_text('headless\n'); (folder/'MODEL_TIER').write_text('low\n'); (folder/'CATEGORY').write_text('maintenance\n'); (folder/'EFFORT').write_text('low\n'); (folder/'ESTIMATE_MIN').write_text('30\n')
    evidence={'root_cause':item['key'],'symptoms':item.get('symptoms',[])[:20], 'affected_tasks':item.get('affected_tasks',[])[:50],
              'sources':item.get('sources',[]), 'occurrences':item.get('occurrences',0), 'test_expectation':'Add a regression test for each distinct historical symptom before changing code.'}
    (folder/'evidence'/'historical-failures.json').write_text(json.dumps(evidence,indent=2,sort_keys=True)+'\n')
    body=(f'# {tid} Constraint fix: {item["name"]}\n\nBoard row: {tid} on the Agent Task Board.\n\n'
          f'Root cause: {item["key"]}. Symptoms: {json.dumps(item["symptoms"][:5])}.\n\n'
          f'Historical failures to replay as regression tests: {json.dumps(item.get("symptoms",[])[:10])}. See evidence/historical-failures.json.\n\n'
          'Smallest permanent fix: diagnose and correct the measured root cause, then add a regression test for each distinct historical symptom.\n\n'
          'Changes only via tools/safe_change.sh. Never loosen permissions, never raise spend caps, and never touch send/post/spend/apply gates or approval rules.\n\n'
          'Write RESULT.md with before/after evidence and verification status.\n')
    (folder/'TASK.md').write_text(body); (folder/'VERIFY.sh').write_text('#!/bin/sh\nset -eu\ncd "${AGENT_QUEUE:-$HOME/agent-queue}"\npython3 -m unittest tests.test_constraints\n'); (folder/'VERIFY.sh').chmod(0o755)
    return str(folder.relative_to(q))

def _epoch(x):
    if isinstance(x,(int,float)): return float(x)
    try:
        if str(x).strip().replace('.','',1).isdigit(): return float(x)
    except (ValueError,TypeError): pass
    try: return dt.datetime.fromisoformat(str(x).replace('Z','+00:00')).timestamp()
    except (ValueError,TypeError):
        try: return time.mktime(time.strptime(str(x)[:19],'%Y-%m-%d %H:%M:%S'))
        except (ValueError,TypeError): return 0

def _window_metrics(q, key, start, end):
    occurrences=blocked=0
    for line in _tail(Path(q)/'events.log'):
        cols=line.split('\t')
        if len(cols)<4: continue
        ts=_epoch(cols[0])
        if not start<=ts<end: continue
        detail=cols[-1]
        if _norm(detail)!=key and key not in _norm(detail): continue
        occurrences+=1
        if any(w in _signal_text(cols[-2]+' '+detail) for w in ('blocked','deferred','waiting','held','failed')): blocked+=1
    hours=max(1/60,(end-start)/3600)
    return {'occurrences':occurrences,'blocked_tasks':blocked,'rate_per_hour':round(occurrences/hours,3)}

def _advance_fix_history(q, history, now):
    for fix in history:
        task=Path(q)/str(fix.get('task',''))
        result=task/'RESULT.md'
        if fix.get('result')=='queued' and result.is_file():
            body=result.read_text(errors='replace')[:5000]
            if re.search(r'(?im)^STATUS:\s*SUCCESS',body):
                fix['result']='implemented'; fix['implemented_at']=now
            elif re.search(r'(?im)^STATUS:\s*(FAILED|BLOCKED)',body):
                fix['result']='failed'; fix['failure_reason']=body[:500]
        start=float(fix.get('started') or 0); key=fix.get('constraint_key')
        if fix.get('result')=='implemented' and key and now>=float(fix.get('implemented_at',now))+float(fix.get('window_seconds',3600)):
            width=float(fix.get('window_seconds',3600)); applied=float(fix.get('implemented_at',now))
            before=_window_metrics(q,key,start-width,start)
            after=_window_metrics(q,key,applied,applied+width)
            fix['after_metrics']=after
            fix['result']='verified' if after['rate_per_hour']<before['rate_per_hour'] and after['blocked_tasks']<=before['blocked_tasks'] else 'not_reduced'
            if fix['result']=='not_reduced': fix['failure_reason']='Equal one-hour before/after windows did not reduce both the event rate and blocked-task count.'
            fix['recovered_task_hours']=round(max(0,before['blocked_tasks']-after['blocked_tasks'])*float(fix.get('window_seconds',3600))/3600,2)
            fix['verification_windows']={'before_start':start-width,'before_end':start,'after_start':applied,'after_end':applied+width}
        if fix.get('result')=='verified' and key:
            recurrence=_window_metrics(q,key,float((fix.get('verification_windows') or {}).get('after_end',now)),now)
            if recurrence['occurrences']:
                fix['result']='recurred'; fix['failure_reason']='Constraint returned after verified fix: '+json.dumps(recurrence,sort_keys=True)
                fix['recurrence_evidence']=recurrence

def _reconcile_fix_classification(q, fix_history, ranked):
    current={x.get('key'):x for x in ranked}
    for fix in fix_history:
        item=current.get(fix.get('constraint_key'))
        if fix.get('result')=='queued' and item and item.get('classification') in ('external','human_step','config'):
            folder=Path(q)/str(fix.get('task',''))
            if not folder.exists():
                candidates=sorted((Path(q)/'parked').glob(folder.name+'*'))
                if candidates: folder=candidates[-1]
            if (folder/'WITHDRAWN.txt').exists():
                evidence='task already withdrawn and parked before launch'
            elif folder.is_dir():
                (folder/'HOLD').write_text('Constraint lifecycle hold: classification is '+item['classification']+'; this fix must not run.\n')
                evidence='task placed on HOLD before launch'
            else:
                evidence='task folder is absent; no task will be recreated'
            fix['result']='refused_classification'; fix['failure_reason']='Queued fix was reclassified as '+item['classification']+' from live evidence; '+evidence+'.'

def snapshot(q, now=None, obs=None, persist=True):
    q=Path(q); now=float(now or time.time()); root=q/'state'/'constraints'
    if (root/'OFF').exists() or (q/'state'/'operating-loop'/'OFF').exists(): return {'disabled':True,'constraints':[],'summary':'Constraints: disabled'}
    obs=obs or {}; groups=_historical(q,now)
    queue=obs.get('queue') or {}; cap=obs.get('capacity') or {}
    if queue.get('eligible') is not None and cap.get('eligible_ready') is not None:
        diag=_launchability(q,obs)
        for reason,n in diag['reasons'].items():
            if n and reason!='claimed': groups.setdefault('launchability '+_norm(reason),{'key':'launchability '+_norm(reason),'name':'launchability '+reason,'classification':'fixable_code' if reason in ('claimed','other_dispatch_eligibility') else 'config','occurrences':0,'first_seen':now,'last_seen':now,'affected_tasks':[],'symptoms':[],'sources':[],'_times':[]})['occurrences']+=int(n)
    else: diag={}
    if cap.get('cpu_saturated'): groups.setdefault('cpu saturation',{'key':'cpu saturation','name':'cpu saturation','classification':'config','occurrences':0,'first_seen':now,'last_seen':now,'affected_tasks':[],'symptoms':[],'sources':[],'_times':[]})['occurrences']+=1
    for p in (q/'PAUSED',q/'screen.lock',q/'screen.sh.lock',q/'state'/'screen'/'PAUSED',q/'state'/'browser'/'PAUSED',q/'browser-parallel.lock',q/'state'/'browser'/'chrome_pressure.json'):
        if p.exists(): groups.setdefault('paused screen browser queue',{'key':'paused screen browser queue','name':'paused screen browser queue','classification':'config','occurrences':0,'first_seen':now,'last_seen':now,'affected_tasks':[],'symptoms':[],'sources':[],'_times':[]})['occurrences']+=1
    for lane,file in (('gemini','GEMINI_QUOTA.txt'),('codex','CODEX_QUOTA.txt'),('claude','CLAUDE_QUOTA.txt')):
        p=q/file
        if p.exists():
            txt=p.read_text(errors='ignore')[:160]; key=_norm(lane+' quota hold '+txt); groups.setdefault(key,{'key':key,'name':lane+' quota hold','classification':'external','occurrences':0,'first_seen':now,'last_seen':now,'affected_tasks':[],'symptoms':[],'sources':[],'_times':[]})['occurrences']+=1
    old=_load(root/'constraints.json',{}); previous={x.get('key'):x for x in old.get('constraints',[])}
    fix_history=old.get('fix_history',[])
    _advance_fix_history(q,fix_history,now)
    for key,x in groups.items():
        prev=previous.get(key)
        if prev:
            live_escalations=(x['key']=='open human escalation needs rodney' and x['sources']==['needs-rodney.tsv'])
            x['first_seen']=prev.get('first_seen') or x['first_seen']
            if not live_escalations:
                x['affected_tasks']=sorted(set(prev.get('affected_tasks',[])+x['affected_tasks']))
                ps=prev.get('symptoms',[]); kept=[y for y in ps if _signal_text(y)==str(y).lower() or re.search(r'\b(?:failed|failures|errors?|blocked|killed|retry|retries)=[1-9]',str(y).lower())]
                x['symptoms']=list(dict.fromkeys(kept+x['symptoms']))[:20]
                # Persisted rows polluted by healthy counter lines (failed=0) must not carry their inflated counts forward.
                x['occurrences']=max(x['occurrences'],prev.get('occurrences',0)) if len(kept)==len(ps) else x['occurrences']
        else: x['first_seen']=now
        x['last_seen']=now
        times=x.pop('_times',[]); age=max(1,(now-(x.get('first_seen') or now))/3600)
        x['blocked_tasks_measured']=len(x['affected_tasks']); x['blocked_tasks_estimated']=max(0,x['occurrences']-x['blocked_tasks_measured'])
        x['blocked_task_hours_measured']=None; x['blocked_task_hours_estimated']=round(x['blocked_tasks_estimated']*.5,2)
        x['wasted_runs_measured']=x['occurrences']; x['compute_minutes_estimated']=x['occurrences']*10
        x['tokens_measured']=None; x['cost_measured_usd']=None; x['missed_opportunity_estimated']=x['blocked_tasks_estimated']; x['human_escalations_measured']=x['occurrences'] if x['classification']=='human_step' else 0
        x['rate_per_hour_estimated']=round(x['occurrences']/age,3); x['effort_score']=1 if x['classification']=='fixable_code' else 5
        x['value_of_removal_estimated']=round(x['blocked_tasks_estimated']*10+x['occurrences'],2); x['rank_score']=round(x['value_of_removal_estimated']/x['effort_score'],2)
        x['verification']='unverified'
    ranked=sorted(groups.values(),key=lambda x:(-x['rank_score'],x['classification'],x['key']))
    _reconcile_fix_classification(q,fix_history,ranked)
    openfix=_open_fixes(q); launched=[r for r in _tail(q/'dispatch'/'launched.tsv',600000) if len(r.split('\t'))>2]; n24=sum(1 for r in launched if _epoch(r.split('\t')[2])>=now-86400)
    config=_load(q/'config'/'constraints.json',{'capacity_share_24h':.10}); config['capacity_share_24h']=min(.10,max(0,float(config.get('capacity_share_24h',.10))))
    data={'constraints':ranked,'fix_history':fix_history,'launchability':diag,'open_fixes':[str(p.relative_to(q)) for p in openfix], 'capacity_share_24h':config['capacity_share_24h']}
    # Keep D-tier maintenance from taking the final slot while A/B work is ready.
    valuable_ready=False
    for folder in (q/'ready').glob('T-*') if (q/'ready').is_dir() else []:
        if (folder/'RESULT.md').exists() or (folder/'HOLD').exists(): continue
        value=(folder/'VALUE').read_text(errors='ignore').strip().upper() if (folder/'VALUE').is_file() else ''
        if value.startswith(('A','B')): valuable_ready=True; break
    data['value_lanes_starved']=valuable_ready and int(diag.get('capacity_free',0))<=1
    if ranked and not openfix:
        candidate=next((x for x in ranked if x['classification']=='fixable_code'),None)
        if candidate:
            folder=_create_fix(q,candidate,now,data,config)
            if folder:
                rec={'fix_id':'CF-'+str(int(now)),'task':folder,'constraint_key':candidate['key'],'hypothesis':'smallest permanent fix for '+candidate['key'],'started':now,'result':'queued','before_metrics':{'occurrences':candidate['occurrences'],'blocked_tasks':candidate['blocked_tasks_measured'],'rate_per_hour':candidate['rate_per_hour_estimated'],**_window_metrics(q,candidate['key'],now-3600,now)},'before_window':{'start':now-3600,'end':now},'window_seconds':3600,'after_metrics':None}
                fix_history.append(rec); data['open_fixes']=[folder]
    verified=sum(1 for h in fix_history if h.get('result') in ('verified','recurred')); implemented=sum(1 for h in fix_history if h.get('result') in ('implemented','verified','not_reduced','recurred'))
    latest_verified=max((float(h.get('implemented_at',h.get('started',0))) for h in fix_history if h.get('result') in ('verified','recurred')),default=None)
    newly_revealed=sum(1 for x in ranked if latest_verified is not None and float(x.get('first_seen') or 0)>latest_verified)
    metrics={'constraints_identified':len(ranked),'estimated_capacity_lost_task_hours':round(sum(x['blocked_task_hours_estimated'] or 0 for x in ranked),2),'measured_capacity_lost_task_hours':None,'fixes_implemented':implemented,'fixes_verified':verified,'capacity_recovered_task_hours':sum(float(h.get('recovered_task_hours',0)) for h in fix_history),'recurrences_prevented':sum(1 for h in fix_history if h.get('result')=='refused_identical_failed_hypothesis'),'fixes_refused_classification':sum(1 for h in fix_history if h.get('result')=='refused_classification'),'new_constraints_revealed':newly_revealed,'launchability':diag}
    summary=f"Constraints: top={(ranked[0]['name'] if ranked else 'none')} ({ranked[0]['occurrences'] if ranked else 0} evidence), fixes verified {verified}/{implemented}, recovered {metrics['capacity_recovered_task_hours']} task-h"
    result={'generated':now,'constraints':ranked,'human_steps':[x for x in ranked if x['classification']=='human_step'],'summary':summary,'launchability':diag,'fix_history':fix_history,'open_fixes':data['open_fixes'],'metrics':metrics}
    if persist:
        root.mkdir(parents=True,exist_ok=True); (root/'constraints.json').write_text(json.dumps(result,indent=2,sort_keys=True)+'\n'); (root/'metrics.json').write_text(json.dumps(metrics,indent=2,sort_keys=True)+'\n')
        with (root/'history.jsonl').open('a') as f: f.write(json.dumps({'generated':now,'constraints':[{k:x.get(k) for k in ('key','occurrences','rank_score','classification')} for x in ranked]})+'\n')
    return result

def summary(q):
    try: return _load(Path(q)/'state'/'constraints'/'constraints.json',{}).get('summary','Constraints: not measured')
    except Exception: return 'Constraints: not measured'
