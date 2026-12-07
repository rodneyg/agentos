#!/usr/bin/env python3
"""Read-only ATS form checks for employer instructions, security challenges and account walls.

Never bypass a CAPTCHA, Turnstile, or login wall. Headless apply should skip or
route to the screen backlog when these are present.
"""
from __future__ import annotations

from html import unescape
import json
import re
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit
import urllib.request

TURNSTILE_RE = re.compile(
    r"(challenges\.cloudflare\.com/turnstile|cf-turnstile|data-cf-turnstile|cf-chl-widget)",
    re.I,
)
WORKDAY_ACCOUNT_RE = re.compile(
    r"(create (an? )?account|sign in to apply|sign in or create|please sign in|"
    r"log in to (continue|apply)|already have an account|signin\.aspx|account-required)",
    re.I,
)


def form_challenge_reason(html: str, url: str = "") -> str:
    text = html or ""
    href = url or ""
    if TURNSTILE_RE.search(text):
        return "ats-security-challenge: Turnstile requires a human; do not bypass; route to screen backlog"
    if "myworkdayjobs.com" in href.lower() or "workday" in href.lower():
        if WORKDAY_ACCOUNT_RE.search(text):
            return "workday-account-gate: screening fields are behind a tenant account"
    elif WORKDAY_ACCOUNT_RE.search(text) and re.search(r"workday", text, re.I):
        return "workday-account-gate: screening fields are behind a tenant account"
    return ""

FORM_FIELD_RE = re.compile(r"<(?:form|input|textarea|select)\b", re.I)
EMPTY_ROOT_RE = re.compile(
    r"""id=["'](?:root|app|application[-_]?root|manatal[-_]?root)["'][^>]*>\s*</""",
    re.I,
)


def form_render_reason(html: str, status: int = 200, url: str = "") -> str:
    """PM-051: HTTP 200 with a blank application root is not a ready headless form."""
    why = form_policy_reason(url, html=html or "") or form_challenge_reason(html, url)
    if why:
        return why
    if int(status or 0) != 200:
        return ""
    text = html or ""
    if not text.strip():
        return "form-unrendered: HTTP 200 but application root is blank; route to screen review"
    stripped = re.sub(r"<script[\s\S]*?</script>", "", text, flags=re.I)
    if EMPTY_ROOT_RE.search(text) and not FORM_FIELD_RE.search(text):
        return "form-unrendered: HTTP 200 but application root is blank; route to screen review"
    if len(stripped.strip()) < 80 and not FORM_FIELD_RE.search(text):
        return "form-unrendered: HTTP 200 but no application fields rendered; route to screen review"
    return ""

# Keep the disposition stable for automation and distinguish a restriction from a
# form we could not inspect. An unavailable form is never evidence of a ban.
SELF_SERVICE = "self-service: employer prohibits AI assistance on this application"
FORM_UNVERIFIED = "form-unverified: exact Ashby application form could not be verified"

_AI = r"(?:(?:generative )?ai(?:[- ](?:assisted|generated))?|artificial intelligence|chatgpt|(?:generative )?language models?)\b"
_USE_AI = rf"(?:use|using|receive|get|rely on)\s+(?:any\s+)?{_AI}"
_NO_AI = re.compile(
    rf"\b(?:do not|don't|must not|mustn't|may not|cannot|can't|"
    rf"(?:i|you) (?:did not|didn't|will not|won't)|(?:please )?refrain from)\s+{_USE_AI}"
    rf"|\b(?:use of\s+)?{_AI}(?:\s+(?:tools?|assistance|use|content|responses?))?"
    rf"\s+(?:is|are)\s+(?:prohibited|forbidden|not (?:allowed|permitted))\b"
    rf"|\bno\s+{_AI}(?:\s+(?:tools?|assistance|use))?\s+(?:allowed|permitted)\b",
    re.I,
)
_WITHOUT_AI = re.compile(
    rf"(?:^\s*(?:complete|answer|write|fill (?:in|out)|submit)|"
    rf"\b(?:must|shall|are required to|please|ask that you|acknowledge|certify|attest|confirm|"
    rf"i (?:agree|will|completed|wrote)))\b[^.!?]{{0,130}}\bwithout\s+"
    rf"(?:(?:the\s+)?(?:use of|help from|assistance of)\s+|(?:using|any)\s+)?{_AI}",
    re.I,
)
_OPTIONAL = re.compile(
    r"\b(?:can|may|could|if you (?:prefer|choose|wish|want) to|optional(?:ly)?)\b[^.!?]{0,100}$",
    re.I,
)
_NOT_A_RULE = re.compile(
    r"\b(?:if|whether|why|example|e\.g\.|(?:questions?|information) about)\b[^.!?]{0,80}$", re.I,
)
_SCOPE = re.compile(r"\b(?:interviews?|technical assessments?|take[- ]home(?: exercises?)?)\b", re.I)
_FORM_SCOPE = re.compile(r"\b(?:application|form|answers?|responses?)\b", re.I)
_TAGS = re.compile(r"<[^>]*>")
_NON_TEXT = re.compile(r"<!--.*?-->|<(script|style|template)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_FORM_HTML = re.compile(r"<form\b[^>]*>(.*?)</form\s*>", re.I | re.S)


def no_ai_instruction(text: str) -> bool:
    """Recognize explicit instructions in an application prompt or form text."""
    text = unescape(_TAGS.sub(" ", text or "")).replace("’", "'")
    for sentence in re.split(r"[.!?;\n]+", text):
        sentence = " ".join(sentence.split())
        if _SCOPE.search(sentence) and not _FORM_SCOPE.search(sentence):
            continue
        for pattern in (_NO_AI, _WITHOUT_AI):
            for match in pattern.finditer(sentence):
                prefix = sentence[:match.start()]
                suffix = sentence[match.end():]
                if _NOT_A_RULE.search(prefix):
                    continue
                if re.search(r"\b(?:if (?:possible|you prefer|you choose)|where possible)\b", suffix, re.I):
                    continue
                if pattern is _WITHOUT_AI and (
                    _OPTIONAL.search(prefix)
                    or re.search(r"\b(?:whether|can|may|could|optional)\b", match.group(), re.I)
                    or re.search(r"\bor\s+(?:with|without)\b", suffix, re.I)
                ):
                    continue
                return True
    return False


_ASHBY_PATH = re.compile(r"/([^/]+)/([\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12})(?:/apply|/application)?/?", re.I)


def ashby_target(url):
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    match = _ASHBY_PATH.fullmatch(parts.path)
    if parts.scheme == "https" and parts.netloc.lower() == "jobs.ashbyhq.com" and match:
        return unquote(match[1]), match[2].lower()
    return None


def ashby_posting(payload):
    if not isinstance(payload, dict):
        return None
    return (payload.get("data") or {}).get("jobPosting") if "data" in payload else payload


def ashby_form_fields(posting):
    """Return the visible fields of the exact application and its surveys."""
    if not isinstance(posting, dict):
        return None
    main = posting.get("applicationForm")
    if not isinstance(main, dict) or not isinstance(main.get("sections"), list) or not main["sections"]:
        return None
    return [
        entry
        for form in [main, *(posting.get("surveyForms") or [])]
        for section in form.get("sections") or []
        if not section.get("isHidden")
        for entry in section.get("fieldEntries") or []
        if not entry.get("isHidden") and not (entry.get("field") or {}).get("isDeactivated")
    ]


def ashby_form_policy_reason(fields):
    for entry in fields:
        field = entry.get("field") or {}
        label = field.get("title") or field.get("humanReadablePath") or ""
        description = entry.get("descriptionHtml") or ""
        if any(no_ai_instruction(text) for text in (label, description, f"{label} {description}")):
            return SELF_SERVICE
        # An acknowledgment can appear as the sole option of an untitled checkbox.
        options = field.get("selectableValues") or []
        if len(options) == 1 and no_ai_instruction(options[0].get("label") or ""):
            return SELF_SERVICE
    return ""


def form_policy_reason(url="", *, html=None):
    """Read-only form policy screen. Supplied HTML or schema snapshots stay offline."""
    target = ashby_target(url)
    if html is None:
        if not target:
            return ""
        from build_batch import fetch_ashby_form

        fields = fetch_ashby_form(*target)
        return FORM_UNVERIFIED if fields is None else ashby_form_policy_reason(fields)
    if html.lstrip().startswith("{"):
        try:
            posting = ashby_posting(json.loads(html))
            if not target or (posting or {}).get("id") == target[1]:
                return ashby_form_policy_reason(ashby_form_fields(posting) or [])
        except (ValueError, TypeError, AttributeError):
            pass
        return ""
    for form in _FORM_HTML.findall(_NON_TEXT.sub("", html)):
        text = re.sub(r"</(?:p|li|label|legend|h[1-6]|fieldset)\s*>", ". ", form, flags=re.I)
        if no_ai_instruction(text):
            return SELF_SERVICE
    pii = required_pii_fields(html)
    if pii:
        return f"{PII_REQUIRED}: {', '.join(pii)}"
    return ""


PII_REQUIRED = "requires personal address/phone"
_INPUT_TAG = re.compile(r"<(?:input|textarea|select)\b[^>]*>", re.I)
_PII_ATTR = re.compile(r'(?i)\b(?:name|id|aria-label|autocomplete)\s*=\s*"([^"]*)"')
_PII_WORD = re.compile(r"(?i)(phone|mobile|telephone|\btel\b|street|address[-_ ]?line|address1|home[-_ ]?address|"
                       r"postal[-_ ]?address|mailing[-_ ]?address|^address$)")
_REQUIRED_ATTR = re.compile(r'(?i)(?:\srequired(?:\s|>|/|=)|aria-required\s*=\s*"true")')


def _phone_ok() -> bool:
    """jobbet Dec 4 2026: Rodney approved filling a required phone (profile/answers number only)."""
    try:
        import job_rules
        return job_rules.phone_fill_allowed()
    except Exception:  # noqa: BLE001
        return False


_PHONE_WORDS = {"phone", "mobile", "telephone", "tel"}


def required_pii_fields(html):
    """t1459u: required phone or street-address inputs in a public ATS form (Lever marks them `required`).
    Rodney's rule: skip any application that requires his phone or home address."""
    found = []
    for tag in _INPUT_TAG.findall(_NON_TEXT.sub("", html or "")):
        if re.search(r'(?i)type\s*=\s*"hidden"', tag) or not _REQUIRED_ATTR.search(tag):
            continue
        for value in _PII_ATTR.findall(tag):
            if "email" in value.lower():
                continue
            m = _PII_WORD.search(value.strip())
            if m:
                if m.group(1).lower() in _PHONE_WORDS and _phone_ok():
                    try:
                        import job_rules
                        if not job_rules.phone_on_file():
                            found.append("SKIP-PHONE-NOT-ON-FILE")
                    except Exception:  # noqa: BLE001
                        found.append("SKIP-PHONE-NOT-ON-FILE")
                    break  # phone fill approved Dec 4 2026 when on file; address still blocks
                found.append(m.group(1).lower())
                break
    return sorted(set(found))


# Live form fetches in eligible() used to run on every cheap-filter survivor
# (hundreds of Ashby GraphQL calls at 8s timeout plus Lever/Greenhouse
# GETs at 4s), which made the 10-minute apply_stager pass take ~320s.
FORM_CHECK_DEFERRED = "form-check-deferred"
FORM_POLICY_TTL_SEC = 12 * 3600
FORM_UNVERIFIED_TTL_SEC = 30 * 60

_fetch_deadline = None
_cache_path = None
_cache = None


def begin_fetch_budget(seconds, cache_path=None):
    """Cap live form fetches for this pass. seconds=None disables the budget."""
    global _fetch_deadline
    if seconds is None:
        _fetch_deadline = None
    else:
        _fetch_deadline = time.monotonic() + float(seconds)
    if cache_path is not None:
        set_form_policy_cache(cache_path)


def set_form_policy_cache(path):
    global _cache_path, _cache
    _cache_path = Path(path) if path else None
    _cache = None


def fetch_budget_hit():
    return _fetch_deadline is not None and time.monotonic() >= _fetch_deadline


def _cache_load():
    global _cache
    if _cache is not None:
        return _cache
    _cache = {}
    if _cache_path is not None:
        try:
            data = json.loads(Path(_cache_path).read_text(encoding="utf-8"))
            if isinstance(data, dict):
                _cache = data
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            _cache = {}
    return _cache


def _cache_get(url, now=None):
    rec = _cache_load().get(url)
    if not isinstance(rec, dict) or "reason" not in rec:
        return None
    try:
        epoch = float(rec.get("epoch") or 0)
    except (TypeError, ValueError):
        return None
    when = time.time() if now is None else now
    reason = rec.get("reason") or ""
    ttl = FORM_UNVERIFIED_TTL_SEC if reason == FORM_UNVERIFIED else FORM_POLICY_TTL_SEC
    if when - epoch > ttl:
        return None
    return reason


def _cache_put(url, reason, now=None):
    cache = _cache_load()
    cache[url] = {"reason": reason, "epoch": time.time() if now is None else now}
    if _cache_path is None:
        return
    try:
        path = Path(_cache_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(cache, separators=(",", ":")) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def public_form_policy_reason(url):
    """Use an exact Ashby schema or public ATS form HTML before a handoff."""
    url = url or ""
    cached = _cache_get(url)
    if cached is not None:
        return cached
    if ashby_target(url):
        if fetch_budget_hit():
            return FORM_CHECK_DEFERRED
        reason = form_policy_reason(url) or ""
        _cache_put(url, reason)
        return reason
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    host = parts.hostname or ""
    if parts.scheme != "https":
        return ""
    if host in {"jobs.lever.co", "jobs.eu.lever.co"} and not parts.path.rstrip("/").endswith("/apply"):
        parts = parts._replace(path=parts.path.rstrip("/") + "/apply")
    elif not (host in {"job-boards.greenhouse.io", "boards.greenhouse.io", "job-boards.eu.greenhouse.io"}
              or parts.path.rstrip("/").endswith(("/apply", "/application"))):
        return ""
    if fetch_budget_hit():
        return FORM_CHECK_DEFERRED
    try:
        request = urllib.request.Request(parts.geturl(), headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=4) as response:
            html = response.read(2 * 1024 * 1024).decode("utf-8", "replace")
        reason = form_policy_reason(url, html=html) or ""
    except (OSError, ValueError):
        reason = ""
    _cache_put(url, reason)
    return reason
