#!/usr/bin/env python3
"""Pre-handoff filter for Dots and Instinct apply batches (Nov 26 2026).

A role is dropped before any batch is built if it fails the same checks the agents already apply:
phone or address required, degree required, listed pay top under $150K (unpriced is OK), not US
remote (title and location), company cap (2 applied), held companies from policy_rules.json, or
an intro video. Required form questions with no standing answer are also dropped (the agents skip
those as unverified). Each drop is logged with its reason. This module is pure: callers attach
known facts (location, pay, form fields, description); it does not fetch the network.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import re
from pathlib import Path

import sys
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import job_rules  # noqa: E402  single source for job filters (t1459u)

SALARY_FLOOR = job_rules.salary_floor()
CAP = job_rules.company_cap()

PHONE_OR_ADDRESS = re.compile(
    r"(?i)(?:home|street|physical|mailing|residential|full|postal)\s*address|^\s*address\s*$|"
    r"\b(?:phone|telephone|mobile|cell)(?:\s+number)?\b"
)
DEGREE_OK = re.compile(
    r"(?i)(no degree required|degree not required|degree is not required|"
    r"don'?t (need|require) a degree|degree (is )?optional|or equivalent experience)"
)
DEGREE_REQ = re.compile(
    r"(?i)(degree required|required degree|bachelor'?s required|master'?s required|"
    r"must (have|hold) (a )?(bachelor|master|ph\.?d)|ph\.?d\.? required|"
    r"\b(ph\.?d\.?|doctorate|bachelor'?s|master'?s|b\.?s\.? degree|m\.?s\.? degree)\b|"
    r"degree in (computer|engineering|cs|software|science)\b)"
)
# t1459u: a degree listed as preferred / nice to have / a plus is not a mandatory requirement
# (Rodney Nov 25: preferences are not disqualifiers; only a verified gap against a must holds a role).
DEGREE_SOFT = re.compile(
    r"(?i)(\bpreferred\b|\bnice[- ]to[- ]have\b|\bbonus\b|\ba plus\b|\bis a plus\b|\bplus if\b|\bideally\b|"
    r"\bdesired\b|\bdesirable\b|\bnot required\b|\bor equivalent\b|\bequivalent (practical |work )?experience\b)"
)
SOFT_HEADING = re.compile(r"(?i)(preferred qualifications|preferred skills|nice[- ]to[- ]haves?|bonus points|"
                          r"pluses|ways to stand out|good to have)")
HARD_HEADING = re.compile(r"(?i)(required qualifications|minimum qualifications|basic qualifications|"
                          r"requirements|what you(?:'|\u2019)?ll need|must[- ]haves?|you have:|who you are)")
_SENT_BREAK = ".;\n\u2022"


def degree_required(text: str) -> bool:
    """True only when a degree is stated as a requirement, not as a preference."""
    if not text or DEGREE_OK.search(text):
        return False
    for m in DEGREE_REQ.finditer(text):
        start = max(text.rfind(c, 0, m.start()) for c in _SENT_BREAK) + 1
        ends = [i for i in (text.find(c, m.end()) for c in _SENT_BREAK) if i != -1]
        sentence = text[start:(min(ends) if ends else len(text))]
        if DEGREE_SOFT.search(sentence):
            continue
        before = text[:m.start()]
        soft = [x.end() for x in SOFT_HEADING.finditer(before)]
        hard = [x.end() for x in HARD_HEADING.finditer(before)]
        if soft and (not hard or soft[-1] > hard[-1]):
            continue
        return True
    return False


INTRO_VIDEO = re.compile(
    r"(?i)(intro(ductory)? video|video intro(duction)?|loom (video|recording)|"
    r"record (a |yourself.{0,40})?video|video of yourself|one[- ]way video|"
    r"spark ?hire|hirevue|video interview required)"
)
# Required questions the agents skip because there is no standing answer.
# t1491u/t1492u: why-join, motivation, and cover letters are drafted from
# config/application_reference_answers.md, so they are not unverified skips.
DRAFTABLE_Q = re.compile(
    r"(?i)(why (are you|do you want|this (role|company|team))|what (specifically )?(at \w+ )?(interests|drew|motivates) you|"
    r"what draws you|personally motivat|cover letter)"
)
UNVERIFIED_Q = re.compile(
    r"(?i)(proud of|portfolio|hourly rate|weekly availability|"
    r"how often you worked|years of (professional )?(experience|exp)\b|tell us about|"
    r"links? to (your )?(work|projects|github|portfolio)|how you use AI|"
    r"which 3.?5 things|preferred (hourly )?rate)"
)
STANDING_OK = re.compile(
    r"(?i)(legal name|full name|email|resume|curriculum vitae|\bcv\b|zip code|"
    r"how did you hear|hear about (us|this role|the role)|accommodations|work authorization|"
    r"authorized to work|sponsor(ship)?|linked ?in|github url|website|country|pronouns|"
    r"willing to relocate|start date)"
)
DROP_LOG_FIELDS = ["dropped_at", "agent", "company", "role", "url", "reason", "source"]


def compact_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


def company_keys(company: str) -> set[str]:
    """Match Owner.com to Owner, Vclusterlabs to vCluster Labs, careers.azx.io to AZX.

    Also collapses ATS suffixes so ASG matches Asgjobs / asg-jobs / ASG Careers / ASG HQ.
    """
    raw = (company or "").strip()
    if not raw:
        return set()
    variants = {raw, re.sub(r"(?i)^(careers|jobs|apply)\.", "", raw)}
    variants.add(re.sub(r"(?i)\.(com|io|ai|co|net|app|dev|org)\b", " ", raw))
    variants.add(re.sub(r"(?i)\b(inc|llc|ltd|corp|corporation|incorporated|limited|labs|jobs|careers|hq)\b", " ", raw))
    keys = set()
    for v in variants:
        k = compact_key(v)
        if k:
            keys.add(k)
            # Attached ATS suffixes on a compact slug: asgjobs -> asg, hatchcareers -> hatch.
            for suf in ("careers", "corporation", "incorporated", "limited", "jobs", "llc", "corp", "inc", "ltd", "hq"):
                if k != suf and k.endswith(suf) and len(k) - len(suf) >= 2:
                    keys.add(k[: -len(suf)])
                    break
    return keys


def listed_pay_top(text: str):
    """Highest listed annual figure, or None when unpriced. Understands $166,114.75 and $166k."""
    if not text:
        return None
    amounts = []
    for m in re.finditer(r"\$\s*([0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?)\b", text):
        amounts.append(float(m.group(1).replace(",", "")))
    for m in re.finditer(r"\$\s*([0-9]{4,}(?:\.[0-9]+)?)\b", text):
        amounts.append(float(m.group(1).replace(",", "")))
    for m in re.finditer(r"\$\s*([0-9]+(?:\.[0-9]+)?)\s*k\b", text, re.I):
        amounts.append(float(m.group(1)) * 1000)
    for m in re.finditer(r"\b([0-9]{2,3}(?:\.[0-9]+)?)\s*k\b", text, re.I):
        amounts.append(float(m.group(1)) * 1000)
    salaryish = [a for a in amounts if a >= 40000]
    return max(salaryish) if salaryish else None


def pay_below_floor(text: str) -> bool:
    top = listed_pay_top(text)
    return bool(top is not None and top < SALARY_FLOOR)


def _field_text(entry) -> str:
    if not isinstance(entry, dict):
        return str(entry or "")
    field = entry.get("field") if isinstance(entry.get("field"), dict) else {}
    parts = [
        entry.get("label") or "",
        entry.get("title") or "",
        entry.get("name") or "",
        entry.get("descriptionHtml") or "",
        field.get("title") or "",
        field.get("humanReadablePath") or "",
        field.get("type") or "",
    ]
    for option in field.get("selectableValues") or entry.get("selectableValues") or []:
        if isinstance(option, dict):
            parts.append(option.get("label") or "")
        else:
            parts.append(str(option))
    return " ".join(str(p) for p in parts if p)


def _field_required(entry) -> bool:
    if not isinstance(entry, dict):
        return True
    field = entry.get("field") if isinstance(entry.get("field"), dict) else {}
    typ = (entry.get("type") or field.get("type") or "").lower()
    if typ in {"phone", "tel", "address"}:
        return bool(entry.get("isRequired", entry.get("required", True)))
    return bool(entry.get("isRequired") or entry.get("required") or field.get("isRequired"))


def _phone_ok() -> bool:
    """jobbet Dec 4 2026: Rodney approved filling a required phone (profile/answers number only)."""
    try:
        import job_rules
        return job_rules.phone_fill_allowed()
    except Exception:  # noqa: BLE001
        return False


PHONE_ONLY_RX = re.compile(r"(?i)\b(?:phone|telephone|mobile|cell)(?:\s+number)?\b")
ADDRESS_ONLY_RX = re.compile(
    r"(?i)(?:home|street|physical|mailing|residential|full|postal)\s*address|^\s*address\s*$")


def form_phone_or_address(fields) -> str:
    blocked = []
    for entry in fields or []:
        text = _field_text(entry)
        typ = ""
        if isinstance(entry, dict):
            field = entry.get("field") if isinstance(entry.get("field"), dict) else {}
            typ = (entry.get("type") or field.get("type") or "").lower()
        if _field_required(entry) and (PHONE_OR_ADDRESS.search(text) or typ in {"phone", "tel", "address"}):
            if _phone_ok() and (typ in {"phone", "tel"} or PHONE_ONLY_RX.search(text)) and not (
                    typ == "address" or ADDRESS_ONLY_RX.search(text)):
                try:
                    import job_rules
                    if not job_rules.phone_on_file():
                        return "SKIP-PHONE-NOT-ON-FILE"
                except Exception:  # noqa: BLE001
                    return "SKIP-PHONE-NOT-ON-FILE"
                continue  # phone on file; address still blocks
            blocked.append(re.sub(r"\s+", " ", text).strip()[:120] or typ)
    if blocked:
        return "phone or address required: " + ", ".join(blocked[:3])
    return ""


def form_unverified(fields) -> str:
    blocked = []
    for entry in fields or []:
        if not _field_required(entry):
            continue
        text = _field_text(entry)
        if DRAFTABLE_Q.search(text):
            continue
        if STANDING_OK.search(text) and not UNVERIFIED_Q.search(text):
            continue
        if UNVERIFIED_Q.search(text):
            blocked.append(re.sub(r"\s+", " ", text).strip()[:120])
    if blocked:
        return "unverified required question: " + blocked[0]
    return ""


def blob(role: dict) -> str:
    parts = [
        role.get("role") or role.get("title") or "",
        role.get("location") or "",
        role.get("offices") or "",
        role.get("workplace") or "",
        role.get("description") or "",
        role.get("requirements") or "",
        role.get("compensation") or role.get("comp") or role.get("pay") or "",
        role.get("instructions") or "",
    ]
    return "\n".join(str(p) for p in parts if p)


VIA_BOARD = re.compile(r"\s*\(\s*via\s+[^)]+\)\s*$", re.I)
FIT_FIELDS = ("fit_score", "fit", "score")


def employer_name(company: str) -> str:
    """Strip a trailing '(via Board)' attribution so the board is not treated as the employer."""
    return VIA_BOARD.sub("", company or "").strip()


def _employer_key(company: str) -> str:
    name = employer_name(company)
    try:
        import apply_guard as ag
        return ag.company_key(name)
    except Exception:
        return compact_key(name)


def fit_score(role: dict):
    """Numeric fit if the role already has one; None when unknown. Never guess."""
    if not isinstance(role, dict):
        return None
    for key in FIT_FIELDS:
        val = role.get(key)
        if val is None or val == "":
            continue
        try:
            return float(val)
        except (TypeError, ValueError):
            continue
    return None


def sort_highest_fit_first(roles: list) -> list:
    """Highest known fit first. Roles with no fit score keep their relative order at the end."""
    indexed = list(enumerate(roles or []))

    def key(item):
        i, role = item
        score = fit_score(role)
        return (score is None, -(score or 0.0), i)

    return [role for _, role in sorted(indexed, key=key)]


def held_reason(company: str, ctx: dict) -> str:
    """Drop a role at an active-interview or always-blocked employer.

    Names are normalized the same way apply_guard.company_key does. A '(via Company-12)'
    (or any '(via Board)') suffix is stripped first, so Company-12 the employer is
    skipped and a different employer listed via the Company-12 board is not.
    """
    ctx = ctx or {}
    key = _employer_key(company)
    if not key:
        return ""
    try:
        import apply_guard as ag

        def names_to_keys(names):
            out = set()
            for name in names:
                if not name:
                    continue
                out.add(ag.company_key(str(name)))
            return {k for k in out if k}
    except Exception:
        ag = None

        def names_to_keys(names):
            return {compact_key(str(n)) for n in names if n and compact_key(str(n))}

    rules = ctx.get("rules")
    if rules is None and ctx.get("held_keys"):
        # Test/legacy path: precomputed (needle, label) pairs.
        for needle, label in ctx["held_keys"]:
            n = compact_key(needle) if not ag else ag.company_key(needle)
            if n and n == key:
                return f"held company: {label}"
        return ""
    if rules is None:
        rules_path = Path(ctx["queue"]) / "config" / "policy_rules.json" if ctx.get("queue") else None
        if rules_path and rules_path.is_file():
            try:
                import json as _json
                rules = _json.loads(rules_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                rules = {}
        else:
            try:
                import policy
                rules = policy.load_rules()
            except Exception:
                rules = {}
    for org in rules.get("always_block_orgs") or []:
        if key in names_to_keys([org]):
            return f"held company: {org}"
    for row in rules.get("interview_hold") or []:
        label = row.get("name") or ""
        needles = list(row.get("needles") or [])
        if key in names_to_keys([label, *needles]):
            return f"held company: {label or needles[0]}"
    return ""


def cap_reason(company: str, ctx: dict) -> str:
    counts = ctx.get("applied_counts") or {}
    if not counts:
        return ""
    n = 0
    keys = company_keys(company)
    for ck, count in counts.items():
        if compact_key(ck) in keys or ck in keys or compact_key(ck) == compact_key(company):
            n = max(n, int(count))
        elif keys & company_keys(str(ck)):
            n = max(n, int(count))
    cap = int(ctx.get("cap") or CAP)
    if n >= cap:
        return f"company cap: {n} applied (cap {cap})"
    return ""



_APPLY_HEAD = re.compile(
    r"(?is)(?:application materials|application instructions|how to apply|"
    r"to apply(?:\s+please)?|please (?:apply with|include|submit)|"
    r"apply with(?: the)? following)\b\s*[:.\-]*\s*"
)
_APPLY_END = re.compile(
    r"(?is)\b(?:success criteria|compensation|benefits|about (?:us|the(?:\s+role|\s+company)?)|"
    r"equal opportunity|eeo|what we offer|our values|responsibilities|requirements|"
    r"qualifications)\b"
)


def _application_section(text: str) -> str:
    """Slice the apply-materials portion of a posting or instruction blob."""
    if not text:
        return ""
    m = _APPLY_HEAD.search(text)
    if not m:
        return ""
    rest = text[m.end():]
    end = _APPLY_END.search(rest)
    return rest[:end.start()] if end else rest


def unverified_application_ask(role: dict) -> str:
    """Drop unverified questions listed as application materials, including flattened HTML text."""
    instructions = role.get("instructions") or ""
    if UNVERIFIED_Q.search(instructions) and not DRAFTABLE_Q.search(instructions) and re.search(
        r"(?i)(required|ask(s)? for|application instructions)", instructions
    ):
        hit = UNVERIFIED_Q.search(instructions)
        return "unverified required question: " + re.sub(r"\s+", " ", (hit.group(0) if hit else instructions))[:120]
    section = _application_section(" ".join(x for x in (instructions, role.get("description") or "") if x))
    if not section:
        return ""
    # Walk matches and skip clearly optional mentions (portfolio if available).
    for hit in UNVERIFIED_Q.finditer(section):
        if DRAFTABLE_Q.search(hit.group(0)):
            continue
        start, end = hit.start(), hit.end()
        # Bound the item by neighboring list-ish breaks so "if available" on the prior bullet does not hide this one.
        left = max(section.rfind(ch, 0, start) for ch in (";", "•", "\n", "\u2022"))
        # Also split on "if available" as the end of the previous item.
        avail = max(section.lower().rfind("if available", 0, start), section.lower().rfind("optional", 0, start))
        left = max(left, avail + (12 if avail >= 0 else 0))
        right_candidates = [len(section)]
        for ch in (";", "•", "\n", "\u2022"):
            i = section.find(ch, end)
            if i != -1:
                right_candidates.append(i)
        item = section[left + 1 if left >= 0 else 0:min(right_candidates)]
        item = re.sub(r"\s+", " ", item).strip()
        if re.search(r"(?i)(if available|optional|nice to have)", item) and not re.search(r"(?i)(required|must)", item):
            continue
        return "unverified required question: " + (item or re.sub(r"\s+", " ", hit.group(0)))[:120]
    return ""


def assess(role: dict, ctx: dict | None = None) -> tuple[bool, str]:
    """Return (drop, reason). drop=True means do not hand the role off."""
    ctx = ctx or {}
    company = (role.get("company") or "").strip()
    title = (role.get("role") or role.get("title") or "").strip()
    if why := held_reason(company, ctx):
        return True, why
    if why := cap_reason(company, ctx):
        return True, why
    loc = role.get("location") or ""
    desc = role.get("description") or ""
    geo_blob = " ".join(x for x in (title, loc, role.get("offices") or "", role.get("workplace") or "", desc) if x)
    has_geo = bool(loc or role.get("offices") or role.get("workplace") or role.get("is_remote") is not None
                   or re.search(r"(?i)\b(remote|hybrid|on-?site|united states|\bu\.?s\.?a?\.?\b|brazil|"
                                r"canada|europe|uk|india|latam|emea)\b", geo_blob))
    try:
        from build_batch import us_remote_ok
        remote_ok = us_remote_ok(
            loc,
            title=title,
            offices=role.get("offices") or "",
            description=desc,
            workplace=role.get("workplace") or "",
            is_remote=role.get("is_remote"),
        )
    except Exception:
        remote_ok = True
    if has_geo and not remote_ok:
        hint = (title or loc or role.get("workplace") or "")[:80]
        return True, f"not US remote ({hint})"
    pay_text = " ".join(
        str(x) for x in (
            role.get("compensation"), role.get("comp"), role.get("pay"),
            role.get("salary"), role.get("salaryRange"),
        ) if x
    )
    if isinstance(role.get("salaryRange"), dict):
        sal = role["salaryRange"]
        if sal.get("max") is not None:
            try:
                if float(sal["max"]) < SALARY_FLOOR:
                    return True, f"listed base max below ${SALARY_FLOOR // 1000}k ({sal['max']})"
            except (TypeError, ValueError):
                pass
    if pay_below_floor(pay_text):
        top = listed_pay_top(pay_text)
        return True, f"listed base max below ${SALARY_FLOOR // 1000}k ({top:.0f})"
    text = blob(role)
    if degree_required(text):
        return True, "degree required"
    if INTRO_VIDEO.search(text):
        return True, "intro video required"
    fields = role.get("form_fields") or role.get("fields") or []
    if why := form_phone_or_address(fields):
        return True, why
    if PHONE_OR_ADDRESS.search(text) and re.search(r"(?i)(required|must (provide|enter)|please enter your (phone|address))", text):
        if not (_phone_ok() and not ADDRESS_ONLY_RX.search(text)):
            return True, "phone or address required"
        try:
            import job_rules
            if not job_rules.phone_on_file() and not ADDRESS_ONLY_RX.search(text):
                return True, "SKIP-PHONE-NOT-ON-FILE"
        except Exception:  # noqa: BLE001
            return True, "SKIP-PHONE-NOT-ON-FILE"
    if why := form_unverified(fields):
        return True, why
    if why := unverified_application_ask(role):
        return True, why
    return False, ""


def log_drop(queue: Path, role: dict, reason: str, agent: str = "", source: str = "") -> None:
    if not queue:
        return
    path = Path(queue) / "handoffs" / "prefilter-drops.tsv"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists()
        with path.open("a", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, delimiter="\t")
            if new:
                w.writerow(DROP_LOG_FIELDS)
            w.writerow([
                dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S ET"),
                agent,
                role.get("company") or "",
                role.get("role") or role.get("title") or "",
                role.get("url") or "",
                reason,
                source or role.get("source") or "",
            ])
    except OSError:
        pass


def filter_roles(roles: list, ctx: dict | None = None, *, log: bool = True) -> tuple[list, list]:
    """Split roles into (kept, dropped). dropped items include a reason field."""
    ctx = ctx or {}
    kept, dropped = [], []
    agent = ctx.get("agent") or ""
    queue = ctx.get("queue")
    for role in roles:
        drop, reason = assess(role, ctx)
        if drop:
            rec = {**role, "reason": reason}
            dropped.append(rec)
            if log and queue:
                log_drop(Path(queue), role, reason, agent=agent, source=role.get("source") or "")
        else:
            kept.append(role)
    return sort_highest_fit_first(kept), dropped


def applied_counts_from_guard(queue: Path | None = None) -> dict:
    try:
        import apply_guard
        path = apply_guard.jobs_export()
        raw = apply_guard.applied_counts(path)
        out = {}
        for k, v in (raw or {}).items():
            try:
                n = int(v)
            except (TypeError, ValueError):
                continue
            out[str(k)] = out.get(str(k), 0) + n
            ck = compact_key(str(k))
            if ck:
                out[ck] = out.get(ck, 0) + n
        return out
    except Exception:
        return {}


def ctx_for(queue: Path, agent: str = "", applied_counts: dict | None = None, rules=None) -> dict:
    return {
        "queue": Path(queue) if queue else None,
        "agent": agent,
        "applied_counts": applied_counts if applied_counts is not None else applied_counts_from_guard(queue),
        "rules": rules,
        "cap": CAP,
    }

def _attr(attrs: str, name: str) -> str:
    m = re.search(r'(?:^|\s)' + re.escape(name) + r'=["\']([^"\']+)["\']', attrs or "", re.I)
    return m.group(1) if m else ""


def _strip_html(text: str) -> str:
    text = re.sub(r"(?i)<script[\s\S]*?</script>", " ", text or "")
    text = re.sub(r"(?i)<style[\s\S]*?</style>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</p>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;", " ", text)
    text = re.sub(r"&amp;", "&", text)
    text = re.sub(r"&lt;", "<", text)
    text = re.sub(r"&gt;", ">", text)
    return re.sub(r"\s+", " ", text).strip()


def _walk_json(obj):
    if isinstance(obj, list):
        for item in obj:
            yield from _walk_json(item)
    elif isinstance(obj, dict):
        yield obj
        for val in obj.values():
            if isinstance(val, (dict, list)):
                yield from _walk_json(val)


def _json_blobs(text: str):
    blobs = []
    raw = (text or "").strip()
    if raw.startswith("{") or raw.startswith("["):
        blobs.append(raw)
    for m in re.finditer(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', text or "", re.I | re.S):
        blobs.append(m.group(1).strip())
    for m in re.finditer(r'<script[^>]*type=["\']application/json["\'][^>]*>(.*?)</script>', text or "", re.I | re.S):
        blobs.append(m.group(1).strip())
    out = []
    for blob in blobs:
        try:
            out.append(json.loads(blob))
        except ValueError:
            continue
    return out


def _jobpostings(obj):
    found = []
    for node in _walk_json(obj):
        typ = node.get("@type") or node.get("type") or ""
        if typ == "JobPosting" or (isinstance(typ, list) and "JobPosting" in typ):
            found.append(node)
        if "jobPostingInfo" in node and isinstance(node["jobPostingInfo"], dict):
            found.append(node["jobPostingInfo"])
        if "job" in node and isinstance(node["job"], dict) and (
            node["job"].get("description") or node["job"].get("title")
        ):
            found.append(node["job"])
    return found


def _salary_from(node: dict):
    amounts = []
    base = node.get("baseSalary") or node.get("salary") or node.get("salaryRange") or {}
    if isinstance(base, dict):
        val = base.get("value") if isinstance(base.get("value"), dict) else base
        if isinstance(val, dict):
            for key in ("maxValue", "max", "minValue", "min"):
                try:
                    if val.get(key) is not None:
                        amounts.append(float(val[key]))
                except (TypeError, ValueError):
                    pass
    for node2 in _walk_json(node):
        for key, val in node2.items():
            if re.search(r"(?i)(salaryMax|maxSalary|compensationMax|payMax|maxPay)", str(key)):
                try:
                    amounts.append(float(val))
                except (TypeError, ValueError):
                    pass
    return max(amounts) if amounts else None


def _location_from(node: dict) -> str:
    parts = []
    for key in ("location", "jobLocation", "applicantLocationRequirements", "remoteType"):
        val = node.get(key)
        if isinstance(val, str):
            parts.append(val)
        elif isinstance(val, dict):
            addr = val.get("address") if isinstance(val.get("address"), dict) else val
            for k in ("name", "addressLocality", "addressRegion", "addressCountry", "descriptor"):
                if addr.get(k):
                    parts.append(str(addr[k]))
            if val.get("descriptor"):
                parts.append(str(val["descriptor"]))
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict):
                    parts.append(_location_from(item))
    return " ".join(p for p in parts if p)


def form_fields_from_html(html: str) -> list:
    fields = []
    for m in re.finditer(r"<input\b([^>]*)>", html or "", re.I):
        attrs = m.group(1)
        typ = _attr(attrs, "type")
        required = bool(re.search(r"\brequired\b", attrs, re.I) or re.search(r'aria-required=["\']true', attrs, re.I) or typ in {"tel", "phone"})
        label = _attr(attrs, "aria-label") or _attr(attrs, "placeholder") or _attr(attrs, "name") or _attr(attrs, "id")
        if required:
            fields.append({"isRequired": True, "field": {"title": label, "type": typ}})
    for m in re.finditer(r"<textarea\b([^>]*)>", html or "", re.I):
        attrs = m.group(1)
        if re.search(r"\brequired\b", attrs, re.I) or re.search(r'aria-required=["\']true', attrs, re.I):
            label = _attr(attrs, "aria-label") or _attr(attrs, "placeholder") or _attr(attrs, "name") or _attr(attrs, "id")
            fields.append({"isRequired": True, "field": {"title": label, "type": "textarea"}})
    for m in re.finditer(r"<label\b([^>]*)>(.*?)</label>", html or "", re.I | re.S):
        text = _strip_html(m.group(2))
        if re.search(r"(?i)\brequired\b", m.group(1) + " " + text) and text:
            fields.append({"isRequired": True, "field": {"title": text}})
    return fields


def facts_from_html(url: str, html: str) -> dict:
    """Pure: turn a Workday, Workable, or generic posting page/JSON snapshot into prefilter facts."""
    facts = {"url": url or "", "form_fields": [], "description": "", "location": "",
             "workplace": "", "compensation": "", "instructions": "", "salaryRange": {}}
    text = html or ""
    descriptions = []
    locations = []
    pays = []
    instructions = []
    for obj in _json_blobs(text):
        for job in _jobpostings(obj):
            desc = job.get("jobDescription") or job.get("description") or job.get("descriptionPlain") or ""
            if desc:
                descriptions.append(_strip_html(str(desc)) if "<" in str(desc) else str(desc))
            loc = _location_from(job)
            if loc:
                locations.append(loc)
            if job.get("jobLocationType"):
                facts["workplace"] = facts["workplace"] or str(job.get("jobLocationType"))
            if job.get("remoteType"):
                facts["workplace"] = facts["workplace"] or str(job.get("remoteType"))
            top = _salary_from(job)
            if top:
                pays.append(top)
                facts["salaryRange"] = {"max": top}
            inst = job.get("applicationInstructions") or job.get("instructions") or ""
            if inst:
                instructions.append(_strip_html(str(inst)))
        dumped = json.dumps(obj)
        top = listed_pay_top(dumped)
        if top:
            pays.append(top)
    visible = _strip_html(text) if "<" in text else text
    if visible and not descriptions:
        descriptions.append(visible[:8000])
    if not locations:
        m = re.search(r"(?i)(?:location|job location)\s*[:\-]\s*([^\n<]{3,80})", visible)
        if m:
            locations.append(m.group(1).strip())
    facts["description"] = "\n".join(descriptions)[:8000]
    facts["location"] = " ".join(locations)
    if pays:
        top = max(pays)
        facts["compensation"] = f"${top:,.2f}"
        facts.setdefault("salaryRange", {})["max"] = top
    elif listed_pay_top(visible):
        top = listed_pay_top(visible)
        facts["compensation"] = f"${top:,.2f}"
        facts["salaryRange"] = {"max": top}
    facts["form_fields"] = form_fields_from_html(text)
    facts["instructions"] = "\n".join(instructions) or ""
    if not facts["instructions"] and UNVERIFIED_Q.search(facts["description"] or ""):
        facts["instructions"] = facts["description"]
    loc_l = " ".join((facts["location"] or "", facts.get("workplace") or "")).lower()
    if re.search(r"(?i)\b(remote|telecommute|work from home|virtual)\b", loc_l):
        facts["workplace"] = facts.get("workplace") or "remote"
        facts["is_remote"] = True
    return facts


def workday_cxs_url(url: str) -> str:
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return ""
    host = (parts.netloc or "").lower()
    if "myworkdayjobs.com" not in host:
        return ""
    tenant = host.split(".")[0]
    path = (parts.path or "").strip("/")
    m = re.match(r"([^/]+)/job/(.+)", path)
    if not m:
        return ""
    site, rest = m.group(1), m.group(2)
    return f"{parts.scheme}://{parts.netloc}/wday/cxs/{tenant}/{site}/job/{rest}"


def is_workday_or_workable(url: str) -> bool:
    u = (url or "").lower()
    return any(h in u for h in ("myworkdayjobs.com", "jobs.workable.com", "apply.workable.com"))


def facts_from_public_posting(url: str, html: str | None = None, fetch=None) -> dict:
    """Attach location, pay, description, and visible form fields from a public posting.

    When html is supplied (tests, snapshots) nothing is fetched. fetch, if given, is
    fetch(url) -> text. The default fetch is read-only and never submits a form.
    """
    text = html
    if text is None:
        getter = fetch
        if getter is None:
            def getter(target, timeout=12):
                import apply_guard
                return apply_guard.fetch_posting_page(target, timeout=timeout)
        tried = []
        cxs = workday_cxs_url(url)
        if cxs:
            tried.append(cxs)
        if url:
            tried.append(url)
        for target in tried:
            try:
                text = getter(target)
                if text:
                    break
            except Exception:
                continue
    if not text:
        return {"url": url or ""}
    return facts_from_html(url, text)


def enrich_facts(facts: dict, html: str | None = None, fetch=None) -> dict:
    """Fill missing prefilter facts for Workday and Workable URLs. Other ATS left unchanged."""
    url = facts.get("url") or ""
    if not is_workday_or_workable(url):
        return facts
    if facts.get("description") and (
        facts.get("compensation") or facts.get("salaryRange") or facts.get("form_fields")
    ) and (facts.get("location") or facts.get("workplace")):
        return facts
    extra = facts_from_public_posting(url, html=html, fetch=fetch)
    merged = dict(facts)
    for key, val in extra.items():
        if not val:
            continue
        if key == "form_fields":
            if val and not merged.get("form_fields"):
                merged[key] = val
            continue
        if key == "salaryRange" and isinstance(val, dict):
            cur = merged.get("salaryRange") if isinstance(merged.get("salaryRange"), dict) else {}
            merged["salaryRange"] = {**cur, **{k: v for k, v in val.items() if v}}
            continue
        if not merged.get(key):
            merged[key] = val
    return merged
