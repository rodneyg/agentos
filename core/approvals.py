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

    def _read_events_strict(self) -> list[dict]:
        events = []
        try:
            for line in self.ledger.read_text().splitlines():
                if not line.strip():
                    continue
                event = json.loads(line)
                if not isinstance(event, dict):
                    raise ValueError("ledger row is not an object")
                events.append(event)
        except (OSError, ValueError) as exc:
            raise ApprovalError("approval ledger is unreadable; cannot check daily duplicate") from exc
        return events

    def stage(self, ticket_id: str, item: dict, block_reasons: list[str] | None = None) -> dict:
        item_id = "O-%s" % secrets.token_hex(4)
        rec = {"id": item_id, "ticket": ticket_id, "item": item, "hash": content_hash(item),
               "staged": util.iso(), "block_reasons": block_reasons or []}
        util.write_json(self.items / ("%s.json" % item_id), rec)
        util.append_jsonl(self.ledger, {"event": "staged", "item": item_id, "hash": rec["hash"],
                                        "ticket": ticket_id, "at": rec["staged"],
                                        "blocked": bool(block_reasons)})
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
        events = self._read_events_strict()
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
        self._check_daily_recipient_duplicate(item, events)
        return g

    def _check_daily_recipient_duplicate(self, item: dict, events: list[dict]) -> None:
        recipient = item.get("to")
        if not isinstance(recipient, str) or not recipient.strip():
            raise ApprovalError("recipient missing; cannot check daily duplicate")
        recipient_key = recipient.strip().casefold()
        today = util.now().date()
        for event in events:
            if event.get("event") != "sent":
                continue
            sent_at = event.get("at")
            try:
                sent_day = util.parse_iso(sent_at).astimezone().date()
            except (TypeError, ValueError):
                raise ApprovalError("sent ledger timestamp is invalid; cannot check daily duplicate")
            if sent_day != today:
                continue
            prior_recipient = event.get("to")
            if prior_recipient is None:
                prior_id = event.get("item")
                try:
                    prior = util.read_json(self.items / ("%s.json" % prior_id)) if prior_id else None
                except (OSError, ValueError):
                    prior = None
                if not isinstance(prior, dict) or not isinstance(prior.get("item"), dict):
                    raise ApprovalError("sent ledger item is missing; cannot check daily duplicate")
                prior_recipient = prior["item"].get("to")
            if not isinstance(prior_recipient, str) or not prior_recipient.strip():
                raise ApprovalError("sent ledger recipient is missing; cannot check daily duplicate")
            if prior_recipient.strip().casefold() == recipient_key:
                raise ApprovalError("recipient already sent to today")

    def record_sent(self, item_id: str, approval_id: str, proof: dict, recipient: str | None = None) -> None:
        if not proof:
            raise ApprovalError("send returned no proof; not recording as sent")
        if recipient is None:
            rec = self.get(item_id)
            recipient = rec["item"].get("to")
        util.append_jsonl(self.ledger, {"event": "sent", "item": item_id, "approval_id": approval_id,
                                        "to": recipient, "proof": proof, "at": util.iso()})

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
            self.record_sent(item_id, approval_id, proof, rec["item"].get("to"))
        return proof
