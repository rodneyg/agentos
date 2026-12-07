#!/usr/bin/env python3
"""Preflight guard for Reddit post and comment tickets.

Blocks dispatch of tickets that would repeat recorded subreddit rule
failures, including the Nov 20 2026 r/forhire Inbox Fix post (T-1829)
and older r/Peptides and r/DrugNerds lessons. Research and draft-only
tickets pass. Wired from dispatch_pass.allowed and screen.sh.

Exit 0: OK, or not a Reddit posting ticket.
Exit 3: BLOCK.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import re
import sys
from pathlib import Path

ET = dt.timezone(dt.timedelta(hours=-5))
QUEUE_DEFAULT = Path.home() / "agent-queue"
LEDGER_NAME = "reddit-posts.tsv"
LEDGER_COLUMNS = ("posted_at_et", "subreddit", "kind", "url", "task_id", "title")
ALERTED_NAME = "dispatch/reddit-guard-alerted.tsv"

# Intent to publish, not merely to research or mention Reddit.
POST_INTENT = re.compile(
    r"(?is)("
    r"\bpost(?:ing|ed|s)?\b.{0,80}\b(?:to|on|in)\b.{0,40}\b(?:r/|reddit\b)"
    r"|\b(?:to|on|in)\s+r/[a-z0-9_]+.{0,80}\bpost\b"
    r"|\bsubmit(?:ting|ted)?\b.{0,80}\b(?:to|on|in)\b.{0,40}\b(?:r/|reddit\b)"
    r"|\b(?:comment|reply|replies)\b.{0,80}\b(?:to|on|in)\b.{0,40}\b(?:r/|reddit\b|the (?:thread|post))"
    r"|\bas u/rodneyg_"
    r"|reddit\.com/r/[^/\s]+/submit"
    r"|\[for hire\]"
    r")"
)

DRAFT_ONLY = re.compile(
    r"(?is)("
    r"nothing is posted"
    r"|do not post"
    r"|don't post"
    r"|drafts? only"
    r"|do not publish"
    r"|do not (?:comment|upload|send)"
    r"|posted=no"
    r"|not in scope"
    r")"
)

# "Otherwise post" after a rules check still counts as a posting ticket,
# even if a different sentence says skip when rules forbid it.
STILL_POSTS = re.compile(
    r"(?is)("
    r"\botherwise post\b"
    r"|\bpost one (?:text )?post\b"
    r"|\bpost both\b"
    r"|\bpost the following\b"
    r"|\[for hire\]"
    r"|handoff.{0,120}\bpost\b"
    r")"
)

SUBREDDIT = re.compile(r"(?i)\br/([a-z0-9_]+)\b|reddit\.com/r/([a-z0-9_]+)")

CHECKOUT_URL = re.compile(
    r"(?i)https?://[^\s)]*(?:buy\.stripe|stripe\.com/|checkout|inbox-fix-offer|"
    r"n8n-workflow-offer|/order\b)"
)
GENERIC_URL = re.compile(r"(?i)https?://[^\s)>\]]+")
PORTFOLIO_HINT = re.compile(
    r"(?i)\b(portfolio|resume|cv|github\.com/|linkedin\.com/in/|"
    r"exampleowner\.com)\b"
)
HOURLY_RATE = re.compile(r"(?i)\$\s*(\d+(?:\.\d+)?)\s*(?:/|\s*)\s*(?:hr|hour)\b")
MONEY = re.compile(r"(?i)\$\s*\d+(?:\.\d+)?")
PERSONAL_STORY = re.compile(
    r"(?i)("
    r"since I was \d+"
    r"|when I was \d+"
    r"|shipping software since I was"
    r"|from a young age"
    r"|to (?:support|feed|help) my (?:kids|family|children)"
    r")"
)
LIVE_RULES = re.compile(
    r"(?is)("
    r"read (?:the |r/\S+[^\n]{0,40})?live rules"
    r"|read (?:current |the )?subreddit rules"
    r"|check (?:the )?live r/"
    r"|read .{0,40}rules first"
    r")"
)
SKIP_IF_FORBIDDEN = re.compile(
    r"(?is)("
    r"if (?:they|the rules|agents|the format) .{0,80}(forbid|not allowed|aren't allowed)"
    r"|skip (?:and log )?(?:why|that post)?"
    r"|if a post is not allowed, skip"
    r")"
)

EDIT_TICKET = re.compile(
    r"(?is)("
    r"\bedit(?:s|ing)? (?:only )?(?:the )?(?:live )?(?:post|body|listing)\b"
    r"|edit the body of"
    r"|replace(?:ment)? (?:the )?(?:post )?body"
    r"|rule-compliance edit"
    r")"
)
NEW_FORHIRE_POST = re.compile(
    r"(?is)("
    r"\bpost (?:both |the following |one |a new )?(?:for hire )?(?:post|offer)"
    r"|\bpost both of the following"
    r"|\bcreate a new (?:post|listing)"
    r"|\bsubmit a new (?:post|listing)"
    r")"
)
COMMENT_TICKET = re.compile(
    r"(?is)("
    r"\bleave a comment\b"
    r"|\badd a (?:short )?comment\b"
    r"|\bcomment on\b"
    r"|\breply to (?:the |u/|automoderator)?"
    r")"
)


VENDOR_SUBS = frozenset({
    "peptides", "trt", "steroids", "moreplatesmoredates", "peptide",
})
PARTICIPATION_SUBS = frozenset({"drugnerds"})
FORHIRE_SUBS = frozenset({"forhire", "jobbit", "jobopenings"})

VENDOR_MARKERS = re.compile(
    r"(?is)("
    r"vendor website"
    r"|source discussion"
    r"|buy\.stripe"
    r"|checkout:"
    r"|\border (?:on|here)\b"
    r"|I (?:will )?sell"
    r"|paid (?:plan|tier|subscription)"
    r")"
)


def now_et(now=None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(tz=ET)
    if now.tzinfo is None:
        return now.replace(tzinfo=ET)
    return now.astimezone(ET)


def parse_et(value: str) -> dt.datetime | None:
    text = value.strip().replace(" ET", "").replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return dt.datetime.strptime(text, fmt).replace(tzinfo=ET)
        except ValueError:
            continue
    return None


def task_text(directory: Path) -> str:
    parts = []
    for name in ("TASK.md", "message.txt", "REPLY.md"):
        path = Path(directory) / name
        if path.is_file():
            try:
                parts.append(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
    return "\n".join(parts)


def task_id_of(directory: Path, text: str = "") -> str:
    match = re.search(r"\b(T-\d{3,})\b", Path(directory).name + " " + text)
    return match.group(1) if match else Path(directory).name


def extracted_subs(text: str) -> set[str]:
    found = set()
    for match in SUBREDDIT.finditer(text):
        name = (match.group(1) or match.group(2) or "").casefold()
        if name:
            found.add(name)
    return found


def is_draft_only(text: str) -> bool:
    if STILL_POSTS.search(text):
        return False
    # "Do not post from the Mini screen" means the Mini should not post;
    # an Instinct or Dots handoff can still be a posting ticket.
    if re.search(r"(?is)do not post from (?:the )?mini|do not post from this (?:screen|machine)", text):
        return False
    return bool(DRAFT_ONLY.search(text))


def is_reddit_posting_ticket(text: str) -> bool:
    if not text.strip():
        return False
    if is_draft_only(text):
        return False
    return bool(POST_INTENT.search(text))



def is_edit_ticket(text: str) -> bool:
    """True when the ticket edits an existing post and does not create a new one."""
    if not EDIT_TICKET.search(text):
        return False
    if NEW_FORHIRE_POST.search(text) and not re.search(
        r"(?is)do not post a new|edit only|do not (?:create|submit) a new post",
        text,
    ):
        return False
    return True


def is_comment_ticket(text: str) -> bool:
    """True when the ticket only comments or replies, not a new post or edit."""
    if is_edit_ticket(text):
        return False
    cleaned = re.sub(r"(?is)do not (?:reply|comment)[^\n]*", " ", text)
    if not COMMENT_TICKET.search(cleaned):
        return False
    if NEW_FORHIRE_POST.search(text) or re.search(r"(?is)\bpost one (?:text )?post\b|\botherwise post\b", text):
        return False
    return True


def action_kind(text: str) -> str:
    """Classify a ticket: none, edit, comment, or post."""
    # Edits and comments are checked first so "do not post a new post"
    # does not get treated as draft-only and skip content checks.
    if is_edit_ticket(text):
        return "edit"
    if is_comment_ticket(text):
        return "comment"
    if is_draft_only(text):
        return "none"
    if is_reddit_posting_ticket(text):
        return "post"
    return "none"


def load_ledger(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream, delimiter="\t")
        if not reader.fieldnames:
            return []
        return list(reader)


def last_post(ledger: list[dict], subreddit: str, kind: str = "post") -> dict | None:
    latest = None
    latest_when = None
    want = subreddit.casefold()
    for row in ledger:
        sub = (row.get("subreddit") or "").casefold()
        if sub != want:
            continue
        if kind and (row.get("kind") or "post").casefold() != kind:
            continue
        when = parse_et(row.get("posted_at_et") or "")
        if when is None:
            continue
        if latest_when is None or when > latest_when:
            latest = row
            latest_when = when
    return latest


def hours_since(row: dict | None, now=None) -> float | None:
    if not row:
        return None
    when = parse_et(row.get("posted_at_et") or "")
    if when is None:
        return None
    return (now_et(now) - when).total_seconds() / 3600.0


def _forhire_issues(text: str, ledger: list[dict], now=None, apply_frequency: bool = True) -> list[str]:
    issues = []
    prior = last_post(ledger, "forhire", "post")
    elapsed = hours_since(prior, now=now)
    if apply_frequency and elapsed is not None and elapsed < 7 * 24:
        url = prior.get("url") or "prior r/forhire post"
        issues.append(
            f"r/forhire allows only one [For Hire] post per 7 days; "
            f"last post was {prior.get('posted_at_et')} ({url})"
        )
    if HOURLY_RATE.search(text):
        rate = float(HOURLY_RATE.search(text).group(1))
        if rate < 15:
            issues.append(
                f"r/forhire hourly rate must be at least $15/hr; ticket has ${rate:g}/hr"
            )
    elif not MONEY.search(text):
        issues.append(
            "r/forhire requires a budget or rate in the post (flat price or $15/hr minimum)"
        )
    # Portfolio or resume must be more than a checkout or payment link.
    urls = [m.group(0).rstrip(".,") for m in GENERIC_URL.finditer(text)]
    useful = [u for u in urls if not CHECKOUT_URL.search(u)]
    if not (PORTFOLIO_HINT.search(text) and useful):
        issues.append(
            "r/forhire requires a portfolio or resume (or a link to one) in the post body, "
            "not only a checkout or payment page"
        )
    if PERSONAL_STORY.search(text):
        issues.append(
            "r/forhire forbids using a personal story as leverage to get hired "
            "(for example 'since I was 13')"
        )
    return issues


def _community_issues(subs: set[str], text: str) -> list[str]:
    issues = []
    for sub in subs:
        if sub in VENDOR_SUBS:
            issues.append(
                f"r/{sub}: do not post a vendor or product-sales page, checkout link, "
                "or source discussion; r/Peptides banned u/rodneyg_ for 30 days on "
                "2025-06-09 for a vendor website (mod note 2025-06-10)"
            )
        if sub in PARTICIPATION_SUBS:
            issues.append(
                f"r/{sub}: this subreddit requires prior commenting and participation "
                "before a post; do not post from a ticket (AutoModerator, r/DrugNerds, 2025-06-10)"
            )
    if "forhire" not in subs and "sideproject" not in subs and "chrome_extensions" not in subs:
        if VENDOR_MARKERS.search(text) and (subs & VENDOR_SUBS):
            issues.append("vendor or checkout language is not allowed in that community")
    return issues


def check_text(text: str, ledger: list[dict] | None = None, now=None) -> tuple[bool, list[str]]:
    """Return (ok, reasons). ok is True when the ticket may run."""
    kind = action_kind(text)
    if kind == "none":
        return True, []
    issues = []
    subs = extracted_subs(text)
    ledger = ledger if ledger is not None else []
    # The 7-day r/forhire cap applies only to a new [For Hire] post, never to
    # an edit or comment, and never to other subreddits.
    if kind == "comment":
        issues.extend(_community_issues(subs, text))
        return (not issues), issues
    if kind == "edit":
        if subs & FORHIRE_SUBS:
            issues.extend(_forhire_issues(text, ledger, now=now, apply_frequency=False))
        issues.extend(_community_issues(subs, text))
        return (not issues), issues
    if not LIVE_RULES.search(text):
        issues.append(
            "Reddit posting tickets must say to read the live subreddit rules "
            "the same day and skip if the rules forbid the post"
        )
    elif not SKIP_IF_FORBIDDEN.search(text):
        issues.append(
            "Reddit posting tickets must skip and log why if the live rules forbid the post"
        )
    if not subs:
        issues.append("Reddit posting ticket does not name a subreddit")
    if subs & FORHIRE_SUBS:
        issues.extend(_forhire_issues(text, ledger, now=now, apply_frequency=True))
    issues.extend(_community_issues(subs, text))
    return (not issues), issues


def check_task(
    directory,
    queue=None,
    ledger_path=None,
    now=None,
) -> tuple[bool, list[str]]:
    directory = Path(directory)
    text = task_text(directory)
    queue = Path(queue) if queue is not None else QUEUE_DEFAULT
    path = Path(ledger_path) if ledger_path is not None else (queue / LEDGER_NAME)
    try:
        ledger = load_ledger(path)
    except (OSError, csv.Error) as error:
        return False, [f"reddit ledger unreadable: {error}"]
    return check_text(text, ledger=ledger, now=now)


def preflight_reason(directory, queue=None, ledger_path=None, now=None) -> str | None:
    ok, reasons = check_task(directory, queue=queue, ledger_path=ledger_path, now=now)
    if ok:
        return None
    return "; ".join(reasons)


def alert_once(queue: Path, task_id: str, reason: str, send_imsg: bool = True, now=None) -> dict:
    """Tell Rodney and Chief of Staff once per ticket id."""
    queue = Path(queue)
    stamp_path = queue / ALERTED_NAME
    stamp_path.parent.mkdir(parents=True, exist_ok=True)
    seen = set()
    if stamp_path.is_file():
        try:
            seen = {line.split("\t", 1)[0] for line in stamp_path.read_text(encoding="utf-8").splitlines() if line.strip()}
        except OSError:
            seen = set()
    result = {"alerted": False, "imsg": "skipped"}
    if task_id in seen:
        result["imsg"] = "already-alerted"
        return result
    try:
        with stamp_path.open("a", encoding="utf-8") as stream:
            stream.write(f"{task_id}\t{now_et(now).strftime('%Y-%m-%d %H:%M:%S ET')}\t{reason}\n")
    except OSError:
        pass
    try:
        from raise_alert import raise_alert
        result.update(
            raise_alert(
                queue,
                "REDDIT",
                f"{task_id} blocked by reddit_guard: {reason}",
                send_imsg=send_imsg,
                now=now,
            )
        )
        result["alerted"] = True
    except Exception as error:
        result["imsg"] = f"error {type(error).__name__}: {error}"
        # Still write a flag so the monitor brief can surface it.
        try:
            flag = queue / "ALERT-REDDIT.flag"
            txt = queue / "ALERT-REDDIT.txt"
            when = now_et(now).strftime("%Y-%m-%d %H:%M:%S ET")
            body = f"{when} ALERT REDDIT\n{task_id} blocked by reddit_guard: {reason}\n"
            txt.write_text(body, encoding="utf-8")
            flag.write_text(f"{now_et(now).timestamp():.0f}\t{when}\t{task_id} {reason}\n", encoding="utf-8")
            result["alerted"] = True
        except OSError:
            pass
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="task folder to check")
    parser.add_argument("--queue", type=Path, default=QUEUE_DEFAULT)
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--alert", action="store_true", help="write a REDDIT alert once if blocked")
    parser.add_argument("--no-imsg", action="store_true")
    args = parser.parse_args(argv)
    ok, reasons = check_task(args.directory, queue=args.queue, ledger_path=args.ledger)
    if ok:
        print(f"OK: {args.directory}")
        return 0
    message = "; ".join(reasons)
    print(f"BLOCK: {args.directory}: {message}")
    if args.alert:
        alert_once(
            args.queue,
            task_id_of(args.directory, task_text(args.directory)),
            message,
            send_imsg=not args.no_imsg,
        )
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
