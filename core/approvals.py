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

    def stage(self, ticket_id: str, item: dict, block_reasons: list[str] | None = None) -> dict:
        # Serialize the read/check/write so simultaneous staging cannot approve
        # two recipients' messages for the same ET calendar day.
        with util.locked(self.dir / "stage"):
            item_id = "O-%s" % secrets.token_hex(4)
            staged = util.iso()
            reasons = list(block_reasons or [])
            reasons.extend(self._daily_duplicate_reasons(item, staged))
            rec = {"id": item_id, "ticket": ticket_id, "item": item, "hash": content_hash(item),
                   "staged": staged, "block_reasons": reasons}
            util.write_json(self.items / ("%s.json" % item_id), rec)
            util.append_jsonl(self.ledger, {"event": "staged", "item": item_id, "hash": rec["hash"],
                                            "ticket": ticket_id, "at": rec["staged"],
                                            "blocked": bool(reasons)})
        return rec

    def _daily_duplicate_reasons(self, item: dict, staged: str) -> list[str]:
        """Match the legacy one-email-per-recipient-per-ET-day staging guard."""
        recipients = _recipients(item.get("to", ""))
        if not recipients:
            return []
        day = _et_day(staged)
        outgoing_reply = _is_reply(item)
        events = util.read_jsonl(self.ledger)
        statuses: dict[str, set[str]] = {}
        for event in events:
            item_id = event.get("item")
            if item_id:
                statuses.setdefault(item_id, set()).add(event.get("event", ""))
        for path in sorted(self.items.glob("O-*.json")):
            prior = util.read_json(path)
            if not prior or prior.get("id") not in statuses:
                continue
            prior_events = statuses[prior["id"]]
            if prior_events & {"rejected", "cancelled", "canceled", "failed", "bounced", "undeliverable"}:
                continue
            prior_item = prior.get("item") or {}
            # Legacy allows a threaded reply after a sent message, but it
            # still blocks a second unsent item to the same recipient/day.
            if outgoing_reply and "sent" in prior_events:
                continue
            overlap = recipients & _recipients(prior_item.get("to", ""))
            if not overlap:
                continue
            prior_day = _et_day(prior.get("staged", ""))
            if prior_day != day:
                continue
            subject = str(prior_item.get("subject") or "")
            return ["same-person second email the same day: " + subject[:180]]
        return []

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


def _recipients(value) -> set[str]:
    import re
    if isinstance(value, (list, tuple, set)):
        parts = value
    else:
        parts = re.split(r"[,\s]+", str(value or ""))
    return {part.strip().strip("<>").lower() for part in parts if "@" in part}


def _et_day(value: str) -> str:
    try:
        parsed = dt.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ET)
    return parsed.astimezone(ET).date().isoformat()


def _is_reply(item: dict) -> bool:
    subject = str(item.get("subject") or "").lstrip().lower()
    return bool(item.get("reply") or str(item.get("thread_id") or "").strip() or subject.startswith(("re:", "fwd:")))
