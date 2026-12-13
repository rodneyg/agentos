"""Fail-closed approval record.

Every outbound item (an email, a post, a payment, anything that leaves the box) is staged with a
content hash. A human approves that exact hash and gets a fresh approval id. Sending requires:
  * an approval id that exists, was issued for this item, and is not expired
  * the item's current content still hashes to the approved hash (edits void the approval)
  * the id was never consumed before (one id, one send)
  * the pack's copy rules and guards pass at send time too
Anything missing, unreadable or ambiguous means no send. The ledger is append-only JSONL.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import secrets
from zoneinfo import ZoneInfo
from pathlib import Path

from . import util

DEFAULT_TTL_SEC = 24 * 3600
ET = ZoneInfo("America/Detroit")


class ApprovalError(Exception):
    pass


def content_hash(item: dict) -> str:
    keys = ("channel", "to", "subject", "body")
    canon = json.dumps({k: item.get(k, "") for k in keys}, sort_keys=True)
    return hashlib.sha256(canon.encode()).hexdigest()


class ApprovalLedger:
    def __init__(self, state_dir: Path):
        self.dir = Path(state_dir) / "approvals"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.ledger = self.dir / "ledger.jsonl"
        self.items = self.dir / "items"
        self.items.mkdir(exist_ok=True)

    def _events(self, item_id: str) -> list[dict]:
        return [r for r in util.read_jsonl(self.ledger) if r.get("item") == item_id]

    @staticmethod
    def _recipient_keys(item: dict) -> set[str]:
        """Normalize email recipients using the legacy per-person guard rules."""
        return {part.strip().strip("<>").lower() for part in re.split(r"[,\s]+", str(item.get("to") or ""))
                if part.strip().strip("<>") and "@" in part.strip().strip("<>")}

    @staticmethod
    def _day_key(value: str) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        try:
            parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return ""
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=ET)
        return parsed.astimezone(ET).strftime("%Y-%m-%d")

    def _duplicate_reason(self, item: dict, *, excluding: str = "", reference_at: str = "") -> str:
        """Return the legacy block reason for a recipient already used that ET day."""
        # The legacy presend gate permits a threaded reply to an earlier message.
        if item.get("reply") or str(item.get("thread_id") or "").strip():
            return ""
        recipients = self._recipient_keys(item)
        reference_at = reference_at or util.iso()
        day = self._day_key(reference_at)
        if not recipients or not day:
            return ""
        ledger_events = util.read_jsonl(self.ledger)
        stage_positions = {event.get("item"): index for index, event in enumerate(ledger_events)
                           if event.get("event") == "staged"}
        current_position = stage_positions.get(excluding, len(ledger_events))
        active = {"staged", "approved", "sent"}
        for path in sorted(self.items.glob("O-*.json")):
            other_id = path.stem
            if other_id in {excluding, str(item.get("id") or "")}:
                continue
            rec = util.read_json(path)
            if not rec or not isinstance(rec.get("item"), dict):
                continue
            other_recipients = self._recipient_keys(rec["item"])
            if not recipients.intersection(other_recipients):
                continue
            events = self._events(other_id)
            if not any(event.get("event") in active for event in events):
                continue
            if stage_positions.get(other_id, len(ledger_events)) >= current_position:
                continue
            at = next((event.get("at") for event in events if event.get("event") == "staged"), rec.get("staged", ""))
            if self._day_key(at) == day:
                address = sorted(recipients.intersection(other_recipients))[0]
                return f"same-person second email the same day: ledger {at} {address}"
        return ""

    def stage(self, ticket_id: str, item: dict, block_reasons: list[str] | None = None) -> dict:
        item_id = "O-%s" % secrets.token_hex(4)
        reasons = list(block_reasons or [])
        duplicate = self._duplicate_reason(item)
        if duplicate and duplicate not in reasons:
            reasons.append(duplicate)
        rec = {"id": item_id, "ticket": ticket_id, "item": item, "hash": content_hash(item),
               "staged": util.iso(), "block_reasons": reasons}
        util.write_json(self.items / ("%s.json" % item_id), rec)
        util.append_jsonl(self.ledger, {"event": "staged", "item": item_id, "hash": rec["hash"],
                                        "ticket": ticket_id, "at": rec["staged"],
                                        "blocked": bool(reasons)})
        return rec

    def get(self, item_id: str) -> dict:
        rec = util.read_json(self.items / ("%s.json" % item_id))
        if rec is None:
            raise ApprovalError("unknown item %s" % item_id)
        return rec

    def status(self, item_id: str) -> str:
        ev = [e["event"] for e in self._events(item_id)]
        for s in ("sent", "rejected", "approved"):
            if s in ev:
                return s
        return "pending"

    def pending(self) -> list[dict]:
        out = []
        for p in sorted(self.items.glob("O-*.json")):
            rec = util.read_json(p, default={})
            if rec and self.status(rec["id"]) == "pending":
                out.append(rec)
        return out

    def approve(self, item_id: str, approver: str, ttl_sec: int = DEFAULT_TTL_SEC) -> str:
        rec = self.get(item_id)
        if rec.get("block_reasons"):
            raise ApprovalError("item is blocked by guards: %s" % "; ".join(rec["block_reasons"]))
        duplicate = self._duplicate_reason(rec["item"], excluding=item_id, reference_at=rec.get("staged", ""))
        if duplicate:
            raise ApprovalError("item is blocked by guards: %s" % duplicate)
        if self.status(item_id) in ("sent", "rejected"):
            raise ApprovalError("item %s is already %s" % (item_id, self.status(item_id)))
        aid = "A-%s" % secrets.token_hex(6)
        exp = util.iso(util.now() + dt.timedelta(seconds=ttl_sec))
        util.append_jsonl(self.ledger, {"event": "approved", "item": item_id, "approval_id": aid,
                                        "hash": rec["hash"], "approver": approver,
                                        "at": util.iso(), "expires": exp})
        return aid

    def reject(self, item_id: str, approver: str, reason: str = "") -> None:
        util.append_jsonl(self.ledger, {"event": "rejected", "item": item_id, "approver": approver,
                                        "reason": reason, "at": util.iso()})

    def check(self, item_id: str, approval_id: str, current_item: dict | None = None) -> dict:
        """Raise ApprovalError unless this exact item may be sent with this approval id now."""
        rec = self.get(item_id)
        item = current_item if current_item is not None else rec["item"]
        events = util.read_jsonl(self.ledger)
        grants = [e for e in events if e.get("event") == "approved" and e.get("approval_id") == approval_id]
        if len(grants) != 1:
            raise ApprovalError("approval id not found (or duplicated) in ledger")
        g = grants[0]
        if g["item"] != item_id:
            raise ApprovalError("approval id was issued for a different item")
        if any(e.get("event") == "sent" and e.get("approval_id") == approval_id for e in events):
            raise ApprovalError("approval id already used; a new send needs a fresh approval")
        if any(e.get("event") == "rejected" and e.get("item") == item_id for e in events):
            raise ApprovalError("item was rejected")
        if util.now() > util.parse_iso(g["expires"]):
            raise ApprovalError("approval expired; get a fresh one")
        if content_hash(item) != g["hash"]:
            raise ApprovalError("content changed after approval")
        return g

    def record_sent(self, item_id: str, approval_id: str, proof: dict) -> None:
        if not proof:
            raise ApprovalError("send returned no proof; not recording as sent")
        util.append_jsonl(self.ledger, {"event": "sent", "item": item_id, "approval_id": approval_id,
                                        "proof": proof, "at": util.iso()})

    def send(self, item_id: str, approval_id: str, pack) -> dict:
        """Gate, send through the pack's action, and record proof. Fail closed at every step."""
        rec = self.get(item_id)
        with util.locked(self.dir / "send"):  # one send at a time, so an id cannot be used twice
            self.check(item_id, approval_id)
            duplicate = self._duplicate_reason(rec["item"], excluding=item_id, reference_at=rec.get("staged", ""))
            if duplicate:
                raise ApprovalError("guards block send: %s" % duplicate)
            reasons = pack.check_outbound(rec["item"])
            if reasons:
                raise ApprovalError("guards block send: %s" % "; ".join(reasons))
            proof = pack.send(rec["item"], {"approval_id": approval_id, "item_id": item_id,
                                             "state_dir": str(self.dir.parent)})
            self.record_sent(item_id, approval_id, proof)
        return proof
