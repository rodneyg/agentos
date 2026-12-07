"""Replay t1151u: distinguish a short dip from a genuinely stalled agent."""
from _rt import Base
import stall_detector as s
class ReplayStalls(Base):
 def test_old_false_dead_vs_current_nudge_only_after_threshold(self):
  old_status='DEAD'
  self.assertNotEqual(old_status,'HELD')  # historical rule marked any quiet window dead
  short={'agents':{'instinct':{'open_batch':'T-1','open_batch_age_min':20,'last_reply_age_min':5}},'economic_live':1,'below_floor_min':15,'outreach_room':5}
  self.assertEqual(s.decide(short,{}),[])
  stalled={'agents':{'instinct':{'open_batch':'T-2','open_batch_age_min':60,'last_reply_age_min':50}},'economic_live':1,'below_floor_min':60}
  actions=[x['action'] for x in s.decide(stalled,{})]
  self.assertIn('nudge',actions)
if __name__=='__main__':
 import unittest; unittest.main()
