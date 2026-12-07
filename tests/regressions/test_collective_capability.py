"""Standing rules for collective agent capability (Rodney, voice, Nov 24, 2026).

Covers: capability map stale-retest (stale failure is not a hard no), the five-approach
blocked gate (human-only still escalates immediately), chain specs that pick agents from
the map, and the instruction surfaces that must carry the four rules.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from _rt import Base, make_task, run

import blocker_check as bc
import capabilities as cap
import chain_run
import verify_gate as vg

ET = ZoneInfo("America/Detroit")
AQ = Path(__file__).resolve().parents[2]  # tests/regressions/ -> agent-queue when run in place
# _rt.AQ is the code root under test
from _rt import AQ as CODE_ROOT

RULE_MARKERS = (
    "Collective agent capability",
    "five materially different",
    "STALE",
    "CHAIN.json",
)


def _attempts(folder: Path, n: int, prefix="try route"):
    rows = [{"approach": f"{prefix} {i}: method {i}", "result": "did not work"} for i in range(1, n + 1)]
    (folder / "ATTEMPTS.json").write_text(json.dumps(rows) + "\n")
    lines = [f"## Attempt {i}\n{prefix} {i}: method {i}\nresult: did not work\n" for i in range(1, n + 1)]
    (folder / "ATTEMPTS.md").write_text("\n".join(lines) + "\n")


class InstructionSurfaces(Base):
    def test_rules_file_and_templates_carry_all_four(self):
        rules = (CODE_ROOT / "TASK_RULES.md").read_text(encoding="utf-8")
        self.assertIn("## Collective agent capability", rules)
        self.assertIn("five materially different", rules.lower())
        self.assertIn("CHAIN.json", rules)
        self.assertIn("STALE", rules)
        self.assertIn("must not exclude an agent", rules)
        tmpl = (CODE_ROOT / "templates" / "standing-agent-rules.md").read_text(encoding="utf-8")
        for needle in ("Capability map", "Five approaches", "Multi-level goals", "Monthly retest"):
            self.assertIn(needle, tmpl)
        apply_tmpl = (CODE_ROOT / "templates" / "apply-task-rules.md").read_text(encoding="utf-8")
        self.assertIn("five materially different", apply_tmpl)
        gen = (CODE_ROOT / "tools" / "gen_agents_md.py").read_text(encoding="utf-8")
        self.assertIn('("Collective agent capability"', gen)
        # Generated instruction files (Codex, Claude, Gemini) point at the section
        # after gen_agents_md.py is run; also assert the generator can build.
        import gen_agents_md
        body = gen_agents_md.build(rules)
        self.assertIn("Collective agent capability", body)
        self.assertNotIn("\u2013", body)
        self.assertNotIn("\u2014", body)


class BlockedGate(Base):
    def test_fewer_than_five_approaches_is_not_blocked(self):
        d = make_task(self.home, "T-9001", "blocked-short",
                      result="STATUS: BLOCKED\nThe site returned 404 not found after the first try.\n")
        _attempts(d, 2)
        v, c = bc.gate(d, (d / "RESULT.md").read_text())
        self.assertEqual(v, "INSUFFICIENT_ATTEMPTS")
        self.assertEqual(c["attempts_logged"], 2)
        g = vg.assess(d, network=False)
        self.assertEqual(g["verdict"], "DEFERRED")
        self.assertEqual(g["states"]["blocked"]["value"], "no")
        self.assertEqual(g["basis"], "blocked-gate-insufficient-attempts")
        final, _ = vg.final_verdict("BLOCKED", "PASS", d, network=False)
        self.assertNotEqual(final, "BLOCKED")

    def test_five_distinct_approaches_may_block(self):
        d = make_task(self.home, "T-9002", "blocked-five",
                      result="STATUS: BLOCKED\nThe listing returned 404 not found after every route.\n")
        _attempts(d, 5)
        v, c = bc.gate(d, (d / "RESULT.md").read_text())
        self.assertEqual(v, "BLOCKED", c)
        self.assertEqual(c["attempts_logged"], 5)
        g = vg.assess(d, network=False)
        self.assertEqual(g["verdict"], "BLOCKED")
        self.assertEqual(g["states"]["blocked"]["value"], "yes")

    def test_human_only_blocks_immediately(self):
        d = make_task(self.home, "T-9003", "blocked-captcha",
                      result="STATUS: BLOCKED\nGoogle showed a reCAPTCHA and a passkey prompt.\n")
        # no attempts logged
        v, c = bc.gate(d, (d / "RESULT.md").read_text())
        self.assertEqual(v, "BLOCKED")
        self.assertEqual(c["label"], "security-verification")
        g = vg.assess(d, network=False)
        self.assertEqual(g["verdict"], "BLOCKED")
        final, _ = vg.final_verdict("BLOCKED", "PASS", d, network=False)
        self.assertEqual(final, "BLOCKED")

    def test_duplicate_attempts_do_not_count_as_five(self):
        d = make_task(self.home, "T-9004", "blocked-dupes",
                      result="STATUS: BLOCKED\nThe site returned 404 not found.\n")
        rows = [{"approach": "curl the public API", "result": "404"}] * 5
        (d / "ATTEMPTS.json").write_text(json.dumps(rows) + "\n")
        v, c = bc.gate(d, (d / "RESULT.md").read_text())
        self.assertEqual(v, "INSUFFICIENT_ATTEMPTS")
        self.assertEqual(c["attempts_logged"], 1)


class StaleRetest(Base):
    def test_stale_failure_queues_retest_and_is_not_a_hard_no(self):
        q = self.queue
        (q / "dispatch").mkdir(parents=True, exist_ok=True)
        now = dt.datetime(2026, 11, 24, 13, 0, tzinfo=ET)
        attempts = "\n".join([
            "task_id\tkey\tattempt\tlane\tstarted\tfinished\trun_result\tverify_method\tverify_result\tstage\tcause\tfolder\trecorded",
            "T-1\tT-1\t1\theadless\t2026-11-24T12:00:00-05:00\t2026-11-24T12:10:00-05:00\tRUN_OK\tscript\tPASS\tVERIFIED\t\t/x/T-1-safedose-pr\t2026-11-24T12:10:00-05:00",
            "T-2\tT-2\t1\theadless\t2026-10-10T12:00:00-05:00\t2026-10-10T12:20:00-05:00\tRUN_FAILED\tscript\tFAIL\tRUN_FAILED\tresearch failed\t/x/T-2-research-brief\t2026-10-10T12:20:00-05:00",
        ]) + "\n"
        (q / "dispatch" / "attempts.tsv").write_text(attempts)
        (q / "templates").mkdir(exist_ok=True)
        (q / "templates" / "standing-agent-rules.md").write_text("rules\n")
        data = cap.build(q, now=now, previous_versions={})
        sk = data["agents"]["Codex"]["skills"]["research"]
        self.assertEqual(sk["status"], "STALE")
        self.assertEqual(sk["last_result"], "fail")
        self.assertFalse(cap.is_hard_no(data, "Codex", "research"))
        self.assertTrue(cap.can_route(data, "Codex", "research"))
        self.assertEqual(cap.pick_agent(data, "research", preferred="Codex"), "Codex")
        queued = cap.queue_stale_retests(q, data, max_retests=3, now=now)
        self.assertTrue(any(i["agent"] == "Codex" and i["skill"] == "research" for i in queued), queued)
        ready = list((q / "ready").glob("T-RETEST-CODEX-research*"))
        self.assertTrue(ready)
        self.assertTrue((ready[0] / "TASK.md").is_file())
        self.assertTrue((ready[0] / "SMALL").is_file())
        # write + reload: still not a hard no
        cap.write(q, data)
        loaded = json.loads((q / "agents" / "capabilities.json").read_text())
        self.assertTrue(cap.can_route(loaded, "Codex", "research"))
        # Gemini routing must keep a stale skill eligible
        import pipeline_ahead as pa
        types = pa.gemini_types_from_capabilities(q)
        # defaults always present; stale Codex data should not remove research from Gemini defaults
        self.assertIn("research", types)

    def test_fresh_failure_is_hard_no_for_routing(self):
        q = self.queue
        (q / "dispatch").mkdir(parents=True, exist_ok=True)
        now = dt.datetime(2026, 11, 24, 13, 0, tzinfo=ET)
        attempts = "\n".join([
            "task_id\tkey\tattempt\tlane\tstarted\tfinished\trun_result\tverify_method\tverify_result\tstage\tcause\tfolder\trecorded",
            "T-3\tT-3\t1\theadless\t2026-11-23T12:00:00-05:00\t2026-11-23T12:05:00-05:00\tRUN_FAILED\tscript\tFAIL\tRUN_FAILED\tlinear failed\t/x/T-3-linear-update\t2026-11-23T12:05:00-05:00",
        ]) + "\n"
        (q / "dispatch" / "attempts.tsv").write_text(attempts)
        data = cap.build(q, now=now, previous_versions={})
        self.assertTrue(cap.is_hard_no(data, "Codex", "linear"))
        self.assertFalse(cap.can_route(data, "Codex", "linear"))
        self.assertNotEqual(cap.pick_agent(data, "linear", preferred="Codex"), "Codex")


class ChainSpec(Base):
    def test_chain_picks_agents_and_passes_output(self):
        q = self.queue
        now = dt.datetime(2026, 11, 24, 13, 0, tzinfo=ET)
        (q / "dispatch").mkdir(parents=True, exist_ok=True)
        (q / "dispatch" / "attempts.tsv").write_text(
            "task_id\tkey\tattempt\tlane\tstarted\tfinished\trun_result\tverify_method\tverify_result\tstage\tcause\tfolder\trecorded\n"
            "T-1\tT-1\t1\tclaude\t2026-11-24T12:00:00-05:00\t2026-11-24T12:02:00-05:00\tRUN_OK\tscript\tPASS\tVERIFIED\t\t/x/T-1-writing-brief\t2026-11-24T12:02:00-05:00\n"
        )
        data = cap.build(q, now=now, previous_versions={})
        cap.write(q, data)
        task = make_task(self.home, "T-9100", "chain-demo")
        (task / "CHAIN.json").write_text(json.dumps({
            "steps": [
                {"id": "draft", "agent": "auto", "skill": "writing", "kind": "prompt",
                 "prompt": "Write a short note.", "output": "evidence/draft.md"},
                {"id": "review", "agent": "script", "skill": "writing", "kind": "review",
                 "input_from": "draft", "output": "evidence/review.md",
                 "require": ["capability map", "five", "chain", "STALE"]},
                {"id": "file", "agent": "script", "skill": "sheets_drive", "kind": "drive_upload",
                 "input_from": "review", "output": "evidence/drive.json"},
            ]
        }, indent=2) + "\n")
        draft = (
            "# Collective agent note\n\n"
            "This short document covers the capability map, the five approaches rule, "
            "how we chain agents for a larger goal, and why a STALE score must be retested "
            "instead of treated as a hard no. " * 4
        )
        def prompt_fn(agent, prompt, dest, workdir):
            Path(dest).write_text(draft, encoding="utf-8")
            return {"ok": True, "path": str(dest), "agent_used": agent}
        uploaded = {}
        def upload_fn(inp, dest):
            Path(dest).write_text(json.dumps({"results": [{"ok": True, "link": "https://drive.google.com/file/d/TEST/view", "path": inp}]}), encoding="utf-8")
            uploaded["inp"] = inp
            uploaded["link"] = "https://drive.google.com/file/d/TEST/view"
            return {"ok": True, "path": str(dest), "link": uploaded["link"]}
        result = chain_run.run_chain(task, queue=q, cmap=data, execute=True,
                                     prompt_fn=prompt_fn, upload_fn=upload_fn)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["steps"][0]["agent"], "Claude")  # auto + recent writing success
        self.assertEqual(result["steps"][1]["status"], "PASS")
        self.assertEqual(result["steps"][2]["link"], uploaded["link"])
        self.assertTrue(Path(uploaded["inp"]).is_file())
        self.assertTrue((task / "CHAIN_RESULT.json").is_file())


if __name__ == "__main__":
    run()
