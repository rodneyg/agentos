"""Incident: discovery crashed when a failed/ or completed/ root was missing (tools/test_discover.py
failing on the Mini, Nov 20 2026). On Python 3.9 Path.iterdir() is lazy, so the FileNotFoundError
escaped the try that only wrapped the iterdir() call.
Fix: failed_and_done_keys materializes list(root.iterdir()) inside the try.
"""
from _rt import Base, run
import discover


class DiscoverMissingDir(Base):
    def test_missing_roots_do_not_crash(self):
        import shutil
        shutil.rmtree(self.queue / "failed")
        shutil.rmtree(self.queue / "completed")
        fn = discover.failed_and_done_keys
        try:
            fn(self.queue)
        except TypeError:
            fn(self.queue, self.home)


if __name__ == "__main__":
    run()
