#!/usr/bin/env python3
"""Enforced gate for asks to Rodney.

Standing rule (Rodney, Nov 20 2026, 7:29 PM ET; shareable-link amendment
7:36 PM ET): memory notes have not stopped agents from sending him
decisions he does not need to make. Every path that would write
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
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

ET = dt.timezone(dt.timedelta(hours=-5))
QUEUE = Path.home() / "agent-queue"
TSV_NAME = "needs-rodney.tsv"
TSV_FIELDS = ["asked_at_et", "task", "agent", "question", "context", "status"]
BOARD_ID = "EXAMPLE_DOC_ID_08"
DIST_LOG_ID = "18ssZMKlLvHPJ1_ao1IvEwHx3-RzCVRxe3VzBWpluQN0"
# Distribution log id may vary; the gate only requires that a https link be
# logged, it does not write the log itself from classify().

ACTIVE_INTERVIEW = (
    "company-11",
    "company-01",
    "company-02",
    "company-03",
    "company-03",
    "company-04",
    "company-08 health",
)
# Company-08 is listed with the active-interview set in TASK_RULES.md.
NO_GO_RECIPIENTS = (
    "Person-01",
    "partnerco",
    "Person-02",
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
    r"\b(purchase(?: decision)?|buy(?: more)?|pay(?:ment)?|checkout|paid (?:list|plan|slot|tier|boost)|"
    r"credits|order card|billing|upgrade(?: to)? pro|spending limit)\b|"
    r"should rodney purchase|\bpurchase decision:",
    re.I,
)
LEGAL_RE = re.compile(
    r"\b(terms of (?:service|use|use and privacy)|terms & conditions|terms and conditions|"
    r"candidate terms|release agreement|privacy policy|nda\b|non-disclosure|"
    r"e-?signature|legal signature|jams arbitration|sign(?:ing)? (?:the |this )?(?:nda|agreement|terms)|"
    r"assent to terms|review .{0,40}agreements? before)\b",
    re.I,
)
ID_RE = re.compile(
    r"\b(passkey|2fa|two-?factor|identity verification|id verification|w-?9|"
    r"full disk access|biometric|authenticator|one-?time (?:code|password)|otp\b|"
    r"revoke and rotate|rotate (?:the )?(?:leaked |exposed )?(?:api |openai )?(?:keys?|credential)|"
    r"only (?:his|your) device|inbox code|id and tax|form w-?9)\b",
    re.I,
)
SEND_RE = re.compile(
    r"\b(draft(?:s)? (?:ready|for review)|approve the .{0,40}reply|proposed reply|"
    r"send window|unsent (?:letter|draft|email|note)|reconnect notes?|"
    r"approve (?:asking|passing|sending)|review the .{0,80}draft|"
    r"founder application draft|email|dm\b|linkedin (?:draft|message|messaging)|"
    r"calendar invite|accept .{0,40}invite|confirm and ask him to send|"
    r"letter of circumstances|press(?:es)? send)\b",
    re.I,
)
FACT_RE = re.compile(
    r"\b(which company or job link did you mean|what (?:company|role|address|rate)|"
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

SYSTEM_ALERT_KINDS = {
    "STALL", "DEAD", "DEADLINE", "IDLE", "GEMINI-QUOTA", "FIFO-HEAD",
    "CHROME", "SPOTLIGHT", "REDDIT", "DISK", "GUARD-SELFTEST",
    "CAPACITY", "OVERNIGHT", "MORNING-PROOF",
    # COS audit Nov 20 2026: Google writes not landing, the dispatcher crash streak, and two
    # existing system alerts that the ask gate was silently swallowing (no flag was written).
    "GSYNC", "DISPATCH-CRASH", "DISCOVERY", "DOCS-STALE",
    # Fault tests Nov 20 2026: provider outage and launchd heartbeat alerts are system status.
    "CODEX-DOWN", "GEMINI-DOWN", "DISPATCHER-DOWN", "GUARDIAN-DOWN", "WATCHDOG-DOWN",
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
    "admin_noise": (
        "Handle this operational item without asking Rodney. Do not surface "
        "trivial security or admin noise to him."
    ),
    "generic": (
        "Take the sensible default and execute it. Report the result with a "
        "shareable https link. Do not ask Rodney."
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
    return any(name in n for name in ACTIVE_INTERVIEW)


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
        return "Use Example Owner Jr (first Rodney, last Example, suffix Jr). Do not ask Rodney."
    if re.search(r"\bzip(?: code)?\b", text) and not has_shareable_link(text):
        return "ZIP code is 90038, from application_answers.md. Do not ask Rodney."
    return None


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

    if SEND_RE.search(text):
        return Decision(
            action="ALLOW",
            reason="send_in_his_name",
            category="send_in_his_name",
            exact_ask=_one_line_ask(question, context),
        )

    if standing:
        return Decision(
            action="REJECT",
            reason="standing_answer",
            category="standing_answer",
            default=standing,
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
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def _write_rows(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        writer = csv.DictWriter(fh, fieldnames=TSV_FIELDS, delimiter="\t", lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") or "" for k in TSV_FIELDS})


def append_ask(
    question: str,
    context: str = "",
    task: str = "",
    agent: str = "",
    queue: Path | None = None,
    stage: bool = True,
    now=None,
) -> dict:
    """Append an allowed ask, or rewrite a rejected one into a ticket.

    This is the only supported writer for needs-rodney.tsv.
    """
    queue = Path(queue) if queue else QUEUE
    decision = classify(question, context, queue=queue)
    result = {
        "decision": decision.as_dict(),
        "wrote": False,
        "staged": None,
        "status": "",
    }
    if decision.allowed:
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
        result["exact_ask"] = decision.exact_ask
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


def stage_default_ticket(
    queue: Path,
    question: str,
    context: str,
    default: str,
    reason: str,
    task: str = "",
    now=None,
) -> dict | None:
    """Stage an approved headless ticket that executes the default. No sends, no purchases."""
    queue = Path(queue)
    nxt = queue / "next-queue"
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
        + _ticket_rules(tid)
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
        (folder / "LANE").write_text("headless\n", encoding="utf-8")
        (folder / "ESTIMATE_MIN").write_text("25\n", encoding="utf-8")
        (folder / "EFFORT").write_text("medium\n", encoding="utf-8")
        (folder / "MODEL").write_text("gpt-6.2-sol\n", encoding="utf-8")
        (folder / "VALUE").write_text("C\n", encoding="utf-8")
        (folder / "CHECKPOINT.md").write_text(f"{when} staged by needs_rodney_guard.py; default={reason}\n", encoding="utf-8")
        (folder / "VERIFY.sh").write_text(_verify_script(), encoding="utf-8")
        (folder / "VERIFY.sh").chmod(0o755)
    except OSError as error:
        return {"id": tid, "error": str(error)}
    return {"id": tid, "folder": str(folder), "reason": reason}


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


def _ticket_rules(tid: str) -> str:
    return (
        "## Rules\n"
        f"- Board row: {tid} on the Agent Task Board (Sheet {BOARD_ID}, tab Tasks). "
        "Use only this ID. Stage Board updates in pending-board-update.tsv.\n"
        "- Read ~/agent-queue/TASK_RULES.md and the Needs Rodney gate section. "
        "Before any ask to Rodney, run python3 ~/agent-queue/tools/needs_rodney_guard.py classify.\n"
        "- Lane: headless. No everyday Chrome.\n"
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
        "echo \"PASS $(head -1 RESULT.md | cut -d' ' -f2 | tr A-Z a-z)-reported (not completion)\"; exit 0; fi\n"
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
        if stage and not dry_run and decision.reason not in {"no_go", "marketing_consent", "fiverr_dropped", "standing_answer"}:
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


def gate_alert(kind: str, reason: str, queue: Path | None = None) -> Decision:
    """Classify an ALERT body. System kinds always pass. Ask-like reasons are gated."""
    kind = (kind or "").strip().upper().replace("_", "-")
    if kind in SYSTEM_ALERT_KINDS and not ASK_RE.search(reason or ""):
        return Decision(action="ALLOW", reason="system_alert", category="alert", exact_ask="")
    if not ASK_RE.search(reason or "") and kind in SYSTEM_ALERT_KINDS:
        return Decision(action="ALLOW", reason="system_alert", category="alert")
    # An alert that asks Rodney to decide is classified as an ask.
    return classify(reason or "", context=f"ALERT {kind}", queue=queue)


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
    with path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh, delimiter="\t"))
        fields = list(rows[0].keys()) if rows else [
            "task_id", "sheet", "tab", "row_or_key", "field", "value", "recorded_at_et"
        ]
    changed = []
    out = []
    for row in rows:
        decision = gate_board_update(row.get("tab") or "", row.get("field") or "", row.get("value") or "", queue=queue)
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
    # COS audit Nov 20 2026: the Board "Needs Rodney" tab was only refreshed when a Grok
    # monitor pass copied this TSV. Queue the changed rows for the signed-in Codex Google path.
    if Path(queue).resolve() == Path(QUEUE).resolve():
        try:
            import google_outbox
            values = [list(TAB_FIELDS)] + [[str(row.get(k, "") or "") for k in TAB_FIELDS] for row in rows]
            google_outbox.enqueue_sheet_delta(queue, "needs-rodney-tab", BOARD_ID,
                                              "Needs Rodney", values, chunk=60, source="needs_rodney_guard")
        except Exception:
            pass
    return path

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
        result = append_ask(
            args.question, args.context, task=args.task, agent=args.agent,
            queue=queue, stage=not args.no_stage,
        )
        print(json.dumps(result, indent=2, default=str))
        return 0 if result["decision"]["action"] == "ALLOW" else 2
    if args.cmd == "sweep":
        result = sweep_tsv(queue, stage=not args.no_stage, dry_run=args.dry_run)
        print(json.dumps(result, indent=2, default=str))
        return 0
    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
