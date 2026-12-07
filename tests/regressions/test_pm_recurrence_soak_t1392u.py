"""Incident class (Rodney t1392u, Nov 25 2026): failures recurred after being marked resolved, because
postmortem.observe_queue resolved any bottleneck whose symptom was quiet for 15 minutes, and a new failure
never pointed at the PM it repeated.

Guard: every PM carries a signature; a new failure with a matching signature links to the earlier PM
(prior_pm_ids, recurrence_count) and reopens it if it was fixed or resolved; a reopened PM cannot be fixed
again without why_original_fix_failed; resolve() only reaches fixed_pending_soak, and promote_soaked()
resolves after the soak window (24 h and 2 refill cycles) with a passing guard test. Quiet symptoms never
resolve anything.
"""
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from _rt import Base, run

import postmortem as pm

ET = pm.ET


class RecurrenceSoak(Base):
    def setUp(self):
        super().setUp()
        self.q = self.queue
        (self.q / "state").mkdir(exist_ok=True)
        os.environ.pop("PM_PATH", None)

    def _add(self, **kw):
        base = {"component": "send pipeline", "symptom": "duplicate email sent to the same recruiter twice",
                "tags": ["duplicate"]}
        base.update(kw)
        return pm.add(base, queue=self.q)

    def _events(self, lines):
        with (self.q / "events.log").open("a") as fh:
            for when, ev in lines:
                fh.write(f"{when:%Y-%m-%d %H:%M:%S} ET\twatchdog\t{ev}\tx\n")

    def test_signature_normalizes_ids_numbers_and_paths(self):
        a = pm.signature("send pipeline", "T-123 duplicate email sent to /Users/x/a.txt 3 times")
        b = pm.signature("send pipeline", "T-999 duplicate email sent to /tmp/b.txt 7 times")
        self.assertEqual(a, b)
        self.assertNotEqual(a, pm.signature("disk/capacity", "T-123 duplicate email sent 3 times"))

    def test_recurrence_links_and_reopens_resolved_pm(self):
        first = self._add()
        fixed = pm.resolve(first["id"], fix="dedupe on Gmail Sent", guard_test="tests/regressions/test_postmortem.py", queue=self.q)
        self.assertEqual(fixed["status"], "fixed_pending_soak")
        again = self._add(symptom="T-555 duplicate email sent to the same recruiter twice again")
        self.assertIn(first["id"], again["prior_pm_ids"])
        self.assertGreaterEqual(again["recurrence_count"], 1)
        old = pm.get(first["id"], self.q)
        self.assertEqual(old["status"], "reopened")
        self.assertEqual(old["recurred_as"], again["id"])

    def test_reopened_needs_why_original_fix_failed(self):
        first = self._add()
        pm.resolve(first["id"], fix="f1", guard_test="tests/regressions/test_postmortem.py", queue=self.q)
        self._add(symptom="duplicate email sent to the same recruiter twice (again)")
        with self.assertRaises(ValueError):
            pm.resolve(first["id"], fix="f2", guard_test="tests/regressions/test_postmortem.py", queue=self.q)
        ok = pm.resolve(first["id"], fix="f2", guard_test="tests/regressions/test_postmortem.py", queue=self.q,
                        why_original_fix_failed="f1 checked the ledger but not Gmail Sent")
        self.assertEqual(ok["status"], "fixed_pending_soak")

    def test_status_resolved_by_assertion_is_coerced_to_soak(self):
        obj = self._add(status="resolved", fix="x", guard_test="tests/regressions/test_postmortem.py")
        self.assertEqual(obj["status"], "fixed_pending_soak")
        self.assertTrue(obj["soak_until"])

    def test_promote_requires_time_cycles_and_passing_test(self):
        obj = self._add()
        fixed = pm.resolve(obj["id"], fix="f", guard_test="tests/regressions/test_postmortem.py", queue=self.q)
        t_fix = datetime.fromisoformat(fixed["fixed_at"])
        passing = lambda g, q: (True, "ok")
        failing = lambda g, q: (False, "exit 1")
        # 15 minutes of quiet is not enough
        r = pm.promote_soaked(self.q, now=t_fix + timedelta(minutes=15), run_test=passing)
        self.assertEqual(r["promoted"], [])
        # 25 h but zero refill cycles: still soaking
        r = pm.promote_soaked(self.q, now=t_fix + timedelta(hours=25), run_test=passing)
        self.assertEqual(r["promoted"], [])
        self._events([(t_fix + timedelta(hours=2), "capacity-refilled"), (t_fix + timedelta(hours=9), "capacity-refilled")])
        # cycles done but the guard test fails: not resolved
        r = pm.promote_soaked(self.q, now=t_fix + timedelta(hours=25), run_test=failing)
        self.assertEqual(r["promoted"], [])
        self.assertEqual(pm.get(obj["id"], self.q)["status"], "fixed_pending_soak")
        r = pm.promote_soaked(self.q, now=t_fix + timedelta(hours=25), run_test=passing)
        self.assertEqual(r["promoted"], [obj["id"]])
        self.assertEqual(pm.get(obj["id"], self.q)["status"], "resolved")

    def test_observe_quiet_symptom_never_resolves_and_recurrence_reopens(self):
        t0 = datetime(2026, 11, 25, 16, 0, 0, tzinfo=ET)
        (self.q / "events.log").write_text("")
        pm.observe_queue(queue=self.q, now=t0, sustain_clear_seconds=60)
        self._events([(t0, "dispatch-low-disk")])
        r1 = pm.observe_queue(queue=self.q, now=t0, sustain_clear_seconds=60)
        pid = r1["opened"][0]
        pm.observe_queue(queue=self.q, now=t0 + timedelta(minutes=20), sustain_clear_seconds=60)
        self.assertEqual(pm.get(pid, self.q)["status"], "open")
        pm.resolve(pid, fix="cleanup + floor", guard_test="tests/regressions/test_disk_headroom.py", queue=self.q)
        self._events([(t0 + timedelta(hours=3), "dispatch-low-disk")])
        pm.observe_queue(queue=self.q, now=t0 + timedelta(hours=3), sustain_clear_seconds=60)
        cur = pm.get(pid, self.q)
        self.assertEqual(cur["status"], "reopened")
        self.assertEqual(cur["recurrence_count"], 1)
        self.assertEqual(len(pm.list_open(self.q)), 1)

    def test_backfill_is_append_only_and_keeps_concurrent_edits(self):
        a = self._add()
        path = self.q / "state" / "postmortems.jsonl"
        # simulate an older entry without the new fields
        import json
        raw = json.loads(path.read_text().splitlines()[-1])
        for k in ("signature", "prior_pm_ids", "recurrence_count"):
            raw.pop(k, None)
        raw["id"] = "PM-050"
        with path.open("a") as fh:
            fh.write(json.dumps(raw) + "\n")
        before = len(path.read_text().splitlines())
        n = pm.backfill_signatures(self.q)
        self.assertEqual(n, 1)
        self.assertEqual(len(path.read_text().splitlines()), before + 1)
        self.assertTrue(pm.get("PM-050", self.q)["signature"])
        self.assertIn(a["id"], pm.get("PM-050", self.q)["prior_pm_ids"])


if __name__ == "__main__":
    run()
