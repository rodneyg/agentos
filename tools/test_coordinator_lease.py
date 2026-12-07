#!/usr/bin/env python3
"""Regression for coordinator holder/epoch and allocated Board ID staging enforcement."""
import json
import tempfile
from pathlib import Path
import stage_lint

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / 'state' / 'coordinator-lease').mkdir(parents=True)
    (root / 'state' / 'coordinator-lease' / 'cos.json').write_text(json.dumps({
        'holder': 'codex', 'epoch': 9, 'expires_at': '2999-01-01T00:00:00+00:00'}))
    ticket = root / 'T-123-coordinator-test'
    ticket.mkdir()
    (ticket / 'COORDINATOR').write_text('codex@8')
    (ticket / 'WORKSTREAM').write_text('cos')
    (ticket / 'TASK.md').write_text('Board row: T-123\n')
    (ticket / 'APPROVED').write_text('Approved by: A\nApproved at: 2026-11-27 20:00\nBoard row: T-123\n')
    (ticket / 'LANE').write_text('headless\n')
    (ticket / 'VALUE').write_text('D\n')
    (ticket / 'VERIFY.sh').write_text('#!/bin/sh\nexit 0\n')
    (ticket / 'VERIFY.sh').chmod(0o755)
    assert stage_lint.coordinator_lease_issue(ticket, root) == 'stale or expired coordinator lease'
    (ticket / 'COORDINATOR').write_text('codex@9')
    assert stage_lint.coordinator_lease_issue(ticket, root) is None
    (ticket / 'TASK.md').write_text('Board row: T-22000\n')
    (ticket / 'APPROVED').write_text('Approved by: A\nApproved at: 2026-11-27 20:00\nBoard row: T-22000\n')
    (ticket / 'BOARD_ID').write_text('T-22000\n')
    (root / 'dispatch').mkdir(exist_ok=True)
    (root / 'dispatch' / 'board-id-ledger.jsonl').write_text(
        json.dumps({'kind': 'id', 'agent': 'test', 'ids': ['T-22000']}) + '\n')
    assert not any('Board row' in issue for issue in stage_lint.lint(ticket, root))
print('PASS coordinator lease staging gate')
