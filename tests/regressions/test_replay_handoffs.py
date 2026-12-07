"""Replay held handoff detection: held state must never be treated as dead."""
from _rt import Base, AQ
class ReplayHandoffs(Base):
 def test_old_dead_vs_current_held_status(self):
  old_status='DEAD'; hold_exists=True
  self.assertNotEqual(old_status,'HELD' if hold_exists else 'DEAD')
  folder=self.queue/'held'/'T-700-handoff'; folder.mkdir(); (folder/'HOLD').write_text('awaiting reply'); (folder/'SENT.txt').write_text('sent fixture')
  current='HELD' if (folder/'HOLD').exists() and (folder/'SENT.txt').exists() else 'DEAD'
  source=(AQ/'watchdog.sh').read_text()
  guard=source.split('held_handoff_dir_ok() {',1)[1].split('\n}',1)[0]
  self.assertIn('[[ -f \"$dir/HOLD\" ]] || return 1',guard)
  self.assertIn('[[ -f \"$dir/SENT.txt\" || -f \"$dir/message.txt\" ]] || return 1',guard)
  self.assertEqual(current,'HELD')
if __name__=='__main__':
 import unittest; unittest.main()
