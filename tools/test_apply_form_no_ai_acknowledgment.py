"""Offline regression for T-18366: employer restrictions stop agent handoffs."""
import argparse
import csv
from contextlib import redirect_stdout
from io import StringIO
import datetime as dt
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

import apply_form_gate as gate
import apply_guard
import apply_stager
import build_batch
import handoff_runner

LIVEKIT_ID = "4e92b53c-85bf-40a7-ab3f-5dd6e4cf3362"
ALLOWED_ID = "abcde000-0000-4000-8000-000000000001"
LIVEKIT_ACK = (
    "for the application form and during interviews, we ask that you don't use AI assistance."
)
ALLOWED_PROMPT = "You may use AI tools to help complete this application if you choose."


def field(title, *, description=None, options=(), required=True, hidden=False):
    return {"field": {"title": title, "selectableValues": [{"label": option} for option in options]},
            "descriptionHtml": description, "isRequired": required, "isHidden": hidden}


def ashby_schema(job_id, *fields):
    return {"data": {"jobPosting": {"id": job_id, "applicationForm": {"sections": [
        {"fieldEntries": [field("Full Name"), *fields]},
    ]}}}}


FORMS = {
    LIVEKIT_ID: ashby_schema(LIVEKIT_ID, field(LIVEKIT_ACK)),
    ALLOWED_ID: ashby_schema(ALLOWED_ID, field(ALLOWED_PROMPT, required=False)),
}


def ashby_url(slug, job_id):
    return f"https://jobs.ashbyhq.com/{slug}/{job_id}/application"


def post(body):
    return FORMS[json.loads(body)["variables"]["jobPostingId"]]


def offline_fetch(slug, job_id, _post=None):
    return ORIGINAL_FETCH(slug, job_id, post=post)


ORIGINAL_FETCH = build_batch.fetch_ashby_form


class FormPolicyTests(unittest.TestCase):
    def test_livekit_and_allowed_schema(self):
        for slug, job_id, expected in (("livekit", LIVEKIT_ID, gate.SELF_SERVICE),
                                        ("fixture", ALLOWED_ID, "")):
            with self.subTest(slug=slug):
                self.assertEqual(gate.form_policy_reason(ashby_url(slug, job_id),
                                 html=json.dumps(FORMS[job_id])), expected)

    def test_helper_standalone_policy_and_acknowledgment_option(self):
        entries = [
            field("Statement", description="<b>Please complete this application</b> without using AI.", required=False),
            field("", options=["I confirm that I completed this application without AI assistance."]),
            field("Generative AI use is not permitted for these application responses."),
        ]
        for entry in entries:
            with self.subTest(entry=entry):
                self.assertEqual(gate.ashby_form_policy_reason([entry]), gate.SELF_SERVICE)

    def test_optional_ambiguous_or_other_stage_language(self):
        for text in (
            ALLOWED_PROMPT,
            "Do you use AI assistance in your work?",
            "Please tell us whether you do not use AI tools at work.",
            "Can you complete these answers without AI?",
            "Please complete this form without AI if possible.",
            "You can complete this form with or without AI.",
            "We encourage applicants to write in their own voice.",
            "Do not use AI tools during technical interviews.",
        ):
            with self.subTest(text=text):
                self.assertFalse(gate.no_ai_instruction(text))
        hidden = ashby_schema(LIVEKIT_ID, field(LIVEKIT_ACK, hidden=True))
        self.assertFalse(gate.ashby_form_policy_reason(gate.ashby_form_fields(gate.ashby_posting(hidden))))

    def test_html_form_only(self):
        self.assertEqual(
            gate.form_render_reason(f"<form><label>{LIVEKIT_ACK}</label><input required></form>"),
            gate.SELF_SERVICE,
        )
        allowed = f"<script>{LIVEKIT_ACK}</script><form><p>{ALLOWED_PROMPT}</p><input></form>"
        self.assertEqual(gate.form_render_reason(allowed), "")

    def test_existing_qualification_still_applies(self):
        self.assertEqual(build_batch.ashby_form_blockers("fixture", ALLOWED_ID, post=post), [])
        self.assertEqual(build_batch.ashby_form_blockers("livekit", LIVEKIT_ID, post=post), [gate.SELF_SERVICE])
        payload = ashby_schema(ALLOWED_ID, field("Phone Number"))
        self.assertEqual(build_batch.ashby_form_blockers("fixture", ALLOWED_ID, post=lambda _: payload),
                         ["Phone Number"])
        self.assertIsNone(ORIGINAL_FETCH("fixture", ALLOWED_ID, post=lambda _: FORMS[LIVEKIT_ID]))


class HandoffTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.queue = self.home / "agent-queue"
        self.handoffs = self.queue / "handoffs"
        self.handoffs.mkdir(parents=True)
        self.rows = [
            {"company": "LiveKit", "title": "Staff Software Engineer", "location": "US Remote",
             "url": ashby_url("livekit", LIVEKIT_ID), "posted": "2026-11-24"},
            {"company": "Fixture", "title": "Staff Software Engineer", "location": "US Remote",
             "url": ashby_url("fixture", ALLOWED_ID), "posted": "2026-11-24"},
        ]

    def test_discovery_stager_returns_only_allowed_role_for_routing(self):
        self_service = []
        with (
            patch.object(build_batch, "fetch_ashby_form", side_effect=offline_fetch),
            patch.object(apply_guard, "jobs_export", return_value=self.home / "missing.csv"),
            patch.object(apply_guard, "active_exclusions", return_value={}),
        ):
            eligible = apply_stager.eligible(self.rows, self.queue, self.home, dt.date(2026, 11, 25),
                                             self_service=self_service)
        self.assertEqual(eligible, self.rows[1:])
        self.assertEqual([(row["url"], row["disposition"]) for row in self_service],
                         [(self.rows[0]["url"], "self-service")])
        apply_stager.route_to_dots(self.queue, eligible, dt.datetime(2026, 11, 25))
        self.assertNotIn(LIVEKIT_ID, (self.handoffs / "ashby-captcha.tsv").read_text())

    def test_pending_captcha_cannot_override_employer_restriction(self):
        with (self.handoffs / "ashby-captcha.tsv").open("w", newline="") as fh:
            writer = csv.writer(fh, delimiter="\t")
            writer.writerow(["company", "role", "url", "status", "route"])
            for row in self.rows:
                writer.writerow([row["company"], row["title"], row["url"], "pending", "Dots"])

        with (
            patch.object(build_batch, "H", self.handoffs),
            patch.object(build_batch, "excluded", return_value=None),
            patch.object(build_batch, "fetch_ashby_form", side_effect=offline_fetch),
            patch.object(build_batch, "get", return_value={"jobs": [{"id": ALLOWED_ID}]}),
        ):
            roles, skipped = build_batch.dots(argparse.Namespace(max=1, fetch_budget=0),
                                               set(), set(), set(), set())
        self.assertEqual([role["url"] for role in roles], [self.rows[1]["url"]])
        self.assertEqual([(role["url"], role["disposition"]) for role in skipped],
                         [(self.rows[0]["url"], "self-service")])

    def test_failed_rebuild_cannot_reuse_a_stale_batch(self):
        task = self.home / "T-18366-handoff-instinct-apply"
        task.mkdir()
        (task / "batch.json").write_text(json.dumps({"roles": [self.rows[0]]}))
        with (
            patch.object(handoff_runner, "Q", self.queue),
            patch.object(handoff_runner, "read_thread", return_value=[]),
            patch.object(handoff_runner.subprocess, "run",
                         side_effect=subprocess.TimeoutExpired(["build_batch.py"], 300)) as build,
        ):
            self.assertEqual(handoff_runner.run(task, dry_run=True), 0)
        build.assert_called_once()
        self.assertEqual(json.loads((task / "batch.json").read_text())["roles"], [])
        self.assertFalse((task / "instinct-message.txt").exists())

    def test_apply_guard_stops_before_ordinary_preflight(self):
        import policy

        output = StringIO()
        argv = ["apply_guard.py", "LiveKit", "Staff Engineer", "--url", self.rows[0]["url"]]
        with (
            patch("sys.argv", argv),
            patch.object(apply_guard, "active_exclusions", return_value={}),
            patch.object(policy, "check", return_value=SimpleNamespace(allowed=True)),
            patch.object(build_batch, "fetch_ashby_form", side_effect=offline_fetch),
            patch.object(apply_guard, "fetch_posting_page") as fetch,
            redirect_stdout(output),
        ):
            self.assertEqual(apply_guard.main(), 3)
        fetch.assert_not_called()
        self.assertIn(gate.SELF_SERVICE, output.getvalue())

    def test_missing_exact_schema_is_held_without_a_self_service_label(self):
        with patch.object(build_batch, "fetch_ashby_form", return_value=None):
            self.assertEqual(gate.public_form_policy_reason(self.rows[0]["url"]), gate.FORM_UNVERIFIED)


if __name__ == "__main__":
    unittest.main()
