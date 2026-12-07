#!/usr/bin/env python3
"""Meeting cancellation signals for results_report next-outcomes (read-only Gmail, no sends).

State file: state/meeting_cancellations.json
  {"updated_at": iso, "entries": [{"match": "company-14", "status": "paused", "until": iso|"",
    "received_at": iso, "from": email, "subject": str, "gmail_id": str, "source": str}]}

A meeting row whose title contains an entry's match token, and whose start falls between
received_at and until (until empty = no end), is dropped from next-outcomes.

refresh: python3 tools/meeting_cancellations.py refresh   (uses tools/gmail_read.py, read-only)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
Q = Path(os.environ.get("AQ_ROOT") or os.environ.get("AGENT_QUEUE") or (Path.home() / "agent-queue"))
STATE_NAME = "meeting_cancellations.json"
GMAIL_SIGNALS = '(paused OR canceled OR cancelled OR postponed OR "on hold" OR "no longer")'
GMAIL_TIMEOUT_S = 180
_MEETING_WORD_RX = re.compile(r"[A-Za-z][A-Za-z0-9&]{2,}")
_STOP_WORDS = {"interview", "interviews", "call", "with", "quick", "chat", "between", "and", "the", "for",
               "staff", "engineer", "engineering", "senior", "principal", "phone", "screen", "intro",
               "meeting", "sync", "rodney", "Owner", "booking", "podcast", "founder", "founders", "zoom",
               "platform", "recruiter", "hiring", "manager", "technical", "round", "final", "onsite", "from",
               "via", "calls", "confirmed", "calendar", "google", "meet", "first", "friday", "society"}
_INTERVIEW_RX = re.compile(r"interview|phone screen|recruiter|hiring manager|onsite|technical", re.I)


def meeting_tokens(meetings: list[dict], now: dt.datetime, days: int = 7) -> list[str]:
    """Company-like words from upcoming interview titles (next `days`), for one Gmail query."""
    toks: list[str] = []
    horizon = now + dt.timedelta(days=days)
    for m in meetings or []:
        if not m.get("start") or m["start"] > horizon or (m.get("end") and m["end"] <= now):
            continue
        title = re.sub(r"\(.*", "", m.get("title") or "")
        if not _INTERVIEW_RX.search(m.get("title") or ""):
            continue
        for w in _MEETING_WORD_RX.findall(title):
            lw = w.lower()
            if lw not in _STOP_WORDS and lw not in toks:
                toks.append(lw)
                break
    return toks


def gmail_query(tokens: list[str]) -> str:
    return f"newer_than:7d in:inbox ({' OR '.join(tokens)}) {GMAIL_SIGNALS}" if tokens else ""


_SIGNAL_RX = re.compile(
    r"\b(paused (?:interviews|hiring|the (?:search|role|process))|cancel(?:l?ed|ling|ing)?\b|postpon(?:e|ed)|"
    r"on hold|no longer (?:moving|hiring|interviewing|available)|decided not to move forward|"
    r"hiring freeze|position (?:has been )?(?:filled|closed))", re.I)
_NEW_YEAR_RX = re.compile(r"\bnew year\b|\bjanuary\b|\bQ1\b", re.I)
_GENERIC_DOMAINS = {"gmail", "googlemail", "yahoo", "outlook", "hotmail", "icloud", "me", "greenhouse",
                    "lever", "ashbyhq", "calendly", "zoom", "google", "linkedin"}


def state_path(queue: Path | None = None) -> Path:
    return Path(queue or Q) / "state" / STATE_NAME


def _parse(s):
    if not s:
        return None
    try:
        t = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=ET)).astimezone(ET)


def load(queue: Path | None = None) -> list[dict]:
    try:
        data = json.loads(state_path(queue).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [e for e in (data.get("entries") or []) if isinstance(e, dict) and e.get("match")]


def save(entries: list[dict], queue: Path | None = None) -> Path:
    path = state_path(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    seen, out = set(), []
    for e in entries:
        key = (str(e.get("match", "")).lower(), e.get("gmail_id") or e.get("received_at"))
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"updated_at": dt.datetime.now(ET).isoformat(timespec="seconds"),
                               "entries": out}, indent=1), encoding="utf-8")
    tmp.replace(path)
    return path


def is_canceled(row: dict, entries: list[dict]) -> dict | None:
    """Return the matching cancellation entry for a MEETINGS row, else None."""
    title = (row.get("title") or "").lower()
    start = row.get("start")
    if isinstance(start, str):
        start = _parse(start)
    for e in entries:
        tok = str(e.get("match") or "").strip().lower()
        if not tok or tok not in title:
            continue
        rec = _parse(e.get("received_at"))
        until = _parse(e.get("until"))
        if start is not None and rec is not None and start < rec:
            continue
        if start is not None and until is not None and start >= until:
            continue
        return e
    return None


def _domain_token(email: str) -> str:
    m = re.search(r"@([A-Za-z0-9.-]+)", email or "")
    if not m:
        return ""
    parts = m.group(1).lower().split(".")
    tok = parts[-2] if len(parts) >= 2 else parts[0]
    tok = re.sub(r"^(get|try|join|use)(?=[a-z]{4,})", "", tok)
    return "" if tok in _GENERIC_DOMAINS else tok


def entries_from_gmail_rows(rows: list[dict], meetings: list[dict], now: dt.datetime) -> list[dict]:
    """Turn read-only Gmail rows into cancellation entries, only for upcoming meetings they name."""
    out = []
    upcoming = [m for m in meetings if m.get("end") and m["end"] > now]
    for r in rows or []:
        text = " ".join(str(r.get(k) or "") for k in ("subject", "snippet", "body"))
        if not _SIGNAL_RX.search(text):
            continue
        if re.search(r"^\s*(?:invitation|updated invitation|accepted|confirmed)\b", str(r.get("subject") or ""), re.I):
            continue
        senders = [s.get("email", "") for s in (r.get("senders") or []) if isinstance(s, dict)]
        tokens = {t for t in (_domain_token(e) for e in senders) if t and "rodney" not in t}
        low = text.lower()
        tokens |= {tok for tok in meeting_tokens(meetings, now) if tok in low}
        for tok in tokens:
            if not any(tok in (m.get("title") or "").lower() for m in upcoming):
                continue
            until = ""
            if _NEW_YEAR_RX.search(text):
                until = dt.datetime(now.year + 1, 1, 1, tzinfo=ET).isoformat()
            status = "paused" if re.search(r"paus|on hold|freeze", text, re.I) else "canceled"
            out.append({"match": tok, "status": status, "until": until,
                        "received_at": r.get("received_at") or now.isoformat(timespec="seconds"),
                        "from": next((e for e in senders if tok in e.lower()), ""),
                        "subject": str(r.get("subject") or "")[:160], "gmail_id": r.get("id") or "",
                        "source": "gmail_read.py auto"})
    return out


def refresh(queue: Path | None = None, now: dt.datetime | None = None, reader=None, meetings=None) -> dict:
    queue = Path(queue or Q)
    now = (now or dt.datetime.now(ET)).astimezone(ET)
    if meetings is None:
        sys.path.insert(0, str(queue / "tools"))
        import results_report as rr
        meetings = rr.load_meetings(queue)
    if reader is None:
        sys.path.insert(0, str(queue / "tools"))
        import gmail_read
        reader = lambda q: gmail_read.read_gmail(q, queue=queue, timeout=GMAIL_TIMEOUT_S)
    query = gmail_query(meeting_tokens(meetings, now))
    if not query:
        return {"ok": True, "scanned": 0, "added": 0, "detail": "no upcoming interviews to check"}
    try:
        res = reader(query)
    except Exception as exc:  # noqa: BLE001 - a slow Gmail read keeps the existing state file
        return {"ok": False, "detail": f"{type(exc).__name__}"[:200], "added": 0}
    if not res.get("ok"):
        return {"ok": False, "detail": str(res.get("error") or "gmail read failed")[:200], "added": 0}
    rows = ((res.get("results") or {}).get("query") or {}).get("rows") or res.get("rows") or []
    found = entries_from_gmail_rows(rows, meetings, now)
    existing = load(queue)
    save(existing + found, queue)
    return {"ok": True, "scanned": len(rows), "added": len(found), "path": str(state_path(queue))}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("refresh")
    sub.add_parser("show")
    a = ap.parse_args(argv)
    if a.cmd == "refresh":
        print(json.dumps(refresh()))
        return 0
    print(json.dumps(load(), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
