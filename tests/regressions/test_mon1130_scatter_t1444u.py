#!/usr/bin/env python3
"""mon1130_top10_send honors Monday scatter times instead of bursting at 9:00 AM (t1444u).

The existing sender must:
  - send ALLOW_TASKS rows at each row's send_at (6:01-7:29 AM ET)
  - keep 6:52 clear for Person-03
  - never lift a hold (no send_queue due / release_holds)
  - leave T-20206 held unless a later ticket explicitly authorizes sending
  - t1459u: send nothing without a per-item authorization (fit, permission, dedupe, copy);
    a missing authorization file fails closed
  - not send Monday morning rows after 7:29 AM ET
  - send nothing before Mon Nov 30 6:00 AM ET

This test never sends mail and uses a temporary queue fixture only.
"""
from __future__ import annotations

import csv
import importlib
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TOOLS = Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue")) / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

ET = ZoneInfo("America/Detroit")
QUEUE_FIELDS = ["send_at_et", "task", "to", "subject", "gmail_draft_id", "status"]
HOLD_FIELDS = QUEUE_FIELDS + ["hold_reason", "release_at_et", "resume_condition"]

AUTO = "auto-release when outreach_gate allows at release_at_et"
BLACKOUT = "Thanksgiving blackout; release Mon Nov 30 9:00 AM ET (MON-1130-TOP10, copy gate pass)"


def _write(path: Path, fields: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, delimiter="\t", lineterminator="\n", extrasaction="ignore")
        w.writeheader()
        for row in rows:
            w.writerow({k: row.get(k, "") for k in fields})


def _row(send_at: str, task: str, to: str, subject: str, status: str = "held-draft", **extra) -> dict:
    d = {
        "send_at_et": send_at,
        "task": task,
        "to": to,
        "subject": subject,
        "gmail_draft_id": "",
        "status": status,
        "hold_reason": extra.get("hold_reason", BLACKOUT),
        "release_at_et": extra.get("release_at_et", send_at),
        "resume_condition": extra.get("resume_condition", AUTO),
    }
    return d


AUTH_FIELDS = ["task", "to", "subject", "authorized_by", "validated_at_et", "checks", "note"]
# Rows validated and authorized in the fixture (the 06:05 Ben note, Frank, Aidan, Aluseg; the
# 06:52 Person-03 row is authorized too so the test proves the reserved minute still blocks it).
AUTHORIZED = {"contact-3469df1a@example.com", "contact-84d21bc5@example.com", "contact-cba376f9@example.com",
              "contact-40367373@example.com", "contact-8bde37e1@example.com", "late@example.com"}


def _auth(row: dict, checks: str = "fit,permission,dedupe,copy") -> dict:
    return {"task": row["task"], "to": row["to"], "subject": row["subject"],
            "authorized_by": "t1459u test", "validated_at_et": "2026-11-26 16:30", "checks": checks, "note": ""}


def _fixture_rows() -> list[dict]:
    return [
        _row("2026-11-30 06:05", "MON-1130-TOP10", "contact-3469df1a@example.com", "Website RFP - Ben"),
        _row("2026-11-30 06:12", "MON-1130-TOP10", "contact-84d21bc5@example.com", "Project Constellation RFP interest - Frank"),
        _row("2026-11-30 06:28", "T-1393U-BUYERS", "contact-cba376f9@example.com", "Founding builder - Aidan",
             hold_reason="deferred until 2026-11-30 09:00 America/New_York"),
        _row("2026-11-30 07:03", "T-20206", "contact-05e8d6f3@example.com", "Austin 311 CRM migration - Michelle",
             hold_reason="thanksgiving-blackout"),
        _row("2026-11-30 06:47", "T-18341", "contact-ed36c8ca@example.com", "Creative habit swap - Kristin",
             hold_reason="T-18341 drafts only, no send authorized by this ticket; thanksgiving-blackout",
             resume_condition="manual-release: drafts only, no send authorized by this ticket"),
        _row("2026-11-30 06:50", "MON-1130-DOCOMOMO-PROPOSAL", "contact-3469df1a@example.com", "Website RFP proposal - Ben",
             hold_reason="same-person second email; wait for reply to 06:05 Website RFP - Ben before sending the proposal",
             resume_condition="manual-release: wait for reply"),
        _row("2026-11-30 06:52", "MON-1130-TOP10", "contact-8bde37e1@example.com", "Person-03 reserved slot - Person-03"),
        _row("2026-11-30 06:32", "T-1393U-BUYERS", "contact-2ae19cef@example.com,contact-a12c613b@example.com",
             "AI Navigator RFP - Kevin", status="superseded",
             hold_reason="superseded by MON-1130-TOP10"),
        _row("2026-11-30 09:00", "MON-1130-TOP10", "late@example.com", "Too late - Late"),
        _row("2026-12-02 06:47", "MON-1130-ALUSEG-NUDGE", "contact-40367373@example.com", "Re: Landlord phone app - Aluseg",
             hold_reason="Wait for Paulo reply; auto-release Wed Dec 2 6:47 AM ET only if still no reply"),
    ]


class Mon1130Scatter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.queue_path = root / "send-queue.tsv"
        self.holds_path = root / "send-queue-holds.tsv"
        rows = _fixture_rows()
        _write(self.queue_path, QUEUE_FIELDS, rows)
        _write(self.holds_path, HOLD_FIELDS, rows)
        # t1459u: every sendable row needs a validated per-item authorization.
        self.auth_path = root / "send-authorizations.tsv"
        _write(self.auth_path, AUTH_FIELDS, [_auth(r) for r in rows if r["to"] in AUTHORIZED])
        self._orig = {k: os.environ.get(k) for k in (
            "SEND_QUEUE_PATH", "SEND_QUEUE_HOLDS_PATH", "AQ_CONTACT_AS_OF",
            "AQ_SEND_AS_OF", "AQ_MON1130_TEST", "AQ_MON1130_NOSLEEP", "SEND_AUTH_PATH",
        )}
        os.environ["SEND_AUTH_PATH"] = str(self.auth_path)
        os.environ["SEND_QUEUE_PATH"] = str(self.queue_path)
        os.environ["SEND_QUEUE_HOLDS_PATH"] = str(self.holds_path)
        os.environ["AQ_MON1130_TEST"] = "1"
        os.environ["AQ_MON1130_NOSLEEP"] = "1"
        os.environ["AQ_CONTACT_AS_OF"] = "2026-11-30 06:00"
        import send_queue
        import mon1130_top10_send as sender
        importlib.reload(send_queue)
        importlib.reload(sender)
        self.sender = sender
        self.send_queue = send_queue

    def tearDown(self):
        for k, v in self._orig.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def _tos(self, rows):
        return [r.get("to") for r in rows]

    def test_open_is_6am_not_9am(self):
        self.assertEqual(self.sender.OPEN, datetime(2026, 11, 30, 6, 0, tzinfo=ET))
        self.assertEqual(self.sender.BLACKOUT_END, datetime(2026, 11, 30, 6, 0, tzinfo=ET))
        self.assertEqual(self.sender.WINDOW_START, datetime(2026, 11, 30, 6, 1, tzinfo=ET))
        self.assertEqual(self.sender.WINDOW_END, datetime(2026, 11, 30, 7, 29, tzinfo=ET))

    def test_t20206_needs_item_authorization(self):
        # T-20206 is only a coarse filter; Michelle has no per-item authorization, so she stays held.
        self.assertIn("MON-1130-TOP10", self.sender.ALLOW_TASKS)
        self.assertIn("T-1393U-BUYERS", self.sender.ALLOW_TASKS)
        tos = self._tos(self.sender.due_rows(datetime(2026, 11, 30, 7, 10, tzinfo=ET)))
        self.assertNotIn("contact-05e8d6f3@example.com", tos)

    # --- t1459u per-item gate -------------------------------------------------
    def _rewrite_auth(self, rows):
        _write(self.auth_path, AUTH_FIELDS, rows)

    def test_allowlisted_row_without_item_authorization_is_not_due(self):
        rows = [_auth(r) for r in _fixture_rows() if r["to"] in AUTHORIZED and r["to"] != "contact-84d21bc5@example.com"]
        self._rewrite_auth(rows)
        tos = self._tos(self.sender.due_rows(datetime(2026, 11, 30, 7, 10, tzinfo=ET)))
        self.assertEqual(tos, ["contact-3469df1a@example.com", "contact-cba376f9@example.com"])

    def test_missing_authorization_file_fails_closed(self):
        self.auth_path.unlink()
        self.assertEqual(self.sender.due_rows(datetime(2026, 11, 30, 7, 10, tzinfo=ET)), [])
        self.assertEqual(self.sender.planned_rows(), [])

    def test_incomplete_validation_is_not_authorization(self):
        rows = []
        for r in _fixture_rows():
            if r["to"] in AUTHORIZED:
                rows.append(_auth(r, checks="fit,copy" if r["to"] == "contact-cba376f9@example.com" else "fit,permission,dedupe,copy"))
        self._rewrite_auth(rows)
        tos = self._tos(self.sender.due_rows(datetime(2026, 11, 30, 7, 10, tzinfo=ET)))
        self.assertNotIn("contact-cba376f9@example.com", tos)
        ok, why = self.send_queue.send_authorization({"task": "T-1393U-BUYERS", "to": "contact-cba376f9@example.com",
                                                      "subject": "Founding builder - Aidan"})
        self.assertFalse(ok)
        self.assertIn("permission", why)

    def test_item_authorized_t20206_row_is_due_but_manual_holds_never_are(self):
        extra = _row("2026-11-30 06:55", "T-20206", "contact-04726d09@example.com", "Partner rate request routing - Eric",
                     hold_reason="thanksgiving-blackout")
        rows = _fixture_rows() + [extra]
        _write(self.queue_path, QUEUE_FIELDS, rows)
        _write(self.holds_path, HOLD_FIELDS, rows)
        auth = [_auth(r) for r in rows if r["to"] in AUTHORIZED | {"contact-04726d09@example.com"}]
        # Authorizing a manual-release hold must not lift it (the hold reason still wins).
        auth.append(_auth(_fixture_rows()[4]))  # T-18341 Kristin, manual-release
        self._rewrite_auth(auth)
        tos = self._tos(self.sender.due_rows(datetime(2026, 11, 30, 7, 10, tzinfo=ET)))
        self.assertIn("contact-04726d09@example.com", tos)
        self.assertNotIn("contact-ed36c8ca@example.com", tos)
        self.assertNotIn("contact-05e8d6f3@example.com", tos)

    def test_consider_row_rechecks_authorization_before_send(self):
        row = _fixture_rows()[3]  # Michelle, T-20206, not authorized
        self.assertEqual(self.sender.consider_row(row, dry=True), "hold")
        ok_row = _fixture_rows()[0]
        self.assertEqual(self.sender.consider_row(ok_row, dry=True), "dry")

    def test_attachments_listed_are_passed_and_missing_file_holds(self):
        # t1463s7424: a proposal email carries its PDF; a missing or empty file means nothing is sent.
        import json as _json
        root = Path(self.tmp.name)
        self.sender.Q = root
        bodies = root / "send-queue-bodies"
        bodies.mkdir(exist_ok=True)
        row = _fixture_rows()[5]  # DOCOMOMO-PROPOSAL row
        stem = f"{row['task']}-{row['to'].lower().replace('@', '_at_')}"
        pdf = root / "proposal.pdf"
        pdf.write_bytes(b"%PDF-1.4 test")
        (bodies / f"{stem}.attachments.json").write_text(_json.dumps([str(pdf)]))
        req = self.sender.build_send_req(row, "body")
        self.assertEqual(req["attachments"], [str(pdf)])
        self.assertEqual(req["mode"], "send")
        pdf.write_bytes(b"")
        with self.assertRaises(RuntimeError):
            self.sender.build_send_req(row, "body")
        pdf.unlink()
        with self.assertRaises(RuntimeError):
            self.sender.attachments_for(row)
        (bodies / f"{stem}.attachments.json").unlink()
        self.assertNotIn("attachments", self.sender.build_send_req(row, "body"))

    def test_authorize_cli_requires_all_checks_and_is_idempotent(self):
        sq = self.send_queue
        self.assertEqual(sq.cmd_authorize("T-20206", "contact-6a9a7273@example.com", "Trial integration tests - Sam", "t1459u", "fit,copy"), 2)
        self.assertEqual(sq.cmd_authorize("T-20206", "contact-6a9a7273@example.com", "Trial integration tests - Sam", "", "fit,permission,dedupe,copy"), 2)
        self.assertEqual(sq.cmd_authorize("T-20206", "contact-6a9a7273@example.com", "Trial integration tests - Sam", "t1459u", "fit,permission,dedupe,copy"), 0)
        self.assertEqual(sq.cmd_authorize("T-20206", "contact-6a9a7273@example.com", "Trial integration tests - Sam", "t1459u", "fit,permission,dedupe,copy"), 0)
        n = sum(1 for r in sq.load_authorizations() if r.get("to") == "contact-6a9a7273@example.com")
        self.assertEqual(n, 1)

    def test_due_rows_empty_just_before_first_scatter(self):
        now = datetime(2026, 11, 30, 6, 4, tzinfo=ET)
        self.assertEqual(self._tos(self.sender.due_rows(now)), [])

    def test_due_rows_honors_send_at(self):
        at_605 = self.sender.due_rows(datetime(2026, 11, 30, 6, 5, tzinfo=ET))
        self.assertEqual(self._tos(at_605), ["contact-3469df1a@example.com"])
        at_628 = self.sender.due_rows(datetime(2026, 11, 30, 6, 28, tzinfo=ET))
        self.assertEqual(
            self._tos(at_628),
            ["contact-3469df1a@example.com", "contact-84d21bc5@example.com", "contact-cba376f9@example.com"],
        )

    def test_due_rows_skips_holds_person03_t20206_and_9am(self):
        now = datetime(2026, 11, 30, 7, 10, tzinfo=ET)
        tos = self._tos(self.sender.due_rows(now))
        self.assertEqual(
            tos,
            ["contact-3469df1a@example.com", "contact-84d21bc5@example.com", "contact-cba376f9@example.com"],
        )
        self.assertNotIn("contact-05e8d6f3@example.com", tos)
        self.assertNotIn("contact-ed36c8ca@example.com", tos)
        self.assertNotIn("contact-8bde37e1@example.com", tos)
        self.assertNotIn("late@example.com", tos)
        self.assertNotIn("contact-40367373@example.com", tos)
        # The proposal is the second Ben email; only the 06:05 question is due.
        subjects = [r.get("subject") for r in self.sender.due_rows(now) if "ben@" in (r.get("to") or "")]
        self.assertEqual(subjects, ["Website RFP - Ben"])

    def test_no_burst_after_window(self):
        tos = self._tos(self.sender.due_rows(datetime(2026, 11, 30, 9, 0, tzinfo=ET)))
        self.assertEqual(tos, [])
        tos_1400 = self._tos(self.sender.due_rows(datetime(2026, 11, 30, 14, 0, tzinfo=ET)))
        self.assertEqual(tos_1400, [])

    def test_aluseg_due_on_dec2_only(self):
        self.assertEqual(self._tos(self.sender.due_rows(datetime(2026, 12, 2, 6, 46, tzinfo=ET))), [])
        self.assertEqual(
            self._tos(self.sender.due_rows(datetime(2026, 12, 2, 6, 47, tzinfo=ET))),
            ["contact-40367373@example.com"],
        )
        # After the scatter minute, the same job may still catch up that morning.
        self.assertEqual(
            self._tos(self.sender.due_rows(datetime(2026, 12, 2, 9, 0, tzinfo=ET))),
            ["contact-40367373@example.com"],
        )

    def test_planned_rows_times_and_exclusions(self):
        plan = self.sender.planned_rows()
        pairs = [(r.get("to"), r.get("send_at_et")) for r in plan]
        self.assertEqual(
            pairs,
            [
                ("contact-3469df1a@example.com", "2026-11-30 06:05"),
                ("contact-84d21bc5@example.com", "2026-11-30 06:12"),
                ("contact-cba376f9@example.com", "2026-11-30 06:28"),
                ("contact-40367373@example.com", "2026-12-02 06:47"),
            ],
        )

    def test_dry_run_does_not_lift_holds_or_send(self):
        before_q = self.queue_path.read_text(encoding="utf-8")
        before_h = self.holds_path.read_text(encoding="utf-8")
        rc = self.sender.run(dry=True)
        self.assertEqual(rc, 0)
        self.assertEqual(self.queue_path.read_text(encoding="utf-8"), before_q)
        self.assertEqual(self.holds_path.read_text(encoding="utf-8"), before_h)
        _, rows = self.send_queue.load_queue()
        self.assertTrue(all(r.get("status") != "queued" or "superseded" in (r.get("status") or "") for r in rows if r.get("status") == "held-draft"))
        self.assertTrue(all((r.get("status") or "") in {"held-draft", "superseded"} for r in rows))

    def test_live_run_before_open_sends_nothing(self):
        os.environ["AQ_CONTACT_AS_OF"] = "2026-11-29 18:00"
        import mon1130_top10_send as sender
        importlib.reload(sender)
        before_q = self.queue_path.read_text(encoding="utf-8")
        before_h = self.holds_path.read_text(encoding="utf-8")
        rc = sender.run(dry=False)
        self.assertEqual(rc, 0)
        self.assertEqual(self.queue_path.read_text(encoding="utf-8"), before_q)
        self.assertEqual(self.holds_path.read_text(encoding="utf-8"), before_h)

    def test_sender_does_not_call_release_holds(self):
        src = Path(self.sender.__file__).read_text(encoding="utf-8")
        self.assertNotIn('send_queue.py"), "due"', src)
        self.assertNotIn("release_holds(", src)
        self.assertIn("Never call send_queue due", src)

    def test_launchd_starts_at_6am_monday_not_9am(self):
        root = Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))
        plist = (root / "tools" / "launchd" / "com.exampleowner.demand.mon1130-top10.plist").read_text(encoding="utf-8")
        self.assertIn("<key>Hour</key>\n      <integer>6</integer>", plist)
        self.assertNotIn("<integer>9</integer>", plist)
        self.assertNotIn("<key>Hour</key>\n      <integer>14</integer>", plist)
        self.assertIn("<key>Day</key>\n      <integer>2</integer>\n      <key>Hour</key>\n      <integer>6</integer>", plist)
        self.assertIn("<key>Day</key>\n      <integer>30</integer>\n      <key>Hour</key>\n      <integer>6</integer>", plist)
        self.assertIn("<key>Minute</key>\n      <integer>50</integer>", plist)


if __name__ == "__main__":
    unittest.main()
