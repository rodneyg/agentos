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
from pathlib import Path
from zoneinfo import ZoneInfo

from . import util

DEFAULT_TTL_SEC = 24 * 3600
ET = ZoneInfo("America/Detroit")
EMAIL_RE = re.compile(r"[^\s,<>]+@[^\s,<>]+")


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
    def _recipients(item: dict) -> set[str]:
        return {value.lower() for value in EMAIL_RE.findall(str(item.get("to") or ""))}

    @staticmethod
    def _day(value: str) -> str:
        try:
            stamp = dt.datetime.fromisoformat(value)
        except (TypeError, ValueError):
            return ""
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=ET)
        return stamp.astimezone(ET).date().isoformat()

    def _duplicate_reason(self, item: dict, staged_at: str) -> str | None:
        recipients = self._recipients(item)
        day = self._day(staged_at)
        if not recipients or not day:
            return None

        events = util.read_jsonl(self.ledger)
        by_item: dict[str, list[dict]] = {}
        for event in events:
            item_id = event.get("item")
            if item_id:
                by_item.setdefault(item_id, []).append(event)

        for item_id, item_events in by_item.items():
            if any(event.get("event") == "rejected" for event in item_events):
                continue
            record = util.read_json(self.items / (item_id + ".json"), default={})
            if not record:
                continue
            overlap = recipients & self._recipients(record.get("item") or {})
            if not overlap:
                continue

            # A sent item is dated by its send. Otherwise its staged/approved
            # record remains an active queue item, like the legacy gate.
            sent = [event for event in item_events if event.get("event") == "sent"]
            is_reply = bool(item.get("reply") or item.get("thread_id"))
            if sent and is_reply:
                continue
            dated = sent[-1] if sent else next(
                (event for event in item_events if event.get("event") == "staged"), {}
            )
            other_time = dated.get("at", "")
            if self._day(other_time) != day:
                continue
            recipient = sorted(overlap)[0]
            subject = (record.get("item") or {}).get("subject") or ""
            return "same-person second email the same day: ledger %s %s %s" % (
                other_time, recipient, subject
            )
        return None

    def stage(self, ticket_id: str, item: dict, block_reasons: list[str] | None = None) -> dict:
        with util.locked(self.dir / "stage"):
            staged_at = util.iso()
            reasons = list(block_reasons or [])
            duplicate = self._duplicate_reason(item, staged_at)
            if duplicate and duplicate not in reasons:
                reasons.append(duplicate)
            item_id = "O-%s" % secrets.token_hex(4)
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
            reasons = pack.check_outbound(rec["item"])
            if reasons:
                raise ApprovalError("guards block send: %s" % "; ".join(reasons))
            proof = pack.send(rec["item"], {"approval_id": approval_id, "item_id": item_id,
                                             "state_dir": str(self.dir.parent)})
            self.record_sent(item_id, approval_id, proof)
        return proof
