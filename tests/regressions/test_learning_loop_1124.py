"""Rodney directive Nov 24 2026: lessons carry a status and the change they caused; a lesson whose alert keeps firing is
flagged REPEAT, one with no applied change NO_CHANGE; yields judge sources downstream; the morning brief answers the
eight learning questions from records ('none observed' when empty)."""
import datetime as dt
import json
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import Base  # noqa: E402

NOW = dt.datetime(2026, 11, 24, 16, 0)


class LearningLoop(Base):
    def setUp(self):
        super().setUp()
        for m in ("docs_index", "discovery_strategies", "build_monitor_brief"):
            sys.modules.pop(m, None)
        q = self.queue
        (q / "tools").mkdir(exist_ok=True)
        (q / "tools" / "google_outbox.py").write_text("# fixture\n")
        (q / "tools" / "test_stall_fix.py").write_text("# fixture\n")
        (q / "LESSONS.md").write_text(
            "## 2026-11-24 09:00 ET: Google sync stalled on one rejected cell (t9001u)\n- Fix: tools/google_outbox.py.\n\n"
            "## 2026-11-20 16:00 ET: stalls fixed in code (t9002u)\n- Fix and test: tools/test_stall_fix.py\n\n"
            "## 2026-11-21 10:00 ET: monitor note with nothing applied\n- We noticed something.\n\n"
            "## 2026-11-19 10:00 ET: Linear statuses must be updated\n- Status: retired Linear is not used on the Mini\n")
        (q / "TASK_RULES.md").write_text("## Rule\nbody\n")
        alerts = []
        for h in range(0, 7):  # GSYNC keeps firing after the 09:00 lesson
            alerts.append(f"2026-11-24 {9 + h:02d}:30:00 ET\tGSYNC\tx")
            alerts.append(f"2026-11-24 {9 + h:02d}:40 ET\tGSYNC\tx")
        alerts += [f"2026-11-24 0{h}:10:00 ET\tGSYNC\tx" for h in range(1, 8)]
        alerts += [f"2026-11-20 {h:02d}:05 ET\tSTALL\tx" for h in range(8, 15)]  # stopped after the Nov 20 lesson
        (q / "alerts.log").write_text("\n".join(alerts) + "\n")

    def test_status_flags_and_digest(self):
        import docs_index
        rows = {r["id"]: r for r in docs_index.write_learning(self.queue, NOW)}
        gs = next(r for r in rows.values() if "Google sync" in r["title"])
        self.assertIn("REPEAT", gs["flags"])
        self.assertEqual(gs["status"], "hypothesis")
        st = next(r for r in rows.values() if "stalls fixed" in r["title"])
        self.assertEqual(st["status"], "proven")
        self.assertEqual(st["alert"], "STALL")
        nc = next(r for r in rows.values() if "nothing applied" in r["title"])
        self.assertIn("NO_CHANGE", nc["flags"])
        ret = next(r for r in rows.values() if "Linear" in r["title"])
        self.assertEqual(ret["status"], "retired")
        self.assertEqual(ret["flags"], "")
        dig = (self.queue / "docs" / "LESSONS_DIGEST.md").read_text()
        self.assertIn("GSYNC", dig)
        self.assertLess(len(dig.splitlines()), 70)
        self.assertNotRegex(dig, "[\u2013\u2014]")
        self.assertTrue((self.queue / "docs" / "LESSONS_STATUS.tsv").is_file())

    def test_yields_judge_downstream_and_label_small_samples(self):
        import discovery_strategies as ds
        now = time.time()
        f = self.queue / "funnels"
        f.mkdir(exist_ok=True)
        rows = ["when_et\tepoch\tfamily\tarm\tfetched\tnew\tqualified\tsecs\terror"]
        rows += [f"x\t{now - 3600}\thn-pain\thn-pain|a\t5\t5\t2\t1\t" for _ in range(35)]
        rows += [f"x\t{now - 3600}\tats\tats|b\t5\t1\t1\t1\t" for _ in range(20)]
        (f / "opportunity-yield.tsv").write_text("\n".join(rows) + "\n")
        led = ["fp\tfirst_seen_et\tlast_seen_epoch\tsource\tkind\tstate\tscore\ttask\turl\ttitle\treason\tstrategy"]
        led += [f"a{i}\tx\t{now - 60}\thn-pain\tpain\trejected\t0\t\tu\tt\t\t" for i in range(5)]
        led += [f"b{i}\tx\t{now - 60}\tats-greenhouse\tjob\tstaged\t1\tT-1\tu\tt\t\t" for i in range(4)]
        (f / "opportunity-ledger.tsv").write_text("\n".join(led) + "\n")
        rep = ds.yield_report(self.queue, now)
        z = [x for x in rep["flags"] if x["source"] == "hn-pain"]
        self.assertEqual(z and z[0]["state"], "ZERO")
        self.assertFalse([x for x in rep["flags"] if x["source"] == "ats"])
        p = ds.write_yield_flags(self.queue, rep)
        self.assertEqual(json.loads(p.read_text())["flags"][0]["source"], "hn-pain")

    def test_brief_answers_eight_questions_with_none_observed(self):
        import build_monitor_brief as b
        lines = b.learning_questions(self.queue, dt.datetime(2026, 11, 24, 16, 0, tzinfo=b.ET))
        qs = [l for l in lines if l[:2] in {f"{i}." for i in range(1, 9)}]
        self.assertEqual(len(qs), 8, lines)
        self.assertIn("GSYNC", lines[3])
        self.assertTrue(any("none observed" in l for l in qs))
        self.assertFalse(any("%" in l for l in qs))


if __name__ == "__main__":
    unittest.main(verbosity=1)
