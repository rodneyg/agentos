#!/usr/bin/env python3
"""Tests for tools/refresh_waiting_on_rodney.py."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import refresh_waiting_on_rodney as wor


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class RefreshWaitingOnRodneyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "state").mkdir()
        (self.root / "held").mkdir()
        os.environ["AQ_ROOT"] = str(self.root)

    def tearDown(self):
        self.tmp.cleanup()
        os.environ.pop("AQ_ROOT", None)

    def test_rebuilds_from_tab_and_preserves_manual(self):
        _write(
            self.root / "needs-rodney-tab.tsv",
            "category\texact_ask\tlink\tcost\tdeadline\tsource\n"
            "purchase\tShould Rodney buy a listing?\thttps://example.com\t$29\t\tT-1\n",
        )
        existing = {
            "schema_version": 1,
            "overrides": {
                "gmail:thread-abc": {"stale": False},
            },
            "items": [
                {
                    "id": "gmail:thread-abc",
                    "source": "gmail",
                    "who_what": "Hamed at HiringCafe",
                    "rodney_must_do": "Approve a reply and attach a resume.",
                    "since": "2026-11-24",
                    "agent_can_finish": "yes: draft the reply, do not send until Rodney says yes",
                    "stale": False,
                    "status": "open",
                    "manual": True,
                }
            ],
        }
        _write(self.root / "state" / "waiting_on_rodney.json", json.dumps(existing))

        data = wor.refresh(self.root)
        ids = [i["id"] for i in data["items"]]
        self.assertIn("gmail:thread-abc", ids)
        manual = next(i for i in data["items"] if i["id"] == "gmail:thread-abc")
        self.assertEqual(manual["who_what"], "Hamed at HiringCafe")
        self.assertTrue(manual["manual"])
        tab_items = [i for i in data["items"] if i["source"] == "mini-tab"]
        self.assertEqual(len(tab_items), 1)
        self.assertIn("Should Rodney buy a listing?", tab_items[0]["rodney_must_do"])
        self.assertTrue((self.root / "state" / "waiting_on_rodney.json").is_file())

    def test_override_marks_auto_item_stale_and_dropped_tab_row_disappears(self):
        _write(
            self.root / "needs-rodney-tab.tsv",
            "category\texact_ask\tlink\tcost\tdeadline\tsource\n"
            "legal_signature\tWill you sign the IACET Phase 2 bid cover letter after reviewing the scope?\thttps://iacet.org/rfp\t\tFri Dec 18\tT-1772\n"
            "purchase\tOld purchase that will vanish\thttps://example.com/buy\t\t\tT-GONE\n",
        )
        gone_id_first = wor.refresh(self.root)
        evan = next(i for i in gone_id_first["items"] if "IACET" in i["rodney_must_do"])
        gone = next(i for i in gone_id_first["items"] if "vanish" in i["rodney_must_do"])
        # Mark Evan stale via override, then drop the vanished row from the tab.
        state_path = self.root / "state" / "waiting_on_rodney.json"
        data = json.loads(state_path.read_text())
        data["overrides"][evan["id"]] = {"stale": True, "status": "resolved"}
        state_path.write_text(json.dumps(data))
        _write(
            self.root / "needs-rodney-tab.tsv",
            "category\texact_ask\tlink\tcost\tdeadline\tsource\n"
            "legal_signature\tWill you sign the IACET Phase 2 bid cover letter after reviewing the scope?\thttps://iacet.org/rfp\t\tFri Dec 18\tT-1772\n",
        )
        again = wor.refresh(self.root)
        ids = [i["id"] for i in again["items"]]
        self.assertNotIn(gone["id"], ids)
        evan2 = next(i for i in again["items"] if i["id"] == evan["id"])
        self.assertTrue(evan2["stale"])
        self.assertEqual(evan2["status"], "resolved")

    def test_alert_and_unapproved_held_are_imported_approved_held_is_not(self):
        _write(self.root / "needs-rodney-tab.tsv", "category\texact_ask\tlink\tcost\tdeadline\tsource\n")
        _write(self.root / "ALERT-AGENT-QUESTION.flag", "flag\n")
        _write(
            self.root / "ALERT-AGENT-QUESTION.txt",
            "Uncovered instinct question needs a human or Grok decision: Has insurance been added yet?\n",
        )
        unapproved = self.root / "held" / "T-9-linkedin-reply"
        unapproved.mkdir()
        approved = self.root / "held" / "T-8-already-approved"
        approved.mkdir()
        (approved / "APPROVED").write_text("yes\n")

        data = wor.refresh(self.root)
        sources = {i["source"] for i in data["items"]}
        self.assertIn("mini-alert", sources)
        self.assertNotIn("mini-held", sources)
        held = [i for i in data["items"] if i["source"] == "mini-held"]
        self.assertEqual(len(held), 0)
        alert = next(i for i in data["items"] if i["source"] == "mini-alert")
        self.assertIn("insurance", alert["rodney_must_do"].lower())

    def test_optional_enrollment_tab_row_is_not_imported(self):
        _write(
            self.root / "needs-rodney-tab.tsv",
            "category\texact_ask\tlink\tcost\tdeadline\tsource\n"
            "legal_signature\tReview Alignerr Terms of Service before registration.\thttps://www.alignerr.com/legal\t\t\tT-688\n"
            "purchase\tShould Rodney buy a listing?\thttps://example.com\t$29\t\tT-1\n",
        )
        data = wor.refresh(self.root)
        asks = " ".join(i.get("rodney_must_do") or "" for i in data["items"])
        self.assertIn("buy a listing", asks)
        self.assertNotIn("Alignerr", asks)

    def test_priority_rank_and_days_waiting(self):
        _write(
            self.root / "needs-rodney-tab.tsv",
            "category\texact_ask\tlink\tcost\tdeadline\tsource\n"
            "purchase\tShould Rodney buy a listing?\thttps://example.com\t$29\t\tT-1\n"
            "legal_signature\tSign the IACET letter\thttps://example.com/iacet\t\tDecember 21\tT-9\n",
        )
        _write(
            self.root / "needs-rodney.tsv",
            "asked_at_et\ttask\tagent\tquestion\tcontext\tstatus\n"
            "2026-11-20 07:05:00 EST\tT-1\tCodex\tShould Rodney buy a listing?\t\topen\n"
            "2026-11-25 16:43 ET\tT-9\tCodex\tSign the IACET letter\t\topen\n",
        )
        existing = {
            "schema_version": 1,
            "overrides": {},
            "items": [
                {
                    "id": "gmail:benefits",
                    "source": "gmail",
                    "who_what": "Benefits premium correction",
                    "rodney_must_do": "Confirm today's corrected benefits debit posted.",
                    "since": "2026-11-25",
                    "agent_can_finish": "no",
                    "stale": False,
                    "status": "open",
                    "manual": True,
                    "cost_rank": "high",
                }
            ],
        }
        _write(self.root / "state" / "waiting_on_rodney.json", json.dumps(existing))
        data = wor.refresh(self.root)
        benefits = next(i for i in data["items"] if i["id"] == "gmail:benefits")
        self.assertEqual(benefits["priority_rank"], 1)
        self.assertEqual(benefits["days_waiting"], wor.days_waiting("2026-11-25"))
        purchase = next(i for i in data["items"] if i["source"] == "mini-tab" and "buy a listing" in i["rodney_must_do"])
        self.assertEqual(purchase["priority_rank"], 4)
        self.assertGreaterEqual(purchase["days_waiting"], 5)
        # Sorted: priority 1 first
        self.assertEqual(data["items"][0]["id"], "gmail:benefits")


class EscalationGateT1761uTests(unittest.TestCase):
    """t1761u: 4-way audit class, 5-field gate, and the 5 tracked metrics."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "state").mkdir()
        (self.root / "held").mkdir()
        os.environ["AQ_ROOT"] = str(self.root)
        _write(self.root / "needs-rodney-tab.tsv", "category\texact_ask\tlink\tcost\tdeadline\tsource\n")

    def tearDown(self):
        self.tmp.cleanup()
        os.environ.pop("AQ_ROOT", None)

    def _full_fields(self):
        return {
            "audit_class": "human_only",
            "human_only_basis": "legal_signature",
            "only_rodney_action": "Sign the NDA.",
            "why_no_agent": "Legally binding signature in his name.",
            "alternatives_checked": ["records searched", "no standing approval"],
            "one_step_link": "https://example.com/nda",
            "independent_work_continues": "Yes: application prep continues.",
            "gate_steps": {s: "done" for s in wor.GATE_STEPS},
        }

    def _seed(self, items, overrides=None):
        _write(self.root / "state" / "waiting_on_rodney.json", json.dumps({
            "schema_version": 1, "overrides": overrides or {}, "items": items,
        }))

    def test_execute_now_returns_to_execution_and_counts_false_escalation(self):
        self._seed([{
            "id": "gmail:x", "source": "gmail", "manual": True, "status": "open",
            "who_what": "Greenhouse email code", "rodney_must_do": "Enter code",
            "since": "2026-11-25 21:34 ET",
        }], overrides={"gmail:x": {
            "audit_class": "recover_delegate", "owner": "Codex apply lane",
            "audited_at_et": "2026-11-30 18:00 ET",
        }})
        data = wor.refresh(self.root)
        item = next(i for i in data["items"] if i["id"] == "gmail:x")
        self.assertEqual(item["status"], "returned_to_execution")
        self.assertEqual(item["audit_label"], "Agent can recover or delegate")
        m = data["metrics"]
        self.assertEqual(m["false_escalations_agents_could_handle"], 1)
        self.assertEqual(m["tasks_completed_without_rodney"], 0)
        # The worker finishes: override flips to resolved with an outcome.
        state = json.loads((self.root / "state" / "waiting_on_rodney.json").read_text())
        state["overrides"]["gmail:x"].update({"status": "resolved", "resolved_by": "agent",
                                              "outcome": "code read from Gmail; application resubmitted"})
        (self.root / "state" / "waiting_on_rodney.json").write_text(json.dumps(state))
        m = wor.refresh(self.root)["metrics"]
        self.assertEqual(m["tasks_completed_without_rodney"], 1)
        self.assertEqual(m["outcomes_advanced_autonomously"], 1)
        self.assertEqual(m["false_escalations_agents_could_handle"], 1)
        self.assertGreater(m["hours_lost_waiting_unnecessarily"], 100)
        self.assertEqual(m["genuine_human_only_escalations"], 0)

    def test_human_only_without_fields_is_held_back(self):
        self._seed([{
            "id": "cos:1", "source": "cos", "manual": True, "status": "open",
            "who_what": "NDA", "rodney_must_do": "Sign", "since": "2026-11-29",
            "audit_class": "human_only", "human_only_basis": "legal_signature",
        }])
        data = wor.refresh(self.root)
        item = next(i for i in data["items"] if i["id"] == "cos:1")
        self.assertEqual(item["status"], "needs_gate_fields")
        self.assertIn("only_rodney_action", item["gate_missing"])
        self.assertEqual(data["metrics"]["needs_gate_fields"], 1)
        self.assertEqual(data["metrics"]["genuine_human_only_escalations"], 0)

    def test_unaudited_tab_ask_is_not_shown(self):
        _write(self.root / "needs-rodney-tab.tsv",
               "category\texact_ask\tlink\tcost\tdeadline\tsource\n"
               "purchase\tShould Rodney buy a listing?\thttps://example.com\t$29\t\tT-1\n")
        data = wor.refresh(self.root)
        tab = next(i for i in data["items"] if i["source"] == "mini-tab")
        self.assertEqual(tab["status"], "needs_gate_fields")
        self.assertIn("human_only_basis", tab["gate_missing"])

    def test_complete_human_only_stays_open_and_counts(self):
        item = {"id": "cos:2", "source": "cos", "manual": True, "status": "open",
                "who_what": "NDA", "rodney_must_do": "Sign", "since": "2026-11-29"}
        item.update(self._full_fields())
        self._seed([item])
        data = wor.refresh(self.root)
        got = next(i for i in data["items"] if i["id"] == "cos:2")
        self.assertEqual(got["status"], "open")
        self.assertTrue(got["escalation_valid"])
        self.assertEqual(data["metrics"]["genuine_human_only_escalations"], 1)

    def test_bad_link_and_bad_basis_fail_gate(self):
        item = {"id": "cos:3", "source": "cos", "manual": True, "status": "open",
                "who_what": "x", "rodney_must_do": "y", "since": "2026-11-29"}
        item.update(self._full_fields())
        item["one_step_link"] = "~/agent-queue/local.md"
        item["human_only_basis"] = "draft_review"
        self._seed([item])
        got = next(i for i in wor.refresh(self.root)["items"] if i["id"] == "cos:3")
        self.assertEqual(got["status"], "needs_gate_fields")
        self.assertIn("one_step_link:https-or-one-step", got["gate_missing"])
        self.assertIn("human_only_basis", got["gate_missing"])

    def test_external_wait_and_ledger_persist_across_refresh(self):
        self._seed([{
            "id": "gmail:ext", "source": "gmail", "manual": True, "status": "open",
            "who_what": "Company-09 deadline reply", "rodney_must_do": "wait", "since": "2026-11-25",
        }], overrides={"gmail:ext": {"audit_class": "external_wait", "owner": "Job Search"}})
        first = wor.refresh(self.root)
        self.assertEqual(next(i for i in first["items"] if i["id"] == "gmail:ext")["status"], "external_wait")
        # Item leaves the list; ledger and metrics survive.
        state = json.loads((self.root / "state" / "waiting_on_rodney.json").read_text())
        state["items"] = []
        (self.root / "state" / "waiting_on_rodney.json").write_text(json.dumps(state))
        again = wor.refresh(self.root)
        self.assertIn("gmail:ext", again["escalation_ledger"])
        self.assertIn(again["generated_at_et"][:10], again["metrics_daily"])

    def test_resolved_by_rodney_not_counted_as_autonomous(self):
        self._seed([{
            "id": "gmail:dan", "source": "gmail", "manual": True, "status": "resolved",
            "who_what": "Dan trial", "rodney_must_do": "reply", "since": "2026-11-30",
            "audit_class": "execute_now", "resolved_by": "rodney", "outcome": "Rodney replied",
        }])
        m = wor.refresh(self.root)["metrics"]
        self.assertEqual(m["tasks_completed_without_rodney"], 0)
        self.assertEqual(m["outcomes_advanced_autonomously"], 0)


if __name__ == "__main__":
    unittest.main()
