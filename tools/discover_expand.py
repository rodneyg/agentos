#!/usr/bin/env python3
"""Grok-free discovery expansion: new sources when the usual ones run dry.

Rodney (Nov 20 2026, t1099u): treat finding valuable work as a permanent
responsibility. Don't accept an empty queue because existing sources were
exhausted (Greenhouse ran dry earlier). Expand the search and break large
objectives into natural, independently shippable executable tasks with VERIFY.sh (no fixed minute sizes; Rodney Nov 24 2026).

Zero AI calls. Public, no-login endpoints only:
  jobs:          HN "Who is hiring" (Algolia), Remotive API, Remote OK API,
                 We Work Remotely RSS
  buying signals: HN comments asking to hire or pay (Algolia), Reddit RSS
                 (r/forhire, r/Supabase, r/lovable, r/nocode; often rate-limited,
                 logged as error, never counted), GitHub issues with bounty labels
  product:       issues opened on Rodney's repos by outside users (real users),
                 Vouch landing-to-install drop-off from the stats API
  distribution:  launch list channels (distribution-channels-50.md) not yet in
                 the Distribution Log for products with measured installs

Each candidate becomes a small ticket with a concrete VERIFY.sh. No prep docs,
no interview prep, no research write-ups without an action. Nothing applies,
posts, sends, or purchases: replies are drafted, roles go to the apply backlog.

Dedupe: funnels/discovery-seen.tsv (every URL ever staged), the Jobs snapshot,
TASKS.tsv, task folder names, and opportunities-seen.tsv.
Source health: dispatch/discovery-sources.json (fetched, new, consecutive
empty runs). After 3 empty runs, a source rests for 6 hours and the audit
shows it as exhausted. If all Reddit feeds fail, the audit shows
reddit-blocked and the source rests for 24 hours.

Run: python3 tools/discover_expand.py [--dry-run] [--audit] [--after-dispatch]
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import fcntl
import html
import gc
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import funnels

ET = dt.timezone(dt.timedelta(hours=-5))
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) agent-queue-discovery/1.0"
HTTP_TIMEOUT = 12
COOLDOWN_SEC = 15 * 60
EXHAUSTED_AFTER = 3
REST_SEC = 6 * 3600
EXPAND_RULES_VERSION = 1  # bump to unpark static feeds after a rules change
STATIC_PARK_AFTER = 10
STATIC_PARK_SEC = 7 * 24 * 3600
STATIC_PARK_SOURCES = frozenset({
    "launch-list", "working-nomads", "remotive", "hn-hiring",
    "user-issue", "own-issues", "product-health",
})
MAX_STAGE_PER_RUN = 8
MAX_STAGE_WHEN_SHORT = 24
COVER_FLOOR_H = 3.0
ROLES_PER_TICKET = 6
EXCLUDED = (
    "company-01", "company-02", "company-03", "company-07", "company-04", "company-08", "formerco",
    "partnerco", "Person-01", "Person-02", "company-05", "company-06",
)
FIT_RE = re.compile(
    r"\b(ios|swift|mobile|android|react native|ai engineer|applied ai|llm|machine learning|"
    r"full[- ]?stack|forward deployed|founding engineer|product engineer|staff|senior)\b", re.I)
REMOTE_RE = re.compile(r"\bremote\b", re.I)
NON_US_RE = re.compile(r"\b(eu only|europe only|uk only|emea only|apac only|india only|latam only|canada only)\b", re.I)
NONUS_MARK = re.compile(r"(\(all genders\)|\b[mwfd]\s*/\s*[mwfd]\s*/\s*[mwfdx]\b|\b(eu|europe|emea|uk|apac|latam)[- ]only\b|\bonly (in )?(the )?(eu|europe|emea|uk)\b)", re.I)
BUY_RE = re.compile(
    r"(\[hiring\]|looking (for|to hire) (a |an )?(dev|developer|engineer|freelancer|contractor)|"
    r"i will pay|will pay (for|you|someone|\$)|(?<![-\w])paid gig|budget (is|of)?\s*\$?\d|"
    r"\$\d{2,}[kK]?\b.*(fix|build|review)|need (a |an )?(dev|developer|engineer|someone) to)",
    re.I)
# Casual HN wording that is not an offer to hire or pay for work (t1085u, 10:49 PM ET).
BUY_FALSE = re.compile(
    r"will pay the price|won'?t pay|nobody will pay|no one will pay|they will pay|low[- ]?paid gig|"
    r"insurer|insurance|down.?votes|politic|administration|evs?\b|buffalo|"
    r"tutor|frameworks were|bear case|gpu",
    re.I)
BOUNTY_FARM = re.compile(r"\[bounty\]\s*answer the \d+ linked question|misakanet", re.I)


def is_real_buying_signal(text: str) -> bool:
    """True only for a clear offer to hire or pay for work, not a rhetorical 'will pay'."""
    blob = text or ""
    if not BUY_RE.search(blob) or BUY_FALSE.search(blob):
        return False
    # Require a work-shaped ask, not a generic dollar mention in a news thread.
    return bool(re.search(
        r"(\[hiring\]|looking (for|to hire)|paid gig|need (a |an )?(dev|developer|engineer|freelancer|someone) to|"
        r"(i |we )?(will|can) pay (you |someone |for |\$)|budget (is|of)?\s*\$?\d)",
        blob, re.I))


def is_real_bounty(title: str, body: str = "", repo: str = "") -> bool:
    blob = f"{title} {body} {repo}"
    if BOUNTY_FARM.search(blob):
        return False
    return bool(re.search(
        r"(\$\d|algora|polar\.sh|issuehunt|bountysource|paid bounty|reward of)",
        blob, re.I))

SEEN_HEADER = "first_seen_et\tsource\tkey\turl\ttask\n"


def now_et(when=None) -> dt.datetime:
    if when is None:
        return dt.datetime.now(tz=ET)
    return when if when.tzinfo else when.replace(tzinfo=ET)


def stamp(when=None) -> str:
    return now_et(when).strftime("%Y-%m-%d %H:%M ET")


def norm_url(url: str) -> str:
    """Lowercase, no fragment, no utm_ or ref tracking params. Keeps ids like ?id=123 (HN)."""
    u = (url or "").strip().split("#", 1)[0]
    if "?" in u:
        base, query = u.split("?", 1)
        keep = [kv for kv in query.split("&") if kv and not re.match(r"(utm_|ref=|source=)", kv, re.I)]
        u = base + ("?" + "&".join(keep) if keep else "")
    return u.rstrip("/").lower()


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def http_get(url: str, accept: str = "application/json") -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        return resp.read()


def http_json(url: str):
    return json.loads(http_get(url).decode("utf-8", errors="replace"))


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------
def cand(source: str, kind: str, title: str, url: str, detail: str = "", company: str = "",
         stream: str = "jobs", score: float = 1.0) -> dict:
    return {"source": source, "kind": kind, "title": title.strip()[:160], "url": url.strip(),
            "detail": re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", detail or ""))).strip()[:500],
            "company": company.strip()[:80], "stream": stream, "score": score}


def excluded(text: str) -> bool:
    t = (text or "").lower()
    return any(name in t for name in EXCLUDED)


def src_hn_hiring(get=http_json) -> list[dict]:
    story = get("https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=5")
    sid = None
    for hit in story.get("hits", []):
        if "who is hiring" in (hit.get("title") or "").lower():
            sid = hit.get("objectID")
            break
    if not sid:
        return []
    data = get(f"https://hn.algolia.com/api/v1/search?tags=comment,story_{sid}&hitsPerPage=1000")
    out = []
    for hit in data.get("hits", []):
        if hit.get("parent_id") and str(hit.get("parent_id")) != str(sid):
            continue  # top-level posts only
        text = html.unescape(re.sub(r"<[^>]+>", " ", hit.get("comment_text") or ""))
        first = text.split("|")
        if not REMOTE_RE.search(text) or NON_US_RE.search(text) or not FIT_RE.search(text):
            continue
        company = first[0].strip()[:60] if first else ""
        c = cand("hn-hiring", "role", f"{company}: {(first[1] if len(first) > 1 else '').strip()[:80]}",
                 f"https://news.ycombinator.com/item?id={hit.get('objectID')}", text, company, "jobs")
        c["body"] = text[:6000]
        out.append(c)
    return out





def src_remoteok(get=http_json) -> list[dict]:
    data = get("https://remoteok.com/api")
    out = []
    for job in data if isinstance(data, list) else []:
        if not isinstance(job, dict) or not job.get("position"):
            continue
        title = job.get("position") or ""
        loc = job.get("location") or ""
        if not FIT_RE.search(title + " " + " ".join(job.get("tags") or [])):
            continue
        if loc and NON_US_RE.search(loc):
            continue
        c = cand("remoteok", "role", f"{job.get('company')}: {title}", job.get("url") or "",
                 f"location {loc or 'remote'}", job.get("company") or "", "jobs")
        if job.get("salary_max"):
            try:
                c["salary_max"] = int(job["salary_max"])
            except (TypeError, ValueError):
                pass
        c["body"] = re.sub(r"<[^>]+>", " ", job.get("description") or "")[:6000]
        out.append(c)
    return out


def _rss_items(raw: bytes) -> list[tuple[str, str, str]]:
    text = raw.decode("utf-8", errors="replace")
    items = []
    for block in re.findall(r"<(?:item|entry)\b.*?</(?:item|entry)>", text, re.S):
        title = re.search(r"<title[^>]*>(.*?)</title>", block, re.S)
        link = re.search(r"<link[^>]*?(?:href=\"([^\"]+)\"[^>]*/?>|>(.*?)</link>)", block, re.S)
        desc = re.search(r"<(?:description|content|summary)[^>]*>(.*?)</(?:description|content|summary)>", block, re.S)
        t = html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", title.group(1))).strip() if title else ""
        l = (link.group(1) or link.group(2) or "").strip() if link else ""
        d = html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", desc.group(1))) if desc else ""
        items.append((t, html.unescape(l), d))
    return items





# ---------------------------------------------------------------------------
# Nov 22 2026 (t1140u): every job source was one fixed feed (remotive: one category,
# We Work Remotely: one RSS), so after the first pass each run returned only URLs already
# in discovery-seen.tsv and the source rested 6 h. Wider feeds, three more public boards,
# and Rodney's job filters: US remote, listed pay at least $170K when shown (replaces the
# $200K base bar), no required degree, no intro-video applications.
# ---------------------------------------------------------------------------
SALARY_FLOOR = 170_000
REMOTIVE_CATEGORIES = ("software-dev", "data", "devops", "product", "all-others")
WWR_FEEDS = ("remote-full-stack-programming-jobs", "remote-back-end-programming-jobs",
             "remote-front-end-programming-jobs", "remote-devops-sysadmin-jobs", "remote-product-jobs")
HIMALAYAS_QUERIES = ("ios engineer", "react native", "mobile engineer", "ai engineer",
                     "full stack engineer", "staff software engineer", "product engineer")
DEGREE_REQ_RE = re.compile(
    r"((bachelor'?s?|master'?s?|\bb\.?s\.?\b|\bdegree\b)[^.;]{0,60}\b(required|is required|must have|mandatory)\b|"
    r"\b(required|must have|requires)\b[^.;]{0,40}\b(bachelor'?s?|master'?s?|degree)\b)", re.I)
DEGREE_OPTIONAL_RE = re.compile(r"(or equivalent|equivalent (practical |work )?experience|degree (is )?(not required|optional|preferred)|"
                                r"no degree)", re.I)
INTRO_VIDEO_RE = re.compile(
    r"(intro(duction|ductory)?\s+video|video\s+intro(duction)?|record (a|an) (short |brief )?video|loom video|"
    r"video (cover letter|application|submission)|one-way video|hirevue|spark ?hire|willo)", re.I)
US_OK_RE = re.compile(r"(usa|united states|\bus\b|u\.s\.|americas|north america|worldwide|anywhere)", re.I)


def salary_max(text: str) -> int | None:
    """Highest annual USD figure listed in the text, or None when no pay is shown."""
    vals = []
    for num, k in re.findall(r"\$\s?([0-9]{2,3}(?:[.,][0-9]{1,3})?)\s*([kK])\b", text or ""):
        vals.append(int(float(num.replace(",", "")) * 1000))
    for num in re.findall(r"\$\s?([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{5,7})(?!\s*[kK])", text or ""):
        v = int(num.replace(",", ""))
        if v >= 20_000:
            vals.append(v)
    for num in re.findall(r"\bUSD\s?([0-9]{1,3}(?:,[0-9]{3})+)", text or ""):
        vals.append(int(num.replace(",", "")))
    return max(vals) if vals else None


def role_filter_reason(c: dict) -> str:
    """'' when a role passes Rodney's job filters, else the rejection reason."""
    if c.get("kind") != "role":
        return ""
    text = " ".join(str(c.get(k) or "") for k in ("title", "detail", "body"))
    top = c.get("salary_max")
    if top is None:
        top = salary_max(text)
    if top is not None and top < SALARY_FLOOR:
        return "listed pay below $170K"
    if DEGREE_REQ_RE.search(text) and not DEGREE_OPTIONAL_RE.search(text):
        return "degree required"
    if NONUS_MARK.search(" ".join(str(c.get(k) or "") for k in ("title", "detail"))):
        return "non-US marker"
    if INTRO_VIDEO_RE.search(text):
        return "intro video required"
    return ""


def src_remotive(get=http_json) -> list[dict]:
    out, seen = [], set()
    for cat in REMOTIVE_CATEGORIES:
        try:
            data = get(f"https://remotive.com/api/remote-jobs?category={cat}&limit=150")
        except Exception:  # noqa: BLE001
            continue
        for job in data.get("jobs", []):
            title = job.get("title") or ""
            loc = job.get("candidate_required_location") or ""
            url = job.get("url") or ""
            if url in seen or not FIT_RE.search(title):
                continue
            if loc and not re.search(r"usa|united states|worldwide|anywhere|americas|north america", loc, re.I):
                continue
            seen.add(url)
            c = cand("remotive", "role", f"{job.get('company_name')}: {title}", url,
                     f"location {loc}; {job.get('salary') or ''}", job.get("company_name") or "", "jobs")
            c["body"] = re.sub(r"<[^>]+>", " ", job.get("description") or "")[:6000]
            out.append(c)
    return out


def src_wwr(get_raw=http_get) -> list[dict]:
    out, seen = [], set()
    for feed in WWR_FEEDS:
        try:
            raw = get_raw(f"https://weworkremotely.com/categories/{feed}.rss", "application/rss+xml")
        except Exception:  # noqa: BLE001
            continue
        for title, link, desc in _rss_items(raw):
            if link in seen or not FIT_RE.search(title) or NON_US_RE.search(desc):
                continue
            seen.add(link)
            company = title.split(":")[0] if ":" in title else ""
            c = cand("weworkremotely", "role", title, link, desc[:300], company, "jobs")
            c["body"] = re.sub(r"<[^>]+>", " ", html.unescape(desc or ""))[:6000]
            out.append(c)
    return out


def src_jobicy(get=http_json) -> list[dict]:
    data = get("https://jobicy.com/api/v2/remote-jobs?count=100&geo=usa&industry=dev")
    out = []
    for job in data.get("jobs", []) if isinstance(data, dict) else []:
        title = job.get("jobTitle") or ""
        geo = job.get("jobGeo") or ""
        if not FIT_RE.search(title) or (geo and not US_OK_RE.search(geo)):
            continue
        c = cand("jobicy", "role", f"{job.get('companyName')}: {title}", job.get("url") or "",
                 f"location {geo[:80]}; {job.get('jobLevel') or ''}", job.get("companyName") or "", "jobs")
        top = job.get("annualSalaryMax") or job.get("salaryMax")
        if top and str(job.get("salaryCurrency") or "USD").upper() == "USD":
            c["salary_max"] = int(float(top))
        c["body"] = re.sub(r"<[^>]+>", " ", job.get("jobDescription") or "")[:6000]
        out.append(c)
    return out


def src_himalayas(get=http_json) -> list[dict]:
    out, seen = [], set()
    for query in HIMALAYAS_QUERIES:
        try:
            data = get("https://himalayas.app/jobs/api/search?" + urllib.parse.urlencode({"q": query, "country": "US"}))
        except Exception:  # noqa: BLE001
            continue
        for job in data.get("jobs", []) if isinstance(data, dict) else []:
            title = job.get("title") or ""
            url = job.get("guid") or job.get("applicationLink") or ""
            locs = " ".join(job.get("locationRestrictions") or [])
            if url in seen or not FIT_RE.search(title) or (locs and not US_OK_RE.search(locs)):
                continue
            seen.add(url)
            c = cand("himalayas", "role", f"{job.get('companyName')}: {title}", url,
                     f"location {locs or 'worldwide'}; {job.get('seniority') or ''}", job.get("companyName") or "", "jobs")
            if job.get("maxSalary") and str(job.get("currency") or "USD").upper() == "USD" and \
                    str(job.get("salaryPeriod") or "year").lower().startswith("year"):
                c["salary_max"] = int(job["maxSalary"])
            c["body"] = re.sub(r"<[^>]+>", " ", job.get("description") or "")[:6000]
            out.append(c)
    return out


def src_working_nomads(get=http_json) -> list[dict]:
    data = get("https://www.workingnomads.com/api/exposed_jobs/")
    out = []
    for job in data if isinstance(data, list) else []:
        title = job.get("title") or ""
        loc = job.get("location") or ""
        if not FIT_RE.search(title) or (loc and not US_OK_RE.search(loc)):
            continue
        c = cand("working-nomads", "role", f"{job.get('company_name')}: {title}", job.get("url") or "",
                 f"location {loc}; {job.get('category_name') or ''}", job.get("company_name") or "", "jobs")
        c["body"] = re.sub(r"<[^>]+>", " ", job.get("description") or "")[:6000]
        out.append(c)
    return out


# ---------------------------------------------------------------------------
# Nov 23 2026 (t1166u): job feeds kept returning the same listings and their pages are
# bot-blocked (403) or carry no ATS link, so 0 roles reached apply_stager. New strategy
# DS-EXP-ATS-PROBE: take every company currently hiring remote on the job feeds, find its own
# public Greenhouse, Ashby or Lever board (public JSON, no login), sweep the whole board with
# apply_stager's own filters, and hand eligible roles to apply_stager through a source-roles
# folder (the ats_board_sweep contract). Found boards go to ats-companies.txt so the 3-hourly
# ATS sweep keeps covering them. Requirements are unchanged.
# ---------------------------------------------------------------------------
PROBE_CACHE_REL = "funnels/ats-probe-cache.json"
PROBE_CHUNK = 48        # boards whose raw JSON may be alive at once (MO Dec 1 2026 memory cap)
PROBE_WORKERS_MAX = 8   # was 16 threads for the board sweep
PROBE_MISS_RECHECK_SEC = 7 * 86400
PROBE_SKIP = ("company-12",)   # recruiting marketplace with an active Rodney conversation
SENIOR_RE = re.compile(r"(?i)\b(senior|staff|principal|lead|sr\.?)\b")


def company_cap_reached(company: str, counts: dict | None, url: str = "", role: str = "") -> bool:
    """Same rule as apply_stager/apply_guard: a company is full only at CAP (2) applications.

    Prefer apply_guard.cap_reason on a load_usage state (export + live snapshot + sent.tsv).
    A plain {company_key: count} dict is still accepted so existing tests keep working.
    """
    if not counts:
        return False
    try:
        import apply_guard as ag
        if "usage" in counts and isinstance(counts.get("usage"), dict):
            return bool(ag.cap_reason(company, url, counts))
        keys = ag.company_keys(company)
        cap = ag.CAP
    except Exception:  # noqa: BLE001
        keys, cap = [company.lower()], 2
    return max([counts.get(k, 0) for k in keys] + [0]) >= cap


def applied_company_counts(queue=None, path=None) -> dict:
    """Usage state from apply_guard.load_usage, scoped to queue when given (tests)."""
    try:
        import apply_guard as ag
        return ag.load_usage(path=path, queue=queue)
    except Exception:  # noqa: BLE001
        return {}


def slug_variants(company: str) -> list[str]:
    base = re.sub(r"\b(inc|llc|ltd|corp|corporation|co|technologies|technology|labs|hq|group)\b\.?", "", company.lower())
    words = re.findall(r"[a-z0-9]+", base)
    if not words:
        return []
    out = []
    for v in ("".join(words), "-".join(words)):
        if v and v not in out:
            out.append(v)
    return out


def _board(kind: str, slug: str, get=http_json) -> list[dict]:
    """Public board JSON -> [{company,title,location,url,source,text,salary_max}]."""
    out = []
    try:
        if kind == "gh":
            d = get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true") or {}
            for j in d.get("jobs", []):
                out.append({"title": j.get("title", ""), "location": (j.get("location") or {}).get("name", ""),
                            "url": j.get("absolute_url", ""), "text": html.unescape(j.get("content") or ""),
                            "published": j.get("first_published") or "", "updated": j.get("updated_at") or ""})
        elif kind == "ashby":
            d = get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true") or {}
            for j in d.get("jobs", []):
                remote = (j.get("workplaceType") or "").lower() == "remote" or j.get("isRemote") is True
                loc = (j.get("location") or "") + (" Remote" if remote else " Hybrid-or-onsite")
                comp = json.dumps(j.get("compensation") or {})
                out.append({"title": j.get("title", ""), "location": loc, "url": j.get("jobUrl", ""),
                            "posted_at": j.get("publishedAt") or "",
                            "text": (j.get("descriptionPlain") or "") + " " + comp})
        elif kind == "lever":
            d = get(f"https://api.lever.co/v0/postings/{slug}?mode=json") or []
            for j in d if isinstance(d, list) else []:
                remote = (j.get("workplaceType") or "").lower() == "remote"
                loc = ((j.get("categories") or {}).get("location") or "") + (" Remote" if remote else " Hybrid-or-onsite")
                sal = j.get("salaryRange") or {}
                out.append({"title": j.get("text", ""), "location": loc, "url": j.get("hostedUrl", ""),
                            "posted_at": j.get("createdAt") or "",
                            "text": (j.get("descriptionPlain") or "") + " " + (j.get("additionalPlain") or ""),
                            "salary_max": sal.get("max") if str(sal.get("currency") or "USD").upper() == "USD" else None})
    except Exception:  # noqa: BLE001
        return []
    return out


GH_FRESH_SEC, GH_UPDATED_SEC = 14 * 86400, 30 * 86400


# Nov 23 19:54: the remote-company probe staged Sao Paulo, Buenos Aires, Italy, Budapest, Japan, Helsinki, Paris and
# Bogota roles whose location also said "Remote". Rodney is US remote only: a probed role needs a US location, or a
# bare "Remote" plus US wording in the posting, and never an EU board or a non-US place.
NONUS_PLACES = re.compile(
    r"(italy|france|paris|hungary|budapest|japan|tokyo|helsinki|finland|s[aã]o paulo|buenos aires|bogot[aá]|medell[ií]n|"
    r"argentina|brazil|colombia|chile|peru|uruguay|costa rica|dominican|santo domingo|guatemala|honduras|el salvador|"
    r"panama|ecuador|venezuela|caribbean|central america|south america|netherlands|amsterdam|ireland|sweden|stockholm|norway|"
    r"denmark|copenhagen|berlin|munich|germany|spain|madrid|barcelona|portugal|lisbon|poland|warsaw|krak[oó]w|romania|"
    r"bucharest|bulgaria|ukraine|kyiv|czech|prague|austria|vienna|switzerland|zurich|belgium|israel|tel aviv|turkey|"
    r"istanbul|\buk\b|united kingdom|london|england|scotland|india|bangalore|bengaluru|hyderabad|singapore|philippines|"
    r"vietnam|indonesia|malaysia|thailand|korea|seoul|china|shanghai|hong kong|taiwan|australia|sydney|new zealand|"
    r"south africa|nigeria|kenya|egypt|dubai|\buae\b|canada|toronto|vancouver|montr[eé]al|m[eé]xico|ciudad|guadalajara|monterrey|latam|latin america|emea|apac|europe|"
    r"utc\s*\+\s*\d|utc\s*-\s*[0-3]\b|\bcet\b|\bgmt\b)", re.I)
US_LOC = re.compile(
    r"(\bus\b|\busa\b|u\.s\.|united states|america|\b(al|ak|az|ar|ca|co|ct|de|fl|ga|hi|id|il|in|ia|ks|ky|la|me|md|ma|mi|mn|"
    r"ms|mo|mt|ne|nv|nh|nj|nm|ny|nc|nd|oh|ok|or|pa|ri|sc|sd|tn|tx|ut|vt|va|wa|wv|wi|wy|dc)\b|new york|san francisco|"
    r"seattle|austin|boston|chicago|denver|los angeles|atlanta|miami|sunnyvale|mountain view|san mateo|palo alto|"
    r"california|texas|washington|colorado|massachusetts|illinois|florida|georgia|oregon|portland|detroit|michigan)", re.I)
US_TEXT = re.compile(r"(united states|\bu\.s\.|\bus[- ]based|\busa\b|anywhere in the us|within the us|\bus residents?)", re.I)


def us_location_ok(loc: str, text: str, url: str) -> bool:
    if ".eu.greenhouse.io" in (url or "") or NONUS_PLACES.search(loc or "") or re.search(r"(?i)\bnearshore\b", text or ""):
        return False
    if US_LOC.search(re.sub(r"(?i)\bremote\b|hybrid-or-onsite", " ", loc or "")):
        return True
    return bool(US_TEXT.search(text or ""))


GH_RUNNER = Path.home() / "playwright-flows" / "submit-greenhouse.mjs"


def gh_runner_freshness_rule() -> bool:
    """Mirror the installed runner, never a copy of its rule: Nov 23 19:38 the age-to-screen rule was removed from
    submit-greenhouse.mjs, and keeping it here dropped 66 runnable Greenhouse roles before staging."""
    try:
        return "headless freshness window" in GH_RUNNER.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False


def gh_stale(r: dict, when) -> bool:
    """Same rule as playwright-flows/submit-greenhouse.mjs screenReason: the headless runner only submits
    postings first published within 14 days or updated within 30; older ones go to screen, never apply."""
    if "published" not in r or not gh_runner_freshness_rule():
        return False
    def age(v):
        try:
            return when.timestamp() - dt.datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    pub, upd = age(r.get("published")), age(r.get("updated"))
    if pub is None or pub < 0:
        return True
    return pub > GH_FRESH_SEC and not (upd is not None and 0 <= upd <= GH_UPDATED_SEC)


def _probe_company(company: str, known: set, get=http_json):
    for slug in slug_variants(company):
        if slug in known:
            return None
        for kind in ("gh", "ashby", "lever"):
            if _board(kind, slug, get):
                return kind, slug
    return None


def ats_probe(queue: Path, home: Path, companies: list[str], now=None, get=http_json, dry_run: bool = False,
              stage_fn=None, alloc_fn=None, workers: int = 16) -> dict:
    """Find each company's own ATS board, sweep it, return eligible roles (and stage them unless dry_run)."""
    import concurrent.futures as cf
    q = Path(queue)
    when = now_et(now)
    cache_p = q / PROBE_CACHE_REL
    try:
        cache = json.loads(cache_p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    known = set()
    try:
        import ats_board_sweep as abs_
        known = set(abs_.GH) | set(abs_.AS) | set(abs_.LV)
    except Exception:  # noqa: BLE001
        pass
    todo = []
    for co in sorted(set(c.strip() for c in companies if c and c.strip())):
        low = co.lower()
        if excluded(co) or any(s in low for s in PROBE_SKIP):
            continue
        hit = cache.get(low) or {}
        if hit.get("slug") or (hit and when.timestamp() - float(hit.get("checked") or 0) < PROBE_MISS_RECHECK_SEC):
            continue
        todo.append(co)
    with cf.ThreadPoolExecutor(workers) as ex:
        for co, res in zip(todo, ex.map(lambda c: _probe_company(c, known, get), todo)):
            cache[co.lower()] = {"company": co, "checked": when.timestamp(),
                                 "kind": res[0] if res else "", "slug": res[1] if res else ""}
    boards = [(v["company"], v["kind"], v["slug"]) for v in cache.values() if v.get("slug")]
    # MO Dec 1 2026 (CoS): the hourly sweep held every posting from all ~5,671 cached boards
    # (~100K postings with full description text) in one list before filtering, with 16
    # threads and ex.map buffering results, and peaked near 3.5 GB RSS. Screen each board's
    # postings inside the worker so only small fit rows come back, and walk boards in bounded
    # chunks so at most PROBE_CHUNK boards' raw JSON is alive at once.
    fit, why = [], {}
    postings = 0

    def screen_board(b):
        co, kind, slug = b
        local_fit, local_why, n = [], {}, 0

        def drop(reason):
            local_why[reason] = local_why.get(reason, 0) + 1
        for j in _board(kind, slug, get):
            n += 1
            t, loc = j.get("title", ""), j.get("location", "")
            if not SENIOR_RE.search(t):
                drop("below senior"); continue
            if not re.search(r"(?i)remote", loc) or re.search(r"(?i)hybrid|onsite|on-site|in office", loc + " " + t):
                drop("not remote"); continue
            if not us_location_ok(loc, j.get("text", ""), j.get("url", "")):
                drop("not US"); continue
            c = {"kind": "role", "title": t, "detail": loc, "body": j.get("text", ""), "salary_max": j.get("salary_max"),
                 "company": co}
            reason = role_filter_reason(c)
            if reason:
                drop(reason); continue
            if gh_stale(j, when):
                drop("greenhouse posting outside runner freshness window"); continue
            local_fit.append({"company": co, "title": t, "location": loc.strip(), "url": j.get("url", ""),
                              "source": f"{kind} board {slug} (ats-probe)"})
        return local_fit, local_why, n

    pw = max(1, min(int(workers), PROBE_WORKERS_MAX))
    with cf.ThreadPoolExecutor(pw) as ex:
        for i in range(0, len(boards), PROBE_CHUNK):
            for local_fit, local_why, n in ex.map(screen_board, boards[i:i + PROBE_CHUNK]):
                fit.extend(local_fit)
                postings += n
                for k, v in local_why.items():
                    why[k] = why.get(k, 0) + v
            gc.collect()
    good = []
    try:
        import apply_stager as a
        good = a.eligible([dict(r, source_task="T-x") for r in fit], q, Path(home), when.date())
    except Exception as error:  # noqa: BLE001
        why["apply_stager error"] = 1
        good = []
    drop_n = len(fit) - len(good)
    if drop_n:
        why["apply_stager filters (title, dedupe, cap 2, exclusions)"] = drop_n
    out = {"when": stamp(when), "companies": len(set(companies)), "probed": len(todo), "boards": len(boards),
           "postings": postings, "fit": len(fit), "eligible": len(good), "rejections": why,
           "roles": good, "folder": "", "stager": ""}
    if dry_run:
        return out
    cache_p.parent.mkdir(parents=True, exist_ok=True)
    cache_p.write_text(json.dumps(cache, indent=0) + "\n", encoding="utf-8")
    try:  # keep the 3-hourly ATS sweep covering boards found here
        extra = q / "ats-companies.txt"
        have = set(extra.read_text(encoding="utf-8").split("\n")) if extra.exists() else set()
        lines = sorted({f"{k} {s}" for _c, k, s in boards} - have)
        if lines:
            with extra.open("a", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
    except OSError:
        pass
    if good:
        if alloc_fn is None:
            from task_ids import allocate_task_ids as alloc_fn  # noqa: N813
        n = alloc_fn(1)[0]
        d = Path(home) / f"T-{n}-source-roles-ats-probe-{when.strftime('%m%d-%H%M')}"
        (d / "evidence").mkdir(parents=True, exist_ok=True)
        with (d / "evidence" / "roles.tsv").open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh, delimiter="\t", lineterminator="\n")
            w.writerow(["company", "title", "location", "url", "source"])
            for r in good:
                w.writerow([r["company"], r["title"], r["location"], r["url"], r["source"]])
        (d / "RESULT.md").write_text(
            f"STATUS: SUCCESS\n\nATS probe {stamp(when)}: {len(boards)} company boards, {postings} postings, "
            f"{len(fit)} fit (senior+, US remote, pay >= $170K when listed, no degree, no intro video), "
            f"{len(good)} apply_stager-eligible roles in evidence/roles.tsv. Script-only, no apply.\n", encoding="utf-8")
        out["folder"] = d.name
        try:
            if stage_fn is None:
                import apply_stager as a
                stage_fn = lambda: a.maybe_stage(q, force=True)  # noqa: E731
            res = stage_fn() or {}
            out["stager"] = f"{res.get('action')} {res.get('reason', '')} ids={','.join(res.get('staged', []))}"
        except Exception as error:  # noqa: BLE001
            out["stager"] = f"error {type(error).__name__}: {error}"
    return out


def src_hn_buying(get=http_json) -> list[dict]:
    since = int(time.time()) - 7 * 86400
    out = []
    for q in ('"looking for a developer"', '"I will pay"', '"looking to hire"', '"need a developer"',
              '"paid gig"', '"will pay for"'):
        url = ("https://hn.algolia.com/api/v1/search_by_date?tags=comment&hitsPerPage=50"
               f"&numericFilters=created_at_i>{since}&query={urllib.parse.quote(q)}")
        for hit in get(url).get("hits", []):
            text = html.unescape(re.sub(r"<[^>]+>", " ", hit.get("comment_text") or ""))
            if not is_real_buying_signal(text):
                continue
            out.append(cand("hn-buying", "buying", text[:90], f"https://news.ycombinator.com/item?id={hit.get('objectID')}",
                            text, "", "revenue", 1.2))
    return out


REDDIT_BLOCKED_REASON = "reddit-blocked"
REDDIT_REST_SEC = 24 * 3600
REDDIT_SUBS = ("forhire", "Supabase", "lovable", "nocode")


class RedditBlocked(Exception):
    """No Reddit feed could be fetched."""


def src_reddit_buying(get_raw=http_get) -> list[dict]:
    out = []
    errors = 0
    for sub in REDDIT_SUBS:
        try:
            raw = get_raw(f"https://www.reddit.com/r/{sub}/new/.rss?limit=50", "application/atom+xml")
        except OSError:
            errors += 1
            continue
        for title, link, desc in _rss_items(raw):
            blob = f"{title} {desc}"
            if sub == "forhire" and not re.search(r"\[hiring\]", title, re.I):
                continue
            if not is_real_buying_signal(blob):
                continue
            out.append(cand(f"reddit-{sub.lower()}", "buying", title, link, desc, "", "revenue", 1.3))
    if errors == len(REDDIT_SUBS):
        raise RedditBlocked
    return out


def _gh(args: list[str], runner=None):
    if runner:
        return json.loads(runner(args) or "[]")
    env = dict(os.environ)
    env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + env.get("PATH", "")
    proc = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=40, env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"gh: {(proc.stderr or '').strip()[:100]}")
    return json.loads(proc.stdout or "[]")


def src_github_bounties(runner=None) -> list[dict]:
    since = (now_et() - dt.timedelta(days=14)).date().isoformat()
    data = _gh(["search", "issues", "--label", "bounty", "--state", "open", "--created", f">={since}",
                "--limit", "40", "--json", "title,url,repository,body"], runner)
    out = []
    for it in data:
        blob = f"{it.get('title')} {it.get('body') or ''}"
        if not re.search(r"\b(swift|ios|react|next\.?js|typescript|supabase|python|node)\b", blob, re.I):
            continue
        if not is_real_bounty(it.get("title") or "", it.get("body") or "",
                              (it.get("repository") or {}).get("nameWithOwner", "")):
            continue
        out.append(cand("github-bounty", "buying", it.get("title") or "", it.get("url") or "",
                        (it.get("body") or "")[:300], (it.get("repository") or {}).get("nameWithOwner", ""), "revenue", 0.8))
    return out


OWN_REPOS = ("rodneyg/SafeDose", "rodneyg/vouch", "rodneyg/ScreenHawk", "rodneyg/Phantom",
             "rodneyg/TempleToss", "rodneyg/SeenClearly", "rodneyg/reddit-analytics")
BOT_RE = re.compile(r"bot|dependabot|renovate|github-actions|vercel|copilot", re.I)


def src_user_issues(runner=None) -> list[dict]:
    out = []
    for repo in OWN_REPOS:
        data = _gh(["issue", "list", "-R", repo, "--state", "open", "--limit", "30",
                    "--json", "number,title,url,author,createdAt"], runner)
        for it in data:
            login = ((it.get("author") or {}).get("login") or "")
            if not login or login.lower() == "rodneyg" or BOT_RE.search(login):
                continue
            out.append(cand("user-issue", "product", f"{repo.split('/')[1]}#{it.get('number')}: {it.get('title')}",
                            it.get("url") or "", f"opened by outside user {login}", repo, "product", 1.5))
    return out


class VouchStatsPaused(RuntimeError):
    """A known Vercel outage prevented the stats fetch."""


def src_vouch_dropoff(queue: Path, fetch=None) -> list[dict]:
    try:
        vs, problem = funnels.vouch_stats(queue, fetch=fetch)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"vouch stats: {exc}")
    if problem == funnels.VOUCH_PAUSE_REASON:
        raise VouchStatsPaused(problem)
    if not vs:
        raise RuntimeError(problem or "vouch stats unavailable")
    ev = vs.get("events") or {}
    visits = int((ev.get("site_visit_landing") or {}).get("last7Days") or 0)
    clicks = int((ev.get("install_click") or {}).get("last7Days") or 0) + int((ev.get("landing_store_click") or {}).get("last7Days") or 0)
    week = now_et().strftime("%G-W%V")
    if visits >= 20 and clicks / max(visits, 1) < 0.05:
        return [cand("vouch-usage", "product",
                     f"Vouch landing: {visits} visits, {clicks} install clicks in 7 days ({week})",
                     f"https://vouch.exampleowner.com/?signal=landing-dropoff-{week}",
                     "Real usage signal from /api/admin/stats. Ship one small landing change that makes the install "
                     "button the first visible action, behind the existing experiment record if one covers it.",
                     "", "product", 1.4)]
    return []


def src_distribution_gaps(queue: Path) -> list[dict]:
    q = Path(queue)
    try:
        text = (q / "distribution-channels-50.md").read_text(encoding="utf-8")
    except OSError:
        return []
    urls = re.findall(r"^\d+\.\s+(https?://\S+)", text, re.M)
    try:
        import funnels
        rows = funnels.read_tsv(q / "distribution-log.tsv")
    except Exception:  # noqa: BLE001
        rows = []
    logged = " ".join((r.get("channel", "") + " " + r.get("live_url", "") + " " + r.get("notes", "")).lower()
                      for r in rows if "vouch" in (r.get("product", "") or "").lower())
    out = []
    for url in urls:
        host = urllib.parse.urlparse(url).netloc.replace("www.", "")
        name = host.split(".")[0]
        if name in {"reddit", "news", "producthunt"}:
            continue  # handled by approval-gated launch work
        if host in logged or name in logged:
            continue
        out.append(cand("launch-list", "distribution", f"Vouch on {host}", url,
                        "Vouch is the only product with measured installs (Funnels tab).", host, "distribution", 0.9))
    return out


# ---------------------------------------------------------------------------
# Nov 21 2026 t1100u: sources that actually refill the queue
# ---------------------------------------------------------------------------
HUNT_NEG_RE = re.compile(
    r"(exclud|duplicate|expired|no longer|absent|not listed|404|stale|already in|already queued|"
    r"insufficient|alternate|prior outreach|prior screening|records prior|ineligible|not eligible|uk based|non-us|skipp|do not apply|closed)", re.I)
HUNT_LINK_RE = re.compile(r"\[([^\]]{2,120})\]\((https?://[^)\s]+)\)")
HUNT_URL_RE = re.compile(r"https?://[^\s)>\]]+")
HUNT_SKIP_HOST = ("docs.google.com", "drive.google.com", "github.com/rodneyg/", "localhost")
HUNT_DISCUSSION_RE = re.compile(
    r"(already|recorded|examined|curated|discovery source|feed\b|\bapi\b|checked|searched|returned|"
    r"redirect|no new|not a claim|verification|dedupe|lists vouch)", re.I)
HUNT_ROLE_URL_RE = re.compile(
    r"(greenhouse\.io/[^/]+/jobs/\d+|jobs\.lever\.co/[^/]+/[0-9a-f-]{8,}|jobs\.ashbyhq\.com/[^/]+/[0-9a-f-]{8,}|"
    r"myworkdayjobs\.com/.+/job/|workable\.com/.+/j/|news\.ycombinator\.com/item\?id=\d+|"
    r"working-nomads\.com/jobs/|weworkremotely\.com/remote-jobs/|remoteok\.com/remote-jobs/|"
    r"wellfound\.com/jobs/|linkedin\.com/jobs/view/)", re.I)
HUNT_THREAD_URL_RE = re.compile(r"(github\.com/[^/]+/[^/]+/(issues|pull)/\d+|news\.ycombinator\.com/item\?id=\d+)", re.I)
HUNT_MAX_AGE_H = 36.0
HUNT_GENERIC_TITLES = {"url", "purpose", "source", "posting", "link", "repository", "thread", "ask hn thread", "role"}
HUNT_REJECT_CTX_RE = re.compile(
    r"(reject|not a (product )?candidate|do not (use|promote|stage)|competitor signal|false positive|not evidence)",
    re.I,
)
HUNT_PRODUCT_AFFIRM_RE = re.compile(
    r"(product (?:fix|gap|bug|improvement|candidate)|feature (?:gap|request)|ux|drop-?off|conversion|"
    r"failing ci|test gap|open issue|pull request|customer (?:bug|report))",
    re.I,
)


def _hunt_rejected_urls(*texts: str) -> set[str]:
    urls = set()
    for blob in texts:
        for line in (blob or "").splitlines():
            if HUNT_REJECT_CTX_RE.search(line):
                for u in HUNT_URL_RE.findall(line):
                    urls.add(u.rstrip(".,;`'"))
    return urls



def _hunt_stream(name: str) -> str:
    for s in ("jobs", "distribution", "product", "opportunity", "revenue"):
        if f"pipeline-ahead-{s}" in name:
            return s
    return ""


def src_hunt_evidence(queue: Path, home: Path | None = None, now=None) -> list[dict]:
    """Turn pipeline-ahead hunt output into candidates.

    Root cause (Nov 21 2026): hunts found real items (2 to 9 per run) but their task
    isolation rule forbids writing next-queue, so every hunt reported 'Tickets staged: 0' and the
    findings sat in evidence/*.md. This reads finished, verified hunts and hands the live items
    to the normal dedupe/spec/stage path. Zero AI calls.
    """
    home = Path(home) if home else Path.home()
    when = now_et(now)
    out: list[dict] = []
    try:
        folders = sorted(home.glob("T-*-pipeline-ahead-*"))
    except OSError:
        return out
    for folder in folders:
        stream = _hunt_stream(folder.name)
        if not stream:
            continue
        try:
            result = (folder / "RESULT.md").read_text(encoding="utf-8", errors="replace")
            age_h = (when.timestamp() - (folder / "RESULT.md").stat().st_mtime) / 3600.0
        except OSError:
            continue
        if not result.startswith("STATUS: SUCCESS") or age_h > HUNT_MAX_AGE_H:
            continue
        ev_files = sorted((folder / "evidence").glob("*.md"))
        ev_texts = []
        for ev in ev_files:
            try:
                ev_texts.append(ev.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                ev_texts.append("")
        rejected = _hunt_rejected_urls(result, *ev_texts)
        for ev, text in zip(ev_files, ev_texts):
            if not text:
                continue
            for line in text.splitlines():
                s = line.strip()
                if not re.match(r"^(\d+\.|[-*])\s", s) or HUNT_NEG_RE.search(s) or HUNT_DISCUSSION_RE.search(s):
                    continue
                links = HUNT_LINK_RE.findall(s) or [(re.sub(r"https?://\S+", "", s)[:80], u) for u in HUNT_URL_RE.findall(s)]
                if not links:
                    continue
                title, url = links[0]
                url = url.rstrip(".,;`'\"")
                if any(h in url for h in HUNT_SKIP_HOST):
                    continue
                if url in rejected:
                    continue
                if stream == "product" and not HUNT_PRODUCT_AFFIRM_RE.search(s):
                    continue
                # Only concrete, actionable targets: a specific posting, issue, PR, or thread.
                if stream in ("jobs", "opportunity"):
                    if not HUNT_ROLE_URL_RE.search(url):
                        continue
                elif not HUNT_THREAD_URL_RE.search(url) or (stream == "distribution" and "github.com" not in url):
                    continue
                if (len(re.sub(r"[^A-Za-z]", "", title)) < 4 or title.strip().lower() in HUNT_GENERIC_TITLES
                        or not re.match(r"[A-Za-z]", title.strip()) or title.strip().lower().startswith("source")):
                    parts = [x for x in re.split(r"[/?=.]+", urllib.parse.urlparse(url).path) if x]
                    host = urllib.parse.urlparse(url).netloc.replace("www.", "").split(".")[0]
                    title = f"{host} {' '.join(parts[:2])}"[:80].strip()
                detail = re.sub(r"\s+", " ", re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s))[:480]
                company = re.split(r"[,:|(]", re.sub(r"^(\d+\.|[-*])\s*", "", title))[0].strip()
                if stream in ("jobs", "opportunity"):
                    kind, st = "role", "jobs"
                elif stream == "distribution":
                    kind, st = "helpful", "distribution"
                else:
                    kind, st = "product", "product"
                out.append(cand(f"hunt-{stream}", kind, title or url, url, detail, company, st, 1.6))
    return out


def src_own_issues(queue: Path, runner=None) -> list[dict]:
    """Open issues on every live product repo in products.tsv (any author, including Rodney's own)."""
    out = []
    for repo, name in product_repos(queue):
        data = _gh(["issue", "list", "-R", repo, "--state", "open", "--limit", "30",
                    "--json", "number,title,url,author,labels"], runner)
        for it in data:
            login = ((it.get("author") or {}).get("login") or "")
            if BOT_RE.search(login) and login.lower() != "rodneyg":
                continue
            out.append(cand("own-issue", "product", f"{repo.split('/')[1]}#{it.get('number')}: {it.get('title')}",
                            it.get("url") or "", f"open issue on {name} by {login or 'unknown'}", repo, "product", 1.7))
    return out


def product_repos(queue: Path) -> list[tuple[str, str]]:
    rows = []
    try:
        with (Path(queue) / "products.tsv").open(encoding="utf-8") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                if (r.get("loop") or "").strip().lower() == "yes" and (r.get("repo") or "").strip():
                    rows.append((r["repo"].strip(), r.get("name") or r["repo"]))
    except OSError:
        pass
    return sorted(set(rows))


def src_product_health(queue: Path, runner=None) -> list[dict]:
    """Evidence-based product test/fix work: failing main CI, or a live product with no CI at all."""
    out = []
    for repo, name in product_repos(queue):
        branch = "main"
        try:
            runs = _gh(["run", "list", "-R", repo, "-b", branch, "--limit", "1",
                        "--json", "conclusion,status,databaseId,url,displayTitle,workflowName"], runner)
        except RuntimeError:
            runs = []
        if runs and runs[0].get("conclusion") == "failure":
            r = runs[0]
            out.append(cand("product-health", "product",
                            f"{name}: main CI failing ({r.get('workflowName')}) run {r.get('databaseId')}",
                            r.get("url") or f"https://github.com/{repo}/actions",
                            f"Latest {branch} run failed: {r.get('displayTitle')}. Reproduce locally, fix, one PR.",
                            repo, "product", 2.2))
        elif not runs:
            try:
                wf = _gh(["workflow", "list", "-R", repo, "--json", "name"], runner)
            except RuntimeError:
                wf = None
            if wf == []:
                out.append(cand("product-health", "product", f"{name}: no CI workflow on {branch}",
                                f"https://github.com/{repo}/actions?missing-ci",
                                "No GitHub Actions workflow exists. Add a minimal build and test workflow that "
                                "passes today, in one PR. Skip if the repo has no build or tests.",
                                repo, "product", 1.3))
    return out


SOURCES = {
    "hn-hiring": ("jobs", lambda q: src_hn_hiring()),
    "remotive": ("jobs", lambda q: src_remotive()),
    "remoteok": ("jobs", lambda q: src_remoteok()),
    "weworkremotely": ("jobs", lambda q: src_wwr()),
    "jobicy": ("jobs", lambda q: src_jobicy()),
    "himalayas": ("jobs", lambda q: src_himalayas()),
    "working-nomads": ("jobs", lambda q: src_working_nomads()),
    "hn-buying": ("revenue", lambda q: src_hn_buying()),
    "reddit-buying": ("revenue", lambda q: src_reddit_buying()),
    "github-bounty": ("revenue", lambda q: src_github_bounties()),
    "user-issue": ("product", lambda q: src_user_issues()),
    "vouch-usage": ("product", lambda q: src_vouch_dropoff(q)),
    "launch-list": ("distribution", lambda q: src_distribution_gaps(q)),
    "hunt-evidence": ("hunts", lambda q: src_hunt_evidence(q)),
    "own-issues": ("product", lambda q: src_own_issues(q)),
    "product-health": ("product", lambda q: src_product_health(q)),
}


# ---------------------------------------------------------------------------
# Dedupe and source health
# ---------------------------------------------------------------------------
def seen_path(queue: Path) -> Path:
    return Path(queue) / "funnels" / "discovery-seen.tsv"


def load_seen(queue: Path) -> set[str]:
    keys: set[str] = set()
    try:
        for line in seen_path(queue).read_text(encoding="utf-8").splitlines()[1:]:
            cols = line.split("\t")
            if len(cols) >= 4:
                keys.add(cols[2])
                keys.add(norm_url(cols[3]))
    except OSError:
        pass
    return keys


def history_text(queue: Path, home: Path) -> str:
    """URLs and names already known to the system (jobs snapshot, tasks, opportunities, backlog)."""
    q = Path(queue)
    parts = []
    for rel in ("funnels/inputs/jobs.csv", "TASKS.tsv", "opportunities-seen.tsv",
                "handoffs/screen-apply-backlog-1120.tsv", "experiments.tsv", "handoffs/sent.tsv"):
        try:
            parts.append((q / rel).read_text(encoding="utf-8", errors="replace").lower())
        except OSError:
            pass
    for root in (q / "next-queue", q / "ready", q / "done", home):
        try:
            for entry in root.iterdir():
                if entry.name.startswith("T-"):
                    parts.append(entry.name.lower())
                    task = entry / "TASK.md"
                    if task.is_file() and root != home:
                        parts.append(task.read_text(encoding="utf-8", errors="replace")[:3000].lower())
        except OSError:
            continue
    return "\n".join(parts)


def dedupe(cands: list[dict], seen: set[str], history: str) -> list[dict]:
    out, local = [], set()
    for c in cands:
        u = norm_url(c["url"])
        if not u or u in seen or u in local:
            continue
        if excluded(c["title"] + " " + c["company"] + " " + c["detail"][:200]):
            continue
        if u in history:
            continue
        if c["kind"] == "role" and c["company"] and len(c["company"]) > 3 and \
                re.search(rf"(^|\n|,){re.escape(c['company'].lower())},", history):
            continue  # company already in the Jobs Sheet
        local.add(u)
        out.append(c)
    return out


def health_path(queue: Path) -> Path:
    return Path(queue) / "dispatch" / "discovery-sources.json"


def load_health(queue: Path) -> dict:
    try:
        return json.loads(health_path(queue).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_health(queue: Path, health: dict) -> None:
    p = health_path(queue)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(health, indent=1) + "\n", encoding="utf-8")


COMPANY_COUNTS: dict = {}   # apply_guard applied counts, refreshed by gather()
LAST_RAW_COMPANIES: list = []   # every company seen on a jobs feed in the latest gather()
LAST_YIELD_ROWS: list = []   # per-source rows from the latest gather(), written by run()
REST_BASE_SEC = 45 * 60   # first rest after EXHAUSTED_AFTER empty runs; doubles per further empty run up to REST_SEC


def rest_sec(h: dict, name: str = "") -> int:
    """Exponential rest (Nov 22 2026): a flat 6 h rest hid new items, e.g. hunt-evidence had 23 new
    candidates and github-bounty 2 while both sat in 'exhausted (resting)'.
    Static feeds with consecutive_empty >= 10 wake at most once per 7 days unless inputs or
    EXPAND_RULES_VERSION change (queue-owner request 2026-11-24)."""
    empty = int(h.get("consecutive_empty") or 0)
    if name in STATIC_PARK_SOURCES and empty >= STATIC_PARK_AFTER:
        return STATIC_PARK_SEC
    extra = max(0, empty - EXHAUSTED_AFTER)
    return int(min(REST_SEC, REST_BASE_SEC * (2 ** extra)))


def input_epoch(name: str, queue: Path, home: Path) -> float:
    """Newest mtime of a local source's inputs, so a source rests only while its inputs are unchanged."""
    q, newest = Path(queue), 0.0
    try:
        if name == "hunt-evidence":
            for d in Path(home).glob("T-*-pipeline-ahead-*"):
                try:
                    newest = max(newest, (d / "RESULT.md").stat().st_mtime)
                except OSError:
                    continue
        elif name == "launch-list":
            for rel in ("distribution-channels-50.md", "distribution-log.tsv"):
                try:
                    newest = max(newest, (q / rel).stat().st_mtime)
                except OSError:
                    continue
    except OSError:
        pass
    return newest


def resting(h: dict, now_epoch: float, inputs_changed: bool = False, name: str = "",
           rules_bumped: bool = False) -> bool:
    elapsed = now_epoch - float(h.get("last_run_epoch") or 0)
    if h.get("reason") == REDDIT_BLOCKED_REASON:
        return elapsed < REDDIT_REST_SEC
    if inputs_changed or rules_bumped:
        return False
    return int(h.get("consecutive_empty") or 0) >= EXHAUSTED_AFTER and \
        elapsed < rest_sec(h, name)


def dedupe_reasons(cands: list[dict], seen: set[str], history: str) -> tuple[list[dict], dict]:
    """dedupe() plus a count of why each candidate was dropped (strategy rejections)."""
    out, local, why = [], set(), {}

    def drop(r):
        why[r] = why.get(r, 0) + 1
    for c in cands:
        u = norm_url(c["url"])
        if not u:
            drop("no url"); continue
        if u in seen or u in local:
            drop("already seen"); continue
        if excluded(c["title"] + " " + c["company"] + " " + c["detail"][:200]):
            drop("excluded company"); continue
        if u in history:
            drop("already in history"); continue
        # Nov 23 2026 (t1166u): one earlier application used to drop every role at the company, while
        # apply_stager allows 2 per company. Same rule now: drop only at the apply_guard cap, counting
        # every usage source (export, live snapshot, sent.tsv).
        if c["kind"] == "role" and c["company"] and len(c["company"]) > 3 and \
                company_cap_reached(c["company"], COMPANY_COUNTS, url=c.get("url") or "",
                                    role=c.get("title") or ""):
            drop("company at 2-application cap"); continue
        r = role_filter_reason(c)
        if r:
            drop(r); continue
        local.add(u)
        out.append(c)
    return out, why


def record_source_yield(queue: Path, rows: list[tuple]) -> None:
    """One row per source run in funnels/opportunity-yield.tsv (family 'expand', zero runs included)."""
    if not rows:
        return
    p = Path(queue) / "funnels" / "opportunity-yield.tsv"
    header = "when_et\tepoch\tfamily\tarm\tfetched\tnew\tqualified\tsecs\terror\tstrategy\tdup\treasons\n"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        fresh = not p.exists()
        with p.open("a", encoding="utf-8") as fh:
            if fresh:
                fh.write(header)
            for when, ep, name, fetched, new, secs, err, dup, reasons in rows:
                sid = "DS-EXP-" + re.sub(r"[^A-Z0-9]+", "-", name.upper()).strip("-")
                rs = ";".join(f"{k}:{v}" for k, v in sorted(reasons.items()))
                fh.write(f"{when}\t{int(ep)}\texpand\texpand|{name}\t{fetched}\t{new}\t{new}\t{secs:.1f}\t"
                         f"{(err or '')[:80]}\t{sid}\t{dup}\t{rs}\n")
    except OSError:
        pass


def gather(queue: Path, home: Path, sources: dict | None = None, now=None,
           force: bool = False) -> tuple[list[dict], dict]:
    q = Path(queue)
    sources = sources or SOURCES
    when = now_et(now)
    health = load_health(q)
    seen = load_seen(q)
    history = history_text(q, home)
    COMPANY_COUNTS.clear()
    COMPANY_COUNTS.update(applied_company_counts(queue=q))
    LAST_RAW_COMPANIES[:] = []
    fresh: list[dict] = []
    yield_rows: list[tuple] = []
    for name, (stream, fn) in sources.items():
        h = health.setdefault(name, {"stream": stream})
        pause_flag = name == "vouch-usage" and funnels.vouch_pause_flag_set(q)
        was_paused = name == "vouch-usage" and h.get("reason") == funnels.VOUCH_PAUSE_REASON
        changed = input_epoch(name, q, home) > float(h.get("last_run_epoch") or 0) > 0
        rules_bumped = health.get("rules_version") != EXPAND_RULES_VERSION
        if not (force or pause_flag or was_paused) and resting(
            h, when.timestamp(), inputs_changed=changed, name=name, rules_bumped=rules_bumped
        ):
            if h.get("reason") != REDDIT_BLOCKED_REASON:
                h["status"] = "exhausted (resting)"
            continue
        h.pop("reason", None)
        try:
            if pause_flag:
                raise VouchStatsPaused(funnels.VOUCH_PAUSE_REASON)
            t0 = time.time()
            raw = fn(q)
            if stream == "jobs":
                LAST_RAW_COMPANIES.extend(c.get("company") or "" for c in raw)
            new, why = dedupe_reasons(raw, seen, history)
            h.update({"status": "ok", "fetched": len(raw), "new": len(new), "error": "", "rejections": why})
            yield_rows.append((stamp(when), when.timestamp(), name, len(raw), len(new), time.time() - t0, "",
                               why.get("already seen", 0) + why.get("already in history", 0), why))
            h["consecutive_empty"] = 0 if new else int(h.get("consecutive_empty") or 0) + 1
            if h["consecutive_empty"] >= EXHAUSTED_AFTER:
                h["status"] = "exhausted"
            fresh.extend(new)
            for c in new:
                seen.add(norm_url(c["url"]))
        except RedditBlocked:
            h.update({"status": "resting", "reason": REDDIT_BLOCKED_REASON, "error": "",
                      "fetched": 0, "new": 0, "consecutive_empty": 0})
        except VouchStatsPaused as exc:
            h.update(status="resting", reason=str(exc), error="", fetched=0, new=0, consecutive_empty=0)
        except Exception as exc:  # noqa: BLE001
            h.update({"status": "error", "error": f"{type(exc).__name__}: {str(exc)[:120]}", "fetched": 0, "new": 0})
            yield_rows.append((stamp(when), when.timestamp(), name, 0, 0, 0.0, h["error"], 0, {}))
        h["last_run"] = stamp(when)
        h["last_run_epoch"] = when.timestamp()
        h["stream"] = stream
    LAST_YIELD_ROWS[:] = yield_rows
    health["rules_version"] = EXPAND_RULES_VERSION
    return fresh, health


# ---------------------------------------------------------------------------
# Tickets (natural, independently shippable pieces, concrete VERIFY.sh)
# ---------------------------------------------------------------------------
NO_DASH_CHECK = ("if LC_ALL=C grep -q -e $'\\xe2\\x80\\x93' -e $'\\xe2\\x80\\x94' \"$f\"; then "
                 "echo 'em or en dash in draft'; exit 1; fi\n")


def _verify_roles(urls: list[str]) -> str:
    lines = ["#!/bin/bash", "set -euo pipefail", "f=evidence/roles.tsv", "test -s \"$f\"",
             "head -1 \"$f\" | grep -q $'url\\tdecision\\treason'"]
    for u in urls:
        lines.append(f"grep -F -- {json.dumps(u)} \"$f\" | grep -Eq $'\\t(fit|skip)\\t.+'")
    lines += ["test -f RESULT.md && grep -q '^STATUS:' RESULT.md", ""]
    return "\n".join(lines)


def _verify_draft(url: str) -> str:
    return ("#!/bin/bash\nset -euo pipefail\nf=evidence/draft.md\ntest -s \"$f\"\n"
            f"grep -qF -- {json.dumps(url)} \"$f\"\n"
            "grep -Eq '^Decision: (reply|skip)' \"$f\"\n"
            "test \"$(wc -c < \"$f\")\" -le 2500\n"
            + NO_DASH_CHECK +
            "test -f RESULT.md && grep -q '^STATUS:' RESULT.md\n")


def _verify_product(url: str) -> str:
    return ("#!/bin/bash\nset -euo pipefail\nf=evidence/fix.md\ntest -s \"$f\"\n"
            f"grep -qF -- {json.dumps(url)} \"$f\"\n"
            "grep -Eq 'https://github.com/rodneyg/[^ ]+/pull/[0-9]+|^Not reproducible:|^Blocked:' \"$f\"\n"
            "test -f RESULT.md && grep -q '^STATUS:' RESULT.md\n")


def _verify_distribution(url: str) -> str:
    return ("#!/bin/bash\nset -euo pipefail\nf=evidence/submission.md\ntest -s \"$f\"\n"
            f"grep -qF -- {json.dumps(url)} \"$f\"\n"
            "grep -Eq '^(Live URL|Confirmation|Blocked): .+' \"$f\"\n"
            "test -f RESULT.md && grep -q '^STATUS:' RESULT.md\n")


def _slug(text: str, n: int = 40) -> str:
    # Strip again after the cut: a trailing "-" broke dispatch_pass TASK_NAME (Nov 21 2026 idle lane).
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:n].strip("-")


def build_specs(cands: list[dict], weights: dict | None = None, limit: int = MAX_STAGE_PER_RUN) -> list[dict]:
    import overnight_topup as ot
    weights = weights or {}
    roles = [c for c in cands if c["kind"] == "role"]
    others = [c for c in cands if c["kind"] != "role"]
    specs = []
    for i in range(0, len(roles), ROLES_PER_TICKET):
        batch = roles[i:i + ROLES_PER_TICKET]
        src = batch[0]["source"]
        listing = "\n".join(f"- {c['title']} | {c['url']} | {c['detail'][:160]}" for c in batch)
        spec = ot._spec(
            slug=_slug(f"expand-roles-{src}-{batch[0]['company'] or i}"),
            title=f"Screen {len(batch)} new {src} roles and add fits to the apply backlog (do not apply)",
            purpose="Keep job discovery ahead of applications after the usual boards ran dry.",
            outcome="evidence/roles.tsv with header url, decision, reason and one row per listed role (fit or skip). "
                    "Fits appended to ~/agent-queue/handoffs/screen-apply-backlog-1120.tsv under flock.",
            verify="VERIFY.sh checks every listed URL has a fit or skip row with a reason.",
            estimate=20, keys=[f"expand:{norm_url(c['url'])}" for c in batch], source=f"discover_expand.{src}",
            extra=f"Workstream: jobs.\nRoles:\n{listing}\n\nFit means US-remote, senior or staff mobile, AI, or full-stack, "
                  "not an excluded or past employer (playbooks/apply-exclusions.txt, candidate/base.txt). "
                  "Listed pay must be at least $170K when shown. Skip a role that requires a degree or an intro video. "
                  "Skip active-interview companies (Company-04, Company-01, Company-02, Company-03, Company-05, Company-06, Company-07, Company-08, Company-09 Studios, Company-10, Company-11, Company-12 (the employer only, not listings attributed via Company-12), Company-13, and Company-15). Never apply to Company-16. "
                  "Open each posting with curl or a public page only. Do not apply. Do not open Rodney's signed-in Chrome.",
            category="source", area="Jobs", value="B", score=2.6 * float(weights.get("jobs", 1.0)), kind="system",
        )
        spec["verify"] = _verify_roles([c["url"] for c in batch])
        spec["stream"] = "jobs"
        specs.append(spec)
    for c in sorted(others, key=lambda x: -x["score"]):
        stream = c["stream"]
        w = float(weights.get(stream, 1.0))
        if c["kind"] == "buying":
            spec = ot._spec(
                slug=_slug(f"expand-buying-{c['source']}-{c['title']}"),
                title=f"Draft a reply to a buying signal: {c['title'][:70]}",
                purpose="Revenue starts from buyer evidence: a public ask to hire or pay.",
                outcome="evidence/draft.md with the thread URL, a Decision: reply or skip line with the reason, and "
                        "(if reply) a short, specific, helpful reply under 900 characters. Do not post.",
                verify="VERIFY.sh checks the URL, the Decision line, length, and no em or en dashes.",
                estimate=15, keys=[f"expand:{norm_url(c['url'])}"], source=f"discover_expand.{c['source']}",
                extra=f"Workstream: revenue.\nThread: {c['url']}\nSignal: {c['detail'][:400]}\n\n"
                      "Skip if it is not a real buyer, is older than 7 days, is already answered well, or would break "
                      "the community's self-promotion rules. A reply draft is queued for Rodney's approval, never posted "
                      "by an agent. Append the URL and decision to ~/agent-queue/handoffs/buying-signal-drafts.tsv.",
                category="draft", area="Revenue", value="A", score=3.0 * w, kind="system",
            )
            spec["verify"] = _verify_draft(c["url"])
        elif c["kind"] == "helpful":
            spec = ot._spec(
                slug=_slug(f"expand-help-{c['title']}"),
                title=f"Draft a helpful contribution: {c['title'][:70]}",
                purpose="Distribution through real help on open issues and threads, which has measured outcomes.",
                outcome="evidence/draft.md with the URL, a Decision: reply or skip line with the reason, and "
                        "(if reply) a specific, useful draft under 900 characters or a tested patch outline. Do not post.",
                verify="VERIFY.sh checks the URL, the Decision line, length, and no em or en dashes.",
                estimate=20, keys=[f"expand:{norm_url(c['url'])}"], source=f"discover_expand.{c['source']}",
                extra=f"Workstream: distribution.\nTarget: {c['url']}\nContext: {c['detail'][:400]}\n\n"
                      "Read the thread first. Skip if it is answered, stale, or promotional replies are unwelcome. "
                      "A reply draft is queued for Rodney's approval, never posted by an agent.",
                category="draft", area="Distribution", value="B", score=2.2 * w, kind="system",
            )
            spec["verify"] = _verify_draft(c["url"])
        elif c["kind"] == "product":
            spec = ot._spec(
                slug=_slug(f"expand-product-{c['title']}"),
                title=f"Act on a real user signal: {c['title'][:80]}",
                purpose="Product work should follow actual users, not task volume.",
                outcome="evidence/fix.md with the signal URL and either an opened PR URL, 'Not reproducible:' with "
                        "steps tried, or 'Blocked:' with the reason.",
                verify="VERIFY.sh checks the URL and a PR link or a Not reproducible / Blocked line.",
                estimate=30, keys=[f"expand:{norm_url(c['url'])}"], source=f"discover_expand.{c['source']}",
                extra=f"Workstream: product.\nSignal: {c['url']}\n{c['detail']}\n\nOne small PR in the mandatory PR "
                      "format. Run the repo's tests. Do not merge from this ticket.",
                category="code", area="Product", value="A", score=3.0 * w, kind="pr",
            )
            spec["verify"] = _verify_product(c["url"])
        else:
            spec = ot._spec(
                slug=_slug(f"expand-dist-{c['company']}"),
                title=f"Submit Vouch to {c['company']} if it needs no account; else log Blocked",
                purpose="Distribution for the one product with measured installs.",
                outcome="evidence/submission.md with the channel URL and a Live URL, Confirmation, or Blocked line, plus "
                        "a Distribution Log row via tools/distribution_log.py.",
                verify="VERIFY.sh checks the channel URL and a Live URL / Confirmation / Blocked line.",
                estimate=20, keys=[f"expand:{norm_url(c['url'])}"], source=f"discover_expand.{c['source']}",
                extra=f"Workstream: distribution.\nChannel: {c['url']}\nRespect the site's rules. If it needs an "
                      "account, a login, payment, or a captcha, stop and write Blocked: with the reason. No new accounts.",
                category="submission", area="Distribution", value="B", score=2.4 * w, kind="system",
            )
            spec["verify"] = _verify_distribution(c["url"])
        spec["stream"] = stream
        specs.append(spec)
    return interleave(specs, limit)


def interleave(specs: list[dict], limit: int) -> list[dict]:
    """Round-robin across streams (best score first in each) so one stream cannot take every slot."""
    by: dict[str, list[dict]] = {}
    for sp in sorted(specs, key=lambda x: -float(x.get("score") or 0)):
        by.setdefault(sp.get("stream", "other"), []).append(sp)
    order = sorted(by, key=lambda k: -float(by[k][0].get("score") or 0))
    out: list[dict] = []
    while len(out) < limit and any(by.values()):
        for k in order:
            if by[k] and len(out) < limit:
                out.append(by[k].pop(0))
    return out


def record_seen(queue: Path, staged: list[dict], specs_by_slug: dict, when=None) -> None:
    p = seen_path(queue)
    p.parent.mkdir(parents=True, exist_ok=True)
    new_file = not p.exists()
    with p.open("a", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        if new_file:
            fh.write(SEEN_HEADER)
        for s in staged:
            spec = specs_by_slug.get(s.get("slug")) or {}
            for key in spec.get("keys", []):
                url = key.split("expand:", 1)[-1]
                fh.write(f"{stamp(when)}\t{spec.get('source', '')}\t{key}\t{url}\t{s.get('id', '')}\n")


def load_weights(queue: Path) -> dict:
    try:
        data = json.loads((Path(queue) / "dispatch" / "funnel-weights.json").read_text(encoding="utf-8"))
        return data.get("weights") or {}
    except (OSError, ValueError):
        return {}


def run(queue: Path, home: Path | None = None, dry_run: bool = False, sources: dict | None = None,
        now=None, limit: int = MAX_STAGE_PER_RUN, log=None, force: bool = False, alloc_fn=None) -> dict:
    import overnight_topup as ot
    q = Path(queue)
    home = Path(home) if home else Path.home()
    when = now_et(now)
    if limit == MAX_STAGE_PER_RUN:
        try:
            import overnight_topup as ot_cov
            mins, _n = ot_cov.staged_minutes(q, when, home=home)
            cap = ot_cov.lane_capacity(q, None)
            if ot_cov.coverage_hours(mins, cap) < COVER_FLOOR_H:
                limit = MAX_STAGE_WHEN_SHORT
        except Exception:
            pass
    fresh, health = gather(q, home, sources=sources, now=when, force=force)
    specs = build_specs(fresh, load_weights(q), limit=limit)
    staged = []
    if specs:
        staged = ot.stage_specs(q, specs, want_minutes=sum(int(s["estimate"]) for s in specs),
                                log=log, dry_run=dry_run, when=when, max_jobs=limit, alloc_fn=alloc_fn)
    if not dry_run:
        record_source_yield(q, list(LAST_YIELD_ROWS))
        save_health(q, health)
        if staged:
            record_seen(q, staged, {s["slug"]: s for s in specs}, when)
    return {"when": stamp(when), "fresh": len(fresh), "specs": len(specs), "staged": [s["id"] for s in staged],
            "health": health}


# ---------------------------------------------------------------------------
# After-dispatch trigger (called by pipeline_ahead; never blocks dispatch)
# ---------------------------------------------------------------------------
def state_path(queue: Path) -> Path:
    return Path(queue) / "dispatch" / "discover-expand-state.json"


def should_run(queue: Path, depths: dict, now=None) -> tuple[bool, str]:
    when = now_et(now)
    if not (Path(queue) / "DISPATCH_ON").exists():
        return False, "dispatch is off (no DISPATCH_ON), so no background discovery"
    try:
        st = json.loads(state_path(queue).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    last = float(st.get("last_epoch") or 0)
    if last and when.timestamp() - last < COOLDOWN_SEC:
        return False, f"cooldown ({int((when.timestamp() - last) // 60)} min since last run)"
    short = [s for s, d in (depths or {}).items() if int((d or {}).get("shortfall_min") or 0) > 0]
    if not short:
        return False, "no stream below its measured depth target"
    return True, "short: " + ",".join(short)


def spawn_after_dispatch(queue: Path, depths: dict, now=None, popen=None) -> str:
    ok, why = should_run(queue, depths, now)
    if not ok:
        return f"skip ({why})"
    p = state_path(queue)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"last_epoch": now_et(now).timestamp(), "why": why, "when": stamp(now)}) + "\n",
                 encoding="utf-8")
    args = [sys.executable, str(TOOLS / "discover_expand.py"), "--queue", str(queue), "--after-dispatch"]
    logf = Path(queue) / "dispatch" / "discover-expand.log"
    if popen is not None:
        popen(args)
        return f"spawned ({why})"
    with logf.open("a", encoding="utf-8") as fh:
        subprocess.Popen(args, stdout=fh, stderr=fh, stdin=subprocess.DEVNULL, start_new_session=True)
    return f"spawned ({why})"


def audit_lines(health: dict) -> list[str]:
    out = []
    for name, h in sorted(health.items()):
        if not isinstance(h, dict):
            continue
        out.append(f"{name}\t{h.get('stream')}\t{h.get('status')}\tfetched={h.get('fetched')}\tnew={h.get('new')}\t"
                   f"empty_runs={h.get('consecutive_empty', 0)}\tlast={h.get('last_run')}\t{h.get('reason') or h.get('error') or ''}")
    return out


JOBS_SWEEP_LIMIT = 6   # tickets per hourly sweep (6 roles each), so one sweep cannot flood the lane


def jobs_sweep(queue: Path, home: Path | None = None, dry_run: bool = False, log=None, now=None,
               sources: dict | None = None, alloc_fn=None, probe_ats: bool = True, probe_get=None,
               stage_fn=None) -> dict:
    """Hourly job-board sweep (t1140u): US remote, pay >= $170K when listed, no degree, no intro video,
    active-interview companies excluded. Every jobs source runs each hour regardless of rest; the
    seen-forever dedupe keeps it from restaging anything."""
    src = sources or {k: v for k, v in SOURCES.items() if v[0] == "jobs"}
    res = run(queue, home=home, dry_run=dry_run, sources=src, now=now, limit=JOBS_SWEEP_LIMIT,
              log=log, force=True, alloc_fn=alloc_fn)
    probe = {}
    if probe_ats:
        t0 = time.time()
        try:
            probe = ats_probe(queue, home or Path.home(), list(LAST_RAW_COMPANIES), now=now, dry_run=dry_run,
                              alloc_fn=alloc_fn, get=probe_get or http_json, stage_fn=stage_fn)
        except Exception as error:  # noqa: BLE001
            probe = {"error": f"{type(error).__name__}: {error}", "boards": 0, "postings": 0, "eligible": 0,
                     "rejections": {}}
        if not dry_run:
            record_source_yield(queue, [(stamp(now_et(now)), now_et(now).timestamp(), "ats-probe",
                                         int(probe.get("postings") or 0), int(probe.get("eligible") or 0),
                                         time.time() - t0, probe.get("error", ""), 0, probe.get("rejections") or {})])
        if log:
            log("watchdog", "ats-probe", f"boards={probe.get('boards')} postings={probe.get('postings')} "
                f"fit={probe.get('fit')} eligible={probe.get('eligible')} folder={probe.get('folder') or 'none'} "
                f"stager={probe.get('stager') or 'none'} {probe.get('error', '')}")
    res["probe"] = {k: v for k, v in probe.items() if k != "roles"}
    res["probe_roles"] = probe.get("roles") or []
    summary = {"when": res["when"], "fresh": res["fresh"], "staged": res["staged"], "ats_probe": res["probe"],
               "sources": {k: {x: (res["health"].get(k) or {}).get(x) for x in ("fetched", "new", "rejections", "status", "error")}
                           for k in src}}
    if not dry_run:
        try:
            p = Path(queue) / "dispatch" / "job-board-sweep.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
        except OSError:
            pass
        if log:
            log("watchdog", "job-board-sweep",
                f"fresh={res['fresh']} staged={len(res['staged'])} ids={','.join(res['staged']) or 'none'}")
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--audit", action="store_true", help="print source health only")
    ap.add_argument("--after-dispatch", action="store_true")
    ap.add_argument("--force", action="store_true", help="ignore source rest periods")
    ap.add_argument("--limit", type=int, default=MAX_STAGE_PER_RUN)
    ap.add_argument("--jobs-sweep", action="store_true",
                    help="hourly job-board sweep: every jobs source, rest periods ignored (launchd job-board-sweep)")
    args = ap.parse_args(argv)
    q = Path(args.queue).expanduser()
    if args.audit:
        print("\n".join(audit_lines(load_health(q))) or "no runs yet")
        return 0
    lock = q / "dispatch" / "discover-expand.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("w") as lf:
        try:
            fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("discover_expand: another run holds the lock")
            return 0

        def log(task, event, detail):
            print(f"{task}\t{event}\t{detail}", flush=True)
            if not args.dry_run:
                try:
                    with (q / "events.log").open("a", encoding="utf-8") as fh:
                        fh.write(f"{now_et().strftime('%Y-%m-%d %H:%M:%S ET')}\t{task}\t{event}\t{detail}\n")
                except OSError:
                    pass

        if args.jobs_sweep:
            res = jobs_sweep(q, dry_run=args.dry_run, log=log)
        else:
            res = run(q, dry_run=args.dry_run, limit=args.limit, log=log, force=args.force)
    print(f"discover_expand: {res['when']} fresh={res['fresh']} specs={res['specs']} staged={res['staged']}")
    print("\n".join(audit_lines(res["health"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
