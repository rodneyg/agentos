#!/usr/bin/env python3
"""Enforced gate for asks to Rodney.

Standing rule (Rodney, Nov 20 2026, 7:29 PM ET; shareable-link amendment
7:36 PM ET; tightened Nov 27 2026): escalate only exact human-only steps
(2FA or passkey on his device, accepting a new legal agreement already in
progress, unapproved spending, or a genuine personal decision). Memory notes
have not stopped agents from sending him decisions he does not need to make. Every path that would write
needs-rodney.tsv, a Board "Blocker / needs Rodney" or Open Items row,
ESCALATIONS.md, or an ALERT text to Rodney must call this module.
Rejected asks are rewritten into an approved ticket that executes the
default. Deliverables meant for him must include a shareable https link
(Google Doc, Google Sheet, PR, or live URL), not only a local file path.

Usage:
  python3 ~/agent-queue/tools/needs_rodney_guard.py classify --question "..." --context "..."
  python3 ~/agent-queue/tools/needs_rodney_guard.py append --task T-1 --agent Codex --question "..." --context "..."
  python3 ~/agent-queue/tools/needs_rodney_guard.py sweep [--dry-run]
  python3 ~/agent-queue/tools/needs_rodney_guard.py check-delivery --text "..."
  python3 ~/agent-queue/tools/test_needs_rodney_guard.py
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import fcntl
import hashlib
import os
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
import io


def raise_csv_field_size_limit(limit: int = 10_000_000) -> int:
    """Raise csv.field_size_limit. OverflowError falls back to sys.maxsize, then a safe cap."""
    for candidate in (int(limit), int(sys.maxsize)):
        try:
            csv.field_size_limit(candidate)
            return csv.field_size_limit()
        except OverflowError:
            continue
    cap = min(max(int(limit), 131072), 10_000_000)
    while cap >= 131072:
        try:
            csv.field_size_limit(cap)
            return csv.field_size_limit()
        except OverflowError:
            cap //= 2
    return csv.field_size_limit()


def read_tsv_dicts(path: Path, delimiter: str = "\t") -> list[dict]:
    """Read a TSV as dicts. Oversized fields and NUL-corrupt spans do not crash the reader."""
    raise_csv_field_size_limit()
    if not Path(path).is_file():
        return []
    raw = Path(path).read_bytes()
    if b"\x00" in raw:
        # A NUL run can sit between two valid rows with no extra newline.
        raw = re.sub(br"\x00+", b"\n", raw)
    text = raw.decode("utf-8", errors="replace")
    return list(csv.DictReader(io.StringIO(text), delimiter=delimiter))


# Import-time raise so every csv reader in this module survives oversized fields.
raise_csv_field_size_limit()


ET = dt.timezone(dt.timedelta(hours=-5))
QUEUE = Path.home() / "agent-queue"
TSV_NAME = "needs-rodney.tsv"
TSV_FIELDS = ["asked_at_et", "task", "agent", "question", "context", "status"]
BOARD_ID = "1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90"
DIST_LOG_ID = "18ssZMKlLvHPJ1_ao1IvEwHx3-RzCVRxe3VzBWpluQN0"
# Distribution log id may vary; the gate only requires that a https link be
# logged, it does not write the log itself from classify().

ACTIVE_INTERVIEW = (
    "company-01",
    "company-02",
    "company-03",
    "company-07",
    "company-03",
    "company-04",
    "company-08 health",
    "company-05",
    "company-06",
    "company-09 studios",
    "company-10",
)
# Company-08 is listed with the active-interview set in TASK_RULES.md.
# Deconflict 1126 (Rodney t1416u): this static list drifted from config/policy_rules.json (no Company-05,
# Company-06, Company-09 Studios or Company-10), so asks about those threads were rejected as not allowed.
# The live list is the union with policy interview_hold needles.


def active_interview_needles() -> tuple:
    names = list(ACTIVE_INTERVIEW)
    try:
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        import policy  # noqa: WPS433
        for row in policy.load_rules().get("interview_hold", []):
            names.extend(str(n).lower() for n in row.get("needles", []) if n)
    except Exception:  # noqa: BLE001
        pass
    return tuple(dict.fromkeys(names))
NO_GO_RECIPIENTS = (
    "person-01",
    "partnerco",
    "person-02",
)
# "FormerCo" is only a no-go when it is the recipient or subject of outreach,
# not when Rodney's past work there is mentioned in a draft.

RECORD_FILES = (
    "application_answers.md",
    "candidate/application_answers.md",
    "LESSONS.md",
    "LEARNING_LOG.md",
    "TASK_RULES.md",
)

HTTPS_RE = re.compile(r"https://[^\s\]>'\"),]+", re.I)
LOCAL_PATH_RE = re.compile(
    r"(?:file://)?"
    r"(?:(?:/Users/|/home/|~/|~(?=/))[^\s,;]+\.(?:md|html|tsv|txt|pdf|csv|json|zip)|"
    r"(?<!\w)(?:\./|evidence/|kits/)[^\s]+\.(?:md|html|tsv|txt|pdf|csv|json|zip))",
    re.I,
)
ASK_RE = re.compile(
    r"\b(should rodney|do you want|do you consent|may \w+ contact|"
    r"approve(?:\s|ing| the| this)|needs? rodney|please (?:decide|confirm|review|approve)|"
    r"which option|keep,\s*move,\s*or skip|keep/move/skip|pending rodney)\b",
    re.I,
)
PURCHASE_RE = re.compile(
    r"\b(purchases?(?: decision)?|buy(?: more)?|pay(?:ment)?|checkout|paid (?:list|plan|slot|tier|boost)|"
    r"credits?|order card|billing|upgrade(?: to)? pro|spending limit)\b|"
    r"should rodney purchase|\bpurchase decision:",
    re.I,
)
LEGAL_RE = re.compile(
    r"\b(terms of (?:service|use|use and privacy)|terms & conditions|terms and conditions|"
    r"candidate terms|release agreement|privacy policy|nda\b|non-disclosure|nondisclosure|candidate-data consent|consent form so it can continue|"
    r"e-?signature|legal signature|jams arbitration|sign(?:ing)? (?:the |this )?(?:nda|agreement|terms|letter)|"
    r"bid cover letter|cover letter after reviewing|"
    r"assent to terms|review .{0,40}agreements? before)\b",
    re.I,
)
ID_RE = re.compile(
    r"\b(passkey|2fa|two-?factor|identity verification|id verification|w-?9|"
    r"full disk access|biometric|authenticator|one-?time (?:code|password)|otp\b|"
    r"revoke and rotate|rotate (?:the )?(?:leaked |exposed )?(?:api |openai )?(?:keys?|credential)|"
    r"only (?:his|your) device|inbox code|id and tax|form w-?9|"
    r"master password|lastpass(?: extension)?(?: is)? locked|unlock (?:the )?lastpass|"
    r"screen recording permission|email verification security check|"
    r"greenhouse email verification)\b",
    re.I,
)
SEND_RE = re.compile(
    r"\b(draft(?:s)? (?:ready|for review)|approve the .{0,40}reply|proposed reply|"
    r"send window|unsent (?:letter|draft|email|note)|reconnect notes?|"
    r"approve (?:asking|passing|sending)|review the .{0,80}draft|"
    r"founder application draft|email|dm\b|linkedin (?:draft|message|messaging)|"
    r"calendar invite|accept .{0,40}invite|confirm and ask him to send|"
    r"letter of circumstances|press(?:es)? send|"
    # Nov 21 2026 8:30 PM monitor: "Send this reply in your name" to an interviewer was rejected as
    # not_on_allowlist and staged an auto-execute default ticket (would have sent it). Sends in his name are always his.
    r"in (?:your|his|rodney'?s) name|send (?:this|the) (?:reply|message|note|response)|interview scheduling|scheduling reply)\b",
    re.I,
)
FACT_RE = re.compile(
    r"\b(which company or job link did you mean|what (?:company|role|address|rate)|"
    r"what specific professional task|ai coding tool|"
    r"confirm (?:the )?(?:postal )?address|confidentiality rules|"
    r"fact only (?:he|rodney) knows|did you mean|"
    r"willing to take a drug test|day-job confidentiality|"
    r"answer the 2 karat questions|confirm the attestation)\b",
    re.I,
)
MARKETING_RE = re.compile(
    r"\b(recruitment[ -]?marketing|marketing consent|newsletter opt-?in|"
    r"retain (?:your|my) details|talent[ -]?pool retention|bjak\b|"
    r"marketing opt-?in)\b",
    re.I,
)
KIT_RE = re.compile(
    r"\b(product hunt (?:launch )?kits?|keep,\s*move,\s*or skip|keep/move/skip|"
    r"launch kits?)\b",
    re.I,
)
VOUCH_PR_RE = re.compile(
    r"\b(vouch pr\s*#?\s*82|pr\s*#?\s*82.{0,40}(publish|merge|wait)|"
    r"publish[ -]now vs wait|publication order)\b",
    re.I,
)
WORK_WITH_ME_RE = re.compile(r"\bwork with me\b", re.I)
FIVERR_DROPPED_RE = re.compile(r"\bfiverr\b.*\b(dropped|moot|no longer)\b|\b(dropped|moot).*\bfiverr\b", re.I)
GREEN_PR_RE = re.compile(
    r"\b(merge (?:the )?(?:green |open )?pr|approve merging|publish (?:the )?pr|"
    r"merge phantom|gh pr merge)\b",
    re.I,
)
FREE_TIER_RE = re.compile(
    r"\b(free tier|free (?:date|queue|listing|plan|analytics)|choose free)\b",
    re.I,
)

ADMIN_NOISE_RE = re.compile(
    r"linkedin account notice|high-volume profile access|connected apps and extensions|"
    r"host update needs a planned restart|screen queue had |"
    r"renamed from t-\d+|recovered: runner|re-staged as t-|"
    r"superseded by t-|no rodney decision needed|"
    r"push in fri|vercel window|"
    r"confirm the chatgpt dot is connected|one approval tap in the dots|"
    r"review and open any pr himself|needs rodney's board on the mini|"
    r"skip reasons not given|headless codex has no full disk access to chat\.db|"
    r"premium is a purchase; not pursuing|not blocked \(rodney t787u\)",
    re.I,
)
PHYSICAL_RE = re.compile(
    r"\b(install the .{0,40}cases|reflash device|physically test|"
    r"phone scan test|physical recovery test|provide syringes)\b",
    re.I,
)

# Nov 27 2026: these patterns are asked far too often and are not human-only
# unless a real agreement, 2FA step, payment, or personal fact is actually due.
OPTIONAL_ENROLL_RE = re.compile(
    r"\b(if you want to (?:pursue|proceed|enroll|register|create|apply)|"
    r"if you choose(?: to)?(?: A\.?Team| Contra)?|if you choose to (?:proceed|enroll|register|accept|submit|sign)|"
    r"if you (?:decide to|still want)|"
    r"only if you (?:accept|want to apply|proceed|choose)|"
    r"if (?:the )?(?:application is )?approved,? sign|"
    r"before (?:account )?registration|"
    r"if creating a (?:talent )?account|before account creation)\b",
    re.I,
)
AFFILIATE_PROGRAM_RE = re.compile(
    r"\b(affiliate (?:program|agreement|terms|partner)|partner(?:stack)? (?:program|agreement|terms)|"
    r"solution partner|services partner|channel partner|"
    r"talent account|candidate terms|marketplace partner)\b",
    re.I,
)
PII_GATED_APP_RE = re.compile(
    r"\b((?:using )?(?:his |your |my )?(?:street |home |postal )?address on (?:those |the |these )?(?:two )?applications?|"
    r"intro(?:ductory)? video|one-minute videos?|"
    r"disclose (?:your |his |my )?personal phone|phone number as part of the .{0,80}application)\b",
    re.I,
)
HELD_APPROVE_SKIP_RE = re.compile(
    r"\bapprove or skip held task\b",
    re.I,
)
METERED_ANALYTICS_RE = re.compile(
    r"\b(metered (?:vercel )?web analytics|vercel web analytics.{0,80}\$0\.0|"
    r"billed vercel pro analytics)\b",
    re.I,
)
FOUNDER_OR_INVESTOR_SEND_RE = re.compile(
    r"\b(investor (?:catch[- ]?up|reply|email|outreach)|founder application|"
    r"safedose founder|pitch deck|warm intros? to|promised intros?|proposal email draft before)\b",
    re.I,
)
PERSONAL_INFO_DISCLOSE_RE = re.compile(
    r"\b(approve disclosure of personal info|disclose (?:your |his |my )?(?:personal )?(?:info|name and email|"
    r"name, job title|name and paypal))\b",
    re.I,
)

GENUINE_PERSONAL_RE = re.compile(
    r"\b(unemployment|edd\b|hardship|benefits|caljobs|"
    r"michigan medicine|insurance been added|added (?:his |your )?insurance|"
    r"insurance for the|certify (?:any )?weeks|take-home|company-04 trial|"
    r"show up:|attend (?:the )?(?:interview|call|meeting)|"
    r"product hunt launch date|spokeo confirmation|confirmation clicks?|"
    r"four days a month|cri(?:'s)? verified)",
    re.I,
)

SYSTEM_ALERT_KINDS = {
    "STALL", "DEAD", "DEADLINE", "IDLE", "GEMINI-QUOTA", "FIFO-HEAD",
    "CHROME", "SPOTLIGHT", "REDDIT", "DISK", "GUARD-SELFTEST",
    "CAPACITY", "OVERNIGHT", "MORNING-PROOF",
    # Dec 4 2026: tools/self_recovery.py raises this only after every fallback rung failed AND a severe
    # condition from rules/ESCALATION_SEVERITY_RULE.md is affirmatively true.
    "SELF-RECOVERY",
    # COS audit Nov 20 2026: Google writes not landing, the dispatcher crash streak, and two
    # existing system alerts that the ask gate was silently swallowing (no flag was written).
    "GSYNC", "DISPATCH-CRASH", "DISCOVERY", "DOCS-STALE",
    # t1285u: the Mini calendar self-refresh went stale (state/calendar-busy.json over 2 h old).
    "CALENDAR-STALE",
    # COS-270 (Dec 3 2026): LinkedIn inbox read health is system status (was never escalated).
    "LINKEDIN-STALE", "LINKEDIN-AUTH", "LINKEDIN-READ-FAILED", "LINKEDIN-UNANSWERED",
    # Fault tests Nov 20 2026: provider outage and launchd heartbeat alerts are system status.
    "CODEX-DOWN", "GEMINI-DOWN", "DISPATCHER-DOWN", "GUARDIAN-DOWN", "WATCHDOG-DOWN",
    # Dec 2 2026 (t1916u): the Gmail reply watcher heartbeat (tools/email_reply_sla.py) is system status.
    "GMAIL-WATCHER-DOWN",
    # Nov 21 2026: uncovered Instinct/Dots questions get a flag, not a guessed reply.
    "AGENT-QUESTION",
    # Nov 30 2026 (Rodney: an email must never be lost): a send stopped for a missing or unverified body.
    "SEND-BODY",
    # Dec 4 2026 (Board integrity): the Task Board drift monitor and the Board integrity detector are system
    # status. TASKBOARD-SYNC was missing, so gate_alert rejected it (missing_link) and no flag was ever written.
    "TASKBOARD-SYNC", "BOARD-INTEGRITY",
    # Dec 5 2026: adopted Advisor Loop recs with no ticket, no run or no proof (tools/advisor_rec_check.py).
    "ADVISOR-RECS",
}

DEFAULTS = {
    "marketing_consent": (
        "Decline the recruitment-marketing or talent-pool opt-in. If the form "
        "will not submit without it, skip the role and report. Do not ask Rodney."
    ),
    "product_hunt_kits": (
        "Decide keep, move, or skip for each Product Hunt kit from the index and "
        "the hold list. Keep Vouch (Tue Nov 24). TempleToss Product Hunt launch was cancelled (Rodney, Nov 20 7:38 PM ET). Skip "
        "products on a promotion hold. Publish each kit as a Google Doc (or PR), "
        "log the https links on the Board and the Distribution Log, and do not submit."
    ),
    "vouch_pr_82": (
        "Publish T-1201 extension coverage now as its own PR. Add API coverage after "
        "Vouch PR #82 merges. When #82 is green and mergeable, merge it with "
        "gh pr merge --squash (never --auto)."
    ),
    "work_with_me": (
        "Place Work with me once in the homepage Projects section. Record visits "
        "and clicks with the free Vercel Analytics property, not billed Vercel Pro "
        "analytics events."
    ),
    "fiverr_dropped": (
        "No action. The Fiverr gig was dropped, so identity and tax forms are moot. "
        "Do not complete ID or W-9 forms."
    ),
    "missing_link": (
        "Find and attach a shareable https link (Google Doc, Google Sheet, PR, or "
        "live URL) to the thing being decided, then take the default or re-run the "
        "guard. Do not ask Rodney without evidence."
    ),
    "local_only": (
        "Publish the deliverable as a Google Doc, Google Sheet, or PR first, then "
        "log the https link on the Board and the Distribution Log. A local file "
        "path is not a deliverable Rodney can open. Do not mark it delivered and "
        "do not send him the path."
    ),
    "green_pr": (
        "Merge the green PR in Rodney's repo with gh pr merge --squash after "
        "gh pr checks shows every check passed, including Vercel. Never use --auto."
    ),
    "free_tier": (
        "Choose the free tier or the free date. Do not purchase. If a paid option "
        "is later warranted, record a purchase-decision row through this guard."
    ),
    "no_go": (
        "Do not draft, queue, or send outreach to Person-01, FormerCo, "
        "PartnerCo, or Person-02. Close the item. Do not ask Rodney."
    ),
    "former_coworker_flag": (
        "Do not flag former coworkers as Needs Rodney. Contact is allowed except for "
        "coworkers from FormerCo and PartnerCo (Person-03 email exception stays), plus "
        "the standing blocks for Person-02 and Person-01. Route anyone else through "
        "the normal outreach gates: concrete mutual reason, copy gate, dedupe, the "
        "Thanksgiving blackout until 6:00 AM ET Mon Nov 30, active-interview holds, and "
        "no cold job asks to non-hiring engineers. Send nothing for this flag."
    ),
    "admin_noise": (
        "Handle this operational item without asking Rodney. Do not surface "
        "trivial security or admin noise to him."
    ),
    "standing_economic_outreach": (
        "Standing send permission covers approved economic outreach (excluding excluded contacts "
        "and active-interview threads). Obey the Thanksgiving outreach blackout until 6:00 AM ET Mon Nov 30, the 2-business-day "
        "meeting rule, and never disclose personal info or any business entity. Stage and send via tools/send_queue.py."
    ),
    "routine_recruiter_scheduling": (
        "Send the routine recruiter scheduling or logistics reply in his style without asking, but not before 6:00 AM ET Mon Nov 30 (Thanksgiving outreach blackout). "
        "Hold only active-interview companies, Company-04, pay, contracts, or anything binding "
        "(Rodney t1417s7094, Nov 26 2026 9:07 AM ET). Offered times are in Eastern."
    ),
    "generic": (
        "Take the sensible default and execute it. Report the result with a "
        "shareable https link. Do not ask Rodney."
    ),
    "optional_enrollment": (
        "Do not enroll, register, or accept terms. Optional affiliate, partner, "
        "or talent-platform agreements are not in progress. Re-open only if Rodney "
        "later picks that program. Do not ask him in the meantime."
    ),
    "pii_gated_application": (
        "Skip the application. Phone number, street address, and intro videos are "
        "never entered on applications (Rodney Nov 25-26). Log the skip with reason "
        "pii-gated: phone required, address required, or intro video required."
    ),
    "held_task_not_an_ask": (
        "Do not ask Rodney to approve or skip a held task. Apply standing rules: "
        "routine recruiter scheduling may go out in his style after the Thanksgiving "
        "blackout ends at 6:00 AM ET Mon Nov 30; DMs and emails to specific people "
        "stay drafts; active-interview, Company-04, pay, contracts, and binding terms "
        "stay held. Leave the task in held/ or route it to the correct agent lane."
    ),
    "leave_as_draft": (
        "Leave it as a draft. Do not send. DMs and emails to specific people stay "
        "drafts. Do not ask Rodney to review every draft. After the Thanksgiving "
        "blackout ends at 6:00 AM ET Mon Nov 30, standing economic outreach may be "
        "sent via tools/send_queue.py; everything else waits for a real human-only step."
    ),
    "no_personal_info_disclosure": (
        "Do not disclose personal information. Do not submit the form. Ask only if "
        "a later, required step cannot be completed without a fact that is not already "
        "in records and is not covered by the pii-gated application skip."
    ),
    "free_vercel_analytics": (
        "Use free Vercel Analytics. Do not enable metered or billed Pro analytics "
        "events (standing default: Work with me and product sites use the free property)."
    ),
}


@dataclass
class Decision:
    action: str  # ALLOW or REJECT
    reason: str
    default: str = ""
    exact_ask: str = ""
    category: str = ""

    @property
    def allowed(self) -> bool:
        return self.action == "ALLOW"

    def as_dict(self) -> dict:
        return asdict(self)


def now_et(now=None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(tz=ET)
    if now.tzinfo is None:
        return now.replace(tzinfo=ET)
    return now.astimezone(ET)


def stamp_et(now=None) -> str:
    return now_et(now).strftime("%Y-%m-%d %H:%M ET")


def blob(*parts: str) -> str:
    return " ".join((p or "") for p in parts)


def https_links(text: str) -> list[str]:
    return [m.group(0).rstrip(".,;") for m in HTTPS_RE.finditer(text or "")]


def local_paths(text: str) -> list[str]:
    found = []
    for m in LOCAL_PATH_RE.finditer(text or ""):
        value = m.group(0).strip()
        if value:
            found.append(value)
    return found


def has_shareable_link(text: str) -> bool:
    """True when the text has an https Google Doc/Sheet/PR/live URL."""
    return bool(https_links(text))


def is_local_only(text: str) -> bool:
    """True when the only evidence is a local file path, with no https URL."""
    return bool(local_paths(text)) and not has_shareable_link(text)


def lacks_evidence(text: str) -> bool:
    return (not has_shareable_link(text)) and (not local_paths(text))


SUBSTANCE_RE = re.compile(
    r"https?://|\$[0-9]|\bT-\d+|\bPR\s*#?\s*\d+|\bissue #?\d+|"
    r"\b20\d{2}-\d{2}-\d{2}|\b(?:nov|dec|jan|feb|mar|apr|may|jun|jul|aug|sep|oct)\b|"
    r"\b(?:docs?|gmail|thread|draft|checkout|dashboard)\b",
    re.I,
)


def has_substantive_evidence(question: str, context: str) -> bool:
    """True if there is a link, a path, or enough identifying detail to act on."""
    text = blob(question, context)
    if has_shareable_link(text) or local_paths(text):
        return True
    return bool(SUBSTANCE_RE.search(text)) and len((context or "").strip()) >= 20


def check_delivery(text: str) -> Decision:
    """A RESULT, report, or Open Item meant for Rodney must have a shareable https link."""
    text = text or ""
    if has_shareable_link(text):
        link = https_links(text)[0]
        return Decision(
            action="ALLOW",
            reason="shareable_link",
            category="delivery",
            exact_ask=f"Deliverable has a shareable link: {link}",
        )
    if local_paths(text) or text.strip():
        return Decision(
            action="REJECT",
            reason="local_only" if local_paths(text) else "missing_link",
            category="delivery",
            default=DEFAULTS["local_only"] if local_paths(text) else DEFAULTS["missing_link"],
        )
    return Decision(
        action="REJECT",
        reason="missing_link",
        category="delivery",
        default=DEFAULTS["missing_link"],
    )


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower())


def mentions_active_interview(text: str) -> bool:
    n = _norm(text)
    return any(name in n for name in active_interview_needles())


def no_go_recipient(text: str) -> bool:
    n = _norm(text)
    if any(name in n for name in NO_GO_RECIPIENTS):
        return True
    # FormerCo as the outreach target, not past employment in a draft
    # ("At FormerCo, my work..." or "work at FormerCo").
    if re.search(r"\b(?:outreach to|email|message|contact|write to|reach out to|send to|draft to|reply to)\s+formerco\b", n):
        return True
    if re.search(r"\bformerco outreach\b", n):
        return True
    return False


FORMER_COWORKER_FLAG_RE = re.compile(
    r"former[- ]coworker(?:\s+flag\s+only|: *flag only)|old[- ]employer,?\s*not contacted",
    re.I,
)
BLOCKED_COWORKER_ORG_RE = re.compile(r"\b(?:formerco|partnerco)\b", re.I)


def former_coworker_flag_only(text: str) -> bool:
    """True for informational former-coworker / old-employer flag-only rows.

    Those are not a decision for Rodney (t1461u/t1462u). A real question about an
    active-interview company still goes through mentions_active_interview.
    """
    return bool(FORMER_COWORKER_FLAG_RE.search(text or ""))


def standing_answers(queue: Path | None) -> str:
    root = Path(queue) if queue else QUEUE
    chunks = []
    for rel in RECORD_FILES:
        path = root / rel
        try:
            chunks.append(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    return "\n".join(chunks)


def recorded_answer(question: str, context: str, queue: Path | None) -> str | None:
    """Return a standing answer if records already cover this question."""
    text = _norm(blob(question, context))
    records = _norm(standing_answers(queue))
    if not records:
        # Built-in standing answers that live in this module even if files are absent.
        records = ""
    if MARKETING_RE.search(text):
        return DEFAULTS["marketing_consent"]
    # Relocation / remote-only is already decided.
    if re.search(r"\brelocat(?:e|ing|ion)\b", text) and ("approved default is no" in text or "remote" in records or True):
        if "relocat" in text and ("ventura" in text or "open to relocating" in text):
            return "Answer No. The approved default is that Rodney is not open to relocating. Do not ask him again."
    if re.search(r"\bhow did you hear\b", text):
        return "Answer Google, from application_answers.md. Do not ask Rodney."
    if re.search(r"\b(accommodations? needed|need accommodations?)\b", text):
        return "Answer No accommodations needed, from application_answers.md. Do not ask Rodney."
    if re.search(r"\b(legal name|full name)\b", text) and "confirm" in text:
        return "Use Example Owner (first Rodney, last Owner, suffix Jr). Do not ask Rodney."
    if re.search(r"\bzip(?: code)?\b", text) and not has_shareable_link(text):
        return "No ZIP code is on file (application_answers.md). Skip any form that requires a ZIP/postal code or street address. Do not ask Rodney."
    if re.search(r"(past|previous|prior|old) employ", text) and re.search(r"(resume|keep|remove|drop|include|leave)", text):
        return (
            "Yes, keep every past employer already on the verified resume. Tailor a copy using "
            "only true facts. Do not drop true work history. FormerCo stays current through "
            "Present. Never mention any business entity or products as employment. Do not ask Rodney."
        )
    if re.search(r"\b(llc|mention the llc|own business|owns a business|conflict of interest|outside (work|employment|activities)|disclose .{0,20}(llc|business|products?))\b", text):
        return (
            "Never mention any business entity, own business, products, or side work. Never answer No "
            "(that would be false) and never auto-answer Yes. Skip the question when it is "
            "optional. When it is required, or it is a conflict-of-interest or outside-work "
            "question, hold the application and park it for Rodney with the exact question "
            "text. Do not submit."
        )
    return None



SALARY_Q_RE = re.compile(
    r"\b(pay range|salary range|comp(?:ensation)? range|base range|salary floor|pay floor|"
    r"(?:dips|falls|is) (?:under|below) (?:your|his|the) \$?\d{2,3}k? ?(?:floor|minimum))\b",
    re.I,
)


def salary_floor_answer(text: str) -> str | None:
    """Answer 'range dips under the floor, apply anyway?' from t1140u."""
    if not SALARY_Q_RE.search(text or ""):
        return None
    if re.search(r"\b(buy|purchase|checkout|invoice|subscription|credits?)\b", text, re.I):
        return None
    # Only the apply-or-skip screening call. Recruiter pay replies, offers, contracts and
    # negotiations stay held for Rodney (t1417s7094).
    if not re.search(r"\bappl(?:y|ying|ication)\b", text, re.I):
        return None
    if re.search(r"\b(recruiter|reply|offer|contract|negotiat\w*|counter)\b", text, re.I):
        return None
    nums = [int(n) for n in re.findall(r"\$\s?(\d{2,3})\s?k\b", text, re.I)]
    rng = [n for n in nums if n != 170]
    top = max(rng) if rng else None
    if top is not None and top < 170:
        return ("Skip this role: the top of the posted range is below the $170k minimum base "
                "(configured application profile). Do not ask for the salary threshold.")
    mid = (min(rng) + max(rng)) / 2 if len(rng) >= 2 else None
    ask = 200 if not mid or mid <= 200 else int(round(mid))
    return ("Apply under the configured salary rule: skip only when the top of the posted "
            f"range is below $170k; this range tops out at ${top}k." if top else
            "Apply under the configured salary rule: skip only when the top of the posted range is below $170k.") + \
           (f" Salary field: ${ask}k (records: $200k, or the range midpoint when higher). Do not ask Rodney.")

def _one_line_ask(question: str, context: str) -> str:
    q = " ".join((question or "").split())
    links = https_links(blob(question, context))
    if links and links[0] not in q:
        q = f"{q} Link: {links[0]}"
    return q[:300]



# Credential or authorization asks (Rodney, Nov 20 2026 9:17 PM ET): the Mini is
# already signed in to Google, and earlier jobs write to Sheets, Docs and Linear.
# Do not ask him to authorize anything unless the ask cites the existing auth
# paths that were checked. A real passkey, 2FA, or master-password prompt that
# was actually hit may still be allowed after that search is cited.
CREDENTIAL_ASK_RE = re.compile(
    r"\b(missing (?:credential|token|api key|login)|cannot (?:log|sign) in|"
    r"can(?:no|')t (?:log|sign) in|authorize (?:google|oauth|linear|access)|"
    r"oauth (?:consent|client|token)|create (?:a )?(?:new )?(?:linear )?api key|"
    r"google (?:access )?token|sign[- ]?in to google|logged? out of google|"
    r"no (?:LINEAR_API_KEY|GOOGLE_SHEETS_ACCESS_TOKEN|google token)|"
    r"please (?:authorize|authenticate|create (?:an? )?(?:api )?key))\b",
    re.I,
)

AUTH_PATH_PATTERNS = (
    ("codex_config", re.compile(r"~/?\.codex|codex/config|/\.codex\b", re.I)),
    ("dot_config", re.compile(r"~/?\.config|/.config/", re.I)),
    ("app_support", re.compile(r"library/application support|application support", re.I)),
    ("gcloud_gws", re.compile(r"\bgcloud\b|\bgws\b", re.I)),
    ("google_mcp", re.compile(r"google[-_ ].*mcp|mcp server|google-.*-mcp", re.I)),
    ("chrome_profile", re.compile(r"chrome(?:'s)? (?:signed[- ]in )?profile|signed[- ]in (?:chrome )?profile", re.I)),
    ("prior_writes", re.compile(r"result\.md|learning_log|earlier (?:jobs|mini) (?:wrote|write|updated)", re.I)),
)


def cited_auth_paths(text: str) -> list[str]:
    """Return the canonical auth-path categories mentioned in the text."""
    found = []
    for name, pat in AUTH_PATH_PATTERNS:
        if pat.search(text or ""):
            found.append(name)
    return found


def credential_ask_missing_auth_search(question: str, context: str = "") -> bool:
    """True when a credential/authorization ask does not cite existing auth paths."""
    text = blob(question, context)
    if not CREDENTIAL_ASK_RE.search(text):
        return False
    return len(cited_auth_paths(text)) < 3



# t1789u (Dec 1 2026): do not put an item on Needs Rodney until every relevant
# agent and tool has actually been checked. Instinct must be queried first for
# personal, email, text, hardship, EDD, government-portal, and calendar items.
# Work agents can already do (including after approval or a completed passkey
# or NDA) is routed to those agents, never escalated.
INSTINCT_TOPIC_RE = re.compile(
    r"\b("
    r"ca\s*edd|\bedd\b|uionline|ui online|myedd|id\.me|unemploy(?:ment|ed)?"
    r"|hardship|creditor"
    r"|credit strong|creditstrong"
    r"|\bcri\b|studentaid"
    r"|perpay|\baspire\b"
    r"|government[- ]portal|irs\b|social security"
    r"|(?:google )?calendar|meet link|unscheduled (?:call|meeting)"
    r"|imessage|i-message|text messages?"
    r")\b",
    re.I,
)
INSTINCT_CHECK_RE = re.compile(
    r"\binstinct_checked\b\s*[:=]\s*(yes|true|1)\b"
    r"|\binstinct check recorded\b"
    r"|\binstinct (?:checked|queried|asked|replied|reported|confirmed|status)\b"
    r"|\b(?:checked|queried|asked|replied|reported|confirmed) (?:with |via )?instinct\b",
    re.I,
)
INSTINCT_NOT_DUE_RE = re.compile(
    r"next certification opens after"
    r"|already (?:been )?(?:paid|certified|verified)"
    r"|no action (?:is )?(?:actually )?due"
    r"|nothing (?:is )?due"
    r"|no deadlines?(?: or requests)?"
    r"|not currently due"
    r"|superseded by",
    re.I,
)
AGENT_DOABLE_RE = re.compile(
    r"\b("
    r"(?:submit|upload|complete|finish)(?:ting|ting)? (?:the )?(?:vouch|.+ )?(?:chrome web store|cws|developer dashboard)"
    r"|chrome web store.{0,80}(?:submit|upload)"
    r"|submit (?:the )?anthropic(?: external researcher(?: access)?)? form"
    r"|submit (?:the )?openworks(?: partner)? (?:form|draft|application)"
    r"|(?:continue|submit|complete|finish) (?:the )?(?:wrapbook|ping identity) application"
    r")\b",
    re.I,
)
APPROVAL_OR_CLEARED_RE = re.compile(
    r"\b("
    r"you have my approval"
    r"|t1789u"
    r"|passkey (?:is |was )?(?:approved|completed)"
    r"|approved the passkey"
    r"|signed the nda"
    r"|nda (?:is |was )?signed"
    r"|remaining step (?:is|agents can)"
    r"|agents? can (?:easily )?do"
    r"|draft is ready"
    r")\b",
    re.I,
)


def requires_instinct_precheck(text: str) -> bool:
    """Personal, email/text, hardship, EDD, government-portal, or calendar items."""
    return bool(INSTINCT_TOPIC_RE.search(text or ""))


def instinct_check_recorded(text: str) -> bool:
    return bool(INSTINCT_CHECK_RE.search(text or ""))


def instinct_says_not_due(text: str) -> bool:
    return bool(INSTINCT_NOT_DUE_RE.search(text or ""))


def agent_can_do_now(text: str) -> bool:
    """True when the remaining work is something agents can execute, including after approval."""
    t = text or ""
    if AGENT_DOABLE_RE.search(t):
        return True
    if APPROVAL_OR_CLEARED_RE.search(t) and re.search(
        r"\b(submit|upload|complete the (?:form|application)|finish the (?:form|application))\b",
        t,
        re.I,
    ):
        # Still not agent-doable if the remaining act is a payment or a new unsigned agreement
        # with no approval to accept it, or a phone call he has to make.
        if re.search(r"\b(pay(?:ment)? the|minimum payment|phone call|call (?:them|their)|attend)\b", t, re.I):
            return False
        return True
    return False



# t1791u / t1793u (Dec 1 2026): at least two distinct recovery loops must be
# attempted and recorded before an item can be marked Needs Rodney. An
# agent-browser sign-in or passkey wall without a regular-Chrome attempt is
# never a valid escalation.
EXPLICIT_LOOPS_RE = re.compile(r"\brecovery_loops\s*[:=]\s*([a-z0-9_]+(?:\s*,\s*[a-z0-9_]+)*)", re.I)
LOOP_ROUTE_PATTERNS = (
    ("agent_browser", re.compile(r"\b(agent[- ](?:parallel|browser)|agent profile|cdp(?:\s+127\.0\.0\.1:)?\s*9460)\b", re.I)),
    ("regular_chrome", re.compile(r"\b(regular(?: mini)? chrome|everyday chrome|rodney'?s regular chrome)\b", re.I)),
    ("codex_mini", re.compile(r"\b(codex(?: on the mini)?|mini (?:ops|runner|job)|screen[- ]lane)\b", re.I)),
    ("instinct", re.compile(r"\binstinct\b", re.I)),
    ("dots", re.compile(r"\bdots\b", re.I)),
    ("connectors", re.compile(r"\b(gmail|google calendar|imessage|i-message|connector (?:was |were )?(?:tried|used|checked|queried))\b", re.I)),
)
ESCALATION_AFTER_ATTEMPT_RE = re.compile(
    r"\b("
    r"status:\s*blocked"
    r"|blocked after"
    r"|tried (?:once|one (?:path|loop|time|attempt))"
    r"|single[- ]loop"
    r"|only (?:tried|attempted|one|1)(?: recovery)?(?: loop| path| attempt)?"
    r"|one (?:recovery )?loop"
    r"|recovery_loops\s*[:=]"
    r")\b",
    re.I,
)
# Inherent human-only walls already covered by existing ALLOW reasons once
# their topic-specific prechecks pass. Do not reject these for a missing
# second loop unless the text is specifically an untried agent-browser auth wall.
GENUINE_HUMAN_ONLY_WALL_RE = re.compile(
    r"\b("
    r"stripe (?:oauth|re-?consent|consent|read-only access)"
    r"|binding signature"
    r"|phone[- ]only"
    r"|call (?:them|their|credit)"
    r"|aspire"
    r"|minimum payment"
    r"|pay the"
    r")\b",
    re.I,
)


def recovery_loops(text: str) -> list[str]:
    """Distinct recovery routes recorded in the ask or context."""
    t = text or ""
    found: list[str] = []
    m = EXPLICIT_LOOPS_RE.search(t)
    if m:
        for part in re.split(r"[,;/]| and ", m.group(1)):
            name = re.sub(r"[^a-z0-9_]+", "_", part.strip().lower()).strip("_")
            if name and name not in found:
                found.append(name)
    for name, rx in LOOP_ROUTE_PATTERNS:
        if rx.search(t) and name not in found:
            found.append(name)
    return found


def genuine_human_only_wall(text: str) -> bool:
    return bool(GENUINE_HUMAN_ONLY_WALL_RE.search(text or ""))


def insufficient_recovery_loops(text: str) -> bool:
    """True when an escalation is being justified after fewer than two recorded loops.

    Does not apply to genuine human-only walls (binding signature, Stripe OAuth
    consent, phone-only Aspire / payment) so existing topic allows still pass.
    Agent-browser auth blocks without regular Chrome are handled separately.
    """
    t = text or ""
    if genuine_human_only_wall(t):
        return False
    try:
        import capability_routes as _cr
        if _cr.regular_chrome_untried(t):
            return False  # classified under regular_chrome_untried
    except Exception:
        pass
    if not ESCALATION_AFTER_ATTEMPT_RE.search(t):
        return False
    return len(recovery_loops(t)) < 2


def classify(question: str, context: str = "", queue: Path | None = None) -> Decision:
    """Classify a proposed ask to Rodney."""
    question = question or ""
    context = context or ""
    text = blob(question, context)
    # Shareable-link rule (7:36 PM): a local-only path cannot go to Rodney,
    # even if the topic would otherwise be allowed. Publish first.
    if is_local_only(text):
        return Decision(
            action="REJECT",
            reason="local_only",
            category="delivery",
            default=DEFAULTS["local_only"],
        )
    bare = lacks_evidence(text)

    if ADMIN_NOISE_RE.search(text):
        return Decision(
            action="REJECT",
            reason="admin_noise",
            category="admin_noise",
            default=DEFAULTS["admin_noise"],
        )

    if no_go_recipient(text):
        return Decision(
            action="REJECT",
            reason="no_go",
            category="no_go",
            default=DEFAULTS["no_go"],
        )

    # t1791u / t1793u: multi-loop exhaustion. An agent-browser sign-in or passkey
    # wall without a regular-Chrome attempt is routed to regular Mini Chrome, never
    # Needs Rodney. A single failed loop is not enough to escalate.
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import capability_routes as _cr1791
        _chrome_untried = _cr1791.regular_chrome_untried(text)
    except Exception:
        _chrome_untried = False
    if _chrome_untried:
        return Decision(
            action="REJECT",
            reason="regular_chrome_untried",
            category="tools_not_exhausted",
            default=(
                "The agent browser hit a sign-in or passkey wall and Rodney's regular "
                "Chrome on the Mac Mini has not been tried. Open the signed-in regular "
                "Chrome session and continue the authorized work. Do not put this on "
                "Needs Rodney."
            ),
        )
    if insufficient_recovery_loops(text):
        return Decision(
            action="REJECT",
            reason="insufficient_recovery_loops",
            category="tools_not_exhausted",
            default=(
                "Fewer than two distinct recovery loops were attempted and recorded "
                "(for browser auth or session blocks: agent browser and regular Mini "
                "Chrome; for account, email, or personal items: Mini/Codex plus Instinct, "
                "Dots, or connectors). Run another distinct route and record it before "
                "escalating to Rodney."
            ),
        )

    # t1791u: genuine human-only walls (Stripe OAuth consent, binding signature,
    # phone-only Aspire / payment) still ALLOW after two or more recorded loops,
    # even if a later generic check would otherwise bounce them.
    if genuine_human_only_wall(text) and len(recovery_loops(text)) >= 2:
        if PURCHASE_RE.search(text) or re.search(r"\b(aspire|phone[- ]only|minimum payment)\b", text, re.I):
            return Decision(
                action="ALLOW",
                reason="purchase",
                category="purchase",
                exact_ask=_one_line_ask(question, context),
            )
        if LEGAL_RE.search(text) or re.search(r"\b(binding signature|legal signature)\b", text, re.I):
            return Decision(
                action="ALLOW",
                reason="legal",
                category="legal",
                exact_ask=_one_line_ask(question, context),
            )
        if re.search(r"\bstripe (?:oauth|re-?consent|consent|read-only access)\b", text, re.I):
            return Decision(
                action="ALLOW",
                reason="oauth_consent",
                category="id_or_passkey",
                exact_ask=_one_line_ask(question, context),
            )

    # t1554u (Nov 26 2026): work a named agent can do per the canonical registry
    # (docs/CAPABILITIES.md routes, e.g. GoDaddy DNS -> Instinct) is routed, never asked.
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import capability_routes
        _route = capability_routes.match(text, (queue / "docs" / "CAPABILITIES.md") if queue else None)
    except Exception:
        _route = None
    if not (_route and _route.get("lesson")):
        # Escalation-scoped lessons (e.g. authorized holds release without re-approval) are consulted too.
        try:
            import postmortem
            _hit = postmortem.proven_path(text, action="escalate", queue=queue)
            if _hit:
                _route = {"agent": _hit.get("prefer_agent") or "the proven path", "how": postmortem.lesson_hint(_hit),
                          "provenance": f"lesson {_hit.get('id')} (t1774u)", "lesson": _hit.get("id")}
        except Exception:
            pass
    if _route and _route.get("lesson"):
        # t1774u behavior 3: a recorded lesson proved an agent path works for this situation, so asking
        # Rodney would repeat a mistake the organization already learned from. Count the prevention once.
        try:
            import hashlib
            import postmortem
            postmortem.bump_metric(
                "prevented_recurrences",
                key=f"escalate:{_route['lesson']}:{hashlib.sha1(_norm(question).encode()).hexdigest()[:12]}",
                detail=f"Needs Rodney ask re-routed by {_route['lesson']}: {question[:120]}",
                queue=queue)
        except Exception:
            pass
        return Decision(
            action="REJECT",
            reason="proven_path",
            category="routing",
            default=f"Route to {_route['agent']}: {_route['how']} ({_route['provenance']}). Do not ask Rodney.",
        )
    if _route:
        return Decision(
            action="REJECT",
            reason="capability_route",
            category="routing",
            default=f"Route to {_route['agent']}: {_route['how']} ({_route['provenance']}). Do not ask Rodney.",
        )


    if agent_can_do_now(text):
        return Decision(
            action="REJECT",
            reason="agent_doable",
            category="routing",
            default=(
                "Agents can execute this with existing tools or the approval already given. "
                "Do the work (or stage a Codex job). Do not put it on Needs Rodney."
            ),
        )

    if requires_instinct_precheck(text) and not instinct_check_recorded(text):
        return Decision(
            action="REJECT",
            reason="instinct_unqueried",
            category="tools_not_exhausted",
            default=(
                "Query Instinct over iMessage about email, texts, calendar, and records "
                "for this personal, hardship, EDD, government-portal, or calendar item, "
                "and record the result, before escalating to Rodney."
            ),
        )

    if requires_instinct_precheck(text) and instinct_check_recorded(text) and instinct_says_not_due(text):
        return Decision(
            action="REJECT",
            reason="already_handled_or_not_due",
            category="routing",
            default=(
                "Instinct already checked this and no current human action is due. "
                "Leave it with the owning agent. Do not put it on Needs Rodney."
            ),
        )

    # t1461u/t1462u: a former-coworker flag is not a Needs Rodney ask, even if the
    # person now works at an active-interview company. FormerCo/PartnerCo flags
    # are no-go (close, do not ask). Everyone else goes through normal gates.
    if former_coworker_flag_only(text):
        if BLOCKED_COWORKER_ORG_RE.search(text):
            return Decision(
                action="REJECT",
                reason="no_go",
                category="no_go",
                default=DEFAULTS["no_go"],
            )
        return Decision(
            action="REJECT",
            reason="former_coworker_flag",
            category="standing_answer",
            default=DEFAULTS["former_coworker_flag"],
        )

    if FIVERR_DROPPED_RE.search(text):
        return Decision(
            action="REJECT",
            reason="fiverr_dropped",
            category="obsolete",
            default=DEFAULTS["fiverr_dropped"],
        )

    if MARKETING_RE.search(text):
        return Decision(
            action="REJECT",
            reason="marketing_consent",
            category="standing_answer",
            default=DEFAULTS["marketing_consent"],
        )

    if HELD_APPROVE_SKIP_RE.search(text):
        return Decision(
            action="REJECT",
            reason="held_task_not_an_ask",
            category="standing_answer",
            default=DEFAULTS["held_task_not_an_ask"],
        )

    if PII_GATED_APP_RE.search(text):
        return Decision(
            action="REJECT",
            reason="pii_gated_application",
            category="standing_answer",
            default=DEFAULTS["pii_gated_application"],
        )

    if METERED_ANALYTICS_RE.search(text):
        return Decision(
            action="REJECT",
            reason="free_vercel_analytics",
            category="defaultable",
            default=DEFAULTS["free_vercel_analytics"],
        )

    if KIT_RE.search(text):
        return Decision(
            action="REJECT",
            reason="product_hunt_kits",
            category="defaultable",
            default=DEFAULTS["product_hunt_kits"],
        )

    if VOUCH_PR_RE.search(text):
        return Decision(
            action="REJECT",
            reason="vouch_pr_82",
            category="defaultable",
            default=DEFAULTS["vouch_pr_82"],
        )

    if WORK_WITH_ME_RE.search(text):
        return Decision(
            action="REJECT",
            reason="work_with_me",
            category="defaultable",
            default=DEFAULTS["work_with_me"],
        )

    # t1761u (Nov 30 2026): a pay-range / salary-floor question on a job application is
    # answered by records (t1140u: $170k minimum base; skip only when the TOP of the posted
    # range is below $170k; salary field $200k or the range midpoint if higher). "pay range"
    # is not a purchase. Never ask Rodney.
    _sal = salary_floor_answer(text)
    if _sal and not mentions_active_interview(text):
        return Decision(
            action="REJECT",
            reason="standing_answer",
            category="standing_answer",
            default=_sal,
        )

    standing = recorded_answer(question, context, queue)
    if standing and not mentions_active_interview(text):
        # Standing answers win over "ask him" for routine facts, but never
        # swallow an active-interview or (below) true allowlisted ask that is
        # not already answered. Purchase/legal/id/send still allowed later
        # unless this was a routine recorded fact.
        if not (PURCHASE_RE.search(text) or LEGAL_RE.search(text) or ID_RE.search(text) or SEND_RE.search(text) or FACT_RE.search(text)):
            return Decision(
                action="REJECT",
                reason="standing_answer",
                category="standing_answer",
                default=standing,
            )

    if mentions_active_interview(text):
        return Decision(
            action="ALLOW",
            reason="active_interview_company",
            category="active_interview_company",
            exact_ask=_one_line_ask(question, context),
        )

    if PURCHASE_RE.search(text):
        return Decision(
            action="ALLOW",
            reason="purchase",
            category="purchase",
            exact_ask=_one_line_ask(question, context),
        )

    if LEGAL_RE.search(text):
        optional = bool(OPTIONAL_ENROLL_RE.search(text) or AFFILIATE_PROGRAM_RE.search(text))
        in_progress = bool(re.search(
            r"\b(to continue (?:the |your )?application|bid cover letter|"
            r"form 1|bid cover letter|cover letter after reviewing|already (?:in progress|submitted)|required for https?://"
            r"|nda to continue)\b",
            text,
            re.I,
        ))
        if optional and not in_progress:
            return Decision(
                action="REJECT",
                reason="optional_enrollment",
                category="standing_answer",
                default=DEFAULTS["optional_enrollment"],
            )
        return Decision(
            action="ALLOW",
            reason="legal_signature",
            category="legal_signature",
            exact_ask=_one_line_ask(question, context),
        )

    needs_auth_search = CREDENTIAL_ASK_RE.search(text) or (
        ID_RE.search(text)
        and re.search(
            r"\b(google(?:\s+docs|\s+sheets?|\s+drive)?|oauth|docs freshness|"
            r"GOOGLE_SHEETS_ACCESS_TOKEN|LINEAR_API_KEY|linear\.app)\b",
            text,
            re.I,
        )
    )
    if needs_auth_search and len(cited_auth_paths(text)) < 3:
        return Decision(
            action="REJECT",
            reason="unchecked_existing_auth",
            category="standing_answer",
            default=(
                "The Mini is already signed in to Google, and earlier jobs write to "
                "Sheets, Docs and Linear. Before reporting a missing credential or "
                "asking Rodney to authorize anything, find and reuse the existing auth "
                "path. Cite the paths checked (~/.codex, ~/.config, Application Support, "
                "gcloud or gws, Google MCP token files, Chrome's signed-in profile, and "
                "earlier RESULT.md or LEARNING_LOG writes). Do not create a Linear API "
                "key for the docs freshness checker (Rodney, Nov 20 9:17 PM ET: don't use Linear)."
            ),
        )

    if ID_RE.search(text):
        return Decision(
            action="ALLOW",
            reason="id_or_passkey",
            category="id_or_passkey",
            exact_ask=_one_line_ask(question, context),
        )

    if GENUINE_PERSONAL_RE.search(text) and not PURCHASE_RE.search(text):
        return Decision(
            action="ALLOW",
            reason="genuine_personal_decision",
            category="genuine_personal_decision",
            exact_ask=_one_line_ask(question, context),
        )

    if SEND_RE.search(text):
        econ_outreach = re.search(
            r"\b(economic outreach|shopify|a11y|accessibility|consulting|vouch|podcast[- ]sponsor|" 
            r"partnership|cold outreach|founder outreach|buyer lead|send_queue|outreach_sender)\b",
            text,
            re.I,
        )
        hold_send = re.search(
            r"\b(investor|catch[- ]?up|founder application|" 
            r"safedose|disclos(?:e|ure)|personal info|home address|ssn|driver.?s license|" 
            r"date of birth|person-61|person-69|person-62|passing on|"
            r"compensat\w*|salary|base pay|offer letter|employment contract|equity|binding)\b",
            text,
            re.I,
        )
        routine_recruiter = re.search(
            r"\b(recruiter (?:reply|replies|scheduling|times)|scheduling (?:reply|times)|"
            r"asked for times|availability|intro chat|intro call)\b",
            text,
            re.I,
        )
        if econ_outreach and not hold_send:
            return Decision(
                action="REJECT",
                reason="standing_economic_outreach",
                category="standing_answer",
                default=DEFAULTS["standing_economic_outreach"],
            )
        # t1417s7094: routine recruiter scheduling/logistics go out; high-stakes still come to him.
        # Active-interview and Company-04 already returned ALLOW above via mentions_active_interview.
        if routine_recruiter and not hold_send:
            return Decision(
                action="REJECT",
                reason="routine_recruiter_scheduling",
                category="standing_answer",
                default=DEFAULTS["routine_recruiter_scheduling"],
            )
        # Nov 27: investor catch-ups, founder applications, and other genuine
        # personal send decisions still go to him. Ordinary draft reviews and
        # "approve sending this" asks stay drafts and are not escalated.
        if PERSONAL_INFO_DISCLOSE_RE.search(text) and not FOUNDER_OR_INVESTOR_SEND_RE.search(text) and not mentions_active_interview(text):
            return Decision(
                action="REJECT",
                reason="no_personal_info_disclosure",
                category="standing_answer",
                default=DEFAULTS["no_personal_info_disclosure"],
            )
        if hold_send or FOUNDER_OR_INVESTOR_SEND_RE.search(text):
            return Decision(
                action="ALLOW",
                reason="send_in_his_name",
                category="send_in_his_name",
                exact_ask=_one_line_ask(question, context),
            )
        if PERSONAL_INFO_DISCLOSE_RE.search(text):
            return Decision(
                action="REJECT",
                reason="no_personal_info_disclosure",
                category="standing_answer",
                default=DEFAULTS["no_personal_info_disclosure"],
            )
        return Decision(
            action="REJECT",
            reason="leave_as_draft",
            category="standing_answer",
            default=DEFAULTS["leave_as_draft"],
        )

    if standing:
        return Decision(
            action="REJECT",
            reason="standing_answer",
            category="standing_answer",
            default=standing,
        )

    if PERSONAL_INFO_DISCLOSE_RE.search(text):
        return Decision(
            action="REJECT",
            reason="no_personal_info_disclosure",
            category="standing_answer",
            default=DEFAULTS["no_personal_info_disclosure"],
        )

    if FACT_RE.search(text):
        return Decision(
            action="ALLOW",
            reason="fact_only_he_knows",
            category="fact_only_he_knows",
            exact_ask=_one_line_ask(question, context),
        )

    if PHYSICAL_RE.search(text):
        return Decision(
            action="ALLOW",
            reason="only_he_can_do",
            category="only_he_can_do",
            exact_ask=_one_line_ask(question, context),
        )

    if GREEN_PR_RE.search(text):
        return Decision(
            action="REJECT",
            reason="green_pr",
            category="defaultable",
            default=DEFAULTS["green_pr"],
        )

    if FREE_TIER_RE.search(text) and not PURCHASE_RE.search(text):
        return Decision(
            action="REJECT",
            reason="free_tier",
            category="defaultable",
            default=DEFAULTS["free_tier"],
        )

    if GENUINE_PERSONAL_RE.search(text):
        return Decision(
            action="ALLOW",
            reason="genuine_personal_decision",
            category="genuine_personal_decision",
            exact_ask=_one_line_ask(question, context),
        )

    if bare and not has_substantive_evidence(question, context):
        return Decision(
            action="REJECT",
            reason="missing_link",
            category="delivery",
            default=DEFAULTS["missing_link"],
        )

    # Anything else that is being posed as an ask is rejected with a generic default.
    return Decision(
        action="REJECT",
        reason="not_on_allowlist",
        category="defaultable",
        default=_specific_or_generic(text),
    )


def _specific_or_generic(text: str) -> str:
    n = _norm(text)
    if "safedoseai.com" in n or "seenclearly.com" in n and "removing" in n:
        return (
            "Remove the dead domains from the Vercel account and replace remaining "
            "product-page links with the current Vercel or exampleowner.com URLs. "
            "Do not buy the domains back unless a purchase row is recorded."
        )
    if "recover" in n and ("seenclearly.com" in n or "safedoseai.com" in n):
        return (
            "Do not pursue a paid recovery. Keep the current Vercel and "
            "exampleowner.com links. A buy-back is a purchase and must be a "
            "separate allowed purchase row."
        )
    if "phantom" in n and "session" in n:
        return (
            "Invalidate the exposed Phantom owner session and confirm new sign-in "
            "still works. Do not print cookie values. Report the result with links."
        )
    if "ssl" in n or "certificate" in n:
        return (
            "Request SSL issuance in the Vercel project domain settings from the "
            "Mini signed-in session, then verify HTTPS. Do not ask Rodney."
        )
    if "companion repo scope" in n or "label photo check" in n:
        return (
            "Proceed with the recommended free Label Photo Check Chrome demo, "
            "limited to synthetic samples, and write the scope to a Google Doc or PR."
        )
    if "holdout labels" in n or "saf-166" in n:
        return (
            "Complete the Yes, No, or Fix decisions on the holdout labels, publish "
            "the export as a Google Sheet or Doc, and log the https link."
        )
    if "dosing" in n and ("answers" in n or "78" in n):
        return (
            "Find or compute the dosing answers, verify each one a second way, "
            "publish them as a Google Doc or Sheet, and log the https link on the "
            "Board. Do not ask Rodney to review an unlinked set."
        )
    if "buildhybrid" in n or "edge add-ons" in n or "partner center" in n:
        return (
            "Create the free individual account or proceed with the recommended "
            "scope yourself on the Mini. Ask only if a legal signature, ID check, "
            "or purchase appears."
        )
    if "linkedin account notice" in n or "connected apps" in n:
        return (
            "Review the LinkedIn connected-apps notice from the Mini signed-in "
            "session, revoke anything unexpected, and report the result. Escalate "
            "only if a passkey or 2FA on his phone is required."
        )
    if "codex usage limit" in n or "codex credits" in n:
        # This is a purchase if "buy more" is present; otherwise wait.
        if "buy" in n or "purchase" in n:
            return DEFAULTS["generic"]
        return "Wait for the quota reset and move headless work to the Gemini lane until then. Do not buy credits unless a purchase row is recorded."
    return DEFAULTS["generic"]


def tsv_path(queue: Path | None) -> Path:
    return Path(queue or QUEUE) / TSV_NAME


def read_rows(queue: Path | None) -> list[dict]:
    path = tsv_path(queue)
    if not path.is_file():
        return []
    return read_tsv_dicts(path)


def _write_rows(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        writer = csv.DictWriter(fh, fieldnames=TSV_FIELDS, delimiter="\t", lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") or "" for k in TSV_FIELDS})


def _url_key(url: str) -> str:
    """Normalize an https URL for duplicate matching. Bare site roots (no path) never count."""
    u = re.sub(r"^https://(www\.)?", "", (url or "").strip().lower())
    u = u.split("#", 1)[0].split("?", 1)[0].rstrip("/")
    return u if "/" in u else ""


def _ask_urls(question: str, context: str) -> set:
    return {k for k in (_url_key(u) for u in https_links(blob(question, context))) if k}


def find_duplicate(question: str, context: str, queue: Path | None) -> dict | None:
    """Return an open or pending row that asks the same decision (same URL or same question text)."""
    urls = _ask_urls(question, context)
    nq = _norm(question).strip()
    for row in read_rows(queue):
        if not is_open_status(row.get("status", "")):
            continue
        if nq and _norm(row.get("question", "")).strip() == nq:
            return row
        if urls and urls & _ask_urls(row.get("question", ""), row.get("context", "")):
            return row
    return None



def needs_rodney_row_id(row: dict) -> str:
    """Stable id for one needs-rodney.tsv row, used to dedupe Slack posts."""
    raw = "\t".join([
        row.get("asked_at_et", "") or "",
        row.get("task", "") or "",
        row.get("agent", "") or "",
        row.get("question", "") or "",
    ])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def slack_notify_enabled(queue: Path) -> bool:
    flag = os.environ.get("AQ_SLACK_NOTIFY", "").strip()
    if flag == "0":
        return False
    if flag == "1":
        return True
    try:
        return Path(queue).resolve() == (Path.home() / "agent-queue").resolve()
    except OSError:
        return False


def _posted_ids_path(queue: Path) -> Path:
    return Path(queue) / "state" / "slack-needs-rodney-posted.json"


def _load_posted_ids(queue: Path) -> list:
    path = _posted_ids_path(queue)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(data, dict):
        ids = data.get("ids") or []
        return list(ids) if isinstance(ids, list) else []
    return []


def _save_posted_ids(queue: Path, ids: list) -> None:
    path = _posted_ids_path(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps({"ids": sorted(set(ids))}, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def notify_needs_rodney_slack(row: dict, queue: Path, exact_ask: str = "", now=None) -> dict:
    """Queue an accepted needs-Rodney row for the next digest, or post now if it
    is a genuine exception. Deduped by row id. No task or agent ids in the body.

    Disabled for throwaway queues unless AQ_SLACK_NOTIFY=1.
    """
    rid = needs_rodney_row_id(row)
    out = {"posted": False, "row_id": rid, "status": "skipped"}
    if not slack_notify_enabled(queue):
        out["status"] = "disabled"
        return out
    ids = _load_posted_ids(queue)
    if rid in ids:
        out["status"] = "duplicate"
        return out
    step = (exact_ask or row.get("question") or "").strip()
    if not step:
        out["status"] = "empty"
        return out
    try:
        import slack_format
        import slack_rate
        import slack_post
        step = slack_format.second_person(step)
        try:  # escalation gate already passed in append_ask; let slack_post/slack_rate see the exact text as cleared
            import escalation_gate
            escalation_gate.clear_text(queue, step, "append_ask")
            escalation_gate.clear_text(queue, row.get("question") or "", "append_ask")
        except Exception:
            pass
        if slack_rate.is_exception(step):
            text = slack_format.compose("Needs you now", status="alert", bullets=[step])
            allowed, why = slack_rate.can_post_exception(queue, "needs-rodney", now=now)
            if allowed:
                slack_post.post("needs-rodney", text)
                slack_rate.record_exception(queue, "needs-rodney", now=now)
                ids.append(rid)
                _save_posted_ids(queue, ids)
                out["posted"] = True
                out["status"] = "posted-exception"
                return out
        slack_rate.enqueue_items(queue, "needs-rodney", [{"id": rid, "kind": "text", "text": step}], now=now)
        ids.append(rid)
        _save_posted_ids(queue, ids)
        flushed = slack_rate.flush_due(queue, now=now, poster=slack_post.post, channels=["needs-rodney"])
        if flushed.get("needs-rodney"):
            out["posted"] = True
            out["status"] = "posted-digest"
            return out
        out["status"] = "queued"
        return out
    except Exception as exc:
        out["status"] = "error"
        out["error"] = str(exc)
        return out


def _escalation_check(queue: Path, question: str, context: str, task: str, escalation):
    """Run tools/escalation_gate.py for an ask that classify allowed. None when the gate is off for this queue."""
    try:
        import escalation_gate as eg
    except Exception as exc:  # noqa: BLE001 - fail closed on the real queue: a missing gate must not open the door
        if os.environ.get("AQ_ESCALATION_GATE", "") == "0":
            return None
        raise RuntimeError(f"escalation_gate unavailable: {exc}") from exc
    if not eg.enabled(queue):
        return None
    d = eg.decide(escalation or {}, queue, task=task, context=f"{question} {context}", channel="needs-rodney", text=question)
    out = {"verdict": d, "reroute": None}
    if d.allowed:
        eg.clear_text(queue, question, d.gate_id)
    else:
        out["reroute"] = eg.reroute(queue, task, question, d)
    return out


def append_ask(
    question: str,
    context: str = "",
    task: str = "",
    agent: str = "",
    queue: Path | None = None,
    stage: bool = True,
    now=None,
    escalation: dict | None = None,
) -> dict:
    """Append an allowed ask, or rewrite a rejected one into a ticket.

    This is the only supported writer for needs-rodney.tsv. Dec 5 2026 (t2337u): an ask that passes classify
    must also pass tools/escalation_gate.py (failing step + proven fallbacks, or a human-only gate), else it
    is rerouted to the queue and never reaches Rodney. `escalation` carries that proof.
    """
    queue = Path(queue) if queue else QUEUE
    decision = classify(question, context, queue=queue)
    if decision.allowed:
        eg = _escalation_check(queue, question, context, task, escalation)
        if eg is not None and not eg["verdict"].allowed:
            _log(queue, f"{stamp_et(now)} ESCALATION-GATE REJECT {eg['verdict'].reason} task={task or '-'} {question[:120]}")
            return {"decision": decision.as_dict(), "wrote": False, "staged": eg["reroute"], "status": "gate_rejected",
                    "action": "reroute", "gate": eg["verdict"].as_dict(), "reroute": eg["reroute"]}
    result = {
        "decision": decision.as_dict(),
        "wrote": False,
        "staged": None,
        "status": "",
    }
    if decision.allowed:
        dup = find_duplicate(question, context, queue)
        if dup:
            result["action"] = "duplicate"
            result["status"] = "duplicate"
            result["duplicate_of"] = {"task": dup.get("task", ""), "asked_at_et": dup.get("asked_at_et", "")}
            print(f"duplicate: open row already asks this ({dup.get('task', '')}, {dup.get('asked_at_et', '')}); not added", file=sys.stderr)
            return result
        path = tsv_path(queue)
        path.parent.mkdir(parents=True, exist_ok=True)
        new = {
            "asked_at_et": stamp_et(now),
            "task": task or "",
            "agent": agent or "",
            "question": " ".join(question.split()),
            "context": " ".join(context.split()),
            "status": "open",
        }
        file_exists = path.is_file()
        with path.open("a", newline="", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            if not file_exists or path.stat().st_size == 0:
                fh.write("\t".join(TSV_FIELDS) + "\n")
            fh.write("\t".join(new.get(k, "") for k in TSV_FIELDS) + "\n")
        result["wrote"] = True
        result["status"] = "open"
        if eg is not None:
            result["gate"] = eg["verdict"].as_dict()
            if eg["verdict"].unproven:
                new["context"] = "UNPROVEN (escalation gate reroute cap): " + new["context"]
        result["exact_ask"] = decision.exact_ask
        result["row"] = new
        result["row_id"] = needs_rodney_row_id(new)
        result["slack"] = notify_needs_rodney_slack(new, queue, exact_ask=decision.exact_ask, now=now)
        return result

    # Rejected: do not open a needs-Rodney row. Stage a ticket that executes the default.
    staged = None
    if stage:
        staged = stage_default_ticket(
            queue,
            question=question,
            context=context,
            default=decision.default,
            reason=decision.reason,
            task=task,
            now=now,
        )
    result["staged"] = staged
    result["status"] = "rejected"
    _log(queue, f"{stamp_et(now)} REJECT {decision.reason} task={task or '-'} {question[:120]}")
    return result


def _log(queue: Path, line: str) -> None:
    path = Path(queue) / "needs-rodney-guard.log"
    try:
        with path.open("a", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            fh.write(line if line.endswith("\n") else line + "\n")
    except OSError:
        pass


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return (s or "needs-rodney-default")[:60]


def _question_sig(question: str, reason: str) -> str:
    """t1151u: one repeating alert (header mismatch, stale stripe N h) spawned 31 Codex tickets overnight."""
    q = re.sub(r"\d+(\.\d+)?", "#", str(question or "")).lower()
    q = re.sub(r"\s+", " ", q).strip()
    return f"{reason}|{q[:120]}"


def _full_question_sig(question: str, reason: str) -> str:
    """L-0147: compare the whole multiline question, not the first 120 chars, so a change on any line
    (for example a new line two) stages a new ticket while an unchanged ask reuses the open one."""
    q = re.sub(r"\d+(\.\d+)?", "#", str(question or "")).lower()
    # T-483706: the health sweep sends the same ask both as Slack markdown ("*Needs you: 3 ...*",
    # ":warning:", "Security: Backup blocked:") and as a stripped copy ("Needs you 3 ...", "warning");
    # comparing raw punctuation saw two asks, so an open ticket never deduped. Compare words only.
    q = re.sub(r"[^a-z0-9#\u2022]+", " ", q)
    q = re.sub(r"\s+", " ", q).strip()
    return f"{str(reason or '').strip()}|{q}"


def _parse_default_ticket(text: str):
    """Read (reason, question) back from a ticket body written by stage_default_ticket.
    L-0147: the reason can contain ')' ('... (rerouted)') and the question spans lines; the old
    one-line, stop-at-')' parse never matched, so one health-sweep ask re-fired 94 tickets.
    Parse to the fixed delimiters the body writes; fall back to the old forms for legacy bodies."""
    m = (re.search(r"rejected by tools/needs_rodney_guard\.py \((.*?)\)\. Source task:", text, re.S)
         or re.search(r"rejected by tools/needs_rodney_guard\.py \(([^)]*)\)", text))
    m2 = (re.search(r"Original question: (.*?)\n\nContext:", text, re.S)
          or re.search(r"Original question: (.*)", text))
    if not (m and m2):
        return None
    return m.group(1), m2.group(1)


def open_default_ticket_for(queue: Path, question: str, reason: str):
    sig = _full_question_sig(question, reason)
    for sub in ("next-queue", "ready", "running", "held"):
        for folder in sorted((Path(queue) / sub).glob("T-*")):
            try:
                text = (folder / "TASK.md").read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "rejected by tools/needs_rodney_guard.py" not in text:
                continue
            parsed = _parse_default_ticket(text)
            if parsed and _full_question_sig(parsed[1], parsed[0]) == sig:
                return folder
    return None


def lane_for_default(reason: str, default: str) -> str:
    """t1807u: the rerouted ticket runs on the lane the route names. A regular-Chrome or screen-lane route
    staged as LANE=headless with 'No everyday Chrome' contradicted the newer owner rule (t1789u/t1791u/t1793u)
    and could only fail again."""
    head = (default or "").split(":", 1)[0].lower()  # "Route to Codex (browser-parallel, ...)" names the lane
    if reason == "regular_chrome_untried":
        return "screen"
    if "browser-parallel" in head or "agent-parallel" in head:
        return "browser-parallel"
    if any(k in head for k in ("regular mini chrome", "regular chrome", "screen lane", "everyday chrome")):
        return "screen"
    return "headless"


def stage_default_ticket(
    queue: Path,
    question: str,
    context: str,
    default: str,
    reason: str,
    task: str = "",
    now=None,
    lane: str = "",
) -> dict | None:
    """Stage an approved ticket that executes the default on the route's lane. No sends, no purchases."""
    lane = lane or lane_for_default(reason, default)
    queue = Path(queue)
    nxt = queue / "next-queue"
    dup = open_default_ticket_for(queue, question, reason)
    if dup:
        return {"id": dup.name.split("-")[0] + "-" + dup.name.split("-")[1], "folder": str(dup), "exists": True, "duplicate": True}
    try:
        nxt.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import task_ids
        numbers = task_ids.allocate(1, queue=queue) if hasattr(task_ids, "allocate") else None
        if numbers is None:
            # task_ids.py exposes --allocate via CLI / maybe a different API.
            numbers = _allocate_ids(queue, 1)
    except Exception:
        numbers = _allocate_ids(queue, 1)
    if not numbers:
        return None
    tid = f"T-{numbers[0]}"
    slug = slugify(f"{reason}-{task or 'ask'}")
    folder = nxt / f"{tid}-{slug}"
    if folder.exists():
        return {"id": tid, "folder": str(folder), "exists": True}
    when = stamp_et(now)
    approved_at = now_et(now).strftime("%Y-%m-%d %H:%M")
    title = f"Execute default for rejected ask ({reason})"
    body = (
        f"{default}\n\n"
        f"This ticket exists because an ask to Rodney was rejected by "
        f"tools/needs_rodney_guard.py ({reason}). Source task: {task or 'n/a'}.\n\n"
        f"Original question: {question}\n\n"
        f"Context: {context}\n\n"
        f"Constraints: no sends in Rodney's name, no purchases, no legal signatures, "
        f"no ID or passkey steps that need his device. If a shareable https link is "
        f"missing, publish a Google Doc, Google Sheet, or PR and log that link on the "
        f"Board and the Distribution Log before marking this delivered.\n\n"
        f"Write evidence/report.md with the action taken and the https link.\n\n"
        + _ticket_rules(tid, lane)
    )
    try:
        folder.mkdir(parents=True)
        (folder / "evidence").mkdir(exist_ok=True)
        (folder / "TASK.md").write_text(f"# {tid} {title}\n\nBoard row: {tid} on the Agent Task Board.\n\n{body}", encoding="utf-8")
        (folder / "APPROVED").write_text(
            "Approved by: needs_rodney_guard.py (Rodney standing rule Nov 20 2026 7:29 PM ET)\n"
            f"Approved at: {approved_at}\n"
            f"Board row: {tid}\n",
            encoding="utf-8",
        )
        try:  # grok_budget provenance (t1098u): Mini generator vs Grok-staged
            import grok_budget as _gbp
            _gbp.stamp_provenance(folder, 'needs_rodney_guard.py')
        except Exception:  # noqa: BLE001
            pass
        (folder / "LANE").write_text(f"{lane}\n", encoding="utf-8")
        (folder / "ESTIMATE_MIN").write_text("25\n", encoding="utf-8")
        (folder / "EFFORT").write_text("medium\n", encoding="utf-8")
        (folder / "MODEL").write_text("gpt-6.2-sol\n", encoding="utf-8")
        (folder / "VALUE").write_text("C\n", encoding="utf-8")
        (folder / "CHECKPOINT.md").write_text(f"{when} staged by needs_rodney_guard.py; default={reason}\n", encoding="utf-8")
        (folder / "VERIFY.sh").write_text(_verify_script(), encoding="utf-8")
        (folder / "VERIFY.sh").chmod(0o755)
    except OSError as error:
        return {"id": tid, "error": str(error)}
    return {"id": tid, "folder": str(folder), "reason": reason, "lane": lane}


def _allocate_ids(queue: Path, n: int) -> list[int]:
    try:
        import subprocess
        out = subprocess.check_output(
            [sys.executable, str(Path(__file__).resolve().parent / "task_ids.py"), "--allocate", str(n)],
            cwd=str(queue),
            text=True,
            timeout=30,
        )
        found = [int(x) for x in re.findall(r"\bT-(\d+)\b", out)]
        if found:
            return found[:n]
        found = [int(x) for x in re.findall(r"\b(\d{3,5})\b", out)]
        return found[:n]
    except Exception:
        return []


def _ticket_rules(tid: str, lane: str = "headless") -> str:
    return (
        "## Rules\n"
        f"- Board row: {tid} on the Agent Task Board (Sheet {BOARD_ID}, tab Tasks). "
        "Use only this ID. Stage Board updates in pending-board-update.tsv.\n"
        "- Read ~/agent-queue/TASK_RULES.md and the Needs Rodney gate section. "
        "Before any ask to Rodney, run python3 ~/agent-queue/tools/needs_rodney_guard.py classify.\n"
        + (f"- Lane: {lane}. Browser work: the isolated agent profile first; if it hits a sign-in or passkey wall on "
           "authorized work, use Rodney's regular Chrome on the Mac Mini (owner rule t1789u/t1791u/t1793u). "
           "Never click unapproved pay, binding signature or send.\n" if lane in ("screen", "browser-parallel") else
           "- Lane: headless (no GUI in this lane). If the work needs a signed-in browser, report the exact step so "
           "the guard reroutes it to the screen lane (regular Mini Chrome); do not ask Rodney.\n") +
        "- Isolation: work in this task folder and a mktemp dir under it. "
        "needs-rodney.tsv may be written only through tools/needs_rodney_guard.py.\n"
        "- Writing: plain, short, no em dashes or en dashes, no buzzwords. Never print secrets. "
        "No payments or purchases. No sends in Rodney's name.\n"
        "- Any RESULT or report meant for Rodney must include a shareable https link "
        "(Google Doc, Google Sheet, PR, or live URL), not only a local file path. "
        "Log that link on the Board and the Distribution Log before marking delivered.\n"
        "- Finish: RESULT.md first line exactly `STATUS: SUCCESS`, `STATUS: BLOCKED` or "
        "`STATUS: FAILED`, then counts, `## ATTEMPTS`, evidence paths, and a section headed "
        "exactly `## How we verified` naming at least two independent checks.\n"
    )


def _verify_script() -> str:
    return (
        "#!/bin/bash\n"
        "set -euo pipefail\n"
        "cd \"$(dirname \"$0\")\"\n"
        "test -f RESULT.md\n"
        "head -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$'\n"
        "grep -Fxq '## How we verified' RESULT.md\n"
        "if ! head -1 RESULT.md | grep -q '^STATUS: SUCCESS$'; then "
        "echo \"NOT-COMPLETED $(head -1 RESULT.md | cut -d' ' -f2 | tr A-Z a-z)-reported\"; exit 1; fi\n"
        "python3 - <<'VPY'\n"
        "from pathlib import Path\n"
        "import sys\n"
        "sys.path.insert(0, str(Path.home() / 'agent-queue' / 'tools'))\n"
        "import needs_rodney_guard\n"
        "text = Path('RESULT.md').read_text(encoding='utf-8', errors='replace')\n"
        "for p in Path('evidence').glob('*'):\n"
        "    if p.is_file():\n"
        "        text += '\\n' + p.read_text(encoding='utf-8', errors='replace')[:4000]\n"
        "d = needs_rodney_guard.check_delivery(text)\n"
        "assert d.allowed, d.default\n"
        "assert '\\u2014' not in text and '\\u2013' not in text, 'dash'\n"
        "VPY\n"
        "python3 ~/agent-queue/tools/check_task_evidence.py \"$PWD\"\n"
    )


def is_open_status(status: str) -> bool:
    s = (status or "").strip().lower()
    return s in {"open", "pending"} or s.startswith("pending") or s.startswith("open")


def resolve_row(row: dict, decision: Decision, evidence: str, now=None) -> dict:
    updated = dict(row)
    updated["status"] = (
        f"resolved {stamp_et(now)} by needs_rodney_guard: {decision.reason}. {evidence}"
    )[:500]
    return updated


# t1774u incident 4 (stale Task Board / Needs Rodney records): only a send-approval ask is answered by the send
# itself. Signatures, NDAs, payments and legal terms on the same task stay open.
SEND_APPROVAL_ASK_RE = re.compile(r"\b(send|sending|sent|email|reply|follow.?up|outreach|release)\b", re.I)


def resolve_task_after_send(queue: Path | None, task: str, evidence: str, now=None) -> list[dict]:
    """Close open send-approval asks for TASK after a confirmed send (record-sent). Keyed by task id; rewrites
    only the status column of the matching local rows. The keyed Needs Rodney tab sync (push_tab_rows_keyed)
    then writes G:H for exactly those rows. Returns the rows it closed."""
    queue = Path(queue) if queue else QUEUE
    task = (task or "").strip()
    if not task:
        return []
    path = tsv_path(queue)
    if not path.is_file():
        return []
    rows = read_rows(queue)
    closed = []
    for row in rows:
        if (row.get("task") or "").strip() != task or not is_open_status(row.get("status") or ""):
            continue
        q = row.get("question") or ""
        if not SEND_APPROVAL_ASK_RE.search(q) or LEGAL_RE.search(q) or PURCHASE_RE.search(q):
            continue
        row["status"] = f"resolved {stamp_et(now)} by record-sent (t1774u): {evidence}"[:500]
        closed.append(dict(row))
    if closed:
        _write_rows(path, rows)
        try:
            import postmortem
            postmortem.bump_metric("prevented_recurrences", key=f"board-after-send:{task}:{evidence[:40]}",
                                   detail=f"{task} Needs Rodney closed by the send itself", queue=queue)
        except Exception:
            pass
    return closed


def sweep_tsv(queue: Path | None = None, stage: bool = True, dry_run: bool = False, now=None) -> dict:
    """Classify every open or pending needs-rodney.tsv row and resolve rejects."""
    queue = Path(queue) if queue else QUEUE
    path = tsv_path(queue)
    rows = read_rows(queue)
    rejected = []
    allowed = []
    unchanged = []
    new_rows = []
    for row in rows:
        if not is_open_status(row.get("status") or ""):
            new_rows.append(row)
            unchanged.append(row)
            continue
        decision = classify(row.get("question") or "", row.get("context") or "", queue=queue)
        if decision.allowed:
            # Keep the row, but make sure a one-line exact ask and a link are visible.
            kept = dict(row)
            if decision.exact_ask and decision.exact_ask not in (kept.get("question") or ""):
                # Do not rewrite the question; report the exact ask alongside.
                pass
            new_rows.append(kept)
            allowed.append({"row": kept, "decision": decision.as_dict()})
            continue
        evidence_parts = [decision.default]
        staged = None
        if stage and not dry_run and decision.reason not in {"no_go", "marketing_consent", "fiverr_dropped", "standing_answer", "former_coworker_flag"}:
            staged = stage_default_ticket(
                queue,
                question=row.get("question") or "",
                context=row.get("context") or "",
                default=decision.default,
                reason=decision.reason,
                task=row.get("task") or "",
                now=now,
            )
            if staged and staged.get("id"):
                evidence_parts.append(f"staged {staged['id']}")
        evidence = " ".join(evidence_parts)
        resolved = resolve_row(row, decision, evidence, now=now)
        if dry_run:
            new_rows.append(row)
        else:
            new_rows.append(resolved)
        rejected.append({
            "task": row.get("task") or "",
            "question": row.get("question") or "",
            "reason": decision.reason,
            "default": decision.default,
            "staged": staged,
            "status": resolved["status"] if not dry_run else "dry-run",
        })
    if not dry_run:
        _write_rows(path, new_rows)
        _log(queue, f"{stamp_et(now)} SWEEP rejected={len(rejected)} allowed={len(allowed)}")
    return {
        "rejected": rejected,
        "allowed": allowed,
        "open_allowed": len(allowed),
        "rejected_count": len(rejected),
        "dry_run": dry_run,
    }


def _alert_with_escalation(decision: Decision, reason: str, kind: str, queue, escalation, task: str) -> Decision:
    """An ALERT that asks Rodney for something is a handback: it also needs escalation proof."""
    if not decision.allowed:
        return decision
    eg = _escalation_check(Path(queue) if queue else QUEUE, reason or "", f"ALERT {kind}", task, escalation)
    if eg is not None and not eg["verdict"].allowed:
        return Decision(action="REJECT", reason="escalation_gate:" + eg["verdict"].reason,
                        default="Escalation gate: try every viable fallback (Codex, regular Chrome, LastPass, connectors, Grok Bot box browser) and record each with tools/escalation_gate.py before asking Rodney.",
                        category="escalation")
    return decision


def gate_alert(kind: str, reason: str, queue: Path | None = None, escalation: dict | None = None, task: str = "") -> Decision:
    """Classify an ALERT body. System kinds always pass. Ask-like reasons are gated."""
    kind = (kind or "").strip().upper().replace("_", "-")
    # AGENT-QUESTION must go through classify first. ASK_RE is too narrow to catch
    # "Apply anyway?" so a Finni-style standing answer used to be treated as a
    # system alert and told Chief of Staff to text Rodney.
    if kind == "AGENT-QUESTION":
        return _alert_with_escalation(classify(reason or "", context=f"ALERT {kind}", queue=queue), reason, kind, queue, escalation, task)
    if kind in SYSTEM_ALERT_KINDS and not ASK_RE.search(reason or ""):
        return Decision(action="ALLOW", reason="system_alert", category="alert", exact_ask="")
    if not ASK_RE.search(reason or "") and kind in SYSTEM_ALERT_KINDS:
        return Decision(action="ALLOW", reason="system_alert", category="alert")
    # An alert that asks Rodney to decide is classified as an ask.
    return _alert_with_escalation(classify(reason or "", context=f"ALERT {kind}", queue=queue), reason, kind, queue, escalation, task)


def gate_board_update(tab: str, field: str, value: str, queue: Path | None = None) -> Decision:
    """Gate a Board Blocker / needs Rodney or Open Items write."""
    tab = (tab or "").strip()
    field = (field or "").strip()
    value = value or ""
    is_blocker = field.lower() in {"blocker / needs rodney", "blocker/needs rodney", "needs rodney"}
    is_open_items = tab.lower() in {"open items", "open-items"}
    if not (is_blocker or is_open_items):
        return Decision(action="ALLOW", reason="not_an_ask", category="board")
    # Empty / clearing the blocker is always allowed.
    if not value.strip() or value.strip().lower() in {"", "n/a", "none", "-"}:
        return Decision(action="ALLOW", reason="clear_blocker", category="board")
    return classify(value, context=f"Board tab={tab} field={field}", queue=queue)


def sweep_pending_board(queue: Path | None = None, dry_run: bool = False, now=None) -> dict:
    """Rewrite pending-board-update.tsv rows that would ask Rodney illegally."""
    queue = Path(queue) if queue else QUEUE
    path = queue / "pending-board-update.tsv"
    if not path.is_file():
        return {"rewritten": 0, "rows": []}
    rows = read_tsv_dicts(path)
    fields = list(rows[0].keys()) if rows else [
        "task_id", "sheet", "tab", "row_or_key", "field", "value", "recorded_at_et"
    ]
    changed = []
    out = []
    for row in rows:
        value = row.get("value") or ""
        # Already rewritten by a prior sweep: do not re-classify the resolution text
        # (Open Items / blocker fields would otherwise loop every pass).
        if value.startswith("Resolved by needs_rodney_guard"):
            out.append(row)
            continue
        decision = gate_board_update(row.get("tab") or "", row.get("field") or "", value, queue=queue)
        if decision.allowed:
            out.append(row)
            continue
        new = dict(row)
        new["value"] = (
            f"Resolved by needs_rodney_guard ({decision.reason}): {decision.default}"
        )[:400]
        new["recorded_at_et"] = stamp_et(now)
        if not dry_run:
            out.append(new)
        else:
            out.append(row)
        changed.append({"task_id": row.get("task_id"), "reason": decision.reason, "default": decision.default})
    if changed and not dry_run:
        with path.open("w", newline="", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            writer = csv.DictWriter(fh, fieldnames=fields, delimiter="\t", lineterminator="\n", extrasaction="ignore")
            writer.writeheader()
            for row in out:
                writer.writerow(row)
    return {"rewritten": len(changed), "rows": changed, "dry_run": dry_run}


def guard_pass(queue: Path | None = None, stage: bool = True, dry_run: bool = False) -> dict:
    """One enforcement pass used by headless_guard and dispatch_pass."""
    queue = Path(queue) if queue else QUEUE
    try:
        tsv = sweep_tsv(queue, stage=stage, dry_run=dry_run)
    except Exception as error:
        tsv = {"error": f"{type(error).__name__}: {error}", "rejected": [], "allowed": []}
    try:
        board = sweep_pending_board(queue, dry_run=dry_run)
    except Exception as error:
        board = {"error": f"{type(error).__name__}: {error}", "rewritten": 0}
    try:
        tab_rows = build_tab_rows(queue)
        if not dry_run:
            write_tab_tsv(queue, tab_rows)
        tab = {"rows": len(tab_rows)}
    except Exception as error:
        tab = {"error": f"{type(error).__name__}: {error}", "rows": 0}
    return {"tsv": tsv, "board": board, "tab": tab}



TAB_NAME = "Needs Rodney"
TAB_FIELDS = ["category", "exact_ask", "link", "cost", "deadline", "source"]
TAB_TSV = "needs-rodney-tab.tsv"


def is_admin_noise(question: str, context: str = "") -> bool:
    return bool(ADMIN_NOISE_RE.search(blob(question, context)))


def build_tab_rows(queue: Path | None = None) -> list[dict]:
    """Canonical rows for the Board 'Needs Rodney' tab: allowed, non-noise asks only."""
    queue = Path(queue) if queue else QUEUE
    out = []
    seen = set()
    for row in read_rows(queue):
        if not is_open_status(row.get("status") or ""):
            continue
        q = row.get("question") or ""
        c = row.get("context") or ""
        if is_admin_noise(q, c):
            continue
        decision = classify(q, c, queue=queue)
        if not decision.allowed:
            continue
        ask = decision.exact_ask or " ".join(q.split())
        links = https_links(blob(q, c))
        key = (decision.category, ask[:160].lower())
        if key in seen:
            continue
        seen.add(key)
        costs = re.findall(r"\$[0-9][0-9,]*(?:\.\d+)?", blob(q, c))
        cost = " / ".join(dict.fromkeys(costs))
        deadline = ""
        dm = re.search(
            r"\b(?:by |deadline |before )?(?:mon|tue|wed|thu|fri|sat|sun)?\s*"
            r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2}"
            r"(?:,?\s*20\d{2})?(?:\s+at\s+\d{1,2}:\d{2}\s*(?:am|pm)?\s*et)?",
            blob(q, c),
            re.I,
        )
        if dm:
            deadline = " ".join(dm.group(0).split())
        out.append({
            "category": decision.category or decision.reason,
            "exact_ask": ask[:400],
            "link": links[0] if links else "",
            "cost": cost,
            "deadline": deadline,
            "source": (row.get("task") or "").strip(),
        })
    return out


def write_tab_tsv(queue: Path | None = None, rows: list[dict] | None = None) -> Path:
    queue = Path(queue) if queue else QUEUE
    path = queue / TAB_TSV
    rows = list(rows if rows is not None else build_tab_rows(queue))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        writer = csv.DictWriter(fh, fieldnames=TAB_FIELDS, delimiter="\t", lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") or "" for k in TAB_FIELDS})
    # t1765u (Nov 30 2026): the old index-based A-F delta rewrite shifted asks under a
    # Status column it never wrote, so resolved asks stayed "Open" on the live tab. The
    # sheet is now synced by keyed single-row ops: each ask keeps its row (rowmap), new
    # asks append, and asks that leave the open set get their own Status cell resolved.
    if Path(queue).resolve() == Path(QUEUE).resolve():
        try:
            push_tab_rows_keyed(queue, rows)
        except Exception:
            pass
    return path


TAB_ROWMAP = "state/needs-rodney-tab-rowmap.json"


def tab_row_key(row: dict) -> str:
    ask = " ".join(str(row.get("exact_ask") or "").split())[:160].lower()
    return f"{str(row.get('source') or '').strip()}|{ask}"


def push_tab_rows_keyed(queue, rows, now=None, enqueue=None) -> int:
    """Keyed per-row sync of the Board Needs Rodney tab. Never rewrites other rows."""
    queue = Path(queue)
    path = queue / TAB_ROWMAP
    try:
        rowmap = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0  # no map: do nothing rather than index-rewrite the live tab
    if enqueue is None:
        import google_outbox
        enqueue = lambda op: google_outbox.enqueue(queue, op, now=now)
    entries = rowmap.setdefault("rows", {})
    when = stamp_et(now)
    open_keys = set()
    ops = 0
    for row in rows:
        key = tab_row_key(row)
        open_keys.add(key)
        ent = entries.get(key)
        if ent is None:
            nxt = max([int(e.get("row") or 0) for e in entries.values()] + [int(rowmap.get("last_row") or 1)]) + 1
            values = [str(row.get(k, "") or "") for k in TAB_FIELDS] + [
                "Open", f"{when} needs_rodney_guard: genuine human-only ask (t1761u gate)"]
            enqueue({"kind": "sheet_values", "spreadsheet_id": BOARD_ID, "range": f"Needs Rodney!A{nxt}",
                     "values": [values], "key": f"needs-rodney-row:{nxt}", "source": "needs_rodney_guard"})
            entries[key] = {"row": nxt, "status": "Open"}
            rowmap["last_row"] = nxt
            ops += 1
        elif not str(ent.get("status") or "").startswith("Open"):
            r = int(ent["row"])
            enqueue({"kind": "sheet_values", "spreadsheet_id": BOARD_ID, "range": f"Needs Rodney!G{r}",
                     "values": [["Open", f"{when} needs_rodney_guard: reopened, genuine human-only ask"]],
                     "key": f"needs-rodney-row:{r}:status", "source": "needs_rodney_guard"})
            ent["status"] = "Open"
            ops += 1
    for key, ent in entries.items():
        if key in open_keys or not str(ent.get("status") or "").startswith("Open"):
            continue
        r = int(ent["row"])
        enqueue({"kind": "sheet_values", "spreadsheet_id": BOARD_ID, "range": f"Needs Rodney!G{r}",
                 "values": [["Resolved", f"{when} needs_rodney_guard: no longer an open human-only ask on the Mini"]],
                 "key": f"needs-rodney-row:{r}:status", "source": "needs_rodney_guard"})
        ent["status"] = "Resolved"
        ops += 1
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(rowmap, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)
    return ops

def _print_decision(decision: Decision) -> int:
    print(f"{decision.action}\treason={decision.reason}")
    if decision.exact_ask:
        print(f"exact_ask\t{decision.exact_ask}")
    if decision.default:
        print(f"default\t{decision.default}")
    return 0 if decision.allowed else 2


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", type=Path, default=None, help="queue root (default ~/agent-queue)")
    sub = parser.add_subparsers(dest="cmd")

    c = sub.add_parser("classify", help="classify a proposed ask")
    c.add_argument("--question", required=True)
    c.add_argument("--context", default="")

    a = sub.add_parser("append", help="append an allowed ask, or stage a default ticket")
    a.add_argument("--question", required=True)
    a.add_argument("--context", default="")
    a.add_argument("--task", default="")
    a.add_argument("--agent", default="")
    a.add_argument("--no-stage", action="store_true")
    a.add_argument("--failing-step", default="", help="escalation gate: the exact step that failed")
    a.add_argument("--fallback", action="append", default=[], help="escalation gate: tool|result|evidence (repeatable)")
    a.add_argument("--human-only", default=None, help="escalation gate: kind:reason (2fa_device, spend_over_25, deletion, legal_identity)")
    a.add_argument("--amount", type=float, default=None)

    s = sub.add_parser("sweep", help="classify open needs-rodney.tsv rows")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--no-stage", action="store_true")

    d = sub.add_parser("check-delivery", help="check a RESULT/report/Open Item for a shareable link")
    d.add_argument("--text", required=True)

    g = sub.add_parser("gate-alert", help="classify an ALERT body")
    g.add_argument("--kind", required=True)
    g.add_argument("--reason", required=True)

    b = sub.add_parser("gate-board", help="classify a Board write")
    b.add_argument("--tab", required=True)
    b.add_argument("--field", required=True)
    b.add_argument("--value", required=True)

    args = parser.parse_args(argv)
    queue = args.queue
    if args.cmd == "classify":
        return _print_decision(classify(args.question, args.context, queue=queue))
    if args.cmd == "check-delivery":
        return _print_decision(check_delivery(args.text))
    if args.cmd == "gate-alert":
        return _print_decision(gate_alert(args.kind, args.reason, queue=queue))
    if args.cmd == "gate-board":
        return _print_decision(gate_board_update(args.tab, args.field, args.value, queue=queue))
    if args.cmd == "append":
        import escalation_gate as _eg
        esc = _eg.payload_from_args(args) if (args.failing_step or args.fallback or args.human_only) else None
        result = append_ask(
            args.question, args.context, task=args.task, agent=args.agent,
            queue=queue, stage=not args.no_stage, escalation=esc,
        )
        print(json.dumps(result, indent=2, default=str))
        if result.get("status") == "gate_rejected":
            return 3
        return 0 if result.get("action") == "duplicate" or result["decision"]["action"] == "ALLOW" else 2
    if args.cmd == "sweep":
        result = sweep_tsv(queue, stage=not args.no_stage, dry_run=args.dry_run)
        print(json.dumps(result, indent=2, default=str))
        return 0
    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
