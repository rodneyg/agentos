"""Incident class (Rodney t1397u item 8): retries repeated approaches that a post-mortem had already
ruled out (PM-005 disk-floor-hover was 'fixed' four times with threshold tweaks). Guard: attempts.requeue
puts matching post-mortems (lesson, tested fix, guard test) into the retry brief."""
import json
from _rt import Base
import attempts


class RetryBriefPriorIncidents(Base):
    def _pm(self):
        st = self.queue / "state"
        st.mkdir(parents=True, exist_ok=True)
        rows = [
            {"id": "PM-900", "status": "resolved", "component": "disk/capacity", "symptom": "free space under floor",
             "root_cause": "cleanup missed finished jobs", "tags": ["dispatch-low-disk"], "lesson": "old",
             "fix": "old", "guard_test": "t"},
            {"id": "PM-900", "status": "fixed_pending_soak", "component": "disk/capacity",
             "symptom": "free space under floor deferring launches", "root_cause": "cleanup missed finished jobs",
             "tags": ["dispatch-low-disk"], "lesson": "measure what uses the space", "fix": "disk_hygiene sweep",
             "guard_test": "tests/regressions/test_disk_hygiene_t1394u.py"},
            {"id": "PM-901", "status": "open", "component": "sheets", "symptom": "name-box mismatch",
             "root_cause": "grid end", "tags": ["gsync"], "lesson": "x", "fix": "y", "guard_test": "z"},
        ]
        (st / "postmortems.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def test_matching_incident_uses_latest_version(self):
        self._pm()
        out = attempts.prior_incidents(self.queue, "dispatch-low-disk free space under floor; deferring launches")
        self.assertEqual(len(out), 1)
        self.assertIn("PM-900", out[0])
        self.assertIn("disk_hygiene sweep", out[0])
        self.assertNotIn("PM-901", out[0])

    def test_no_log_or_no_match_is_empty_and_safe(self):
        self.assertEqual(attempts.prior_incidents(self.queue / "nope", "anything at all here"), [])
        self._pm()
        self.assertEqual(attempts.prior_incidents(self.queue, "completely unrelated words zebra"), [])

    def test_requeue_brief_includes_prior_incidents(self):
        src = (attempts.Path(attempts.__file__)).read_text()
        body = src.split("def requeue(", 1)[1].split("\ndef ", 1)[0]
        self.assertIn("prior_incidents(", body)
        self.assertIn("Prior incidents that match this failure", body)
