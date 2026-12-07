import importlib.util, json, os, tempfile, unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('ai_decide',ROOT/'tools/ai_decide.py'); ai=importlib.util.module_from_spec(spec); spec.loader.exec_module(ai)

class AITest(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); self.oldroot=ai.ROOT; self.oldcfg=ai.CONFIG
  ai.ROOT=Path(self.tmp.name); (ai.ROOT/'config').mkdir(); (ai.ROOT/'state').mkdir(); ai.CONFIG=ai.ROOT/'config/ai_decide.json'
  self.cfg=json.loads((ROOT/'config/ai_decide.json').read_text()); ai.CONFIG.write_text(json.dumps(self.cfg))
  self.home=ai.Path.home
  self.original_key=ai._key
  ai._key=lambda:('fake-key','test')
  self.orig=ai._request
  self.addCleanup(self.cleanup)
 def cleanup(self):
  ai._request=self.orig; ai._key=self.original_key; ai.ROOT=self.oldroot; ai.CONFIG=self.oldcfg; self.tmp.cleanup()
 def response(self,action='keep_rule',confidence=.9):
  return {'recommended_action':action,'detail':'safe','reasoning_summary':'because','confidence':confidence,'alternatives':[],'requires_approval':False,'approval_reason':''}
 def test_schema_validation(self):
  self.assertTrue(ai._valid(self.response(), 'repeated_failure', self.cfg)); bad=self.response(); bad['recommended_action']='send_email'; self.assertFalse(ai._valid(bad,'repeated_failure',self.cfg))
 def test_cache(self):
  ai._request=lambda *a:(self.response(),{'input':10,'output':5})
  a=ai.decide('repeated_failure',{'x':1}); b=ai.decide('repeated_failure',{'x':1}); self.assertFalse(a['cached']); self.assertTrue(b['cached']); self.assertEqual(a['decision_id'],b['decision_id']); self.assertEqual(ai.stats()['cache_hit_rate'],.5)
 def test_caps(self):
  ai._request=lambda *a:(self.response(),{'input':10,'output':5}); self.cfg['max_calls_per_day']=0; ai.CONFIG.write_text(json.dumps(self.cfg))
  self.assertTrue(ai.decide('repeated_failure',{} )['fallback'])
 def test_circuit_breaker(self):
  p=ai.ROOT/'state/ai_decide'; p.mkdir(); (p/'breaker.jsonl').write_text(json.dumps({'errors':3,'off_until':9999999999})+'\n')
  self.assertIn('circuit breaker',ai.decide('repeated_failure',{})['reasoning_summary'])
 def test_policy_veto(self):
  ai._request=lambda *a:(self.response(),{'input':1,'output':1}); old=ai._policy; ai._policy=lambda *a:'hold'; self.addCleanup(setattr,ai,'_policy',old)
  self.assertTrue(ai.decide('repeated_failure',{})['fallback'])
 def test_kill_switch(self):
  ai.CONFIG.write_text(json.dumps(dict(self.cfg,enabled=False))); self.assertTrue(ai.decide('repeated_failure',{})['fallback'])
 def test_escalation_rule(self):
  seen=[]
  def request(key,model,trigger,situation,cfg): seen.append(model); return self.response(confidence=.4 if len(seen)==1 else .9),{'input':3,'output':2}
  ai._request=request; ai.decide('repeated_failure',{'complexity_score':5}); self.assertEqual(seen,[self.cfg['cheap_model'],self.cfg['strong_model']])
 def test_outcome_hook(self):
  ai._request=lambda *a:(self.response(),{'input':1,'output':1}); d=ai.decide('repeated_failure',{}); self.assertTrue(ai.record_outcome(d['decision_id'],True,'verified')); self.assertFalse(ai.record_outcome('missing',False,'x'))
 def test_ledger_does_not_leak_key(self):
  ai._request=lambda *a:(self.response(),{'input':1,'output':1}); ai.decide('repeated_failure',{})
  text=(ai.ROOT/'state/ai_decide/ledger.jsonl').read_text(); self.assertNotIn('fake-key',text); self.assertNotIn('Authorization',text)

if __name__=='__main__': unittest.main()
