#!/usr/bin/env python3
"""Watch postmortems and ALERT flags, and post changes to #alerts.

Holds new or changed postmortems and ALERT flags for a morning (8:00 AM ET)
or evening (6:00 PM ET) digest, at most two per day. Dedupes alert posts by type plus
status, not every repeat ESCALATIONS.md line. The first run seeds state
silently and never re-posts on restart.

Usage:
  python3 tools/slack_alerts_watch.py [--queue DIR] [--dry-run] [--seed-only]
"""
from __future__ import annotations

import argparse
import fcntl
import json
import re
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
import slack_post
import slack_format
import slack_rate

ALERT_NAME_RE = re.compile(r"\b(ALERT-[A-Z0-9-]+)\b")
# watchdog-cleared-false is an agent label, not a clear event.
CLEAR_RE = re.compile(r"flag cleared|alert flag cleared|\bnow cleared\b", re.I)


def _queue_default() -> Path:
    return Path.home() / "agent-queue"


def state_path(queue: Path) -> Path:
    return Path(queue) / "state" / "slack-alerts-watch.json"


def load_state(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def acquire_lock(queue: Path):
    lock_path = Path(queue) / "state" / "slack-alerts-watch.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = lock_path.open("a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def load_postmortems(path: Path) -> dict:
    """Return the latest record for each postmortem id."""
    latest = {}
    if not path.is_file():
        return latest
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return latest
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        pid = str(obj.get("id") or "").strip()
        if pid:
            latest[pid] = obj
    return latest


def _symptom_from_flag(queue: Path, kind: str) -> str:
    txt = Path(queue) / f"{kind}.txt"
    if txt.is_file():
        try:
            lines = [ln.strip() for ln in txt.read_text(encoding="utf-8").splitlines() if ln.strip()]
        except OSError:
            lines = []
        # Second line is the reason; first is the stamp/title.
        if len(lines) >= 2:
            return lines[1]
        if lines:
            return lines[0]
    flag = Path(queue) / f"{kind}.flag"
    if flag.is_file():
        try:
            parts = flag.read_text(encoding="utf-8").strip().split("\t")
        except OSError:
            parts = []
        if len(parts) >= 3:
            return parts[2].strip()
        if parts:
            return parts[-1].strip()
    return ""


def _parse_escalation_line(line: str):
    match = ALERT_NAME_RE.search(line)
    if not match:
        return None
    kind = match.group(1)
    # Ignore filename-only mentions that are not the issue field when possible.
    status = "cleared" if CLEAR_RE.search(line) else "open"
    parts = [p.strip() for p in line.split("|")]
    symptom = ""
    for part in parts:
        if part.startswith("ALERT-"):
            continue
        if re.match(r"^\d{4}-\d{2}-\d{2}\b", part):
            continue
        if part.startswith("watchdog"):
            continue
        if "flag written" in part.lower():
            continue
        if part:
            symptom = part
            break
    return kind, status, symptom


def collect_escalation_symptoms(queue: Path) -> dict:
    """Last seen symptom per ALERT type from ESCALATIONS.md (open or cleared)."""
    path = Path(queue) / "ESCALATIONS.md"
    found = {}
    if not path.is_file():
        return found
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return found
    for line in raw.splitlines():
        parsed = _parse_escalation_line(line)
        if not parsed:
            continue
        kind, _status, symptom = parsed
        if symptom:
            found[kind] = symptom
    return found


def live_alert_kinds(queue: Path) -> set:
    kinds = set()
    for flag in Path(queue).glob("ALERT-*.flag"):
        if flag.name.endswith(".flag.cleared"):
            continue
        kinds.add(flag.name[:-5] if flag.name.endswith(".flag") else flag.stem)
    return kinds


def cleared_alert_kinds(queue: Path) -> set:
    kinds = set()
    for flag in Path(queue).glob("ALERT-*.flag.cleared"):
        name = flag.name
        if name.endswith(".flag.cleared"):
            kinds.add(name[: -len(".flag.cleared")])
    return kinds


def collect_alert_states(queue: Path) -> dict:
    """Current ALERT type -> {status, symptom}. Live flags are the source of truth."""
    symptoms = collect_escalation_symptoms(queue)
    live = live_alert_kinds(queue)
    cleared = cleared_alert_kinds(queue)
    states = {}
    for kind in sorted(live | cleared | set(symptoms)):
        if kind in live:
            status = "open"
        else:
            status = "cleared"
        symptom = _symptom_from_flag(queue, kind) or symptoms.get(kind) or kind
        states[kind] = {"status": status, "symptom": symptom}
    return states


def format_postmortem(entry: dict) -> str:
    pid = entry.get("id") or "PM"
    status = (entry.get("status") or "open").strip()
    symptom = (entry.get("symptom") or "").strip()
    fix = (entry.get("fix") or "").strip()
    line = f"{pid} {status}: {symptom}".strip()
    if status.lower() in {"resolved", "cleared", "closed"} and fix:
        return line + f"\nFix: {fix}"
    return line


def format_alert(kind: str, info: dict) -> str:
    status = info.get("status") or "open"
    symptom = (info.get("symptom") or "").strip()
    if status == "cleared":
        if symptom and symptom != kind:
            return f"{kind} cleared.\n{symptom}"
        return f"{kind} cleared."
    return f"{kind} open: {symptom}".strip()


def plan_posts(queue: Path, state: dict) -> tuple[list, dict]:
    """Return (events, new_state). First run seeds silently.

    Each event is {bucket, key, status, text}.
    """
    events = []
    new_state = {
        "seeded": True,
        "postmortems": dict(state.get("postmortems") or {}),
        "alerts": dict(state.get("alerts") or {}),
    }
    seeded = bool(state.get("seeded"))

    current_pm = load_postmortems(Path(queue) / "state" / "postmortems.jsonl")
    prev_pm = state.get("postmortems") or {}
    if not seeded:
        new_state["postmortems"] = {pid: (obj.get("status") or "") for pid, obj in current_pm.items()}
    else:
        for pid, obj in current_pm.items():
            status = obj.get("status") or ""
            if prev_pm.get(pid) != status:
                events.append({
                    "bucket": "postmortems",
                    "key": pid,
                    "status": status,
                    "text": format_postmortem(obj),
                })
            new_state["postmortems"][pid] = status

    current_alerts = collect_alert_states(queue)
    prev_alerts = state.get("alerts") or {}
    if not seeded:
        new_state["alerts"] = {kind: info["status"] for kind, info in current_alerts.items()}
    else:
        kinds = set(current_alerts) | set(prev_alerts)
        for kind in sorted(kinds):
            if kind in current_alerts:
                status = current_alerts[kind]["status"]
                info = current_alerts[kind]
            else:
                # A previously open type with no current record is treated as cleared.
                status = "cleared"
                info = {"status": "cleared", "symptom": ""}
            if prev_alerts.get(kind) != status:
                events.append({
                    "bucket": "alerts",
                    "key": kind,
                    "status": status,
                    "text": format_alert(kind, info),
                })
            new_state["alerts"][kind] = status
    return events, new_state


CARD_GRACE_MIN = 10


def _card_log(queue: Path, detail: str, now=None) -> None:
    import datetime as _dt
    from zoneinfo import ZoneInfo
    ts = (now or _dt.datetime.now(ZoneInfo("America/New_York")))
    try:
        with (Path(queue) / "events.log").open("a") as fh:
            fh.write(f"{ts:%Y-%m-%d %H:%M:%S} ET\tmorning-card-guard\tmorning-card-undelivered\t{detail}\n")
    except OSError:
        pass


def check_card_delivery(queue: Path, now=None, poster=None, redeliver=None, grace_min: int = CARD_GRACE_MIN) -> dict:
    """Guard (Dec 5 2026 repeat miss: the built morning card never reached Rodney). If the newest FINAL card in
    reports/morning-report-latest-url.txt was built more than grace_min minutes ago and has no delivery marker,
    write an events.log line, post ONE alert to #needs-rodney (once per build), and try to deliver the card now."""
    import datetime as _dt
    from zoneinfo import ZoneInfo
    import morning_report_doc as mrd
    queue = Path(queue)
    now = now or _dt.datetime.now(ZoneInfo("America/New_York"))
    info = mrd.read_url_file(queue / "reports" / "morning-report-latest-url.txt")
    gen = info["generated_at"]
    if gen is None or info["mode"] != "FINAL":
        return {"status": "no-card"}
    if mrd.delivery_marker(queue, gen).exists():
        return {"status": "delivered"}
    age_min = (now - gen).total_seconds() / 60.0
    if age_min < grace_min:
        return {"status": "waiting", "age_min": round(age_min, 1)}
    alerted_p = queue / "state" / "morning-report" / "card-undelivered-alerted.json"
    try:
        alerted = json.loads(alerted_p.read_text())
    except (OSError, ValueError):
        alerted = {}
    result = {"status": "undelivered", "age_min": round(age_min, 1), "alerted": False, "redelivered": False}
    if alerted.get("generated_at") != info["generated_line"]:
        _card_log(queue, f"card built {gen:%Y-%m-%d %H:%M:%S} ET not delivered after {int(age_min)} min url={info['url'] or 'FALLBACK'}", now)
        post = poster or (lambda ch, txt: slack_post.post(ch, txt))
        try:
            post("needs-rodney", f"ALERT: the morning card built at {gen:%-I:%M %p} ET has not reached you after {int(age_min)} minutes. "
                                 "Redelivering it now.")
            result["alerted"] = True
        except Exception:  # noqa: BLE001 - keep the guard alive; it retries on the next tick
            return result
        try:
            alerted_p.parent.mkdir(parents=True, exist_ok=True)
            alerted_p.write_text(json.dumps({"generated_at": info["generated_line"], "alerted_at": f"{now:%Y-%m-%d %H:%M:%S} ET"}) + "\n")
        except OSError:
            pass
    if info["url"] and info["url"].startswith("http"):
        fn = redeliver or (lambda: mrd.deliver_card(info["url"], info["title"], gen, queue))
        try:
            result["redelivered"] = bool(fn())
        except Exception:  # noqa: BLE001
            pass
    return result


def run(queue: Path, dry_run: bool = False, seed_only: bool = False, now=None) -> dict:
    lock = acquire_lock(queue)
    if lock is None:
        return {"ok": True, "skipped": "locked"}
    try:
        if not dry_run and not seed_only:
            try:
                check_card_delivery(queue)
            except Exception:  # noqa: BLE001 - the card guard must never break alert posting
                pass
        path = state_path(queue)
        state = load_state(path)
        posts, new_state = plan_posts(queue, state)
        if seed_only and not state.get("seeded"):
            posts = []
        already_seeded = bool(state.get("seeded"))
        events = posts
        if dry_run:
            digest = slack_rate.preview_flush(
                queue, "alerts", now=now, extra=events if already_seeded else []
            )
            return {
                "ok": True,
                "seeded": True,
                "planned": 0 if not already_seeded else (1 if digest else 0),
                "sent": 0,
                "dry_run": True,
                "posts": [digest] if digest else [],
                "held": 0 if not already_seeded else len(events),
                "would_seed": not already_seeded,
            }
        if not already_seeded or seed_only:
            save_state(path, new_state)
            return {
                "ok": True,
                "seeded": True,
                "planned": 0,
                "sent": 0,
                "held": 0,
                "dry_run": False,
                "seed_only": seed_only,
            }
        if events:
            slack_rate.enqueue_items(queue, "alerts", events, now=now)
        save_state(path, new_state)
        sent = 0
        errors = []
        digest = None
        try:
            flushed = slack_rate.flush_due(queue, now=now, poster=slack_post.post, channels=["alerts"])
            if flushed.get("_errors"):
                errors.extend(str(v) for v in flushed["_errors"].values())
            digest = flushed.get("alerts")
            sent = 1 if digest else 0
        except slack_post.SlackPostError as exc:
            errors.append(str(exc))
        result = {
            "ok": not errors,
            "seeded": True,
            "planned": sent,
            "sent": sent,
            "held": 0 if digest else len(slack_rate.pending_items(queue, "alerts")),
            "dry_run": False,
        }
        if errors:
            result["errors"] = errors
        return result
    finally:
        lock.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--seed-only", action="store_true")
    args = parser.parse_args(argv)
    queue = Path(args.queue) if args.queue else _queue_default()
    result = run(queue, dry_run=args.dry_run, seed_only=args.seed_only)
    print(json.dumps({k: v for k, v in result.items() if k != "posts"}, default=str))
    if args.dry_run and result.get("posts"):
        for text in result["posts"]:
            print("---")
            print(slack_post.sanitize(text))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
