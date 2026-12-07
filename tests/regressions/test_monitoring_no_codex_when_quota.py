"""Incident COS-42 (Nov 22 2026): monitoring (docs_freshness) still shelled out to `codex exec` after the
Codex limit (reset Nov 28), relaunching into a known failure. Fix: it returns a deferred result without
launching while codex_quota holds Codex.
"""
import datetime as dt
from _rt import Base, run
import docs_freshness as df


class MonitoringNoCodex(Base):
    def test_no_launch_while_quota(self):
        import codex_quota
        codex_quota.write_flag(self.queue, codex_quota.now_et() + dt.timedelta(days=2), "limit")
        import subprocess
        real = subprocess.run
        subprocess.run = lambda *a, **k: (_ for _ in ()).throw(AssertionError("codex launched"))
        try:
            out = df.fetch_codex_snapshot(self.queue, [{"id": "x"}])
        finally:
            subprocess.run = real
        self.assertFalse(out["ok"])
        self.assertTrue(out.get("deferred"), out)


if __name__ == "__main__":
    run()
