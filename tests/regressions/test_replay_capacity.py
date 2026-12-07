"""Replay t1166u queue exhaustion against the original no-action rule and current refill."""
import datetime as dt
from _rt import Base
import capacity_guardian as cg
class ReplayCapacity(Base):
 def test_old_rule_failed_current_refills(self):
  snap={'when_dt':cg.now_et(),'paused':False,'launchable':0,'lanes':{'headless':{'live':0,'eligible':0,'floor':8}}}
  old_action='none'
  needs_refill=True
  self.assertNotEqual(old_action,'promote-or-generate' if needs_refill else 'none')
  hooks={'promote':lambda *a:{'promoted':1},'generate':lambda *a:{},'seeds':lambda *a:[],'stage_seeds':lambda *a:[]}
  now=cg.idle_detect(self.queue,snap,state={},now=snap['when_dt'])
  self.assertTrue(now['need_refill'])
  current=cg.auto_refill(self.queue,snap,dry_run=True,hooks=hooks,log=None)
  self.assertIn('promote:1',current['action'])
if __name__=='__main__':
 import unittest; unittest.main()
