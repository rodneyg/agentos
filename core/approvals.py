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
import re
import secrets
from pathlib import Path
from zoneinfo import ZoneInfo

from . import util

DEFAULT_TTL_SEC = 24 * 3600
ET = ZoneInfo("America/Detroit")


class ApprovalError(Exception):
    pass


def content_hash(item: dict) -> str:
    keys = ("channel", "to", "subject", "body")
    canon = json.dumps({k: item.get(k, "") for k in keys}, sort_keys=True)
    return hashlib.sha256(canon.encode()).hexdigest()


def _recipients(value) -> set[str]:
    """Normalize one or more recipients for the daily duplicate guard."""
    if isinstance(value, (list, tuple, set)):
        values = [str(part) for part in value]
    else:
        values = [str(value or "")]
    found = set()
    for text in values:
        parsed = [addr.strip().lower() for _, addr in getaddresses([text]) if addr.strip()]
        emails = set(re.findall(r"[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9.-]+\.[A-Z]{2,}", text, re.I))
        for addr in parsed:
            if "@" in addr:
                found.add(addr)
        found.update(addr.lower() for addr in emails)
        if not emails:
            found.update(part.strip().lower() for part in re.split(r"[,;\s]+", text) if part.strip())
    return found


def _day_key(value: str | None = None) -> str:
    """Return a date in the legacy ledger's America/Detroit calendar."""
    if not value:
        return util.now().astimezone(ET).date().isoformat()
    text = str(value).strip()
    if not text:
        return util.now().astimezone(ET).date().isoformat()
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        # Legacy ET ledger rows use YYYY-MM-DD HH:MM without an offset.
        try:
            parsed = dt.datetime.strptime(text[:16], "%Y-%m-%d %H:%M").replace(tzinfo=ET)
        except ValueError:
            return text[:10]
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ET)
    return parsed.astimezone(ET).date().isoformat()


def _is_reply(item: dict) -> bool:
    return bool(item.get("reply") or item.get("thread_id") or
                re.match(r"(?i)^\s*re:", str(item.get("subject", ""))))


class ApprovalLedger:
    def __init__(self, state_dir: Path):
        self.dir = Path(state_dir) / "approvals"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.ledger = self.dir / "ledger.jsonl"
        self.items = self.dir / "items"
        self.items.mkdir(exist_ok=True)

    def _events(self, item_id: str) -> list[dict]:
        return [r for r in util.read_jsonl(self.ledger) if r.get("item") == item_id]

    def stage(self, ticket_id: str, item: dict, block_reasons: list[str] | None = None) -> dict:
        with util.locked(self.dir / "stage"):
            item_id = "O-%s" % secrets.token_hex(4)
            staged = util.iso()
            reasons = list(block_reasons or [])
            duplicate = self._duplicate_reason(item, item_id=item_id,
                                               day=_day_key(item.get("send_at_et") or staged))
            if duplicate:
                reasons.append(duplicate)
            rec = {"id": item_id, "ticket": ticket_id, "item": item, "hash": content_hash(item),
                   "staged": staged, "block_reasons": reasons}
            util.write_json(self.items / ("%s.json" % item_id), rec)
            util.append_jsonl(self.ledger, {"event": "staged", "item": item_id, "hash": rec["hash"],
                                            "ticket": ticket_id, "at": rec["staged"],
                                            "blocked": bool(reasons)})
        return rec

    def _duplicate_reason(self, item: dict, item_id: str = "", day: str = "") -> str:
        """Match the legacy per-recipient, per-ET-day outgoing guard."""
        recipients = _recipients(item.get("to"))
        if not recipients:
            return ""
        day = day or _day_key(item.get("send_at_et"))
        events = util.read_jsonl(self.ledger)
        by_item: dict[str, list[dict]] = {}
        for event in events:
            key = str(event.get("item") or "")
            if key:
                by_item.setdefault(key, []).append(event)
        for other_id, history in by_item.items():
            if other_id == item_id:
                continue
            sent = next((event for event in reversed(history) if event.get("event") == "sent"), None)
            rejected = any(event.get("event") == "rejected" for event in history)
            staged = next((event for event in history if event.get("event") == "staged"), None)
            if (rejected and not sent) or staged is None:
                continue
            rec = util.read_json(self.items / ("%s.json" % other_id), default={})
            if not rec or rec.get("block_reasons"):
                continue
            other_item = rec.get("item") or {}
            overlap = recipients & _recipients(other_item.get("to"))
            if not overlap:
                continue
            if sent and _is_reply(item):
                continue
            event = sent or staged
            timestamp = str(event.get("at") or rec.get("staged") or "")
            if not sent:
                timestamp = str(other_item.get("send_at_et") or timestamp)
            if _day_key(timestamp) != day:
                continue
            source = "ledger" if sent else "queue"
            recipient = sorted(overlap)[0]
            subject = str(other_item.get("subject") or "")
            return ("same-person second email the same day: %s %s %s %s" %
                    (source, timestamp, recipient, subject))[:180]
        return ""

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
        duplicate = self._duplicate_reason(rec["item"], item_id=item_id)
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
            duplicate = self._duplicate_reason(rec["item"], item_id=item_id, day=_day_key())
            if duplicate:
                raise ApprovalError("item is blocked by guards: %s" % duplicate)
            reasons = pack.check_outbound(rec["item"])
            if reasons:
                raise ApprovalError("guards block send: %s" % "; ".join(reasons))
            proof = pack.send(rec["item"], {"approval_id": approval_id, "item_id": item_id,
                                             "state_dir": str(self.dir.parent)})
            self.record_sent(item_id, approval_id, proof)
        return proof
