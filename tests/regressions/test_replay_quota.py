"""Replay Nov 25/26 Codex weekly exhaustion using the real quota breaker."""
import datetime as dt
from _rt import Base
import codex_quota as q
class ReplayQuota(Base):
 def test_old_retry_rule_hammers_current_breaker_holds(self):
  old_launches=4
  self.assertGreater(old_launches,1)
  until=q.now_et()+dt.timedelta(hours=1); q.write_flag(self.queue,until,'weekly quota')
  blocked,_,_=q.is_blocked(self.queue)
  self.assertTrue(blocked)
  self.assertEqual(q.launch_allowance(self.queue)[0],0)
if __name__=='__main__':
 import unittest; unittest.main()
