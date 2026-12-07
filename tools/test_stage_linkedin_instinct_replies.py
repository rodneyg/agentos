"""Tests for stage_linkedin_instinct_replies.py.

Covers the Nov 20, 2026 9:15 PM ET lesson: unanswered LinkedIn messages
must stage an Instinct reply-and-book task, deduped by conversation.
"""

from __future__ import annotations

import csv
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import discover as d  # noqa: E402
import stage_linkedin_instinct_replies as s  # noqa: E402


SEEN_HEADER = "first_seen_et\ttask\tsource\tperson\tcompany\trole\tdate\tlink\taction\n"


def write_seen(queue: Path, rows: list[list[str]]) -> None:
    path = queue / "opportunities-seen.tsv"
    with path.open("w", encoding="utf-8") as fh:
        fh.write(SEEN_HEADER)
        for row in rows:
            fh.write("\t".join(row) + "\n")


def li_row(person, company, action, link=None, date="2026-11-19", first_seen="2026-11-20 12:00 ET"):
    link = link or f"https://www.linkedin.com/messaging/thread/{person.replace(' ', '-').lower()}/?trk=x"
    return [
        first_seen,
        "OS-test",
        "LinkedIn Messaging",
        person,
        company,
        "Staff Engineer",
        date,
        link,
        action,
    ]


class StageLinkedInInstinctTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="li-instinct-")
        self.queue = Path(self.tmp.name) / "agent-queue"
        self.queue.mkdir()
        (self.queue / "held").mkdir()
        (self.queue / "ready").mkdir()
        (self.queue / "handoffs" / "backlog").mkdir(parents=True)
        (self.queue / "tools").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_conversation_key_canonicalizes_thread_url(self):
        row = {
            "source": "LinkedIn Messaging",
            "link": "https://www.linkedin.com/messaging/thread/abc123/?trk=foo",
            "person": "Person-60",
            "company": "ExampleCo",
        }
        key = s.conversation_key(row)
        self.assertEqual(key, "linkedin:https://www.linkedin.com/messaging/thread/abc123")
        same = dict(row)
        same["link"] = "https://www.linkedin.com/messaging/thread/abc123/"
        self.assertEqual(s.conversation_key(same), key)

    def test_unanswered_linkedin_stages_one_instinct_task(self):
        write_seen(self.queue, [li_row("Person-60", "ExampleCo", "needs-rodney")])
        report = s.stage_instinct_replies(self.queue)
        self.assertEqual(len(report["staged"]), 1)
        item = report["staged"][0]
        self.assertTrue(item["task_id"].startswith("T-"))
        dest = Path(item["path"])
        self.assertTrue(dest.is_dir())
        self.assertIn("instinct-handoff", (dest / "LANE").read_text())
        self.assertIn("agent-handoff.md", (dest / "PLAYBOOK").read_text())
        task = (dest / "TASK.md").read_text()
        self.assertIn("Person-60", task)
        self.assertIn("ExampleCo", task)
        self.assertIn("linkedin:https://www.linkedin.com/messaging/thread/person-60", task)
        msg = (dest / "message.txt").read_text()
        self.assertIn("Person-60", msg)
        self.assertNotIn("/Users/", msg)
        self.assertNotIn("agent-queue/", msg)
        # Dedup index written
        staged = s.load_tsv(self.queue / s.STAGED_TSV)
        self.assertEqual(len(staged), 1)
        self.assertEqual(staged[0]["task_id"], item["task_id"])

    def test_open_rodney_review_blocks_only_the_matching_thread(self):
        held_link = "https://www.linkedin.com/messaging/thread/review-first/"
        write_seen(self.queue, [
            li_row("Warm Contact", "", "needs-rodney", link=held_link),
            li_row("Other Recruiter", "ExampleCo", "needs-rodney"),
        ])
        (self.queue / "needs-rodney.tsv").write_text(
            "asked_at_et\ttask\tagent\tquestion\tcontext\tstatus\n"
            f"2026-11-25\tOS-test\tCodex\tHold for review\t({held_link})\topen\n"
        )
        report = s.stage_instinct_replies(self.queue, dry_run=True)
        self.assertEqual([row["person"] for row in report["staged"]], ["Other Recruiter"])
        self.assertIn("open Rodney review", report["skipped"][0])

    def test_dedupes_by_conversation_not_a_second_task(self):
        link = "https://www.linkedin.com/messaging/thread/same-thread/"
        write_seen(
            self.queue,
            [
                li_row("Person-60", "ExampleCo", "needs-rodney", link=link),
                li_row("Person-60", "ExampleCo", "unanswered", link=link + "?trk=later"),
            ],
        )
        first = s.stage_instinct_replies(self.queue)
        self.assertEqual(len(first["staged"]), 1)
        second = s.stage_instinct_replies(self.queue)
        self.assertEqual(len(second["staged"]), 0)
        self.assertTrue(any("already staged" in x for x in second["skipped"]))
        held = list((self.queue / "held").iterdir())
        self.assertEqual(len([p for p in held if p.is_dir()]), 1)

    def test_excludes_active_interview_and_nogo_contacts(self):
        write_seen(
            self.queue,
            [
                li_row("Karin Schafer", "Company-01", "needs-rodney"),
                li_row("Person-63", "Company-04", "unanswered"),
                li_row("Person-01", "", "needs-rodney"),
                li_row("Person-02", "SomeCo", "open"),
                li_row("Sam Lee", "Company-08 Health", "needs-rodney"),
                li_row("Good Recruiter", "Acme", "needs-rodney"),
            ],
        )
        report = s.stage_instinct_replies(self.queue)
        self.assertEqual(len(report["staged"]), 1)
        self.assertEqual(report["staged"][0]["person"], "Good Recruiter")
        reasons = " ".join(item["reason"] for item in report["flagged"])
        self.assertIn("company-01", reasons.lower())
        self.assertIn("company-04", reasons.lower())
        self.assertIn("Person-01", " ".join(item["person"] for item in report["flagged"]))
        self.assertIn("Person-02", " ".join(item["person"] for item in report["flagged"]))
        self.assertIn("company-08", reasons.lower())

    def test_already_sent_or_no_action_is_not_restaged(self):
        write_seen(
            self.queue,
            [
                li_row("Person-06", "Company-06", "needs-rodney", date="2026-11-16"),
                li_row("Person-06", "Company-06", "sent", date="2026-11-19"),
                li_row("Person-44", "Company-10", "no-action"),
            ],
        )
        report = s.stage_instinct_replies(self.queue)
        self.assertEqual(len(report["staged"]), 0)
        self.assertEqual(report["handled"], 3)  # two Person-06 rows + ethan, Person-06 needs-rodney is handled via later sent

    def test_dry_run_does_not_write_folders(self):
        write_seen(self.queue, [li_row("Person-60", "ExampleCo", "needs-rodney")])
        report = s.stage_instinct_replies(self.queue, dry_run=True)
        self.assertEqual(len(report["staged"]), 1)
        self.assertFalse(Path(report["staged"][0]["path"]).exists())
        self.assertFalse((self.queue / s.STAGED_TSV).exists())

    def test_fetch_replies_does_not_emit_draft_only_for_unanswered_linkedin(self):
        # This is the system failure: reply-watch / discover staged a draft
        # that said "Do not send" instead of an Instinct reply-and-book task.
        write_seen(
            self.queue,
            [
                li_row("Person-60", "ExampleCo", "needs-rodney"),
                li_row("Karin Schafer", "Company-01", "needs-rodney"),
                [
                    "2026-11-20 12:00 ET",
                    "T-1",
                    "Gmail",
                    "Pat Recruiter",
                    "OtherCo",
                    "Eng",
                    "2026-11-19",
                    "https://mail.google.com/mail/u/0/#inbox/abc",
                    "needs-rodney",
                ],
            ],
        )
        sigs, note = d.fetch_replies(self.queue)
        titles = [sig.title for sig in sigs]
        bodies = " ".join(sig.outcome + " " + sig.body_extra for sig in sigs)
        self.assertFalse(any("Person-60" in t for t in titles), titles)
        self.assertFalse(any("Karin" in t or "Company-01" in t for t in titles), titles)
        self.assertTrue(any("Pat Recruiter" in t or "OtherCo" in t for t in titles), titles)
        self.assertIn("Do not send", bodies)
        self.assertIn("replies:", note)

    def test_existing_held_task_is_deduped(self):
        link = "https://www.linkedin.com/messaging/thread/already-held/"
        write_seen(self.queue, [li_row("Person-60", "ExampleCo", "unanswered", link=link)])
        held = self.queue / "held" / "T-100-linkedin-reply-and-book-alex-instinct"
        held.mkdir()
        (held / "LANE").write_text("instinct-handoff\n")
        (held / "CONVERSATION_KEY").write_text(s.conversation_key({"link": link}) + "\n")
        report = s.stage_instinct_replies(self.queue)
        self.assertEqual(len(report["staged"]), 0)
        self.assertTrue(any("existing task T-100" in x for x in report["skipped"]))

    def _done_handoff(self, task_id: str, link: str, status: str = "covered-by-inbox-sweep") -> None:
        key = s.conversation_key({"link": link})
        held = self.queue / "held" / f"{task_id}-linkedin-reply-and-book-person-32-instinct"
        held.mkdir()
        (held / "LANE").write_text("instinct-handoff\n")
        (held / "CONVERSATION_KEY").write_text(key + "\n")
        (held / "TASK.md").write_text(f"{task_id} {link}\n")
        (held / "SENT.txt").write_text(
            f"SENT to Instinct at 2026-11-20 21:21:55 ET\nInstinct DONE received by 2026-11-20 21:42:47 ET\n"
        )
        (held / "REPLY.md").write_text(f"DONE {task_id} initial sweep.\n")
        with (self.queue / s.STAGED_TSV).open("w", encoding="utf-8") as fh:
            fh.write(s.STAGED_HEADER)
            fh.write(
                "2026-11-20 21:24:35 ET\t"
                f"{task_id}\t{key}\tPerson-32\tCompany-12\tLinkedIn Messaging\t{link}\t{status}\n"
            )

    def test_new_unanswered_reply_after_done_handoff_is_staged(self):
        """New inbound after T-9116 was marked done must create a new handoff.

        t1919u: the fixture used Company-12, which became an active-interview company (policy.py holds it for Rodney),
        so the policy hold correctly blocked staging and the test failed. The behaviour under test is generic
        re-staging, so the fixture now uses a neutral company; the Company-12 hold is asserted separately below."""
        link = "https://www.linkedin.com/messaging/thread/2-OWYxNTEzY2EtNGZjOC00ZjZiLWI0NGEtZWMzZWIwN2NhZDY2XzEwMA==/"
        self._done_handoff("T-9116", link)
        write_seen(
            self.queue,
            [
                li_row(
                    "Person-32",
                    "Acme Robotics",
                    "sent",
                    link=link,
                    date="2026-11-20",
                    first_seen="2026-11-20 21:44 ET",
                ),
                li_row(
                    "Person-32",
                    "Acme Robotics",
                    "unanswered",
                    link=link,
                    date="2026-11-20",
                    first_seen="2026-11-21 08:51:58 ET",
                ),
            ],
        )
        report = s.stage_instinct_replies(self.queue)
        self.assertEqual(len(report["staged"]), 1, report)
        self.assertNotEqual(report["staged"][0]["task_id"], "T-9116")
        self.assertIn("Person-32", report["staged"][0]["person"])
        # Open in-progress task must still dedupe.
        second = s.stage_instinct_replies(self.queue)
        self.assertEqual(len(second["staged"]), 0, second)
        self.assertTrue(any("already staged" in x for x in second["skipped"]))

    def test_active_interview_company_is_held_not_staged(self):
        """t1919u: Company-12 (active interview) must be flagged for Rodney, never handed to Instinct."""
        link = "https://www.linkedin.com/messaging/thread/2-company-12-hold/"
        write_seen(self.queue, [li_row("Person-32", "Company-12", "unanswered", link=link, date="2026-11-20",
                                       first_seen="2026-11-21 08:51:58 ET")])
        report = s.stage_instinct_replies(self.queue)
        self.assertEqual(len(report["staged"]), 0, report)
        self.assertTrue(any("Company-12" in (f.get("company") or "") for f in report["flagged"]), report)

    def test_new_recorded_reply_after_sent_and_done_handoff_is_staged(self):
        """Sweeps often log a later follow-up as action=recorded, not unanswered."""
        link = "https://www.linkedin.com/messaging/thread/2-recorded-followup/"
        self._done_handoff("T-9116", link, status="covered-by-inbox-sweep")
        write_seen(
            self.queue,
            [
                li_row(
                    "Person-32",
                    "Company-12",
                    "sent",
                    link=link,
                    date="2026-11-20",
                    first_seen="2026-11-20 21:44 ET",
                ),
                li_row(
                    "Person-32",
                    "Fireworks AI (via Company-12)",
                    "recorded",
                    link=link,
                    date="2026-11-20",
                    first_seen="2026-11-21 08:51:58 ET",
                ),
            ],
        )
        report = s.stage_instinct_replies(self.queue)
        self.assertEqual(len(report["staged"]), 1, report)
        self.assertEqual(report["staged"][0]["person"], "Person-32")

    def test_done_handoff_without_new_reply_is_not_restaged(self):
        link = "https://www.linkedin.com/messaging/thread/no-new-reply/"
        self._done_handoff("T-9116", link)
        write_seen(
            self.queue,
            [
                li_row(
                    "Person-06",
                    "Company-06",
                    "sent",
                    link=link,
                    date="2026-11-20",
                    first_seen="2026-11-20 21:44 ET",
                )
            ],
        )
        report = s.stage_instinct_replies(self.queue)
        self.assertEqual(len(report["staged"]), 0, report)


if __name__ == "__main__":
    unittest.main(verbosity=2)
