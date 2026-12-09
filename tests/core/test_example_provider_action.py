import unittest
from types import SimpleNamespace

from _base import CoreCase


class ExampleProviderActionTests(CoreCase):
    def test_action_returns_provider_message_id(self):
        self.pack.data["provider_send"] = lambda item, approval: {"message_id": "provider-456"}
        proof = self.pack.send({"to": "person@example.com"}, {"approval_id": "A-1"})
        self.assertEqual(proof, {"type": "provider_message", "message_id": "provider-456"})

    def test_action_rejects_missing_provider_id(self):
        for response in ({}, {"message_id": " "}, None):
            with self.subTest(response=response):
                self.pack.data["provider_send"] = lambda item, approval, value=response: value
                with self.assertRaisesRegex(RuntimeError, "message_id"):
                    self.pack.send({}, {})

    def test_example_pack_does_not_fake_a_send_or_file_proof(self):
        with self.assertRaisesRegex(RuntimeError, "nothing was sent"):
            self.pack.send({}, {})


if __name__ == "__main__":
    unittest.main()
