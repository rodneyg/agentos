#!/usr/bin/env python3
"""Check an application against local Jobs exports, company exclusions, and posting age.

Pre-submit (every apply route, including executor handoff scripts):

  python3 ~/agent-queue/tools/apply_guard.py "Company" "Role" --url "https://..."

Add `--resume PATH` (resumes/<role-slug>/ folder, resume.md or PDF) to run the resume tailoring gate
(Rodney, Dec 5 2026, rules/RESUME_TAILORING_RULE.md): a missing resume, or one identical to candidate/base.txt
by normalized text, or with invented content, prints "BLOCK: NEEDS_TAILOR ..." and exits 3 (the role goes back to
the queue, never dropped). `--require-resume` makes a missing --resume itself a block.

Exit 3 means do not submit. The posting-date gate reads ATS-embedded dates
(Rippling createdOn, Greenhouse first_published, Ashby publishedDate, Lever
createdAt, Teamtailor article:published_time, JSON-LD datePosted, and Comeet
time_updated as a fallback). A posting older than the campaign window (job_campaign
max_posting_age_months in config/policy_rules.json, three months; t1459u) is blocked. An
unknown date is also blocked unless a fallback date is found. Visible page
text is not enough; the raw payload must be parsed. Cap-only callers may omit
--url and --html.
"""
import argparse
from collections import Counter
import csv
from datetime import datetime, date
import fcntl
import json
from pathlib import Path
import re
import sys
import time
import unicodedata
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import job_rules  # noqa: E402  single source for job filters (t1459u)

HOME = Path.home()
DEFAULT_CSV = HOME / "jobs-ai-roles-r12-1117/jobs-all-1117.csv"
EXCLUSIONS = Path(__file__).resolve().parent.parent / "playbooks/apply-exclusions.txt"
RECONCILIATION = HOME / "agent-queue/apply-reconciliation.tsv"
RECONCILIATION_COLUMNS = ("status", "company", "role", "source", "csv_row", "reason")
CAP = job_rules.company_cap()
ALIASES = {
    "zip co": "zip",
    "zip co limited": "zip",
    "fivetran dbt labs": "fivetran",
    "fivetran and dbt labs": "fivetran",
    "dbt labs": "fivetran",
}
APPLIED = re.compile(
    r"^(?:applied|application (?:submitted|received)|submitted|confirmation received|"
    r"rejected|interview(?:ing|ed)?|recruiter reply|tech(?:nical)? assessment|"
    r"in review queue|offer(?: received| accepted| declined)?|hired)\b"
)


VIA_BOARD = re.compile(r"\s*\(\s*via\s+[^)]+\)\s*$", re.I)


def employer_name(company):
    """Strip a trailing '(via Board)' attribution. Company-12 the employer stays; a via-Company-12 listing does not."""
    return VIA_BOARD.sub("", company or "").strip()


# Whole-token suffixes stripped from the end of a normalized name.
# "jobs", "careers", and "hq" are ATS/board noise (ASG vs Asgjobs, Acme Careers, Acme HQ).
_TOKEN_SUFFIXES = (
    "inc", "llc", "ltd", "corp", "corporation", "incorporated", "limited",
    "labs", "ai", "jobs", "careers", "hq",
)
# Greenhouse and similar boards glue these onto the employer slug: asgjobs, hatchcareers,
# harnessinc, acmehq. Longest first. "ai" and "labs" stay token-only so OpenAI stays intact.
# "inc" is attached-stripped only when at least 2 characters remain, so Zinc stays Zinc.
_ATTACHED_SUFFIXES = (
    "careers", "corporation", "incorporated", "limited", "jobs",
    "llc", "corp", "inc", "ltd", "hq",
)

_TOKEN_SUFFIX_RE = re.compile(
    r"(?: (?:inc|llc|ltd|corp|corporation|incorporated|limited|labs|ai|jobs|careers|hq))+$"
)


def _strip_attached_suffixes(name):
    """Strip trailing ATS suffixes glued onto the last token (asgjobs -> asg)."""
    parts = name.split()
    if not parts:
        return name
    last = parts[-1]
    for suf in _ATTACHED_SUFFIXES:
        if last != suf and last.endswith(suf):
            trimmed = last[: -len(suf)]
            if len(trimmed) >= 2:
                parts[-1] = trimmed
                break
    return " ".join(parts)


def company_key(company):
    name = unicodedata.normalize("NFKC", company).casefold()
    name = " ".join(re.findall(r"[^\W_]+", name))
    name = ALIASES.get(name, name)
    name = _TOKEN_SUFFIX_RE.sub("", name)
    name = ALIASES.get(name, name)
    name = _strip_attached_suffixes(name)
    return ALIASES.get(name, name)


# Trailing descriptors that do not change the employer. "Truelogic Software"
# must still match "Truelogic" when cap_reason counts sent.tsv rows.
_TRAILING_DESCRIPTORS = (
    "software", "technologies", "technology", "tech", "group", "company",
    "studios", "health", "systems", "solutions",
)


def company_keys(company):
    """Return the full name and individual parenthetical and outside names."""
    parts = [company, re.sub(r"\([^)]*\)", " ", company)]
    parts.extend(re.findall(r"\(([^)]*)\)", company))
    keys = {key for part in parts if (key := company_key(part))}
    extra = set()
    trail = r"(?: (?:" + "|".join(_TRAILING_DESCRIPTORS) + r"))+$"
    for key in list(keys):
        trimmed = re.sub(trail, "", key)
        if trimmed and trimmed != key:
            extra.add(trimmed)
    return keys | extra


# Public-suffix-like last labels used to derive a company name from a careers host.
_PUBLIC_LABELS = {
    "com", "io", "ai", "co", "dev", "app", "so", "gg", "net", "org", "us", "fi", "to", "me", "info",
}
_ATS_HOST_RE = re.compile(
    r"(?:^|\.)(?:ashbyhq\.com|greenhouse\.io|lever\.co|lever\.app|workable\.com|"
    r"breezy\.hr|icims\.com|smartrecruiters\.com|jobvite\.com|"
    r"comeet\.com|comeet\.co|teamtailor\.com|rippling\.com|gem\.com)$"
)
_PATH_SKIP = {
    "jobs", "job", "careers", "career", "apply", "application", "en-us", "en", "embed",
    "job_app", "positions", "position", "requisition", "requisitions", "open-positions",
    "p", "j", "js", "job-detail", "job-boards", "boards", "departments", "companies",
    "company", "ats", "posting", "postings",
}
_GENERIC_SUBS = {
    "jobs", "job", "careers", "apply", "www", "boards", "job-boards", "api", "app",
    "go", "hire", "ats", "cdn",
}
# Platforms that host many employers. Never treat the board domain as the company.
_AGGREGATOR_HOSTS = (
    "dice.com", "indeed.com", "linkedin.com", "glassdoor.com", "ziprecruiter.com",
    "builtin.com", "wellfound.com", "angel.co", "ycombinator.com", "getcompany-12.com",
)


def _slug_keys(slug):
    slug = (slug or "").strip()
    if not slug or slug.casefold() in _PATH_SKIP or re.fullmatch(r"[0-9]+", slug):
        return set()
    if re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", slug, re.I):
        return set()
    if len(slug) < 2:
        return set()
    return company_keys(slug.replace("-", " ")) | company_keys(slug)


def url_company_keys(url):
    """Company keys implied by an ATS board slug or a careers-site domain.

    Job-board platforms (Dice, Gem, Breezy, Company-12, YC, etc.) contribute the
    employer slug or subdomain, never the platform name.
    """
    if not url or not str(url).strip():
        return set()
    try:
        link = urlsplit(str(url).strip())
    except ValueError:
        return set()
    host = (link.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return set()
    parts = [p for p in link.path.split("/") if p]
    if host.endswith("myworkdayjobs.com"):
        label = host.split(".")[0]
        if label and not label.startswith("wd") and label not in _GENERIC_SUBS:
            return company_keys(label.replace("-", " "))
        return set()
    for suffix in ("breezy.hr", "icims.com", "workable.com"):
        if host.endswith(suffix) and host != suffix:
            leftover = host[: -(len(suffix) + 1)]
            label = leftover.split(".")[-1]
            for prefix in ("careers-", "jobs-", "apply-"):
                if label.startswith(prefix):
                    label = label[len(prefix):]
            if label and label not in _GENERIC_SUBS:
                return _slug_keys(label)
            return set()
    if host == "gem.com" or host.endswith(".gem.com"):
        slugs = [p for p in parts if p.casefold() not in _PATH_SKIP]
        return _slug_keys(slugs[0]) if slugs else set()
    if host.endswith("getcompany-12.com"):
        slugs = [p for p in parts if p.casefold() not in _PATH_SKIP]
        return _slug_keys(slugs[0]) if slugs else set()
    if host.endswith("ycombinator.com"):
        low = [p.casefold() for p in parts]
        if "companies" in low and low.index("companies") + 1 < len(parts):
            return _slug_keys(parts[low.index("companies") + 1])
        return set()
    if any(host == board or host.endswith("." + board) for board in _AGGREGATOR_HOSTS):
        return set()
    if _ATS_HOST_RE.search(host):
        slugs = []
        for part in parts:
            low = part.casefold()
            if low in _PATH_SKIP or re.fullmatch(r"[0-9]+", part):
                continue
            if re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", part, re.I):
                continue
            if len(part) < 2:
                continue
            slugs.append(part)
        if slugs:
            return _slug_keys(slugs[0])
        return set()
    core = host
    for prefix in ("jobs.", "careers.", "apply.", "go.", "hire."):
        if core.startswith(prefix):
            core = core[len(prefix):]
            break
    if _ATS_HOST_RE.search(core) or any(core == board or core.endswith("." + board) for board in _AGGREGATOR_HOSTS):
        return set()
    labels = [x for x in core.split(".") if x]
    if len(labels) >= 2:
        if labels[-1] in _PUBLIC_LABELS:
            base = " ".join(labels[:-1])
        else:
            base = " ".join(labels)
        keys = company_keys(base.replace("-", " "))
        keys |= company_keys(core.replace(".", " "))
        return keys
    return set()



def all_company_keys(company, url=""):
    return company_keys(company) | url_company_keys(url)


def jobs_export():
    candidates = {DEFAULT_CSV, *HOME.glob("jobs-*/jobs-all*.csv")}
    candidates.update((HOME / "agent-queue/verify").glob("jobs-all*.csv"))
    return max(
        (path for path in candidates if path.is_file()),
        key=lambda path: (path.stat().st_mtime_ns, path == DEFAULT_CSV, str(path)),
        default=DEFAULT_CSV,
    )


def has_requisition_link(url):
    """Recognize a posting path or ID that identifies a requisition."""
    try:
        link = urlsplit(url.strip())
    except ValueError:
        return False
    if link.scheme not in ("http", "https") or not link.hostname:
        return False
    if any(value.isdecimal() for value in parse_qs(link.query).get("gh_jid", ())):
        return True
    path = re.sub(r"/(?:apply|application)$", "", link.path.lower().rstrip("/"))
    if re.search(r"/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$", path):
        return True
    return bool(re.search(
        r"/(?:jobs?|positions?|requisitions?)/(?:[^/]+/)*(?:[0-9]+|[^/]+[_-][a-z]*[0-9]+)$",
        path,
    ))


def has_applied_date(value):
    value = str(value or "").strip()
    if not value:
        return False
    if re.fullmatch(r"\d{5}(?:\.0+)?", value):
        number = int(float(value))
        if 20000 <= number <= 80000:
            return True
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%B %d %Y"):
        try:
            datetime.strptime(value, fmt)
        except ValueError:
            continue
        return True
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


_NO_CONFIRM = re.compile(
    r"^(?:false|no|n|0)$|not submitted|no submission|no confirmation|none - not submitted",
    re.I,
)


def confirmation_is_set(value):
    """True when Confirmation is real evidence, not empty or a negative note."""
    text = str(value or "").strip()
    if not text or _NO_CONFIRM.search(text):
        return False
    return True


def is_application_flag(value):
    return str(value or "").strip().casefold() in {"yes", "true", "y"}


def application_records(path, require_role_column=False):
    """Yield counted applications and company-only receipts from a Jobs-format CSV.

    A row counts when any of Is application, Confirmation, or applied date is set.
    Status does not decide that, and does not un-count a row with evidence. Older
    two-column exports with no evidence columns still fall back to an applied Status.
    Company-only receipts without a requisition stay ambiguous.
    """
    path = Path(path)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream, strict=True)
        columns = {name.strip().casefold(): name for name in rows.fieldnames or ()}
        required = {"company", "status", "role"} if require_role_column else {"company", "status"}
        if not required <= columns.keys():
            raise ValueError(f"{path}: expected columns: {', '.join(sorted(required))}")
        for number, row in enumerate(rows, 2):
            company = row[columns["company"]] or ""
            url = row.get(columns.get("url", "")) or ""
            keys = all_company_keys(company, url)
            status = " ".join((row[columns["status"]] or "").casefold().split())
            # The Nov 17 export joined a submitted Sparq row to a Dropbox proposal.
            if status == "submitteddropbox" and company_key(company) == "sparq" and row.get(None):
                status = "submitted"
            role = (row.get(columns.get("role", "")) or "").strip()
            no_role = "role" in columns and not role
            confirmation = row.get(columns.get("confirmation", "")) or ""
            confirmed = confirmation_is_set(confirmation)
            is_application = is_application_flag(row.get(columns.get("is application", "")) or "")
            applied_date = row.get(columns.get("applied date", "")) or ""
            applied_iso = row.get(columns.get("applied date iso", "")) or ""
            evidence = is_application or confirmed or has_applied_date(applied_date) or has_applied_date(applied_iso)
            rec = {"keys": keys, "number": number, "company": company, "role": role, "url": url}
            if keys and no_role and (APPLIED.match(status) or confirmed or evidence) and not has_requisition_link(url):
                yield {**rec, "ambiguous": True}
            elif keys and evidence:
                yield {**rec, "ambiguous": False}
            elif keys and APPLIED.match(status):
                yield {**rec, "ambiguous": False}


def application_rows(path, require_role_column=False):
    """Read counted applications and company-only receipts from a Jobs-format CSV."""
    for rec in application_records(path, require_role_column=require_role_column):
        yield rec["keys"], rec["number"], rec["ambiguous"]


def application_history(path, query_keys=None):
    counts = Counter()
    applied_rows = []
    receipts = []
    for keys, number, ambiguous in application_rows(path):
        if ambiguous:
            receipts.append((keys, number))
        elif query_keys is None:
            counts.update(keys)
        else:
            applied_rows.append(keys)
    aliases = set(query_keys or ())
    if query_keys is not None:
        remaining = applied_rows
        while True:
            matched = [keys for keys in remaining if keys & aliases]
            if not matched:
                break
            counts["matched"] += len(matched)
            remaining = [keys for keys in remaining if not keys & aliases]
            aliases.update(*(keys for keys in matched))
    return counts, aliases, receipts


def applied_counts(path, query_keys=None):
    return application_history(path, query_keys)[0]


def _base_url(url):
    return re.sub(r"/(application|apply)$", "", (url or "").strip().rstrip("/"))


def _pending_token(company, url, role=""):
    base = _base_url(url)
    if base:
        return "url:" + base
    return "co:" + company_key(company) + "\0" + (role or "").strip().casefold()


def _role_token(company, role=""):
    key = company_key(company)
    title = (role or "").strip().casefold()
    if not key or not title:
        return ""
    return "co:" + key + "\0" + title


def _add_usage(state, company, url, role=""):
    """Count one application, deduped by normalized URL, then by company+role."""
    if not company and not url:
        return False
    keys = all_company_keys(company, url)
    if not keys:
        return False
    tokens = state["tokens"]
    base = _base_url(url)
    url_tok = "url:" + base if base else ""
    role_tok = _role_token(company, role)
    already = (url_tok and url_tok in tokens) or (role_tok and role_tok in tokens)
    if url_tok:
        tokens.add(url_tok)
    if role_tok:
        tokens.add(role_tok)
    if already:
        return False
    if not url_tok and not role_tok:
        # URL-less, role-less company row: fall back to the legacy token.
        token = _pending_token(company, url, role)
        if token in tokens:
            return False
        tokens.add(token)
    usage = state["usage"]
    for key in keys:
        usage[key] = usage.get(key, 0) + 1
    return True


def _read_pending_file(path, kind, state):
    if not path.is_file():
        return
    try:
        if kind == "batch":
            data = json.loads(path.read_text(encoding="utf-8"))
            for role in data.get("roles") or []:
                if isinstance(role, dict):
                    _add_usage(state, role.get("company") or "", role.get("url") or "",
                               role.get("role") or role.get("title") or "")
            return
        if kind == "sent":
            with path.open(encoding="utf-8", newline="") as stream:
                for row in csv.reader(stream, delimiter="\t"):
                    if len(row) >= 6 and row[0] != "sent_at":
                        status = (row[6] if len(row) > 6 else "").strip().lower()
                        if status.startswith("skip"):
                            continue
                        _add_usage(state, row[3], row[5], row[4] if len(row) > 4 else "")
            return
        with path.open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream, delimiter="\t"):
                status = (row.get("status") or "").strip().lower()
                if status.startswith(("skip", "done", "blocked", "held")):
                    continue
                _add_usage(state, row.get("company") or "", row.get("url") or "", row.get("role") or "")
    except (OSError, ValueError, csv.Error, json.JSONDecodeError):
        return


def _search_root(path=None, queue=None):
    """Directory that holds state/ and handoffs/. Tests pass a temp queue so production files stay out."""
    if queue is not None:
        return Path(queue)
    if path is None:
        return HOME / "agent-queue"
    return None


def newest_jobs_live(queue):
    """Newest Jobs Sheet snapshot under state/backfill-*/jobs-sheet-live.csv."""
    if not queue:
        return None
    root = Path(queue) / "state"
    files = [p for p in root.glob("backfill-*/jobs-sheet-live.csv") if p.is_file()]
    if not files:
        return None
    return max(files, key=lambda p: (p.stat().st_mtime_ns, str(p)))


def _source_age_warning(paths, now=None):
    mtimes = []
    for path in paths:
        try:
            if path and Path(path).is_file():
                mtimes.append(Path(path).stat().st_mtime)
        except OSError:
            continue
    if not mtimes:
        return "no usage sources found; cap uses only what is known"
    newest = max(mtimes)
    age = (time.time() if now is None else float(now)) - newest
    if age > 24 * 3600:
        hours = age / 3600
        return f"newest usage source is {hours:.1f} hours old; cap uses what is known"
    return ""


def _ingest_jobs_csv(state, path, kind):
    try:
        for rec in application_records(path):
            if rec["ambiguous"]:
                continue
            _add_usage(state, rec["company"], rec["url"], rec["role"])
        state["sources"].append({"kind": kind, "path": str(path)})
        return True
    except (OSError, ValueError, csv.Error):
        return False


def load_usage(path=None, queue=None, home=None, now=None, include_pending=True):
    """Existing applications plus in-flight and pending handoff URLs.

    An application counts if any evidence source shows it: the newest Jobs export,
    the newest state/backfill-*/jobs-sheet-live.csv, or handoffs/sent.tsv. Records
    are deduped by normalized URL, then by company+role, so one role counts once.
    If the newest of those sources is older than 24 hours, a warning is recorded
    and the cap still uses what is known.
    """
    from collections import Counter as _Counter
    export = Path(path) if path else jobs_export()
    state = {"usage": _Counter(), "tokens": set(), "path": export, "sources": [], "warnings": []}
    evidence = []
    if export.is_file():
        if _ingest_jobs_csv(state, export, "export"):
            evidence.append(export)
    root = _search_root(path=path, queue=queue)
    live = newest_jobs_live(root) if root else None
    if live is not None and live.resolve() != export.resolve():
        if _ingest_jobs_csv(state, live, "live"):
            evidence.append(live)
    sent = (root / "handoffs" / "sent.tsv") if root else None
    if sent is not None and sent.is_file():
        _read_pending_file(sent, "sent", state)
        state["sources"].append({"kind": "sent", "path": str(sent)})
        evidence.append(sent)
    warning = _source_age_warning(evidence, now=now)
    if warning:
        state["warnings"].append(warning)
    if include_pending and root:
        pending = [
            (root / "handoffs" / "ashby-captcha.tsv", "tsv"),
            (root / "handoffs" / "instinct-apply-backlog.tsv", "tsv"),
            (root / "handoffs" / "apply.tsv", "tsv"),
        ]
        for sub in ("ready", "next-queue"):
            folder = root / sub
            if folder.is_dir():
                pending.extend((p, "tsv") for p in folder.glob("T-*/candidates.tsv"))
                pending.extend((p, "tsv") for p in folder.glob("T-*/apply.tsv"))
                pending.extend((p, "batch") for p in folder.glob("T-*/batch.json"))
        for source, kind in pending:
            _read_pending_file(source, kind, state)
    if home:
        root = Path(home)
        for source in ((root / name, "tsv") for name in ("candidates.tsv", "apply.tsv")):
            # jobbet Dec 4 2026: this call omitted state, so load_usage(home=...) raised TypeError and
            # apply_stager.eligible() fell back to a cap count without the Jobs Sheet (2-per-company cap).
            _read_pending_file(*source, state)
        if root.is_dir():
            for source in list(root.glob("T-*/candidates.tsv")) + list(root.glob("T-*/apply.tsv")):
                _read_pending_file(source, "tsv", state)
    return state


def used_count(company, url, state):
    keys = all_company_keys(company, url)
    if not keys:
        return 0
    usage = state.get("usage") or {}
    return max((usage.get(key, 0) for key in keys), default=0)


def cap_reason(company, url, state, cap=None):
    cap = CAP if cap is None else int(cap)
    count = used_count(company, url, state)
    if count >= cap:
        return f"company cap: {count} already counted (cap {cap})"
    return ""


def note_batch_item(state, company, url, role=""):
    _add_usage(state, company, url, role)


def guard_batch(roles, path=None, queue=None, cap=None, home=None, state=None, now=None, include_pending=True):
    """Filter a handoff batch against the company cap.

    Existing applications (Is application, Confirmation, or applied date), in-flight
    and pending handoff URLs, and earlier URLs in this same batch all count. Over-cap
    items are dropped with a reason; the rest stay. No bypass flag.
    """
    cap = CAP if cap is None else int(cap)
    state = state if state is not None else load_usage(path=path, queue=queue, home=home, now=now, include_pending=include_pending)
    allowed, blocked = [], []
    for role in roles or []:
        company = (role.get("company") or "").strip()
        url = (role.get("url") or "").strip()
        title = (role.get("role") or role.get("title") or "").strip()
        why = cap_reason(company, url, state, cap=cap)
        if why:
            blocked.append({"company": company, "role": title, "url": url, "reason": why})
            continue
        allowed.append(role)
        note_batch_item(state, company, url, title)
    return {
        "guarded": True,
        "allowed": allowed,
        "blocked": blocked,
        "cap": cap,
        "path": str(state.get("path") or path or ""),
        "sources": list(state.get("sources") or []),
        "warnings": list(state.get("warnings") or []),
    }


def record_ambiguities(path, company, role, receipts):
    """Append one reconciliation row per receipt and target role, safely on retries."""
    with path.open("a+", encoding="utf-8", newline="") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0)
        reader = csv.reader(stream, delimiter="\t", strict=True)
        header = next(reader, None)
        if header is not None and tuple(header) != RECONCILIATION_COLUMNS:
            raise ValueError(f"{path}: unexpected reconciliation header")
        existing = {tuple(row) for row in reader}
        writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
        if header is None:
            writer.writerow(RECONCILIATION_COLUMNS)
        for source, number in receipts:
            row = ("ambiguous", company, role, str(source.resolve()), str(number),
                   "Company receipt has no role or requisition link")
            if row not in existing:
                writer.writerow(row)
                existing.add(row)


def active_exclusions(path, today):
    exclusions = {}
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = [field.strip() for field in line.split("|", 2)]
        if len(fields) != 3 or not all(fields) or not company_key(fields[0]):
            raise ValueError(f"{path}:{number}: expected company | until-date | reason")
        company, until, reason = fields
        if until.casefold() == "never":
            exclusions.update({key: f"{reason} (no expiry)" for key in company_keys(company)})
        elif today < date.fromisoformat(until):
            exclusions.update({key: f"{reason} (until {until})" for key in company_keys(company)})
    return exclusions



# t1459u (Nov 26 2026): the window is job_campaign.max_posting_age_months in config/policy_rules.json
# (three calendar months). The old 30-day default with an opt-in 92-day "hiringcafe" campaign made
# every caller that omitted --campaign drop eligible roles. None below means "use the shared window".
MAX_POSTING_AGE_DAYS = job_rules.max_posting_age_days()  # today's value, display only
CAMPAIGN_MAX_AGE_DAYS = {
    "default": None,
    "hiringcafe": None,
    "hiringcafe3m": None,
}
ET = ZoneInfo("America/Detroit")


def resolve_max_age_days(max_age_days=None, campaign=None, today=None):
    """Resolve the posting-age ceiling in days: explicit override, else the shared campaign window."""
    if max_age_days is not None:
        if isinstance(max_age_days, bool):
            raise ValueError("max_age_days must be an integer")
        days = int(max_age_days)
        if days < 0:
            raise ValueError("max_age_days must be non-negative")
        return days
    if campaign is not None and str(campaign).strip():
        key = re.sub(r"[^a-z0-9]+", "", str(campaign).casefold())
        if key not in CAMPAIGN_MAX_AGE_DAYS:
            raise ValueError(f"unknown campaign: {campaign}")
        if CAMPAIGN_MAX_AGE_DAYS[key] is not None:
            return CAMPAIGN_MAX_AGE_DAYS[key]
    return job_rules.max_posting_age_days(today)

# Primary keys in priority order. Comeet time_updated is a fallback only.
# Do not use Greenhouse updated_at or generic updatedAt as a publish date (L0226).
_PRIMARY_KEYS = (
    "createdOn",
    "first_published",
    "publishedAt",
    "publishedDate",
    "published_date",
    "createdAt",
    "article:published_time",
    "datePosted",
)
_FALLBACK_KEYS = (
    "time_updated",
)
_SOURCE_FOR = {
    "createdOn": "rippling createdOn",
    "first_published": "greenhouse first_published",
    "publishedAt": "ashby publishedAt",
    "publishedDate": "ashby publishedDate",
    "published_date": "ashby publishedDate",
    "createdAt": "lever createdAt",
    "article:published_time": "teamtailor article:published_time",
    "datePosted": "json-ld datePosted",
    "time_updated": "comeet time_updated",
}


def parse_posting_datetime(raw, now=None):
    """Parse an ATS timestamp into an aware datetime, or None if it is not a date."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)) or (isinstance(raw, str) and raw.strip().isdigit()):
        try:
            n = int(float(raw))
        except (TypeError, ValueError):
            return None
        if n < 1_000_000_000:
            return None
        if n > 10_000_000_000:
            n = n / 1000.0
        try:
            return datetime.fromtimestamp(n, tz=ET)
        except (OSError, OverflowError, ValueError):
            return None
    text = str(raw).strip()
    if not text or len(text) < 8:
        return None
    text = text.replace("Z", "+00:00")
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    for candidate in (text, text[:19], text[:10]):
        try:
            parsed = datetime.fromisoformat(candidate)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=ET)
            return parsed
        except ValueError:
            continue
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%b %d, %Y", "%B %d, %Y"):
        try:
            parsed = datetime.strptime(text[:40], fmt)
            return parsed.replace(tzinfo=ET)
        except ValueError:
            continue
    return None


def _walk_key_values(obj, keys, acc, context=""):
    if isinstance(obj, dict):
        blob = " ".join(str(v) for v in obj.values() if isinstance(v, (str, int)))
        ctx = (context + " " + blob).strip()
        for key in keys:
            if key in obj:
                acc.append((key, obj[key], ctx))
        for value in obj.values():
            _walk_key_values(value, keys, acc, ctx)
    elif isinstance(obj, list):
        for value in obj:
            _walk_key_values(value, keys, acc, context)


def _json_blobs(text):
    blobs = []
    for match in re.finditer(
        r"<script[^>]*>(.*?)</script>",
        text,
        flags=re.I | re.S,
    ):
        body = match.group(1).strip()
        if body.startswith("{") or body.startswith("["):
            blobs.append(body)
        elif "JSON.parse" in body or "__NEXT_DATA__" in body:
            for inner in re.finditer(r"(\{.*\}|\[.*\])", body, flags=re.S):
                if len(inner.group(0)) > 20:
                    blobs.append(inner.group(0))
    # Bare Next data or job JSON dumped into the page
    named = re.search(r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>', text, flags=re.I | re.S)
    if named:
        blobs.append(named.group(1).strip())
    return blobs


def _parse_json_lenient(text):
    import json
    try:
        return json.loads(text)
    except Exception:
        return None


def _ids_from_url(url):
    found = []
    if not url:
        return found
    uuid = re.search(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", url, flags=re.I)
    if uuid:
        found.append(uuid.group(0).lower())
    for num in re.findall(r"/(\d{5,})(?:/|$)", url):
        found.append(num)
    return found


def _meta_values(text, names):
    found = []
    for name in names:
        pattern = (
            r'<meta[^>]+(?:property|name)=["\']' + re.escape(name) + r'["\'][^>]*?content=["\']([^"\']+)["\']'
            r'|<meta[^>]+content=["\']([^"\']+)["\'][^>]*?(?:property|name)=["\']' + re.escape(name) + r'["\']'
        )
        for match in re.finditer(pattern, text, flags=re.I):
            found.append(next(g for g in match.groups() if g))
    return found


def extract_posting_dates(text, url=""):
    """Return (datetime, source, raw) candidates from an ATS page or embedded payload."""
    text = text or ""
    acc = []
    keys = _PRIMARY_KEYS + _FALLBACK_KEYS
    for blob in _json_blobs(text):
        parsed = _parse_json_lenient(blob)
        if parsed is not None:
            _walk_key_values(parsed, keys, acc)
    # Whole-text JSON (a saved payload, not an HTML page)
    stripped = text.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        parsed = _parse_json_lenient(stripped)
        if parsed is not None:
            _walk_key_values(parsed, keys, acc)
    # Regex fallback when the payload is escaped or partially quoted
    for key in keys:
        for match in re.finditer(
            r'["\']' + re.escape(key) + r'["\']\s*:\s*["\']([^"\']+)["\']',
            text,
        ):
            acc.append((key, match.group(1), match.group(0)))
        for match in re.finditer(
            r'["\']' + re.escape(key) + r'["\']\s*:\s*([0-9]{10,16})',
            text,
        ):
            acc.append((key, match.group(1), match.group(0)))
    for raw in _meta_values(text, ("article:published_time", "datePosted", "dateposted")):
        key = "article:published_time" if "article" in text[max(0, text.lower().find(raw.lower()) - 80):].lower() and "article:published_time" in text.lower() else "datePosted"
        # Prefer the specific meta name when present
        acc.append((key, raw, raw))
    for raw in _meta_values(text, ("article:published_time",)):
        acc.append(("article:published_time", raw, raw))
    for raw in _meta_values(text, ("datePosted", "og:updated_time")):
        if "og:updated_time" in text.lower() and raw in _meta_values(text, ("og:updated_time",)):
            continue
        acc.append(("datePosted", raw, raw))

    ident = _ids_from_url(url)
    scored = []
    for key, raw, context in acc:
        parsed = parse_posting_datetime(raw)
        if parsed is None:
            continue
        ctx = str(context or "")
        scoped = bool(ident) and any(i in ctx.lower() for i in ident)
        scored.append((key, parsed, raw, scoped, _SOURCE_FOR.get(key, key)))

    def pick(key_list, scoped_only=False):
        chosen = []
        for key in key_list:
            matches = [row for row in scored if row[0] == key and (row[3] or not scoped_only)]
            if matches:
                chosen.extend(matches)
                break
        return chosen

    # Prefer dates attached to the requisition id when we have one; otherwise use all.
    scoped_passes = (True, False) if ident else (False,)
    for scoped_only in scoped_passes:
        for key_list, kind in ((_PRIMARY_KEYS, "primary"), (_FALLBACK_KEYS, "fallback")):
            matches = pick(key_list, scoped_only=scoped_only)
            if matches:
                # Conservative: the oldest matching primary/fallback date.
                matches.sort(key=lambda row: row[1])
                key, parsed, raw, scoped, source = matches[0]
                return parsed, source, str(raw), kind
    return None, "", "", "missing"


def posting_age_gate(text, now=None, url="", max_age_days=None, campaign=None):
    """Decide whether a posting may be submitted. Unknown dates are blocked unless a fallback date is found."""
    now = now or datetime.now(ET)
    if now.tzinfo is None:
        now = now.replace(tzinfo=ET)
    today = now.astimezone(ET).date()
    limit = resolve_max_age_days(max_age_days=max_age_days, campaign=campaign, today=today)
    parsed, source, raw, kind = extract_posting_dates(text, url=url)
    if parsed is None:
        return {
            "ok": False,
            "reason": "posting date unknown; will not submit without a verified original publish date",
            "posted": None,
            "source": "",
            "raw": "",
            "age_days": None,
            "limit": limit,
            "kind": kind,
        }
    posted = parsed.astimezone(ET).date()
    age_days = (today - posted).days
    if age_days > limit:
        return {
            "ok": False,
            "reason": (
                f"posting is {age_days} days old (limit {limit}); "
                f"{source}={raw}"
            ),
            "posted": posted,
            "source": source,
            "raw": str(raw),
            "age_days": age_days,
            "limit": limit,
            "kind": kind,
        }
    if age_days < 0:
        age_days = 0
    return {
        "ok": True,
        "reason": f"posting date ok ({age_days} days, {source}={raw})",
        "posted": posted,
        "source": source,
        "raw": str(raw),
        "age_days": age_days,
        "limit": limit,
        "kind": kind,
    }


def fetch_posting_page(url, timeout=20):
    """Fetch a public ATS page. No browser. Raises OSError/ValueError on failure."""
    import urllib.error
    import urllib.request

    if not url or urlsplit(url).scheme not in ("http", "https"):
        raise ValueError("a public http(s) posting URL is required")
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; apply-guard/1.0; +https://localhost)"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.URLError as exc:
        raise OSError(f"could not fetch posting: {exc}") from exc
    for enc in ("utf-8", "utf-8-sig", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def check_posting_age(*, html=None, url="", now=None, timeout=20, max_age_days=None, campaign=None):
    """Shared pre-submit posting-date check for every apply route, including executor handoffs."""
    resolve_max_age_days(max_age_days=max_age_days, campaign=campaign)
    text = html
    if text is None:
        if not url:
            return posting_age_gate("", now=now, url="", max_age_days=max_age_days, campaign=campaign)
        text = fetch_posting_page(url, timeout=timeout)
    gate = posting_age_gate(text, now=now, url=url, max_age_days=max_age_days, campaign=campaign)
    if not gate["ok"] and gate.get("kind") == "missing":
        # Dec 1 2026: job-boards.greenhouse.io pages are client rendered and carry no date, so Greenhouse
        # roles were blocked as "posting date unknown". Read the original publish date from the public
        # Greenhouse boards API instead. Same age limit; still blocked when the API is unavailable.
        api_gate = _greenhouse_api_age_gate(url, now=now, timeout=timeout, max_age_days=max_age_days, campaign=campaign)
        if api_gate is not None:
            return api_gate
    return gate


_GH_JOB_URL = re.compile(r"^https?://(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/([A-Za-z0-9_-]+)/jobs/(\d+)", re.I)


def greenhouse_job_ref(url):
    """(board, job_id) for a hosted Greenhouse posting URL, else None. Company-hosted gh_jid pages have no board."""
    match = _GH_JOB_URL.match((url or "").strip())
    return (match.group(1), match.group(2)) if match else None


def fetch_greenhouse_job(board, job_id, timeout=20):
    """Public Greenhouse boards API record for one posting. Raises OSError/ValueError on failure."""
    import json as _json
    import urllib.error
    import urllib.request

    api = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}"
    request = urllib.request.Request(api, headers={"User-Agent": "Mozilla/5.0 (compatible; apply-guard/1.0; +https://localhost)",
                                                   "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return _json.loads(response.read().decode("utf-8", "replace"))
    except urllib.error.URLError as exc:
        raise OSError(f"greenhouse API unavailable: {exc}") from exc


def _greenhouse_api_age_gate(url, now=None, timeout=20, max_age_days=None, campaign=None, fetch_job=None):
    """Posting-age gate from the Greenhouse boards API. None when the URL is not a hosted Greenhouse posting.

    Uses first_published (the original publish date). updated_at is never used to pass a posting, only to block
    one that has not been touched inside the limit (it cannot be newer than the original publish date)."""
    ref = greenhouse_job_ref(url)
    if not ref:
        return None
    fetch_job = fetch_job or fetch_greenhouse_job
    try:
        job = fetch_job(ref[0], ref[1], timeout=timeout)
    except (OSError, ValueError) as exc:
        return {"ok": False, "reason": f"posting date unknown; Greenhouse API unavailable or posting closed ({str(exc)[:80]})",
                "posted": None, "source": "", "raw": "", "age_days": None, "limit": None, "kind": "missing"}
    first = (job or {}).get("first_published") if isinstance(job, dict) else None
    if not first:
        return {"ok": False, "reason": "posting date unknown; Greenhouse API has no first_published",
                "posted": None, "source": "", "raw": "", "age_days": None, "limit": None, "kind": "missing"}
    gate = posting_age_gate('{"first_published": ' + __import__("json").dumps(str(first)) + "}", now=now, url=url,
                            max_age_days=max_age_days, campaign=campaign)
    if gate["ok"]:
        gate["source"] = "greenhouse-api:first_published"
        updated = (job or {}).get("updated_at")
        if updated:
            stale = posting_age_gate('{"first_published": ' + __import__("json").dumps(str(updated)) + "}", now=now, url=url,
                                     max_age_days=max_age_days, campaign=campaign)
            if not stale["ok"] and stale.get("age_days") is not None:
                return {**stale, "reason": f"posting not updated for {stale['age_days']} days (limit {stale['limit']}); "
                                           f"greenhouse-api:updated_at={updated}"}
    return gate


ADDRESS_OR_PHONE_FIELD = re.compile(
    r"(?i)(?:home|street|physical|mailing|residential|full|postal)\s*address|^\s*address\s*$|\b(?:phone|telephone|mobile|cell)(?:\s+number)?\b"
)


def _phone_ok() -> bool:
    """jobbet Dec 4 2026: Rodney approved filling a required phone (profile/answers number only)."""
    try:
        import job_rules
        return job_rules.phone_fill_allowed()
    except Exception:  # noqa: BLE001
        return False


PHONE_FIELD_RX = re.compile(r"(?i)\b(?:phone|telephone|mobile|cell)(?:\s+number)?\b")
ADDRESS_FIELD_RX = re.compile(
    r"(?i)(?:home|street|physical|mailing|residential|full|postal)\s*address|^\s*address\s*$")


def form_skip_reason(fields):
    """Return skip reason if any required form field asks for Rodney's address or phone, else empty string."""
    blocked = []
    for f in fields or []:
        if isinstance(f, dict):
            req = bool(f.get("required") or f.get("isRequired"))
            label = (f.get("label") or f.get("title") or f.get("name") or "").strip()
        else:
            req = True
            label = str(f).strip()
        if req and label and ADDRESS_OR_PHONE_FIELD.search(label):
            if _phone_ok() and PHONE_FIELD_RX.search(label) and not ADDRESS_FIELD_RX.search(label):
                try:
                    import job_rules
                    if not job_rules.phone_on_file():
                        return "SKIP-PHONE-NOT-ON-FILE"
                except Exception:  # noqa: BLE001
                    return "SKIP-PHONE-NOT-ON-FILE"
                continue  # phone on file; address still blocks
            blocked.append(label)
    if blocked:
        return "requires personal address/phone: " + ", ".join(blocked[:3])
    return ""


def tailor_block(resume, require=False):
    """Resume tailoring gate (Rodney, Dec 5 2026). Returns a reason string when the role must not be submitted."""
    if not resume:
        return "no tailored resume given (resumes/<role-slug>/ is required before any submit)" if require else ""
    try:
        import resume_tailor_gate as rtg
        res = rtg.check_resume(resume)
    except Exception as exc:  # noqa: BLE001 - fail closed
        return f"tailoring gate error {type(exc).__name__}: {exc}"
    return "" if res["ok"] else "; ".join(res["reasons"])[:400]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("company")
    parser.add_argument("role")
    parser.add_argument("--csv", type=Path, help="override automatic Jobs export selection")
    parser.add_argument("--receipts", type=Path,
                        help="optional supplemental receipt CSV with Company, Role and Status")
    parser.add_argument("--reconciliation", type=Path, default=RECONCILIATION,
                        help="override the reconciliation TSV path")
    parser.add_argument("--url", help="public posting URL; required for a pre-submit date check")
    parser.add_argument("--html", type=Path,
                        help="local HTML or JSON snapshot of the posting (no network)")
    parser.add_argument("--now", help="ISO date or datetime for the age check (America/Detroit)")
    parser.add_argument("--campaign", help="legacy campaign alias (hiringcafe); the default is already the shared job_campaign window")
    parser.add_argument("--max-age-days", type=int, help="explicit posting age limit in days (overrides default/campaign)")
    parser.add_argument("--resume", help="tailored resume (folder, resume.md or PDF) for this role; runs the tailoring gate")
    parser.add_argument("--require-resume", action="store_true", help="block (NEEDS_TAILOR) when --resume is not given")
    args = parser.parse_args()
    company = " ".join(args.company.split())
    role = " ".join(args.role.split())
    key = company_key(company)
    try:
        if not key or not role:
            raise ValueError("company and role are required")
        if args.now:
            parsed_now = parse_posting_datetime(args.now) or datetime.fromisoformat(args.now)
            if parsed_now.tzinfo is None:
                parsed_now = parsed_now.replace(tzinfo=ET)
        else:
            parsed_now = datetime.now(ET)
        today = parsed_now.astimezone(ET).date()
        exclusions = active_exclusions(EXCLUSIONS, today)
        exclusion = next((exclusions[k] for k in company_keys(employer_name(company)) if k in exclusions), None)
        if exclusion:
            print(f"BLOCK: {company} is excluded: {exclusion}")
            return 3
        try:  # Rodney t1392u: one shared policy entry point (active interviews, always-block, duplicates)
            import policy
            decision = policy.check({
                "kind": "apply", "company": company, "role": role, "caller": "apply_guard",
                "when": parsed_now.isoformat(),
            })
        except Exception as exc:  # noqa: BLE001 - fail closed before a submit
            print(f"BLOCK: {company} {role}: policy unavailable ({type(exc).__name__})")
            return 3
        if not decision.allowed:
            print(f"BLOCK: {company} {role}: policy {decision.verdict} [{decision.rule}] {decision.reason}")
            return 3
        why = tailor_block(args.resume, require=args.require_resume)
        if why:
            print(f"BLOCK: NEEDS_TAILOR {company} {role}: {why}")
            try:
                import resume_tailor_gate as _rtg
                _rtg.queue_needs_tailor("", company, role, args.url or "", why)
            except Exception:  # noqa: BLE001
                pass
            return 3
        if args.url or args.html:
            html = args.html.expanduser().read_text(encoding="utf-8", errors="replace") if args.html else None
            from apply_form_gate import ashby_target, form_policy_reason, form_render_reason, public_form_policy_reason
            url = args.url or ""
            if html is None:
                why = form_policy_reason(url)
                if not why:
                    html = fetch_posting_page(url)
                    why = form_policy_reason(url, html=html)
                if not why and not ashby_target(url):
                    # t1459u: Lever/Greenhouse posting pages carry no form; read the public /apply form for a
                    # required phone or street address (filevine, agiloft, sysdig passed the guard with one).
                    why = public_form_policy_reason(url)
            else:
                why = form_render_reason(html, status=200, url=url)
            if why:
                print(f"BLOCK: {company} {role}: {why}")
                return 3
            gate = check_posting_age(html=html, url=args.url or "", now=parsed_now, max_age_days=args.max_age_days, campaign=args.campaign)
            if not gate["ok"]:
                print(f"BLOCK: {company} — {role}: {gate['reason']}")
                return 3
        path = args.csv.expanduser() if args.csv else jobs_export()
        counts, aliases, receipts = application_history(path, company_keys(company))
        matches = [(path, number) for keys, number in receipts if keys & aliases]
        if args.receipts:
            path = args.receipts.expanduser()
            matches.extend((path, number) for keys, number, ambiguous in
                           application_rows(path, require_role_column=True)
                           if ambiguous and keys & aliases)
        if matches:
            record_ambiguities(args.reconciliation.expanduser(), company, role, matches)
            print(f"AMBIGUOUS: {company} — {role}: company receipt does not identify a requisition. Reconcile before applying.")
        count = counts["matched"]
    except (OSError, ValueError, csv.Error) as exc:
        print("BLOCK: " + " ".join(str(exc).split()))
        return 3
    if count >= CAP:
        print(f"BLOCK: {company} has {count} applied rows (cap {CAP})")
        return 3
    if matches:
        return 3
    print(f"OK: {company} — {role} ({count} applied rows, cap {CAP})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
