#!/usr/bin/env python3
"""Distribution Log: classify, record, and sync distribution work.

The source of truth is ~/agent-queue/distribution-log.tsv. A standalone
Google Sheet named Distribution Log is the human-readable mirror. Agents
write the TSV; watchdog syncs it to the Sheet when a Sheets token is set.

Nothing in this module posts, sends, or purchases.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")

COLUMNS = [
    "date_et",
    "product",
    "channel",
    "action_type",
    "status",
    "live_url",
    "ticket_id",
    "owner_agent",
    "cost",
    "result_metrics",
    "notes",
    "source",
    "log_key",
]

ACTION_TYPES = ("post", "comment", "submission", "offer", "listing")
STATUSES = ("planned", "queued", "live", "blocked", "rejected", "removed")

# Higher number wins when merging, except we never downgrade a terminal
# blocked/rejected/removed row to planned.
STATUS_RANK = {
    "planned": 1,
    "queued": 2,
    "live": 3,
    "blocked": 4,
    "rejected": 5,
    "removed": 6,
}

DEFAULT_SHEET_ID_FILE = "distribution-log.sheet"
DEFAULT_LOG_NAME = "distribution-log.tsv"

# --- classification -------------------------------------------------------

# Job-search and hiring work is not product distribution, even when it
# mentions Reddit, HN, or Upwork as a source of roles.
JOB_EXCLUDE_RE = re.compile(
    r"(who is hiring|who wants to be hired|"
    r"apply:\s|"
    r"greenhouse|ashby\.co|\blever\.co|"
    r"resume-upload|resume upload applications|"
    r"hiring manager or recruiter|"
    r"email-apply|"
    r"staff android|staff ios|senior android|"
    r"verified-open mobile|"
    r"jobs sheet)",
    re.I,
)

# Engineering or ops work that mentions a channel only because the product
# itself is about that channel (Vouch signs HN comments) or a site QA task.
ENG_EXCLUDE_RE = re.compile(
    r"(production smoke|"
    r"lighthouse audit|"
    r"automated sign and verify test|"
    r"headless keygen|"
    r"screen queue:\s*yield|"
    r"autopause|"
    r"playbooks, reels ledger|"
    r"changelog page pr|"
    r"playwright mobile touch end-to-end test|"
    r"open unmerged pr that tightens)",
    re.I,
)

PRODUCT_PATTERNS = [
    (re.compile(r"\bscreenhawk\b", re.I), "ScreenHawk"),
    (re.compile(r"\btempletoss\b", re.I), "TempleToss"),
    (re.compile(r"\bsafedose\b", re.I), "SafeDose"),
    (re.compile(r"\bvouch\b", re.I), "Vouch"),
    (re.compile(r"\bphantom\b", re.I), "Phantom"),
    (re.compile(r"\bseenclearly\b", re.I), "SeenClearly"),
    (re.compile(r"reddit post time analyzer|post time analyzer", re.I), "Reddit Post Time Analyzer"),
    (re.compile(r"did tiktok get banned|tiktok get banned", re.I), "Did TikTok Get Banned?"),
    (re.compile(r"portfolio lab", re.I), "AI Portfolio Lab"),
    (re.compile(r"nearby awareness", re.I), "Nearby Awareness"),
    (re.compile(r"ExampleProduct", re.I), "ExampleProduct"),
    (re.compile(r"beat the odds|\bbto\b", re.I), "Beat The Odds"),
    (re.compile(r"inbox fix", re.I), "Inbox Fix"),
    (re.compile(r"\bn8n\b", re.I), "n8n workflow"),
    (re.compile(r"code review|offer page|\$299", re.I), "Service offers"),
    (re.compile(r"work with me", re.I), "Work With Me"),
    (re.compile(r"bias detection", re.I), "Bias Detection"),
    (re.compile(r"boundary erosion", re.I), "Boundary Erosion"),
]

# Channel detectors. Order matters only for reporting the first channel
# when a ticket spans many; ingest may emit one row per channel.
CHANNEL_DEFS = [
    ("Chrome Web Store", re.compile(r"chrome web store|\bchromewebstore\b|\bcws\b", re.I)),
    ("Edge Add-ons", re.compile(r"edge add-?ons|edge partner|opera add-ons", re.I)),
    ("Product Hunt", re.compile(r"product hunt|\bproducthunt\b|\bph launch\b|\bph kit\b|\bph gallery\b|\bph set\b|\bph day\b", re.I)),
    ("Uneed", re.compile(r"\buneed\b", re.I)),
    ("DevHunt", re.compile(r"\bdevhunt\b", re.I)),
    ("AlternativeTo", re.compile(r"alternativeto", re.I)),
    ("SaaSHub", re.compile(r"\bsaashub\b", re.I)),
    ("Peerlist", re.compile(r"\bpeerlist\b", re.I)),
    ("BetaList", re.compile(r"\bbetalist\b", re.I)),
    ("Fazier", re.compile(r"\bfazier\b", re.I)),
    ("Indie Hackers", re.compile(r"indie hackers|\bindiehackers\b", re.I)),
    ("StackShare", re.compile(r"\bstackshare\b", re.I)),
    ("DevElif", re.compile(r"\bdevelif\b", re.I)),
    ("Shipboard", re.compile(r"\bshipboard\b", re.I)),
    ("TinyLaunch", re.compile(r"\btinylaunch\b", re.I)),
    ("PitchWall", re.compile(r"\bpitchwall\b", re.I)),
    ("BetaPage", re.compile(r"\bbetapage\b", re.I)),
    ("SideProjectors", re.compile(r"\bsideprojectors\b", re.I)),
    ("Ignlab Launch", re.compile(r"\bignlab\b", re.I)),
    ("BuildVoyage", re.compile(r"\bbuildvoyage\b", re.I)),
    ("DevTools Daily", re.compile(r"devtools daily|\bdevtoolsdaily\b", re.I)),
    ("The Free Tools Directory", re.compile(r"the free tools directory|thefreetoolsdirectory", re.I)),
    ("Totally Free Tools", re.compile(r"totally free tools|totallyfreetools", re.I)),
    ("Script and Tools", re.compile(r"script and tools|scriptandtools", re.I)),
    ("MyTools", re.compile(r"\bmytools(\.directory)?\b", re.I)),
    ("Lobsters", re.compile(r"\blobsters\b|lobste\.rs", re.I)),
    ("Dev.to", re.compile(r"\bdev\.to\b", re.I)),
    ("Hashnode", re.compile(r"\bhashnode\b", re.I)),
    ("There's an AI for That", re.compile(r"theresanaiforthat|there.?s an ai for that", re.I)),
    ("FutureTools", re.compile(r"\bfuturetools\b", re.I)),
    ("Futurepedia", re.compile(r"\bfuturepedia\b", re.I)),
    ("Toolify", re.compile(r"\btoolify\b", re.I)),
    ("MicroLaunch", re.compile(r"\bmicrolaunch\b", re.I)),
    ("Launching Next", re.compile(r"\blaunchingnext\b", re.I)),
    ("StartupBase", re.compile(r"\bstartupbase\b", re.I)),
    ("10words", re.compile(r"\b10words\b", re.I)),
    ("HuntScreens", re.compile(r"\bhuntscreens\b", re.I)),
    ("OpenHunts", re.compile(r"\bopenhunts\b", re.I)),
    ("SaaSworthy", re.compile(r"\bsaasworthy\b", re.I)),
    ("Startup Stash", re.compile(r"startup stash|\bstartupstash\b", re.I)),
    ("Toolfolio", re.compile(r"\btoolfolio\b", re.I)),
    ("WhatLaunched", re.compile(r"whatlaunched", re.I)),
    ("Hada", re.compile(r"news\.hada|\bhada\.io\b", re.I)),
    ("F6S", re.compile(r"\bf6s\b", re.I)),
    ("G2", re.compile(r"\bg2\.com\b|\bg2 crowd\b", re.I)),
    ("Capterra", re.compile(r"\bcapterra\b", re.I)),
    ("AppSumo", re.compile(r"\bappsumo\b", re.I)),
    ("Ko-fi", re.compile(r"\bko-?fi\b", re.I)),
    ("GitHub awesome list", re.compile(r"awesome[- ](chrome|hacker-news|list|browser|developer)|github awesome|awesome list|awesome-chrome|awesome-hacker-news", re.I)),
    ("Fiverr", re.compile(r"\bfiverr\b", re.I)),
    ("Upwork", re.compile(r"\bupwork\b", re.I)),
    ("r/forhire", re.compile(r"r/forhire|\bfor hire\b|\bforhire\b", re.I)),
    ("Reddit", re.compile(r"\breddit\b|r/sideproject|r/chrome_extensions|r/peptides|r/drugnerds", re.I)),
    ("Hacker News", re.compile(r"hacker news|\bshow hn\b|\bshowhn\b|news\.ycombinator", re.I)),
    ("X", re.compile(r"\bx\.com\b|\bx post\b|\btweet\b|\btwitter card\b|\btwitter\b", re.I)),
    ("YouTube", re.compile(r"\byoutube\b", re.I)),
    ("Patreon", re.compile(r"\bpatreon\b", re.I)),
    ("Offer page", re.compile(r"offer page|work with me|stripe (payment )?link|service offer", re.I)),
    ("Directory", re.compile(r"free director(?:y|ies)|launch director(?:y|ies)|launch-sites list|launch list|50-site|sourced free directories", re.I)),
    ("Devpost", re.compile(r"\bdevpost\b", re.I)),
    ("GitHub comment", re.compile(r"github comment|comment on (a |the )?github|github discussion", re.I)),
]

# HN and CWS appear in many Vouch engineering tickets. Require a
# distribution action before counting them as a channel, unless a more
# specific launch phrase is present.
HN_DIST_RE = re.compile(
    r"(show hn|hacker news launch|hn launch|"
    r"\bhn (post|posts|reply|replies|comment|comments|thread|threads)\b|"
    r"reply .{0,40}\bhn\b|"
    r"origin hn thread|"
    r"on-topic .{0,30}hn|"
    r"hn regulars|"
    r"draft.{0,40}(hn|hacker news)|(hn|hacker news).{0,40}draft)",
    re.I,
)
CWS_DIST_RE = re.compile(
    r"(chrome web store|cws).{0,40}(list|listing|seo|submit|submission|install|dashboard|pending review|description)|"
    r"(list|listing|seo|submit|install|pending review).{0,40}(chrome web store|\bcws\b)|"
    r"store listing|store-ready|chromewebstore",
    re.I,
)
REDDIT_JOB_RE = re.compile(r"apply:\s*.*reddit|reddit staff|reddit senior", re.I)
UPWORK_JOB_RE = re.compile(r"upwork (mobile )?(contract )?leads|contract roles from .{0,20}upwork|paid mobile contract", re.I)

DIST_GENERIC_RE = re.compile(
    r"\b(distribution|launch kit|launch post|launch day|go-?live|"
    r"store listing|directory listing|listing copy|maker comment|"
    r"submit(?:ted)? (?:to )?(?:the )?(?:free )?(?:queue|director)|"
    r"product hunt|forhire|for hire)\b",
    re.I,
)

URL_RE = re.compile(r"https?://[^\s\]\)\"']+", re.I)

STATUS_MAP = {
    "live": "live",
    "listed": "live",
    "done": "live",
    "works": "live",
    "posted": "live",
    "published": "live",
    "merged": "queued",  # a merge is not a live production feature
    "scheduled": "queued",
    "pending": "queued",
    "submitted": "queued",
    "pending-review": "queued",
    "pending review": "queued",
    "queued": "queued",
    "queued (not submitted)": "queued",
    "in progress": "queued",
    "in_progress": "queued",
    "running": "queued",
    "ready": "queued",
    "staged": "queued",
    "staged (next-queue)": "queued",
    "open": "queued",
    "todo": "planned",
    "backlog": "planned",
    "draft": "planned",
    "drafted": "planned",
    "not started": "planned",
    "not_started": "planned",
    "planned": "planned",
    "blocked": "blocked",
    "stalled": "blocked",
    "held": "blocked",
    "parked": "blocked",
    "broken": "blocked",
    "waiting": "blocked",
    "rejected": "rejected",
    "skipped": "rejected",
    "cancelled": "rejected",
    "canceled": "rejected",
    "dropped": "rejected",
    "failed": "rejected",
    "failed (fair run)": "rejected",
    "superseded": "removed",
    "removed": "removed",
}


def now_et(dt: datetime | None = None) -> str:
    current = dt or datetime.now(ET)
    if current.tzinfo is None:
        current = current.replace(tzinfo=ET)
    else:
        current = current.astimezone(ET)
    return current.strftime("%Y-%m-%d %H:%M ET")


def normalize_status(raw: str) -> str:
    text = (raw or "").strip().lower()
    if not text:
        return "planned"
    if text in STATUS_MAP:
        return STATUS_MAP[text]
    # Prefix matches for long board status strings like
    # "Queued for Nov 24 (...)" or "Approved by Rodney..."
    for key, value in (
        ("queued", "queued"),
        ("scheduled", "queued"),
        ("pending", "queued"),
        ("in progress", "queued"),
        ("ready", "queued"),
        ("staged", "queued"),
        ("open", "queued"),
        ("draft", "planned"),
        ("backlog", "planned"),
        ("todo", "planned"),
        ("not started", "planned"),
        ("blocked", "blocked"),
        ("stalled", "blocked"),
        ("held", "blocked"),
        ("parked", "blocked"),
        ("broken", "blocked"),
        ("waiting", "blocked"),
        ("flagged", "blocked"),
        ("rejected", "rejected"),
        ("skipped", "rejected"),
        ("cancelled", "rejected"),
        ("canceled", "rejected"),
        ("dropped", "rejected"),
        ("failed", "rejected"),
        ("done", "live"),
        ("live", "live"),
        ("superseded", "removed"),
    ):
        if text.startswith(key):
            return value
    return "planned"


def normalize_url(url: str) -> str:
    text = (url or "").strip().rstrip(".,);]")
    if text in {"(none)", "(none yet)", "none", "n/a", "-"}:
        return ""
    return text


def detect_product(text: str, hint: str = "") -> str:
    blob = f"{hint}\n{text}"
    for pattern, name in PRODUCT_PATTERNS:
        if pattern.search(blob):
            return name
    hint_clean = (hint or "").strip()
    if hint_clean and hint_clean.lower() not in {"", "distribution", "revenue", "ops", "jobs", "job search", "agent ops", "income experiments", "opportunity research", "experiments", "owned revenue", "next income tests", "newsletter & content"}:
        return hint_clean
    return "Unspecified"


def detect_channels(text: str) -> list[str]:
    found: list[str] = []
    for name, pattern in CHANNEL_DEFS:
        if pattern.search(text):
            found.append(name)
    # Context filters
    cleaned: list[str] = []
    for name in found:
        if name == "Hacker News" and not HN_DIST_RE.search(text):
            # Still count if the channel column itself is Hacker News
            # (short labels from the Distribution tab).
            if re.fullmatch(r"\s*hacker news.*", text.strip(), re.I) or "show hn" in text.lower():
                cleaned.append(name)
            continue
        if name == "Chrome Web Store" and not CWS_DIST_RE.search(text):
            if re.search(r"^\s*chrome web store\b", text, re.I):
                cleaned.append(name)
            continue
        if name == "Reddit" and REDDIT_JOB_RE.search(text):
            continue
        if name == "Upwork" and UPWORK_JOB_RE.search(text):
            continue
        if name == "r/forhire" and "Reddit" in cleaned:
            # Keep the more specific channel; drop generic Reddit later.
            pass
        cleaned.append(name)
    if "r/forhire" in cleaned and "Reddit" in cleaned:
        cleaned = [c for c in cleaned if c != "Reddit"]
    # Dedupe preserving order
    out: list[str] = []
    for name in cleaned:
        if name not in out:
            out.append(name)
    return out


def detect_action_type(text: str, channel: str = "") -> str:
    t = text.lower()
    ch = channel.lower()
    # Offer channels win even if the ticket text says "replies DONE".
    if any(k in ch for k in ("fiverr", "upwork", "forhire", "offer page", "ko-fi")) or any(
        k in t for k in ("offer page", "fiverr gig", "service offer", "for hire", "forhire", "stripe link")
    ):
        return "offer"
    if ch in {"github comment"} or "maker comment" in t or "first comment" in t:
        return "comment"
    if re.search(r"\b(comment on|hn reply|hn replies|draft reply|reddit comment|github comment)\b", t):
        return "comment"
    if re.search(r"\brepl(y|ies) to\b|\brepl(y|ies) in\b", t):
        return "comment"
    if any(k in t for k in ("tweet", "x post", "reddit post", "show hn", "launch post", "youtube short", "patreon")) or re.search(
        r"\b(post|posted|tweet)\b", t
    ):
        if "comment" in t and "post" not in t:
            return "comment"
        if any(k in t for k in ("submit", "listing", "directory", "store")):
            # A launch post about a listing still counts as post if it's a social post.
            if any(k in ch for k in ("reddit", "x", "hacker news", "youtube", "patreon", "r/forhire")):
                return "post"
        elif any(k in ch for k in ("reddit", "x", "hacker news", "youtube", "patreon", "r/forhire")):
            return "post"
    if any(k in ch for k in ("chrome web store", "edge add-ons", "indie hackers", "stackshare", "github awesome")):
        return "listing"
    if any(k in t for k in ("listing", "listed", "store listing", "awesome-")):
        return "listing"
    if any(k in t for k in ("submit", "submission", "directory", "queue", "launch kit", "schedule")) or any(
        k in ch
        for k in (
            "product hunt",
            "uneed",
            "devhunt",
            "betalist",
            "peerlist",
            "alternativeto",
            "saashub",
            "directory",
            "tinylaunch",
            "fazier",
        )
    ):
        return "submission"
    if any(k in ch for k in ("reddit", "x", "hacker news", "youtube", "patreon", "r/forhire")):
        return "post"
    return "submission"


def is_excluded(text: str, product_area: str = "") -> bool:
    area = (product_area or "").strip().lower()
    if area in {"jobs", "job search"} and not re.search(r"r/forhire|for hire|fiverr gig|\boffer\b", text, re.I):
        return True
    if JOB_EXCLUDE_RE.search(text):
        # Allow r/forhire and Fiverr gig work even if a jobs word appears.
        if re.search(r"r/forhire|\bfor hire\b|fiverr gig|fiverr and r/forhire", text, re.I):
            return False
        return True
    if ENG_EXCLUDE_RE.search(text) and not DIST_GENERIC_RE.search(text):
        return True
    return False


def is_distribution(text: str, product_area: str = "", task_type: str = "") -> bool:
    if not (text or "").strip():
        return False
    if is_excluded(text, product_area):
        return False
    area = (product_area or "").strip().lower()
    if area in {"distribution", "product launch", "newsletter & content"}:
        # Newsletter & content is distribution only if a channel action is present.
        if area == "newsletter & content":
            return bool(detect_channels(text) or DIST_GENERIC_RE.search(text))
        return True
    if detect_channels(text):
        return True
    if DIST_GENERIC_RE.search(text):
        return True
    if (task_type or "").strip().lower() in {"submit"} and detect_channels(text):
        return True
    return False


def classify(text: str, product_area: str = "", task_type: str = "") -> dict | None:
    if not is_distribution(text, product_area, task_type):
        return None
    channels = detect_channels(text)
    if not channels:
        if DIST_GENERIC_RE.search(text) or (product_area or "").strip().lower() in {"distribution", "product launch"}:
            channels = ["Distribution"]
        else:
            return None
    product = detect_product(text, product_area)
    return {
        "product": product,
        "channels": channels,
        "action_types": {ch: detect_action_type(text, ch) for ch in channels},
    }


def empty_row() -> dict:
    return {col: "" for col in COLUMNS}


def make_row(
    *,
    date_et: str = "",
    product: str = "",
    channel: str = "",
    action_type: str = "",
    status: str = "",
    live_url: str = "",
    ticket_id: str = "",
    owner_agent: str = "",
    cost: str = "",
    result_metrics: str = "",
    notes: str = "",
    source: str = "",
    log_key: str = "",
) -> dict:
    row = empty_row()
    row["date_et"] = date_et or now_et()
    row["product"] = (product or "Unspecified").strip()
    row["channel"] = (channel or "Unspecified").strip()
    action = (action_type or "submission").strip()
    row["action_type"] = action if action in ACTION_TYPES else "submission"
    row["status"] = normalize_status(status)
    row["live_url"] = normalize_url(live_url)
    row["ticket_id"] = (ticket_id or "").strip()
    row["owner_agent"] = (owner_agent or "").strip()
    row["cost"] = (cost or "").strip()
    row["result_metrics"] = (result_metrics or "").strip()
    row["notes"] = re.sub(r"[\t\r\n]+", " ", notes or "").strip()
    row["source"] = (source or "").strip()
    row["log_key"] = log_key or row_key(row)
    return row


def row_key(row: dict) -> str:
    url = normalize_url(row.get("live_url", ""))
    if url:
        # Drop tracking query noise but keep path and meaningful query (launch ids).
        return "url:" + url.split("#")[0].rstrip("/").lower()
    tid = (row.get("ticket_id") or "").strip()
    channel = (row.get("channel") or "").strip().lower()
    action = (row.get("action_type") or "").strip().lower()
    product = (row.get("product") or "").strip().lower()
    if tid:
        return f"ticket:{tid}|{channel}|{action}"
    return f"plain:{product}|{channel}|{action}|{(row.get('notes') or '')[:80].lower()}"


def log_path_for(queue: Path) -> Path:
    return Path(queue) / DEFAULT_LOG_NAME


def sheet_id_path(queue: Path) -> Path:
    return Path(queue) / DEFAULT_SHEET_ID_FILE


def read_log(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        rows = []
        for raw in reader:
            row = empty_row()
            for col in COLUMNS:
                row[col] = (raw.get(col) or "").strip()
            if any(row[col] for col in COLUMNS if col != "log_key"):
                if not row["log_key"]:
                    row["log_key"] = row_key(row)
                rows.append(row)
        return rows


def write_log(path: Path, rows: list[dict]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Stable-ish sort: date, product, channel, ticket
    def sort_key(row: dict):
        return (
            row.get("date_et") or "",
            row.get("product") or "",
            row.get("channel") or "",
            row.get("ticket_id") or "",
            row.get("log_key") or "",
        )

    ordered = sorted(rows, key=sort_key)
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", newline="", delete=False, dir=str(path.parent), prefix=".distribution-log."
    )
    try:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, delimiter="\t", lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        for row in ordered:
            out = {col: re.sub(r"[\t\r\n]+", " ", str(row.get(col, "") or "")) for col in COLUMNS}
            writer.writerow(out)
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        os.replace(handle.name, path)
    finally:
        try:
            os.unlink(handle.name)
        except FileNotFoundError:
            pass


def merge_row(existing: dict, incoming: dict) -> dict:
    merged = dict(existing)
    # Status: do not downgrade live/queued to planned; terminal states win
    # if incoming is more advanced or is blocked/rejected/removed.
    old_s = normalize_status(existing.get("status", ""))
    new_s = normalize_status(incoming.get("status", ""))
    if STATUS_RANK.get(new_s, 0) >= STATUS_RANK.get(old_s, 0):
        merged["status"] = new_s
    # Prefer a real URL.
    if normalize_url(incoming.get("live_url", "")) and not normalize_url(existing.get("live_url", "")):
        merged["live_url"] = normalize_url(incoming["live_url"])
    elif normalize_url(incoming.get("live_url", "")):
        merged["live_url"] = normalize_url(incoming["live_url"])
    for field in ("product", "channel", "action_type", "ticket_id", "owner_agent", "cost", "result_metrics", "date_et"):
        if incoming.get(field) and (not existing.get(field) or existing.get(field) in {"Unspecified", ""}):
            merged[field] = incoming[field]
        elif field == "ticket_id" and incoming.get("ticket_id") and incoming["ticket_id"] not in (existing.get("ticket_id") or ""):
            # Keep the first ticket id as primary; mention extras in notes.
            extra = incoming["ticket_id"]
            if extra not in (merged.get("notes") or ""):
                merged["notes"] = (merged.get("notes") or "") + ("; also " + extra if merged.get("notes") else "also " + extra)
        elif field == "date_et" and incoming.get("date_et") and existing.get("date_et"):
            # Keep the earlier date.
            if incoming["date_et"] < existing["date_et"]:
                merged["date_et"] = incoming["date_et"]
    if incoming.get("notes"):
        if incoming["notes"] not in (merged.get("notes") or ""):
            merged["notes"] = ((merged.get("notes") or "") + ("; " if merged.get("notes") else "") + incoming["notes"]).strip()
    if incoming.get("result_metrics") and incoming["result_metrics"] not in (merged.get("result_metrics") or ""):
        merged["result_metrics"] = (
            (merged.get("result_metrics") or "") + ("; " if merged.get("result_metrics") else "") + incoming["result_metrics"]
        ).strip()
    if incoming.get("source") and incoming["source"] not in (merged.get("source") or ""):
        merged["source"] = (
            (merged.get("source") or "") + ("," if merged.get("source") else "") + incoming["source"]
        )
    merged["log_key"] = existing.get("log_key") or row_key(merged)
    # If we now have a URL, prefer the URL key going forward only when the
    # existing key was already a URL key; otherwise keep ticket key so
    # planned rows without URLs stay distinct from later live listings.
    if merged["log_key"].startswith("url:") is False and normalize_url(merged.get("live_url", "")):
        pass
    return merged


def upsert_rows(path: Path, incoming: list[dict]) -> list[dict]:
    current = read_log(path)
    index = {}
    for i, row in enumerate(current):
        index[row["log_key"]] = i
        # Also index by URL and by ticket+channel for secondary matches.
    def find(row: dict) -> int | None:
        key = row["log_key"] or row_key(row)
        if key in index:
            return index[key]
        url = normalize_url(row.get("live_url", ""))
        if url:
            ukey = "url:" + url.split("#")[0].rstrip("/").lower()
            if ukey in index:
                return index[ukey]
        tid = (row.get("ticket_id") or "").strip()
        channel = (row.get("channel") or "").strip().lower()
        if tid:
            alt = f"ticket:{tid}|{channel}|{(row.get('action_type') or '').strip().lower()}"
            if alt in index:
                return index[alt]
            # Same ticket and channel, even if action_type shifted
            # (submission vs listing) after a result URL appeared.
            for key, idx in index.items():
                if key.startswith(f"ticket:{tid}|{channel}|"):
                    return idx
                other = current[idx]
                if (other.get("ticket_id") or "").strip() == tid and (other.get("channel") or "").strip().lower() == channel:
                    return idx
        return None

    incoming = [row for row in incoming if (row.get("channel") or "").strip().lower() not in {"", "(none)", "none", "(none; planning stage)"}]
    for row in incoming:
        if not row.get("log_key"):
            row["log_key"] = row_key(row)
        found = find(row)
        if found is None:
            index[row["log_key"]] = len(current)
            url = normalize_url(row.get("live_url", ""))
            if url:
                index["url:" + url.split("#")[0].rstrip("/").lower()] = len(current)
            current.append(row)
        else:
            current[found] = merge_row(current[found], row)
    current = collapse_by_url(current)
    write_log(path, current)
    return current


def collapse_by_url(rows: list[dict]) -> list[dict]:
    """Merge rows that share the same live URL, even if their log_keys differ."""
    out: list[dict] = []
    by_url: dict[str, int] = {}
    for row in rows:
        url = normalize_url(row.get("live_url", ""))
        if url:
            key = "url:" + url.split("#")[0].rstrip("/").lower()
            if key in by_url:
                out[by_url[key]] = merge_row(out[by_url[key]], row)
                continue
            by_url[key] = len(out)
        out.append(row)
    return out


def first_url(text: str) -> str:
    for match in URL_RE.findall(text or ""):
        url = normalize_url(match)
        if url:
            return url
    return ""


def firstline(path: Path) -> str:
    if not path.is_file():
        return ""
    with path.open(errors="replace", encoding="utf-8") as handle:
        return handle.readline().strip()


def read_text(path: Path, limit: int = 20000) -> str:
    if not path.is_file():
        return ""
    try:
        data = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return data[:limit]


RULES_CUTOFF_RE = re.compile(
    r"^(## Rules for every task|## HARD RULE|Board row: |Read first:.*TASK_RULES\.md)",
    re.I | re.M,
)


def task_text_for_classify(text: str) -> str:
    """Drop the standing rules appendix so its examples cannot fake a channel."""
    if not text:
        return ""
    match = RULES_CUTOFF_RE.search(text)
    if match:
        text = text[: match.start()]
    return text.strip()


def ticket_id_from_name(name: str) -> str:
    match = re.match(r"(T-\d+|SAF-\d+[a-zA-Z]?|LL-\d+|TEST-[A-Z0-9]+|C\d+|MUSE-\d+|D-\d+|SHORTS-\d+|JOBS-[A-Z0-9]+|UTIL-\d+|UPLOAD-RETRY|COMPANY-11|D\d+|M\d+|I\d+|R\d+|T\d+)", name)
    if match:
        return match.group(1)
    # Folders like T-385-merge-safe-dose-landing
    match = re.match(r"(T-\d+)", name)
    return match.group(1) if match else ""


def ticket_status_from_dir(directory: Path) -> str:
    result = firstline(directory / "RESULT.md") or firstline(directory / "result.md")
    if result:
        status = result.removeprefix("STATUS: ").strip().upper()
        verified = firstline(directory / "VERIFIED.md")
        if status == "SUCCESS":
            if verified.startswith("VERDICT: FAIL"):
                return "blocked"
            # A GitHub PR or a merge is not live unless four-state evidence says so.
            try:
                from delivery_outcomes import distribution_status_from_result
                body = read_text(directory / "RESULT.md", 20000)
                verified_body = read_text(directory / "VERIFIED.md", 4000) if (directory / "VERIFIED.md").is_file() else verified
                url = first_url(body)
                return distribution_status_from_result(body, url, verified_body)
            except Exception:
                body = read_text(directory / "RESULT.md", 20000)
                url = first_url(body)
                if "github.com/" in (url or "") and "/pull/" in (url or ""):
                    return "queued"
                if url.startswith("http") and "github.com" not in url:
                    return "live"
                return "queued"
        if status == "BLOCKED":
            return "blocked"
        if status == "FAILED":
            return "rejected"
    parent = directory.parent.name.lower()
    if parent in {"held", "parked"}:
        return "blocked"
    if parent in {"cancelled", "canceled", "superseded", "dropped"}:
        return "rejected" if parent != "superseded" else "removed"
    if parent in {"ready", "next-queue"}:
        return "queued" if parent == "ready" else "planned"
    if (directory / "TIMEOUT.md").is_file():
        return "blocked"
    return "queued"


def classify_ticket(directory: Path) -> list[dict]:
    directory = Path(directory)
    parts = []
    title_hint = ""
    task = task_text_for_classify(read_text(directory / "TASK.md", 40000))
    if task:
        parts.append(task)
        first = task.splitlines()[0].lstrip("# ").strip() if task.splitlines() else ""
        title_hint = first
    prompt = task_text_for_classify(read_text(directory / "PROMPT.md", 8000))
    if prompt:
        parts.append(prompt)
    # RESULT.md often has evidence URLs; do not let its paste of rules or
    # unrelated links set the product. Channel URLs are applied later.
    result = read_text(directory / "RESULT.md", 8000)
    if result:
        # Only the status line and the first 30 lines, with rules stripped.
        result_body = task_text_for_classify("\n".join(result.splitlines()[:30]))
        parts.append(result_body)
    parts.append(directory.name.replace("-", " "))
    blob = "\n".join(parts)
    area = ""
    if (directory / "CATEGORY").is_file():
        area = read_text(directory / "CATEGORY").splitlines()[0] if read_text(directory / "CATEGORY") else ""
    if not area and title_hint:
        area = title_hint
    info = classify(blob, product_area=area)
    if not info:
        return []
    tid = ticket_id_from_name(directory.name)
    owner = read_text(directory / "LANE").splitlines()[0] if (directory / "LANE").is_file() else ""
    status = ticket_status_from_dir(directory)
    url = first_url(read_text(directory / "RESULT.md", 20000)) or first_url(blob)
    date = ""
    if (directory / "RESULT.md").is_file():
        mtime = datetime.fromtimestamp(directory.joinpath("RESULT.md").stat().st_mtime, ET)
        date = now_et(mtime)
    elif (directory / "TASK.md").is_file():
        mtime = datetime.fromtimestamp(directory.joinpath("TASK.md").stat().st_mtime, ET)
        date = now_et(mtime)
    notes = firstline(directory / "TASK.md").lstrip("# ").strip() or directory.name
    rows = []
    for channel in info["channels"]:
        rows.append(
            make_row(
                date_et=date,
                product=info["product"],
                channel=channel,
                action_type=info["action_types"][channel],
                status=status,
                live_url=url if url and channel_matches_url(channel, url) else (url if len(info["channels"]) == 1 else ""),
                ticket_id=tid,
                owner_agent=owner,
                notes=notes,
                source="ticket-folder",
            )
        )
    return rows


def channel_matches_url(channel: str, url: str) -> bool:
    host = url.lower()
    hints = {
        "Chrome Web Store": "chromewebstore",
        "Product Hunt": "producthunt.com",
        "Uneed": "uneed.best",
        "DevHunt": "devhunt.org",
        "AlternativeTo": "alternativeto.net",
        "SaaSHub": "saashub.com",
        "Peerlist": "peerlist.io",
        "BetaList": "betalist.com",
        "Fazier": "fazier.com",
        "Indie Hackers": "indiehackers.com",
        "StackShare": "stackshare.io",
        "Reddit": "reddit.com",
        "r/forhire": "reddit.com/r/forhire",
        "Hacker News": "ycombinator.com",
        "X": "x.com",
        "YouTube": "youtube.com",
        "Patreon": "patreon.com",
        "Fiverr": "fiverr.com",
        "Upwork": "upwork.com",
        "GitHub awesome list": "github.com",
        "Edge Add-ons": "microsoft.com",
    }
    needle = hints.get(channel)
    return bool(needle and needle in host)


def record_ticket(queue: Path, directory: Path, event: str = "create") -> list[dict]:
    """Create or update log rows for a ticket directory. event is create or complete."""
    queue = Path(queue)
    directory = Path(directory)
    rows = classify_ticket(directory)
    if not rows:
        return []
    if event == "create":
        for row in rows:
            if row["status"] == "live":
                # A newly created ticket should not be marked live unless
                # RESULT.md already exists (replay). Otherwise planned/queued.
                if not (directory / "RESULT.md").is_file():
                    parent = directory.parent.name.lower()
                    row["status"] = "queued" if parent == "ready" else "planned"
    elif event == "complete":
        status = ticket_status_from_dir(directory)
        url = first_url(read_text(directory / "RESULT.md", 20000))
        for row in rows:
            row["status"] = status
            if url:
                row["live_url"] = url if channel_matches_url(row["channel"], url) or not row["live_url"] else row["live_url"]
            row["date_et"] = now_et()
    upsert_rows(log_path_for(queue), rows)
    return rows


# --- ingest / backfill ----------------------------------------------------

def iter_ticket_dirs(queue: Path, home: Path) -> list[Path]:
    dirs: list[Path] = []
    seen: set[str] = set()
    piles = [
        queue / "ready",
        queue / "held",
        queue / "parked",
        queue / "cancelled",
        queue / "canceled",
        queue / "completed",
        queue / "superseded",
        queue / "next-queue",
    ]
    for pile in piles:
        if not pile.is_dir():
            continue
        for item in pile.iterdir():
            if item.is_dir() and item.name not in seen and ticket_id_from_name(item.name):
                seen.add(item.name)
                dirs.append(item)
    if home.is_dir():
        for item in home.glob("T-*"):
            if item.is_dir() and item.name not in seen:
                seen.add(item.name)
                dirs.append(item)
    return dirs


def ingest_board_tasks(path: Path, source: str = "board-Tasks") -> list[dict]:
    rows = []
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        for raw in reader:
            title = raw.get("Title") or ""
            desc = raw.get("Description / acceptance criteria") or ""
            area = raw.get("Product/Area") or ""
            notes = raw.get("Notes") or ""
            result = raw.get("Result / PR link") or ""
            evidence = raw.get("Why (evidence)") or ""
            blob = "\n".join([raw.get("ID") or "", title, desc, area, notes, result, evidence])
            info = classify(blob, product_area=area)
            if not info:
                continue
            url = first_url(result) or first_url(blob)
            date = (raw.get("Created (ET)") or raw.get("Finished (ET)") or raw.get("Started (ET)") or "").strip()
            if date and "ET" not in date:
                date = date + " ET" if date else date
            for channel in info["channels"]:
                rows.append(
                    make_row(
                        date_et=date or now_et(),
                        product=info["product"] if info["product"] != "Unspecified" else (area or "Unspecified"),
                        channel=channel,
                        action_type=info["action_types"][channel],
                        status=raw.get("Status") or "",
                        live_url=url if url and (channel_matches_url(channel, url) or len(info["channels"]) == 1) else "",
                        ticket_id=(raw.get("ID") or "").strip(),
                        owner_agent=(raw.get("Agent") or "").strip(),
                        result_metrics=(result or "")[:240],
                        notes=title or notes,
                        source=source,
                    )
                )
    return rows


def ingest_board_distribution(path: Path, source: str = "board-Distribution") -> list[dict]:
    rows = []
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        for raw in reader:
            product = (raw.get("Product") or "").strip()
            channel = (raw.get("Channel") or "").strip()
            if not product and not channel:
                continue
            url = normalize_url(raw.get("URL of listing") or "")
            date = (raw.get("Date submitted") or raw.get("Date verified") or "").strip()
            if date and "ET" not in date and re.match(r"\d{4}-\d{2}-\d{2}", date):
                date = date + " 00:00 ET"
            evidence = raw.get("Evidence") or raw.get("Next step") or ""
            stalled = raw.get("Stalled?") or ""
            status = raw.get("Status") or ""
            if (stalled or "").strip().upper() == "STALLED" and normalize_status(status) not in {"rejected", "removed", "live"}:
                # Keep listed/scheduled as their mapped status; note the stall.
                pass
            rows.append(
                make_row(
                    date_et=date or now_et(),
                    product=product or "Unspecified",
                    channel=channel or "Unspecified",
                    action_type=detect_action_type(f"{channel} {evidence}", channel),
                    status=status,
                    live_url=url,
                    ticket_id=_ticket_in(f"{evidence} {raw.get('Next step') or ''} {raw.get('Owner') or ''}"),
                    owner_agent=(raw.get("Owner") or "").strip(),
                    result_metrics=(evidence or "")[:240],
                    notes=((raw.get("Next step") or "") + (" [" + stalled + "]" if stalled and stalled != "None" else "")).strip(),
                    source=source,
                )
            )
    return rows


def _ticket_in(text: str) -> str:
    match = re.search(r"\b(T-\d+|SAF-\d+[a-zA-Z]?|LL-\d+|TEST-[A-Z0-9]+)\b", text or "")
    return match.group(1) if match else ""


def ingest_board_open_items(path: Path, source: str = "board-Open-Items") -> list[dict]:
    rows = []
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        for raw in reader:
            blob = " ".join(str(v or "") for v in raw.values())
            typ = raw.get("type") or ""
            info = classify(blob, product_area=typ)
            if not info:
                continue
            url = first_url(blob)
            for channel in info["channels"]:
                rows.append(
                    make_row(
                        date_et=(raw.get("last update") or raw.get("date flagged") or now_et()),
                        product=info["product"],
                        channel=channel,
                        action_type=info["action_types"][channel],
                        status=raw.get("status") or "",
                        live_url=url,
                        ticket_id=_ticket_in(blob),
                        owner_agent=(raw.get("owner") or "").strip(),
                        notes=(raw.get("item") or "")[:240],
                        source=source,
                    )
                )
    return rows


def ingest_vouch_results(path: Path, source: str = "vouch-results") -> list[dict]:
    rows = []
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        for raw in reader:
            product = raw.get("product") or "Vouch"
            channel = raw.get("channel") or ""
            if not channel:
                continue
            date = (raw.get("date_submitted") or raw.get("date_verified") or "").strip()
            if date and re.match(r"\d{4}-\d{2}-\d{2}$", date):
                date = date + " 00:00 ET"
            rows.append(
                make_row(
                    date_et=date or now_et(),
                    product=product,
                    channel=channel,
                    action_type=detect_action_type(f"{channel} {raw.get('notes') or ''}", channel),
                    status=raw.get("status") or "",
                    live_url=raw.get("url") or "",
                    ticket_id=_ticket_in((raw.get("source") or "") + " " + (raw.get("notes") or "")),
                    owner_agent=(raw.get("owner") or "").strip(),
                    cost=(raw.get("cost_usd") or "").strip(),
                    result_metrics=(raw.get("measurable_result") or "")[:240],
                    notes=(raw.get("notes") or raw.get("next_step") or "")[:240],
                    source=source,
                )
            )
    return rows


def ingest_reddit_posts(path: Path, source: str = "reddit-posts") -> list[dict]:
    rows = []
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        for raw in reader:
            sub = raw.get("subreddit") or ""
            kind = (raw.get("kind") or "post").strip().lower()
            action = "comment" if kind == "comment" else "post"
            if sub.lower() == "forhire" or sub.lower() == "r/forhire":
                channel = "r/forhire"
                action = "offer"
            else:
                channel = "Reddit"
            date = (raw.get("posted_at_et") or "").strip()
            if date and "ET" not in date:
                date = date + " ET"
            rows.append(
                make_row(
                    date_et=date or now_et(),
                    product=detect_product(raw.get("title") or ""),
                    channel=channel,
                    action_type=action,
                    status="live",
                    live_url=raw.get("url") or "",
                    ticket_id=(raw.get("task_id") or "").strip(),
                    notes=(raw.get("title") or "")[:240],
                    source=source,
                )
            )
    return rows


def ingest_offer_state(path: Path, source: str = "offer-placements") -> list[dict]:
    if not path.is_file():
        return []
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    rows = []
    when = state.get("placement_at") or now_et()
    for url in state.get("placement_urls") or []:
        channel = "r/forhire" if "reddit.com/r/forhire" in url else ("Fiverr" if "fiverr.com" in url else "Offer page")
        action = "offer"
        rows.append(
            make_row(
                date_et=when if "ET" in str(when) else str(when) + " ET",
                product="Inbox Fix",
                channel=channel,
                action_type=action,
                status="live" if url else "planned",
                live_url=url,
                ticket_id="T-1829",
                result_metrics=f"paid_total={state.get('paid_total', 0)} verdict={state.get('verdict', '')}",
                notes="Offer placement recorded by check_offer_receipts.record_placement",
                source=source,
            )
        )
    return rows


def ingest_tasks_ledger(path: Path, source: str = "TASKS.tsv") -> list[dict]:
    rows = []
    if not path.is_file():
        return rows
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        for raw in reader:
            blob = " ".join(
                str(raw.get(k) or "")
                for k in ("id", "type", "success_condition", "next_action", "linear_issue", "proof_required")
            )
            info = classify(blob, task_type=raw.get("type") or "")
            if not info:
                continue
            url = first_url(blob)
            date = (raw.get("last_checked") or "").strip()
            for channel in info["channels"]:
                rows.append(
                    make_row(
                        date_et=date or now_et(),
                        product=info["product"],
                        channel=channel,
                        action_type=info["action_types"][channel],
                        status=raw.get("status") or "",
                        live_url=url,
                        ticket_id=(raw.get("id") or "").strip(),
                        owner_agent=(raw.get("owner") or "").strip(),
                        notes=(raw.get("success_condition") or "")[:240],
                        source=source,
                    )
                )
    return rows


def backfill(queue: Path, home: Path, board_dir: Path | None = None) -> dict:
    queue = Path(queue)
    home = Path(home)
    path = log_path_for(queue)
    counts = Counter()
    incoming: list[dict] = []

    if board_dir:
        board_dir = Path(board_dir)
        mapping = {
            "Tasks.tsv": ingest_board_tasks,
            "Distribution.tsv": ingest_board_distribution,
            "Open_Items.tsv": ingest_board_open_items,
        }
        for name, loader in mapping.items():
            file = board_dir / name
            if file.is_file():
                rows = loader(file)
                counts[f"board-{name.replace('.tsv', '')}"] = len(rows)
                incoming.extend(rows)
            else:
                counts[f"board-{name.replace('.tsv', '')}"] = 0

    vouch = queue / "projects" / "distribution" / "vouch-results.tsv"
    if vouch.is_file():
        rows = ingest_vouch_results(vouch)
        counts["vouch-results"] = len(rows)
        incoming.extend(rows)

    reddit = queue / "reddit-posts.tsv"
    if reddit.is_file():
        rows = ingest_reddit_posts(reddit)
        counts["reddit-posts"] = len(rows)
        incoming.extend(rows)

    offer = queue / "revenue" / "offer-receipts-1120" / "state.json"
    rows = ingest_offer_state(offer)
    counts["offer-placements"] = len(rows)
    incoming.extend(rows)

    tasks = queue / "TASKS.tsv"
    rows = ingest_tasks_ledger(tasks)
    counts["TASKS.tsv"] = len(rows)
    incoming.extend(rows)

    ticket_dirs = iter_ticket_dirs(queue, home)
    counts["ticket-folders-scanned"] = len(ticket_dirs)
    ticket_rows = []
    for directory in ticket_dirs:
        try:
            ticket_rows.extend(classify_ticket(directory))
        except OSError:
            continue
    counts["ticket-folders-matched"] = len(ticket_rows)
    incoming.extend(ticket_rows)

    upsert_rows(path, incoming)
    final = read_log(path)
    counts["unique-rows"] = len(final)
    counts["incoming-before-dedupe"] = len(incoming)
    return {"counts": dict(counts), "path": str(path), "rows": len(final)}


# --- sheets sync ----------------------------------------------------------

SHEET_TAB = "Log"
SUMMARY_TAB = "Summary"


def rows_to_values(rows: list[dict]) -> list[list[str]]:
    header = [
        "Date ET",
        "Product",
        "Channel",
        "Action type",
        "Status",
        "Live URL",
        "Ticket ID",
        "Owner agent",
        "Cost",
        "Result / metrics",
        "Notes",
        "Source",
        "Log key",
    ]
    values = [header]
    for row in rows:
        values.append([row.get(col, "") for col in COLUMNS])
    return values


def summary_values(rows: list[dict]) -> list[list[str]]:
    by_channel = Counter(r["channel"] or "(blank)" for r in rows)
    by_status = Counter(r["status"] or "(blank)" for r in rows)
    by_source = Counter()
    for row in rows:
        for part in (row.get("source") or "").split(","):
            part = part.strip()
            if part:
                by_source[part] += 1
    values = [["Distribution Log summary", now_et()], ["Total rows", str(len(rows))], [], ["Status", "Count"]]
    for status in STATUSES:
        values.append([status, str(by_status.get(status, 0))])
    for status, count in sorted(by_status.items()):
        if status not in STATUSES:
            values.append([status, str(count)])
    values.append([])
    values.append(["Channel", "Count"])
    for channel, count in by_channel.most_common():
        values.append([channel, str(count)])
    values.append([])
    values.append(["Source (a row may list more than one)", "Count"])
    for source, count in by_source.most_common():
        values.append([source, str(count)])
    return values


def _sheets_token() -> str:
    return (os.environ.get("GOOGLE_SHEETS_ACCESS_TOKEN") or "").strip()


def _sheets_request(method: str, url: str, token: str, payload=None) -> dict:
    data = None
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    request = Request(url, data=data, headers=headers, method=method)
    with urlopen(request, timeout=60) as response:
        body = response.read()
        return json.loads(body) if body else {}


def sync_sheet(queue: Path, spreadsheet_id: str = "", token: str = "") -> dict:
    queue = Path(queue)
    path = log_path_for(queue)
    rows = read_log(path)
    spreadsheet_id = spreadsheet_id or os.environ.get("DISTRIBUTION_LOG_SHEET_ID") or ""
    if not spreadsheet_id and sheet_id_path(queue).is_file():
        spreadsheet_id = sheet_id_path(queue).read_text(encoding="utf-8").strip().splitlines()[0].strip()
    token = token or _sheets_token()
    if not spreadsheet_id:
        return {"ok": False, "reason": "no-sheet-id", "rows": len(rows)}
    if not token:
        # COS audit Nov 20 2026: no token used to mean a silent skip (102 no-token passes).
        # Queue only changed rows for the signed-in Codex Google path (tools/google_outbox.py);
        # the outbox raises ALERT-GSYNC if writes stop landing.
        try:
            import google_outbox
            queued = google_outbox.enqueue_sheet_delta(
                queue, "distribution-log:" + SHEET_TAB, spreadsheet_id, SHEET_TAB, rows_to_values(rows),
                source="distribution_log.sync_sheet")
            queued += google_outbox.enqueue_sheet_delta(
                queue, "distribution-log:" + SUMMARY_TAB, spreadsheet_id, SUMMARY_TAB, summary_values(rows),
                chunk=200, source="distribution_log.sync_sheet")
            return {"ok": False, "reason": "queued-outbox", "queued_ops": queued, "rows": len(rows),
                    "spreadsheet_id": spreadsheet_id}
        except Exception as exc:
            return {"ok": False, "reason": f"no-token; outbox error {type(exc).__name__}: {exc}",
                    "rows": len(rows), "spreadsheet_id": spreadsheet_id}
    # Write Log and Summary. Clear first so deleted rows do not linger.
    try:
        log_values = rows_to_values(rows)
        sum_values = summary_values(rows)
        base = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values"
        _sheets_request(
            "POST",
            f"{base}:batchUpdate?valueInputOption=RAW",
            token,
            {
                "valueInputOption": "RAW",
                "data": [
                    {"range": f"{SHEET_TAB}!A1", "values": log_values, "majorDimension": "ROWS"},
                    {"range": f"{SUMMARY_TAB}!A1", "values": sum_values, "majorDimension": "ROWS"},
                ],
            },
        )
    except HTTPError as exc:
        return {"ok": False, "reason": f"http-{exc.code}", "rows": len(rows), "spreadsheet_id": spreadsheet_id}
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        return {"ok": False, "reason": type(exc).__name__, "rows": len(rows), "spreadsheet_id": spreadsheet_id}
    return {"ok": True, "rows": len(rows), "spreadsheet_id": spreadsheet_id}


def watchdog_sync(queue: Path) -> dict:
    """Rescan live queue piles and recently touched home tickets, then sync the Sheet.

    Full history lives under ~/T-* (thousands of folders). Watchdog only looks
    at ready/held/parked/cancelled/next-queue plus home T-* folders touched in
    the last 6 hours, so a frequent pass stays cheap. Creation and completion
    hooks already record tickets in the moment.
    """
    import time

    queue = Path(queue)
    home = Path.home()
    path = log_path_for(queue)
    incoming: list[dict] = []
    scanned = 0
    piles = [
        queue / "ready",
        queue / "held",
        queue / "parked",
        queue / "cancelled",
        queue / "canceled",
        queue / "completed",
        queue / "next-queue",
    ]
    dirs: list[Path] = []
    for pile in piles:
        if pile.is_dir():
            dirs.extend(item for item in pile.iterdir() if item.is_dir() and ticket_id_from_name(item.name))
    cutoff = time.time() - 6 * 3600
    if home.is_dir():
        for item in home.glob("T-*"):
            if not item.is_dir():
                continue
            try:
                if item.stat().st_mtime >= cutoff:
                    dirs.append(item)
            except OSError:
                continue
    seen: set[str] = set()
    for directory in dirs:
        if directory.name in seen:
            continue
        seen.add(directory.name)
        scanned += 1
        try:
            incoming.extend(classify_ticket(directory))
        except OSError:
            continue
    if incoming:
        upsert_rows(path, incoming)
    result = sync_sheet(queue)
    result["scanned"] = scanned
    result["matched"] = len(incoming)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_rec = sub.add_parser("record", help="Classify a ticket folder and upsert the log")
    p_rec.add_argument("directory")
    p_rec.add_argument("--event", choices=("create", "complete"), default="create")
    p_bf = sub.add_parser("backfill", help="Rebuild from the task board exports and Mini sources")
    p_bf.add_argument("--home", default=str(Path.home()))
    p_bf.add_argument("--board-dir", default="")
    sub.add_parser("sync-sheet", help="Push the TSV to the Distribution Log Google Sheet")
    sub.add_parser("watchdog-sync", help="Rescan tickets and push the Sheet")
    p_cls = sub.add_parser("classify", help="Print whether text is distribution work")
    p_cls.add_argument("text")
    p_cls.add_argument("--area", default="")
    args = parser.parse_args(argv)
    queue = Path(args.queue)
    if args.cmd == "record":
        rows = record_ticket(queue, Path(args.directory), event=args.event)
        print(json.dumps({"recorded": len(rows), "keys": [r["log_key"] for r in rows]}))
        return 0
    if args.cmd == "backfill":
        result = backfill(queue, Path(args.home), Path(args.board_dir) if args.board_dir else None)
        print(json.dumps(result, indent=2))
        return 0
    if args.cmd == "sync-sheet":
        print(json.dumps(sync_sheet(queue), indent=2))
        return 0
    if args.cmd == "watchdog-sync":
        print(json.dumps(watchdog_sync(queue), indent=2))
        return 0
    if args.cmd == "classify":
        print(json.dumps(classify(args.text, product_area=args.area), indent=2))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
