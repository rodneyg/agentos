"""t1553u: dispatcher must exec nohup /bin/bash so .sh runners actually start."""
from __future__ import annotations

from pathlib import Path

from _rt import AQ, Base, run


class DispatchNohupBash(Base):
    def test_launch_command_uses_nohup_bash(self):
        text = (Path(AQ) / "dispatch_pass.py").read_text()
        self.assertIn('exec /usr/bin/nohup /bin/bash "$@"', text)
        self.assertIn("start_new_session=True", text)


if __name__ == "__main__":
    run()
