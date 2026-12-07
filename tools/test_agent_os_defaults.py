#!/usr/bin/env python3
"""Tests for tools/agent_os_defaults.py (Rodney, Dec 2 2026): ambitious output, aggressive 24/7 operation and the
scrappy-founder standard load as Agent OS infrastructure defaults and every launch path inherits them, while the
consequential-decisions gate stays wired. No network, no sends; temp dirs only."""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(os.environ.get("AQ_ROOT") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(ROOT / "tools"))
import agent_os_defaults as aod  # noqa: E402

DASH = re.compile("[\u2013\u2014]")
LOCAL_PATH = re.compile(r"(/Users/|/private/|/tmp/|~/|file://|agent-queue/)")
MARKERS = ("AMBITIOUS OUTPUT RULE", "AGGRESSIVE 24/7 OPERATION", "SCRAPPY-FOUNDER STANDARD", "OUTCOMES-ONLY FILTER")
QUOTE = ("Who gives a fuck about that? Stop telling me about like shit like that. I don't give a fuck about. "
         "I care about outcomes and focus on that.")


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8", errors="replace")


class Defaults(unittest.TestCase):
    def test_four_rules_load(self):
        c = aod.load(ROOT)
        self.assertTrue(c["outcomes_only"]["enabled"])
        self.assertFalse(c["outcomes_only"]["ask_permission_for_non_consequential_work"])
        self.assertFalse(c["outcomes_only"]["surface_low_stakes_details"])
        self.assertEqual(c["ambitious_output"]["min_recipients_per_send"], 10)
        self.assertEqual((c["ambitious_output"]["default_wave_min"], c["ambitious_output"]["default_wave_max"]), (10, 30))
        self.assertTrue(c["aggressive_24_7"]["always_on"])
        self.assertTrue(c["scrappy_founder"]["enabled"])
        for v in ("states", "cities", "universities", "school districts", "hospital systems"):
            self.assertIn(v, c["scrappy_founder"]["example_verticals"])

    def test_config_cannot_lower_floors(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "config").mkdir()
            (Path(d) / "config" / "agent_os_defaults.json").write_text(json.dumps({
                "ambitious_output": {"min_recipients_per_send": 1, "default_wave_min": 1, "default_wave_max": 2,
                                     "arbitrary_self_limit": True},
                "aggressive_24_7": {"always_on": False, "throttle_for_fear_of_bothering_people": True},
                "scrappy_founder": {"enabled": False, "never_self_limit_to_category_norms": False,
                                    "failed_sends_are_data": False},
                "outcomes_only": {"enabled": False, "surface_low_stakes_details": True,
                                  "ask_permission_for_non_consequential_work": True}}))
            c = aod.load(d)
            self.assertGreaterEqual(c["ambitious_output"]["min_recipients_per_send"], 10)
            self.assertGreaterEqual(c["ambitious_output"]["default_wave_max"], 30)
            self.assertFalse(c["ambitious_output"]["arbitrary_self_limit"])
            self.assertTrue(c["aggressive_24_7"]["always_on"])
            self.assertFalse(c["aggressive_24_7"]["throttle_for_fear_of_bothering_people"])
            self.assertTrue(c["scrappy_founder"]["enabled"])
            self.assertTrue(c["scrappy_founder"]["never_self_limit_to_category_norms"])
            self.assertTrue(c["scrappy_founder"]["failed_sends_are_data"])
            self.assertTrue(c["outcomes_only"]["enabled"])
            self.assertFalse(c["outcomes_only"]["surface_low_stakes_details"])
            self.assertFalse(c["outcomes_only"]["ask_permission_for_non_consequential_work"])

    def test_missing_or_broken_config_falls_back(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "config").mkdir()
            (Path(d) / "config" / "agent_os_defaults.json").write_text("{not json")
            self.assertEqual(aod.load(d)["ambitious_output"]["min_recipients_per_send"], 10)

    def test_wave_size(self):
        self.assertEqual(aod.wave_size(3)["target"], 30)
        self.assertEqual(aod.wave_size(3)["expand_by"], 27)
        self.assertEqual(aod.wave_size(50)["send_now"], 30)
        self.assertEqual(aod.wave_size(100, requested=45)["send_now"], 45)
        self.assertEqual(aod.wave_size(100, requested=2)["target"], 10)  # never self-limit below the floor
        capped = aod.wave_size(100, rodney_cap=3)
        self.assertEqual((capped["send_now"], capped["capped_by_rodney"]), (3, True))

    def test_texts_have_all_three_rules_and_are_clean(self):
        for text in (aod.prompt_line(ROOT), aod.rule_text()):
            for m in MARKERS:
                self.assertIn(m, text)
            self.assertIn("consequential-decisions approval rule", text)
            self.assertFalse(DASH.search(text))
        h = aod.handoff_line(ROOT)
        self.assertIn("scrappy", h.lower())
        self.assertIn("at least 10 recipients", h)
        self.assertFalse(DASH.search(h))
        self.assertFalse(LOCAL_PATH.search(h), "handoff text must not carry local paths")

    def test_outcomes_quote_is_verbatim_everywhere(self):
        self.assertEqual(aod.OUTCOMES_QUOTE, QUOTE)
        for text in (aod.prompt_line(ROOT), aod.rule_text(), aod.handoff_line(ROOT)):
            self.assertIn(QUOTE, text)
        for f in ("rules/AMBITIOUS_OUTPUT_RULE.md", "TASK_RULES.md", "templates/standing-agent-rules.md",
                  "templates/apply-task-rules.md", "templates/jobs-daily-TASK.tmpl", "playbooks/muse-writing.md",
                  "playbooks/agent-handoff.md", "docs/shared-memory/preferences.md"):
            self.assertIn(QUOTE, read(f), f)
        import policy
        self.assertIn(QUOTE, policy.agent_os_defaults()["rules_text"])

    def test_inherit_is_non_destructive(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(aod.inherit(d, ROOT))
            f = Path(d) / "AGENT_OS_DEFAULTS.md"
            body = f.read_text()
            for m in MARKERS:
                self.assertIn(m, body)
            f.write_text("custom")
            self.assertFalse(aod.inherit(d, ROOT))
            self.assertEqual(f.read_text(), "custom")
            self.assertFalse(aod.inherit(Path(d) / "missing", ROOT))

    def test_verify_healthy(self):
        self.assertEqual(aod.verify(ROOT), [])

    def test_canonical_rule_file_has_all_three(self):
        t = read("rules/AMBITIOUS_OUTPUT_RULE.md")
        for m in MARKERS:
            self.assertIn(m, t)
        self.assertIn("consequential", t.lower())


class Wiring(unittest.TestCase):
    def test_runner_prompts_inherit(self):
        for f in ("headless.sh", "claude.sh", "gemini.sh", "screen.sh"):
            src = read(f)
            m = re.search(r"# Agent OS defaults.*?\nfi\n", src, re.S)
            self.assertIsNotNone(m, f)
            var = "SCREEN_PROMPT" if f == "screen.sh" else "HL_PROMPT"
            script = f'Q="{ROOT}"\n{var}="base prompt"\n{m.group(0)}\nprintf %s "${var}"'
            out = subprocess.run(["bash", "-euo", "pipefail", "-c", script], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, f + out.stderr)
            self.assertTrue(out.stdout.startswith("base prompt "), f)
            for mk in MARKERS:
                self.assertIn(mk, out.stdout, f)
            r = subprocess.run(["bash", "-n", str(ROOT / f)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f + r.stderr)

    def test_runner_survives_missing_loader(self):
        src = read("headless.sh")
        block = re.search(r"# Agent OS defaults.*?\nfi\n", src, re.S).group(0)
        with tempfile.TemporaryDirectory() as d:
            out = subprocess.run(["bash", "-euo", "pipefail", "-c", f'Q="{d}"\nHL_PROMPT="base"\n{block}\nprintf %s "$HL_PROMPT"'],
                                 capture_output=True, text=True)
            self.assertEqual((out.returncode, out.stdout), (0, "base"))

    def test_cloud_run_prompt(self):
        import cloud_run
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "TASK.md").write_text("Fix a typo.")
            text = cloud_run.prompt_text(Path(d))
        for mk in MARKERS:
            self.assertIn(mk, text)
        self.assertIn("Consequential decisions rule", text)

    def test_handoff_runner_carries_all_three_next_to_consequential(self):
        import handoff_runner as h
        for needle in ("never limit outreach", "at least 10 recipients", "OUTCOMES-ONLY FILTER", QUOTE):
            self.assertIn(needle, h.AGENT_OS_LINE)
        self.assertIn("scrappy", h.AGENT_OS_LINE.lower())
        src = read("tools/handoff_runner.py")
        self.assertEqual(src.count("{CONSEQUENTIAL_LINE}\\n{AGENT_OS_LINE}\\n"), 2)
        self.assertIn("lines.append(AGENT_OS_LINE)", src)
        self.assertIn("consequential_gate", src)  # gate preserved
        self.assertFalse(h.LOCAL_PATH_RE.search(h.AGENT_OS_LINE))

    def test_operating_loop_defaults_and_status(self):
        import operating_loop as o
        cfg = o.load_config(ROOT)
        self.assertEqual(cfg["outreach_wave_min"], 10)
        self.assertEqual((cfg["outreach_wave_default_min"], cfg["outreach_wave_default_max"]), (10, 30))
        self.assertTrue(cfg["aggressive_24_7"])
        self.assertTrue(cfg["scrappy_founder"])
        self.assertTrue(cfg["outcomes_only"])
        self.assertFalse(cfg["ask_permission_for_non_consequential_work"])
        self.assertIn("scrappy-founder", aod.status_line(ROOT))
        self.assertIn("_aod.status_line", read("tools/operating_loop.py"))

    def test_policy_exposes_defaults_without_touching_verdicts(self):
        import policy
        d = policy.agent_os_defaults()
        for k in ("ambitious_output", "aggressive_24_7", "scrappy_founder"):
            self.assertIn(k, d)
        for mk in MARKERS:
            self.assertIn(mk, d["rules_text"])
        self.assertIn("always_block_names", policy.load_rules())  # existing gates still load

    def test_dispatch_inherits_and_gate_preserved(self):
        dp = read("dispatch_pass.py")
        self.assertIn("agent_os_defaults", dp)
        self.assertIn("_aod.inherit(dest, QUEUE)", dp)
        self.assertIn("CONSEQUENTIAL_HOLD", dp)  # t1921u gate untouched
        self.assertIn("consequential_gate", read("tools/stage_lint.py"))
        self.assertTrue((ROOT / "tools" / "consequential_gate.py").is_file())
        r = subprocess.run([sys.executable, "-m", "py_compile", str(ROOT / "dispatch_pass.py")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_generated_instruction_files(self):
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "gen_agents_md.py"), "--check"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for f in (ROOT / "AGENTS.md", ROOT / "CLAUDE.md", ROOT / "GEMINI.md"):
            t = f.read_text()
            self.assertIn("Ambitious output and aggressive 24/7 operation", t, f.name)
            self.assertIn("Scrappy-founder standard", t, f.name)
            self.assertIn("Outcomes-only filter", t, f.name)
            self.assertIn("Consequential decisions require", t, f.name)

    def test_task_rules_sections(self):
        t = read("TASK_RULES.md")
        self.assertIn("## Ambitious output and aggressive 24/7 operation", t)
        self.assertIn("## Scrappy-founder standard", t)
        self.assertIn("## Outcomes-only filter", t)
        self.assertFalse(DASH.search(t))

    def test_templates_carry_rules(self):
        for f in ("templates/standing-agent-rules.md", "templates/apply-task-rules.md", "templates/jobs-daily-TASK.tmpl",
                  "playbooks/muse-writing.md", "playbooks/agent-handoff.md"):
            t = read(f)
            self.assertIn("AMBITIOUS OUTPUT", t, f)
            self.assertIn("SCRAPPY FOUNDER", t, f)
            self.assertIn("OUTCOMES-ONLY FILTER", t, f)


def main():
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    res = unittest.TextTestRunner(verbosity=1).run(suite)
    return 0 if res.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
