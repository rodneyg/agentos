"""Fail-closed approval record.

Every outbound item (an email, a post, a payment, anything that leaves the box) is staged with a
content hash. A human approves that exact hash and gets a fresh approval id. Sending requires:
  * an approval id that exists, was issued for this item, and is not expired
  * the item's current content still hashes to the approved hash (edits void the approval)
  * the id was never consumed before (one id, one send)
  * no duplicate of a prior send: same person the same ET day, or within 30 days the same
    recipient with a near-identical subject or the same body (legacy ledger block reasons)
  * the pack's copy rules and guards pass at send time too
Anything missing, unreadable or ambiguous means no send. The ledger is append-only JSONL.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import secrets
import re
from difflib import SequenceMatcher
from email.utils import getaddresses
from pathlib import Path
from zoneinfo import ZoneInfo

from . import util

DEFAULT_TTL_SEC = 24 * 3600
ET = ZoneInfo("America/Detroit")
# Legacy send ledger parity (agent-queue tools/send_queue.py find_duplicates).
DUPLICATE_WINDOW_DAYS = 30
NEAR_IDENTICAL = 0.92
# A send later marked bounced or failed no longer counts (legacy ledger skips those rows).
UNDELIVERED_EVENTS = frozenset({"bounced", "failed"})
_REPLY_PREFIX = re.compile(r"^\s*((re|fw|fwd)\s*:\s*)+", re.I)
_WHITESPACE = re.compile(r"\s+")


class ApprovalError(Exception):
    pass


def content_hash(item: dict) -> str:
    keys = ("channel", "to", "subject", "body")
    canon = json.dumps({k: item.get(k, "") for k in keys}, sort_keys=True)
    return hashlib.sha256(canon.encode()).hexdigest()


def _recipient_set(value: str) -> set[str]:
    return {address.strip().casefold() for _, address in getaddresses([value or ""])
            if "@" in address and address.strip()}


def _normalize_subject(value: str) -> str:
    text = (value or "").replace("\u2014", "-").replace("\u2013", "-")
    text = _REPLY_PREFIX.sub("", text).strip().casefold()
    return _WHITESPACE.sub(" ", text)


def _body_hash(body: str | None) -> str:
    text = _WHITESPACE.sub(" ", (body or "").strip()).casefold()
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else ""


def _subjects_near(a: str, b: str) -> bool:
    if not a or not b:
        return False
    return a == b or SequenceMatcher(None, a, b).ratio() >= NEAR_IDENTICAL


def _is_reply(item: dict) -> bool:
    return bool(_REPLY_PREFIX.match(item.get("subject") or "") or item.get("reply")
                or str(item.get("thread_id") or "").strip())


def _is_threaded(item: dict) -> bool:
    """Legacy presend_gate: only an explicit reply flag or thread id may go out the same day."""
    return bool(item.get("reply") or str(item.get("thread_id") or "").strip())


def _message_id(record: dict | None) -> str:
    return str((record or {}).get("message_id") or "").strip()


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
        reason = self._duplicate_reason(item_id, item, events)
        if reason:
            raise ApprovalError(reason)
        if any(e.get("event") == "rejected" and e.get("item") == item_id for e in events):
            raise ApprovalError("item was rejected")
        if util.now() > util.parse_iso(g["expires"]):
            raise ApprovalError("approval expired; get a fresh one")
        if content_hash(item) != g["hash"]:
            raise ApprovalError("content changed after approval")
        return g

    def _duplicate_reason(self, item_id: str, item: dict, events: list[dict]) -> str:
        """Legacy duplicate guard: per person per ET day, then per recipient over 30 days.

        Block reasons match the legacy ledger: a second email to the same person on the same
        America/Detroit day; or, within 30 days, the same recipient with a near-identical subject
        (recipient+subject) or the same normalized body (body-hash). A reply (Re:/Fwd:, reply or
        thread_id set) may follow up with a new body but may not resend the same body; an explicit
        threaded reply (reply or thread_id) may also go out the same day. A prior send with the same
        message_id blocks at any age (message-id). Sends later marked bounced or failed do not count.
        Unreadable prior sends fail closed.
        """
        recipients = _recipient_set(item.get("to", ""))
        want_mid = _message_id(item)
        if not recipients and not want_mid:
            return ""
        now = util.now().astimezone(ET)
        window_start = now - dt.timedelta(days=DUPLICATE_WINDOW_DAYS)
        subject = _normalize_subject(item.get("subject", ""))
        digest = _body_hash(item.get("body"))
        reply = _is_reply(item)
        undelivered = {e.get("item") for e in events if e.get("event") in UNDELIVERED_EVENTS}
        recent = []
        for sent in events:
            if (sent.get("event") != "sent" or sent.get("item") == item_id
                    or sent.get("item") in undelivered):
                continue
            try:
                sent_at = util.parse_iso(sent["at"]).astimezone(ET)
            except (KeyError, TypeError, ValueError) as exc:
                raise ApprovalError("sent ledger event has an invalid timestamp") from exc
            try:
                prior = self.get(sent["item"]).get("item", {})
            except (KeyError, ApprovalError) as exc:
                raise ApprovalError("sent ledger event refers to an unknown item") from exc
            prior_mids = {_message_id(sent.get("proof") if isinstance(sent.get("proof"), dict) else None),
                          _message_id(prior)} - {""}
            if want_mid and want_mid in prior_mids:  # legacy: any age, any recipient
                return "duplicate-blocked: message-id %s %s" % (sent_at.strftime("%Y-%m-%d %H:%M"),
                                                                 want_mid)
            if sent_at < window_start:
                continue
            overlap = recipients & _recipient_set(prior.get("to", ""))
            if overlap:
                recent.append((sent_at, sorted(overlap)[0], prior))
        if not _is_threaded(item):
            for sent_at, address, _ in recent:
                if sent_at.date() == now.date():
                    return "same-person second email the same day: %s" % address
        for sent_at, address, prior in recent:
            when = sent_at.strftime("%Y-%m-%d %H:%M")
            if digest and digest == _body_hash(prior.get("body")):
                return "duplicate-blocked: body-hash %s %s" % (when, address)
            if not reply and _subjects_near(subject, _normalize_subject(prior.get("subject", ""))):
                return "duplicate-blocked: recipient+subject %s %s" % (when, address)
        return ""

    def record_sent(self, item_id: str, approval_id: str, proof: dict) -> None:
        if not proof:
            raise ApprovalError("send returned no proof; not recording as sent")
        util.append_jsonl(self.ledger, {"event": "sent", "item": item_id, "approval_id": approval_id,
                                        "proof": proof, "at": util.iso()})

    def record_undelivered(self, item_id: str, event: str = "bounced", detail: str = "") -> None:
        """Mark a recorded send as bounced or failed so the duplicate guard stops counting it."""
        if event not in UNDELIVERED_EVENTS:
            raise ApprovalError("undelivered event must be one of %s" % sorted(UNDELIVERED_EVENTS))
        self.get(item_id)
        util.append_jsonl(self.ledger, {"event": event, "item": item_id, "detail": detail,
                                        "at": util.iso()})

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
