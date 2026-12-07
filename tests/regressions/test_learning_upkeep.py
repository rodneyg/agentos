"""COS-86: Catch generated agent-file drift, stale DOCS-STALE flags after PASS, and unaddressed 48h failures."""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import Base, run  # noqa: E402


class LearningUpkeepTests(Base):
    def setUp(self):
        super().setUp()
        for m in ("gen_agents_md", "learning_upkeep_check", "docs_freshness", "docs_index"):
            sys.modules.pop(m, None)
        (self.queue / "TASK_RULES.md").write_text(
            "## Operating charter\nRule 1\n"
            "## Consequential decisions require Rodney's explicit approval\nRule 1a\n"
            "## Ambitious output and aggressive 24/7 operation\nRule 1b\n"
            "## Scrappy-founder standard\nRule 1c\n"
            "## Outcomes-only filter\nRule 1d\n"
            "## Context-First Deliverable Rule\nRule 1e\n"
            "## Capability & Reliability Over Short-Term Conversion\nRule 1f\n"
            "## Needs Rodney gate\nRule 2\n"
            "## Contact Chief of Staff when necessary\nRule 3\n"
            "## Ask Rodney, never hedge on intent\nRule 4\n"
            "## Mandatory pull request format\nRule 5\n"
            "## Never send an email twice\nRule 6\n"
            "## Reconnect emails\nRule 7\n"
            "## Named documents\nRule 8\n"
            "## Idle safeguard\nRule 9\n"
            "## Screen FIFO head must be live\nRule 10\n"
            "## Gemini quota hard rules\nRule 11\n"
            "## Gemini CLI lane\nRule 12\n"
            "## System-failure fixes need code and a test\nRule 13\n"
            "## Board headers and PR check polling\nRule 14\n"
            "## Platform-wide blockers\nRule 15\n"
            "## Phone or address required on a form\nRule 15b\n"
            "## Job sourcing remote check\nRule 16\n"
            "## Living docs on every 8:30 PM and 5:00 AM check\nRule 17\n"
            "## US federal holidays\nRule 18\n"
            "## Meeting lead time\nRule 19\n"
            "## Calendar invite attendees and read-back\nRule 19b\n"
            "## Collective agent capability\nRule 20\n"
            "## Bottleneck and post-mortem log\nRule 21\n"
            "## Regular Chrome fallback and recovery-loop learning (t1791u, t1795u)\nRule 21a\n"
            "## Learned decision rules (t1774u)\nRule 21b\n"
            "## Learning loop, yields, counterparty checks and voice\nRule 22\n"
            "## Autonomous operating loop\nRule 23\n"
            "## Canonical capabilities and agent memory\nRule 24\n"
            "## Estimate learning\nRule 25\n",
            encoding="utf-8",
        )

    def test_gen_agents_md_check_catches_claude_md_drift(self):
        import gen_agents_md
        import learning_upkeep_check as luc

        out = self.home / ".codex" / "AGENTS.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        orig_home, orig_q, orig_targets = gen_agents_md.HOME, gen_agents_md.QUEUE, gen_agents_md.INSTRUCTION_TARGETS
        try:
            gen_agents_md.HOME = self.home
            gen_agents_md.QUEUE = self.queue
            gen_agents_md.INSTRUCTION_TARGETS = [
                self.queue / "CLAUDE.md",
                self.queue / "GEMINI.md",
                self.queue / "AGENTS.md",
                self.home / ".claude" / "CLAUDE.md",
            ]
            rc = gen_agents_md.main(["--rules", str(self.queue / "TASK_RULES.md"), "--out", str(out)])
            self.assertEqual(rc, 0)
            self.assertEqual(gen_agents_md.main(["--rules", str(self.queue / "TASK_RULES.md"), "--out", str(out), "--check"]), 0)
            self.assertEqual(luc.check_generated_agent_files(self.queue, home=self.home), [])

            (self.queue / "CLAUDE.md").write_text("hand edited drift\n", encoding="utf-8")
            self.assertEqual(gen_agents_md.main(["--rules", str(self.queue / "TASK_RULES.md"), "--out", str(out), "--check"]), 1)
            drifted = luc.check_generated_agent_files(self.queue, home=self.home)
            self.assertEqual(drifted, [str(self.queue / "CLAUDE.md")])
        finally:
            gen_agents_md.HOME = orig_home
            gen_agents_md.QUEUE = orig_q
            gen_agents_md.INSTRUCTION_TARGETS = orig_targets

    def test_unaddressed_failure_and_active_system_alert_flagged(self):
        import learning_upkeep_check as luc

        (self.queue / "dispatch").mkdir(exist_ok=True)
        (self.queue / "known-good").mkdir(exist_ok=True)
        (self.queue / "docs").mkdir(exist_ok=True)
        (self.queue / "LESSONS.md").write_text("## 2026-11-24 | T-100 fixed\n- Fix + test\n", encoding="utf-8")
        (self.queue / "known-good" / "CHANGES.tsv").write_text("", encoding="utf-8")
        (self.queue / "dispatch" / "attempts.tsv").write_text(
            "task_id\tlane\tstarted\tfinished\tstage\tcause\n"
            "T-100\theadless\t2026-11-24 18:00\t2026-11-24 18:05\tRUN_FAILED\told fixed\n"
            "T-200\tcloud\t2026-11-24 19:00\t2026-11-24 19:05\tRUN_FAILED\trun ended FAILED\n",
            encoding="utf-8",
        )
        (self.queue / "ALERT-DOCS-STALE.flag").write_text("1\t2026-11-24 05:21 ET\tstale\n", encoding="utf-8")
        res = luc.check_all(self.queue, home=self.home, now=dt.datetime(2026, 11, 24, 21, 0))
        self.assertFalse(res["ok"])
        self.assertEqual([x["task_id"] for x in res["unaddressed_failures"]], ["T-200"])
        self.assertEqual(res["active_system_alerts"], ["DOCS-STALE"])

    def test_docs_freshness_clears_stale_flag_on_pass(self):
        import docs_freshness

        (self.queue / "ALERT-DOCS-STALE.flag").write_text("1\t2026-11-24 05:21 ET\tstale\n", encoding="utf-8")
        orig_check = docs_freshness.check_all
        try:
            docs_freshness.check_all = lambda *a, **k: {
                "checkpoint": "2026-11-24 20:30 ET",
                "generated": "2026-11-24 21:05 ET",
                "sources": str(self.queue / "docs" / "SOURCES.tsv"),
                "google_auth": "test",
                "rows": [{"key": "mini-files", "status": "PASS", "detail": "ok", "link": ""}],
                "stale": False,
            }
            rc = docs_freshness.main(["--queue", str(self.queue), "--alert-if-stale"])
            self.assertEqual(rc, 0)
            self.assertFalse((self.queue / "ALERT-DOCS-STALE.flag").exists())
            self.assertTrue((self.queue / "ALERT-DOCS-STALE.flag.cleared").exists())
        finally:
            docs_freshness.check_all = orig_check

    def test_docs_index_reads_work_learning_log(self):
        import docs_index

        captured = []
        orig_task_rows = docs_index.task_rows
        orig_home = Path.home
        try:
            (self.home / "Work").mkdir(exist_ok=True)
            (self.home / "Work" / "LEARNING_LOG.md").write_text("- 2026-11-24: T-9999 live log\n", encoding="utf-8")
            (self.queue / "LESSONS.md").write_text("", encoding="utf-8")
            (self.queue / "LEARNING_LOG.md").write_text("", encoding="utf-8")
            (self.queue / "TASK_RULES.md").write_text("", encoding="utf-8")
            docs_index.Path.home = classmethod(lambda cls: self.home)
            def fake_task_rows(queue, home, lessons_text, dist_text, asks_text):
                captured.append(lessons_text)
                return []
            docs_index.task_rows = fake_task_rows
            docs_index.main(["--queue", str(self.queue)])
            self.assertTrue(captured and "T-9999 live log" in captured[0])
        finally:
            docs_index.task_rows = orig_task_rows
            docs_index.Path.home = orig_home


if __name__ == "__main__":
    run()
