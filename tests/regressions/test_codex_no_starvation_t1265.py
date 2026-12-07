"""Replay Nov 25: real weekly quota 41% remaining but every class internally held."""
import os
os.environ["CODEX_QUOTA_PCT_THROTTLE"] = "1"  # t1285u: legacy pacing replay; production default is off
import unittest,time
from _rt import Base
import codex_quota as c

class NoStarvation(Base):
    def test_59_used_117_hours_remaining_has_useful_rate(self):
        now=time.time()
        limits={"primary":{"used_percent":59,"window_minutes":10080,"resets_at":now+117*3600},"_seen_mtime":now}
        for rank,econ in ((1,True),(2,True),(1,False),(2,False),(3,False)):
            self.assertTrue(c.allocate(self.queue,rank,econ,now=now,limits=limits,rows=[])[0],(rank,econ))
        rows=[(now-60+i,f'T-{i}',2,True) for i in range(8)]
        self.assertFalse(c.allocate(self.queue,1,True,now=now,limits=limits,rows=rows)[0])
        limits['primary']['used_percent']=89
        self.assertFalse(c.allocate(self.queue,1,True,now=now,limits=limits,rows=[])[0])
    def test_no_fixed_three_scout_cap(self):
        now=time.time(); l={"primary":{"used_percent":20,"window_minutes":10080,"resets_at":now+100*3600}}
        self.assertTrue(c.budget_allows(self.queue,1,economic=True,now=now,limits=l,
            entry=self.queue/'ready/T-9999-econ-scout-consulting', scouts_running=10)[0])
    def test_provider_exhaustion_still_holds(self):
        now=time.time(); l={"primary":{"used_percent":59,"window_minutes":10080,"resets_at":now+117*3600},'rate_limit_reached_type':'weekly'}
        self.assertFalse(c.allocate(self.queue,1,True,now=now,limits=l,rows=[])[0])
if __name__=='__main__': unittest.main()
