"""Concurrent sends must consume one approval at most once."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from core.approvals import ApprovalError, ApprovalLedger


class SlowPack:
    def __init__(self):
        self.calls = 0
        self.guard = threading.Lock()

    def check_outbound(self, item):
        return []

    def send(self, item, approval):
        with self.guard:
            self.calls += 1
        time.sleep(0.05)
        return {"message_id": "offline-test-message"}


class ConcurrentApprovalSendTests(unittest.TestCase):
    def test_same_approval_id_sends_once_under_concurrent_calls(self):
        with tempfile.TemporaryDirectory() as temp:
            ledger = ApprovalLedger(Path(temp))
            item = {"channel": "email", "to": "buyer@example.test", "subject": "Hello", "body": "Draft"}
            staged = ledger.stage("T-test", item)
            approval_id = ledger.approve(staged["id"], "reviewer")
            pack = SlowPack()

            def attempt_send():
                try:
                    return ledger.send(staged["id"], approval_id, pack)
                except ApprovalError:
                    return None

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: attempt_send(), range(2)))

            self.assertEqual(sum(result is not None for result in results), 1)
            self.assertEqual(pack.calls, 1)
            sent = [event for event in ledger._events(staged["id"]) if event["event"] == "sent"]
            self.assertEqual(len(sent), 1)


if __name__ == "__main__":
    unittest.main()
