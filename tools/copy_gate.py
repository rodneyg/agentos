#!/usr/bin/env python3
"""Pre-send outreach copy gate and target scoring (Rodney t1392u item 6, Nov 25 2026).

Learned from the real outcomes in state/outreach-outcomes-20261125.tsv (700 sends, 1 positive human
reply): 429 cold sends went to generic or support inboxes, 413 cold subjects were not "Topic - Name",
67 drafts had broken personalization (company used as product name, "team team", duplicated subject
words), 29 bounced or invalid addresses, cold follow-ups said only "checking back".

One function the central policy module calls before any outreach send:

    evaluate(item) -> {"passed", "score", "mode", "hard_fails", "reasons", "components"}

item keys: to, subject, body, mode (cold | followup | reply; inferred when absent), company,
company_domain, recipient {name, title, title_source_url}, offer {summary, price_usd, deliverable},
facts [{text, url, verified_text?}]. Missing metadata is a failure for cold first touches, never a pass.

Replies inside an existing thread (warm, recruiter, investor) only get the hard dash and exclusion
checks so legitimate in-thread replies are not slowed down. Approval rules are untouched: this gate
can only hold, never approve.

    target_score(target) -> {"score", "tier", "components"}  rank who to contact first.

ai_spam (Rodney t1415u, Person-33 anecdote): hard fail for "your post on X caught my eye" style openers, I came
across / I was impressed by / I hope this finds you well, recaps of the recipient's own content in the first two
sentences, generic flattery, "pick your brain", stacked buzzwords, and a job-seeking ask to an individual engineer or IC
at a company Rodney applied to. An em dash (U+2014) is a hard fail. Template shape and weak openers lower the score. Every mode, replies too.

CLI: copy_gate.py spam --subject S --body-file F   (ai_spam only; exit 16 on a hard fail)
     copy_gate.py check --to A --subject S --body-file F [--meta M.json] [--mode cold]
     copy_gate.py audit [--queue Q]   score every staged send-queue item (read only)
Exit 0 pass, 16 held.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

TOOLS = Path(__file__).resolve().parent
for _p in (TOOLS, Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue")) / "tools"):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))

EXIT_HELD = 16
PASS_SCORE = 70

DASH_RE = re.compile(r"[\u2012\u2013\u2014\u2015\u2212]|\s--\s")
SUBJECT_RE = re.compile(r"^(?P<topic>[^\u2013\u2014]{3,60}?) - (?P<name>[A-Z0-9][\w.'& ]{0,39})$")
EMAIL_RE = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)", re.I)
PRICE_RE = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?\s?(?:k|K)?")
WORD_RE = re.compile(r"\S+")

GENERIC_LOCAL = {
    "accessibility", "a11y", "ada", "compliance", "legal", "engineering", "dev", "tech", "web", "founders", "press",
    "partnerships", "partners", "partner", "info", "hello", "hi", "support", "help", "helpdesk", "contact", "contactus",
    "contact.us", "customercare", "customerservice", "customer.service", "customersupport", "cs", "orders", "sales",
    "shop", "care", "service", "team", "marketing", "affiliates", "affiliate", "influencers", "creator", "creators",
    "social", "media", "pr", "admin", "office", "jobs", "careers", "talent", "hr", "recruiting", "noreply", "no-reply",
    "sponsors", "sponsorship", "ads", "advertising", "business", "biz", "general", "enquiries", "inquiries",
}
CX_LOCAL = {"support", "help", "helpdesk", "orders", "customerservice", "customercare", "cs", "care", "service",
            "customer.service", "customersupport"}

# Title tiers: 3 owns the budget, 2 runs the function, 1 influences, 0 unknown.
TITLE_TIERS = (
    (3, re.compile(r"(?i)\b(founder|co-?founder|ceo|cto|coo|cpo|cro|cmo|chief|owner|president|managing (director|partner)|general partner|gp|principal owner)\b")),
    (2, re.compile(r"(?i)\b(vp|vice president|head of|director|svp|evp|partner)\b")),
    (1, re.compile(r"(?i)\b(manager|lead|principal|staff|senior|architect|producer|editor|host)\b")),
)

FILLER = [
    r"hope (this|you|all|your)\b[^.]{0,30}\b(well|good|great)",
    r"i came across your",
    r"just (wanted to|reaching out|checking in|following up|circling back)",
    r"checking (back|in)\b",
    r"following up on my (last|previous)",
    r"touch(ing)? base",
    r"circle back",
    r"pick your brain",
    r"to whom it may concern",
    r"dear (sir|madam|team)",
    r"at your earliest convenience",
    r"(would|i'?d) love to (connect|chat|hop on)",
    r"let me know if (you'?re|you are) interested",
    r"synerg",
    r"\bleverag(e|ing)\b",
    r"win-?win",
    r"quick question",
    r"i noticed your (company|website|team)",
    r"your (company|organization) (is|seems)",
    r"\bteam team\b",
    r"\{\{|\}\}|\[(name|company|first name)\]",
]
FILLER_RE = [re.compile(p, re.I) for p in FILLER]

LIMITS = {
    "cold": {"min_words": 40, "max_words": 150, "max_subject": 70},
    "followup": {"min_words": 25, "max_words": 100, "max_subject": 70},
    "reply": {"min_words": 1, "max_words": 400, "max_subject": 200},
}
GENERIC_SOURCE_HOSTS = ("linkedin.com", "github.com", "crunchbase.com", "techcrunch.com", "x.com", "twitter.com",
                        "ycombinator.com", "news.ycombinator.com", "producthunt.com", "wellfound.com",
                        "businesswire.com", "prnewswire.com", "globenewswire.com", "medium.com", "substack.com",
                        "youtube.com", "podcasts.apple.com", "spotify.com", "bloomberg.com", "reuters.com",
                        "axios.com", "forbes.com", "theinformation.com", "sec.gov")


def _words(text: str) -> int:
    return len(WORD_RE.findall(text or ""))


def _host(url: str) -> str:
    try:
        h = (urlparse(url or "").hostname or "").lower()
    except ValueError:
        return ""
    return h[4:] if h.startswith("www.") else h


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def recipient_domain(to: str) -> str:
    m = EMAIL_RE.search(to or "")
    return m.group(1).lower() if m else ""


def local_part(to: str) -> str:
    m = re.search(r"([\w.+-]+)@", to or "")
    return (m.group(1).lower() if m else "").split("+", 1)[0]


def inbox_type(to: str) -> str:
    lp = local_part(to)
    if lp in CX_LOCAL:
        return "cx_queue"
    if lp in GENERIC_LOCAL:
        return "generic_role"
    return "named"


def title_tier(title: str) -> int:
    for tier, rx in TITLE_TIERS:
        if rx.search(title or ""):
            return tier
    return 0


def rfp_sole_contact(recipient: dict | None) -> bool:
    """True when this person is the only allowed contact on a published RFP.

    Public solicitations often forbid contacting anyone except the named procurement
    contact, so that person is the decision-maker for outreach even if their title is
    not CEO or VP. Requires a source URL on the recipient.
    """
    rec = recipient or {}
    if not rec.get("rfp_sole_contact") and not rec.get("sole_rfp_contact"):
        return False
    tsrc = str(rec.get("title_source_url") or "").strip()
    return tsrc.lower().startswith(("http://", "https://"))


def infer_mode(subject: str, task: str = "", reply: bool = False, thread_id: str = "") -> str:
    if reply or thread_id or re.match(r"(?i)^\s*(re|fwd?):", subject or ""):
        return "reply"
    if re.search(r"(?i)follow[ -]?up", subject or "") or (task or "").startswith("cold-followup"):
        return "followup"
    return "cold"


def _fact_matches(fact: dict, company: str, domain: str, recipient_name: str, body: str) -> tuple[bool, str]:
    url = str(fact.get("url") or "").strip()
    text = str(fact.get("text") or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return False, f"fact has no source URL: {text[:50]!r}"
    if not text:
        return False, f"fact at {url} has no text"
    host = _host(url)
    path = url.lower()
    comp = _norm(company)
    dom_root = (domain.split(".")[-2] if domain.count(".") >= 1 else domain)
    first = _norm((recipient_name or "").split(" ")[0]) if recipient_name else ""
    last = _norm((recipient_name or "").split(" ")[-1]) if recipient_name else ""
    entity_hit = bool(
        (domain and (host == domain or host.endswith("." + domain)))
        or (dom_root and len(dom_root) > 2 and dom_root in _norm(path))
        or (comp and len(comp) > 2 and comp in _norm(path))
        or (last and len(last) > 2 and last in _norm(path))
    )
    if not entity_hit and host.endswith(GENERIC_SOURCE_HOSTS):
        quote = str(fact.get("verified_text") or "")
        entity_hit = bool(quote and ((comp and comp in _norm(quote)) or (last and last in _norm(quote))))
    if not entity_hit:
        return False, f"source URL {url} does not match {company or domain}"
    vt = str(fact.get("verified_text") or "")
    if vt:
        key = _norm(text)[:40]
        if key and key not in _norm(vt):
            return False, f"fact {text[:40]!r} not found on its source page"
    # The fact must actually be used in the email, otherwise the email is still generic.
    tokens = [t for t in re.findall(r"[a-z0-9]{4,}", text.lower()) if t not in {"that", "with", "their", "this", "from", "have", "your"}]
    used = sum(1 for t in tokens if t in (body or "").lower())
    if tokens and used < max(1, math.ceil(len(tokens) * 0.4)):
        return False, f"fact {text[:40]!r} is sourced but not used in the email"
    return True, ""


VOICE_RULE = ("Outreach voice (Rodney, t1415u, from the Person-33 anecdote): open with the concrete reason for writing, in Rodney's plain voice, short and specific, no compliments. Never open with 'your post on X caught my eye', 'I came across your', 'I was impressed by' or 'I hope this finds you well', never summarize the recipient's own content back to them, and never send a job ask to an individual engineer at a company Rodney applied to (recruiters and hiring managers for a stated open role only). Check each draft with python3 ~/agent-queue/tools/copy_gate.py spam --body-file FILE.")

# --------------------------------------------------------------------------- ai_spam (Rodney t1415u)
# Person-33 (Cloudflare) gets several emails a day from job applicants that are plainly written by AI
# agents, most opening with "Your post on [summary of my blog post] caught my eye", the same phrase that
# fills recruiter spam. Rodney: never be like this. Copy opens with the concrete reason for writing, in
# plain words, with no compliments and no recap of the recipient's own content.
_CONTENT = (r"post|posts|article|articles|talk|talks|tweet|tweets|thread|blog|blogs|blog post|essay|video|videos|"
            r"podcast|episode|newsletter|piece|write-?up|interview|keynote|presentation|readme|announcement|"
            r"listing|posting|careers page|job (?:post|posting|listing|description)|"
            r"(?:linkedin|x|twitter) (?:post|thread|update)")
_MID = r"(?:[\w'\u2019&.-]+\s+){0,6}?"
AI_SPAM_HARD = [
    ("content opener (your post on ... caught my eye)",
     re.compile(r"\byour\s+" + _MID + r"(?:" + _CONTENT + r")\s+(?:on|about|regarding|covering|titled|called)\b", re.I)),
    ("stock praise (caught my eye, resonated, stood out)",
     re.compile(r"\b(?:caught|catches|catching|grabbed|got)\s+(?:my|our)\s+(?:eye|attention)\b|\bresonat(?:ed|es|ing)\s+(?:with\s+)?(?:me|us)\b|"
                r"\bstood out (?:to me|for me)\b|\bstruck (?:me|a chord)\b|\bpiqued my (?:interest|curiosity)\b|"
                r"\b(?:really\s+)?spoke to me\b|\bresonates\b", re.I)),
    ("stock opener (I came across / stumbled upon your)",
     re.compile(r"\bi\s+(?:just\s+|recently\s+)?(?:came across|stumbled (?:up)?on|ran across|happened (?:up)?on|discovered)\s+(?:your|you)\b", re.I)),
    ("stock opener (I read, watched or saw your <content>)",
     re.compile(r"\bi\s+(?:just\s+|recently\s+)?(?:read|watched|listened to|saw|enjoyed|loved|devoured)\s+your\s+" + _MID + r"(?:" + _CONTENT + r")\b", re.I)),
    ("stock opener (I was impressed by your)",
     re.compile(r"\bi(?:'m|\u2019m|\s+(?:was|am|have been|'ve been))\s+(?:really\s+|truly\s+|so\s+|very\s+)?(?:impressed|inspired|blown away|struck)\s+(?:by|with)\b", re.I)),
    ("stock opener (I hope this finds you well)",
     re.compile(r"\bhope\s+(?:this|that\s+this)\s+(?:email|message|note|finds|reaches)\b[^.]{0,30}\b(?:well|good|great)\b|"
                r"\bhope\s+you(?:'re|\s+are|\s+have)\s+(?:doing\s+|having\s+)?(?:well|good|great|a\s+(?:great|good|wonderful|lovely))\b", re.I)),
    ("generic flattery",
     re.compile(r"\b(?:big|huge|longtime|long-time|biggest)\s+fan\b|\bi\s+(?:really\s+|truly\s+)?(?:admire|love what you|love the work|love your work|love how you)\b|"
                r"\blove what you(?:'re|\s+are)\s+(?:building|doing)\b|\b(?:amazing|incredible|inspiring|impressive|fantastic|phenomenal|stellar|awesome|brilliant)\s+"
                r"(?:work|content|product|team|company|mission|writing|talk|post|article|journey|career|background)\b|"
                r"\b(?:great|amazing|fantastic|incredible|awesome)\s+work\s+(?:on|at|with)\b|\bkeep up the (?:great|good|amazing) work\b|"
                r"\bthought leader\b|\bwhat you(?:'ve|\s+have)\s+built\s+is\s+(?:amazing|incredible|impressive|inspiring)\b|\bgreat (?:post|article|talk)\b", re.I)),
    ("pick your brain",
     re.compile(r"\bpick\s+your\s+brain\b|\bpicking\s+your\s+brain\b", re.I)),
]
# Summaries of the recipient's own content inside the first two sentences (after the greeting).
RECAP_RE = [
    re.compile(r"^(?:your|the)\s+" + _MID + r"(?:" + _CONTENT + r")\b[^.?!]{0,120}?\b(?:says?|said|notes?|noted|calls?\s+out|mentions?|mentioned|highlights?|"
               r"explains?|explained|describes?|described|argues?|argued|discusses?|discussed|covers?|lists?|marks?|shows?|points?\s+out|outlines?|"
               r"talks?\s+about|is\s+about|raises?|makes?\s+the\s+case|walks?\s+through)\b", re.I),
    re.compile(r"\byou\s+(?:wrote|said|mentioned|argued|noted|shared|posted|described|explained|talked about|spoke about)\s+(?:that|about|on|how)\b", re.I),
    re.compile(r"\bas\s+you\s+(?:wrote|said|mentioned|noted|put it|described)\b", re.I),
    re.compile(r"\bin\s+your\s+" + _MID + r"(?:" + _CONTENT + r")\s*,?\s+you\b", re.I),
]
BUZZ_RE = [re.compile(p, re.I) for p in (
    r"\bcutting[- ]edge\b", r"\binnovative\b", r"\bpassionate\b", r"\bgame[- ]chang(?:er|ing)\b", r"\bdisruptive\b|\bdisrupt(?:ing)?\b",
    r"\brevolutionar(?:y|ize|izing)\b", r"\bseamless(?:ly)?\b", r"\brobust\b", r"\bscalable\b", r"\bworld[- ]class\b",
    r"\bbest[- ]in[- ]class\b", r"\bholistic\b", r"\bnext[- ]gen(?:eration)?\b", r"\bstate[- ]of[- ]the[- ]art\b",
    r"\btransformative\b|\btransform(?:ing)?\s+the\b", r"\bempower(?:s|ing)?\b", r"\bunlock(?:s|ing)?\b", r"\bsupercharg(?:e|ing)\b",
    r"\bstreamlin(?:e|ing)\b", r"\b10x\b", r"\bresults[- ]driven\b", r"\bsynerg\w*", r"\bleverag(?:e|ing)\b", r"\bdeep dive\b",
    r"\btake (?:it|your \w+) to the next level\b", r"\bat scale\b", r"\bgo-to-market\b", r"\bgrowth hack\w*", r"\bthought leader\w*",
    r"\bmission[- ]driven\b", r"\bfast[- ]paced\b", r"\bproven track record\b", r"\bpassion for\b", r"\bexcited to\b|\bthrilled to\b",
)]
TEMPLATE_REACH_RE = re.compile(r"\b(?:i(?:'m|\s+am|\s+wanted to|\s+was hoping to)?\s+(?:reach(?:ing)?\s+out)|reaching out)\b", re.I)
JOB_ASK_RE = [re.compile(p, re.I) for p in (
    r"\b(?:looking for|seeking|searching for|open to|exploring|interested in)\s+(?:a\s+|an\s+|new\s+|my next\s+|any\s+)?(?:[\w-]+\s+){0,3}(?:role|roles|position|positions|job|jobs|jobs)\b",
    r"\bi(?:'ve|\s+have|\s+recently)?\s+applied\b", r"\bmy\s+(?:resume|r\u00e9sum\u00e9|cv|application)\b",
    r"\b(?:consider|refer|vouch for|recommend)\s+me\b", r"\b(?:referral|referred|put in a good word|pass (?:my|this) (?:resume|along))\b",
    r"\bare you hiring\b", r"\b(?:open|hiring)\s+(?:roles?|positions?)\b", r"\bjoin\s+(?:your|the)\s+team\b",
    r"\bfull[- ]time\s+(?:role|position|job)\b", r"\bhire me\b", r"\bwould love to work (?:at|for|with)\b",
)]
RECRUITER_TITLE_RE = re.compile(r"(?i)\b(recruit\w*|talent|sourcer|people (?:ops|operations|partner|team)|human resources|hr|hiring manager|head of (?:people|talent|recruiting))\b")
MANAGER_TITLE_RE = re.compile(r"(?i)\b(manager|director|head|vp|vice president|chief|cto|ceo|coo|founder|co-?founder|owner|president)\b")


def _body_paragraphs(body: str) -> list[str]:
    """Body paragraphs without the greeting, sign-off, opt-out line, links or footer."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", (body or "").strip()) if p.strip()]
    out = []
    for i, p in enumerate(paras):
        first = p.split("\n", 1)[0].strip()
        if i == 0 and re.match(r"(?i)^(hi|hello|hey|dear)\b[^.?!]{0,60}[,:]?$", first) and len(p.split()) <= 8:
            continue
        if re.match(r"(?i)^(best|thanks|thank you|regards|cheers|sincerely|rodney|-- ?rodney)\b[\w ,.]{0,30}$", first) and len(p.split()) <= 8:
            continue
        if re.match(r'(?i)^reply\b.{0,60}(no thanks|stop|unsubscribe)', first) or first.startswith(("http://", "https://", "[BUSINESS_FOOTER]")):
            continue
        out.append(p)
    return out


def _first_sentences(body: str, n: int = 2) -> str:
    paras = _body_paragraphs(body)
    text = " ".join(paras[:2]) if paras else ""
    text = re.sub(r"\s+", " ", text)
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z\"'])", text)
    return " ".join(parts[:n])


def _applied_company_keys() -> tuple[bool, set]:
    """(lookup ok, every company key Rodney has applied to). Cached by file mtime; AQ_JOBS_CSV overrides the path."""
    try:
        import apply_guard as ag
        env = os.environ.get("AQ_JOBS_CSV") or ""
        path = Path(env) if env else ag.jobs_export()
        st = path.stat()
        key = (str(path), st.st_mtime_ns)
        if _APPLIED_CACHE.get("key") != key:
            keys: set = set()
            for ks, _n, _amb in ag.application_rows(path):
                keys |= set(ks)
            _APPLIED_CACHE.update(key=key, keys=keys)
        return True, set(_APPLIED_CACHE["keys"])
    except Exception:  # noqa: BLE001
        return False, set()


_APPLIED_CACHE: dict = {}


def applied_to(company: str, domain: str = "") -> bool | None:
    """True when Rodney applied at this company, False when not, None when the jobs export cannot be read."""
    ok, keys = _applied_company_keys()
    if not ok:
        return None
    try:
        import apply_guard as ag
        cands = set(ag.company_keys(company or ""))
        dom_root = (domain.split(".")[-2] if domain.count(".") >= 1 else domain)
        if dom_root and len(dom_root) > 2:
            cands |= set(ag.company_keys(dom_root))
    except Exception:  # noqa: BLE001
        return None
    return bool(cands & keys)


def job_ask_recipient_ok(item: dict) -> bool:
    """A job-seeking ask is allowed only to a recruiter, or a hiring manager, for a stated open role."""
    rec = item.get("recipient") or {}
    title = str(rec.get("title") or "")
    role_url = str(item.get("open_role_url") or rec.get("open_role_url") or (item.get("open_role") or {}).get("url") or "")
    role_stated = role_url.lower().startswith(("http://", "https://"))
    if RECRUITER_TITLE_RE.search(title):
        return True
    if role_stated and MANAGER_TITLE_RE.search(title):
        return True
    return False


def ai_spam_check(subject: str, body: str, item: dict | None = None, mode: str = "cold", job_ask: bool = True) -> dict:
    """Rodney t1415u. Returns {"hard": [...], "soft": [...], "penalty": int}. Hard fails block the send in every
    mode; soft findings only lower the score. Works on plain text, so generators and lints call it directly."""
    item = item or {}
    subject, body = subject or "", body or ""
    # t1422u: allow the official holiday line only when it is the next line after Hey/Hi
    # on a fresh first-contact email in the holiday window. Flag it anywhere else, and
    # keep flagging "I hope this finds you well".
    try:
        import holiday_greeting as _hg
        body = _hg.strip_for_ai_spam(
            body,
            subject=subject,
            task=str(item.get("task") or ""),
            mode=mode,
            reply=bool(item.get("reply") or item.get("is_reply")),
            thread_id=str(item.get("thread_id") or ""),
            when=item.get("when") or os.environ.get("AQ_CONTACT_AS_OF"),
        )
    except Exception:  # noqa: BLE001
        pass
    hard: list[str] = []
    soft: list[str] = []
    penalty = 0
    hay = subject + "\n" + body
    for label, rx in AI_SPAM_HARD:
        if rx.search(hay):
            hard.append(f"ai_spam: {label}")
    opener = _first_sentences(body, 2)
    if mode != "reply" and opener and any(rx.search(opener) for rx in RECAP_RE):
        hard.append("ai_spam: summarizes the recipient's own content in the first two sentences")
    buzz = sorted({rx.pattern for rx in BUZZ_RE if rx.search(body)})
    if len(buzz) >= 3:
        hard.append(f"ai_spam: stacked buzzwords ({len(buzz)})")
    elif buzz:
        soft.append(f"buzzword ({len(buzz)})")
        penalty += 4 * len(buzz)
    if mode != "reply":
        recipient = item.get("recipient") or {}
        if job_ask and any(rx.search(body) for rx in JOB_ASK_RE) and not job_ask_recipient_ok(item):
            company = str(item.get("company") or "")
            domain = str(item.get("company_domain") or recipient_domain(str(item.get("to") or "")))
            flag = item.get("applied_company")
            applied = bool(flag) if flag is not None else applied_to(company, domain)
            if applied is None or applied:
                why = "company where Rodney applied" if applied else "company with unreadable application history"
                hard.append(f"ai_spam: job-seeking ask to an individual who is not a recruiter or hiring manager for a stated open role ({why})")
            else:
                soft.append("job-seeking ask to an individual contact")
                penalty += 10
        # Template shape: exactly three body paragraphs of near equal length.
        paras = _body_paragraphs(body)
        if len(paras) == 3:
            wc = [max(len(p.split()), 1) for p in paras]
            if min(wc) >= 12 and max(wc) <= 1.6 * min(wc):
                soft.append("uniform three paragraph shape")
                penalty += 8
        if TEMPLATE_REACH_RE.search(opener or body[:200]):
            soft.append("'reaching out' opener")
            penalty += 6
        if body.count("!") > 1:
            soft.append("exclamation marks")
            penalty += 3
        # Opener that only restates the recipient's own product back to them.
        company = str(item.get("company") or "").strip()
        if company and opener:
            first = re.split(r"(?<=[.!?])\s+", opener)[0]
            if re.match(r"(?i)^" + re.escape(company) + r"(?:'s)?\s+(?:flags?|offers?|helps?|lets?|provides?|uses?|is|has|builds?|makes?|gives?|runs?|sells?|lists?)\b", first):
                soft.append("opener restates the recipient's own product")
                penalty += 10
    # Permanent Dec 3 2026: U+2014 (em dash) is a hard fail in every mode, including the spam CLI.
    # Other typographic dashes stay a soft penalty here; evaluate() still hard-fails the full DASH_RE set.
    if "\u2014" in hay:
        hard.append("ai_spam: em dash (U+2014)")
    elif DASH_RE.search(hay):
        soft.append("em or en dash")
        penalty += 5
    return {"hard": hard, "soft": soft, "penalty": min(penalty, 40)}


def evaluate(item: dict) -> dict:
    to = str(item.get("to") or "")
    subject = str(item.get("subject") or "")
    body = str(item.get("body") or "")
    mode = item.get("mode") or infer_mode(subject, item.get("task") or "", bool(item.get("reply")), item.get("thread_id") or "")
    lim = LIMITS.get(mode, LIMITS["cold"])
    recipient = item.get("recipient") or {}
    offer = item.get("offer") or {}
    facts = item.get("facts") or []
    company = str(item.get("company") or "")
    domain = str(item.get("company_domain") or recipient_domain(to))
    hard, reasons, comp = [], [], {}

    # Hard checks for every mode.
    if DASH_RE.search(subject) or DASH_RE.search(body):
        hard.append("em or en dash in copy")
    # t1422u: first-contact holiday greeting (config window and line). Replies must not repeat it.
    try:
        import holiday_greeting as _hg
        for why in _hg.evaluate_item(item):
            hard.append("holiday_greeting: " + why)
    except Exception as exc:  # noqa: BLE001
        hard.append(f"holiday greeting check unavailable: {type(exc).__name__}")
    # Rodney t1415u: AI-sounding outreach is a hard fail in every mode, so a reply or recruiter note cannot open
    # with "your post on X caught my eye" either. Soft findings (template shape, buzzwords) only lower the score.
    spam = ai_spam_check(subject, body, dict(item, to=to), mode)
    hard.extend(spam["hard"])
    try:
        import contact_send_guard as csg
        why = csg.blocked(to, subject=subject, name=str(recipient.get("name") or ""), company=company, body=body)
        if why:
            hard.append(why)
    except Exception as exc:  # noqa: BLE001
        hard.append(f"exclusion check unavailable: {type(exc).__name__}")
    if mode == "reply":
        passed = not hard
        return {"passed": passed, "score": 100 if passed else 0, "mode": mode, "hard_fails": hard,
                "reasons": hard, "components": {}}

    # Format: subject Topic - Name, lengths.
    fmt = 10
    m = SUBJECT_RE.match(subject.strip())
    if not m:
        fmt -= 5
        reasons.append("subject is not 'Topic - Name'")
    else:
        nm = _norm(m.group("name"))
        first = _norm(str(recipient.get("name") or "").split(" ")[0])
        droot = _norm(domain.split(".")[-2]) if domain.count(".") >= 1 else _norm(domain)
        if nm and nm not in {_norm(company), first, _norm(str(recipient.get("name") or "")), droot} and nm != _norm(local_part(to)):
            fmt -= 2
            reasons.append("subject name does not match the recipient or company")
        topic_words = re.findall(r"[a-z]+", m.group("topic").lower())
        if len(topic_words) != len(set(topic_words)):
            fmt -= 2
            reasons.append("subject repeats a word")
    if len(subject) > lim["max_subject"]:
        fmt -= 2
        reasons.append(f"subject over {lim['max_subject']} chars")
    n = _words(body)
    if n < lim["min_words"] or n > lim["max_words"]:
        fmt -= 3
        reasons.append(f"body is {n} words (want {lim['min_words']} to {lim['max_words']})")
    comp["format"] = max(fmt, 0)
    comp["ai_style"] = -spam["penalty"]
    reasons.extend(f"style: {s}" for s in spam["soft"])

    # Filler. Ignore the official holiday line only when it is correctly placed.
    filler_body = body
    try:
        import holiday_greeting as _hg
        filler_body = _hg.strip_for_ai_spam(
            body,
            subject=subject,
            task=str(item.get("task") or ""),
            mode=mode,
            reply=bool(item.get("reply") or item.get("is_reply")),
            thread_id=str(item.get("thread_id") or ""),
            when=item.get("when") or os.environ.get("AQ_CONTACT_AS_OF"),
        )
    except Exception:  # noqa: BLE001
        filler_body = body
    hits = [rx.pattern for rx in FILLER_RE if rx.search(filler_body) or rx.search(subject)]
    comp["no_filler"] = max(10 - 5 * len(hits), 0)
    if hits:
        reasons.append("generic filler: " + ", ".join(h[:30] for h in hits[:3]))

    # Decision maker.
    itype = inbox_type(to)
    name = str(recipient.get("name") or "").strip()
    title = str(recipient.get("title") or "").strip()
    tsrc = str(recipient.get("title_source_url") or "").strip()
    tier = title_tier(title)
    if rfp_sole_contact(recipient):
        tier = max(tier, 2)
    dm = 0
    if itype != "named":
        reasons.append(f"recipient is a {itype} inbox, not a named person")
        if mode == "cold":
            hard.append(f"cold first touch to {itype} inbox")
    if name:
        dm += 8
        first = name.split(" ")[0]
        if not re.search(r"(?im)^(hi|hello|hey)\s+" + re.escape(first) + r"\b", body):
            reasons.append(f"greeting does not use {first}")
            dm -= 3
    else:
        reasons.append("no named decision maker")
    dm += {3: 12, 2: 9, 1: 4, 0: 0}[tier]
    if tier < 2 and not rfp_sole_contact(recipient):
        reasons.append(f"title {title or 'missing'!r} is not a budget owner (tier {tier})")
    if tsrc.lower().startswith(("http://", "https://")):
        dm += 5
    else:
        reasons.append("title has no source URL")
    comp["decision_maker"] = max(dm, 0)

    # Offer.
    of = 0
    if offer.get("summary") or offer.get("deliverable"):
        of += 6
    price = offer.get("price_usd")
    if price or PRICE_RE.search(body):
        of += 6
    if re.search(r"(?i)\b(one|two|1|2)[ -]?(week|day)|\b\d+\s?(hours|days|weeks)\b|pull request|regression tests|audit|report|prototype|fixed (fee|price)", body):
        of += 4
    if "?" in body:
        of += 4
    else:
        reasons.append("no clear question or ask")
    if of < 12:
        reasons.append("offer is not specific (needs deliverable, price or timeframe, and an ask)")
    comp["offer"] = of

    # Personalization.
    good = 0
    for fact in facts[:3]:
        ok, why = _fact_matches(fact if isinstance(fact, dict) else {"text": str(fact)}, company, domain, name, body)
        if ok:
            good += 1
        else:
            reasons.append(why)
    comp["personalization"] = min(good, 2) * 15
    if good == 0:
        reasons.append("no sourced personalization fact used in the email")
        if mode == "cold":
            hard.append("cold first touch without a sourced personalization fact")
    if mode == "followup" and good == 0 and not (offer.get("summary") or PRICE_RE.search(body)):
        hard.append("follow-up adds no new fact or offer")

    score = sum(comp.values())  # max 10 + 10 + 25 + 20 + 30 = 95, rescaled to 100
    score = max(0, round(score * 100 / 95))
    passed = not hard and score >= PASS_SCORE
    return {"passed": passed, "score": score, "mode": mode, "hard_fails": hard, "reasons": reasons,
            "components": comp, "inbox_type": itype, "title_tier": tier}


def target_score(t: dict) -> dict:
    """Rank targets: named budget owners and high-margin offers first (0 to 100)."""
    to = str(t.get("to") or t.get("email") or "")
    tier = title_tier(str(t.get("title") or ""))
    if rfp_sole_contact(t) or rfp_sole_contact(t.get("recipient") if isinstance(t.get("recipient"), dict) else {}):
        if str(t.get("title_source_url") or (t.get("recipient") or {}).get("title_source_url") or "").lower().startswith(("http://", "https://")):
            tier = max(tier, 2)
    itype = inbox_type(to) if to else ("named" if t.get("name") else "generic_role")
    c = {}
    c["decision_maker"] = {3: 35, 2: 26, 1: 12, 0: 0}[tier] + (5 if t.get("title_source_url") else 0)
    v = float(t.get("offer_value_usd") or 0)
    c["margin"] = 30 if v >= 5000 else 24 if v >= 2500 else 16 if v >= 1000 else 8 if v > 0 else 0
    if t.get("recurring"):
        c["margin"] = min(c["margin"] + 5, 30)
    days = t.get("buyer_evidence_age_days")
    c["buyer_evidence"] = 0 if days in (None, "") else (15 if float(days) <= 14 else 8 if float(days) <= 45 else 2)
    c["fit"] = int(round(float(t.get("fit") or 0) * 3))
    pen = 0
    if itype == "cx_queue":
        pen += 40
    elif itype == "generic_role":
        pen += 25
    if t.get("prior_no_reply"):
        pen += 10
    if t.get("segment_zero_yield"):
        pen += 20
    c["penalty"] = -pen
    score = max(0, min(100, sum(c.values())))
    label = "A" if score >= 70 else "B" if score >= 50 else "C" if score >= 30 else "D"
    return {"score": score, "tier": label, "components": c}


def meta_path_for(queue: Path, task: str, to: str) -> Path:
    addr = (to or "").strip().lower().replace("@", "_at_")
    return Path(queue) / "send-queue-bodies" / f"{task}-{addr}.meta.json"


def load_meta(queue: Path, task: str, to: str) -> dict:
    env = os.environ.get("AQ_OUTREACH_META") or ""
    for p in ([Path(env)] if env else []) + [meta_path_for(queue, task, to)]:
        try:
            if p.is_file():
                return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return {}



# ---------------------------------------------------------------- Rodney-approved bodies
# Rodney Nov 30 2026 8:31 AM ET: "I shouldn't have to make this many decisions for an email." When Rodney approved
# the exact text (sha256 of the body as sent, same recipient set and subject, listed in state/approved-bodies.jsonl),
# the copy gate's style findings (stock openers, subject format, scoring and the like) are logged as warnings and do
# not hold the send. The exclusion check here still holds. Duplicate/already-sent, policy blackout, body checksum and
# CAN-SPAM live in policy.py, send_queue.py and send_body_guard.py and are not touched by this.
APPROVALS_REL = "state/approved-bodies.jsonl"
WARN_REL = "state/copy-gate-approved-warnings.jsonl"


def _addr_set(to: str) -> set:
    return {a.strip().lower() for a in re.split(r"[,;]", to or "") if a.strip()}


def _body_shas(body: str) -> set:
    import hashlib
    raw = body or ""
    variants = {raw, raw.replace("\r\n", "\n"), raw.rstrip("\n"), raw.rstrip("\n") + "\n"}
    return {hashlib.sha256(v.encode("utf-8")).hexdigest() for v in variants}


def approved_entry(queue, to: str, subject: str, body: str) -> dict | None:
    """The Rodney approval for this exact body, recipients and subject, or None."""
    path = Path(queue or os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue")) / APPROVALS_REL
    if not path.is_file() or not body:
        return None
    shas, addrs, subj = _body_shas(body), _addr_set(to), (subject or "").strip().casefold()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for raw in reversed(lines):
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if (str(e.get("sha256") or "").lower() in shas and _addr_set(str(e.get("to") or "")) == addrs
                and str(e.get("subject") or "").strip().casefold() == subj
                and "rodney" in str(e.get("approved_by") or "").lower() and str(e.get("quote") or "").strip()):
            return e
    return None


def approved_style_pass(queue, item: dict, res: dict) -> tuple[bool, str]:
    """(True, note) when a failed gate result should only warn because Rodney approved this exact body.
    (False, reason) when it must still hold: no approval, or the exclusion check blocks or is unavailable."""
    entry = approved_entry(queue, str(item.get("to") or ""), str(item.get("subject") or ""), str(item.get("body") or ""))
    if not entry:
        return False, "no Rodney approval for this exact body"
    try:
        import contact_send_guard as csg
        why = csg.blocked(str(item.get("to") or ""), subject=str(item.get("subject") or ""),
                          name=str((item.get("recipient") or {}).get("name") or ""),
                          company=str(item.get("company") or ""), body=str(item.get("body") or ""))
    except Exception as exc:  # noqa: BLE001 - fail closed
        return False, f"exclusion check unavailable: {type(exc).__name__}"
    if why:
        return False, str(why)
    findings = (res.get("hard_fails") or []) + [r for r in (res.get("reasons") or []) if r not in (res.get("hard_fails") or [])]
    note = (f"copy-gate-approved-warn {item.get('task') or '-'} to={item.get('to')} score={res.get('score')} "
            f"({res.get('mode')}): " + "; ".join(findings[:6]))[:400]
    try:
        import datetime as _dt
        from zoneinfo import ZoneInfo as _Z
        q = Path(queue or os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))
        if not os.environ.get("COPY_GATE_NO_LOG"):
            ts = _dt.datetime.now(_Z("America/Detroit")).strftime("%Y-%m-%d %H:%M:%S")
            (q / WARN_REL).parent.mkdir(parents=True, exist_ok=True)
            with (q / WARN_REL).open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"at_et": ts + " ET", "task": item.get("task"), "to": item.get("to"),
                                     "subject": item.get("subject"), "findings": findings[:10],
                                     "approval": {k: entry.get(k) for k in ("approved_at_et", "approved_by", "quote", "sha256")}}) + "\n")
            with (q / "events.log").open("a", encoding="utf-8") as fh:
                fh.write(f"{ts} ET copy_gate {note} (Rodney-approved body {str(entry.get('sha256'))[:12]}..., warning only)\n")
    except Exception:  # noqa: BLE001 - a log failure never turns an approved body into a hold
        pass
    return True, note


def preflight(queue: Path, to: str, subject: str, body: str | None, *, task: str = "", reply: bool = False,
              thread_id: str = "", company: str = "", name: str = "") -> bool:
    """send_queue check/reserve hook. Prints reasons and returns False when the draft must be held."""
    if body is None:
        return True
    meta = load_meta(queue, task, to)
    item = dict(meta)
    item.update({"to": to, "subject": subject, "body": body, "task": task, "reply": reply, "thread_id": thread_id})
    if company and not item.get("company"):
        item["company"] = company
    if name and not (item.get("recipient") or {}).get("name"):
        item.setdefault("recipient", {})["name"] = name
    res = evaluate(item)
    if res["passed"]:
        return True
    ok, note = approved_style_pass(queue, item, res)
    if ok:
        print(f"copy-gate warning only (Rodney-approved body): {note}", file=sys.stderr)
        return True
    print(f"copy-gate-held: score {res['score']} mode {res['mode']}; " + "; ".join((res["hard_fails"] + res["reasons"])[:6]),
          file=sys.stderr)
    return False


def meta_for_recipient(queue: Path, to: str) -> dict:
    """Newest send-queue-bodies/*-<addr>.meta.json for this recipient, when the caller has no task id."""
    addr = (to or "").strip().lower().replace("@", "_at_")
    if not addr:
        return {}
    try:
        cands = sorted((Path(queue) / "send-queue-bodies").glob(f"*-{addr}.meta.json"), key=lambda p: p.stat().st_mtime)
    except OSError:
        return {}
    for p in reversed(cands):
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return {}


def policy_quality(action: dict):
    """Hook for tools/policy.py _check_quality (kind email). Returns None when the copy passes, else
    ("hold", reason). Never approves anything; an unknown body is left to policy's own empty-body rule."""
    if action.get("body_unknown"):
        return None
    body = action.get("body")
    if body is None and action.get("body_file"):
        try:
            body = Path(action["body_file"]).read_text(encoding="utf-8", errors="replace")
        except OSError:
            body = ""
    queue = Path(action.get("queue") or os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))
    to = str(action.get("to") or "")
    task = str(action.get("task") or "")
    if not task and action.get("task_dir"):
        m = re.match(r"^((?:T|OS)-\d+)", Path(str(action["task_dir"])).name)
        task = m.group(1) if m else ""
    meta = action.get("meta") or (load_meta(queue, task, to) if task else {}) or meta_for_recipient(queue, to)
    item = dict(meta)
    item.update({"to": to, "subject": action.get("subject") or "", "body": body or "", "task": task,
                 "reply": bool(action.get("reply") or action.get("is_reply")), "thread_id": action.get("thread_id") or "",
                 "when": action.get("when") or action.get("send_at") or ""})
    if action.get("company") and not item.get("company"):
        item["company"] = action["company"]
    if action.get("name") and not (item.get("recipient") or {}).get("name"):
        item.setdefault("recipient", {})["name"] = action["name"]
    res = evaluate(item)
    if res["passed"]:
        return None
    ok, _note = approved_style_pass(queue, item, res)
    if ok:
        return None
    why = "; ".join((res["hard_fails"] + res["reasons"])[:4])
    return ("hold", f"copy gate score {res['score']} ({res['mode']}): {why}"[:240])


def audit(queue: Path) -> dict:
    """Score every unsent staged item in send-queue.tsv and send-queue-holds.tsv (read only)."""
    queue = Path(queue)
    rows = []
    for name in ("send-queue.tsv", "send-queue-holds.tsv"):
        p = queue / name
        if not p.is_file():
            continue
        with p.open(encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                if (r.get("status") or "").startswith(("queued", "held")):
                    rows.append(r)
    seen, out = set(), []
    for r in rows:
        key = ((r.get("task") or "").strip(), (r.get("to") or "").strip().lower())
        if key in seen:
            continue
        seen.add(key)
        bp = queue / "send-queue-bodies" / f"{key[0]}-{key[1].replace('@', '_at_')}.txt"
        body = bp.read_text(encoding="utf-8", errors="replace") if bp.is_file() else ""
        meta = load_meta(queue, key[0], key[1])
        item = dict(meta)
        item.update({"to": r.get("to") or "", "subject": r.get("subject") or "", "body": body, "task": key[0]})
        res = evaluate(item)
        if not body:
            res["passed"] = False
            res["hard_fails"].append("no body file")
        out.append({"task": key[0], "to": key[1], "subject": r.get("subject") or "", "status": r.get("status") or "",
                    "passed": res["passed"], "score": res["score"], "mode": res["mode"],
                    "ai_spam": [h for h in res["hard_fails"] if h.startswith("ai_spam:")],
                    "why": "; ".join((res["hard_fails"] + res["reasons"])[:5])})
    return {"total": len(out), "passed": sum(1 for o in out if o["passed"]), "held": sum(1 for o in out if not o["passed"]),
            "items": out}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--queue", default=os.environ.get("AQ_ROOT") or str(Path.home() / "agent-queue"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--to", required=True)
    c.add_argument("--subject", required=True)
    c.add_argument("--body-file", required=True)
    c.add_argument("--meta", default="")
    c.add_argument("--mode", default="")
    c.add_argument("--task", default="")
    s = sub.add_parser("spam", help="ai_spam check only (generators and handoff templates); exit 16 on a hard fail")
    s.add_argument("--subject", default="")
    s.add_argument("--body-file", required=True)
    s.add_argument("--meta", default="")
    s.add_argument("--mode", default="cold")
    t = sub.add_parser("target")
    t.add_argument("--json", required=True, help="target as JSON")
    a = sub.add_parser("audit")
    a.add_argument("--out", default="")
    args = ap.parse_args(argv)
    if args.cmd == "check":
        item = json.loads(Path(args.meta).read_text()) if args.meta else load_meta(Path(args.queue), args.task, args.to)
        item.update({"to": args.to, "subject": args.subject, "body": Path(args.body_file).read_text(encoding="utf-8"),
                     "task": args.task})
        if args.mode:
            item["mode"] = args.mode
        res = evaluate(item)
        print(json.dumps(res, indent=1))
        return 0 if res["passed"] else EXIT_HELD
    if args.cmd == "spam":
        meta = json.loads(Path(args.meta).read_text()) if args.meta else {}
        res = ai_spam_check(args.subject, Path(args.body_file).read_text(encoding="utf-8"), meta, args.mode)
        print(json.dumps(res, indent=1))
        return EXIT_HELD if res["hard"] else 0
    if args.cmd == "target":
        print(json.dumps(target_score(json.loads(args.json)), indent=1))
        return 0
    res = audit(Path(args.queue))
    if args.out:
        Path(args.out).write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(f"staged {res['total']} passed {res['passed']} held {res['held']}")
    for o in res["items"]:
        print(f"{'PASS' if o['passed'] else 'HOLD'}\t{o['score']}\t{o['mode']}\t{o['to']}\t{o['why'][:160]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
