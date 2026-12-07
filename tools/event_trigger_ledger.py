#!/usr/bin/env python3
"""Durable, idempotent event-trigger ledger for hybrid (event + scheduled) routines (Rodney t1817u, Dec 1 2026).

Rodney t1817u: "event-driven responsiveness combined with scheduled completeness and recovery ... make all
processing idempotent, with bounded retries and durable event tracking ... verify actual outcomes, not merely
that an event triggered a routine ... detect missed events, failed triggers, stale data, and incomplete
executions through scheduled reconciliation." This is the Mini-side support layer for event-triggered Grok
routines (pilot #1: incoming Gmail replies). It adds no listener and no platform: a native routine trigger
calls `claim` before acting and `complete`/`fail` after, and the existing 30-minute completeness audit calls
`reconcile` (det_event_triggers) so anything the trigger misses is caught by the scheduled path.

Ledger: state/event-trigger-ledger.jsonl, append-only, one full snapshot per line, last line per key wins.
Lock: state/event-trigger-ledger.jsonl.lock (fcntl). Last reconcile: state/event-trigger-reconcile.json.
Reflexion: failures, exhausted retries, recoveries and missed events are recorded through
tools/postmortem.py (record_recovery_loop + bump_metric), never a new store.

CLI (exit 0 = proceed/ok, 2 = skip (already processed / in progress), 3 = blocked (retries exhausted),
4 = rejected (bad outcome/evidence/not claimed)). Every command prints one JSON object.
  event_trigger_ledger.py start-pilot --source gmail --pilot gmail-reply
  event_trigger_ledger.py claim --source gmail --event-id <messageId> --thread-id <threadId> --pilot gmail-reply
                                [--max-retries 3] [--received-at <ISO|epoch-ms>] [--lease-min 15]
  event_trigger_ledger.py complete --source gmail --event-id <messageId> --outcome verified_sent \
                                   --evidence <sentMessageId|note> [--latency-sec 42.0]
  event_trigger_ledger.py fail --source gmail --event-id <messageId> --error "<reason>"
  event_trigger_ledger.py reconcile --source gmail [--since-hours 48] [--grace-min 20] [--record]
  event_trigger_ledger.py status --source gmail --event-id <messageId>
  event_trigger_ledger.py stop-pilot --source gmail --pilot gmail-reply      (rollback: reconcile stops flagging)
Rollback: stop-pilot (or disable the routine trigger). Scheduled email_reply_sla / outreach-reply-watch are
untouched by this module, so the previous behaviour is always still running.
Stdlib only, Python 3.9.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import fcntl
import json
import os
import re
import statistics
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
TOOLS = Path(__file__).resolve().parent
QUEUE_DEFAULT = Path(os.environ.get("AQ_ROOT", str(Path.home() / "agent-queue")))
LEDGER_REL = Path("state") / "event-trigger-ledger.jsonl"
RECON_REL = Path("state") / "event-trigger-reconcile.json"
OUTCOMES = {"verified_sent", "drafted", "escalated", "skipped_noise", "skipped_own_mail"}
NEEDS_EVIDENCE = {"verified_sent", "drafted", "escalated"}
DEFAULT_MAX_RETRIES = 3
MAX_RECEIPT_AGE_SEC = 7 * 86400  # t1819u: receipt older than this (or in the future) is a bad timestamp
DEFAULT_LEASE_MIN = 15
ESCALATED_OPEN_H = 2.0  # t1916u: "escalated" is not closure; still unanswered after 2 h is a finding
SENT_VERIFY_GRACE_H = 6.0  # connector-asserted sends must appear in the Mini sent index within this window
GMAIL_STALE_H = 3.0
BAD_SENT_STATUS = {"invalid-not-in-sent", "voided", "cancelled", "bounced", "pending"}
MSGID_RE = re.compile(r"^[0-9a-f]{12,20}$")
EXIT = {"CLAIMED": 0, "OK": 0, "ALREADY_PROCESSED": 2, "IN_PROGRESS": 2, "MAX_RETRIES_EXCEEDED": 3,
        "REJECTED": 4, "NOT_CLAIMED": 4}


# ----------------------------------------------------------------------------------------------- basics
def now_ts() -> float:
    return time.time()


def iso(ts: float | None) -> str:
    return "" if ts is None else dt.datetime.fromtimestamp(float(ts), ET).isoformat(timespec="seconds")


def parse_when(text) -> float | None:
    """ISO 8601, 'YYYY-MM-DD HH:MM[:SS] ET', epoch seconds or Gmail internalDate (epoch ms)."""
    if text is None or text == "":
        return None
    s = str(text).strip()
    if re.fullmatch(r"\d{9,13}(\.\d+)?", s):
        v = float(s)
        return v / 1000.0 if v > 1e11 else v
    s2 = s.replace(" ET", "").replace("Z", "+00:00")
    for cand in (s2, s2.replace(" ", "T", 1)):
        try:
            d = dt.datetime.fromisoformat(cand)
            if d.tzinfo is None:
                d = d.replace(tzinfo=ET)
            return d.timestamp()
        except ValueError:
            continue
    return None


def ledger_path(queue=None) -> Path:
    if os.environ.get("ETL_PATH"):
        return Path(os.environ["ETL_PATH"])
    return Path(queue or QUEUE_DEFAULT) / LEDGER_REL


def _lock(queue=None):
    p = ledger_path(queue)
    p.parent.mkdir(parents=True, exist_ok=True)
    fh = open(str(p) + ".lock", "a+")
    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
    return fh


def _unlock(fh) -> None:
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()


def ekey(source: str, event_id: str) -> str:
    return f"{source.strip().lower()}:{event_id.strip()}"


def load(queue=None) -> dict:
    """key -> latest snapshot. Corrupt lines are skipped (never lose the rest of the ledger)."""
    out = {}
    p = ledger_path(queue)
    if not p.exists():
        return out
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("key"):
            out[obj["key"]] = obj
    return out


def _append(obj: dict, queue=None) -> dict:
    obj = dict(obj)
    obj["ts"] = iso(now_ts())
    p = ledger_path(queue)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(obj, sort_keys=True, default=str) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return obj


# ----------------------------------------------------------------------------------------------- reflexion
def _pm():
    sys.path.insert(0, str(TOOLS))
    import postmortem as pm  # noqa: E402
    return pm


def _reflect(queue, *, outcome: str, pilot: str, source: str, evidence: str, situation: str) -> dict | None:
    """Record a trigger success/failure as a Reflexion recovery loop. Never raises."""
    if os.environ.get("ETL_NO_REFLEXION") == "1":
        return None
    try:
        return _pm().record_recovery_loop(route=f"event-trigger:{pilot or source}", outcome=outcome, evidence=evidence[:300],
                                          situation=situation, component="event-trigger", tool="event_trigger_ledger.py",
                                          queue=queue, refresh_digest=False)
    except Exception:  # noqa: BLE001
        return None


def _metric(queue, name: str, key: str, detail: str) -> None:
    if os.environ.get("ETL_NO_REFLEXION") == "1":
        return
    try:
        _pm().bump_metric(name, key=key, detail=detail, queue=queue)
    except Exception:  # noqa: BLE001
        pass


# ----------------------------------------------------------------------------------------------- commands
def start_pilot(source: str, pilot: str, queue=None, now: float | None = None) -> dict:
    fh = _lock(queue)
    try:
        key = f"pilot:{source}:{pilot}"
        cur = load(queue).get(key)
        if cur and cur.get("active"):
            return {"status": "OK", "note": "already active", **cur}
        return {"status": "OK", **_append({"key": key, "op": "pilot_start", "source": source, "pilot": pilot,
                                           "active": True, "started_at": iso(now or now_ts())}, queue)}
    finally:
        _unlock(fh)


def stop_pilot(source: str, pilot: str, queue=None, now: float | None = None) -> dict:
    fh = _lock(queue)
    try:
        key = f"pilot:{source}:{pilot}"
        cur = dict(load(queue).get(key) or {"key": key, "source": source, "pilot": pilot})
        cur.update(op="pilot_stop", active=False, stopped_at=iso(now or now_ts()))
        return {"status": "OK", **_append(cur, queue)}
    finally:
        _unlock(fh)


def active_pilots(source: str, queue=None) -> list[dict]:
    return [v for k, v in load(queue).items() if k.startswith(f"pilot:{source}:") and v.get("active")]


def claim(source: str, event_id: str, thread_id: str = "", pilot: str = "", max_retries: int = DEFAULT_MAX_RETRIES,
          received_at=None, lease_min: float = DEFAULT_LEASE_MIN, queue=None, now: float | None = None) -> dict:
    now = now_ts() if now is None else float(now)
    if not event_id:
        return {"status": "REJECTED", "reason": "event_id required"}
    key = ekey(source, event_id)
    fh = _lock(queue)
    try:
        cur = dict(load(queue).get(key) or {})
        base = cur or {"key": key, "source": source, "event_id": event_id, "thread_id": thread_id, "pilot": pilot,
                       "attempts": 0, "failures": 0, "dup_claims": 0, "errors": [], "first_seen": iso(now)}
        base["max_retries"] = int(cur.get("max_retries") or max_retries)
        if thread_id and not base.get("thread_id"):
            base["thread_id"] = thread_id
        rcv = parse_when(received_at)
        # t1819u (Dec 1 2026): a live Pilot #1 run passed received_at with the wrong year (2025-12-01),
        # giving a 31,536,012 s "latency". Reject implausible receipt times (future, or older than the
        # Gmail 1-day trigger window allows) instead of poisoning latency metrics.
        if rcv and (rcv > now + 300 or now - rcv > MAX_RECEIPT_AGE_SEC):
            base["received_at_rejected"] = str(received_at)[:40]
            rcv = None
        if rcv and not base.get("received_at"):
            base["received_at"] = iso(rcv)
        state = cur.get("state")
        if state == "completed":
            base["dup_claims"] = int(base.get("dup_claims") or 0) + 1
            _append({**base, "op": "dup_claim"}, queue)
            return {"status": "ALREADY_PROCESSED", "key": key, "outcome": base.get("outcome"), "evidence": base.get("evidence")}
        if state == "claimed" and (parse_when(cur.get("lease_until")) or 0) > now:
            base["dup_claims"] = int(base.get("dup_claims") or 0) + 1
            _append({**base, "op": "dup_claim"}, queue)
            return {"status": "IN_PROGRESS", "key": key, "lease_until": cur.get("lease_until")}
        if state == "claimed":  # lease expired with no complete/fail: an incomplete execution counts as a failure
            base["failures"] = int(base.get("failures") or 0) + 1
            base.setdefault("errors", []).append(f"{iso(now)} lease expired without complete/fail")
        if int(base.get("failures") or 0) >= base["max_retries"]:
            first = state != "exhausted"
            base.update(state="exhausted", op="exhausted")
            _append(base, queue)
            if first:
                _metric(queue, "identical_retries_blocked", f"etl:{key}", f"{pilot or source} exhausted {base['failures']} tries")
                _reflect(queue, outcome="failed", pilot=base.get("pilot") or pilot, source=source,
                         evidence=f"{key} exhausted after {base['failures']} failures: {(base.get('errors') or [''])[-1]}",
                         situation=f"{source} event trigger retries exhausted; scheduled reconciliation owns this event")
            return {"status": "MAX_RETRIES_EXCEEDED", "key": key, "failures": base["failures"],
                    "max_retries": base["max_retries"], "errors": (base.get("errors") or [])[-3:]}
        base["attempts"] = int(base.get("attempts") or 0) + 1
        base.update(state="claimed", op="claim", claimed_at=iso(now), lease_until=iso(now + lease_min * 60))
        if not base.get("first_claimed_at"):
            base["first_claimed_at"] = iso(now)
        _append(base, queue)
        return {"status": "CLAIMED", "key": key, "attempt": base["attempts"], "max_retries": base["max_retries"]}
    finally:
        _unlock(fh)


def _sent_rows(queue) -> list[dict]:
    rows = []
    q = Path(queue or QUEUE_DEFAULT)
    for name in ("gmail-sent-index.tsv", "sent-ledger.tsv"):
        p = q / name
        if p.is_file():
            try:
                with p.open(encoding="utf-8", newline="") as fh:
                    rows.extend(csv.DictReader(fh, delimiter="\t"))
            except (OSError, csv.Error):
                continue
    return rows


def verify_sent(queue, event: dict, evidence: str, now: float | None = None) -> tuple[bool, str]:
    """(ok, verification). Rejects the t1816u false-success modes: the evidence is the inbound message id,
    a voided/invalid/cancelled Sent record, or not a Gmail id at all. A send not yet in the Mini sent index is
    'connector-asserted' and re-checked by reconcile after SENT_VERIFY_GRACE_H."""
    ev = (evidence or "").strip()
    if not MSGID_RE.match(ev):
        return False, "evidence is not a Gmail message id"
    if ev == event.get("event_id"):
        return False, "evidence is the INBOUND message id (false sent record, t1816u)"
    rcv = parse_when(event.get("received_at")) or parse_when(event.get("first_claimed_at"))
    tid = event.get("thread_id") or ""
    for r in _sent_rows(queue):
        status = (r.get("status") or "sent").strip().lower()
        if (r.get("gmail_message_id") or "").strip() == ev:
            if status in BAD_SENT_STATUS:
                return False, f"sent record {ev} has status {status}"
            return True, "sent-index:message-id"
    for r in _sent_rows(queue):
        status = (r.get("status") or "sent").strip().lower()
        if tid and (r.get("thread_id") or "").strip() == tid and status == "sent":
            at = parse_when((r.get("sent_at_et") or "").strip())
            if at and (rcv is None or at >= rcv - 120):
                return True, "sent-index:thread-after-inbound"
    return True, "connector-asserted"


def complete(source: str, event_id: str, outcome: str, evidence: str = "", latency_sec=None, queue=None,
             now: float | None = None) -> dict:
    now = now_ts() if now is None else float(now)
    key = ekey(source, event_id)
    outcome = (outcome or "").strip()
    if outcome not in OUTCOMES:
        return {"status": "REJECTED", "key": key, "reason": f"outcome must be one of {sorted(OUTCOMES)}"}
    if outcome in NEEDS_EVIDENCE and not (evidence or "").strip():
        return {"status": "REJECTED", "key": key, "reason": f"{outcome} requires --evidence"}
    fh = _lock(queue)
    try:
        cur = dict(load(queue).get(key) or {})
        if not cur:
            return {"status": "NOT_CLAIMED", "key": key, "reason": "claim the event before completing it"}
        if cur.get("state") == "completed":
            return {"status": "ALREADY_PROCESSED", "key": key, "outcome": cur.get("outcome")}
        verification = "n/a"
        if outcome == "verified_sent":
            ok, verification = verify_sent(queue, cur, evidence, now)
            if not ok:
                cur["failures"] = int(cur.get("failures") or 0) + 1
                cur.setdefault("errors", []).append(f"{iso(now)} rejected verified_sent: {verification}")
                cur.update(state="failed", op="reject")
                _append(cur, queue)
                _reflect(queue, outcome="failed", pilot=cur.get("pilot", ""), source=source,
                         evidence=f"{key}: {verification}",
                         situation=f"{source} event trigger reported a send that failed outcome verification")
                return {"status": "REJECTED", "key": key, "reason": verification, "failures": cur["failures"]}
        lat = None
        try:
            lat = float(latency_sec) if latency_sec not in (None, "") else None
        except (TypeError, ValueError):
            lat = None
        rcv = parse_when(cur.get("received_at"))
        if lat is None and rcv:
            lat = max(0.0, now - rcv)
        if lat is not None and lat > MAX_RECEIPT_AGE_SEC:  # t1819u: implausible, keep out of latency stats
            cur["latency_rejected_sec"] = round(lat, 1)
            lat = None
        prior_failures = int(cur.get("failures") or 0)
        cur.update(state="completed", op="complete", outcome=outcome, evidence=(evidence or "")[:300],
                   verification=verification, completed_at=iso(now),
                   latency_sec=None if lat is None else round(lat, 1))
        _append(cur, queue)
        if prior_failures:
            _metric(queue, "autonomous_recoveries", f"etl:{key}", f"{cur.get('pilot') or source} recovered after {prior_failures}")
            _reflect(queue, outcome="succeeded", pilot=cur.get("pilot", ""), source=source,
                     evidence=f"{key} {outcome} {evidence} after {prior_failures} failed attempt(s)",
                     situation=f"{source} event trigger recovered after failure")
        return {"status": "OK", "key": key, "outcome": outcome, "verification": verification,
                "latency_sec": cur["latency_sec"]}
    finally:
        _unlock(fh)


def fail(source: str, event_id: str, error: str, queue=None, now: float | None = None) -> dict:
    now = now_ts() if now is None else float(now)
    key = ekey(source, event_id)
    fh = _lock(queue)
    try:
        cur = dict(load(queue).get(key) or {})
        if not cur:
            return {"status": "NOT_CLAIMED", "key": key}
        if cur.get("state") == "completed":
            return {"status": "ALREADY_PROCESSED", "key": key}
        cur["failures"] = int(cur.get("failures") or 0) + 1
        cur.setdefault("errors", []).append(f"{iso(now)} {(error or 'unspecified')[:240]}")
        cur["errors"] = cur["errors"][-10:]
        exhausted = cur["failures"] >= int(cur.get("max_retries") or DEFAULT_MAX_RETRIES)
        cur.update(state="exhausted" if exhausted else "failed", op="fail")
        _append(cur, queue)
        _reflect(queue, outcome="failed", pilot=cur.get("pilot", ""), source=source,
                 evidence=f"{key} attempt {cur.get('attempts')}: {error}",
                 situation=f"{source} event trigger execution failed")
        if exhausted:
            _metric(queue, "identical_retries_blocked", f"etl:{key}", f"{cur.get('pilot') or source} exhausted")
        return {"status": "OK", "key": key, "failures": cur["failures"], "retries_left":
                max(0, int(cur.get("max_retries") or DEFAULT_MAX_RETRIES) - cur["failures"]),
                "state": cur["state"]}
    finally:
        _unlock(fh)


# ----------------------------------------------------------------------------------------------- reconcile
AUTO_SUBJ_RE = re.compile(r"(out of (the )?office|automatic reply|auto-?reply|autoreply|away from (the )?office|"
                          r"delivery status notification|undeliverable|verification code|new login)", re.I)

# CA-ce96362c8a: platform notices and venue/marketing mail are not human replies (Twilio 10DLC, ParkMobile promo,
# coworking welcome note were counted as missed trigger events).
AUTO_SENDER_RE = re.compile(r"(^a2p10dlc@|@(?:[\w-]+\.)*(?:twilio|parkmobile)\.(?:com|io)$|@mail\.[\w.-]+$|"
                            r"^(?:no-?reply|donotreply|notifications?|hello|info|support)@|@bamboocowork\.com$)", re.I)


def human_sender(ers, row: dict) -> str:
    """Name of the human counterparty on a Gmail inbound row, or '' for noise. Deliberately does NOT use
    email_reply_sla.row_from_thread: that drops threads we already answered, and reconciliation must see
    every human inbound event, answered or not, to measure trigger coverage."""
    others = ers.other_senders(row)
    if not others:
        return ""
    email = (others[0].get("email") or "").strip()
    subject = row.get("subject") or ""
    if ers.is_transactional(subject, email) or AUTO_SUBJ_RE.search(subject) or AUTO_SENDER_RE.search(email):
        return ""
    name = (others[0].get("name") or "").strip() or email.split("@")[0]
    try:
        if ers.exclusion_reason(name, email, ers.company_from_email(email), subject):
            return ""  # no-contact / excluded: owned by the scheduled path's rules, never a trigger miss
    except Exception:  # noqa: BLE001
        pass
    return name


def gmail_inbound_events(queue, now: float, since_h: float) -> tuple[list[dict], dict]:
    """Human inbound Gmail threads (email_reply_sla filters: transactional, own mail, auto-acks) whose
    latest inbound message is inside the window. Returns (events, freshness)."""
    sys.path.insert(0, str(TOOLS))
    import email_reply_sla as ers  # noqa: E402
    q = Path(queue or QUEUE_DEFAULT)
    nowdt = dt.datetime.fromtimestamp(now, ET)
    inbound, sent = ers.load_gmail_days(q)
    fresh = ers.gmail_freshness(q, nowdt)
    out = []
    for tid, row in inbound.items():
        person = human_sender(ers, row)
        if not person:
            continue
        them = ers.parse_gmail_date(row.get("date") or "")
        if not them or (nowdt - them).total_seconds() > since_h * 3600 or them > nowdt:
            continue
        replied = [t for t in sent.get(tid, []) if t > them]
        out.append({"thread_id": tid, "person": person, "subject": (row.get("subject") or "")[:90],
                    "received_at": them.timestamp(), "replied_at": min(replied).timestamp() if replied else None})
    return out, fresh


def reconcile(source: str = "gmail", queue=None, now: float | None = None, since_h: float = 48.0,
              grace_min: float = 20.0, record: bool = False, events: list[dict] | None = None,
              freshness: dict | None = None) -> dict:
    now = now_ts() if now is None else float(now)
    led = load(queue)
    pilots = active_pilots(source, queue)
    res = {"source": source, "at": iso(now), "pilot_active": bool(pilots), "pilots": [p.get("pilot") for p in pilots]}
    if events is None:
        if source != "gmail":
            res.update(status="unsupported_source")
            return res
        try:
            events, freshness = gmail_inbound_events(queue, now, since_h)
        except Exception as exc:  # noqa: BLE001  missing data is a finding, never zero events
            res.update(status="source_error", error=f"{type(exc).__name__}: {exc}"[:240], findings=[{
                "kind": "source_error", "detail": res.get("error", "")}])
            _save_recon(queue, res)
            return res
    freshness = freshness or {}
    start = min([parse_when(p.get("started_at")) or now for p in pilots] or [now])
    rows = [v for k, v in led.items() if not k.startswith("pilot:") and v.get("source") == source]
    by_thread: dict[str, list[dict]] = {}
    for v in rows:
        by_thread.setdefault(v.get("thread_id") or "", []).append(v)
    matched, missed, incomplete, elsewhere, pending = [], [], [], [], []
    escalated_open = []
    for ev in events:
        rcv = float(ev["received_at"])
        if pilots and rcv < start:
            continue  # before the pilot: not a trigger miss (scheduled path owns history)
        cands = [v for v in by_thread.get(ev["thread_id"], [])
                 if (parse_when(v.get("received_at")) or parse_when(v.get("first_claimed_at")) or 0) >= rcv - 120]
        done = [v for v in cands if v.get("state") == "completed"]
        item = {"thread_id": ev["thread_id"], "person": ev.get("person", ""), "received_at": iso(rcv)}
        if done:
            matched.append({**item, "outcome": done[-1].get("outcome"), "latency_sec": done[-1].get("latency_sec")})
            # t1916u: Person-30 (investor) was "escalated" at 10:03 PM ET Dec 1 and still had no reply 12 h later.
            if (done[-1].get("outcome") in ("escalated", "held", "high-stakes-hold") and not ev.get("replied_at")
                    and now - rcv > ESCALATED_OPEN_H * 3600):
                escalated_open.append({**item, "age_hours": round((now - rcv) / 3600, 1),
                                       "evidence": (done[-1].get("evidence") or "")[:160]})
        elif cands:
            c = cands[-1]
            stuck = c.get("state") in ("failed", "exhausted") or (
                c.get("state") == "claimed" and (parse_when(c.get("lease_until")) or 0) <= now)
            (incomplete if stuck else pending).append({**item, "state": c.get("state"), "failures": c.get("failures"),
                                                       "event_id": c.get("event_id")})
        elif now - rcv < grace_min * 60:
            pending.append({**item, "state": "within_grace"})
        elif ev.get("replied_at"):
            elsewhere.append({**item, "replied_at": iso(ev["replied_at"])})
        else:
            missed.append(item)
    unverified = []
    for v in rows:
        if v.get("state") == "completed" and v.get("outcome") == "verified_sent" and v.get("verification") == "connector-asserted":
            ok, how = verify_sent(queue, v, v.get("evidence", ""), now)
            age_h = (now - (parse_when(v.get("completed_at")) or now)) / 3600
            if how == "connector-asserted" and age_h >= SENT_VERIFY_GRACE_H:
                unverified.append({"key": v["key"], "thread_id": v.get("thread_id"), "evidence": v.get("evidence")})
    attempts = sum(int(v.get("attempts") or 0) for v in rows)
    failures = sum(int(v.get("failures") or 0) for v in rows)
    lats = [float(v["latency_sec"]) for v in rows if v.get("state") == "completed" and v.get("latency_sec") is not None
            and float(v["latency_sec"]) <= MAX_RECEIPT_AGE_SEC]  # t1819u: drop rows written before the guard
    stale = freshness and not freshness.get("fresh", True)
    in_scope = len(matched) + len(missed) + len(incomplete) + len(elsewhere) + len(pending)
    res.update(
        status="ok",
        metrics={"total_events": in_scope, "matched_handled": len(matched), "missed_by_event_trigger": len(missed),
                 "handled_by_scheduled_path": len(elsewhere), "incomplete_executions": len(incomplete),
                 "pending": len(pending), "duplicates_prevented": sum(int(v.get("dup_claims") or 0) for v in rows),
                 "exhausted": sum(1 for v in rows if v.get("state") == "exhausted"), "unverified_sent": len(unverified),
                 "attempts": attempts, "failed_attempts": failures,
                 "failure_rate": round(failures / attempts, 3) if attempts else 0.0,
                 "median_latency_sec": round(statistics.median(lats), 1) if lats else None,
                 "p90_latency_sec": round(sorted(lats)[int(0.9 * (len(lats) - 1))], 1) if lats else None,
                 "coverage": round(len(matched) / (len(matched) + len(missed) + len(elsewhere) + len(incomplete)), 3)
                 if (len(matched) + len(missed) + len(elsewhere) + len(incomplete)) else None},
        freshness=freshness, missed=missed, incomplete=incomplete, handled_by_scheduled_path=elsewhere,
        unverified_sent=unverified, escalated_unanswered=escalated_open)
    res["metrics"]["escalated_unanswered"] = len(escalated_open)
    findings = []
    if stale:
        findings.append({"kind": "stale_source", "detail": f"gmail snapshot not fresh: {json.dumps(freshness)}"})
    if pilots:
        findings += [{"kind": "missed_event", **m} for m in missed]
        findings += [{"kind": "incomplete_execution", **m} for m in incomplete]
        findings += [{"kind": "unverified_sent", **m} for m in unverified]
    findings += [{"kind": "escalated_unanswered", **m} for m in escalated_open]
    res["findings"] = findings
    if record and pilots:
        for m in missed:
            _metric(queue, "missed_discovered", f"etl-missed:{source}:{m['thread_id']}:{m['received_at']}",
                    f"event trigger missed {m['person']} {m['thread_id']}")
        prev = _load_recon(queue).get("reflected_missed") or []
        new_missed = [m for m in missed if f"{m['thread_id']}@{m['received_at']}" not in prev]
        if new_missed:  # one Reflexion loop per newly discovered miss, not one per 30-minute scan
            _reflect(queue, outcome="failed", pilot=",".join(res["pilots"]), source=source,
                     evidence=f"reconcile found {len(new_missed)} new missed: " + ", ".join(m["thread_id"] for m in new_missed[:5]),
                     situation=f"{source} event trigger missed inbound events; scheduled reconciliation caught them")
        res["reflected_missed"] = sorted(set(prev) | {f"{m['thread_id']}@{m['received_at']}" for m in missed})[-500:]
        res["new_missed"] = len(new_missed)
    res.setdefault("reflected_missed", _load_recon(queue).get("reflected_missed") or [])
    _save_recon(queue, res)
    return res


def _load_recon(queue) -> dict:
    try:
        return json.loads((Path(queue or QUEUE_DEFAULT) / RECON_REL).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_recon(queue, res: dict) -> None:
    try:
        p = Path(queue or QUEUE_DEFAULT) / RECON_REL
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(res, indent=1, default=str) + "\n", encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass


# ----------------------------------------------------------------------------------------------- CLI
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--queue", default=str(QUEUE_DEFAULT))
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("start-pilot", "stop-pilot"):
        s = sub.add_parser(name); s.add_argument("--source", required=True); s.add_argument("--pilot", required=True)
    c = sub.add_parser("claim")
    c.add_argument("--source", required=True); c.add_argument("--event-id", required=True)
    c.add_argument("--thread-id", default=""); c.add_argument("--pilot", default="")
    c.add_argument("--max-retries", type=int, default=DEFAULT_MAX_RETRIES); c.add_argument("--received-at", default="")
    c.add_argument("--lease-min", type=float, default=DEFAULT_LEASE_MIN)
    d = sub.add_parser("complete")
    d.add_argument("--source", required=True); d.add_argument("--event-id", required=True)
    d.add_argument("--outcome", required=True); d.add_argument("--evidence", default="")
    d.add_argument("--latency-sec", default=None)
    f = sub.add_parser("fail")
    f.add_argument("--source", required=True); f.add_argument("--event-id", required=True); f.add_argument("--error", required=True)
    r = sub.add_parser("reconcile")
    r.add_argument("--source", default="gmail"); r.add_argument("--since-hours", type=float, default=48.0)
    r.add_argument("--grace-min", type=float, default=20.0); r.add_argument("--record", action="store_true")
    st = sub.add_parser("status"); st.add_argument("--source", required=True); st.add_argument("--event-id", required=True)
    a = ap.parse_args(argv)
    q = Path(a.queue)
    if a.cmd == "start-pilot":
        out = start_pilot(a.source, a.pilot, q)
    elif a.cmd == "stop-pilot":
        out = stop_pilot(a.source, a.pilot, q)
    elif a.cmd == "claim":
        out = claim(a.source, a.event_id, a.thread_id, a.pilot, a.max_retries, a.received_at or None, a.lease_min, q)
    elif a.cmd == "complete":
        out = complete(a.source, a.event_id, a.outcome, a.evidence, a.latency_sec, q)
    elif a.cmd == "fail":
        out = fail(a.source, a.event_id, a.error, q)
    elif a.cmd == "reconcile":
        out = reconcile(a.source, q, since_h=a.since_hours, grace_min=a.grace_min, record=a.record)
        print(json.dumps(out, indent=1, default=str))
        return 0 if out.get("status") == "ok" and not out.get("findings") else 1
    else:
        cur = load(q).get(ekey(a.source, a.event_id))
        out = {"status": "OK" if cur else "NOT_FOUND", **(cur or {})}
    print(json.dumps(out, default=str))
    return EXIT.get(out.get("status", "OK"), 0)


if __name__ == "__main__":
    sys.exit(main())
