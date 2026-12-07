#!/usr/bin/env python3
"""Inspect and update the local Gmail send queue, with a model-free duplicate guard.

This tool never sends mail. Before any send, call `check` (or `reserve`) with the draft body.
After a successful send, call `mark` or `record-sent` immediately so the
ledger and queue flip to sent in the same locked write. Do not wait until
the end of a batch.

Exit codes:
  0  ok / success
  2  usage or input error
  3  duplicate-blocked
  4  commercial-footer-blocked
  5  suppression-blocked
  6  relationship-blocked
  7  privacy-blocked
  8  domain-cap-blocked
  9  vouch-hold-blocked
  10 holiday-deferred (observed US federal holiday; next business day)
  11 held-dead-link or link check unavailable
  12 commitment-blocked (binding commitment or term concession; Rodney decides, Nov 24 2026)
  13 outreach-halted-or-paused (OUTREACH_HALT.flag, PAUSED, MEETING_PAUSE, or CUTOFF)
  14 bad-copy-blocked (company-as-product, X - X subject, team team, broken grammar)
  15 contact-exclusion-blocked (Company-04 / active-interview list needs Rodney first; Person-02, Person-01, FormerCo, PartnerCo always blocked)
  16 policy-block / 17 policy-hold (tools/policy.py)
  1  other error

t1444u: check/reserve also run tools/presend_gate.py (recipient, personalization,
duplicate-per-person-per-day, privacy, deliverability). Failures map to 3, 5, 7, 14 or 15
and the row stays held with the reason. This tool never sends mail.
"""
from __future__ import annotations

import argparse
import csv
import fcntl
import hashlib
import os
import re
import socket
import sys
import tempfile
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from html import unescape
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener
from zoneinfo import ZoneInfo

import products_registry
import relationship_guard
import privacy_guard
import holidays
import contact_send_guard
import consulting_copy
import presend_gate

ET = ZoneInfo("America/Detroit")
DEFAULT_QUEUE = Path.home() / "agent-queue" / "send-queue.tsv"
DEFAULT_LEDGER = Path.home() / "agent-queue" / "sent-ledger.tsv"
DEFAULT_INDEX = Path.home() / "agent-queue" / "gmail-sent-index.tsv"
DEFAULT_LOCK = Path.home() / "agent-queue" / "locks" / "send-queue.lock"
DEFAULT_SUPPRESSION = Path.home() / "agent-queue" / "suppression.tsv"
SUPPRESSION_FIELDS = ["email_norm", "added_at_et", "reason", "source"]
QUEUE_FIELDS = ["send_at_et", "task", "to", "subject", "gmail_draft_id", "status"]
COMMERCIAL_QUEUE_FIELDS = [*QUEUE_FIELDS, "commercial"]
LINK_HOLD = "held-dead-link"
HOLD_REASON = "hold_reason"
LINK_BLOCKED = 11
LINK_TIMEOUT_SECONDS = 4
HTTP_URL_RE = re.compile(r"""https?://[^\s<>"']+""", re.I)
SHARED_HOSTS = {"github.com", "apps.apple.com", "chromewebstore.google.com", "buy.stripe.com", "checkout.stripe.com"}
# Rodney t1155 (7:07 AM ET Nov 23): "Send without a postal address, I accept the risk." The footer is the opt-out line only.
COMMERCIAL_FOOTER = 'Reply "no thanks" and I won\'t follow up.'
OPT_OUT_RE = re.compile(
    r'(?:(?:please )?(?:reply|respond)(?: to this (?:email|message))?\s+'
    r'(?:with\s+)?["\']?(?:unsubscribe|opt[ -]out|stop|no thanks)["\']?(?:\s|[.!?,]|$)'
    r'|(?:unsubscribe|opt[ -]out)\s*:\s*(?:https?://[^\s<>]+|mailto:[^\s<>]+@[^\s<>]+))',
    re.I,
)
POSTAL_ADDRESS_RE = re.compile(
    r"(?:postal address:\s*)?"
    r"(?:\d+\s+[A-Z0-9][A-Z0-9 .#'/-]*|P\.?\s*O\.?\s+Box\s+\d+|PMB\s+\d+)"
    r"(?:,\s*|\n)(?:[A-Z][A-Z .'-]*),?\s+[A-Z]{2}\s+\d{5}(?:-\d{4})?"
    r"(?:,?\s+(?:USA|United States))?",
    re.I,
)
LEDGER_FIELDS = [
    "sent_at_et",
    "to_norm",
    "subject_norm",
    "body_hash",
    "to",
    "subject",
    "gmail_message_id",
    "thread_id",
    "source",
    "task",
    "status",
]
NEAR_IDENTICAL = 0.92
REPLY_PREFIX = re.compile(r"^\s*((re|fw|fwd)\s*:\s*)+", re.I)
WHITESPACE = re.compile(r"\s+")
EMAIL_RE = re.compile(r"([A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,})", re.I)


def queue_path() -> Path:
    return Path(os.environ.get("SEND_QUEUE_PATH", DEFAULT_QUEUE))


def queue_root() -> Path:
    if os.environ.get("SEND_QUEUE_PATH"):
        return Path(os.environ["SEND_QUEUE_PATH"]).parent
    if os.environ.get("SENT_LEDGER_PATH"):
        return Path(os.environ["SENT_LEDGER_PATH"]).parent
    if os.environ.get("AQ_ROOT"):
        return Path(os.environ["AQ_ROOT"])
    return DEFAULT_QUEUE.parent


def ledger_path() -> Path:
    return Path(os.environ.get("SENT_LEDGER_PATH", DEFAULT_LEDGER))


def index_path() -> Path:
    return Path(os.environ.get("GMAIL_SENT_INDEX_PATH", DEFAULT_INDEX))


def lock_path() -> Path:
    return Path(os.environ.get("SEND_QUEUE_LOCK", DEFAULT_LOCK))


def suppression_path() -> Path:
    return Path(os.environ.get("SUPPRESSION_PATH", DEFAULT_SUPPRESSION))


def now_et() -> datetime:
    return holidays.now_as_of().astimezone(ET)


def fmt_et(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ET)
    return dt.astimezone(ET).strftime("%Y-%m-%d %H:%M")


def parse_et(value: str) -> datetime | None:
    value = (value or "").strip()
    if not value:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            dt = datetime.strptime(value.replace("Z", "+0000") if fmt.endswith("%z") and value.endswith("Z") else value, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=ET)
            return dt.astimezone(ET)
        except ValueError:
            continue
    # ISO variants
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ET)
        return dt.astimezone(ET)
    except ValueError:
        return None


def normalize_recipient(value: str) -> str:
    text = (value or "").strip().lower()
    if not text:
        return ""
    found = EMAIL_RE.findall(text)
    if not found:
        return WHITESPACE.sub(" ", text)
    # Unique addresses, stable order
    seen = []
    for addr in found:
        if addr not in seen:
            seen.append(addr)
    return ",".join(seen)


def recipients_list(value: str) -> list[str]:
    text = (value or "").strip().lower()
    found = EMAIL_RE.findall(text)
    if found:
        seen = []
        for addr in found:
            if addr not in seen:
                seen.append(addr)
        return seen
    return [WHITESPACE.sub(" ", text)] if text else []



def load_suppression() -> set[str]:
    """Return normalized emails that must not be contacted."""
    path = suppression_path()
    if not path.exists():
        return set()
    blocked: set[str] = set()
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        for row in reader:
            raw = (row.get("email_norm") or row.get("email") or "").strip()
            if not raw or raw.startswith("#"):
                continue
            addr = normalize_recipient(raw)
            if addr:
                blocked.add(addr)
    return blocked


def suppressed_recipients(to: str) -> list[str]:
    blocked = load_suppression()
    return [addr for addr in recipients_list(to) if addr in blocked]


def preflight_suppression(to: str) -> bool:
    hits = suppressed_recipients(to)
    if not hits:
        return True
    print("suppression-blocked", file=sys.stderr)
    print(",".join(hits), file=sys.stderr)
    return False


def strip_reply_prefix(subject: str) -> str:
    return REPLY_PREFIX.sub("", subject or "").strip()


def is_reply_subject(subject: str) -> bool:
    return bool(REPLY_PREFIX.match(subject or ""))


def normalize_subject(value: str) -> str:
    text = (value or "").replace("\u2014", "-").replace("\u2013", "-")
    text = strip_reply_prefix(text)
    text = text.casefold().strip()
    text = WHITESPACE.sub(" ", text)
    return text


def body_hash(body: str | None) -> str:
    if body is None:
        return ""
    text = WHITESPACE.sub(" ", (body or "").strip()).casefold()
    if not text:
        return ""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def subjects_near(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    return SequenceMatcher(None, a, b).ratio() >= NEAR_IDENTICAL


def load_rows(path: Path, fields: list[str]) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f, delimiter="\t")
        if reader.fieldnames != fields:
            raise ValueError(f"{path} header does not match required columns: {fields}")
        return list(reader)


def load_queue() -> tuple[list[str], list[dict[str, str]]]:
    path = queue_path()
    if not path.exists():
        return QUEUE_FIELDS, []
    with path.open("r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f, delimiter="\t")
        fields = reader.fieldnames or []
        base = fields[:-1] if fields[-1:] == [HOLD_REASON] else fields
        if base not in (QUEUE_FIELDS, COMMERCIAL_QUEUE_FIELDS):
            raise ValueError(f"{path} requires the send queue columns with optional commercial and hold_reason columns")
        return fields, list(reader)


def is_commercial(row: dict[str, str]) -> bool:
    marker = (row.get("commercial") or "").strip().casefold()
    if marker in {"", "no", "false", "0"}:
        return False
    if marker in {"yes", "true", "1", "commercial"}:
        return True
    raise ValueError("invalid commercial marker; use yes or no")


def commercial_footer_fields(body: str | None) -> tuple[bool, bool]:
    """Opt-out instruction (required) and whether a postal address is present (informational only)."""
    lines = [line.strip() for line in (body or "").splitlines() if line.strip()]
    visible = [line for line in lines if not line.startswith(">")]
    has_optout = any(OPT_OUT_RE.match(line) for line in visible)
    has_address = any(POSTAL_ADDRESS_RE.fullmatch(line) for line in visible) or any(
        POSTAL_ADDRESS_RE.fullmatch(first + "\n" + second)
        for first, second in zip(lines, lines[1:])
    )
    return has_optout, has_address


def commercial_footer_allows(row: dict[str, str], body: str | None) -> bool:
    if not is_commercial(row):
        return True
    if commercial_footer_fields(body)[0]:
        return True
    print("commercial-footer-blocked", file=sys.stderr)
    print("Provide the draft body with an opt-out instruction. No postal address is required or allowed.", file=sys.stderr)
    return False


def queued_rows() -> list[dict[str, str]]:
    _, rows = load_queue()
    return [row for row in rows if row["status"].strip().casefold() == "queued"]


def subject_key(subject: str) -> str:
    return WHITESPACE.sub(" ", subject.strip()).casefold()


def preflight_footer(to: str, subject: str, body: str | None, draft_id: str, commercial: bool = False) -> bool:
    if commercial and not commercial_footer_allows({"commercial": "yes"}, body):
        return False
    recipients = set(recipients_list(to))
    for row in queued_rows():
        same_message = (
            bool(recipients.intersection(recipients_list(row["to"])))
            and subject_key(subject) == subject_key(row["subject"])
        )
        same_draft = bool(draft_id and row["gmail_draft_id"] == draft_id)
        if same_draft and not same_message:
            raise ValueError("draft ID does not match --to and --subject")
        if (same_message or same_draft) and not commercial_footer_allows(row, body):
            return False
    return True


def atomic_write(path: Path, fields: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fields, delimiter="\t", lineterminator="\n", extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
        os.chmod(path, 0o600)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


class FileLock:
    def __init__(self, path: Path):
        self.path = path
        self._fh = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a+", encoding="utf-8")
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._fh is not None:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            self._fh.close()
            self._fh = None


def owned_link_host(url: str, hosts: set[str]) -> str:
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").rstrip(".")
        default_port = 443 if parsed.scheme == "https" else 80
        if parsed.scheme not in {"http", "https"} or parsed.username is not None:
            return ""
        if parsed.port not in {None, default_port}:
            return ""
    except ValueError:
        return ""
    return host if host in hosts or host.endswith(".exampleowner.com") else ""


class OwnedLinkRedirects(HTTPRedirectHandler):
    def __init__(self, hosts: set[str]):
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not owned_link_host(newurl, self.hosts):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def dead_link(body: str | None) -> tuple[str, bool] | None:
    urls = HTTP_URL_RE.findall(unescape(body or ""))
    if not urls:
        return None
    hosts = {"exampleowner.com"}
    try:
        forbidden = products_registry.load_forbidden()
        for product in products_registry.load():
            for url in products_registry.all_urls(product):
                host = urlsplit(url).hostname
                if host and host not in SHARED_HOSTS and host.removeprefix("www.") not in forbidden:
                    hosts.add(host)
    except OSError:
        # The canonical family remains available in standalone queue copies.
        pass
    opener = build_opener(OwnedLinkRedirects(hosts))
    seen = set()
    unavailable = None
    for url in urls:
        url = url.rstrip(".,;:!?]")
        while url.endswith(")") and url.count(")") > url.count("("):
            url = url[:-1]
        host = owned_link_host(url, hosts)
        if not host or url in seen:
            continue
        seen.add(url)
        try:
            with opener.open(url, timeout=LINK_TIMEOUT_SECONDS):
                pass
        except HTTPError as error:
            error.close()
            if 400 <= error.code <= 599:
                return f"{host} returned HTTP {error.code}", True
            # Do not follow redirects to sites we do not own, including Stripe Checkout.
        except (URLError, OSError) as error:
            cause = error.reason if isinstance(error, URLError) else error
            problem = "timed out" if isinstance(cause, (TimeoutError, socket.timeout)) else "request failed"
            unavailable = (f"{host} {problem}", False)
    return unavailable


def preflight_links(to: str, subject: str, draft_id: str, issue: tuple[str, bool] | None) -> bool:
    """Inspect or persist a link hold while the caller holds the queue lock."""
    fields, rows = load_queue()
    recipients = set(recipients_list(to))
    queued = []
    for row in rows:
        if draft_id and draft_id != row["gmail_draft_id"]:
            continue
        if to and (recipients.isdisjoint(recipients_list(row["to"])) or
                   subject_key(subject) != subject_key(row["subject"])):
            if draft_id:
                raise ValueError("draft ID does not match --to and --subject")
            continue
        status = row["status"].strip().casefold()
        if status == LINK_HOLD:
            print(LINK_HOLD, row.get(HOLD_REASON, ""), file=sys.stderr)
            return False
        if status == "queued":
            queued.append(row)
    if issue is None:
        return True
    reason, confirmed = issue
    if confirmed and queued:
        if HOLD_REASON not in fields:
            fields.append(HOLD_REASON)
        for row in queued:
            row["status"] = LINK_HOLD
            row[HOLD_REASON] = reason
        atomic_write(queue_path(), fields, rows)
    print(LINK_HOLD if confirmed else "link-check-unavailable", reason, file=sys.stderr)
    return False


def within_days(sent_at: str, days: int, now: datetime | None = None) -> bool:
    dt = parse_et(sent_at)
    if dt is None:
        return True  # fail closed: treat undated rows as in-window
    now = now or now_et()
    return dt >= now - timedelta(days=days)


def iter_search_rows() -> list[tuple[str, dict[str, str]]]:
    """Rows from the ledger and the Gmail Sent index."""
    out: list[tuple[str, dict[str, str]]] = []
    for source, path, fields in (
        ("ledger", ledger_path(), LEDGER_FIELDS),
        ("gmail-sent", index_path(), LEDGER_FIELDS),
    ):
        if not path.exists():
            continue
        for row in load_rows(path, fields):
            out.append((source, row))
    return out


def find_duplicates(
    to: str,
    subject: str,
    body: str | None,
    days: int = 30,
    *,
    reply: bool = False,
    thread_id: str = "",
    message_id: str = "",
) -> list[dict[str, str]]:
    """Return matching prior sends. Replies (Re:/Fwd:, --reply, or --thread-id) allow new follow-up bodies and block resends of the same message/body."""
    to_addrs = recipients_list(to)
    subj_norm = normalize_subject(subject)
    outgoing_reply = is_reply_subject(subject) or bool(reply) or bool((thread_id or "").strip())
    digest = body_hash(body)
    want_mid = (message_id or "").strip()
    hits = []
    seen_ids = set()
    for source, row in iter_search_rows():
        status = (row.get("status") or "").strip().lower()
        if status in {"failed", "cancelled", "bounced", "bounce", "undeliverable", "delivery-failure"}:
            continue
        row_addrs = recipients_list(row.get("to") or "") or ([row.get("to_norm") or ""] if row.get("to_norm") else [])
        if "contact-b85e2156@example.com" in row_addrs:
            continue
        mid = (row.get("gmail_message_id") or "").strip()
        if want_mid and mid and mid == want_mid:
            rec = dict(row)
            rec["_source"] = source
            rec["_reason"] = "message-id"
            hits.append(rec)
            continue
        if not within_days(row.get("sent_at_et") or "", days):
            continue
        if not (set(to_addrs) & set(row_addrs)):
            continue
        row_subj = row.get("subject_norm") or normalize_subject(row.get("subject") or "")
        row_hash = (row.get("body_hash") or "").strip()
        same_hash = bool(digest and row_hash and digest == row_hash)
        same_subject = subjects_near(subj_norm, row_subj)
        # A legitimate follow-up reply on a thread with a different body is allowed; resending the same body is blocked.
        if outgoing_reply and not same_hash:
            continue
        if not (same_subject or same_hash):
            continue
        key = (mid, row.get("to_norm"), row_subj, row_hash, source)
        if key in seen_ids:
            continue
        seen_ids.add(key)
        rec = dict(row)
        rec["_source"] = source
        rec["_reason"] = "body-hash" if same_hash else "recipient+subject"
        hits.append(rec)
    return hits


def print_block(hits: list[dict[str, str]]) -> None:
    print("duplicate-blocked")
    for hit in hits:
        print(
            "\t".join(
                [
                    hit.get("_reason") or "",
                    hit.get("_source") or "",
                    hit.get("sent_at_et") or "",
                    hit.get("to") or "",
                    hit.get("subject") or "",
                    hit.get("gmail_message_id") or "",
                    hit.get("status") or "",
                ]
            )
        )


HOLD_FIELDS = ["send_at_et", "task", "to", "subject", "gmail_draft_id", "status", "hold_reason", "release_at_et", "resume_condition"]


def holds_path() -> Path:
    return Path(os.environ.get("SEND_QUEUE_HOLDS_PATH", str(queue_path().with_name("send-queue-holds.tsv"))))


def load_holds() -> list[dict[str, str]]:
    path = holds_path()
    if not path.exists():
        return []
    with path.open("r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f, delimiter="\t")
        return list(reader)


def write_holds(rows: list[dict[str, str]]) -> None:
    path = holds_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=HOLD_FIELDS, delimiter="\t", lineterminator="\n")
        w.writeheader()
        for row in rows:
            w.writerow({k: row.get(k, "") for k in HOLD_FIELDS})


def hold_key(row: dict[str, str]) -> tuple[str, str, str]:
    return (normalize_recipient(row.get("to") or ""), subject_key(row.get("subject") or ""), (row.get("task") or "").strip())


# t1459u (Rodney, Nov 26 2026): "Don't let the Monday outreach queue become another unverified
# bulk-send operation. Validate recipient fit, message quality, permissions, and duplicate prevention
# before execution." A held row may leave hold, and a scheduled sender may send a row, only when a
# per-item authorization row exists for (task, to, subject) naming who authorized it and recording
# that fit, permission, dedupe and copy were validated. Missing or unreadable file, or no matching
# row, means NOT authorized (fail closed). Ad hoc check/reserve calls are unchanged.
AUTH_FIELDS = ["task", "to", "subject", "authorized_by", "validated_at_et", "checks", "note"]
AUTH_REQUIRED_CHECKS = ("fit", "permission", "dedupe", "copy")
AUTH_GATE_TAG = "item-auth-gate"


def auth_path() -> Path:
    return Path(os.environ.get("SEND_AUTH_PATH", str(queue_path().with_name("send-authorizations.tsv"))))


def load_authorizations() -> list[dict[str, str]]:
    path = auth_path()
    if not path.exists():
        return []
    try:
        with path.open("r", newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f, delimiter="\t"))
    except Exception:  # noqa: BLE001 - unreadable file means not authorized
        return []


def send_authorization(row: dict[str, str]) -> tuple[bool, str]:
    """(True, '') only when a complete per-item authorization row matches task, recipients and subject."""
    task = (row.get("task") or "").strip()
    to_set = set(recipients_list(row.get("to") or ""))
    subj = subject_key(row.get("subject") or "")
    if not task or not to_set:
        return False, f"{AUTH_GATE_TAG}: row has no task or recipient"
    rows = load_authorizations()
    if not rows:
        return False, f"{AUTH_GATE_TAG}: {auth_path().name} missing or empty"
    for auth in rows:
        if (auth.get("task") or "").strip() != task:
            continue
        if set(recipients_list(auth.get("to") or "")) != to_set:
            continue
        if subject_key(auth.get("subject") or "") != subj:
            continue
        if not (auth.get("authorized_by") or "").strip():
            return False, f"{AUTH_GATE_TAG}: authorized_by is blank"
        checks = {c.strip().lower() for c in re.split(r"[,\s]+", auth.get("checks") or "") if c.strip()}
        missing = [c for c in AUTH_REQUIRED_CHECKS if c not in checks]
        if missing:
            return False, f"{AUTH_GATE_TAG}: validation not recorded for " + ",".join(missing)
        return True, ""
    return False, f"{AUTH_GATE_TAG}: no per-item authorization for {task} {row.get('to') or ''}"


def cmd_authorize(task: str, to: str, subject: str, authorized_by: str, checks: str, note: str = "") -> int:
    """Record a per-item send authorization after validation. Never sends mail. Idempotent."""
    if not task or not to or not subject or not authorized_by.strip():
        print("authorize requires --task, --to, --subject and --authorized-by", file=sys.stderr)
        return 2
    got = {c.strip().lower() for c in re.split(r"[,\s]+", checks or "") if c.strip()}
    missing = [c for c in AUTH_REQUIRED_CHECKS if c not in got]
    if missing:
        print("authorize refused: validation not recorded for " + ",".join(missing), file=sys.stderr)
        return 2
    row = {"task": task.strip(), "to": to.strip(), "subject": subject, "authorized_by": authorized_by.strip(),
           "validated_at_et": fmt_et(now_et()), "checks": ",".join(AUTH_REQUIRED_CHECKS), "note": note}
    with FileLock(lock_path()):
        ok, _ = send_authorization(row)
        if ok:
            print("already-authorized")
            return 0
        path = auth_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists() or path.stat().st_size == 0
        with path.open("a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=AUTH_FIELDS, delimiter="\t", lineterminator="\n", extrasaction="ignore")
            if new:
                w.writeheader()
            w.writerow(row)
    print("authorized")
    return 0


def should_release_hold(row: dict[str, str], now: datetime | None = None, recipient_tz: str = "") -> bool:
    """Auto-resume when release_at has arrived and the holiday/hours gate allows sending.

    Holds whose reason says send is not authorized, or that were parked by the
    pre-send gate (t1444u), stay held until a person changes the reason.
    """
    now = now or now_et()
    if presend_gate.no_auto_release(row.get("hold_reason") or "", row.get("resume_condition") or ""):
        return False
    release = parse_et(row.get("release_at_et") or "")
    if release is not None and now < release:
        return False
    gate = holidays.outreach_gate(now, recipient_tz=recipient_tz or None, kind="outreach")
    return bool(gate.allow)


def release_holds(now: datetime | None = None) -> list[dict[str, str]]:
    """Promote held-draft rows whose resume condition is met. Does not send mail."""
    now = now or now_et()
    holds = load_holds()
    if not holds:
        return []
    fields, queue_rows = load_queue()
    index = {(normalize_recipient(r.get("to") or ""), subject_key(r.get("subject") or ""), (r.get("task") or "").strip()): r for r in queue_rows}
    released = []
    remaining = []
    changed = False
    for hold in holds:
        if hold.get("status", "").strip().casefold() != "held-draft":
            remaining.append(hold)
            continue
        if not should_release_hold(hold, now):
            remaining.append(hold)
            continue
        # t1459u: fail closed. No staged body means the copy was never validated.
        if body_file_for(hold) is None:
            hold["hold_reason"] = "presend-gate: no staged body file; copy cannot be validated"
            hold["resume_condition"] = "manual-release: presend-gate failed; stage the body"
            remaining.append(hold)
            changed = True
            continue
        auth_ok, auth_why = send_authorization(hold)
        if not auth_ok:
            reason = hold.get("hold_reason") or ""
            if AUTH_GATE_TAG not in reason:
                hold["hold_reason"] = (reason + "; " if reason else "") + auth_why
                changed = True
            remaining.append(hold)
            continue
        gate_note = presend_hold_reason(hold, hard_only=True)
        if gate_note:
            hold["hold_reason"] = gate_note
            if "presend-gate" not in (hold.get("resume_condition") or ""):
                hold["resume_condition"] = "manual-release: presend-gate failed; fix the draft or the reason"
            remaining.append(hold)
            changed = True
            continue
        qrow = index.get(hold_key(hold))
        if qrow is not None and qrow.get("status", "").strip().casefold() == "held-draft":
            qrow["status"] = "queued"
            if hold.get("release_at_et") and not (qrow.get("send_at_et") or "").strip():
                qrow["send_at_et"] = hold["release_at_et"]
        released.append(hold)
    if changed and not released:
        write_holds(remaining)
    if released:
        write_holds(remaining)
        dest = queue_path()
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields, delimiter="\t", lineterminator="\n", extrasaction="ignore")
            w.writeheader()
            w.writerows(queue_rows)
    return released


def schedule_in_blackout(send_at: datetime, recipient_tz: str = "") -> bool:
    local = send_at.astimezone(holidays.resolve_tz(recipient_tz or None))
    return holidays.outreach_blackout(local.date()) is not None


def stage_copy_gate_note(to: str, subject: str, body: str | None, task: str = "") -> str:
    """Stage-time copy gate (Nov 25 2026, MON-1130-TOP10). Before this, drafts were staged without
    copy_gate metadata and only failed at send time, after the blackout, with nobody watching.
    Returns "" when the draft would pass at send time, otherwise a short hold note. Never blocks staging."""
    if not body or infer_reply_subject(subject):
        return ""
    try:
        import copy_gate
        meta = copy_gate.load_meta(queue_path().parent, task, to)
        item = dict(meta)
        item.update({"to": to, "subject": subject, "body": body, "task": task})
        res = copy_gate.evaluate(item)
    except Exception as exc:  # noqa: BLE001
        return f"copy-gate unavailable at stage time: {type(exc).__name__}"
    if res.get("passed"):
        return ""
    why = "; ".join((res.get("hard_fails") or []) + (res.get("reasons") or []))[:180]
    return f"COPY-GATE-WILL-HOLD score {res.get('score')} (add send-queue-bodies meta.json): {why}"


def infer_reply_subject(subject: str) -> bool:
    return bool(re.match(r"\s*(re|fwd?)\s*:", subject or "", re.I))


def cmd_draft(
    to: str,
    subject: str,
    body: str | None,
    task: str,
    draft_id: str = "",
    commercial: bool = True,
    name: str = "",
    company: str = "",
    recipient_tz: str = "",
    send_at: str = "",
    hold_reason: str = "",
    release_at: str = "",
) -> int:
    """Stage a first-touch draft. Never sends mail.

    If the intended send instant is inside the holiday blackout or outside 6 AM-5 PM
    ET, the row is held with a specific reason and a release_at that
    auto-resumes once the gate allows (typically Mon 6:01 AM ET after a Thursday holiday,
    then scattered through 6:00-7:30 AM ET).
    An explicit send_at inside the blackout is refused (exit 10) rather than stored
    as a due time.
    """
    if not preflight_contact_exclusion(to, subject, name=name, company=company, body=body, task=task):
        return 15
    tz = recipient_tz or ""
    resume = ""
    requested = parse_et(send_at) if send_at else None
    if requested is not None and schedule_in_blackout(requested, tz):
        print("holiday-blackout-blocked: will not schedule a send inside the blackout", file=sys.stderr)
        return 10
    when = requested or now_et()
    gate = holidays.outreach_gate(when, recipient_tz=tz or None, kind="outreach")
    with FileLock(lock_path()):
        if body and not preflight_privacy(subject, body):
            return 5
        if body and not preflight_commitment(subject, body):
            return 12
        if commercial and not preflight_footer(to, subject, body, draft_id, commercial=True):
            return 4
        hits = find_duplicates(to, subject, body)
        if hits:
            print_block(hits)
            return 3
        if suppressed_recipients(to):
            print("suppression-blocked", file=sys.stderr)
            return 7
        if not preflight_domain_cap(to, subject):
            return 8
        try:
            import holiday_greeting as _hg
            body = _hg.apply(body or "", subject=subject, task=task or "", mode="cold",
                             when=requested or when)
        except Exception:  # noqa: BLE001
            pass
        gate_note = stage_copy_gate_note(to, subject, body, task)
        if gate_note:
            print(gate_note, file=sys.stderr)
        hold = (not gate.allow) or bool(hold_reason)
        if hold and not hold_reason:
            if gate.holiday_name or "holiday" in (gate.reason or "").lower() or "holiday" in (gate.skip_reason() or "").lower():
                hold_reason = gate.skip_reason() or "holiday blackout"
                resume = "auto-release when outreach_gate allows (blackout ended and 6 AM-5 PM ET)"
            else:
                hold_reason = gate.skip_reason() or "outside scheduled send hours (6 AM to 5 PM ET)"
                resume = "auto-release at the next 6 AM-5 PM ET window that is not in the blackout"
        if hold and gate_note:
            hold_reason = (hold_reason or gate.skip_reason() or "held") + " | " + gate_note
        release_dt = parse_et(release_at) if release_at else (gate.defer_until if hold else None)
        if hold and release_dt is None:
            release_dt = holidays.next_outreach_open(when, tz or None)
        if hold and schedule_in_blackout(release_dt, tz):
            release_dt = holidays.next_outreach_open(release_dt, tz or None)
        if hold and release_dt is not None:
            try:
                import send_scatter
                taken = []
                for row in load_holds() + queued_rows():
                    t = parse_et(row.get("send_at_et") or row.get("release_at_et") or "")
                    if t:
                        taken.append(t)
                release_dt = send_scatter.next_open_slot(release_dt, taken=taken)
            except Exception:
                pass
        send_dt = requested if (requested and not hold) else (release_dt if hold else when)
        if send_dt and schedule_in_blackout(send_dt, tz):
            print("holiday-blackout-blocked: will not schedule a send inside the blackout", file=sys.stderr)
            return 10
        fields, rows = load_queue()
        row = {k: "" for k in fields}
        row["send_at_et"] = fmt_et(send_dt) if send_dt else ""
        row["task"] = task or draft_id
        row["to"] = to
        row["subject"] = subject
        row["gmail_draft_id"] = draft_id or ""
        row["status"] = "held-draft" if hold else "queued"
        if "commercial" in fields:
            row["commercial"] = "yes" if commercial else "no"
        rows.append(row)
        dest = queue_path()
        with dest.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields, delimiter="\t", lineterminator="\n", extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        if hold:
            holds = load_holds()
            holds.append({
                "send_at_et": row["send_at_et"],
                "task": row["task"],
                "to": to,
                "subject": subject,
                "gmail_draft_id": draft_id or "",
                "status": "held-draft",
                "hold_reason": hold_reason,
                "release_at_et": fmt_et(release_dt) if release_dt else row["send_at_et"],
                "resume_condition": resume if hold else "",
            })
            # resume may be unset if hold_reason was provided by caller
            if not holds[-1]["resume_condition"]:
                holds[-1]["resume_condition"] = "auto-release when outreach_gate allows at release_at_et"
            write_holds(holds)
        bodies = dest.with_name("send-queue-bodies")
        if body:
            try:
                import holiday_greeting as _hg
                body = _hg.apply(body, subject=subject, task=task or "", mode="cold", when=send_dt)
            except Exception:  # noqa: BLE001
                pass
            bodies.mkdir(parents=True, exist_ok=True)
            key = draft_id or (task or "draft") + "-" + normalize_recipient(to).replace("@", "_at_")
            (bodies / f"{key}.txt").write_text(body, encoding="utf-8")
    print(("held-draft" if hold else "queued") + "\t" + row["send_at_et"] + "\t" + (hold_reason or "ready") + "\t" + (fmt_et(release_dt) if hold and release_dt else ""))
    return 0


def cmd_due(draft_id: str = "", body: str | None = None) -> int:
    now = now_et()
    with FileLock(lock_path()):
        release_holds(now)
    if draft_id:
        with FileLock(lock_path()):
            if not preflight_links("", "", draft_id, None):
                return LINK_BLOCKED
    printed = blocked = False
    for row in queued_rows():
        if draft_id and row["gmail_draft_id"] != draft_id:
            continue
        scheduled = parse_et(row["send_at_et"])
        if scheduled is None or scheduled > now:
            continue
        if schedule_in_blackout(scheduled):
            continue
        due_gate = holidays.outreach_gate(
            now,
            is_reply=holidays.is_reply_contact(row.get("subject") or "", body or ""),
            kind="email",
        )
        if not due_gate.allow:
            continue
        if not commercial_footer_allows(row, body):
            blocked = True
            continue
        if body is not None:
            issue = dead_link(body)
            with FileLock(lock_path()):
                if not preflight_links(row["to"], row["subject"], draft_id, issue):
                    return LINK_BLOCKED
        print("\t".join(row[field] for field in QUEUE_FIELDS))
        printed = True
    if not printed:
        print("No due drafts cleared preflight." if blocked else "No queued drafts are due.")
    return 4 if blocked and draft_id else 0


def cmd_summary() -> int:
    _, rows = load_queue()
    counts: dict[str, int] = {}
    for row in rows:
        status = row["status"].strip().lower() or "(blank)"
        counts[status] = counts.get(status, 0) + 1
    print(f"Total: {len(rows)}")
    for status in sorted(counts):
        print(f"{status}: {counts[status]}")
    return 0


DOMAIN_SEND_CAP = int(os.environ.get("DOMAIN_SEND_CAP", "2"))   # 1 original plus at most 1 requested redirect per company domain


def preflight_domain_cap(to: str, subject: str, *, reply: bool = False, thread_id: str = "") -> bool:
    """T-12307 (Nov 23 2026): a redirect task reached partnerships@ at a domain already contacted, because the non-commercial
    path skips the relationship guard. Any new (non-reply) send is capped per company domain, commercial or not."""
    if reply or (thread_id or "").strip() or re.match(r"\s*(re|fwd?)\s*:", subject or "", re.I):
        return True
    path = Path(os.environ.get("SENT_LEDGER_PATH") or relationship_guard.ledger_path())
    if not path.exists():
        return True
    for addr in recipients_list(to):
        dom = addr.rsplit("@", 1)[-1].lower()
        if not dom or relationship_guard.is_public_domain(dom):
            continue
        sent = set()
        with path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh, delimiter="\t"):
                if (row.get("status") or "").strip().lower() != "sent":
                    continue
                for a in relationship_guard.EMAIL_RE.findall(row.get("to") or row.get("to_norm") or ""):
                    if a.lower().endswith("@" + dom):
                        sent.add(a.lower())
        if addr.lower() not in sent and len(sent) >= DOMAIN_SEND_CAP:
            print(f"domain-cap-blocked {dom} already has {len(sent)} sent addresses", file=sys.stderr)
            return False
    return True


VOUCH_URL = os.environ.get("VOUCH_URL", "https://vouch.exampleowner.com/")


def vouch_status() -> int:
    """HTTP status of the live Vouch page (cached 5 min in state/vouch-live.json). VOUCH_STATUS_OVERRIDE is for tests."""
    ov = os.environ.get("VOUCH_STATUS_OVERRIDE")
    if ov:
        return int(ov)
    import json, time, urllib.request, urllib.error
    cache = Path(os.environ.get("AQ_ROOT") or Path(__file__).resolve().parent.parent) / "state" / "vouch-live.json"
    try:
        c = json.loads(cache.read_text())
        if time.time() - c["at"] < 300:
            return int(c["status"])
    except Exception:  # noqa: BLE001
        pass
    try:
        code = urllib.request.urlopen(urllib.request.Request(VOUCH_URL, headers={"User-Agent": "Mozilla/5.0"}), timeout=15).status
    except urllib.error.HTTPError as e:
        code = e.code
    except Exception:  # noqa: BLE001
        code = 0
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"at": time.time(), "status": code}))
    except OSError:
        pass
    return code


def preflight_vouch_hold(subject: str, body: str | None) -> bool:
    """Rodney/parent Nov 23 7:48 AM ET: no Vouch partner mail or listings while the live Vouch page is not HTTP 200
    (Vercel billing pause returns 402). Any send that mentions Vouch is blocked until the page is back."""
    if not re.search(r"\bvouch\b", f"{subject or ''}\n{body or ''}", re.I):
        return True
    code = vouch_status()
    if code == 200:
        return True
    print(f"vouch-hold-blocked live page returned HTTP {code}", file=sys.stderr)
    return False


def preflight_privacy(subject: str, body: str | None) -> bool:
    hits = privacy_guard.find_pii((subject or "") + "\n" + (body or ""))
    if hits:
        print("privacy-blocked: " + "; ".join(hits), file=sys.stderr)
        print("Remove personal details (street address, phone). Needs Rodney's approval first.", file=sys.stderr)
        return False
    return True


def preflight_commitment(subject: str, body: str | None) -> bool:
    """Rodney, Nov 24 2026: agents never make binding commitments or concede terms (discounts, free work, exclusivity,
    indemnity, long payment terms) without him. Counterparty check, outbound direction."""
    res = relationship_guard.counterparty_check((subject or "") + "\n" + (body or ""), "outbound")
    if res["hold"]:
        relationship_guard.log_counterparty("send_queue", (subject or "")[:80], res)
        print("commitment-blocked: " + res["summary"], file=sys.stderr)
        print("A binding commitment or term concession needs Rodney's approval. Draft it for him instead.", file=sys.stderr)
        return False
    return True


def preflight_halt_or_pause(*, reply: bool = False, thread_id: str = "", subject: str = "", body: str | None = None) -> bool:
    if reply or (thread_id or "").strip() or holidays.is_reply_contact(subject or "", body or ""):
        return True
    root = queue_root()
    for rel in ("state/OUTREACH_HALT.flag", "PAUSED", "MEETING_PAUSE", "CUTOFF"):
        if (root / rel).exists():
            print(f"outreach-halted-or-paused: {rel}", file=sys.stderr)
            return False
    return True


def preflight_copy(subject: str, body: str | None, *, commercial: bool = False, company: str = "") -> bool:
    if not commercial or body is None:
        return True
    errs = consulting_copy.lint_bad_outreach_copy(subject or "", body or "", company=company or "")
    if errs:
        print("bad-copy-blocked: " + "; ".join(errs), file=sys.stderr)
        return False
    return True


def preflight_holiday(
    to: str,
    subject: str,
    body: str | None,
    *,
    reply: bool = False,
    urgent: bool = False,
    kind: str = "email",
    recipient_tz: str = "",
    now: datetime | None = None,
) -> bool:
    """Rodney, Nov 24 2026: defer first-touch person contact on observed US federal holidays."""
    result = holidays.outreach_gate(
        now,
        recipient_tz=recipient_tz or None,
        is_reply=reply or holidays.is_reply_contact(subject or "", body or ""),
        urgent=urgent,
        kind=kind or "email",
    )
    if result.allow:
        return True
    print(result.skip_reason(), file=sys.stderr)
    return False



def preflight_contact_exclusion(to: str, subject: str = "", name: str = "", company: str = "", body: str | None = "", task: str = "") -> bool:
    """Rodney, Nov 25 2026: Company-04 and active-interview contacts go to him first. Always-block list never lifts."""
    task_dir = None
    if task:
        # ticket may be a raw id, a folder name, or a path
        raw = Path(task)
        if raw.is_dir():
            task_dir = raw
        else:
            env_dir = os.environ.get("AQ_TASK_DIR") or ""
            if env_dir and Path(env_dir).is_dir():
                task_dir = Path(env_dir)
    elif os.environ.get("AQ_TASK_DIR"):
        env_dir = os.environ["AQ_TASK_DIR"]
        if Path(env_dir).is_dir():
            task_dir = Path(env_dir)
    return contact_send_guard.preflight(to, subject=subject or "", name=name or "", company=company or "", body=body or "", task_dir=task_dir)


def body_file_for(row: dict[str, str]) -> Path | None:
    """Locate the staged body for a queue or hold row. Never creates or sends anything."""
    root = queue_path().parent
    to = (row.get("to") or "").strip()
    task = (row.get("task") or "").strip()
    addr = to.lower().replace("@", "_at_")
    cands = [
        root / "send-queue-bodies" / f"{task}-{addr}.txt",
        root / "send-queue-bodies" / f"{(row.get('gmail_draft_id') or '')}.txt",
    ]
    for path in cands:
        if path.is_file():
            return path
    return None


def presend_hold_reason(row: dict[str, str], body: str | None = None, hard_only: bool = False) -> str:
    """If the pre-send gate would block this row, return a hold reason; else ''.

    hard_only (used at auto-release) keeps a row held for recipient, privacy,
    same-person, or bounce failures. Personalization is still enforced at
    check/reserve so a holiday hold can lift and then fail at send time.
    """
    if body is None:
        path = body_file_for(row)
        body = path.read_text(encoding="utf-8") if path else None
    if body is None:
        return ""
    result = _presend_result(
        to=row.get("to") or "",
        subject=row.get("subject") or "",
        body=body,
        task=row.get("task") or "",
        when=parse_et(row.get("send_at_et") or row.get("release_at_et") or "") or now_et(),
        self_key=((row.get("task") or "").strip(), row.get("to") or "", row.get("subject") or ""),
    )
    if hard_only:
        reasons = result.get("hard_reasons") or []
        if not reasons:
            return ""
        return "presend-gate: " + "; ".join(reasons)
    if result.get("passed"):
        return ""
    return "presend-gate: " + presend_gate.format_reasons(result)


def _presend_result(*, to: str, subject: str, body: str | None, task: str = "",
                    name: str = "", company: str = "", reply: bool = False,
                    thread_id: str = "", when=None, cc: str = "", bcc: str = "",
                    self_key: tuple[str, str, str] | None = None) -> dict:
    try:
        _, queue_rows = load_queue()
    except Exception:
        queue_rows = []
    try:
        hold_rows = load_holds()
    except Exception:
        hold_rows = []
    try:
        ledger_rows = load_rows(ledger_path(), LEDGER_FIELDS) if ledger_path().exists() else []
    except Exception:
        ledger_rows = []
    return presend_gate.evaluate(
        to=to, subject=subject, body=body, task=task, name=name, company=company,
        reply=reply, thread_id=thread_id, when=when or now_et(), cc=cc, bcc=bcc,
        queue_rows=queue_rows, hold_rows=hold_rows, ledger_rows=ledger_rows,
        self_key=self_key or (task, to, subject),
    )


def preflight_presend(to: str, subject: str, body: str | None, *, task: str = "",
                      name: str = "", company: str = "", reply: bool = False,
                      thread_id: str = "", cc: str = "", bcc: str = "") -> bool:
    """t1444u pre-send gate. Prints presend-gate-blocked and returns False on failure."""
    result = _presend_result(
        to=to, subject=subject, body=body, task=task, name=name, company=company,
        reply=reply, thread_id=thread_id, cc=cc, bcc=bcc,
    )
    if result.get("passed"):
        return True
    print("presend-gate-blocked " + presend_gate.format_reasons(result), file=sys.stderr)
    return False


def preflight_presend_exit(to: str, subject: str, body: str | None, **kwargs) -> int:
    result = _presend_result(to=to, subject=subject, body=body, **kwargs)
    if result.get("passed"):
        return 0
    print("presend-gate-blocked " + presend_gate.format_reasons(result), file=sys.stderr)
    return int(result.get("exit_code") or 14)


def preflight_policy(to: str, subject: str, body: str | None, *, reply: bool = False, thread_id: str = "",
                     name: str = "", company: str = "", task: str = "", urgent: bool = False) -> int:
    """Rodney t1392u: the one shared policy entry point (tools/policy.py). 0 allow, 16 block, 17 hold."""
    try:
        import policy
    except Exception as exc:  # noqa: BLE001 - fail closed for a send
        print(f"policy-hold: policy module unavailable ({type(exc).__name__})", file=sys.stderr)
        return 17
    task_dir = ""
    if task and Path(task).is_dir():
        task_dir = str(task)
    elif os.environ.get("AQ_TASK_DIR") and Path(os.environ["AQ_TASK_DIR"]).is_dir():
        task_dir = os.environ["AQ_TASK_DIR"]
    d = policy.check({"kind": "email", "queue": str(queue_root()), "to": to, "subject": subject or "",
                      "body": body or "", "body_unknown": body is None, "reply": bool(reply or thread_id),
                      "thread_id": thread_id, "name": name, "company": company, "task_dir": task_dir,
                      "urgent": urgent, "caller": "send_queue"})
    if d.allowed:
        return 0
    print(f"policy-{d.verdict}: [{d.rule}] {d.reason}", file=sys.stderr)
    return d.exit_code


def cmd_check(to: str, subject: str, body: str | None, draft_id: str = "", commercial: bool = False, name: str = "", company: str = "", reply: bool = False, urgent: bool = False, kind: str = "email", recipient_tz: str = "", thread_id: str = "", message_id: str = "", task: str = "") -> int:
    if not preflight_contact_exclusion(to, subject, name=name, company=company, body=body, task=task):
        return 15
    if not preflight_halt_or_pause(reply=reply, thread_id=thread_id, subject=subject, body=body):
        return 13
    if not preflight_copy(subject, body, commercial=commercial, company=company):
        return 14
    if not preflight_suppression(to):
        return 5
    if not preflight_privacy(subject, body):
        return 7
    if not preflight_commitment(subject, body):
        return 12
    if not preflight_holiday(to, subject, body, reply=reply or bool(thread_id), urgent=urgent, kind=kind, recipient_tz=recipient_tz):
        return 10
    if not preflight_domain_cap(to, subject, reply=reply, thread_id=thread_id):
        return 8
    issue = dead_link(body)
    with FileLock(lock_path()):
        if not preflight_links(to, subject, draft_id, issue):
            return LINK_BLOCKED
    if not preflight_vouch_hold(subject, body):
        return 9
    if commercial and not relationship_guard.preflight_relationship(to, name=name, company=company):
        return 6
    if not preflight_footer(to, subject, body, draft_id, commercial=commercial):
        return 4
    hits = find_duplicates(to, subject, body, reply=reply, thread_id=thread_id, message_id=message_id)
    if hits:
        print_block(hits)
        return 3
    prc = preflight_policy(to, subject, body, reply=reply, thread_id=thread_id, name=name, company=company,
                           task=task, urgent=urgent)
    if prc:
        return prc
    psc = preflight_presend_exit(to, subject, body, task=task, name=name, company=company,
                                reply=reply, thread_id=thread_id)
    if psc:
        return psc
    print("ok")
    return 0


def _append_row(path: Path, fields: list[str], row: dict[str, str]) -> None:
    """Append one row to a shared TSV. Callers already hold send-queue.lock.

    Append-only (Nov 21, 2026): shared ledgers are never rewritten by reserve,
    record-sent or mark. A pending reserve stays and a later sent row for the
    same to+subject is appended; readers treat the newest row as current.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    new_file = not path.exists() or path.stat().st_size == 0
    if not new_file:
        with path.open("r", encoding="utf-8") as f:
            header = f.readline().rstrip("\n").split("\t")
        if header != fields:
            raise ValueError(f"{path} header does not match required columns: {fields}")
    with path.open("a", newline="", encoding="utf-8") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            if not new_file:
                # Make sure we start on a fresh line.
                with path.open("rb") as rf:
                    rf.seek(0, os.SEEK_END)
                    if rf.tell() > 0:
                        rf.seek(-1, os.SEEK_END)
                        if rf.read(1) != b"\n":
                            f.write("\n")
            writer = csv.DictWriter(f, fieldnames=fields, delimiter="\t", lineterminator="\n", extrasaction="ignore")
            if new_file:
                writer.writeheader()
            writer.writerow(row)
            f.flush()
            os.fsync(f.fileno())
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    if new_file:
        os.chmod(path, 0o600)


def _upsert_ledger_and_index(row: dict[str, str], also_index: bool) -> None:
    """Locked append-only write to the ledger (and Gmail Sent index)."""
    def append(path: Path) -> None:
        mid = row.get("gmail_message_id") or ""
        if mid and path.exists():
            for existing in load_rows(path, LEDGER_FIELDS):
                if existing.get("gmail_message_id") == mid and existing.get("status") == row.get("status"):
                    return  # idempotent retry, already recorded
        _append_row(path, LEDGER_FIELDS, row)

    append(ledger_path())
    if also_index:
        append(index_path())


def _mark_queue_row(draft_id: str, message_id: str) -> None:
    path = queue_path()
    if not path.exists():
        if draft_id:
            raise ValueError("queue file does not exist")
        return
    fields, rows = load_queue()
    if not draft_id:
        return
    found = [row for row in rows if row["gmail_draft_id"] == draft_id]
    if len(found) != 1:
        raise ValueError(f"expected one matching draft id, found {len(found)}")
    row = found[0]
    if row["status"].strip().lower() == "sent":
        raise ValueError("draft is already marked sent")
    row["status"] = "sent"
    atomic_write(path, fields, rows)
    print(f"Marked {draft_id} sent ({message_id}).")


def ledger_row(*, to: str, subject: str, body: str | None, message_id: str, thread_id: str, task: str, source: str, status: str, sent_at: str | None) -> dict[str, str]:
    return {
        "sent_at_et": sent_at or fmt_et(now_et()),
        "to_norm": normalize_recipient(to),
        "subject_norm": normalize_subject(subject),
        "body_hash": body_hash(body),
        "to": to.strip(),
        "subject": subject,
        "gmail_message_id": message_id,
        "thread_id": thread_id,
        "source": source,
        "task": task,
        "status": status,
    }


def cmd_reserve(to: str, subject: str, body: str | None, task: str, draft_id: str, commercial: bool = False, name: str = "", company: str = "", reply: bool = False, urgent: bool = False, kind: str = "email", recipient_tz: str = "", thread_id: str = "", message_id: str = "") -> int:
    if not preflight_contact_exclusion(to, subject, name=name, company=company, body=body, task=task):
        return 15
    if not preflight_halt_or_pause(reply=reply, thread_id=thread_id, subject=subject, body=body):
        return 13
    if not preflight_copy(subject, body, commercial=commercial, company=company):
        return 14
    if not preflight_suppression(to):
        return 5
    if not preflight_privacy(subject, body):
        return 7
    if not preflight_commitment(subject, body):
        return 12
    issue = dead_link(body)
    with FileLock(lock_path()):
        if not preflight_halt_or_pause(reply=reply, thread_id=thread_id, subject=subject, body=body):
            return 13
        if not preflight_copy(subject, body, commercial=commercial, company=company):
            return 14
        if not preflight_suppression(to):
            return 5
        if not preflight_privacy(subject, body):
            return 7
        if not preflight_holiday(to, subject, body, reply=reply or bool(thread_id), urgent=urgent, kind=kind, recipient_tz=recipient_tz):
            return 10
        if not preflight_domain_cap(to, subject, reply=reply, thread_id=thread_id):
            return 8
        if not preflight_links(to, subject, draft_id, issue):
            return LINK_BLOCKED
        if not preflight_vouch_hold(subject, body):
            return 9
        if commercial and not relationship_guard.preflight_relationship(to, name=name, company=company):
            return 6
        if not preflight_footer(to, subject, body, draft_id, commercial=commercial):
            return 4
        hits = find_duplicates(to, subject, body, reply=reply, thread_id=thread_id, message_id=message_id)
        if hits:
            print_block(hits)
            return 3
        prc = preflight_policy(to, subject, body, reply=reply, thread_id=thread_id, name=name, company=company,
                               task=task, urgent=urgent)
        if prc:
            return prc
        psc = preflight_presend_exit(to, subject, body, task=task, name=name, company=company,
                                    reply=reply, thread_id=thread_id)
        if psc:
            return psc
        row = ledger_row(
            to=to,
            subject=subject,
            body=body,
            message_id="",
            thread_id="",
            task=task or draft_id,
            source="reserve",
            status="pending",
            sent_at=fmt_et(now_et()),
        )
        _upsert_ledger_and_index(row, also_index=False)
    print("reserved")
    print("\t".join([row["sent_at_et"], row["to_norm"], row["subject_norm"], row["body_hash"] or "-", task or "", draft_id or ""]))
    return 0


def cmd_record_sent(
    *,
    to: str,
    subject: str,
    body: str | None,
    message_id: str,
    thread_id: str,
    task: str,
    draft_id: str,
    sent_at: str | None,
    skip_check: bool,
) -> int:
    if not message_id:
        raise ValueError("message_id is required")
    if not (task or "").strip():
        raise ValueError("record-sent requires --task (ticket id)")

    with FileLock(lock_path()):
        if not skip_check:
            hits = find_duplicates(to, subject, body, thread_id=thread_id, message_id=message_id)
            # Allow the just-reserved pending row for this same message; block real prior sends.
            hits = [
                h
                for h in hits
                if not (
                    h.get("status") == "pending"
                    and h.get("to_norm") == normalize_recipient(to)
                    and h.get("subject_norm") == normalize_subject(subject)
                    and not h.get("gmail_message_id")
                )
            ]
            # If this message id is already recorded, this is a retry of record-sent, not a new send.
            already = [h for h in hits if h.get("gmail_message_id") == message_id]
            hits = [h for h in hits if h.get("gmail_message_id") != message_id]
            if hits:
                print_block(hits)
                return 3
            if already:
                if draft_id:
                    try:
                        _mark_queue_row(draft_id, message_id)
                    except ValueError as exc:
                        if "already marked sent" not in str(exc):
                            raise
                print(f"already-recorded {message_id}")
                return 0
        row = ledger_row(
            to=to,
            subject=subject,
            body=body,
            message_id=message_id,
            thread_id=thread_id,
            task=task or "",
            source="gmail-sent",
            status="sent",
            sent_at=sent_at,
        )
        _upsert_ledger_and_index(row, also_index=True)
        try:  # t1392u: the shared policy ledger refuses an identical send from any other path
            import policy
            policy.record({"kind": "email", "queue": str(queue_root()), "to": to, "subject": subject or "",
                           "body": body or "", "task": task})
        except Exception:  # noqa: BLE001
            pass
        if draft_id:
            _mark_queue_row(draft_id, message_id)
        else:
            print(f"Recorded {message_id} sent.")
    return 0



def cmd_record_bounce(to: str, message_id: str = "", reason: str = "", subject: str = "", sent_at: str = "") -> int:
    import relationship_guard as rg
    addr = rg.record_bounce(to, bounced_at=sent_at or fmt_et(now_et()), message_id=message_id, reason=reason, subject=subject)
    print(f"recorded-bounce\t{addr}")
    return 0


def cmd_mark(draft_id: str, status: str, message_id: str, body: str | None) -> int:
    if status != "sent":
        raise ValueError("status must be sent")
    path = queue_path()
    with FileLock(lock_path()):
        fields, rows = load_queue()
        found = [row for row in rows if row["gmail_draft_id"] == draft_id]
        if len(found) != 1:
            raise ValueError(f"expected one matching draft id, found {len(found)}")
        qrow = found[0]
        if qrow["status"].strip().lower() == "sent":
            raise ValueError("draft is already marked sent")
        hits = find_duplicates(qrow["to"], qrow["subject"], body)
        hits = [h for h in hits if h.get("gmail_message_id") != message_id]
        # Pending reserve for this same item is fine.
        hits = [
            h
            for h in hits
            if not (
                h.get("status") == "pending"
                and h.get("to_norm") == normalize_recipient(qrow["to"])
                and h.get("subject_norm") == normalize_subject(qrow["subject"])
                and not h.get("gmail_message_id")
            )
        ]
        if hits:
            print_block(hits)
            return 3
        row = ledger_row(
            to=qrow["to"],
            subject=qrow["subject"],
            body=body,
            message_id=message_id,
            thread_id="",
            task=qrow.get("task") or "",
            source="gmail-sent",
            status="sent",
            sent_at=fmt_et(now_et()),
        )
        qrow["status"] = "sent"
        atomic_write(path, fields, rows)
        _upsert_ledger_and_index(row, also_index=True)
    print(f"Marked {draft_id} sent ({message_id}).")
    return 0


def cmd_backfill(from_path: Path) -> int:
    """Ingest a TSV of Gmail Sent rows into the index and ledger (idempotent by message id)."""
    fields = None
    with from_path.open("r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f, delimiter="\t")
        fields = reader.fieldnames
        incoming = list(reader)
    if not incoming:
        print("No rows to backfill.")
        return 0
    added = 0
    updated = 0
    with FileLock(lock_path()):
        ledger = load_rows(ledger_path(), LEDGER_FIELDS) if ledger_path().exists() else []
        index = load_rows(index_path(), LEDGER_FIELDS) if index_path().exists() else []
        by_id_l = {r.get("gmail_message_id"): r for r in ledger if r.get("gmail_message_id")}
        by_id_i = {r.get("gmail_message_id"): r for r in index if r.get("gmail_message_id")}
        def _thread_match(mapping, tid, to_norm, subj_norm, digest):
            if not tid:
                return None
            existing = mapping.get(tid)
            if not existing or existing.get("status") != "sent":
                return None
            if existing.get("to_norm") != to_norm or existing.get("subject_norm") != subj_norm:
                return None
            eh = (existing.get("body_hash") or "").strip()
            if eh and digest and eh != digest:
                return None
            return existing
        for raw in incoming:
            mid = (raw.get("gmail_message_id") or raw.get("id") or "").strip()
            to = (raw.get("to") or "").strip()
            subject = raw.get("subject") or ""
            # PM-022: a thread-derived value is not a provider message id.
            if mid.lower().startswith("thread:"):
                mid = ""
            tid = (raw.get("thread_id") or raw.get("threadId") or "").strip()
            if (not mid and not tid) or not to or normalize_recipient(to) == "contact-b85e2156@example.com":
                continue
            sent_at = raw.get("sent_at_et") or raw.get("date") or ""
            dt = parse_et(sent_at)
            if dt is not None:
                sent_at = fmt_et(dt)
            body = raw.get("body") or raw.get("snippet") or None
            # Snippets are not full bodies; hash only when a body column was supplied.
            digest = body_hash(raw.get("body")) if raw.get("body") not in (None, "") else (raw.get("body_hash") or "")
            row = {
                "sent_at_et": sent_at,
                "to_norm": normalize_recipient(to),
                "subject_norm": normalize_subject(subject),
                "body_hash": digest,
                "to": to,
                "subject": subject,
                "gmail_message_id": mid,
                "thread_id": tid,
                "source": (raw.get("source") or "").strip() or "gmail-sent-backfill",
                "task": (raw.get("task") or "").strip(),
                "status": "sent",
            }
            target_l = by_id_l.get(mid) or _thread_match(by_id_l, row["thread_id"], row["to_norm"], row["subject_norm"], row["body_hash"])
            if target_l is not None:
                if not row["body_hash"] and target_l.get("body_hash"):
                    row["body_hash"] = target_l["body_hash"]
                if not row["task"] and target_l.get("task"):
                    row["task"] = target_l["task"]
                if target_l.get("source") == "gmail-sent":
                    row["source"] = "gmail-sent"
                old_mid = target_l.get("gmail_message_id")
                target_l.update(row)
                if old_mid and old_mid != mid and by_id_l.get(old_mid) is target_l:
                    del by_id_l[old_mid]
                if mid:
                    by_id_l[mid] = target_l
                updated += 1
            else:
                ledger.append(row)
                if mid:
                    by_id_l[mid] = row
                added += 1
            target_i = by_id_i.get(mid) or _thread_match(by_id_i, row["thread_id"], row["to_norm"], row["subject_norm"], row["body_hash"])
            if target_i is not None:
                if not row["body_hash"] and target_i.get("body_hash"):
                    row["body_hash"] = target_i["body_hash"]
                if not row["task"] and target_i.get("task"):
                    row["task"] = target_i["task"]
                if target_i.get("source") == "gmail-sent":
                    row["source"] = "gmail-sent"
                old_mid_i = target_i.get("gmail_message_id")
                target_i.update(row)
                if old_mid_i and old_mid_i != mid and by_id_i.get(old_mid_i) is target_i:
                    del by_id_i[old_mid_i]
                if mid:
                    by_id_i[mid] = target_i
            else:
                index.append(row)
                if mid:
                    by_id_i[mid] = row
        atomic_write(ledger_path(), LEDGER_FIELDS, ledger)
        atomic_write(index_path(), LEDGER_FIELDS, index)
    print(f"Backfilled ledger+index from {from_path}: added={added} updated={updated} total_ledger={len(ledger)} total_index={len(index)}")
    return 0


def read_body(args: argparse.Namespace) -> str | None:
    if getattr(args, "body_file", None):
        return Path(args.body_file).read_text(encoding="utf-8")
    if getattr(args, "body", None) is not None:
        return args.body
    return None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Send queue and duplicate-send guard (never sends mail).")
    p.add_argument("command", nargs="?", help="due | summary | mark | check | reserve | record-sent | record-bounce | backfill | draft | authorize")
    p.add_argument("rest", nargs="*", help="positional args for mark / backfill")
    p.add_argument("--to")
    p.add_argument("--subject")
    p.add_argument("--body")
    p.add_argument("--body-file")
    p.add_argument("--message-id")
    p.add_argument("--thread-id", default="")
    p.add_argument("--task", default="")
    p.add_argument("--draft-id")
    p.add_argument("--sent-at")
    p.add_argument("--from", dest="from_path")
    p.add_argument("--skip-check", action="store_true")
    p.add_argument("--commercial", action="store_true", help="Require a compliant commercial footer even if the row is not queued.")
    p.add_argument("--name", default="", help="Recipient full name for the relationship guard.")
    p.add_argument("--company", default="", help="Recipient company for the relationship guard.")
    p.add_argument("--reason", default="", help="Bounce reason for record-bounce.")
    p.add_argument("--reply", action="store_true", help="This is a reply to someone who contacted us.")
    p.add_argument("--urgent", action="store_true", help="Genuinely urgent or time-sensitive; holiday gate does not defer.")
    p.add_argument("--kind", default="email", help="Contact kind (email, follow-up, linkedin, dm, meeting, application).")
    p.add_argument("--tz", default="", help="Recipient IANA time zone for holiday deferral (default America/Detroit).")
    p.add_argument("--send-at", default="", help="Requested send time (America/Detroit unless ISO offset given). Refused if inside the blackout.")
    p.add_argument("--hold-reason", default="", help="If set, stage as held-draft with this reason.")
    p.add_argument("--release-at", default="", help="When a held draft should auto-release.")
    p.add_argument("--authorized-by", default="", help="authorize: who approved this item (Rodney message id or standing rule).")
    p.add_argument("--checks", default="", help="authorize: validations done, must include fit,permission,dedupe,copy.")
    p.add_argument("--note", default="", help="authorize: short validation note.")
    return p


def main(argv: list[str]) -> int:
    # Preserve the original compact interface.
    if argv == ["due"]:
        return cmd_due()
    if argv == ["summary"]:
        return cmd_summary()
    if len(argv) == 4 and argv[0] == "mark" and not argv[1].startswith("-"):
        return cmd_mark(argv[1], argv[2], argv[3], None)

    parser = build_parser()
    args = parser.parse_args(argv)
    cmd = args.command
    if cmd is None:
        print(
            "Usage: send_queue.py due [--draft-id ID --body-file F] | summary | mark <gmail_draft_id> sent <message_id> | "
            "check --to ADDR --subject TEXT [--draft-id ID] [--body-file F] | "
            "reserve --to ADDR --subject TEXT [--body-file F] [--task T] [--draft-id ID] | "
            "record-sent --to ADDR --subject TEXT --message-id ID --task T [--draft-id ID] [--body-file F] | "
            "backfill --from FILE.tsv",
            file=sys.stderr,
        )
        return 2
    if cmd == "due":
        body = read_body(args)
        if body is not None and not args.draft_id:
            raise ValueError("due requires --draft-id when a body is supplied")
        return cmd_due(args.draft_id or "", body)
    if cmd == "summary":
        return cmd_summary()
    if cmd == "mark":
        rest = args.rest
        if len(rest) == 3:
            return cmd_mark(rest[0], rest[1], rest[2], read_body(args))
        if args.draft_id and args.message_id:
            return cmd_mark(args.draft_id, "sent", args.message_id, read_body(args))
        raise ValueError("mark requires <gmail_draft_id> sent <message_id>")
    if cmd == "check":
        if not args.to or args.subject is None:
            raise ValueError("check requires --to and --subject")
        return cmd_check(args.to, args.subject, read_body(args), args.draft_id or "", commercial=args.commercial, name=args.name, company=args.company, reply=args.reply, urgent=args.urgent, kind=args.kind, recipient_tz=args.tz, thread_id=args.thread_id or "", message_id=args.message_id or "", task=args.task or "")
    if cmd == "reserve":
        if not args.to or args.subject is None:
            raise ValueError("reserve requires --to and --subject")
        return cmd_reserve(args.to, args.subject, read_body(args), args.task, args.draft_id or "", commercial=args.commercial, name=args.name, company=args.company, reply=args.reply, urgent=args.urgent, kind=args.kind, recipient_tz=args.tz, thread_id=args.thread_id or "", message_id=args.message_id or "")
    if cmd in {"record-sent", "record_sent"}:
        if not args.to or args.subject is None or not args.message_id:
            raise ValueError("record-sent requires --to, --subject, and --message-id")
        return cmd_record_sent(
            to=args.to,
            subject=args.subject,
            body=read_body(args),
            message_id=args.message_id,
            thread_id=args.thread_id or "",
            task=args.task or "",
            draft_id=args.draft_id or "",
            sent_at=args.sent_at,
            skip_check=args.skip_check,
        )
    if cmd in {"record-bounce", "record_bounce"}:
        if not args.to:
            raise ValueError("record-bounce requires --to")
        return cmd_record_bounce(args.to, message_id=args.message_id or "", reason=args.reason or "", subject=args.subject or "", sent_at=args.sent_at or "")
    if cmd == "backfill":
        src = args.from_path or (args.rest[0] if args.rest else "")
        if not src:
            raise ValueError("backfill requires --from FILE.tsv")
        return cmd_backfill(Path(src))
    if cmd == "draft":
        if not args.to or args.subject is None:
            raise ValueError("draft requires --to and --subject")
        return cmd_draft(
            args.to,
            args.subject,
            read_body(args),
            args.task or "",
            args.draft_id or "",
            commercial=args.commercial,
            name=args.name,
            company=args.company,
            recipient_tz=args.tz,
            send_at=getattr(args, "send_at", "") or "",
            hold_reason=getattr(args, "hold_reason", "") or "",
            release_at=getattr(args, "release_at", "") or "",
        )
    if cmd == "authorize":
        return cmd_authorize(args.task or "", args.to or "", args.subject or "", args.authorized_by or "",
                             args.checks or "", args.note or "")
    print(f"Unknown command: {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
