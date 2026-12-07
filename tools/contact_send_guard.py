#!/usr/bin/env python3
"""Hard pre-send contact exclusion (Rodney, Nov 25 2026).

Company-04 and the rest of the active-interview list must go to Rodney first.
Person-02, Person-01, FormerCo, and PartnerCo are always blocked.
A ticket may lift an interview-hold only with an explicit Rodney-approved
flag that names the exact recipient. That flag never lifts the always-block list.

Used by send_queue.check/reserve/draft, outreach_sender lint, and
gmail_web_send.mjs (last line of defense). Exit 15 when blocked.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

EXIT_BLOCKED = 15

ALWAYS_BLOCK_NAMES = ("Person-02", "Person-01")
ALWAYS_BLOCK_ORGS = ("formerco", "partnerco")

# Interview-hold companies: blocked unless RODNEY_APPROVED_CONTACT names the recipient.
INTERVIEW_HOLD = (
    {"name": "Company-04", "needles": ("company-04",), "domains": ("nestcompany-04.com", "usecompany-04.com")},
    {"name": "Company-01", "needles": ("company-01",), "domains": ("company-01.com", "company-01.io")},
    {"name": "Company-02", "needles": ("company-02",), "domains": ("company-02.com",)},
    {"name": "Company-03", "needles": ("company-03", "company-03"), "domains": ("company-03.com",)},
    {"name": "Company-05", "needles": ("company-05",), "domains": ("company-05homeschool.com",)},
    {"name": "Company-06", "needles": ("company-06",), "domains": ("company-06.com",)},
    {"name": "Company-07", "needles": ("company-07",), "domains": ("company-07.com",)},
    {"name": "Company-08", "needles": ("company-08 health", "company-08health"), "domains": ("company-08health.com",)},
    {"name": "Company-09 Studios", "needles": ("company-09 studios", "company-09studios"), "domains": ("company-09studios.xyz", "company-09studios.com")},
    {"name": "Company-11", "needles": ("company-11", "company-11"), "domains": ("company-11.com",)},
)

# Rodney t1392u (Nov 25 2026): these lists now load from config/policy_rules.json, the single rules
# source that tools/policy.py also reads. The constants above are only the fallback if the file is unreadable.
def _load_from_rules() -> None:
    global ALWAYS_BLOCK_NAMES, ALWAYS_BLOCK_ORGS, INTERVIEW_HOLD
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent)) if str(Path(__file__).resolve().parent) not in sys.path else None
        import policy as _policy
        r = _policy.load_rules()
        ALWAYS_BLOCK_NAMES = tuple(x.lower() for x in r["always_block_names"])
        ALWAYS_BLOCK_ORGS = tuple(x.lower() for x in r["always_block_orgs"])
        INTERVIEW_HOLD = tuple({"name": h["name"], "needles": tuple(h.get("needles") or ()),
                                "domains": tuple(h.get("domains") or ())} for h in r["interview_hold"])
    except Exception:  # noqa: BLE001 - keep the built-in lists
        pass


_load_from_rules()

ADDR_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.I)
WORD_RE_CACHE: dict[str, re.Pattern] = {}


def _word_re(needle: str) -> re.Pattern:
    key = needle.lower()
    compiled = WORD_RE_CACHE.get(key)
    if compiled is None:
        compiled = re.compile(r"(?<![a-z0-9])" + re.escape(key) + r"(?![a-z0-9])", re.I)
        WORD_RE_CACHE[key] = compiled
    return compiled


def parse_addresses(to: str) -> list[str]:
    found = [m.group(0).lower() for m in ADDR_RE.finditer(to or "")]
    return list(dict.fromkeys(found))


def domain_of(addr: str) -> str:
    return (addr.split("@", 1)[1] if "@" in addr else "").lower()


def _domain_hit(domain: str, suffixes: tuple[str, ...]) -> bool:
    for suffix in suffixes:
        s = suffix.lower()
        if domain == s or domain.endswith("." + s):
            return True
    return False


def approved_recipients(task_dir: str | Path | None = None, env: dict | None = None) -> set[str]:
    env = env if env is not None else os.environ
    addrs: set[str] = set()
    raw = env.get("RODNEY_APPROVED_CONTACT") or ""
    addrs.update(parse_addresses(raw.replace(",", " ")))
    if task_dir:
        path = Path(task_dir) / "RODNEY_APPROVED_CONTACT"
        try:
            if path.is_file():
                addrs.update(parse_addresses(path.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            pass
    return addrs


_VIA_BOARD = re.compile(r"\s*\(\s*via\s+[^)]+\)\s*$", re.I)


def employer_company(company: str) -> str:
    """Strip a trailing '(via Board)' attribution before matching interview holds."""
    return _VIA_BOARD.sub("", company or "").strip()


def _hay(name: str, company: str, subject: str, past_employer: str = "") -> str:
    return f"{name or ''} {employer_company(company) or ''} {subject or ''} {past_employer or ''}"


def always_block_reason(to: str, name: str = "", company: str = "", subject: str = "",
                        past_employer: str = "") -> str | None:
    hay = _hay(name, company, subject, past_employer).lower()
    for person in ALWAYS_BLOCK_NAMES:
        if person in hay:
            return f"contact-exclusion-blocked: {person} is always blocked"
        # also match if the display/local part looks like the name
        compact = person.replace(" ", "")
        if compact and compact in hay.replace(" ", ""):
            return f"contact-exclusion-blocked: {person} is always blocked"
    for org in ALWAYS_BLOCK_ORGS:
        if _word_re(org).search(hay):
            return f"contact-exclusion-blocked: {org} is always blocked"
        for addr in parse_addresses(to):
            if org in domain_of(addr):
                return f"contact-exclusion-blocked: {org} is always blocked"
    return None


def interview_hold_reason(to: str, name: str = "", company: str = "", subject: str = "") -> str | None:
    hay = _hay(name, company, subject)
    addrs = parse_addresses(to)
    for rule in INTERVIEW_HOLD:
        label = rule["name"]
        if any(_domain_hit(domain_of(addr), rule["domains"]) for addr in addrs):
            return f"contact-exclusion-blocked: {label} must go to Rodney first"
        for needle in rule["needles"]:
            if _word_re(needle).search(hay):
                return f"contact-exclusion-blocked: {label} must go to Rodney first"
            for addr in addrs:
                dom = domain_of(addr)
                if needle.replace(" ", "") in dom.replace("-", "").replace(".", ""):
                    return f"contact-exclusion-blocked: {label} must go to Rodney first"
    return None


def blocked(
    to: str,
    subject: str = "",
    name: str = "",
    company: str = "",
    body: str = "",
    task_dir: str | Path | None = None,
    env: dict | None = None,
    past_employer: str = "",
) -> str | None:
    """Return a block reason, or None if the send may proceed.

    `body` is accepted for a stable signature; this guard keys off recipient,
    name, company, subject, and past_employer, not message body wording.
    past_employer is used only for the always-block list (FormerCo, PartnerCo),
    not for active-interview holds, which key off current company or address.
    """
    _load_from_rules()  # t1392u: edits to config/policy_rules.json apply on the next check (mtime cached)
    always = always_block_reason(to, name=name, company=company, subject=subject,
                                 past_employer=past_employer)
    if always:
        return always
    hold = interview_hold_reason(to, name=name, company=company, subject=subject)
    if not hold:
        return None
    allowed = approved_recipients(task_dir, env=env)
    recipients = parse_addresses(to)
    if recipients and all(addr in allowed for addr in recipients):
        return None
    return hold


def preflight(
    to: str,
    subject: str = "",
    name: str = "",
    company: str = "",
    body: str | None = "",
    task_dir: str | Path | None = None,
) -> bool:
    reason = blocked(to, subject=subject, name=name, company=company, body=body or "", task_dir=task_dir)
    if reason:
        print(reason, file=sys.stderr)
        print("Hold the draft for Rodney. Do not send.", file=sys.stderr)
        return False
    return True


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Hard pre-send contact exclusion (never sends mail).")
    p.add_argument("--to", required=True)
    p.add_argument("--subject", default="")
    p.add_argument("--name", default="")
    p.add_argument("--company", default="")
    p.add_argument("--task-dir", default="")
    p.add_argument("--body-file", default="")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    body = ""
    if args.body_file:
        body = Path(args.body_file).read_text(encoding="utf-8", errors="replace")
    if preflight(args.to, subject=args.subject, name=args.name, company=args.company, body=body, task_dir=args.task_dir or None):
        print("ok")
        return 0
    return EXIT_BLOCKED


if __name__ == "__main__":
    sys.exit(main())
