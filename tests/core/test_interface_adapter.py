import json
import tempfile
import unittest
from pathlib import Path

from core.approvals import ApprovalLedger
from interfaces.adapter import (ManifestError, SharedApprovalQueue, adapt,
                                intent, load_manifest, validate_manifest)

ROOT = Path(__file__).resolve().parents[2]


class InterfaceAdapterTests(unittest.TestCase):
    def setUp(self):
        self.playbook = [
            intent("request_approval", code="A1", summary="Review draft", item_id="O-test",
                   content_hash="hash-placeholder"),
            intent("send_email", to="buyer@example.test", subject="Draft", body="Hello"),
            intent("post_brief", title="Daily brief", body="Two updates"),
            intent("check_mini_health"),
        ]

    def test_same_playbook_adapts_through_all_manifests(self):
        for name in ("grokbot", "muse", "instinct", "dots"):
            with self.subTest(name=name):
                manifest = load_manifest(ROOT / "interfaces" / f"{name}.json")
                rendered = adapt(self.playbook, manifest)
                self.assertEqual([x["intent"] for x in rendered], [x["name"] for x in self.playbook])
                self.assertEqual([x["route"] for x in rendered],
                                 [manifest["tool_routes"][x["name"]] for x in self.playbook])
                approval = rendered[0]["rendering"]
                self.assertEqual(approval["type"], "card" if manifest["approval_mode"] == "ui_card" else "text")
                self.assertIn("A1", json.dumps(approval))
                if approval["type"] == "card":
                    self.assertLessEqual(len(approval["title"]), manifest["max_chars"])
                if approval["type"] == "text":
                    self.assertLessEqual(len(approval["text"]), manifest["max_chars"])

    def test_queue_round_trip_approval_and_skip(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ApprovalLedger(Path(td) / "state")
            record = ledger.stage("ticket", {"channel": "email", "to": "a@b.test", "subject": "s", "body": "b"})
            queue = SharedApprovalQueue(Path(td) / "approvals.json", ledger)
            code = queue.add(record["id"], record["hash"], "send note")
            result = queue.resolve(f"yes, oK {code} please")
            self.assertEqual(result["status"], "approved")
            ledger.check(record["id"], result["approval_id"])
            with self.assertRaises(ValueError):
                queue.resolve(f"OK {code}")

            skipped = ledger.stage("ticket", {"channel": "email", "to": "c@d.test", "subject": "s", "body": "b"})
            skip_code = queue.add(skipped["id"], skipped["hash"], "another note")
            self.assertEqual(queue.resolve(f"skip {skip_code}")["status"], "skipped")
            self.assertEqual(ledger.status(skipped["id"]), "rejected")

    def test_unknown_ambiguous_and_malformed_inputs_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ApprovalLedger(Path(td) / "state")
            queue = SharedApprovalQueue(Path(td) / "approvals.json", ledger)
            for text in ("OK A999", "OK A1 and SKIP A2"):
                with self.assertRaises(ValueError):
                    queue.resolve(text)
        good = load_manifest(ROOT / "interfaces" / "grokbot.json")
        for bad in ({**good, "approval_mode": "magic"}, {**good, "max_chars": True},
                    {**good, "tool_routes": {"send_email": "native"}}, {**good, "extra": 1}):
            with self.subTest(bad=bad), self.assertRaises(ManifestError):
                validate_manifest(bad)


if __name__ == "__main__":
    unittest.main()
