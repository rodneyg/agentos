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
from zoneinfo import ZoneInfo

from . import util

DEFAULT_TTL_SEC = 24 * 3600
ET = ZoneInfo("America/Detroit")
TERMINAL_SEND_FAILURES = {"failed", "bounced", "bounce", "undeliverable", "delivery-failure", "cancelled", "superseded"}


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
    def _recipient_addresses(value) -> set[str]:
        """Return normalized email addresses from a To/CC/BCC style value."""
        if isinstance(value, (list, tuple, set)):
            value = " ".join(str(v) for v in value)
        return {part.strip().strip("<>").lower() for part in str(value or "").replace(",", " ").split()
                if "@" in part}

    @staticmethod
    def _event_day(event: dict) -> str:
        """Read legacy and core event timestamps as an America/Detroit calendar day."""
        value = event.get("at") or event.get("sent_at_et") or event.get("send_at_et") or ""
        try:
            parsed = dt.datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return str(value)[:10]
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=ET)
        return parsed.astimezone(ET).strftime("%Y-%m-%d")

    def _duplicate_reason(self, item_id: str, item: dict, staged_item: dict) -> str | None:
        """Match the legacy same-person second-email block for sent ledger rows."""
        # Reply metadata is not covered by the legacy content hash, so only trust
        # the staged value. A caller cannot add thread metadata at send time.
        if staged_item.get("thread_id") or staged_item.get("reply"):
            return None
        recipients = self._recipient_addresses(item.get("to"))
        if not recipients:
            return None
        now = util.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=ET)
        send_day = now.astimezone(ET).strftime("%Y-%m-%d")
        rows = util.read_jsonl(self.ledger)
        sent_ids = {row.get("item") for row in rows if row.get("event") == "sent"}
        for prior_id in sent_ids:
            if prior_id == item_id:
                continue
            prior_item = util.read_json(self.items / (str(prior_id) + ".json"), default={}) or {}
            prior_status = (prior_item.get("status") or "sent").strip().lower()
            if prior_status in TERMINAL_SEND_FAILURES:
                continue
            if not recipients.intersection(self._recipient_addresses(prior_item.get("item", {}).get("to"))):
                continue
            sent_event = next((row for row in rows if row.get("event") == "sent" and row.get("item") == prior_id), {})
            if self._event_day(sent_event) == send_day:
                return "same-person second email the same day: ledger %s %s" % (
                    sent_event.get("at", ""), prior_item.get("item", {}).get("to", ""))
        return None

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
        duplicate = self._duplicate_reason(item_id, item, rec.get("item", {}))
        if duplicate:
            raise ApprovalError(duplicate)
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
