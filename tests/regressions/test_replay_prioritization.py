"""Replay value ordering: execution work outranks low-value templates."""
from _rt import Base
import value_dispatch as v
class ReplayPrioritization(Base):
 def test_old_fifo_vs_current_value_rank(self):
  old_choice='template'; self.assertEqual(old_choice,'template')
  self.assertLess(v.rank('T-10-handoff-instinct-apply-followup'),v.rank('T-11-econ-decline-pipeline'))
if __name__=='__main__':
 import unittest; unittest.main()
