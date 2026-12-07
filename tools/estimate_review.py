#!/usr/bin/env python3
"""Record and report estimate accuracy from queue outcomes and task evidence."""
from __future__ import annotations
import argparse, csv, datetime as dt, fcntl, hashlib, json, os, re, statistics, sys
from pathlib import Path

Q = Path(os.environ.get('AQ_ROOT', Path.home() / 'agent-queue'))
ET = dt.timezone(dt.timedelta(hours=-5))
DATA = Q / 'state' / 'estimates.jsonl'
TERMINAL = {'SUCCESS', 'FAILED', 'BLOCKED', 'PARKED', 'NEEDS_ATTENTION', 'EMPTY'}

def parse_time(value):
    try:
        out = dt.datetime.fromisoformat(str(value))
        return out if out.tzinfo else out.replace(tzinfo=ET)
    except (ValueError, TypeError):
        return None

def rows_tsv(path):
    try:
        with path.open(newline='', errors='replace') as f:
            return list(csv.DictReader(f, delimiter='\t'))
    except OSError:
        return []

def task_type(folder):
    try:
        import pipeline_ahead
        return pipeline_ahead.classify_folder(folder)
    except Exception:
        return (folder / 'CATEGORY').read_text(errors='replace').strip() if (folder / 'CATEGORY').exists() else 'unknown'

def text_file(path):
    try: return path.read_text(errors='replace')
    except OSError: return ''

def why_gap(folder, status, actual, estimate, output=''):
    blob = '\n'.join((output, text_file(folder / 'RESULT.md'), text_file(folder / 'verify.log'))).lower()
    for pattern, reason in ((r'retry|attempt-[2-9]|re-queued|requeued', 'retries'),
      (r'screen|desktop|yield|waiting for idle', 'waiting on screen'),
      (r'human|rodney|approval|credential|2fa|passkey', 'blocked on human'),
      (r'scope|expanded|additional|more than stated', 'scope bigger than stated'),
      (r'network|timeout|environment|dependency|build failed|runner', 'environment broken'),
      (r'quota|rate limit', 'provider quota')):
        if re.search(pattern, blob): return reason
    if status in ('BLOCKED','PARKED','NEEDS_ATTENTION'): return 'blocked or parked, reason unavailable'
    if estimate and actual > estimate * 1.5: return 'work took longer, reason unavailable'
    if estimate and actual < estimate * .5: return 'work took less time, reason unavailable'
    return 'estimate matched, no miss reason'

def agent_for(lane):
    return {'headless':'Codex','cloud':'Codex Cloud','claude':'Claude Code','gemini':'Antigravity','browser-parallel':'Codex browser','screen':'Codex screen'}.get((lane or '').strip().lower(),lane or 'unknown')


_STAGED_TIMES=None
def staged_times():
    global _STAGED_TIMES
    if _STAGED_TIMES is not None: return _STAGED_TIMES
    values={}
    for path in (Q/'events.log',Q/'ready'/'events.log'):
        try: lines=path.read_text(errors='replace').splitlines()
        except OSError: continue
        for line in lines:
            parts=line.split('\t')
            if len(parts)<4 or parts[2]!='dispatch-waiting': continue
            task=parts[1].split('.')[0]
            try: stamp=dt.datetime.strptime(parts[0][:19],'%Y-%m-%d %H:%M:%S').replace(tzinfo=ET)
            except ValueError: continue
            if task not in values or stamp<values[task]: values[task]=stamp
    _STAGED_TIMES=values
    return values
def staged_time(folder):
    pieces=folder.name.split('-',2); tid='-'.join(pieces[:2]) if len(pieces)>1 else folder.name
    value=staged_times().get(tid)
    if value: return value
    try: return dt.datetime.fromtimestamp(folder.stat().st_birthtime,ET)
    except (AttributeError,OSError): return None


def make_record(folder, task_id, key, started, finished, status, lane, model, attempts, value, output=''):
    est_path = folder / 'ESTIMATE_MIN'
    try: estimate = float(text_file(est_path).split()[0])
    except (ValueError, IndexError): estimate = 0.0
    start, end = parse_time(started), parse_time(finished)
    actual = max(0.0, (end-start).total_seconds()/60) if start and end else 0.0
    queued = staged_time(folder)
    wait = max(0.0, (start-queued).total_seconds()/60) if start and queued else None
    result = {'task_id':task_id, 'key':key, 'status':status, 'estimate_min':estimate,
      'actual_min':round(actual,3), 'queue_wait_min':round(wait,3) if wait is not None else None,
      'started':started, 'finished':finished, 'lane':lane or 'unknown', 'agent_model':model or lane or 'unknown',
      'task_type':task_type(folder), 'agent':agent_for(lane), 'attempts':int(attempts or 1), 'value':value or 'unknown',
      'ratio':round(actual/estimate,4) if estimate else None,
      'why':why_gap(folder,status,actual,estimate,output)}
    return result

def append_record(row):
    DATA.parent.mkdir(parents=True, exist_ok=True)
    with DATA.open('a', encoding='utf-8') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps(row, sort_keys=True, ensure_ascii=False)+'\n'); f.flush(); os.fsync(f.fileno())
        fcntl.flock(f, fcntl.LOCK_UN)

def load_records():
    latest={}
    try:
        for line in DATA.read_text(errors='replace').splitlines():
            try: row=json.loads(line)
            except ValueError: continue
            if row.get('key'): latest[str(row['key'])]=row
    except OSError: pass
    return [r for r in latest.values() if r.get('status') in TERMINAL]

def dedup_key(row): return str(row.get('key') or row.get('task_id'))


_FOLDER_IDX=None
def folder_index():
    """Map task id (T-123, OS-456) to a ticket folder, including archive/ after moves."""
    global _FOLDER_IDX
    if _FOLDER_IDX is not None:
        return _FOLDER_IDX
    idx={}
    def add(p):
        if not p.is_dir():
            return
        name=p.name
        parts=name.split('-')
        if len(parts)>=2 and parts[0] in ('T','OS') and parts[1]:
            tid=parts[0]+'-'+parts[1]
            prev=idx.get(tid)
            # Prefer a slug folder (T-123-name) over a bare claimed id (T-123).
            if prev is None or (name!=tid and (prev.name==tid or len(name)>len(prev.name))):
                idx[tid]=p
        idx.setdefault(name,p)
    for root in (Path.home(),Q/'ready',Q/'done',Q/'parked',Q/'completed',Q/'superseded'):
        if not root.is_dir():
            continue
        try:
            if root == Path.home():
                candidates = root.glob('T-*')
            else:
                candidates = (p for pat in ('T-*','OS-*') for p in root.glob(pat))
            for p in candidates: add(p)
        except OSError:
            pass
    arch=Q/'archive'
    if arch.is_dir():
        try:
            for p in arch.glob('*/home-t-leftovers/T-*'):
                add(p)
            for p in arch.glob('*/T-*'):
                add(p)
        except OSError:
            pass
    _FOLDER_IDX=idx
    return idx

def backfill(days=7):
    global _FOLDER_IDX
    _FOLDER_IDX=None  # re-index each run so folders moved to archive/ are found
    cutoff=dt.datetime.now(ET)-dt.timedelta(days=days)
    attempt_rows=rows_tsv(Q/'dispatch'/'attempts.tsv')
    bytask={}
    for row in attempt_rows: bytask.setdefault(row.get('task_id',''),[]).append(row)
    outcomes=[]
    try: raw=(Q/'dispatch'/'outcomes.tsv').read_text(errors='replace').splitlines()
    except OSError: raw=[]
    for line in raw:
        c=line.split('\t')
        if len(c)<7: continue
        key,start,end,status,method,seconds,verdict=c[:7]
        if not key.startswith(('T-','OS-')): continue
        outcomes.append({'key':key,'task_id':key.split('.')[0],'started':start,'finished':end,'status':status.upper(),'method':method,'verdict':verdict.upper()})
    byout={}
    for row in outcomes: byout.setdefault(row['task_id'],[]).append(row)
    prior=load_records(); existing={dedup_key(r):r for r in prior}
    count=0
    final_keys={}
    for task_id, runs in byout.items():
        ledger=bytask.get(task_id,[])
        ledger.sort(key=lambda r:(r.get('recorded') or r.get('finished') or ''))
        final=ledger[-1] if ledger else {}
        stage=(final.get('stage') or '').upper()
        if ledger and stage not in ('VERIFIED','BLOCKED','NEEDS_ATTENTION','EMPTY','PARKED','RUN_FAILED'):
            continue
        if stage=='RUN_FAILED' and not (int(final.get('attempt') or 1)>=3):
            continue
        final_key=final.get('key') or max(runs,key=lambda r:r['finished'])['key']
        final_keys[task_id]=final_key
        final_run=next((r for r in runs if r['key']==final_key),None)
        if final_run is None:
            final_run=max(runs,key=lambda r:r['finished'])
            final_key=final_run['key']
        final_time=final.get('recorded') or final.get('finished') or final_run['finished']
        finish_dt=parse_time(final_time)
        if not finish_dt or finish_dt<cutoff: continue
        status={'VERIFIED':'SUCCESS','NEEDS_ATTENTION':'FAILED','RUN_FAILED':'FAILED','EMPTY':'FAILED'}.get(stage,stage) if stage else final_run['status']
        if status=='SUCCESS' and final_run['verdict']!='PASS': continue
        folder_text=final.get('folder') or ''
        folder=Path(folder_text) if folder_text else None
        if not folder or not folder.is_dir():
            folder=folder_index().get(task_id)
        if not folder: continue
        starts=[parse_time(r['started']) for r in runs]
        starts=[v for v in starts if v and v<=finish_dt]
        if ledger:
            starts += [parse_time(r['started']) for r in ledger if parse_time(r.get('started')) and parse_time(r.get('started'))<=finish_dt]
        starts=[v for v in starts if v]
        started=min(starts).isoformat() if starts else final_run['started']
        model=text_file(folder/'MODEL').strip() or final_run['method']
        lane=final.get('lane') or text_file(folder/'LANE').strip() or 'unknown'
        value=text_file(folder/'VALUE').strip()[:1] or 'unknown'
        row=make_record(folder,task_id,final_key,started,finish_dt.isoformat(),status,lane,model,
                        max([int(r.get('attempt') or 1) for r in ledger] or [1]),value,final_run['verdict'])
        old=existing.get(final_key)
        if old and old.get('actual_min',0)>0 and old.get('estimate_min',0)>0 and old.get('started')==row.get('started') and old.get('finished')==row.get('finished') and old.get('lane')==row.get('lane') and old.get('task_type')==row.get('task_type') and old.get('queue_wait_min')==row.get('queue_wait_min'): continue
        if row['actual_min']<=0: continue
        append_record(row); existing[final_key]=row; count+=1
    # Prior backfill versions could have picked intermediate retries or used the wrong folder. Append
    # corrections for every non-final key and every row whose timing differs from ledger evidence.
    for key, old in list(existing.items()):
        task_id=key.split('.')[0]
        final_key=final_keys.get(task_id)
        if final_key and key != final_key:
            tombstone=dict(old); tombstone.update({'status':'SUPERSEDED','ratio':None,'why':'intermediate attempt; final task row is '+final_key})
            append_record(tombstone); existing[key]=tombstone
            continue
        if old.get('actual_min',0)>0: continue
        match=next((r for r in outcomes if r['key']==key),None)
        if match and match.get('status') not in TERMINAL:
            tombstone=dict(old); tombstone.update({'status':match['status'],'actual_min':0.0,'ratio':None,
                'why':'excluded nonterminal outcome '+match['status']})
            append_record(tombstone); existing[key]=tombstone
    return count

def ratio(records, lane=None, kind=None):
    vals=[float(r['ratio']) for r in records if r.get('ratio') and (not lane or r.get('lane')==lane) and (not kind or r.get('task_type')==kind)]
    return statistics.median(vals) if vals else None

def calibrate_folder(folder, queue=None):
    folder=Path(folder); queue=Path(queue or Q)
    try: est=float(text_file(folder/'ESTIMATE_MIN').split()[0])
    except (ValueError,IndexError): return None
    lane=text_file(folder/'LANE').strip() or 'headless'; kind=task_type(folder)
    rs=load_records(); factor=ratio(rs,lane,kind)
    basis='lane/type'
    if factor is None: factor=ratio(rs,lane); basis='lane'
    if factor is None: factor=ratio(rs); basis='overall'
    if factor is None: factor=1.0; basis='no-history'
    value=max(1,round(est*factor))
    (folder/'ESTIMATE_CALIBRATED').write_text(f'{value}\n')
    return {'estimate_min':est,'calibrated_min':value,'ratio':round(factor,4),'basis':basis,'lane':lane,'task_type':kind}


def append_lesson(records, groups):
    """Append a short daily lesson only when the accuracy pattern signature changes."""
    lesson=Q/'LESSONS.md'
    if not lesson.is_file(): return
    signature_data=sorted((k[0],k[1],round(v[0],2),round(v[1]),v[2]) for k,v in groups.items())
    signature=hashlib.sha256(json.dumps(signature_data,sort_keys=True).encode()).hexdigest()[:12]
    text=text_file(lesson)
    prior=re.findall(r'Estimate calibration daily summary \[([0-9a-f]{12})\]',text)
    if prior and prior[-1]==signature: return
    if not signature_data: return
    med=statistics.median(float(r['ratio']) for r in records if r.get('ratio') is not None) if any(r.get('ratio') is not None for r in records) else None
    if med is None: return
    line=(f"\n\n## Estimate calibration daily summary [{signature}]\n\n"
          f"{dt.datetime.now(ET).strftime('%Y-%m-%d')} ET: {len(records)} terminal tickets; "
          f"overall median actual/estimate ratio {med:.2f}. See `tools/estimate_review.py --report` for lane, agent, type, and miss-reason detail.\n")
    with lesson.open('a',encoding='utf-8') as f:
        fcntl.flock(f,fcntl.LOCK_EX); f.write(line); f.flush(); os.fsync(f.fileno()); fcntl.flock(f,fcntl.LOCK_UN)

def report():
    records=load_records(); groups={}
    for field in ('lane','agent','agent_model','task_type'):
        for key in sorted({str(r.get(field) or 'unknown') for r in records}):
            vals=[r for r in records if str(r.get(field) or 'unknown')==key and r.get('ratio') is not None]
            if not vals: continue
            within=sum(.5<=float(r['ratio'])<=1.5 for r in vals)*100/len(vals)
            groups[(field,key)]=(statistics.median(float(r['ratio']) for r in vals),within,len(vals))
    lines=[f'ESTIMATE REVIEW rows={len(records)}']
    for field in ('lane','agent','agent_model','task_type'):
        lines.append(f'[{field}]')
        for (f,key),(med,pct,n) in sorted(groups.items()):
            if f==field: lines.append(f'{key}: median_ratio={med:.2f} within_0.5x_1.5x={pct:.0f}% n={n}')
    miss=[r for r in records if r.get('ratio') is not None and not .5<=float(r['ratio'])<=1.5]
    reasons={}
    for r in miss: reasons[r.get('why','unknown')]=reasons.get(r.get('why','unknown'),0)+1
    lines.append('[top miss reasons]')
    lines.extend(f'{k}: {v}' for k,v in sorted(reasons.items(),key=lambda x:(-x[1],x[0]))[:5])
    output='\n'.join(lines)
    append_lesson(records, groups)
    print(output)
    return output

def record_cli(args):
    folder=Path(args.folder); key=args.key; task=key.split('.')[0]
    records=load_records()
    if key in {dedup_key(r) for r in records}: return 0
    attempts=rows_tsv(Q/'dispatch'/'attempts.tsv'); a=next((r for r in reversed(attempts) if r.get('key')==key),{})
    data=json.loads(text_file(folder/'attempts.json') or '{}'); ats=data.get('attempts',[]) if isinstance(data,dict) else []
    started=min((x.get('started','') for x in ats if x.get('started')),default=args.started)
    row=make_record(folder,task,key,started,args.finished,args.status.upper(),a.get('lane') or text_file(folder/'LANE').strip(),text_file(folder/'MODEL').strip() or args.agent_model,len(ats) or 1,text_file(folder/'VALUE').strip()[:1] or 'unknown',args.why)
    append_record(row); print(json.dumps(row,sort_keys=True)); return 0

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--report',action='store_true'); ap.add_argument('--backfill',action='store_true'); ap.add_argument('--days',type=int,default=7)
    ap.add_argument('--calibrate',action='store_true'); ap.add_argument('--calibrate-folder'); ap.add_argument('--record',action='store_true'); ap.add_argument('--folder'); ap.add_argument('--key'); ap.add_argument('--started'); ap.add_argument('--finished'); ap.add_argument('--status',default=''); ap.add_argument('--agent-model',default=''); ap.add_argument('--why',default='')
    a=ap.parse_args()
    if a.backfill: print(f'backfilled={backfill(a.days)}')
    if a.record: return record_cli(a)
    if a.calibrate_folder:
        calibrate_folder(Path(a.calibrate_folder)); return 0
    if a.calibrate:
        for folder in folder_index().values():
            if (folder / 'ESTIMATE_MIN').is_file(): calibrate_folder(folder)
        return 0
    if a.backfill or a.report: report()
    return 0
if __name__=='__main__': raise SystemExit(main())
