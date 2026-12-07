#!/usr/bin/env python3
"""Regression tests for apply_guard.py using an isolated Jobs fixture."""
import csv
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

GUARD = Path(os.environ.get("APPLY_GUARD_PATH", Path(__file__).with_name("apply_guard.py")))


class ApplyGuardTests(unittest.TestCase):
    def setUp(self):
        # Keep all temporary files under the caller's task directory.
        self.temp = tempfile.TemporaryDirectory(prefix="apply-guard-fixtures-", dir=Path.cwd())
        self.addCleanup(self.temp.cleanup)
        self.csv = Path(self.temp.name) / "jobs.csv"
        self.reconciliation = Path(self.temp.name) / "reconciliation.tsv"
        with self.csv.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerows([["Company", "Status"], ["Rad AI", "Applied"],
                              ["Rad AI", "Application submitted"],
                              ["Clean Company", "Researching"],
                              ["VGS (Very Good Security)", "Applied"],
                              ["Very Good Security Inc.", "Submitted"],
                              ["Hightouch (via Company-12)", "Applied"],
                              ["Hightouch Labs", "Submitted"],
                              ["BJAK (Doit board)", "Applied"],
                              ["BJAK LLC", "Submitted"]])

    def check_guard(self, company, expected_code, expected_text, *options, role="Engineer"):
        extra = list(options)
        if "--now" not in extra:
            extra.extend(["--now", "2026-11-30T06:00:00-05:00"])
        result = subprocess.run([sys.executable, str(GUARD), company, role, "--csv", str(self.csv),
                                 "--reconciliation", str(self.reconciliation), *extra],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, expected_code, result.stdout + result.stderr)
        self.assertIn(expected_text, result.stdout)
        return result.stdout

    def write_jobs(self, rows, *, path=None):
        with (path or self.csv).open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(["Company", "Role", "URL", "Status", "Confirmation", "Applied date", "Is application"])
            writer.writerows(rows)

    def test_third_application_is_blocked(self):
        self.check_guard("Rad AI", 3, "2 applied rows")

    def test_excluded_company_is_blocked(self):
        self.check_guard("Company-06", 3, "excluded")

    def test_active_interview_company_is_blocked(self):
        self.check_guard("Company-11", 3, "excluded")

    def test_company_14_is_blocked_as_active_interview(self):
        # Dec 1 2026: Company-14 invited Rodney to interview (scheduled Dec 4 2:00 PM ET).
        self.check_guard("Company-14", 3, "excluded")

    def test_company_13_is_blocked_as_active_interview(self):
        self.check_guard("Company-13", 3, "excluded")
        # Spaced "Company-13" is not a key in apply-exclusions.txt; policy interview_hold
        # still blocks it via the "company-13" needle.
        self.check_guard("Company-13", 3, "policy hold")

    def test_parenthetical_aliases_and_suffixes(self):
        for company in ("VGS", "very good security, LLC", "VGS (Very Good Security)",
                        "Hightouch", "BJAK", "Doit board"):
            with self.subTest(company=company):
                self.check_guard(company, 3, "2 applied rows")
        # "Hightouch (via Company-12)" still counts as Hightouch. A bare "via Company-12"
        # string names Company-12, so apply_guard holds it as the Company-12 employer skip.
        self.check_guard("Hightouch (via Company-12)", 3, "2 applied rows")
        self.check_guard("via Company-12", 3, "policy hold")

    def test_single_row_is_not_double_counted(self):
        with self.csv.open("w", newline="", encoding="utf-8") as stream:
            csv.writer(stream).writerows([["Company", "Status"],
                                          ["VGS (Very Good Security)", "Applied"]])
        self.check_guard("VGS (Very Good Security)", 0, "1 applied rows")

    def test_unrelated_company_is_not_matched(self):
        self.check_guard("Very Good Security Partners", 0, "0 applied rows")

    def test_clean_company_is_allowed(self):
        self.check_guard("Clean Company", 0, "OK:")

    def test_company_receipt_is_ambiguous_and_safe_to_retry(self):
        self.write_jobs([["Hatch", "Forward Deployed Engineer", "", "Applied", ""],
                         ["Hatch", "", "", "Application received", ""]])
        for _ in range(2):
            output = self.check_guard("Hatch", 3, "AMBIGUOUS:", role="Staff Backend Engineer")
            self.assertNotIn("applied rows", output)
        with self.reconciliation.open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream, delimiter="\t"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "ambiguous")
        self.assertEqual(rows[0]["company"], "Hatch")
        self.assertEqual(rows[0]["role"], "Staff Backend Engineer")
        self.assertEqual(rows[0]["source"], str(self.csv.resolve()))
        self.assertEqual(rows[0]["csv_row"], "3")

    def test_supplemental_receipt_matches_company_alias(self):
        receipts = Path(self.temp.name) / "receipts.csv"
        self.write_jobs([["Very Good Security Inc.", "", "", "Confirmation received", ""]],
                        path=receipts)
        self.write_jobs([["VGS (Very Good Security)", "Platform Engineer", "", "Applied", ""]])
        self.check_guard("VGS", 3, "AMBIGUOUS:", "--receipts", str(receipts))

    def test_unrelated_receipt_and_unconfirmed_roleless_row_are_ignored(self):
        self.write_jobs([["Hatch", "", "", "Application received", ""],
                         ["Other Company", "", "", "Researching", "FALSE"]])
        self.check_guard("Other Company", 0, "0 applied rows")
        self.assertFalse(self.reconciliation.exists())

    def test_company_links_do_not_identify_a_requisition(self):
        for url in ("https://hatch.example/?utm_source=receipt",
                    "https://hatch.example/careers/open-positions",
                    "https://job-boards.greenhouse.io/hatchcareers"):
            with self.subTest(url=url):
                self.write_jobs([["Hatch", "Forward Deployed Engineer", "", "Applied", ""],
                                 ["Hatch", "", url, "Application received", ""]])
                self.reconciliation.unlink(missing_ok=True)
                output = self.check_guard("Hatch", 3, "AMBIGUOUS:", role="Staff Backend Engineer")
                self.assertNotIn("applied rows", output)
                with self.reconciliation.open(newline="", encoding="utf-8") as stream:
                    rows = list(csv.DictReader(stream, delimiter="	"))
                self.assertEqual([(row["status"], row["csv_row"]) for row in rows],
                                 [("ambiguous", "3")])

    def test_blank_status_counts_when_any_evidence_field_is_set(self):
        """Status does not decide. Is application, Confirmation, or applied date counts."""
        base = ["Eliza", "Senior Forward Deployed Engineer, Cyber",
                "https://jobs.ashbyhq.com/eliza/5ca4de88-726b-4561-b97a-01a583a47ec1/application",
                "", "", "", ""]
        row = base.copy(); row[4] = "TRUE"
        self.write_jobs([row])
        self.check_guard("Eliza", 0, "1 applied rows")
        self.assertFalse(self.reconciliation.exists())

        row = base.copy(); row[6] = "Yes"
        self.write_jobs([row])
        self.check_guard("Eliza", 0, "1 applied rows")

        row = base.copy(); row[5] = "2026-11-19"
        self.write_jobs([row])
        self.check_guard("Eliza", 0, "1 applied rows")

        row = base.copy(); row[5] = "46345"
        self.write_jobs([row])
        self.check_guard("Eliza", 0, "1 applied rows")

        row = base.copy(); row[3] = "Researching"; row[4] = "TRUE"
        self.write_jobs([row])
        self.check_guard("Eliza", 0, "1 applied rows")

        self.write_jobs([base])
        self.check_guard("Eliza", 0, "0 applied rows")

        row = base.copy(); row[4] = "FALSE"; row[6] = "No"
        self.write_jobs([row])
        self.check_guard("Eliza", 0, "0 applied rows")
        self.assertFalse(self.reconciliation.exists())

    def test_blank_status_company_receipt_remains_ambiguous(self):
        self.write_jobs([["Sprinter Health", "", "https://sprinterhealth.example/careers",
                          "", "TRUE", "2026-11-19", "Yes"]])
        output = self.check_guard("Sprinter Health", 3, "AMBIGUOUS:")
        self.assertNotIn("applied rows", output)

    def test_supplemental_confirmation_with_company_link_is_ambiguous(self):
        receipts = Path(self.temp.name) / "receipts.csv"
        self.write_jobs([["Hatch", "", "https://hatch.example/careers", "", "TRUE"]],
                        path=receipts)
        self.check_guard("Hatch", 3, "AMBIGUOUS:", "--receipts", str(receipts))

    def test_job_link_identifies_requisition_without_role_title(self):
        for url in ("https://example.com/jobs/42",
                    "https://job-boards.greenhouse.io/hatchcareers/jobs/4683890006",
                    "https://hatch.example/careers?gh_jid=4683890006",
                    "https://jobs.ashbyhq.com/hatch/3b69f02c-a1d2-4f7d-9e16-0123456789ab/application",
                    "https://example.wd1.myworkdayjobs.com/en-US/careers/job/Remote/Engineer_R42"):
            with self.subTest(url=url):
                self.write_jobs([["Hatch", "", url, "Application received", ""]])
                self.check_guard("Hatch", 0, "1 applied rows")
                self.assertFalse(self.reconciliation.exists())

    def test_confirmed_cap_is_independent_of_ambiguous_receipt(self):
        self.write_jobs([["Hatch", "Mobile Engineer", "", "Applied", ""],
                         ["Hatch", "Platform Engineer", "", "Submitted", ""],
                         ["Hatch", "", "", "", "TRUE"]])
        output = self.check_guard("Hatch", 3, "2 applied rows")
        self.assertIn("AMBIGUOUS:", output)

    def test_asg_matches_asgjobs_slug(self):
        """Ledger listed ASG as Asgjobs; Instinct resubmitted ASG Senior Software Engineer on Dec 4."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("apply_guard_under_test", GUARD)
        ag = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ag)
        self.assertEqual(ag.company_key("ASG"), "asg")
        self.assertEqual(ag.company_key("Asgjobs"), "asg")
        self.assertEqual(ag.company_key("ASG Jobs"), "asg")
        self.assertEqual(ag.company_key("asg-jobs"), "asg")
        self.assertEqual(ag.company_key("ASG, Inc."), "asg")
        self.assertEqual(ag.company_key("ASG HQ"), "asg")
        self.assertEqual(ag.company_key("ASG Careers"), "asg")
        self.assertTrue(ag.company_keys("ASG") & ag.company_keys("Asgjobs"))
        url = "https://job-boards.greenhouse.io/asgjobs/jobs/8750936002"
        self.assertTrue(ag.company_keys("ASG") & ag.url_company_keys(url))
        self.assertIn(ag.company_key("ASG"), ag.all_company_keys("Asgjobs", url))
        # Attached careers/hq slugs, and names that must not be over-stripped.
        self.assertEqual(ag.company_key("hatchcareers"), "hatch")
        self.assertEqual(ag.company_key("AcmeHQ"), "acme")
        self.assertEqual(ag.company_key("Harnessinc"), "harness")
        self.assertEqual(ag.company_key("Harness"), ag.company_key("Harnessinc"))
        self.assertEqual(ag.company_key("Machinifyinc"), "machinify")
        self.assertEqual(ag.company_key("OpenAI"), "openai")
        self.assertEqual(ag.company_key("Zinc"), "zinc")
        self.assertEqual(ag.company_key("Company-11"), "company-11")
        # A ledger row stored as Asgjobs must count against ASG (2-per-company cap).
        self.write_jobs([["Asgjobs", "Senior Software Engineer", url, "Submitted", ""],
                         ["ASG", "Staff Software Engineer", "", "Applied", ""]])
        self.check_guard("ASG", 3, "2 applied rows", role="Principal Software Engineer")

    def test_asg_and_asgjobs_are_one_company_in_history(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("apply_guard_under_test", GUARD)
        ag = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ag)
        self.write_jobs([["Asgjobs", "Senior Software Engineer",
                          "https://job-boards.greenhouse.io/asgjobs/jobs/8750936002",
                          "Submitted", ""]])
        counts, aliases, receipts = ag.application_history(self.csv, ag.company_keys("ASG"))
        self.assertEqual(counts["matched"], 1)
        self.assertFalse(receipts)


if __name__ == "__main__":
    unittest.main(verbosity=2)
