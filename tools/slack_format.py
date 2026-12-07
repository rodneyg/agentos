#!/usr/bin/env python3
"""Shared Slack mrkdwn formatting for agent-queue posts (Rodney t1409u, t1485u).

Every outbound Slack body should go through compose() or finalize() so
messages stay scannable: a bold one-line headline, at most five short
bullets, labeled links, no raw JSON or long paths, no em or en dashes,
and no internal task ids unless they are needed to act.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from typing import Iterable

MAX_LINES = 6
MAX_BULLETS = 5
MAX_LINE_CHARS = 280
MAX_LINKS_PER_GROUP = 4

# Em, en, figure, and other unicode dashes -> ASCII hyphen.
DASH_RE = re.compile(r"[\u2010\u2011\u2012\u2013\u2014\u2015\u2212\uFE58\uFE63\uFF0D]")

STATUS_EMOJI = {
    "pass": ":white_check_mark:",
    "ok": ":white_check_mark:",
    "success": ":white_check_mark:",
    "merged": ":white_check_mark:",
    "cleared": ":white_check_mark:",
    "resolved": ":white_check_mark:",
    "closed": ":white_check_mark:",
    "fail": ":x:",
    "failed": ":x:",
    "failure": ":x:",
    "error": ":x:",
    "held": ":no_entry:",
    "hold": ":no_entry:",
    "blocked": ":no_entry:",
    "queued": ":wrench:",
    "fix": ":wrench:",
    "fix_queued": ":wrench:",
    "alert": ":warning:",
    "open": ":warning:",
    "warn": ":warning:",
    "warning": ":warning:",
    "info": ":information_source:",
    "cancelled": ":heavy_minus_sign:",
    "canceled": ":heavy_minus_sign:",
    "timed_out": ":heavy_minus_sign:",
}

# Precedence for CI/PR digest group lines (failures and PR lifecycle first).
CI_GROUPS = (
    ("ci_fail", "CI fail", ":x:"),
    ("deploy_fail", "Deploy fail", ":x:"),
    ("held", "Held", ":no_entry:"),
    ("fix_queued", "Fix queued", ":wrench:"),
    ("merged", "Merged", ":white_check_mark:"),
    ("ci_pass", "CI pass", ":white_check_mark:"),
    ("deploy_pass", "Deploy pass", ":white_check_mark:"),
    ("ci_cancelled", "CI cancelled", ":heavy_minus_sign:"),
    ("deploy_cancelled", "Deploy cancelled", ":heavy_minus_sign:"),
)

JSON_LINE_RE = re.compile(r"^\s*[\{\[][\s\S]*[\}\]]\s*$")
# Collapse leftover absolute or long relative paths if sanitize was skipped.
PATHISH_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:/Users/|/home/|/private/(?:tmp|var)/|/tmp/|~/|evidence/)[^\s,;<>)\"']+"
)
# Internal task / run ids that Rodney does not need in a digest.
INTERNAL_ID_RE = re.compile(
    r"(?i)\b(?:task|agent)\s+(?:T|OS|LL|SLACK)-\S+\b|\b(?:T|OS|LL)-\d{3,}\b|\bOS-\d{8}-\d{3,}\b|\bPM-\d+\b"
)
AGENT_LINE_RE = re.compile(r"(?i)^\s*(?:[•\-\*]\s*)?(?:task|agent)\s+\S+.*$")

ALERT_LABELS = {
    "GSYNC": "Google sync",
    "IDLE": "Idle agents",
    "CAPACITY": "Capacity",
    "DEAD": "Dead worker",
    "DEADLINE": "Deadline",
    "DISPATCHER-DOWN": "Dispatcher down",
    "CODEX-DOWN": "Codex down",
    "GUARDIAN-DOWN": "Guardian down",
    "CHROME": "Chrome",
    "DOCS-STALE": "Stale docs",
    "GEMINI-QUOTA": "Gemini quota",
    "MORNING-PROOF": "Morning proof",
    "OVERNIGHT": "Overnight",
    "REDDIT": "Reddit",
    "SPOTLIGHT": "Spotlight",
    "STALL": "Stall",
    "TIKTOK-LOGIN": "TikTok login",
    "AGENT-QUESTION": "Agent question",
    "DISCOVERY": "Discovery",
    "GUARD-SELFTEST": "Guard self-test",
    "ACTIVE-OPPORTUNITY": "Active opportunity",
}


def status_emoji(status: str | None) -> str:
    if not status:
        return ""
    return STATUS_EMOJI.get(str(status).strip().lower(), "")


def mrkdwn_link(url: str | None, label: str) -> str:
    label = _one_line(label) or "link"
    url = (url or "").strip()
    if not url:
        return label
    if not url.startswith(("http://", "https://")):
        return label
    # Slack mrkdwn link; strip raw < > from label so the markup stays valid.
    safe_label = label.replace("<", "").replace(">", "").replace("|", " ")
    return "<%s|%s>" % (url, safe_label)


def format_et_clock(now: dt.datetime | None = None) -> str:
    """Return '9:45 PM ET' in America/Detroit."""
    when = now or dt.datetime.now()
    if when.tzinfo is None:
        try:
            from zoneinfo import ZoneInfo
            when = when.replace(tzinfo=ZoneInfo("America/Detroit"))
        except Exception:
            pass
    hour = when.strftime("%I").lstrip("0") or "12"
    return "%s%s ET" % (hour, when.strftime(":%M %p"))


def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def ascii_dashes(text: str) -> str:
    return DASH_RE.sub("-", text or "")


def second_person(text: str) -> str:
    """Rewrite third-person 'Rodney' phrasing so the ask speaks to you."""
    out = text or ""
    out = re.sub(r"\bShould Rodney\b", "Would you like to", out)
    out = re.sub(r"\bWill Rodney\b", "Will you", out)
    out = re.sub(r"\bDoes Rodney\b", "Do you", out)
    out = re.sub(r"\bRodney's last\b", "your last", out)
    out = re.sub(r"\bRodney's\b", "your", out)
    # Do not rewrite the channel name or a quoted title.
    out = re.sub(r"(?<![#*])\bRodney\b(?!\s*Owner)", "you", out)
    return out


def alert_label(key: str) -> str:
    raw = re.sub(r"(?i)^ALERT-", "", (key or "").strip())
    if not raw:
        return "Alert"
    if raw.upper() in ALERT_LABELS:
        return ALERT_LABELS[raw.upper()]
    return raw.replace("-", " ").replace("_", " ").title()


def _clip_line(text: str, limit: int = MAX_LINE_CHARS) -> str:
    text = ascii_dashes(_one_line(text))
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "..."


def repo_short(repo: str) -> str:
    repo = (repo or "").strip()
    return repo.split("/", 1)[-1] if repo else ""


def pr_label(repo: str, number: int | str | None = None, where: str = "") -> str:
    short = repo_short(repo)
    if number not in (None, ""):
        return ("%s #%s" % (short, number)).strip()
    where = (where or "").strip()
    m = re.search(r"(?i)(?:PR\s*#|#)(\d+)\b", where)
    if m:
        return ("%s #%s" % (short, m.group(1))).strip()
    return ("%s %s" % (short, where)).strip()


def item_link(item: dict) -> str:
    label = (item.get("label") or "").strip() or pr_label(
        item.get("repo") or "", item.get("number"), item.get("where") or ""
    )
    return mrkdwn_link(item.get("url"), label or "item")


def compose(title: str, status: str | None = None, bullets: Iterable[str] | None = None,
            max_lines: int = MAX_LINES) -> str:
    """Build a short mrkdwn message: bold title, optional status emoji, bullets."""
    lines = ["*%s*" % _clip_line(title, 120).strip("*")]
    emoji = status_emoji(status)
    items = [_clip_line(str(b)) for b in (bullets or []) if _one_line(str(b))]
    # Cap to five bullets so the body stays scannable (headline is a separate line).
    extra = 0
    if len(items) > MAX_BULLETS:
        extra = len(items) - (MAX_BULLETS - 1)
        items = items[: MAX_BULLETS - 1]
    if emoji and items:
        lines.append("%s %s" % (emoji, items[0]))
        items = items[1:]
    elif emoji:
        lines.append(emoji)
    for item in items:
        # Do not double-prefix group lines that already start with an emoji.
        if item.startswith(":") or item.startswith("•") or item.startswith("*"):
            lines.append(item)
        else:
            lines.append("• %s" % item)
    if extra:
        lines.append("• +%d more" % extra)
    return finalize("\n".join(lines), max_lines=max_lines)


def finalize(text: str, max_lines: int = MAX_LINES) -> str:
    """Clamp a message and strip raw JSON, leftover local paths, and unicode dashes."""
    raw = ascii_dashes((text or "").replace("\r\n", "\n").replace("\r", "\n"))
    cleaned_lines = []
    for line in raw.split("\n"):
        stripped = line.strip()
        if not stripped:
            if cleaned_lines and cleaned_lines[-1] != "":
                cleaned_lines.append("")
            continue
        if JSON_LINE_RE.match(stripped) or (stripped.startswith("{") and stripped.endswith("}") and len(stripped) > 80):
            continue
        try:
            parsed = json.loads(stripped)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, (dict, list)):
            continue
        stripped = PATHISH_RE.sub("[path]", stripped)
        cleaned_lines.append(_clip_line(stripped))
    while cleaned_lines and cleaned_lines[0] == "":
        cleaned_lines.pop(0)
    while cleaned_lines and cleaned_lines[-1] == "":
        cleaned_lines.pop()
    # Collapse internal double blanks.
    tight = []
    for line in cleaned_lines:
        if line == "" and tight and tight[-1] == "":
            continue
        tight.append(line)
    if len(tight) > max_lines:
        extra = len(tight) - (max_lines - 1)
        tight = tight[: max_lines - 1] + ["• +%d more" % extra]
    return "\n".join(tight).strip()


def _group_key(item: dict) -> str | None:
    kind = (item.get("kind") or "").strip().lower()
    result = (item.get("result") or "").strip().lower()
    if kind == "pr" or result in {"merged", "held", "hold", "fix_queued", "queued"}:
        if result in {"merged"}:
            return "merged"
        if result in {"held", "hold"}:
            return "held"
        if result in {"fix_queued", "queued", "fix"}:
            return "fix_queued"
    if kind == "deploy":
        if result in {"pass", "ok", "success"}:
            return "deploy_pass"
        if result in {"fail", "failed", "failure", "error"}:
            return "deploy_fail"
        if result in {"cancelled", "canceled"}:
            return "deploy_cancelled"
        return None
    # CI default, including legacy kind="" items that only have a result.
    if result in {"pass", "ok", "success"}:
        return "ci_pass"
    if result in {"fail", "failed", "failure", "error"}:
        return "ci_fail"
    if result in {"cancelled", "canceled", "timed_out"}:
        return "ci_cancelled"
    return None


def _group_line(title: str, emoji: str, items: list[dict]) -> str:
    links = [item_link(it) for it in items]
    shown = links[:MAX_LINKS_PER_GROUP]
    more = len(links) - len(shown)
    body = ", ".join(shown)
    if more > 0:
        body = "%s, +%d more" % (body, more)
    return "%s %s (%d): %s" % (emoji, title, len(items), body)


def format_ci_digest(items: list[dict], now: dt.datetime | None = None,
                     header: str = "CI and PRs", max_lines: int = MAX_LINES) -> str | None:
    """Compact #ci-and-prs digest. Returns None when nothing changed."""
    groups: dict[str, list[dict]] = {}
    for item in items or []:
        key = _group_key(item)
        if not key:
            continue
        groups.setdefault(key, []).append(item)
    if not groups:
        return None
    lines = ["*%s %s*" % (header, format_et_clock(now))]
    # Fill lines in priority order; drop lower-priority groups if over the cap.
    budget = min(MAX_BULLETS, max_lines - 1)
    for key, title, emoji in CI_GROUPS:
        chunk = groups.get(key) or []
        if not chunk:
            continue
        if len(lines) - 1 >= budget:
            break
        lines.append(_group_line(title, emoji, chunk))
    return finalize("\n".join(lines), max_lines=max_lines) or None


def format_alerts_digest(events: list[dict], now: dt.datetime | None = None,
                         max_lines: int = MAX_LINES) -> str | None:
    """One #alerts post for a batch of postmortem and ALERT changes."""
    if not events:
        return None
    open_alerts, cleared, pms = [], [], []
    for ev in events:
        bucket = (ev.get("bucket") or "").lower()
        status = (ev.get("status") or "").lower()
        key = ev.get("key") or ""
        if bucket == "alerts":
            label = alert_label(key)
            if status == "cleared":
                cleared.append(label)
            else:
                open_alerts.append(label)
        else:
            pms.append(ev)
    bullets = []
    if open_alerts:
        bullets.append("%s Open (%d): %s" % (status_emoji("open"), len(open_alerts), ", ".join(open_alerts)))
    if cleared:
        bullets.append("%s Cleared (%d): %s" % (status_emoji("cleared"), len(cleared), ", ".join(cleared)))
    for ev in pms:
        status = ev.get("status") or "open"
        text = _one_line(ev.get("text") or ev.get("symptom") or "")
        text = INTERNAL_ID_RE.sub("", text)
        text = re.sub(r"\s{2,}", " ", text).strip(" :-")
        if not text:
            continue
        if text.lower().startswith("fix:"):
            continue
        bullets.append("%s %s" % (status_emoji(status) or status_emoji("info"), text))
    return compose("Alerts %s" % format_et_clock(now), bullets=bullets, max_lines=max_lines)


def format_needs_digest(bullets: Iterable[str], now: dt.datetime | None = None,
                        title: str | None = None, max_lines: int = MAX_LINES) -> str | None:
    """One #needs-rodney digest speaking in the second person."""
    items = []
    for raw in bullets or []:
        text = second_person(_one_line(str(raw)))
        text = INTERNAL_ID_RE.sub("", text)
        text = re.sub(r"\s{2,}", " ", text).strip()
        if text and not AGENT_LINE_RE.match(text):
            items.append(text)
    if not items:
        return None
    headline = title or ("Waiting on you %s" % format_et_clock(now))
    return compose(headline, bullets=items, max_lines=max_lines)
