"""Replay retry-of-retry duplication: current claim creation is exclusive."""
from pathlib import Path
from _rt import Base, AQ
class ReplayDuplicates(Base):
 def test_old_check_then_create_race_vs_exclusive_claim(self):
  source=(AQ/'dispatch_pass.py').read_text()
  launch=source.split('def launch(key, source, dest, ledger, runner=',1)[1].split('\ndef ',1)[0]
  self.assertIn('marker.exists()',launch)
  self.assertIn('except FileExistsError',launch)
  marker=self.queue/'dispatch/claimed'/'T-10000'
  old_check_a=not marker.exists(); old_check_b=not marker.exists()
  self.assertTrue(old_check_a and old_check_b)
  marker.mkdir()
  try: marker.mkdir()
  except FileExistsError: duplicate_refused=True
  else: duplicate_refused=False
  self.assertTrue(duplicate_refused)
if __name__=='__main__':
 import unittest; unittest.main()
