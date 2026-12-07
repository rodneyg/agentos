#!/usr/bin/env python3
"""Relationship guard: the Person-29 / contact-bc76507f@example.com case and nearby controls."""

import csv
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import relationship_guard
import send_queue

TOOL = Path(send_queue.__file__)


class Person57RelationshipGuardTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.fixture = Path(temporary.name)
        self.people = self.fixture / "people.tsv"
        self.people.write_text(
            "id\tname\temail\tfirm_hint\n"
            "P32\tPerson-57\contact-c3437db3@example.com\tCOMPANY-22 (New Zealand fund)\n"
            "P27\tPerson-58\contact-65e340e6@example.com\tUpfront Ventures\n"
        )
        self.suppression = self.fixture / "suppression.tsv"
        # The regression case is the relationship index (people.tsv), not
        # suppression. Leave suppression empty so the missed-name is exposed
        # if the name-across-domain guard is missing.
        self.suppression.write_text("email_norm\tadded_at_et\treason\tsource\tname_norm\n")
        self.index = self.fixture / "relationship-index.tsv"
        self.index.write_text(
            "name\temail\tcompany\tdomain\tsource\n"
            "Person-29\contact-c3437db3@example.com\tCOMPANY-22\tcompany-22.co.nz\tgmail-thread:1a00000000000008\n"
        )
        self.exclusions = self.fixture / "apply-exclusions.txt"
        self.exclusions.write_text("# empty fixture\n")
        self.ledger = self.fixture / "ledger.tsv"
        self.ledger.write_text("\t".join(send_queue.LEDGER_FIELDS) + "\n")
        self.gmail = self.fixture / "gmail-index.tsv"
        self.gmail.write_text("\t".join(send_queue.LEDGER_FIELDS) + "\n")
        self.queue = self.fixture / "queue.tsv"
        self.lock = self.fixture / "queue.lock"
        self.env = {
            **os.environ,
            "SEND_QUEUE_PATH": str(self.queue),
            "SENT_LEDGER_PATH": str(self.ledger),
            "GMAIL_SENT_INDEX_PATH": str(self.gmail),
            "SEND_QUEUE_LOCK": str(self.lock),
            "SUPPRESSION_PATH": str(self.suppression),
            "RELATIONSHIP_PEOPLE_PATH": str(self.people),
            "RELATIONSHIP_INDEX_PATH": str(self.index),
            "RELATIONSHIP_EXCLUSIONS_PATH": str(self.exclusions),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        self.body = self.fixture / "body.txt"
        footer = send_queue.COMMERCIAL_FOOTER.replace(
            "[POSTAL_ADDRESS]", "742 Test Fixture Road, Example City, MI 48000"
        )
        self.body.write_text(
            "Hi Person-57,\n\nWhich COMPANY-23 portfolio teams already have agents "
            "running in production?\n\nExample Owner Jr.\n\n" + footer + "\n"
        )

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(TOOL), *args],
            env=self.env,
            text=True,
            capture_output=True,
            check=False,
        )

    def check(self, to, subject="Production agent reliability - COMPANY_23 Ventures", name="", company=""):
        args = [
            "check",
            "--commercial",
            "--to",
            to,
            "--subject",
            subject,
            "--body-file",
            str(self.body),
        ]
        if name:
            args.extend(["--name", name])
        if company:
            args.extend(["--company", company])
        return self.cli(*args)

    def test_person_29_company_23_email_is_blocked(self):
        """The missed case: contact-bc76507f@example.com is Person-29, already at contact-4acc4d52@example.com."""
        result = self.check(
            "contact-bc76507f@example.com",
            name="Person-29",
            company="COMPANY-23 Ventures",
        )
        self.assertEqual(result.returncode, 6, result.stdout + result.stderr)
        self.assertIn("relationship-blocked", result.stderr)
        self.assertIn("Person-29", result.stderr)

    def test_person57_local_part_without_name_is_still_blocked(self):
        result = self.check("contact-bc76507f@example.com")
        self.assertEqual(result.returncode, 6, result.stdout + result.stderr)
        self.assertIn("relationship-blocked", result.stderr)

    def test_display_name_across_domains_is_blocked(self):
        result = self.check("Person-29 <contact-bc76507f@example.com>")
        self.assertEqual(result.returncode, 6, result.stdout + result.stderr)
        self.assertIn("relationship-blocked", result.stderr)

    def test_known_company_22_email_is_blocked(self):
        result = self.check("contact-4acc4d52@example.com", name="Person-29", company="COMPANY-22")
        self.assertEqual(result.returncode, 6, result.stdout + result.stderr)
        self.assertIn("relationship-blocked", result.stderr)

    def test_unrelated_storefront_is_allowed(self):
        result = self.check(
            "contact-63bdbbfd@example.com",
            subject="Product swatches and image alt text - MUSH",
            company="MUSH",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)

    def test_other_investor_name_is_blocked(self):
        result = self.check(
            "person58@example.net",
            name="Person-58",
            company="Upfront Ventures",
        )
        self.assertEqual(result.returncode, 6, result.stdout + result.stderr)
        self.assertIn("Person-58", result.stderr)


if __name__ == "__main__":
    unittest.main()
