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
from email.utils import getaddresses
import hashlib
import json
import secrets
from pathlib import Path

from . import util

DEFAULT_TTL_SEC = 24 * 3600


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
    def _recipient_addresses(value: object) -> set[str]:
        """Return normalized email recipients from a To field."""
        if not isinstance(value, str):
            return set()
        return {address.strip().lower() for _, address in getaddresses([value]) if address.strip()}

    def _duplicate_reason(self, item_id: str, item: dict, staged_at: str) -> str | None:
        """Match the legacy presend gate's same-person, same-day ledger block."""
        recipients = self._recipient_addresses(item.get("to", ""))
        if not recipients:
            return None
        try:
            send_day = dt.datetime.fromisoformat(staged_at).date()
        except (TypeError, ValueError):
            return None

        events = util.read_jsonl(self.ledger)
        current_index = next((i for i, event in enumerate(events)
                              if event.get("event") == "staged" and event.get("item") == item_id), len(events))
        threaded_reply = bool(item.get("reply") or str(item.get("thread_id", "")).strip())
        for event in events[:current_index]:
            if event.get("event") != "staged" or event.get("item") == item_id:
                continue
            other_id = event.get("item")
            try:
                other = self.get(other_id)
            except (ApprovalError, TypeError):
                continue
            prior_events = self._events(other_id)
            if any(e.get("event") == "rejected" for e in prior_events):
                continue
            other_item = other.get("item") or {}
            if not recipients.intersection(self._recipient_addresses(other_item.get("to", ""))):
                continue
            other_at = event.get("at", "")
            try:
                other_day = dt.datetime.fromisoformat(other_at).date()
            except (TypeError, ValueError):
                continue
            if other_day != send_day:
                continue
            if threaded_reply and any(e.get("event") == "sent" for e in prior_events):
                continue
            return "same-person second email the same day: ledger %s %s %s" % (
                other_at, other_item.get("to", ""), other_item.get("subject", ""))
        return None

    def stage(self, ticket_id: str, item: dict, block_reasons: list[str] | None = None) -> dict:
        # Share the send lock so concurrent staging cannot race past the guard.
        with util.locked(self.dir / "send"):
            item_id = "O-%s" % secrets.token_hex(4)
            staged_at = util.iso()
            reasons = list(block_reasons or [])
            duplicate = self._duplicate_reason(item_id, item, staged_at)
            if duplicate:
                reasons.append(duplicate)
            rec = {"id": item_id, "ticket": ticket_id, "item": item, "hash": content_hash(item),
                   "staged": staged_at, "block_reasons": reasons}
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
        duplicate = self._duplicate_reason(item_id, rec["item"], rec.get("staged", ""))
        if duplicate:
            raise ApprovalError("item is blocked by guards: " + duplicate)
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
        duplicate = self._duplicate_reason(item_id, item, rec.get("staged", ""))
        if duplicate:
            raise ApprovalError("item is blocked by guards: " + duplicate)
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
            reasons = pack.check_outbound(rec["item"])
            if reasons:
                raise ApprovalError("guards block send: %s" % "; ".join(reasons))
            proof = pack.send(rec["item"], {"approval_id": approval_id, "item_id": item_id,
                                             "state_dir": str(self.dir.parent)})
            self.record_sent(item_id, approval_id, proof)
        return proof
