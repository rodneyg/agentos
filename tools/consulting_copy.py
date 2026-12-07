#!/usr/bin/env python3
"""First-touch consulting outreach copy (Rodney t1290 follow-up, Nov 25 2026).

The observation must be a natural sentence in Rodney's plain voice. Never paste a
raw feature fragment after "noticed this:", never use the company name as the
product ("building a <Company>"), never duplicate "team team" or "X - X" subjects,
and never emit broken verb fragments ("that can reminders"). Bodies may have at
most one colon, no dash characters, and at most 90 words. The CAN-SPAM opt-out
line stays. This module does not send mail.
"""
from __future__ import annotations

import re

OPT_OUT = 'Reply "no thanks" and I won\'t follow up.'
DASH_RE = re.compile(r"[-–—−‐‑‒―]")
NOTICED_RE = re.compile(r"noticed this:\s*([a-z])")
WORD_RE = re.compile(r"\S+")

# Words that already start a noun phrase, so we should not add "a"/"an".
HAS_ARTICLE = re.compile(r"(?i)^(a|an|the|your|their|its)\s")

_CAN_VERBS = {
    "add", "alert", "approve", "book", "bring", "browse", "build", "call",
    "capture", "check", "collect", "compare", "connect", "count", "create",
    "draft", "edit", "export", "fetch", "fill", "filter", "find", "flag",
    "get", "grab", "grade", "help", "import", "keep", "let", "link", "list",
    "lock", "log", "look", "make", "manage", "match", "message", "monitor",
    "notify", "open", "order", "parse", "pay", "pick", "pin", "plan", "play",
    "post", "preview", "print", "publish", "pull", "push", "rate", "read",
    "record", "remind", "reorder", "replay", "reserve", "review", "route",
    "run", "save", "scan", "schedule", "search", "see", "send", "set", "share",
    "show", "snap", "start", "stop", "sync", "tag", "take", "test", "text",
    "tick", "track", "turn", "unlock", "upload", "verify", "view", "vote",
    "watch", "write",
}

_BROKEN_ARTICLE_VERBS = {
    "ask", "bring", "check", "count", "create", "find", "get", "give", "grab",
    "keep", "let", "log", "look", "make", "open", "save", "see", "send",
    "show", "snap", "take", "tell", "tick", "track", "turn", "write",
}

_SINGULAR_S = {
    "access", "address", "alias", "analysis", "app", "atlas", "basis", "bus",
    "business", "canvas", "class", "compass", "diagnosis", "fitness", "focus",
    "gas", "gps", "ios", "lens", "less", "macos", "news", "oasis", "ops",
    "pass", "plus", "pos", "process", "progress", "rss", "series", "sms",
    "status", "texas", "this", "wellness", "yes",
}

_GENERIC_PRODUCT_NOUNS = {
    "app", "phone app", "mobile app", "native app", "product", "platform",
    "way", "there", "team", "host app", "host phone app",
}

_VERB_START = re.compile(
    r"(?i)^(" + "|".join(sorted(_CAN_VERBS)) + r")\b"
)

_META_ANGLE_RE = re.compile(
    r"(?i)^(ask|check|see|pitch|offer|verify|find\s+out)\s+(if|whether|the\s+founder|they)\b"
)

_CONSONANT_VOWEL_START = re.compile(
    r"(?i)^(one|once|uni|use|user|util|euro|u\.?s\.?b?)\b"
)


def _norm_name(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _nospace(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def _product_is_company(product: str, company: str) -> bool:
    p = _norm_name(product)
    if not p:
        return True
    if not company:
        return False
    c_full = _norm_name(company)
    c_short = _norm_name(short_name(company))
    for c in (c_full, c_short):
        if not c:
            continue
        if p == c or c in p.split() or (len(_nospace(c)) >= 3 and _nospace(c) in _nospace(p)):
            return True
    return False


def _has_plural_noun_head(phrase: str) -> bool:
    head = re.split(
        r"(?i)\b(?:to|for|of|with|in|on|at|from|that|when|while)\b|[,;:]",
        phrase or "",
        maxsplit=1,
    )[0]
    for w in re.findall(r"[a-zA-Z']+", head):
        wl = w.lower()
        if "'" in wl or wl in _SINGULAR_S:
            continue
        if len(wl) > 3 and wl.endswith("s") and not wl.endswith(("ss", "us", "is", "as", "os")):
            return True
    return False


def word_count(text: str) -> int:
    return len(WORD_RE.findall(text or ""))


def _extract_greeting_company(body: str) -> str:
    first = (body or "").lstrip().splitlines()[0].strip() if (body or "").strip() else ""
    m = re.match(r"(?i)^hi\s+(.+?)(?:\s+team)?,\s*$", first)
    return m.group(1).strip() if m else ""


def lint_bad_outreach_copy(subject: str, body: str, company: str = "") -> list[str]:
    """Pre-send lint blocking bad company-as-product openers, 'X - X' subjects, 'team team', and broken grammar."""
    subj = subject or ""
    text = body or ""
    errs: list[str] = []

    if " - " in subj:
        left, right = [p.strip() for p in subj.split(" - ", 1)]
        if left and right and (_norm_name(left) == _norm_name(right) or left.casefold() == right.casefold()):
            errs.append("duplicate subject 'X - X'")

    if re.search(r"(?i)\bteam\s+team\b", f"{subj}\n{text}"):
        errs.append("'team team' duplication")

    cands = []
    for raw_c in (company, short_name(company) if company else "", _extract_greeting_company(text)):
        nc = _norm_name(raw_c)
        if nc and nc not in _GENERIC_PRODUCT_NOUNS and len(_nospace(nc)) >= 2:
            cands.append((nc, _nospace(nc)))

    for m in re.finditer(r"(?i)\bbuilding\s+(?:(a|an|the)\s+)?(.+?)(?=[.;!?](?:\s|$)|[\n]|$)", text):
        art = (m.group(1) or "").lower()
        tail = m.group(2).strip()
        head = re.split(r"(?i)\b(?:that\s+can|that|with|for|to|in|on|at|from|while|when)\b", tail, maxsplit=1)[0].strip()
        head_that = re.split(r"(?i)\bthat\s+can\b", tail, maxsplit=1)[0].strip()
        nh = _norm_name(head)
        nsh = _nospace(head)
        nht = _norm_name(head_that)
        nsht = _nospace(head_that)
        is_comp = False
        for nc, nsc in cands:
            if (
                nh == nc or nht == nc
                or (len(nsc) >= 3 and (nsh == nsc or nsht == nsc))
                or ((nh.startswith(nc + " ") or nht.startswith(nc + " ")) and "(" in tail)
            ):
                errs.append(f"company name used as product ('building {art + ' ' if art else ''}{head_that if nht == nc else head}')")
                is_comp = True
                break
        if art in {"a", "an"} and not is_comp:
            words = re.findall(r"[a-zA-Z']+", tail)
            w1 = words[0].lower() if words else ""
            w2 = words[1].lower() if len(words) > 1 else ""
            if art == "an" and _CONSONANT_VOWEL_START.match(w1):
                errs.append(f"article mismatch 'an {w1}'")
            if w1 in _BROKEN_ARTICLE_VERBS and w2 in {"a", "an", "the", "who", "if", "whether", "up", "off"}:
                errs.append(f"broken verb fragment after 'building {art}': '{w1} {w2}'")
            if _has_plural_noun_head(tail):
                errs.append(f"plural noun phrase after 'building {art}'")
        if tail.count(",") >= 2 and not re.search(r"(?i)\band\b", tail):
            errs.append("comma-spliced list without 'and'")

    for m in re.finditer(r"(?i)\bthat\s+can\s+([a-zA-Z0-9']+)", text):
        w1 = m.group(1).lower()
        if w1 not in _CAN_VERBS:
            errs.append(f"broken 'that can {w1}' fragment")

    if NOTICED_RE.search(text):
        errs.append("fragment starting lowercase after 'noticed this:'")

    # Rodney t1415u: AI-sounding copy ("your post on X caught my eye", flattery, recaps of the recipient's own
    # content, stacked buzzwords) is a hard fail on every lint path. The job-ask rule needs the recipient, so
    # copy_gate.evaluate (policy, send_queue) enforces that one.
    try:
        import copy_gate
        errs.extend(copy_gate.ai_spam_check(subj, text, {"company": company}, "cold", job_ask=False)["hard"])
    except Exception as exc:  # noqa: BLE001 - fail closed
        errs.append(f"ai_spam check unavailable: {type(exc).__name__}")

    out: list[str] = []
    for e in errs:
        if e not in out:
            out.append(e)
    return out


def lint_consulting_body(body: str) -> list[str]:
    """Return problem strings. Empty means the body may be sent."""
    text = body or ""
    errs: list[str] = []
    if text.count(":") > 1:
        errs.append("more than one colon in the body")
    for e in lint_bad_outreach_copy("", text):
        if e not in errs:
            errs.append(e)
    lint_text = text
    try:
        import holiday_greeting as _hg
        lint_text = _hg.strip_for_ai_spam(text)
    except Exception:  # noqa: BLE001
        lint_text = text
    if word_count(lint_text) > 90:
        errs.append("body over 90 words")
    if DASH_RE.search(text):
        errs.append("dash character")
    if OPT_OUT not in text:
        errs.append("opt-out line missing")
    return errs


def lint_consulting_draft(subject: str, body: str, company: str = "") -> list[str]:
    """Full pre-send lint for subject + body + optional company."""
    errs = lint_consulting_body(body)
    for e in lint_bad_outreach_copy(subject, body, company=company):
        if e not in errs:
            errs.append(e)
    return errs


def _strip_dashes(text: str) -> str:
    return DASH_RE.sub(" ", text or "")


def _article(phrase: str) -> str:
    p = (phrase or "").strip()
    if not p or HAS_ARTICLE.match(p):
        return ""
    if _CONSONANT_VOWEL_START.match(p):
        return "a "
    return "an " if p[0].lower() in "aeiou" else "a "


def _lc_start(phrase: str) -> str:
    p = (phrase or "").strip()
    if not p:
        return p
    return p[0].lower() + p[1:]


def _polish_clause(text: str) -> str:
    t = _lc_start(text)
    t = re.sub(r"\bguest reply\b", "let guests reply", t, flags=re.I)
    t = re.sub(r"\buser reply\b", "let users reply", t, flags=re.I)
    return t


def _and_list(text: str) -> str:
    bits = [b.strip() for b in (text or "").split(",") if b.strip()]
    bits = [_polish_clause(b) for b in bits]
    bits = [re.sub(r"^and\s+", "", b, flags=re.I) for b in bits]
    bits = [b for b in bits if b]
    if len(bits) <= 1:
        return bits[0] if bits else ""
    if len(bits) == 2:
        return bits[0] + " and " + bits[1]
    return ", ".join(bits[:-1]) + ", and " + bits[-1]


def _all_verb_clauses(text: str) -> bool:
    bits = [b.strip() for b in (text or "").split(",") if b.strip()]
    if not bits:
        return False
    for b in bits:
        b = re.sub(r"^and\s+", "", _polish_clause(b), flags=re.I).strip()
        if not _VERB_START.match(b):
            return False
    return True


def observation_sentence(product: str, angle: str, company: str = "") -> str:
    """Turn a product plus an optional evidence angle into one natural sentence.

    Colons in the source angle are treated as breaks, never copied into the body.
    Falls back to a neutral opener whenever product equals/contains the company
    name or when the description is missing or ungrammatical.
    """
    product = re.sub(r"\s+", " ", _strip_dashes(product or "")).strip(" .,;")
    angle = re.sub(r"\s+", " ", _strip_dashes(angle or "")).strip(" .,;")
    if _product_is_company(product, company):
        product = ""
    if not angle or _META_ANGLE_RE.match(angle):
        if not product or _has_plural_noun_head(product):
            return "I saw what you're building."
        return f"I saw you're building {_article(product)}{_lc_start(product)}."

    parts = [re.sub(r"\s+", " ", p).strip(" .,;") for p in re.split(r"[:;|/]", angle) if p.strip()]
    if not parts:
        return "I saw what you're building."

    lead = parts[0]
    rest = [p for p in parts[1:] if p]
    if _product_is_company(lead, company):
        if not rest:
            return "I saw what you're building."
        lead = "phone app"

    if lead.lower() in {"app", "phone app", "mobile app", "product", "platform"}:
        if product and product.lower() not in _GENERIC_PRODUCT_NOUNS:
            lead = product
        else:
            lead = lead.lower()

    if _VERB_START.match(lead) and not rest:
        if "," in lead and " to " not in lead.lower() and " and " not in lead.lower():
            comma_bits = [b.strip() for b in lead.split(",") if b.strip()]
            if any(not _VERB_START.match(re.sub(r"^and\s+", "", b, flags=re.I)) for b in comma_bits[1:]):
                return "I saw what you're building."
        sent = f"I saw you're building a way to {_polish_clause(lead)}."
        return sent if not lint_bad_outreach_copy("", sent, company=company) else "I saw what you're building."

    if rest:
        if _all_verb_clauses(", ".join(rest)):
            clause = _and_list(", ".join(rest))
            sent = f"I saw you're building {_article(lead)}{_lc_start(lead)} that can {clause}."
            if not lint_bad_outreach_copy("", sent, company=company):
                return sent
        if lead.lower() not in _GENERIC_PRODUCT_NOUNS and not _has_plural_noun_head(lead):
            sent = f"I saw you're building {_article(lead)}{_lc_start(lead)}."
            if not lint_bad_outreach_copy("", sent, company=company):
                return sent
        return "I saw what you're building."

    if _has_plural_noun_head(lead) or ("," in lead and " to " not in lead.lower() and " and " not in lead.lower()):
        return "I saw what you're building."

    sent = f"I saw you're building {_article(lead)}{_lc_start(lead)}."
    return sent if not lint_bad_outreach_copy("", sent, company=company) else "I saw what you're building."


def short_name(name: str) -> str:
    greet = (name or "").split("(")[0].strip()
    greet = " ".join(greet.split()[:5])
    return _strip_dashes(greet).strip() or "there"


def greeting_for(name: str) -> str:
    greet = short_name(name)
    if re.search(r"(?i)\bteam$", greet):
        return f"Hi {greet},"
    return f"Hi {greet} team,"


def topic_for(name: str, angle: str, product: str) -> str:
    clean_angle = re.sub(r"\s+", " ", _strip_dashes(angle or "")).strip()
    if _META_ANGLE_RE.match(clean_angle):
        clean_angle = ""
    clean_prod = re.sub(r"\s+", " ", _strip_dashes(product or "")).strip()
    if _product_is_company(clean_prod, name):
        clean_prod = ""
    raw = clean_angle or clean_prod
    raw = re.split(r"[:;|/]", raw)[0].strip()
    words = raw.split()[:6]
    while words and words[-1].lower() in {"while", "on", "a", "an", "the", "and", "for", "to", "of", "in", "with", "when"}:
        words.pop()
    phrase = " ".join(words).strip()
    if len(phrase) < 3 or _product_is_company(phrase, name):
        phrase = "A build assist"
    title = phrase[0].upper() + phrase[1:] if phrase else "A build assist"
    return title


def render_consulting_draft(name: str, product: str = "", angle: str = "") -> dict:
    """Return {subject, body, company} that passes lint_consulting_draft, or raise ValueError."""
    greet = short_name(name)
    hi = greeting_for(name)
    obs = observation_sentence(product, angle, company=name)
    obs = _strip_dashes(obs.replace(":", ","))
    obs = re.sub(r"\s+", " ", obs).strip()
    topic = topic_for(greet, angle, product)
    if _norm_name(topic) == _norm_name(greet):
        topic = "A build assist"
    subject = f"{topic} - {greet}"
    if len(subject) > 90:
        subject = (topic[:40] + " - " + greet)[:90]
    body = (
        f"{hi}\n\n"
        f"{obs} I help small teams ship mobile features like that. "
        f"If it'd help, reply and I'll send a short plan.\n\n"
        f"Example Owner.\n\n"
        f"{OPT_OUT}\n"
    )
    errs = lint_consulting_draft(subject, body, company=name)
    if errs:
        obs = "I saw what you're building."
        body = (
            f"{hi}\n\n"
            f"{obs} I help small teams ship mobile features like that. "
            f"If it'd help, reply and I'll send a short plan.\n\n"
            f"Example Owner.\n\n"
            f"{OPT_OUT}\n"
        )
        errs = lint_consulting_draft(subject, body, company=name)
        if errs:
            raise ValueError("consulting copy failed lint: " + "; ".join(errs))
    try:
        import holiday_greeting as _hg
        body = _hg.apply(body, subject=subject, mode="cold")
    except Exception:  # noqa: BLE001
        pass
    return {"company": name, "subject": subject, "body": body}


if __name__ == "__main__":
    import json, sys
    name, product, angle = (sys.argv[1:] + ["", "", ""])[:3]
    print(json.dumps(render_consulting_draft(name, product, angle), indent=1))
