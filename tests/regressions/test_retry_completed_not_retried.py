"""Incident: capacity_guardian.retry_failures retried any recent completed/ folder,
including SUCCESS work (T-9300/9301/9302 were parked on Nov 20 2026). Guard: only
real failures are retried, and nothing that already took an external action is
retried or parked.
"""
from pathlib import Path

from _rt import Base, run
import capacity_guardian as cg


def _ticket(root: Path, name: str, result: str, marker: str = "") -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "LANE").write_text("headless\n", encoding="utf-8")
    (folder / "TASK.md").write_text(f"# {name}\nAdd tests.\n", encoding="utf-8")
    (folder / "RESULT.md").write_text(result, encoding="utf-8")
    if marker:
        (folder / marker).write_text("yes\n", encoding="utf-8")
    return folder


class RetryCompletedNotRetried(Base):
    def test_success_in_completed_is_not_retried_or_parked(self):
        completed = self.queue / "completed"
        completed.mkdir(exist_ok=True)
        success = _ticket(completed, "T-9300-ok-job", "STATUS: SUCCESS\nShipped.\n")
        failed = _ticket(completed, "T-9301-failed-job", "STATUS: FAILED\nCAUSE: missing output\n")
        retried = []

        def retry(q, f, diagnosis, dry):
            retried.append(f.name)
            return True

        result = cg.retry_failures(
            self.queue, lambda *a: None, False,
            hooks={"folders": [success, failed], "retry": retry},
        )
        self.assertEqual(result["retried"], ["T-9301-failed-job"])
        self.assertEqual(result["parked"], [])
        self.assertTrue(any(n == "T-9300-ok-job" for n, _ in result["skipped"]))
        self.assertTrue(success.is_dir())
        self.assertFalse((self.queue / "parked" / "T-9300-ok-job").exists())

    def test_external_action_is_never_retried(self):
        completed = self.queue / "completed"
        completed.mkdir(exist_ok=True)
        sent = _ticket(completed, "T-9401-sent", "STATUS: FAILED\nverify crashed.\n", marker="SENT")
        merged = _ticket(
            completed, "T-9402-merged",
            "STATUS: FAILED\nverify flaked. PR #12 was squash-merged.\n",
        )
        submitted = _ticket(
            completed, "T-9403-submitted",
            "STATUS: FAILED\napplication submitted to the portal\n",
        )
        real = _ticket(completed, "T-9404-real-fail", "STATUS: FAILED\nCAUSE: boom\n")
        retried = []

        def retry(q, f, diagnosis, dry):
            retried.append(f.name)
            return True

        result = cg.retry_failures(
            self.queue, lambda *a: None, False,
            hooks={"folders": [sent, merged, submitted, real], "retry": retry},
        )
        self.assertEqual(result["retried"], ["T-9404-real-fail"])
        self.assertEqual(result["parked"], [])
        self.assertEqual({n for n, _ in result["skipped"]},
                         {"T-9401-sent", "T-9402-merged", "T-9403-submitted"})


if __name__ == "__main__":
    run()
