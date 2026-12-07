#!/usr/bin/env python3
"""Small, capped qualitative advisor for the existing operating loop."""
from __future__ import annotations
import argparse, hashlib, json, os, re, sys, time, urllib.error, urllib.request, uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / 'config' / 'ai_decide.json'
SCHEMA = {"type":"object","additionalProperties":False,"required":["recommended_action","detail","reasoning_summary","confidence","alternatives","requires_approval","approval_reason"],"properties":{"recommended_action":{"type":"string"},"detail":{"type":"string"},"reasoning_summary":{"type":"string"},"confidence":{"type":"number"},"alternatives":{"type":"array","items":{"type":"string"}},"requires_approval":{"type":"boolean"},"approval_reason":{"type":"string"}}}

def _config(): return json.loads(CONFIG.read_text())
def _state(): return ROOT / 'state' / 'ai_decide'
def _jsonl(p):
    try: return [json.loads(x) for x in p.read_text().splitlines() if x.strip()]
    except (OSError, ValueError): return []
def _write(row):
    p=_state()/'ledger.jsonl'; p.parent.mkdir(parents=True,exist_ok=True)
    with p.open('a') as f: f.write(json.dumps(row,ensure_ascii=True,separators=(',',':'))+'\n')
def _key():
    for name in ('agent-queue','screenhawk'):
        p=Path.home()/'.config'/name/'openai.env'
        try:
            for line in p.read_text().splitlines():
                m=re.fullmatch(r'OPENAI_API_KEY\s*=\s*(.+)',line.strip())
                if m and m.group(1).strip(): return m.group(1).strip(), ('dedicated' if name=='agent-queue' else 'screenhawk-fallback')
        except OSError: pass
    return '', 'none'
def _norm(x):
    if isinstance(x,dict): return {k:_norm(v) for k,v in sorted(x.items())}
    if isinstance(x,list): return [_norm(v) for v in x]
    if isinstance(x,str): return re.sub(r'\s+',' ',x).strip()
    return x
def _valid(d,trigger,cfg):
    if not isinstance(d,dict) or set(d)!=set(SCHEMA['properties']): return False
    if d['recommended_action'] not in cfg['actions'][trigger]: return False
    if not isinstance(d['reasoning_summary'],str) or len(d['reasoning_summary'])>600: return False
    if not isinstance(d['confidence'],(int,float)) or not 0<=d['confidence']<=1: return False
    if not isinstance(d['alternatives'],list) or not all(isinstance(x,str) for x in d['alternatives']): return False
    if not isinstance(d['requires_approval'],bool) or not isinstance(d['approval_reason'],str): return False
    return isinstance(d['detail'],str)
def _fallback(trigger,situation,why):
    actions=_config()['actions'][trigger]
    action='keep_rule' if 'keep_rule' in actions else actions[0]
    return {'recommended_action':action,'detail':'Deterministic existing rule retained','reasoning_summary':str(why)[:600], 'confidence':0.0,'alternatives':[],'requires_approval':False,'approval_reason':'','model':'deterministic','cached':False,'decision_id':str(uuid.uuid4()),'fallback':True}
def _day(row): return row.get('ts','')[:10]
def _request(key,model,trigger,situation,cfg):
    prompt={'trigger':trigger,'situation':situation,'allowed_actions':cfg['actions'][trigger], 'instructions':'Choose only an allowed action. Do not propose sends, public posts, purchases, job applications, disclosure of personal data, or binding commitments. Reject acquisitions and buying existing businesses. Prefer useful outcomes for people, ability to execute, compounding; revenue is a small bonus.'}
    payload={'model':model,'input':[{'role':'user','content':json.dumps(prompt,ensure_ascii=True)}], 'text':{'format':{'type':'json_schema','name':'ai_decision','strict':True,'schema':SCHEMA}},'max_output_tokens':700}
    req=urllib.request.Request('https://api.openai.com/v1/responses',data=json.dumps(payload).encode(),headers={'Authorization':'Bearer '+key,'Content-Type':'application/json'},method='POST')
    with urllib.request.urlopen(req,timeout=cfg['timeout_seconds']) as res: raw=json.loads(res.read())
    text=''.join(x.get('text','') for o in raw.get('output',[]) for x in o.get('content',[]) if x.get('type')=='output_text')
    usage=raw.get('usage') or {}
    return json.loads(text), {'input':int(usage.get('input_tokens',0)),'output':int(usage.get('output_tokens',0))}
def _cost(model,tokens,cfg):
    price=cfg['prices_per_million_tokens'].get(model,{})
    return (tokens['input']*float(price.get('input',0))+tokens['output']*float(price.get('output',0)))/1_000_000
def _reserve(model,situation,cfg):
    # Treat each UTF-8 byte as a token for a conservative prompt bound, plus the full output allowance.
    raw=json.dumps(situation,ensure_ascii=True).encode('utf-8')
    return _cost(model,{'input':len(raw)+1200,'output':700},cfg)
def _policy(action,trigger):
    # Ask the canonical policy gate to authorize a local, non-external launch decision.
    try:
        sys.path.insert(0,str(ROOT/'tools'))
        import policy
        d=policy.check({'kind':'launch','caller':'ai_decide','queue':str(ROOT),'manual':True,'disk_free_gb':policy.disk_free_gb(ROOT)},log=False)
        return d.verdict if d.allowed else 'hold'
    except Exception: return 'hold'
def _decide_impl(trigger, situation: dict, *, dry_run=False) -> dict:
    cfg=_config()
    if trigger not in cfg['actions'] or not isinstance(situation,dict): raise ValueError('unsupported trigger or situation')
    sh=hashlib.sha256(json.dumps([trigger,_norm(situation)],sort_keys=True,separators=(',',':')).encode()).hexdigest()
    rows=_jsonl(_state()/'ledger.jsonl'); now=time.time(); iso=datetime.now(timezone.utc).isoformat()
    cached=next((r for r in reversed(rows) if r.get('situation_hash')==sh and now-float(r.get('epoch',0))<=cfg['cache_ttl_seconds'] and r.get('validated')),None)
    if cached:
        out={k:cached[k] for k in ('recommended_action','detail','reasoning_summary','confidence','alternatives','requires_approval','approval_reason','model','decision_id')}; out.update(cached=True, fallback=cached.get('fallback',False))
        _write({'ts':iso,'epoch':now,'decision_id':out['decision_id'],'trigger':trigger,'situation_hash':sh,'model':out['model'],'tokens':{'input':0,'output':0},'est_cost':0.0,'cached':True,'action':out['recommended_action'],'recommended_action':out['recommended_action'],'confidence':out['confidence'],'requires_approval':out['requires_approval'],'policy_verdict':'cached','executed':False,'validated':True,'fallback':out['fallback']})
        return out
    if dry_run or not cfg.get('enabled') or (ROOT/'state'/'AI_DECIDE_OFF').exists(): return _fallback(trigger,situation,'dry run or disabled')
    key,source=_key()
    if not key: return _fallback(trigger,situation,'no configured API key')
    today=datetime.now().astimezone().date().isoformat(); month=today[:7]
    calls=[r for r in rows if not r.get('cached') and _day(r)==today]
    daycost=sum(float(r.get('est_cost',0)) for r in rows if _day(r)==today)
    moncost=sum(float(r.get('est_cost',0)) for r in rows if _day(r)[:7]==month)
    breaker=_jsonl(_state()/'breaker.jsonl'); last=breaker[-1] if breaker else {}
    if float(last.get('off_until',0))>now: return _fallback(trigger,situation,'circuit breaker open')
    if len(calls)>=cfg['max_calls_per_day'] or daycost+_reserve(cfg['cheap_model'],situation,cfg)>cfg['daily_cost_cap_usd'] or moncost+_reserve(cfg['cheap_model'],situation,cfg)>cfg['monthly_cost_cap_usd']: return _fallback(trigger,situation,'local usage cap reached')
    complexity=int(situation.get('complexity_score',0) or 0); model=cfg['cheap_model']; errors=0; tokens={'input':0,'output':0}; result=None
    for attempt in range(min(2,1+int(cfg['max_retries']))):
        try:
            result,tokens=_request(key,model,trigger,situation,cfg)
            if not _valid(result,trigger,cfg): raise ValueError('structured response failed schema or enum validation')
            break
        except Exception as e:
            errors+=1
            if attempt==0: time.sleep(min(3,int(cfg['retry_backoff_seconds'])))
            else: result=None
    if result is None:
        errs=int(last.get('errors',0))+errors
        _write({'ts':iso,'epoch':now,'trigger':trigger,'situation_hash':sh,'model':model,'tokens':tokens,'est_cost':0.0,'cached':False,'action':'fallback','confidence':0,'policy_verdict':'fallback','executed':False,'key_source':source,'errors':errs})
        p=_state()/'breaker.jsonl'; p.parent.mkdir(parents=True,exist_ok=True)
        with p.open('a') as f: f.write(json.dumps({'errors':errs,'off_until':now+cfg['circuit_seconds'] if errs>=cfg['circuit_errors'] else 0})+'\n')
        return _fallback(trigger,situation,'API error or invalid structured response')
    cost=_cost(model,tokens,cfg); used=sum(1 for r in rows if r.get('escalated') and _day(r)==today)
    if complexity>=cfg['strong_complexity_threshold'] and result['confidence']<cfg['escalation_confidence_threshold'] and used<cfg['max_escalations_per_day']:
        if daycost+cost+_reserve(cfg['strong_model'],situation,cfg)<cfg['daily_cost_cap_usd'] and moncost+cost+_reserve(cfg['strong_model'],situation,cfg)<cfg['monthly_cost_cap_usd']:
            try:
                strong,tok2=_request(key,cfg['strong_model'],trigger,situation,cfg)
                if _valid(strong,trigger,cfg): result,tokens,model=strong,{'input':tok2['input'],'output':tok2['output']},cfg['strong_model']; cost += _cost(model,tok2,cfg); result['_escalated']=True
            except Exception: pass
    verdict=_policy(result['recommended_action'],trigger)
    fallback=result['confidence']<cfg['low_confidence_threshold'] or verdict!='allow'
    if fallback: result=_fallback(trigger,situation,'low confidence or policy veto; deterministic existing rule retained')
    did=str(uuid.uuid4()); out={**result,'model':model,'cached':False,'decision_id':did,'fallback':fallback}
    if not fallback:
        bp=_state()/'breaker.jsonl'; bp.parent.mkdir(parents=True,exist_ok=True)
        with bp.open('a') as f: f.write(json.dumps({'errors':0,'off_until':0})+'\n')
    _write({'ts':iso,'epoch':now,'decision_id':did,'trigger':trigger,'situation_hash':sh,'model':model,'tokens':tokens,'est_cost':cost,'cached':False,'action':out['recommended_action'],'recommended_action':out['recommended_action'],'detail':out['detail'],'reasoning_summary':out['reasoning_summary'],'confidence':out['confidence'],'alternatives':out['alternatives'],'requires_approval':out['requires_approval'],'approval_reason':out['approval_reason'],'policy_verdict':verdict,'executed':False,'key_source':source,'validated':True,'fallback':fallback,'escalated':bool(result.get('_escalated'))})
    return out

def decide(trigger, situation: dict, *, dry_run=False) -> dict:
    result = _decide_impl(trigger, situation, dry_run=dry_run)
    try:
        import ai_learn
        ai_learn.record_decision(trigger, situation, result, _config())
    except Exception:
        pass  # learning memory must never interrupt the operating loop
    return result


def record_outcome(decision_id, improved: bool|None, note=''):
    rows=_jsonl(_state()/'ledger.jsonl'); target=next((x for x in rows if x.get('decision_id')==decision_id),None)
    if target is None: return False
    p=_state()/'outcomes.jsonl'; p.parent.mkdir(parents=True,exist_ok=True)
    with p.open('a') as f: f.write(json.dumps({'ts':datetime.now(timezone.utc).isoformat(),'decision_id':decision_id,'improved':improved,'note':re.sub(r'\s+',' ',str(note))[:300]},ensure_ascii=True)+'\n')
    return True

def stats():
    rows=_jsonl(_state()/'ledger.jsonl'); outs=_jsonl(_state()/'outcomes.jsonl'); today=datetime.now().astimezone().date().isoformat(); month=today[:7]
    calls=[r for r in rows if not r.get('cached') and r.get('decision_id')]; hits=sum(bool(r.get('cached')) for r in rows); approvals=sum(bool(r.get('requires_approval')) for r in rows)
    result={'calls':len(calls),'cost_today_usd':round(sum(float(r.get('est_cost',0)) for r in rows if _day(r)==today),6),'cost_month_usd':round(sum(float(r.get('est_cost',0)) for r in rows if _day(r)[:7]==month),6),'cache_hit_rate':round(hits/max(1,hits+len(calls)),4),'approval_rate':round(approvals/max(1,len(rows)),4),'improved_outcome_rate':round(sum(o.get('improved') is True for o in outs)/max(1,sum(isinstance(o.get('improved'),bool) for o in outs)),4)}
    return result

def main():
    p=argparse.ArgumentParser(); p.add_argument('--trigger'); p.add_argument('--situation-file'); p.add_argument('--dry-run',action='store_true'); p.add_argument('--stats',action='store_true'); a=p.parse_args()
    if a.stats: print(json.dumps(stats(),sort_keys=True)); return
    if not a.trigger or not a.situation_file: p.error('--trigger and --situation-file required')
    print(json.dumps(decide(a.trigger,json.loads(Path(a.situation_file).read_text()),dry_run=a.dry_run),sort_keys=True))
if __name__=='__main__': main()
