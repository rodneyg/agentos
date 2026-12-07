#!/usr/bin/env python3
"""Holiday first-contact greeting (Rodney t1422u, Nov 26 2026 9:37 AM ET).

During the configured holiday season, the first email in a fresh thread opens with a
Hey/Hi/Hello greeting, then the configured line (default: "Happy Holidays! Hope you're well.")
as the next line. Only once, and only on first contact. Never in a reply or follow-up, and
never outside the window. The window and line live in config/policy_rules.json (holiday_greeting),
not in this file's dates.

Composers call apply() before staging. copy_gate calls check() and strip_for_ai_spam().
"""
from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")

DEFAULT = {
    "line": "Happy Holidays! Hope you're well.",
    "start_month": 11,
    "start_day": 26,
    "end_month": 1,
    "end_day": 2,
}

# First line of a fresh email: "Hey Person-03,", "Hi Frank,", "Hello,", "Hi there,", "Hi Acme team,"
GREETING_RE = re.compile(r"^(hey|hi|hello)(\s+[^,\n]+)?,\s*$", re.I)
# Later message in a thread, even if the subject is not Re:/follow-up.
CONTINUATION_RE = re.compile(
    r"^\s*(following (?:up on|my) earlier (?:note|email|message)|"
    r"as (?:i|we) (?:mentioned|wrote|said)(?: earlier| above| before)?|"
    r"just following up|"
    r"please disregard my (?:earlier |previous |prior )?note)\b",
    re.I,
)
FOLLOWUP_TASK_RE = re.compile(r"(?i)follow[ -]?up")


def _rules(rules: dict | None = None) -> dict:
    if rules is not None:
        src = rules
    else:
        try:
            import policy
            src = policy.load_rules()
        except Exception:  # noqa: BLE001
            src = {}
    cfg = dict(DEFAULT)
    raw = src.get("holiday_greeting") if isinstance(src, dict) else None
    if isinstance(raw, dict):
        if raw.get("line"):
            cfg["line"] = str(raw["line"]).strip()
        for key in ("start_month", "start_day", "end_month", "end_day"):
            if raw.get(key) is not None:
                cfg[key] = int(raw[key])
    return cfg


def line(rules: dict | None = None) -> str:
    return _rules(rules)["line"]


def _norm(text: str) -> str:
    return (text or "").replace("\u2019", "'").replace("\u2018", "'").strip()


def _parse_when(when) -> datetime:
    if when is None or when == "":
        try:
            import holidays
            return holidays.now_as_of(None)
        except Exception:  # noqa: BLE001
            return datetime.now(ET)
    if isinstance(when, datetime):
        return when if when.tzinfo else when.replace(tzinfo=ET)
    text = str(when).strip()
    try:
        import holidays
        return holidays.now_as_of(text)
    except Exception:  # noqa: BLE001
        pass
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    return dt if dt.tzinfo else dt.replace(tzinfo=ET)


def in_window(when=None, rules: dict | None = None) -> bool:
    """True on each day from start_month/start_day through end_month/end_day, yearly, in Eastern.

    A window that wraps the new year (Nov 26 to Jan 2) is in-season on and after the start
    date or on and before the end date.
    """
    cfg = _rules(rules)
    d = _parse_when(when).astimezone(ET).date()
    start = (int(cfg["start_month"]), int(cfg["start_day"]))
    end = (int(cfg["end_month"]), int(cfg["end_day"]))
    md = (d.month, d.day)
    if start <= end:
        return start <= md <= end
    return md >= start or md <= end


def _is_followup_item(subject: str = "", task: str = "", mode: str = "", reply: bool = False,
                      thread_id: str = "") -> bool:
    if reply or thread_id or (mode or "").lower() in {"reply", "followup"}:
        return True
    if re.match(r"(?i)^\s*(re|fwd?):", subject or ""):
        return True
    if FOLLOWUP_TASK_RE.search(subject or "") or FOLLOWUP_TASK_RE.search(task or ""):
        return True
    return False


def is_reply(subject: str = "", mode: str = "", reply: bool = False, thread_id: str = "") -> bool:
    """An in-thread reply (not a follow-up nudge)."""
    return bool(reply or thread_id or (mode or "").lower() == "reply" or re.match(r"(?i)^\s*re:", subject or ""))


def strip_reply_line(body: str, *, subject: str = "", mode: str = "", reply: bool = False, thread_id: str = "",
                     when=None, rules: dict | None = None) -> str:
    """Rodney Nov 30 2026 8:31 AM ET: the exact official sentence is allowed in in-window replies, so ai_spam
    does not read its "Hope you're well" as a stock opener. Only that exact sentence (curly or straight
    apostrophe) is removed; any other "hope you're well" wording stays in the text and stays blocked."""
    if not is_reply(subject, mode, reply, thread_id) or not in_window(when, rules):
        return body or ""
    want = _norm(line(rules))
    rx = re.compile(r"(?:(?<=^)|(?<=\s))" + re.escape(want) + r"(?=\s|$)", re.M)
    return rx.sub("", _norm_apostrophes(body or ""))


def _norm_apostrophes(text: str) -> str:
    return (text or "").replace("\u2019", "'").replace("\u2018", "'")


def is_first_contact(body: str = "", subject: str = "", task: str = "", mode: str = "",
                     reply: bool = False, thread_id: str = "") -> bool:
    if is_reply(subject, mode, reply, thread_id) or _is_followup_item(subject, task, mode, reply, thread_id):
        return False
    rest = after_greeting(body)
    if rest and CONTINUATION_RE.search(rest.lstrip()):
        return False
    return True


def greeting_index(lines: list[str]) -> int | None:
    for i, raw in enumerate(lines):
        if raw.strip() == "":
            continue
        if GREETING_RE.match(raw.strip()):
            return i
        return None
    return None


def after_greeting(body: str) -> str:
    lines = (body or "").splitlines()
    idx = greeting_index(lines)
    if idx is None:
        return body or ""
    return "\n".join(lines[idx + 1 :])


def _line_hits(body: str, official: str) -> list[int]:
    want = _norm(official)
    hits = []
    for i, raw in enumerate((body or "").splitlines()):
        if _norm(raw) == want:
            hits.append(i)
    return hits


def official_line_is_correctly_placed(body: str, *, subject: str = "", task: str = "",
                                      mode: str = "", reply: bool = False, thread_id: str = "",
                                      when=None, rules: dict | None = None) -> bool:
    """True only for the exact configured line as the next line after Hey/Hi/Hello, first contact, in window."""
    if not is_first_contact(body or "", subject, task, mode, reply, thread_id):
        return False
    if not in_window(when, rules):
        return False
    official = line(rules)
    lines = (body or "").splitlines()
    idx = greeting_index(lines)
    if idx is None:
        return False
    j = idx + 1
    while j < len(lines) and lines[j].strip() == "":
        j += 1
    return j < len(lines) and _norm(lines[j]) == _norm(official)


def strip_for_ai_spam(body: str, *, subject: str = "", task: str = "", mode: str = "",
                      reply: bool = False, thread_id: str = "", when=None,
                      rules: dict | None = None) -> str:
    """Drop the official holiday line only when it sits right after the greeting on a
    first-contact email in the holiday window. Leave it in place anywhere else so
    ai_spam still flags "Hope you're well" and a misplaced official line."""
    official = line(rules)
    if not official_line_is_correctly_placed(
        body or "", subject=subject, task=task, mode=mode, reply=reply,
        thread_id=thread_id, when=when, rules=rules,
    ):
        return body or ""
    want = _norm(official)
    kept = []
    skipped = False
    for raw in (body or "").splitlines():
        if not skipped and _norm(raw) == want:
            skipped = True
            continue
        kept.append(raw)
    return "\n".join(kept)


def apply(body: str, *, subject: str = "", task: str = "", mode: str = "", reply: bool = False,
          thread_id: str = "", when=None, rules: dict | None = None) -> str:
    """Insert the holiday line after the greeting for a first contact in-window; remove it otherwise."""
    official = line(rules)
    text = body or ""
    first = is_first_contact(text, subject, task, mode, reply, thread_id)
    should = first and in_window(when, rules)
    lines = text.splitlines()
    # Drop existing official lines and the blank line that followed them.
    cleaned: list[str] = []
    skip_blank = False
    for raw in lines:
        if _norm(raw) == _norm(official):
            skip_blank = True
            continue
        if skip_blank and raw.strip() == "":
            skip_blank = False
            continue
        skip_blank = False
        cleaned.append(raw)
    if not should:
        out = "\n".join(cleaned)
        if text.endswith("\n") and out and not out.endswith("\n"):
            out += "\n"
        return out
    idx = greeting_index(cleaned)
    if idx is None:
        return text  # nothing to attach the line to; check() will flag it
    # Insert immediately after the greeting, then a blank line before the rest.
    head = cleaned[: idx + 1]
    tail = cleaned[idx + 1 :]
    while tail and tail[0].strip() == "":
        tail = tail[1:]
    new_lines = head + [official, ""] + tail
    out = "\n".join(new_lines)
    if text.endswith("\n") and not out.endswith("\n"):
        out += "\n"
    return out


def check(body: str, *, subject: str = "", task: str = "", mode: str = "", reply: bool = False,
          thread_id: str = "", when=None, rules: dict | None = None) -> list[str]:
    """Hard-fail reasons for copy_gate. Empty list means the greeting rule is satisfied."""
    official = line(rules)
    hits = _line_hits(body or "", official)
    first = is_first_contact(body or "", subject, task, mode, reply, thread_id)
    season = in_window(when, rules)
    fails: list[str] = []
    if len(hits) > 1:
        fails.append("holiday greeting appears more than once")
    if not first or not season:
        if hits:
            why = "reply or follow-up" if not first else "outside the holiday greeting window"
            fails.append(f"holiday greeting must not appear on a {why}")
        return fails
    # First contact, in window.
    if not hits:
        fails.append("fresh first-contact email in the holiday window is missing the holiday greeting line right after the greeting")
        return fails
    lines = (body or "").splitlines()
    idx = greeting_index(lines)
    if idx is None:
        fails.append("fresh first-contact email in the holiday window needs a Hey/Hi/Hello greeting followed by the holiday line")
        return fails
    # The official line must be the next non-empty line after the greeting.
    j = idx + 1
    while j < len(lines) and lines[j].strip() == "":
        j += 1
    if j >= len(lines) or _norm(lines[j]) != _norm(official) or hits[0] != j:
        fails.append("holiday greeting must be the next line after the Hey/Hi/Hello greeting")
    return fails


def evaluate_item(item: dict[str, Any] | None, rules: dict | None = None) -> list[str]:
    item = item or {}
    when = item.get("when") or os.environ.get("AQ_CONTACT_AS_OF") or None
    mode = str(item.get("mode") or "")
    return check(
        str(item.get("body") or ""),
        subject=str(item.get("subject") or ""),
        task=str(item.get("task") or ""),
        mode=mode,
        reply=bool(item.get("reply") or item.get("is_reply")),
        thread_id=str(item.get("thread_id") or ""),
        when=when,
        rules=rules,
    )
