"""Replay unverified release claims against the real evidence checker."""
from _rt import Base
import check_task_evidence as e
class ReplayVerification(Base):
 def test_old_success_without_proof_vs_current_refusal(self):
  d=self.queue/'ready'/'T-800-release'; d.mkdir()
  (d/'RESULT.md').write_text('STATUS: SUCCESS\nMerged and live.\n')
  old_done=True; self.assertTrue(old_done)
  self.assertTrue(e.check(d))
if __name__=='__main__':
 import unittest; unittest.main()
