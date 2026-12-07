#!/usr/bin/env python3
"""Rate cap and pending queue for Slack posts (Rodney t1485u).

Routine updates wait for a morning (8:00 AM ET) or evening (6:00 PM ET)
digest, at most two per channel per day. Empty and duplicate payloads are
suppressed. Immediate posts are only for genuine exceptions that need
Rodney now (a verification code, a same-day deadline, or a similar
time-critical ask).
"""
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import re
from pathlib import Path
from typing import Callable

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/Detroit")
except Exception:  # pragma: no cover - macOS always has zoneinfo on 3.11+
    ET = dt.timezone(dt.timedelta(hours=-5))

DIGEST_HOURS = (8, 18)
MAX_DIGESTS_PER_CHANNEL_PER_DAY = 2
MAX_EXCEPTIONS_PER_CHANNEL_PER_DAY = 4
MAX_BULLETS = 5
MAX_LINES = 6
STATE_NAME = "slack-rate.json"

EXCEPTION_RE = re.compile(
    r"(?i)("
    r"\b(2fa|otp)\b"
    r"|one[ -]?time (code|password)"
    r"|confirmation code"
    r"|verification code"
    r"|email verification"
    r"|security check"
    r"|login code"
    r"|\b(past due|overdue)\b"
    r"|due (today|tonight)"
    r"|expires? (today|tonight|in \d+\s*(hour|min))"
    r"|deadline today"
    r"|minimum payment"
    r"|\b(interview|recruiter screen|phone screen)\b.{0,40}\b(today|tonight|in \d+\s*(hour|min))"
    r"|\btoday\b.{0,40}\b(interview|recruiter screen|phone screen|payment|deadline)\b"
    r")"
)


def aware(now: dt.datetime | None = None) -> dt.datetime:
    if now is None:
        now = dt.datetime.now(ET)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=ET)
    else:
        now = now.astimezone(ET)
    return now


def slot_id(now: dt.datetime, hour: int) -> str:
    now = aware(now)
    if hour == DIGEST_HOURS[0]:
        label = "morning"
    elif hour == DIGEST_HOURS[1]:
        label = "evening"
    else:
        label = "%02d" % hour
    return "%s-%s" % (now.date().isoformat(), label)


def due_slot(now: dt.datetime | None = None) -> str | None:
    """Most recent digest slot already due today, or None before the morning slot."""
    now = aware(now)
    due = None
    for hour in DIGEST_HOURS:
        if (now.hour, now.minute, now.second, now.microsecond) >= (hour, 0, 0, 0):
            due = slot_id(now, hour)
    return due


def day_key(now: dt.datetime | None = None) -> str:
    return aware(now).date().isoformat()


def state_path(queue: Path) -> Path:
    return Path(queue) / "state" / STATE_NAME


def lock_path(queue: Path) -> Path:
    return Path(queue) / "state" / "slack-rate.lock"


def load_state(queue: Path) -> dict:
    path = state_path(queue)
    if not path.is_file():
        return {"channels": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"channels": {}}
    if not isinstance(data, dict):
        return {"channels": {}}
    data.setdefault("channels", {})
    return data


def save_state(queue: Path, data: dict) -> None:
    path = state_path(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _channel(state: dict, channel: str) -> dict:
    channels = state.setdefault("channels", {})
    row = channels.setdefault(channel, {})
    row.setdefault("pending", [])
    row.setdefault("posted_slots", [])
    row.setdefault("exceptions", {})
    row.setdefault("seen_ids", [])
    return row


def is_exception(text: str, channel: str | None = None) -> bool:
    """True only for a time-critical ask that should not wait for a digest."""
    return bool(EXCEPTION_RE.search(text or ""))


def item_id(item: dict, channel: str) -> str:
    raw = item.get("id")
    if raw:
        return str(raw)
    text = (item.get("text") or json.dumps(item, sort_keys=True, default=str)).encode("utf-8")
    return hashlib.sha1(b"%s\x1f%s" % (channel.encode(), text)).hexdigest()[:16]


def _dedupe_key(item: dict) -> str:
    if item.get("id"):
        return "id:%s" % item["id"]
    return "text:%s" % (item.get("text") or json.dumps(item, sort_keys=True, default=str))


def acquire_lock(queue: Path):
    path = lock_path(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = path.open("a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX)
    except OSError:
        fh.close()
        return None
    return fh


def enqueue_items(queue: Path, channel: str, items: list[dict], now: dt.datetime | None = None) -> int:
    """Append new items to the channel's pending digest. Returns how many were added."""
    added = 0
    if channel in ("needs-rodney", "#needs-rodney"):  # Dec 5 2026 t2337u: handbacks need escalation proof
        try:
            import escalation_gate
            kept = []
            for it in items or []:
                txt = it.get("text", "") if isinstance(it, dict) else ""
                v = escalation_gate.check_outbound(queue, "needs-rodney", txt, escalation=(it.get("escalation") if isinstance(it, dict) else None),
                                                   task=(it.get("task", "") if isinstance(it, dict) else ""))
                if v.allowed:
                    kept.append(it)
            items = kept
        except Exception:  # noqa: BLE001 - gate trouble must not drop system alerts
            pass
    lock = acquire_lock(queue)
    if lock is None:
        return 0
    try:
        state = load_state(queue)
        row = _channel(state, channel)
        seen = set(row["seen_ids"])
        pending_keys = {_dedupe_key(it) for it in row["pending"] if isinstance(it, dict)}
        for raw in items or []:
            if not isinstance(raw, dict):
                continue
            item = dict(raw)
            item["id"] = item_id(item, channel)
            key = _dedupe_key(item)
            if item["id"] in seen or key in pending_keys:
                continue
            row["pending"].append(item)
            row["seen_ids"].append(item["id"])
            seen.add(item["id"])
            pending_keys.add(key)
            added += 1
        # Bound seen-id memory so the file cannot grow without limit.
        if len(row["seen_ids"]) > 8000:
            row["seen_ids"] = row["seen_ids"][-4000:]
        save_state(queue, state)
        return added
    finally:
        lock.close()


def pending_items(queue: Path, channel: str) -> list[dict]:
    state = load_state(queue)
    return list(_channel(state, channel)["pending"])


def can_flush_digest(queue: Path, channel: str, now: dt.datetime | None = None) -> tuple[bool, str]:
    now = aware(now)
    slot = due_slot(now)
    if not slot:
        return False, "before-morning-slot"
    state = load_state(queue)
    row = _channel(state, channel)
    if slot in row["posted_slots"]:
        return False, "slot-already-posted"
    today = day_key(now)
    posted_today = [s for s in row["posted_slots"] if s.startswith(today + "-")]
    if len(posted_today) >= MAX_DIGESTS_PER_CHANNEL_PER_DAY:
        return False, "daily-digest-cap"
    if not row["pending"]:
        return False, "nothing-pending"
    return True, slot


def can_post_exception(queue: Path, channel: str, now: dt.datetime | None = None) -> tuple[bool, str]:
    now = aware(now)
    today = day_key(now)
    state = load_state(queue)
    row = _channel(state, channel)
    used = int((row["exceptions"] or {}).get(today) or 0)
    if used >= MAX_EXCEPTIONS_PER_CHANNEL_PER_DAY:
        return False, "daily-exception-cap"
    return True, "ok"


def record_digest_slot(queue: Path, channel: str, slot: str, posted_ids: list[str]) -> None:
    lock = acquire_lock(queue)
    if lock is None:
        return
    try:
        state = load_state(queue)
        row = _channel(state, channel)
        if slot not in row["posted_slots"]:
            row["posted_slots"].append(slot)
        posted = set(posted_ids)
        row["pending"] = [it for it in row["pending"] if it.get("id") not in posted]
        save_state(queue, state)
    finally:
        lock.close()


def record_exception(queue: Path, channel: str, now: dt.datetime | None = None) -> None:
    now = aware(now)
    today = day_key(now)
    lock = acquire_lock(queue)
    if lock is None:
        return
    try:
        state = load_state(queue)
        row = _channel(state, channel)
        row["exceptions"][today] = int(row["exceptions"].get(today) or 0) + 1
        save_state(queue, state)
    finally:
        lock.close()


def format_pending(channel: str, items: list[dict], now: dt.datetime | None = None) -> str | None:
    """Render a compact digest for a channel, or None if there is nothing to say."""
    import slack_format

    if not items:
        return None
    now = aware(now)
    if channel == "ci-and-prs":
        structured = [it for it in items if it.get("kind") or it.get("result")]
        if structured:
            return slack_format.format_ci_digest(structured, now=now)
        bullets = [_item_text(it) for it in items]
        return slack_format.compose("CI and PRs %s" % slack_format.format_et_clock(now), bullets=bullets)
    if channel == "alerts":
        events = []
        for it in filter_alert_noise(items):
            if it.get("bucket") or it.get("key") or it.get("status"):
                events.append(it)
            else:
                events.append({"bucket": "postmortems", "key": it.get("id") or "", "status": "info", "text": _item_text(it)})
        return slack_format.format_alerts_digest(events, now=now)
    # needs-rodney and anything else: a short "waiting on you" digest.
    bullets = []
    for it in items:
        text = slack_format.second_person(_item_text(it))
        if text:
            bullets.append(text)
    if not bullets:
        return None
    rendered = slack_format.format_needs_digest(bullets, now=now)
    try:
        import constraints
        line = constraints.summary(Path(__file__).resolve().parents[1])
        if line and line != "Constraints: not measured":
            rendered = (rendered + "\n" + line)[:1800]
    except Exception:
        pass
    return rendered


IDLE_NOISE_RE = re.compile(r"idle[ _-]?agents?", re.I)


def filter_alert_noise(items: list[dict]) -> list[dict]:
    """COS-287 (Dec 4 2026): #alerts posts only new or changed bottlenecks.
    Drops idle-agent lines and collapses repeats of the same key to its latest status."""
    latest = {}
    order = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        key = str(it.get("key") or "")
        if IDLE_NOISE_RE.search(key) or IDLE_NOISE_RE.search(_item_text(it).split("\n")[0]):
            continue
        k = key or _item_text(it)
        if k not in latest:
            order.append(k)
        latest[k] = it
    return [latest[k] for k in order]


def _item_text(item: dict) -> str:
    return (item.get("text") or item.get("step") or item.get("question") or "").strip()


def preview_flush(queue: Path, channel: str, now: dt.datetime | None = None,
                  extra: list[dict] | None = None) -> str | None:
    """Return the digest that would post now, without writing state."""
    now = aware(now)
    items = list(pending_items(queue, channel))
    for raw in extra or []:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        item["id"] = item_id(item, channel)
        if all(_dedupe_key(item) != _dedupe_key(it) for it in items):
            items.append(item)
    if not items:
        return None
    # Pretend this slot is available by checking posted_slots only.
    slot = due_slot(now)
    if not slot:
        return None
    state = load_state(queue)
    row = _channel(state, channel)
    if slot in row["posted_slots"]:
        return None
    today = day_key(now)
    posted_today = [s for s in row["posted_slots"] if s.startswith(today + "-")]
    if len(posted_today) >= MAX_DIGESTS_PER_CHANNEL_PER_DAY:
        return None
    return format_pending(channel, items, now=now)


def flush_due(queue: Path, now: dt.datetime | None = None,
              poster: Callable[..., int] | None = None,
              channels: list[str] | None = None) -> dict:
    """Post at most one due digest per named channel. Returns {channel: text} for sends."""
    import slack_post

    now = aware(now)
    sent: dict[str, str] = {}
    errors: dict[str, str] = {}
    names = channels or ["needs-rodney", "alerts", "ci-and-prs"]
    deliver = poster or slack_post.post
    for channel in names:
        ok, reason = can_flush_digest(queue, channel, now=now)
        if not ok:
            continue
        items = pending_items(queue, channel)
        text = format_pending(channel, items, now=now)
        if not text:
            # Nothing readable; drop empty pending so we do not retry forever.
            record_digest_slot(queue, channel, reason, [it.get("id") for it in items if it.get("id")])
            continue
        try:
            deliver(channel, text)
        except Exception as exc:  # noqa: BLE001 - caller decides how to surface this
            errors[channel] = str(exc)
            continue
        record_digest_slot(queue, channel, reason, [it.get("id") for it in items if it.get("id")])
        sent[channel] = text
    if errors:
        sent["_errors"] = errors  # type: ignore[assignment]
    return sent


def submit(channel: str, text: str, queue: Path | None = None, now: dt.datetime | None = None,
           urgent: bool = False, env_path: Path | None = None, poster: Callable[..., int] | None = None,
           item: dict | None = None) -> dict:
    """Queue a message, or post immediately when it is a genuine exception.

    Routine text waits for the next digest. Returns a status dict and never
    raises on a mere hold.
    """
    import slack_post

    name = slack_post.normalize_channel(channel)
    q = Path(queue) if queue else Path(slack_post._state_dir() or (Path.home() / "agent-queue" / "state")).parent
    now = aware(now)
    payload = dict(item or {})
    payload["text"] = (text or payload.get("text") or "").strip()
    if not payload["text"]:
        return {"status": "empty", "posted": False, "channel": name}
    if urgent or is_exception(payload["text"], name):
        allowed, why = can_post_exception(q, name, now=now)
        if allowed:
            deliver = poster or slack_post.post
            deliver(name, payload["text"], **({"env_path": env_path} if env_path and deliver is slack_post.post else {}))
            record_exception(q, name, now=now)
            return {"status": "posted-exception", "posted": True, "channel": name}
        # Over the exception cap: fall through and hold for the next digest.
        payload["_held_reason"] = why
    enqueue_items(q, name, [payload], now=now)
    sent = flush_due(q, now=now, poster=poster, channels=[name])
    if name in sent:
        return {"status": "posted-digest", "posted": True, "channel": name, "text": sent[name]}
    return {"status": "queued", "posted": False, "channel": name}
