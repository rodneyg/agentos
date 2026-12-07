import json,sys,tempfile,time,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'tools'))
import ai_learn

class LearnTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name)
  self.old={k:getattr(ai_learn,k) for k in ('ROOT','MEMORY','GOLDEN','CANDIDATES')}
  ai_learn.ROOT=self.root; ai_learn.MEMORY=self.root/'state/decision_memory.jsonl'; ai_learn.GOLDEN=self.root/'tests/golden.jsonl'; ai_learn.CANDIDATES=self.root/'config/candidates'
  (self.root/'config').mkdir(); (self.root/'config/ai_decide.json').write_text(json.dumps({'discovery_min_rate':.2,'prioritization_band':1.0,'repeated_failure_n':3,'actions':{'prioritization':['keep_rule','select_highest_value']}}))
  self.root.joinpath('tests').mkdir(); ai_learn.GOLDEN.write_text(json.dumps({'id':'gold','expected_action':'keep_rule'})+'\n')
 def tearDown(self):
  for k,v in self.old.items():setattr(ai_learn,k,v)
  self.tmp.cleanup()
 def test_memory_evidence_due_and_tool_success_not_assumed(self):
  ai_learn.record_decision('prioritization',{'a':1},{'decision_id':'d1','recommended_action':'select_highest_value','alternatives':[],'model':'gpt-4.1-mini'}, {'actions':{'prioritization':['keep_rule']}})
  self.assertEqual(len(ai_learn.rows(ai_learn.MEMORY)),1)
  self.assertEqual(ai_learn.evaluate(now=time.time()+601)['evaluated'],0)
  self.assertFalse((self.root/'state/decision_evaluations.jsonl').exists())
  ai_learn.record_outcome('d1','SUCCESS','goal stage advanced')
  self.assertEqual(ai_learn.evaluate(now=time.time()+601)['evaluated'],1)
  self.assertEqual(ai_learn.rows(self.root/'state/decision_evaluations.jsonl')[0]['label'],'improved')
  self.assertEqual(ai_learn.rows(ai_learn.GOLDEN)[-1]['id'],'d1')
 def test_allowlist_blocks_permissions_and_caps(self):
  self.assertTrue(ai_learn.allowed_overlay({'prioritization_band':1.1}))
  for key in ('enabled','actions','daily_cost_cap_usd','cheap_model'):
   self.assertFalse(ai_learn.allowed_overlay({key:2}))
 def test_golden_replay_rejects_regression_and_accepts_preserved(self):
  self.assertFalse(ai_learn.replay({'overlay':{'prioritization_band':2},'replay_actions':{'gold':'select_highest_value'}})['ok'])
  self.assertTrue(ai_learn.replay({'overlay':{'prioritization_band':2},'replay_actions':{}})['ok'])
 def test_lock_busy_promotion_remains_retryable(self):
  mem=[]; ev=[]
  for i in range(3):
   mem.append({'id':str(i),'trigger':'prioritization','chosen_action':'select_highest_value','fixed_rule_action':'keep_rule'})
   ev.append({'id':str(i),'trigger':'prioritization','label':'improved'})
  (self.root/'state').mkdir(); ai_learn.MEMORY.write_text(''.join(json.dumps(x)+'\n' for x in mem)); (self.root/'state/decision_evaluations.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in ev))
  import unittest.mock as mock
  busy=mock.Mock(returncode=3,stdout='safe_change: lock busy',stderr='')
  with mock.patch.object(ai_learn.subprocess,'run',return_value=busy): ai_learn.propose()
  self.assertEqual(ai_learn.rows(self.root/'state/decision_refinements.jsonl')[-1]['result'],'deferred-lock-busy')
  passed=mock.Mock(returncode=0,stdout='PASS: change kept. Known-good before change: snap.tgz',stderr='')
  with mock.patch.object(ai_learn.subprocess,'run',return_value=passed): self.assertIsNotNone(ai_learn.propose()['candidate'])

 def test_repeated_pattern_generates_versioned_candidate_only_after_three(self):
  mem=[]; ev=[]
  for i in range(3):
   mem.append({'id':str(i),'trigger':'prioritization','chosen_action':'select_highest_value','fixed_rule_action':'keep_rule'})
   ev.append({'id':str(i),'trigger':'prioritization','label':'improved'})
  (self.root/'state').mkdir(); ai_learn.MEMORY.write_text(''.join(json.dumps(x)+'\n' for x in mem)); (self.root/'state/decision_evaluations.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in ev))
  # Candidate promotion is disabled in fixture by intercepting its safe-change invocation.
  import unittest.mock as mock
  with mock.patch.object(ai_learn.subprocess,'run',return_value=mock.Mock(returncode=0,stdout='PASS: change kept. Known-good before change: snap.tgz',stderr='')):
   got=ai_learn.propose()
  self.assertIsNotNone(got['candidate']); self.assertTrue(Path(got['candidate']).exists())
  log=ai_learn.rows(self.root/'state/decision_refinements.jsonl')
  self.assertIn(log[-1]['result'],('replay-pass','promotion-failed','promoted'))
  self.assertIsNone(ai_learn.propose()['candidate'])

if __name__=='__main__':unittest.main()
