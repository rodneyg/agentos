"""Latent incident: watchdog.sh ran `exit 0` when the legacy TASKS.tsv mirror was missing, which
would silently skip screen cleanup, the Chrome reaper, the Spotlight guard and the Distribution Log
sync for the rest of the pass. TASKS.tsv is a legacy mirror per docs/SOURCE_MAP.tsv.
Fix: log tasks-mirror-missing and continue with an empty header-only mirror.
"""
from _rt import Base, AQ, run


class TasksMissing(Base):
    def test_no_exit_on_missing_tasks(self):
        text = (AQ / "watchdog.sh").read_text()
        self.assertNotIn('TASKS.tsv missing; Linear remains source of truth"; exit 0', text)
        self.assertIn("tasks-mirror-missing", text)


if __name__ == "__main__":
    run()
