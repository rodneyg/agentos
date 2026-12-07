"""Gap fixes after the Nov 24 2026 learning-upkeep audit: Company-11 off the
active-interview list, ATS 'Forward Deployed Engineer' is not a deploy claim,
docs_index heading/title rule matching, osascript timeout floors, CHANGES.tsv
text guard, capabilities markdown from the TSV, and Instinct/Dots handoff
links (Google Docs only)."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import Base  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))


class Company_11NotActiveInterview(unittest.TestCase):
    def test_guards_and_rules_dropped_company_11(self):
        import needs_rodney_guard as nrg
        import stage_linkedin_instinct_replies as sl
        import relationship_guard as rg
        import discover_expand as de
        import econ_refresh as er

        self.assertNotIn("company-11", nrg.ACTIVE_INTERVIEW)
        self.assertNotIn("company-11", sl.EXCLUDED_COMPANIES)
        self.assertFalse(any(name.lower() == "company-11" for name, *_ in rg.STANDING_EXCLUSIONS))
        self.assertNotIn("company-11", de.EXCLUDED)
        self.assertIsNone(er.RODNEY_FIRST_RE.search("Update from Company-11"))
        self.assertIsNotNone(er.RODNEY_FIRST_RE.search("Update from Company-01"))
        rules = (ROOT / "TASK_RULES.md").read_text()
        # Still may mention Company-11 historically; must not list it as an active interview.
        self.assertNotIn("active-interview companies (Company-11", rules)
        self.assertNotIn("flag for Rodney: Company-11", rules)
        src = (TOOLS / "stage_linkedin_instinct_replies.py").read_text()
        self.assertNotIn("person is Company-11", src)

    def test_apply_exclusions_keeps_rejected_company_off_new_applications(self):
        text = (ROOT / "playbooks" / "apply-exclusions.txt").read_text()
        self.assertIn("Company-11 | never | Rejected Nov 24, 2026", text)
        self.assertNotIn("Active interview company", text.split("Company-11", 1)[1].split("\n", 1)[0])


class DeployClaimNotJobTitle(unittest.TestCase):
    def test_forward_deployed_engineer_is_not_a_deploy_claim(self):
        import delivery_outcomes as d

        ats = "STATUS: SUCCESS\nTrase Forward Deployed Engineer is in the apply backlog.\n"
        self.assertIsNone(d.CLAIM_DEPLOY_RE.search(ats))
        self.assertIsNotNone(d.CLAIM_DEPLOY_RE.search("Vercel deployment succeeded"))
        self.assertIsNotNone(d.CLAIM_DEPLOY_RE.search("Production deployment succeeded"))
        self.assertIsNotNone(d.CLAIM_DEPLOY_RE.search("SafeDose was deployed to production"))


class DocsIndexRuleMatch(unittest.TestCase):
    def test_heading_and_id_match_are_not_no_change(self):
        import docs_index as di

        heading = "Ask Rodney, never hedge on intent (standing rule, Rodney, voice, Nov 20, 2026, 10:59 AM ET)"
        rules_text = f"## {heading}\n\nTake the default and execute it.\nFree-text application questions (L0260).\n"
        rules = di.rule_sections(rules_text)
        hit = di.rule_from_title(
            "2026-11-20 Ask Rodney, never hedge on intent (standing rule, Rodney, voice, Nov 20, 2026, 10:59 AM ET",
            "Write it down. No files named.",
            rules,
            rules_text,
        )
        self.assertEqual(hit, heading)
        by_id = di.rule_from_title(
            "Free-text application questions are not blockers",
            "Agents skipped routine questions. Id only here? wait L0260 is in the rules body.",
            rules,
            rules_text,
        )
        # Title also appears? The title "free text application questions are not blockers"
        # may not be in rules_text; L0260 should still match.
        self.assertEqual(by_id, "TASK_RULES.md (id cited)")
        miss = di.rule_from_title(
            "A private scratch note about apples",
            "No rule, no file, no test.",
            rules,
            rules_text,
        )
        self.assertEqual(miss, "")


class OsaTimeoutFloor(unittest.TestCase):
    def test_short_page_waits_are_raised(self):
        import osa_run

        self.assertGreaterEqual(osa_run.resolve_timeout(22, kind="page"), 90)
        self.assertGreaterEqual(osa_run.resolve_timeout(35, kind="osa"), 90)
        self.assertEqual(osa_run.resolve_timeout(180, kind="page"), 180)
        self.assertEqual(osa_run.resolve_timeout(None, kind="page"), osa_run.DEFAULT_PAGE_WAIT_SEC)


class ChangesLogGuard(unittest.TestCase):
    def test_rejects_gzip_and_recovers_valid_rows(self):
        import changes_log

        self.assertTrue(changes_log.field_ok("apply-manual"))
        self.assertFalse(changes_log.field_ok(b"ok\x1f\x8bnot-text"))
        self.assertFalse(changes_log.fields_ok(["ok", b"\x8b"]))
        raw = (
            b"2026-11-22 07:38:59 ET\tapply-manual\tlabel\tproblem\ttest.py\tok\tsnap.tgz\n"
            b"tail\x1f\x8b\x08\x00garbage"
            b"2026-11-24 21:24:26 ET\tapply\tkeep\tproblem\tt.py\tpass\tother.tgz\n"
        )
        rows = changes_log.recover_lines(raw)
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0].startswith("2026-11-22"))
        self.assertTrue(rows[1].startswith("2026-11-24"))
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "CHANGES.tsv"
            changes_log.main(["--append-safe", str(p), "2026-11-24 22:00:00 ET", "apply", "x", "y", "t", "pass", "s"])
            # binary field is sanitized
            rc = changes_log.main(["--append-safe", str(p), "2026-11-24 22:00:01 ET", "apply", "x", "y", "t", "pass", "\x1f\x8bdata"])
            self.assertEqual(rc, 0)
            text = p.read_text(encoding="utf-8")
            self.assertIn("corrupt-field-dropped", text)
            self.assertNotIn("\x1f", text)


class CapabilitiesFromTsv(unittest.TestCase):
    def test_render_groups_by_agent(self):
        import render_capabilities_md as r

        tsv = (
            "agent\ttask_type\tsuccesses\tfailures\tlast_result\tknown_blockers\tworkaround\tconsecutive_successes\tinterval_min\n"
            "Codex\tcode\t2\t0\tsuccess\t\t\t2\t15\n"
            "Claude\tscreen\t1\t1\tfail\tblock\tretry\t0\t15\n"
        )
        md = r.render(tsv)
        self.assertIn("# Agent capabilities", md)
        self.assertIn("## Codex", md)
        self.assertIn("**code**: 2 success, 0 fail, last=success, streak=2", md)
        self.assertIn("## Claude", md)


class HandoffGoogleDocOnly(unittest.TestCase):
    def test_message_format_has_lessons_doc_not_mini_path(self):
        text = (ROOT / "playbooks" / "agent-handoff.md").read_text()
        start = text.index("## Message format")
        end = text.index("## Known failures")
        body = text[start:end]
        self.assertIn(
            "https://docs.google.com/document/d/EXAMPLE_DOC_ID_11/edit",
            body,
        )
        self.assertNotIn("~/agent-queue", body)
        self.assertNotIn("~/agent-queue", body)
