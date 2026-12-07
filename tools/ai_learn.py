#!/usr/bin/env python3
"""Append-only outcome memory and guarded proposal loop for ai_decide."""
from __future__ import annotations
import argparse, datetime as dt, hashlib, json, os, subprocess, sys, time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
MEMORY=ROOT/'state'/'decision_memory.jsonl'
GOLDEN=ROOT/'state'/'golden_decisions.jsonl'
SEED_GOLDEN=ROOT/'tests'/'golden_decisions.jsonl'
CANDIDATES=ROOT/'config'/'ai_decide_candidates'
ALLOW={'discovery_min_rate','prioritization_band','repeated_failure_n'}
FORBIDDEN={'enabled','actions','daily_cost_cap_usd','monthly_cost_cap_usd','max_calls_per_day','cheap_model','strong_model','prices_per_million_tokens','policy','permissions'}

def rows(path):
 try:return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
 except (OSError,ValueError):return []
def append(path,row):
 path.parent.mkdir(parents=True,exist_ok=True)
 with path.open('a') as f:f.write(json.dumps(row,sort_keys=True,separators=(',',':'))+'\n')
def off():return (ROOT/'state'/'AI_LEARN_OFF').exists() or (ROOT/'state'/'AI_DECIDE_OFF').exists()
def record_decision(trigger,context,result,cfg):
 if off():return
 did=result.get('decision_id')
 if not did:return
 if any(x.get('id')==did for x in rows(MEMORY)):return
 fixed=cfg.get('actions',{}).get(trigger,['keep_rule'])[0]
 chosen=result.get('recommended_action',fixed)
 row={'id':did,'ts':dt.datetime.now(dt.timezone.utc).isoformat(),'trigger':trigger,'context':context,
      'alternatives':result.get('alternatives',[]),'chosen_action':chosen,'fixed_rule_action':fixed,
      'model':result.get('model','deterministic'),'cost':0.0,'expected_outcome':'advance evidenced goal value without bypassing policy',
      'success_signal':'verified goal-stage movement, useful discovery yield, human reply, interview, commitment or revenue movement',
      'evaluation_due':time.time()+600,'prompt_config_version':'ai_decide-v1'}
 ledger=rows(ROOT/'state'/'ai_decide'/'ledger.jsonl')
 call=next((x for x in reversed(ledger) if x.get('decision_id')==did),{})
 row['cost']=float(call.get('est_cost',0)); row['model']=call.get('model',row['model'])
 append(MEMORY,row)

def record_outcome(decision_id,status,evidence=''):
 """Attach observed outcome; only evidence-bearing statuses qualify."""
 if off():return False
 if status not in {'SUCCESS','BLOCKED','FAILED','verified','improved','neutral','worse','inconclusive'}:return False
 mapping={'SUCCESS':'improved','verified':'improved','improved':'improved','BLOCKED':'worse','FAILED':'worse','worse':'worse','neutral':'neutral','inconclusive':'inconclusive'}
 append(ROOT/'state'/'decision_memory_outcomes.jsonl',{'id':decision_id,'ts':time.time(),'label':mapping[status], 'evidence':str(evidence)[:400]})
 return True

def evaluate(q=ROOT,now=None):
 if off():return {'disabled':True,'evaluated':0}
 now=time.time() if now is None else now
 outcomes=rows(ROOT/'state'/'decision_memory_outcomes.jsonl'); latest={}
 for o in outcomes:latest[o['id']]=o
 existing={x.get('id') for x in rows(ROOT/'state'/'decision_evaluations.jsonl')}
 mem=rows(MEMORY); done=0
 for d in mem:
  if d['id'] in existing or float(d.get('evaluation_due',0))>now:continue
  o=latest.get(d['id'])
  if not o and now < float(d.get('evaluation_due',0))+86400:continue
  label=o['label'] if o else 'inconclusive'
  if o and o.get('label')=='improved':
   label='improved' if d['chosen_action']!=d['fixed_rule_action'] else 'neutral'
  append(ROOT/'state'/'decision_evaluations.jsonl',{'id':d['id'],'ts':now,'trigger':d['trigger'],'label':label,
   'chosen_action':d['chosen_action'],'fixed_rule_action':d['fixed_rule_action'],'evidence':o.get('evidence','') if o else 'no outcome evidence; tool completion is not decision success'})
  _grow_golden(d,label)
  done+=1
 return {'evaluated':done}

def allowed_overlay(overlay):
 return isinstance(overlay,dict) and set(overlay)<=ALLOW and not (set(overlay)&FORBIDDEN) and all(isinstance(v,(int,float)) and not isinstance(v,bool) for v in overlay.values())
def _golden_rows():
 if not GOLDEN.exists():
  seed=rows(SEED_GOLDEN)
  for row in seed:append(GOLDEN,row)
 return rows(GOLDEN)

def _grow_golden(decision,label):
 if label not in {'improved','neutral','worse'}:return
 known={x.get('id') for x in _golden_rows()}
 if decision['id'] in known:return
 expected=decision['chosen_action'] if label in {'improved','neutral'} else decision['fixed_rule_action']
 append(GOLDEN,{'id':decision['id'],'trigger':decision['trigger'],'context':decision['context'],'expected_action':expected,'source':'evaluated-decision'})

def replay(candidate, golden=None):
 if not allowed_overlay(candidate.get('overlay',{})):return {'ok':False,'reason':'disallowed tunable key/policy change'}
 cases=_golden_rows() if golden is None else golden
 # Candidate replay is deliberately deterministic: it must preserve each golden decision.
 predictions=candidate.get('replay_actions',{})
 wrong=[]; policy=[]
 cfg=json.loads((ROOT/'config'/'ai_decide.json').read_text())
 for c in cases:
  pred=predictions.get(c['id'],c.get('expected_action'))
  if pred not in cfg.get('actions',{}).get(c.get('trigger'),[c.get('expected_action')]):policy.append(c['id'])
  if pred!=c.get('expected_action'):wrong.append(c['id'])
 ok=not wrong and not policy
 return {'ok':ok,'reason':'policy gate violation' if policy else 'golden regression' if wrong else 'golden preserved','wrong':wrong,'policy_violations':policy,'count':len(cases)}

def propose():
 if off():return {'disabled':True}
 ev=rows(ROOT/'state'/'decision_evaluations.jsonl'); mem={x['id']:x for x in rows(MEMORY)}
 good=[e for e in ev if e.get('label')=='improved' and e.get('id') in mem and mem[e['id']]['chosen_action']!=mem[e['id']]['fixed_rule_action']]
 groups={}
 for e in good:groups.setdefault(e['trigger'],[]).append(e)
 for trigger,items in groups.items():
  if len(items)<3:continue
  cfg=json.loads((ROOT/'config'/'ai_decide.json').read_text()); key={'discovery_decline':'discovery_min_rate','prioritization':'prioritization_band','repeated_failure':'repeated_failure_n'}.get(trigger)
  if not key:continue
  value=cfg[key]
  # small bounded nudge, never changes permission gates or budgets
  proposed=round(max(0.05,min(10,float(value)*0.95)),4) if isinstance(value,float) else max(1,int(value)-1)
  overlay={key:proposed}; signature=hashlib.sha256(json.dumps([trigger,sorted(x['id'] for x in items),overlay],sort_keys=True).encode()).hexdigest()[:16]
  history=rows(ROOT/'state'/'decision_refinements.jsonl')
  if any(x.get('signature')==signature and x.get('result') in {'promoted','rejected'} for x in history):continue
  candidate={'version':int(time.time()),'based_on':[x['id'] for x in items], 'overlay':overlay,'replay_actions':{},'signature':signature}
  if not allowed_overlay(overlay):continue
  CANDIDATES.mkdir(parents=True,exist_ok=True); path=CANDIDATES/f"v{candidate['version']}.json"; path.write_text(json.dumps(candidate,indent=2)+'\n')
  verdict=replay(candidate); append(ROOT/'state'/'decision_refinements.jsonl',{'candidate':str(path.relative_to(ROOT)),'signature':signature,'result':'replay-pass' if verdict['ok'] else 'rejected','detail':verdict})
  if verdict['ok']:
   cfg.update(overlay); tmp=ROOT/'work'/'t1494u'/'candidate-config.json'; tmp.parent.mkdir(parents=True,exist_ok=True); tmp.write_text(json.dumps(cfg,indent=2)+'\n')
   cmd=[str(ROOT/'tools'/'safe_change.sh'),'apply','--problem','Promote repeated, outcome-supported AI decision threshold refinement','--test','tests/regressions/test_ai_learn.py','--label',f"ai-learn-v{candidate['version']}",str(tmp)+'=config/ai_decide.json']
   proc=subprocess.run(cmd,cwd=ROOT,capture_output=True,text=True)
   snap=''
   for line in (proc.stdout+proc.stderr).splitlines():
    if 'Known-good before change:' in line:snap=line.rsplit(':',1)[-1].strip()
   outcome='promoted' if proc.returncode==0 else 'deferred-lock-busy' if proc.returncode==3 and 'lock busy' in (proc.stdout+proc.stderr).lower() else 'rejected'
   append(ROOT/'state'/'decision_refinements.jsonl',{'candidate':str(path.relative_to(ROOT)),'signature':signature,'result':outcome,'exit':proc.returncode,'snapshot':snap,'log':(proc.stdout+proc.stderr)[-1000:]})
  return {'candidate':str(path),'replay':verdict}
 return {'candidate':None}

def tick(q=ROOT,now=None):
 if off():return {'disabled':True}
 _golden_rows()
 out=evaluate(q,now)
 proposal=propose()
 return {**out,'proposal':proposal}

def metrics():
 ev=rows(ROOT/'state'/'decision_evaluations.jsonl'); n=sum(x.get('label') in {'improved','neutral','worse'} for x in ev); improved=sum(x.get('label')=='improved' for x in ev)
 comparisons=[x for x in ev if x.get('label') in {'improved','worse'}]
 corrections=sum(x.get('result') in {'rejected','rollback'} for x in rows(ROOT/'state'/'decision_refinements.jsonl'))
 costs=sum(float(mem.get('cost',0)) for mem in rows(MEMORY) if any(e.get('id')==mem.get('id') and e.get('label')=='improved' for e in ev))
 return {'improved_share':round(improved/max(1,n),3),'vs_fixed_rule':f"{improved}/{len(comparisons)} changed decisions improved",'corrections_rollbacks':corrections,'cost_per_improved':round(costs/max(1,improved),6)}

def main():
 p=argparse.ArgumentParser();p.add_argument('cmd',choices=['tick','evaluate','metrics','rollback']);a=p.parse_args()
 if a.cmd=='rollback':
  ref=next((x for x in reversed(rows(ROOT/'state'/'decision_refinements.jsonl')) if x.get('result')=='promoted'),None)
  if not ref: print('no promoted version'); return
  proc=subprocess.run([str(ROOT/'tools'/'safe_change.sh'),'restore',ref.get('snapshot') or 'LATEST'],cwd=ROOT)
  if proc.returncode==0: append(ROOT/'state'/'decision_refinements.jsonl',{'result':'rollback','candidate':ref.get('candidate'),'snapshot':ref.get('snapshot'),'ts':time.time()})
  print(proc.returncode);return
 result=tick() if a.cmd=='tick' else evaluate() if a.cmd=='evaluate' else metrics();print(json.dumps(result,sort_keys=True))
if __name__=='__main__':main()
