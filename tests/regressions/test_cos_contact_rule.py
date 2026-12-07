"""Standing rule: agents contact Chief of Staff only when necessary (Rodney, Nov 24, 2026).

Checks that TASK_RULES.md, the AGENTS.md generator, generated instruction
files, and lane prompt templates all carry the rule text.
"""
from __future__ import annotations

from _rt import AQ as CODE_ROOT, Base


def _has(text: str, needle: str) -> bool:
    return needle.lower() in text.lower()


class CosContactInstructionSurfaces(Base):
    def test_rules_generator_templates_and_built_instructions_carry_text(self):
        rules = (CODE_ROOT / "TASK_RULES.md").read_text(encoding="utf-8")
        start = rules.lower().find("## contact chief of staff when necessary")
        self.assertNotEqual(start, -1)
        section = rules[start:]
        for needle in (
            "Contact Chief of Staff when necessary",
            "Sign in to Grok Bot via Google",
            "No check-ins or chatter",
            "Never include local file paths, credentials, or personal details",
            "Do not use Rodney's everyday Chrome",
        ):
            self.assertTrue(_has(section, needle), f"missing in TASK_RULES.md: {needle}")
        self.assertNotIn("\u2013", section)
        self.assertNotIn("\u2014", section)

        gen_src = (CODE_ROOT / "tools" / "gen_agents_md.py").read_text(encoding="utf-8")
        self.assertIn('("Contact Chief of Staff when necessary"', gen_src)
        self.assertTrue(_has(gen_src, "sign in to Grok Bot via Google"))

        import gen_agents_md
        body = gen_agents_md.build(rules)
        self.assertIn("Contact Chief of Staff when necessary", body)
        self.assertTrue(_has(body, "sign in to Grok Bot via Google"))
        self.assertNotIn("\u2013", body)
        self.assertNotIn("\u2014", body)

        tmpl = (CODE_ROOT / "templates" / "standing-agent-rules.md").read_text(encoding="utf-8")
        for needle in (
            "Contact Chief of Staff when necessary",
            "sign in to Grok Bot via Google",
            "No check-ins or chatter",
        ):
            self.assertTrue(_has(tmpl, needle), f"missing in standing-agent-rules.md: {needle}")

        apply_tmpl = (CODE_ROOT / "templates" / "apply-task-rules.md").read_text(encoding="utf-8")
        self.assertTrue(_has(apply_tmpl, "Contact Chief of Staff when necessary"))
        self.assertTrue(_has(apply_tmpl, "sign in to Grok Bot via Google"))

        for rel in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
            path = CODE_ROOT / rel
            if path.exists():
                text = path.read_text(encoding="utf-8")
                self.assertIn("Contact Chief of Staff when necessary", text)
                self.assertTrue(_has(text, "sign in to Grok Bot via Google"), rel)
