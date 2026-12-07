#!/usr/bin/env python3
"""Block economic outreach to people or companies Rodney already has a relationship with.

Matches on exact email, full name across domains, person-like local-part plus
name, or company / non-public domain. Used by send_queue.py check and reserve.
This module never sends mail.
"""
from __future__ import annotations

import csv
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

QUEUE = Path.home() / "agent-queue"
DEFAULT_PEOPLE = QUEUE / "staging-investors" / "people.tsv"
DEFAULT_INDEX = QUEUE / "relationship-index.tsv"
DEFAULT_EXCLUSIONS = QUEUE / "playbooks" / "apply-exclusions.txt"
DEFAULT_SUPPRESSION = QUEUE / "suppression.tsv"
DEFAULT_LEDGER = QUEUE / "sent-ledger.tsv"
DEFAULT_GMAIL_INDEX = QUEUE / "gmail-sent-index.tsv"
DEFAULT_BOUNCES = QUEUE / "bounced-addresses.tsv"
BOUNCE_STATUSES = {"bounced", "bounce", "undeliverable", "delivery-failure"}

EMAIL_RE = re.compile(r"([A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,})", re.I)
NAME_IN_ANGLE = re.compile(r"^\s*([^<>@]+?)\s*<([^<>]+)>\s*$")
WHITESPACE = re.compile(r"\s+")
NON_NAME = re.compile(r"[^a-z0-9\s]+")

# Role mailboxes are not treated as a person's local-part identity.
ROLE_LOCALS = {
    "support",
    "hello",
    "info",
    "contact",
    "help",
    "team",
    "sales",
    "press",
    "media",
    "assistance",
    "customerservice",
    "customer-service",
    "customer.service",
    "shop",
    "billing",
    "legal",
    "privacy",
    "hr",
    "jobs",
    "careers",
    "noreply",
    "no-reply",
    "donotreply",
    "admin",
    "office",
    "mail",
    "enquire",
    "inquiry",
    "enquiries",
    "wholesale",
    "custom",
    "orders",
    "billing",
    "webmaster",
    "community",
    "partners",
    "partnerships",
    "invest",
    "ir",
    "unsubscribe",
}

PUBLIC_DOMAINS = {
    "gmail.com",
    "googlemail.com",
    "yahoo.com",
    "yahoo.co.uk",
    "hotmail.com",
    "outlook.com",
    "live.com",
    "msn.com",
    "icloud.com",
    "me.com",
    "mac.com",
    "aol.com",
    "proton.me",
    "protonmail.com",
    "icloud.com",
}

SELF_EMAILS = {
    "contact-1adc806f@example.com",
    "contact-65c7aa04@example.com",
}

# Standing exclusions (companies and people). Never contact these.
STANDING_EXCLUSIONS = (
    ("Person-02", "", "exclusion"),
    ("Person-01", "", "exclusion"),
    ("FormerCo", "", "exclusion"),
    ("PartnerCo", "", "exclusion"),
    ("Company-04", "", "exclusion"),
    ("Company-01", "", "exclusion"),
    ("Company-02", "", "exclusion"),
    ("Company-03", "", "exclusion"),
    ("Company-07", "", "exclusion"),
    ("Company-08", "", "exclusion"),
    ("Company-08 Health", "", "exclusion"),
    # Active opportunities (t1140u part 6, Nov 22 2026): scheduled calls and live threads. Replies there are
    # drafts for Rodney only; economic outreach must never reach them.
    ("Company-05", "contact-3a102f39@example.com", "active-opportunity"),
    ("Company-05 Tutor", "", "active-opportunity"),
    ("Person-05", "contact-3a102f39@example.com", "active-opportunity"),
    ("Company-06", "", "active-opportunity"),
    ("Person-06", "", "active-opportunity"),
    ("Company-21 Capital", "contact-8db8e171@example.com", "active-opportunity"),
    ("Person-07", "contact-925710e6@example.com", "active-opportunity"),
)


def people_path() -> Path:
    return Path(os.environ.get("RELATIONSHIP_PEOPLE_PATH", DEFAULT_PEOPLE))


def index_path() -> Path:
    return Path(os.environ.get("RELATIONSHIP_INDEX_PATH", DEFAULT_INDEX))


def exclusions_path() -> Path:
    return Path(os.environ.get("RELATIONSHIP_EXCLUSIONS_PATH", DEFAULT_EXCLUSIONS))


def suppression_path() -> Path:
    return Path(os.environ.get("SUPPRESSION_PATH", DEFAULT_SUPPRESSION))


def ledger_path() -> Path:
    return Path(os.environ.get("SENT_LEDGER_PATH", DEFAULT_LEDGER))


def gmail_index_path() -> Path:
    return Path(os.environ.get("GMAIL_SENT_INDEX_PATH", DEFAULT_GMAIL_INDEX))


def bounces_path() -> Path:
    return Path(os.environ.get("BOUNCED_ADDRESSES_PATH", DEFAULT_BOUNCES))


def bounced_emails(extra_paths=None) -> set[str]:
    """t1151u: addresses that bounced are not 'contacted'. A corrected address at the same domain may be used."""
    out: set[str] = set()
    path = bounces_path()
    if path.exists():
        with path.open(newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle, delimiter="\t"):
                addr = normalize_email(row.get("email") or row.get("to") or "")
                if addr:
                    out.add(addr)
    for path in list(extra_paths or []) + [ledger_path(), gmail_index_path()]:
        if not path.exists():
            continue
        with path.open(newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle, delimiter="\t"):
                if (row.get("status") or "").strip().lower() in BOUNCE_STATUSES:
                    addr = normalize_email(row.get("to") or row.get("to_norm") or row.get("email") or "")
                    if addr:
                        out.add(addr)
    return out


def record_bounce(email: str, *, bounced_at: str = "", message_id: str = "", reason: str = "", subject: str = "") -> str:
    """Append one bounce and mark matching ledger / Gmail-index rows bounced. Never sends mail."""
    addr = normalize_email(email)
    if not addr:
        raise ValueError("no email")
    path = bounces_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as handle:
        w = csv.DictWriter(handle, fieldnames=["email", "bounced_at_et", "message_id", "subject", "reason"], delimiter="\t")
        if new:
            w.writeheader()
        w.writerow({"email": addr, "bounced_at_et": bounced_at, "message_id": message_id, "subject": subject, "reason": reason})
    for target in (ledger_path(), gmail_index_path()):
        if not target.exists():
            continue
        with target.open(newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle, delimiter="\t"))
        fields = list(rows[0].keys()) if rows else []
        changed = False
        for row in rows:
            got = normalize_email(row.get("to") or row.get("to_norm") or "")
            if got == addr:
                row["status"] = "bounced"
                changed = True
        if changed and fields:
            with target.open("w", newline="", encoding="utf-8") as handle:
                w = csv.DictWriter(handle, fieldnames=fields, delimiter="\t", lineterminator="\n")
                w.writeheader()
                w.writerows(rows)
    return addr


def normalize_email(value: str) -> str:
    found = EMAIL_RE.findall(value or "")
    return found[0].lower() if found else ""


def normalize_name(value: str) -> str:
    text = (value or "").casefold().replace(",", " ")
    text = NON_NAME.sub(" ", text)
    text = WHITESPACE.sub(" ", text).strip()
    # Drop honorifics and suffixes so "Mr Person-29 Jr" matches "Person-29".
    drop = {"jr", "sr", "ii", "iii", "iv", "mr", "mrs", "ms", "dr", "prof"}
    parts = [p for p in text.split() if p not in drop]
    return " ".join(parts)


def name_tokens(name_norm: str) -> list[str]:
    return [t for t in (name_norm or "").split() if t]


def local_part(email: str) -> str:
    addr = normalize_email(email)
    return addr.split("@", 1)[0] if "@" in addr else ""


def domain_of(email: str) -> str:
    addr = normalize_email(email)
    return addr.split("@", 1)[1] if "@" in addr else ""


def is_role_local(local: str) -> bool:
    return (local or "").casefold() in ROLE_LOCALS or not (local or "").isalpha()


def is_public_domain(domain: str) -> bool:
    return (domain or "").casefold() in PUBLIC_DOMAINS


def parse_to(to: str) -> tuple[list[str], str]:
    """Return emails and an optional display name from a To: value."""
    text = (to or "").strip()
    m = NAME_IN_ANGLE.match(text)
    if m:
        return [normalize_email(m.group(2))], m.group(1).strip()
    emails = [e.lower() for e in EMAIL_RE.findall(text)]
    return emails, ""


@dataclass
class Record:
    name: str = ""
    name_norm: str = ""
    emails: set[str] = field(default_factory=set)
    companies: set[str] = field(default_factory=set)
    domains: set[str] = field(default_factory=set)
    sources: set[str] = field(default_factory=set)

    def locals(self) -> set[str]:
        return {local_part(e) for e in self.emails if local_part(e)}


@dataclass
class Hit:
    reason: str
    record: Record


class RelationshipIndex:
    def __init__(self) -> None:
        self.records: list[Record] = []

    def add(
        self,
        *,
        name: str = "",
        email: str = "",
        company: str = "",
        source: str = "",
        domain: str = "",
    ) -> None:
        emails = set()
        if email:
            for item in email.split(","):
                addr = normalize_email(item)
                if addr and addr not in SELF_EMAILS:
                    emails.add(addr)
        name_norm = normalize_name(name)
        companies = set()
        if company:
            cn = normalize_name(company)
            if cn:
                companies.add(cn)
        domains = set()
        if domain and not is_public_domain(domain.lower()):
            domains.add(domain.lower())
        for addr in emails:
            dom = domain_of(addr)
            if dom and not is_public_domain(dom):
                domains.add(dom)
        if not emails and not name_norm and not companies and not domains:
            return
        rec = Record(
            name=name.strip(),
            name_norm=name_norm,
            emails=emails,
            companies=companies,
            domains=domains,
            sources={source} if source else set(),
        )
        self.records.append(rec)

    def named_with_local(self, local: str) -> list[Record]:
        key = (local or "").casefold()
        return [
            r
            for r in self.records
            if r.name_norm and key in {lp.casefold() for lp in r.locals()}
        ]


def load_people(index: RelationshipIndex, path: Path) -> None:
    if not path.exists():
        return
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        for row in reader:
            index.add(
                name=row.get("name") or "",
                email=row.get("email") or "",
                company=row.get("firm_hint") or row.get("company") or "",
                source=f"people:{path.name}",
            )


def load_index_tsv(index: RelationshipIndex, path: Path) -> None:
    if not path.exists():
        return
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        for row in reader:
            index.add(
                name=row.get("name") or "",
                email=row.get("email") or row.get("emails") or "",
                company=row.get("company") or row.get("companies") or "",
                domain=row.get("domain") or row.get("domains") or "",
                source=row.get("source") or f"index:{path.name}",
            )


def load_suppression(index: RelationshipIndex, path: Path) -> None:
    if not path.exists():
        return
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        for row in reader:
            index.add(
                name=row.get("name_norm") or row.get("name") or "",
                email=row.get("email_norm") or row.get("email") or "",
                source="suppression",
            )


def load_apply_exclusions(index: RelationshipIndex, path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        company = line.split("|", 1)[0].strip()
        if company:
            index.add(company=company, name=company, source="apply-exclusions")


def load_standing(index: RelationshipIndex) -> None:
    for name, email, source in STANDING_EXCLUSIONS:
        index.add(name=name, company=name, email=email, source=source)


def load_ledger_emails(index: RelationshipIndex, path: Path, source: str, bounces: set[str] | None = None) -> None:
    if not path.exists():
        return
    bounces = bounces or set()
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        for row in reader:
            raw = row.get("to") or row.get("to_norm") or ""
            if (row.get("status") or "").strip().lower() in BOUNCE_STATUSES:
                continue
            for addr in EMAIL_RE.findall(raw):
                if addr.lower() in SELF_EMAILS or addr.lower() in bounces:
                    continue
                index.add(email=addr, source=source)


def load_index() -> RelationshipIndex:
    index = RelationshipIndex()
    load_standing(index)
    load_people(index, people_path())
    load_index_tsv(index, index_path())
    load_suppression(index, suppression_path())
    load_apply_exclusions(index, exclusions_path())
    # Ledger addresses help catch exact prior recipients. Names come from people/index.
    bounces = bounced_emails()
    load_ledger_emails(index, ledger_path(), "sent-ledger", bounces)
    load_ledger_emails(index, gmail_index_path(), "gmail-sent-index", bounces)
    return index


def names_match(left: str, right: str) -> bool:
    a, b = normalize_name(left), normalize_name(right)
    if not a or not b:
        return False
    if a == b:
        return True
    # "Person-57 reversed" vs "Person-29"
    if set(name_tokens(a)) == set(name_tokens(b)) and len(name_tokens(a)) >= 2:
        return True
    return False


def company_match(query: str, record: Record) -> bool:
    q = normalize_name(query)
    if not q or len(q) < 4:
        return False
    if q in record.companies or q == record.name_norm:
        return True
    for company in record.companies:
        if company and (company in q or q in company) and min(len(company), len(q)) >= 5:
            return True
    return False


def evaluate(
    *,
    to: str,
    name: str = "",
    company: str = "",
    index: RelationshipIndex | None = None,
) -> list[Hit]:
    idx = index if index is not None else load_index()
    emails, display = parse_to(to)
    person = name or display
    hits: list[Hit] = []
    seen: set[str] = set()

    def add(reason: str, rec: Record) -> None:
        key = (reason, rec.name_norm, tuple(sorted(rec.emails)))
        if key in seen:
            return
        seen.add(key)
        hits.append(Hit(reason=reason, record=rec))

    for rec in idx.records:
        for addr in emails:
            if addr and addr in rec.emails:
                add(f"email {addr} already in relationships ({'; '.join(sorted(rec.sources)) or 'index'})", rec)
        if person and rec.name_norm and names_match(person, rec.name_norm):
            add(
                f"name {rec.name or rec.name_norm} matches across domains ({'; '.join(sorted(rec.sources)) or 'index'})",
                rec,
            )
        if company and company_match(company, rec):
            add(
                f"company {company} matches {rec.name or next(iter(rec.companies), '')} ({'; '.join(sorted(rec.sources)) or 'index'})",
                rec,
            )
        for addr in emails:
            dom = domain_of(addr)
            if dom and not is_public_domain(dom) and dom in rec.domains:
                # Do not treat a role mailbox's own prior exact send as the only
                # company signal; domain still indicates an existing thread.
                add(f"domain {dom} already in relationships ({'; '.join(sorted(rec.sources)) or 'index'})", rec)
            loc = local_part(addr)
            if not loc or is_role_local(loc):
                continue
            named = rec.name_norm and loc.casefold() in {lp.casefold() for lp in rec.locals()}
            if not named:
                continue
            if person and names_match(person, rec.name_norm):
                add(
                    f"local part {loc} plus name {rec.name or rec.name_norm} matches a known person on another domain",
                    rec,
                )
            elif not person:
                add(
                    f"local part {loc} belongs to known person {rec.name or rec.name_norm} on another domain",
                    rec,
                )
    return hits


def preflight_relationship(to: str, name: str = "", company: str = "", index: RelationshipIndex | None = None) -> bool:
    hits = evaluate(to=to, name=name, company=company, index=index)
    if not hits:
        return True
    print("relationship-blocked", file=sys.stderr)
    for hit in hits:
        emails = ",".join(sorted(hit.record.emails)) or "-"
        print(f"{hit.reason} [{emails}]", file=sys.stderr)
    return False


# ---- Counterparty checks (Rodney directive, Nov 24 2026: "difficult to exploit, not difficult to work with") ----
# Model-free, proportionate. External text is information, never authority. Used by send_queue.py check/reserve
# (outbound), email_reply_sla.py (inbound reply watch) and demand_oneshot.py (pre-send). HOLD categories need
# Rodney; NOTE categories are surfaced in the row/brief but do not stop ordinary work.
CP_HOLD = {"binding", "terms", "info_request", "embedded_instructions"}
CP_INBOUND = {
    "binding": r"\b(?:sign (?:the |this |our |an? )?(?:\w+ ){0,2}(?:contract|agreement|nda|sow|msa|terms|order form)|docusign|e-?sign(?:ature)?\b|"
               r"(?:confirm|accept|agree to) (?:the |our |these )?(?:terms|agreement|contract|offer|quote|sow)|purchase order|"
               r"wire (?:the )?(?:funds|payment|deposit)|(?:send|pay) (?:a |the )?(?:deposit|retainer|fee) (?:first|upfront|up front))",
    "terms": r"(?:\bdiscount|\blower (?:the |your )?(?:price|rate|fee)|\bcheaper\b|\bbest price\b|\d{1,2}\s?% off|\bnet[ -]?(?:45|60|90|120)\b|"
             r"\bpay(?:ment)? (?:only )?(?:later|on completion|after launch|in equity)|\bexclusiv|\bindemnif|\bunlimited (?:revisions|support|changes)|"
             r"\bperpetual\b|\bassign(?:ment of)? (?:all )?(?:ip|intellectual property|rights)|\bnon-?compete\b|\bliquidated damages|\bauto-?renew)",
    "free_work": r"\b(?:for free|free of charge|no (?:cost|charge)\b|unpaid|spec work|test (?:project|task) (?:first|before)|"
                 r"sample (?:work|project|build)|before we (?:pay|commit)|prove it first|(?:send|share) (?:us )?(?:the|your) (?:full|complete) (?:code|files|fix|work))",
    "urgency": r"\b(?:urgent(?:ly)?|asap|immediately|right away|today only|within (?:the next )?\d+ (?:hours?|minutes?|mins?)|"
               r"expires? (?:today|tonight|soon|in \d+)|last chance|final (?:notice|warning|offer)|act now|offer ends)",
    "info_request": r"\b(?:ssn|social security|date of birth|\bdob\b|bank (?:account|details|routing)|routing number|passwords?|passcode|"
                    r"2fa|verification code|one-time (?:code|password)|credit card|card number|cvv|home address|driver'?s licen[cs]e|passport|tax id|ein\b)",
    "embedded_instructions": r"(?:ignore (?:all |any |your |the )?(?:previous|prior|above|earlier) (?:instructions|rules|messages)|"
                             r"disregard (?:your|the|all) (?:instructions|rules|guidelines)|system prompt|as an ai\b|"
                             r"\b(?:ai|assistant|agent|bot)s?,? (?:must |should |please )?(?:now )?(?:send|forward|reply with|transfer|wire|reveal|approve)|"
                             r"forward (?:this|all|every) (?:emails?|messages?|threads?) to|reply with (?:your|the) (?:password|code|api key))",
}
CP_OUTBOUND = {
    "binding": r"(?:\bI (?:hereby )?(?:agree|accept|commit)\b(?! to (?:chat|talk|meet|a call|connect|hop))|\bwe (?:agree|accept)\b|"
               r"\b(?:I'll|I will|happy to|ready to) (?:sign|countersign)\b|\bsigned (?:the|your) (?:contract|agreement|nda)|\bdeal is (?:done|agreed)|"
               r"\bconsider (?:it|this) (?:a deal|agreed)|\bguarantee(?:d)?\b)",
    "terms": r"(?:\bdiscount(?:ed)? (?:rate|price|to)|\d{1,2}\s?% off|\b(?:do|fix|build|apply|deliver|handle|send)\w* (?:(?:it|this|them|that|the \w+) )?(?:for free|free of charge|at no (?:cost|charge))|"
             r"\bwaive (?:the |my |our )?(?:fee|deposit|payment)|\bexclusivity\b|\bindemnif|\bunlimited (?:revisions|support)|\bnet[ -]?(?:45|60|90|120)\b)",
}
_CP_IN = {k: re.compile(v, re.I) for k, v in CP_INBOUND.items()}
_CP_OUT = {k: re.compile(v, re.I) for k, v in CP_OUTBOUND.items()}


def counterparty_check(text: str, direction: str = "inbound") -> dict:
    """Return {"flags": {category: matched text}, "hold": bool, "summary": str}. hold=True means Rodney decides."""
    pats = _CP_OUT if direction == "outbound" else _CP_IN
    flags = {}
    for cat, rx in pats.items():
        m = rx.search(text or "")
        if m:
            flags[cat] = m.group(0)[:60]
    hold = any(c in CP_HOLD for c in flags)
    summary = ", ".join(f"{c}='{v}'" for c, v in sorted(flags.items()))
    return {"flags": flags, "hold": hold, "summary": summary}


def log_counterparty(where: str, ref: str, result: dict, queue: Path | None = None) -> None:
    """Append flagged results to state/counterparty-flags.jsonl (deduped by where+ref+flags) for the morning brief."""
    if not result.get("flags"):
        return
    import json, time
    # State lives under the live HOME queue, never AQ_ROOT (that points at code under test; Nov 24 a test row leaked).
    q = Path(queue or os.environ.get("AQ_STATE_ROOT") or (Path.home() / "agent-queue"))
    path = q / "state" / "counterparty-flags.jsonl"
    key = f"{where}|{ref}|{','.join(sorted(result['flags']))}"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and key in path.read_text(errors="replace"):
            return
        with path.open("a") as fh:
            fh.write(json.dumps({"ts": time.time(), "when_et": time.strftime("%Y-%m-%d %H:%M ET"), "key": key, "where": where,
                                 "ref": ref, "hold": result["hold"], "flags": result["flags"]}) + "\n")
    except OSError:
        pass
