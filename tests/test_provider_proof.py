import tempfile
import unittest
from pathlib import Path

from core.approvals import ApprovalError, ApprovalLedger
from core.pack import load_pack


ROOT = Path(__file__).resolve().parents[1]


class ProviderProofTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / ".agentos"
        self.ledger = ApprovalLedger(self.state)
        self.pack = load_pack(ROOT / "packs" / "example")

    def test_example_action_returns_provider_receipt_without_file(self):
        proof = self.pack.send(
            {"to": "me@example.com", "subject": "Digest", "body": "Hello"},
            {"approval_id": "A-test", "item_id": "O-test", "state_dir": str(self.state)},
        )

        self.assertEqual(proof, {
            "type": "provider_message",
            "provider": "example-offline",
            "message_id": "example-O-test",
        })
        self.assertFalse((self.state / "outbox").exists())

    def test_file_proof_is_rejected_and_not_recorded(self):
        with self.assertRaisesRegex(ApprovalError, "provider_message"):
            self.ledger.record_sent("O-test", "A-test", {"type": "file", "path": "message.eml"})
        self.assertEqual(self.ledger._events("O-test"), [])

    def test_provider_and_message_id_are_required(self):
        for proof in (
            {"type": "file", "provider": "example", "message_id": "id"},
            {"provider": "example", "message_id": "id"},
            {"provider": "example", "message_id": "  "},
            {"provider": "  ", "message_id": "id"},
            None,
        ):
            with self.subTest(proof=proof):
                with self.assertRaises(ApprovalError):
                    self.ledger.record_sent("O-test", "A-test", proof)
        self.assertEqual(self.ledger._events("O-test"), [])

    def test_valid_provider_receipt_is_persisted(self):
        proof = {"type": "provider_message", "provider": "demo", "message_id": "m-123"}
        self.ledger.record_sent("O-test", "A-test", proof)
        row = self.ledger._events("O-test")[0]
        self.assertEqual(row["proof"], proof)
        self.assertEqual(row["event"], "sent")


if __name__ == "__main__":
    unittest.main()
