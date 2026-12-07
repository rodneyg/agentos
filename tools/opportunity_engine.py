#!/usr/bin/env python3
"""Grok-free opportunity discovery engine (t1102u, Nov 21 2026).

Why the old sources ran dry (diagnosed 9:30 AM ET Nov 21 from the Mini's own data):
  * Each discover_expand source was ONE fixed endpoint/query (latest HN thread, Remotive
    top 5, Remote OK front page). Once seen, every URL was deduped forever, so after a few
    runs every source reported 0 new and rested 6 hours. The search space never grew.
  * No feedback: hn-buying produced 7 tickets, 7 of 7 ended "skip, not a real buyer";
    launch-list produced 14 submissions, 14 of 14 Blocked (login). Job tickets ran 14-22%
    fit. Nothing used those outcomes to stop or reweight a source.
  * Reddit is 403 from the Mini; Dice/Otta/Indeed/ZipRecruiter need sign-in, so they cannot
    be script sources at all.

What this engine does instead (zero AI calls, public no-login endpoints only):
  * Source registry of FAMILIES, each with many ARMS (a query, tag, company board or
    thread). Arms rotate: an arm that yields nothing backs off exponentially (not a
    global 6h rest); an arm that yields is revisited sooner.
  * Snowball growth: every company seen on a public ATS link (Jobs Sheet, apply backlog,
    HN hiring comments, roles screened as fit) becomes a new board arm
    (Greenhouse / Lever / Ashby JSON APIs), so the job search space keeps growing.
  * Evidence scoring per opportunity: problem evidence, willingness-to-pay, fit with
    Rodney's skills/products, agent-executability, freshness. Kill checks: excluded
    names, missing or stale source date, temporary pain, built-in/solved fix, existing
    named tool already answers it, not a direct buyer.
  * Outcome feedback: finished tickets from each source are graded from their evidence
    (fit vs skip rows, reply vs skip decisions, PR vs Blocked) and the source's
    precision multiplies its priority and raises its bar when it keeps missing.
  * Content dedupe with expiry (funnels/opportunity-ledger.tsv): fingerprint of
    company+title or normalized thread, staged items blocked 30 days, rejected 14 days,
    instead of forever-keys. Also honors discover_expand's seen file and history.
  * Qualified backlog (dispatch/opportunity-backlog.json) is kept AHEAD of the queue;
    staging only fills the queue toward the coverage target, best evidence first.

Nothing applies, posts, sends, or purchases. Replies are drafts; roles go to the
screening queue with "do not apply".

Run: python3 tools/opportunity_engine.py [--dry-run] [--no-stage] [--audit] [--max-arms N]
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import fcntl
import hashlib
import html
import json
import math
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

ET = dt.timezone(dt.timedelta(hours=-5))
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) agent-queue-opportunity/1.0"
HTTP_TIMEOUT = 12
MAX_BYTES = 14_000_000
RUN_BUDGET_SEC = 110
DEFAULT_MAX_ARMS = 16
BASE_COOLDOWN = {"ats": 2 * 86400, "remote-api": 4 * 3600, "hn-freelance": 3 * 3600,
                 "relationships": 2 * 3600,
                 "hn-pain": 3 * 3600, "gh-bounty": 4 * 3600, "appstore-gaps": 86400,
                 "harvest": 1800}
MAX_COOLDOWN = 7 * 86400
STAGED_TTL_D = 30
REJECTED_TTL_D = 14
BACKLOG_TTL_D = {"role": 21, "buying": 10, "pain": 14, "bounty": 14, "product-gap": 30}
COVER_TARGET_H = 4.0
STAGE_MAX_SHORT = 16
STAGE_MAX_TOPUP = 2       # best-evidence items staged even when coverage is fine
QUALIFY_MIN = 0.55
ROLES_PER_TICKET = 5
FAMILY_WEIGHT = {"hn-freelance": 1.5, "hn-pain": 0.8, "appstore-gaps": 1.2, "gh-bounty": 0.7,
                 "relationships": 1.3,
                 "ats": 1.0, "remote-api": 0.9, "harvest": 1.3}

EXCLUDED = ("company-01", "company-02", "company-03", "company-07", "company-04", "company-08 health", "company-08 ",
            "formerco", "partnerco", "Person-01", "Person-02")

# -- fit model (Rodney: senior/staff iOS + mobile, applied AI / LLM, full-stack, product/founding)
DOMAIN_RE = re.compile(r"\b(ios|swift|swiftui|mobile|android|react native|ai|a\.i\.|applied ai|llm|genai|"
                       r"machine learning|ml engineer|agent(s|ic)?|full[- ]?stack|forward deployed|"
                       r"founding engineer|product engineer|typescript|next\.?js|node)\b", re.I)
SENIOR_RE = re.compile(r"\b(senior|sr\.?|staff|principal|lead|founding|forward deployed)\b", re.I)
ROLE_BAD_RE = re.compile(r"\b(analyst|data engineer|security engineer|devops|sre|site reliability|qa|test engineer|"
                         r"manager|director|vp|head of|intern|junior|jr\.?|sales|recruit|account exec|"
                         r"designer|marketing|support|counsel|data entry|qa tester|clearance|onsite only)\b", re.I)
NON_US_RE = re.compile(r"\b(eu only|europe only|uk only|emea|apac|india|latam|canada only|germany|berlin|"
                       r"london|poland|brazil|philippines|australia|singapore|netherlands|spain|france|"
                       r"portugal|mexico|argentina|colombia|israel|japan|ireland|toronto|vancouver)\b", re.I)
US_RE = re.compile(r"\b(us|u\.s\.|usa|united states|americas|north america|anywhere|worldwide|global|"
                   r"remote)\b", re.I)
TOPIC_RE = re.compile(r"\b(ios|iphone|swift|app store|mobile app|android|react native|chrome extension|"
                      r"browser extension|llm|gpt|claude|ai agent|agents?|openai|rag|eval|automation|"
                      r"supabase|vercel|next\.?js|stripe|scrap(e|er|ing)|dashboard|saas|code review|"
                      r"screen ?(recording|time|capture)|peptide|dos(e|ing)|medication|injection|"
                      r"reddit|analytics|audio|pdf|crm|invoice|workflow|spreadsheet|scheduling|booking|intake|"
                      r"clinic|dental|dentist|law firm|real estate|shopify|bookkeeping|small business|accounting|"
                      r"restaurant|nonprofit|recruiting|insurance|construction)\b", re.I)
PAIN_RE = re.compile(r"(is there (a|an|any) (tool|app|service|way)|i'?d pay|i would pay|would pay for|"
                     r"willing to pay|looking for (a|an) (tool|app|service|solution)|wish there (was|were)|"
                     r"anyone know (of )?(a|an) (tool|app|service)|need (a|an) (tool|app)|"
                     r"how do (you|people) (handle|manage|deal with)|frustrat|so painful|biggest pain|"
                     r"there has to be a better way|alternative to)", re.I)
BUYER_RE = re.compile(r"(seeking freelancer|looking (for|to hire) (a |an )?(contractor|freelancer|dev|developer|"
                      r"engineer|consultant|agency)|we('| a)re hiring a contract|(i|we) (will|can|would|'?d) pay|"
                      r"budget (is|of)?\s*\$?\d|paid (gig|project|contract)|\$\d{2,}[kK]?\s*(/|per)?\s*(hr|hour|project)?|"
                      r"need (a |an )?(dev|developer|engineer|someone|freelancer) to)", re.I)
TEMPORARY_RE = re.compile(r"\b(is .{1,30} down|outage|down right now|today only|temporar(y|ily)|"
                          r"since (the|this) (latest )?update|after (the|this) update|status page)\b", re.I)
SOLVED_RE = re.compile(r"(\[solved\]|\bsolved\b|edit: (fixed|found|solved)|nevermind|never mind|"
                       r"there'?s a setting|turns out you can|built[- ]in (option|setting|feature))", re.I)
ASK_SENTENCE_RE = re.compile(
    r"\b(i|we)('m|'re| am| are)?\s+(\w+\s+){0,3}(looking for|need|needed|would (happily )?pay|'d (happily )?pay|"
    r"wish|willing to pay|want (a|an|to (hire|find|buy))|searching for|trying to find|can'?t find|"
    r"hire|hiring)\b", re.I)
FIRST_PERSON_RE = re.compile(r"\b(i|we|my|our|us)\b", re.I)
GAP_RE = re.compile(r"\b(wish|need|needs|doesn'?t|does not|can'?t|cannot|missing|no way to|should|"
                    r"would be nice|please add|subscription|paywall|too expensive|ads|confusing|"
                    r"inaccurate|wrong|units?|mg|ml|syringe|reminder|log|history|export|sync)\b", re.I)
BOUNTY_SPAM_RE = re.compile(r"(propuesta|usdc|usdt|web3|solana|crypto|token|wallet|airdrop|blockchain|defi|nft|"
                            r"\bwave \d|bounty[-_ ]?(plaza|board|bot|hunter)|corps-jobs|misakanet|answer the \d+ linked|"
                            r"cheat|anti-?cheat|bypass|hide (active|root)|undetect|crack|keygen|stellar|soroban)", re.I)
MONEY_RE = re.compile(r"\$\s?(\d[\d,]*)(\.\d+)?\s*([kK])?")
# T-10111: HN freelancer / contract outreach needs a concrete budget signal, not only "seeking freelancer".
BUDGET_SIGNAL_RE = re.compile(
    r"\$\s?\d|"
    r"\b(usd|eur|gbp)\s*\d|"
    r"\bbudget\b|"
    r"\b\d[\d,]*\s*/\s*(hr|hour|mo|month|wk|week|day|project)\b|"
    r"\b(paid|paying)\s+(gig|project|contract|role|position|work|engagement)\b|"
    r"\b(will|would|'d|can)\s+(happily\s+)?pay\b|"
    r"\bcompensation\b|\bequity\s*\+|\brate of\b|\bsalary\b",
    re.I)


# ---------------------------------------------------------------------------
# basics
# ---------------------------------------------------------------------------
def now_et(when=None) -> dt.datetime:
    if when is None:
        return dt.datetime.now(tz=ET)
    if isinstance(when, (int, float)):
        return dt.datetime.fromtimestamp(when, tz=ET)
    return when if when.tzinfo else when.replace(tzinfo=ET)


def stamp(when=None) -> str:
    return now_et(when).strftime("%Y-%m-%d %H:%M ET")


def clean(text: str, n: int = 600) -> str:
    t = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    return re.sub(r"\s+", " ", t).strip()[:n]


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def norm_url(url: str) -> str:
    try:
        import discover_expand as de
        return de.norm_url(url)
    except Exception:
        return (url or "").strip().lower().split("#")[0].rstrip("/")


PAREN_RE = re.compile(r"\(.*?\)")


def role_key(company: str, title: str) -> str:
    return norm(company) + "|" + norm(PAREN_RE.sub("", title or ""))


def fingerprint(opp: dict) -> str:
    kind = opp.get("kind")
    if kind == "role":
        base = "role|" + role_key(opp.get("company") or "", opp.get("title") or "")
    elif kind == "product-gap":
        base = f"gap|{opp.get('company')}|{now_et(opp.get('posted') or time.time()).strftime('%Y-%m')}"
    else:
        base = f"{kind}|{norm_url(opp.get('url'))}"
    return hashlib.sha1(base.encode()).hexdigest()[:16]


def http_get(url: str, accept: str = "application/json") -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        return resp.read(MAX_BYTES)


def http_json(url: str):
    return json.loads(http_get(url).decode("utf-8", errors="replace"))


def parse_time(v) -> float | None:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v) / (1000.0 if v > 1e11 else 1.0)
    s = str(v).strip()
    if s.isdigit():
        return parse_time(int(s))
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        pass
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            d = dt.datetime.strptime(s, fmt)
            return (d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)).timestamp()
        except ValueError:
            continue
    return None


def opp(source, family, kind, title, url, company="", text="", posted=None, evidence=None, **signals) -> dict:
    return {"source": source, "family": family, "kind": kind, "title": clean(title, 160), "url": (url or "").strip(),
            "company": clean(company, 80), "text": clean(text, 900), "posted": parse_time(posted),
            "evidence": [u for u in (evidence or [url]) if u], "signals": signals}


# ---------------------------------------------------------------------------
# sources (each fetcher takes (arm_query, ctx) and returns a list of opps)
# ---------------------------------------------------------------------------
US_OK_RE = re.compile(r"\b(us|u\.s\.?|usa|united states|americas|north america|anywhere|worldwide|global|"
                      r"new york|san francisco|seattle|austin|boston|chicago|denver|"
                      r"los angeles|atlanta|miami|detroit)\b", re.I)
US_STATE_RE = re.compile(r",\s*(AL|AK|AZ|AR|CA|CO|CT|DE|DC|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|"
                         r"NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY)\b")


def us_remote_ok(location: str) -> bool:
    """Location names only US (or anywhere) once the word remote and separators are removed."""
    loc = location or ""
    if NON_US_RE.search(loc) and not re.search(r"\b(us|usa|united states)\b", loc, re.I):
        return False
    geo = re.sub(r"(?i)\b(remote|hybrid|onsite|on-site|fully|full[- ]time|only|or|and|in|from|"
                 r"none|true|false|distributed)\b|[^A-Za-z]+", " ", loc).strip()
    return not geo or bool(US_OK_RE.search(loc) or US_STATE_RE.search(loc))


def _role_ok(title: str, location: str, remote_flag=None) -> bool:
    if not DOMAIN_RE.search(title or "") or ROLE_BAD_RE.search(title or ""):
        return False
    if not SENIOR_RE.search(title or ""):
        return False
    loc = (location or "")
    if not us_remote_ok(loc):
        return False
    if remote_flag is False and "remote" not in loc.lower():
        return False
    return bool(remote_flag) or "remote" in loc.lower()


def fetch_ats(arm: str, ctx: dict) -> list[dict]:
    ats, slug = arm.split(":", 1)
    out = []
    if ats == "probe":
        # YC hiring company with an unknown ATS: try the three public board APIs by slug.
        for guess in ("ashby", "greenhouse", "lever"):
            ctx["_raw"] = 0
            try:
                got = fetch_ats(f"{guess}:{slug}", ctx)
            except Exception:
                continue
            if not ctx.get("_raw"):
                continue  # an empty board is not proof this is the company's ATS
            ctx.setdefault("probe_hits", {})[arm] = f"{guess}:{slug}"
            return got
        raise RuntimeError("no public Ashby, Greenhouse or Lever board for this slug")
    if ats == "greenhouse":
        data = ctx["get"](f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
        company = slug
        ctx["_raw"] = len(data.get("jobs") or [])
        for j in data.get("jobs", []):
            loc = (j.get("location") or {}).get("name", "")
            if _role_ok(j.get("title", ""), loc):
                out.append(opp("ats-greenhouse", "ats", "role", j.get("title", ""), j.get("absolute_url", ""),
                               j.get("company_name") or company, loc, j.get("first_published") or j.get("updated_at")))  # L0226: original publish date, not updated_at
    elif ats == "lever":
        data = ctx["get"](f"https://api.lever.co/v0/postings/{slug}?mode=json")
        ctx["_raw"] = len(data) if isinstance(data, list) else 0
        for j in data if isinstance(data, list) else []:
            cat = j.get("categories") or {}
            loc = f"{cat.get('location', '')} {j.get('workplaceType', '')} {' '.join(cat.get('allLocations') or [])}"
            if _role_ok(j.get("text", ""), loc, (j.get("workplaceType") == "remote") or None):
                out.append(opp("ats-lever", "ats", "role", j.get("text", ""), j.get("hostedUrl", ""), slug,
                               loc, j.get("createdAt")))
    elif ats == "ashby":
        data = ctx["get"](f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
        ctx["_raw"] = len(data.get("jobs") or [])
        for j in data.get("jobs", []):
            loc = f"{j.get('location', '')} {j.get('workplaceType') or ''}"
            if _role_ok(j.get("title", ""), loc, j.get("isRemote")):
                out.append(opp("ats-ashby", "ats", "role", j.get("title", ""), j.get("jobUrl", ""), slug,
                               loc, j.get("publishedAt")))
    return out


REMOTE_ARMS = (
    ["jobicy:" + t for t in ("ios", "swift", "react-native", "ai", "llm", "machine-learning", "python",
                             "full-stack", "typescript", "node")]
    + ["remotive:" + t for t in ("ios", "swift", "react native", "llm", "ai engineer", "machine learning",
                                 "full stack", "founding engineer", "mobile")]
    + ["remoteok:" + t for t in ("ios", "swift", "ai", "llm", "react-native", "full-stack", "typescript",
                                 "python", "mobile", "machine-learning")]
    + [f"himalayas:{o}" for o in (0, 100, 200, 300, 400)]
)


def fetch_remote(arm: str, ctx: dict) -> list[dict]:
    site, q = arm.split(":", 1)
    out = []
    get = ctx["get"]
    if site == "jobicy":
        for j in get(f"https://jobicy.com/api/v2/remote-jobs?count=50&tag={urllib.parse.quote(q)}").get("jobs", []):
            loc = j.get("jobGeo", "") + " remote"
            if _role_ok(j.get("jobTitle", ""), loc, True):
                out.append(opp("remote-jobicy", "remote-api", "role", j.get("jobTitle", ""), j.get("url", ""),
                               j.get("companyName", ""), loc, j.get("pubDate")))
    elif site == "remotive":
        for j in get(f"https://remotive.com/api/remote-jobs?search={urllib.parse.quote(q)}&limit=60").get("jobs", []):
            loc = (j.get("candidate_required_location") or "") + " remote"
            if _role_ok(j.get("title", ""), loc, True):
                out.append(opp("remote-remotive", "remote-api", "role", j.get("title", ""), j.get("url", ""),
                               j.get("company_name", ""), loc, j.get("publication_date")))
    elif site == "remoteok":
        for j in get(f"https://remoteok.com/api?tag={urllib.parse.quote(q)}"):
            if not isinstance(j, dict) or not j.get("position"):
                continue
            loc = (j.get("location") or "") + " remote"
            if _role_ok(j.get("position", ""), loc, True):
                out.append(opp("remote-remoteok", "remote-api", "role", j.get("position", ""), j.get("url", ""),
                               j.get("company", ""), loc, j.get("epoch") or j.get("date")))
    elif site == "himalayas":
        for j in get(f"https://himalayas.app/jobs/api?limit=100&offset={int(q)}").get("jobs", []):
            loc = " ".join(j.get("locationRestrictions") or []) or "anywhere"
            if _role_ok(j.get("title", ""), loc + " remote", True):
                out.append(opp("remote-himalayas", "remote-api", "role", j.get("title", ""),
                               j.get("applicationLink") or j.get("guid", ""), j.get("companyName", ""), loc,
                               j.get("pubDate")))
    elif site == "arbeitnow":
        for j in get(f"https://www.arbeitnow.com/api/job-board-api?page={int(q)}").get("data", []):
            loc = (j.get("location") or "") + (" remote" if j.get("remote") else "")
            if _role_ok(j.get("title", ""), loc, bool(j.get("remote"))):
                out.append(opp("remote-arbeitnow", "remote-api", "role", j.get("title", ""), j.get("url", ""),
                               j.get("company_name", ""), loc, j.get("created_at")))
    return out


def _hn_thread_ids(get, title_re: str, n: int = 2) -> list[int]:
    data = get("https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=12")
    ids = []
    for h in data.get("hits", []):
        if re.search(title_re, h.get("title") or "", re.I):
            ids.append(int(h["objectID"]))
    return ids[:n]


def fetch_hn_freelance(arm: str, ctx: dict) -> list[dict]:
    """Monthly 'Freelancer? Seeking freelancer?' (direct buyers) and contract asks in 'Who is hiring'."""
    get = ctx["get"]
    out = []
    which = r"seeking freelancer" if arm == "seeking-freelancer" else r"who is hiring"
    for sid in _hn_thread_ids(get, which, 2):
        item = get(f"https://hn.algolia.com/api/v1/items/{sid}")
        for c in item.get("children") or []:
            raw = c.get("text") or ""
            if arm != "seeking-freelancer":
                ctx.setdefault("new_arms", set()).update(s if "|" in s else s + "|hn" for s in ats_slugs_from_text(
                    html.unescape(raw).replace("&#x2F;", "/")))
            text = clean(raw, 1500)
            if not text:
                continue
            url = f"https://news.ycombinator.com/item?id={c.get('id')}"
            head = text[:140]
            if arm == "seeking-freelancer":
                if not re.match(r"\s*seeking freelancer", text, re.I):
                    continue
                kind = "buying"
            else:
                if not re.search(r"\b(contract(or)?|freelance|part[- ]time|consult(ant|ing)|fractional)\b", head, re.I):
                    continue
                locs = [seg for seg in re.split(r"\s*\|\s*", head) if re.search(r"(?i)remote", seg)]
                if not locs or not all(us_remote_ok(seg) for seg in locs):
                    continue
                kind = "buying"
            if re.search(r"(?i)\b(no longer (taking|accepting)|position filled|role filled|\bfilled\b|closed)\b", text[:200]):
                continue
            if re.search(r"(?i)\b(sales|gtm|go-to-market|marketing|designer|recruit|account exec|business development)\b", head):
                continue
            if re.match(r"(?i)\s*seeking (work|freelance\b(?!r))", text):
                continue  # supply side (someone selling services), not a buyer
            if not (TOPIC_RE.search(text) or DOMAIN_RE.search(text)):
                continue
            company = re.split(r"\s*[|(]", re.sub(r"(?i)^\s*seeking freelancer\s*[|:-]?\s*", "", text), maxsplit=1)[0][:60]
            out.append(opp("hn-freelance" if arm == "seeking-freelancer" else "hn-contract", "hn-freelance", kind,
                           head, url, company, text, c.get("created_at_i") or c.get("created_at"),
                           [url, f"https://news.ycombinator.com/item?id={sid}"], direct=True))
    return out


HN_PAIN_ARMS = ("need help fixing", "looking to hire", "app store rejected", "vibe coded", "supabase rls",
                "paid pilot", "i would pay for", "i'd pay for", "anyone know a service", "need someone to build",
                "looking for a developer", "looking for a contractor", "willing to pay")


def fetch_hn_pain(arm: str, ctx: dict) -> list[dict]:
    get = ctx["get"]
    since = int(time.time() - 14 * 86400)
    phrase, _, topic = arm.partition("::")  # generated strategies pair a pain phrase with a topic or industry
    q = urllib.parse.quote(f'"{phrase}" {topic}'.strip())
    data = get(f"https://hn.algolia.com/api/v1/search_by_date?query={q}&tags=(story,comment)"
               f"&numericFilters=created_at_i>{since}&hitsPerPage=40")
    out = []
    for h in data.get("hits", []):
        text = clean(h.get("comment_text") or h.get("story_text") or h.get("title") or "", 1200)
        title = h.get("title") or h.get("story_title") or text[:100]
        sentences = [x for x in re.split(r"(?<=[.!?])\s+", text) if phrase.split()[-1] in x.lower()]
        ask = next((x for x in sentences if ASK_SENTENCE_RE.search(x)), "")
        oid = h.get("objectID")
        url = f"https://news.ycombinator.com/item?id={oid}"
        kind = "buying" if BUYER_RE.search(text) else "pain"
        story = h.get("story_id")
        ev = [url] + ([f"https://news.ycombinator.com/item?id={story}"] if story and str(story) != str(oid) else [])
        out.append(opp("hn-pain", "hn-pain", kind, f"{title[:80]}: {(ask or text)[:80]}", url, h.get("author") or "",
                       (ask + " || " + text) if ask else text, h.get("created_at_i"), ev, points=h.get("points") or 0,
                       comments=h.get("num_comments") or 0, ask=ask[:300],
                       ask_hn=bool(re.match(r"(?i)ask hn", h.get("title") or h.get("story_title") or ""))))
    return out


GH_BOUNTY_ARMS = ('label:"💎 Bounty" state:open is:issue',
                  'label:bounty state:open is:issue language:swift',
                  'label:bounty state:open is:issue language:typescript',
                  'label:bounty state:open is:issue language:python',
                  '"/bounty $" state:open is:issue',
                  'label:"bounty" "$" in:title state:open is:issue')


def _gh_api(args: list[str], runner=None):
    runner = runner or subprocess.run
    p = runner(["gh", "api", *args], capture_output=True, text=True, timeout=40)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or "gh failed").strip()[:160])
    return json.loads(p.stdout or "{}")


def fetch_gh_bounty(arm: str, ctx: dict) -> list[dict]:
    since = (now_et() - dt.timedelta(days=30)).strftime("%Y-%m-%d")
    data = ctx["gh"](["-X", "GET", "search/issues", "-f", f"q={arm} created:>{since}", "-f", "sort=created",
                      "-f", "per_page=30"])
    out = []
    lookups = 0
    for it in data.get("items", []):
        labels = " ".join(l.get("name", "") for l in it.get("labels") or [])
        body = clean(it.get("body") or "", 800)
        blob = f"{it.get('title', '')} {labels} {body}"
        m = MONEY_RE.search(blob)
        amount = 0
        if m:
            amount = float(m.group(1).replace(",", "")) * (1000 if m.group(3) else 1)
        repo = re.sub(r"^https://api.github.com/repos/", "", it.get("repository_url", ""))
        if not amount and "💎" in labels and lookups < 8:
            lookups += 1  # Algora posts the amount in a bot comment, not the issue body
            try:
                for cm in ctx["gh"](["-X", "GET", f"repos/{repo}/issues/{it.get('number')}/comments",
                                     "-f", "per_page=5"]) or []:
                    cb = cm.get("body") or ""
                    mm = MONEY_RE.search(cb) if re.search(r"(?i)bounty|algora", cb) else None
                    if mm:
                        amount = float(mm.group(1).replace(",", "")) * (1000 if mm.group(3) else 1)
                        blob += " algora bounty " + clean(cb, 200)
                        break
            except Exception:
                pass
        out.append(opp("gh-bounty", "gh-bounty", "bounty", f"{repo}: {it.get('title', '')}", it.get("html_url", ""),
                       repo, blob, it.get("created_at"), amount=amount, comments=it.get("comments") or 0))
    return out


COMPETITOR_RE = re.compile(r"(?i)peptide|dose calc|dosage calc|dosing|inject|reconstitut|syringe|glp-?1|\btrt\b|"
                           r"testosterone|semaglutide|tirzepatide|\bshot\b|units")
NOT_COMPETITOR_RE = re.compile(r"(?i)\b(pet|pets|dog|cat|vet|veterinary|medscape|dictionary|reference)\b")
APPSTORE_ARMS = ("peptide calculator", "reconstitution calculator", "injection tracker", "dose calculator",
                 "medication dose", "glp-1 tracker", "testosterone tracker")


def fetch_appstore(arm: str, ctx: dict) -> list[dict]:
    """Low-star recent reviews of competitor apps: feature-shaped complaints SafeDose could answer."""
    get = ctx["get"]
    res = get(f"https://itunes.apple.com/search?term={urllib.parse.quote(arm)}&entity=software&country=us&limit=6")
    out = []
    for app in res.get("results", [])[:6]:
        aid = app.get("trackId")
        name = app.get("trackName", "")
        if not aid or "safedose" in name.lower():
            continue
        if not COMPETITOR_RE.search(name) or NOT_COMPETITOR_RE.search(name):
            continue  # only real competitors in SafeDose's market (dosing, injections, peptides)
        rurl = f"https://itunes.apple.com/us/rss/customerreviews/id={aid}/sortBy=mostRecent/json"
        try:
            feed = get(rurl).get("feed", {})
        except Exception:
            continue
        entries = feed.get("entry") or []
        if isinstance(entries, dict):
            entries = [entries]
        bad = []
        newest = None
        for e in entries:
            try:
                rating = int(e.get("im:rating", {}).get("label", "5"))
            except ValueError:
                continue
            body = clean((e.get("title", {}).get("label", "") + ". " + e.get("content", {}).get("label", "")), 400)
            when = parse_time(e.get("updated", {}).get("label"))
            if rating <= 2 and when and time.time() - when < 180 * 86400 and GAP_RE.search(body) \
                    and not TEMPORARY_RE.search(body):
                bad.append((when, body))
                newest = max(newest or 0, when)
        if len(bad) >= 2:
            quotes = " || ".join(b for _, b in sorted(bad, reverse=True)[:4])
            out.append(opp("appstore-gaps", "appstore-gaps", "product-gap",
                           f"{len(bad)} recent 1-2 star complaints on competitor '{name}' ({arm})",
                           app.get("trackViewUrl", ""), name, quotes, newest, [app.get("trackViewUrl", ""), rurl],
                           complaints=len(bad), ratings=app.get("userRatingCount") or 0, product="safedose"))
    return out


# -- harvest from the system's own history -------------------------------------------------
ATS_URL_RE = re.compile(r"https?://(?:job-boards|boards)\.greenhouse\.io/([a-z0-9_-]+)|"
                        r"https?://jobs\.lever\.co/([a-z0-9_.-]+)|https?://jobs\.ashbyhq\.com/([a-zA-Z0-9_.%-]+)",
                        re.I)
LEAD_RE = re.compile(r"(?im)^\s*[-*]?\s*\**(opportunity|lead|prospect|buyer|buying signal)\**\s*:\s*(.+)$")


def ats_slugs_from_text(text: str) -> set[str]:
    out = set()
    for m in ATS_URL_RE.finditer(text or ""):
        gh, lv, ab = m.groups()
        if gh and gh not in ("embed", "v1"):
            out.add(f"greenhouse:{gh.lower()}")
        elif lv:
            out.add(f"lever:{lv.lower()}")
        elif ab:
            out.add(f"ashby:{urllib.parse.unquote(ab)}")
    return out


def harvest(queue: Path, home: Path, state: dict, window_h: float = 72) -> tuple[set[str], list[dict]]:
    """Company boards from fit roles and history, plus explicit Opportunity:/Lead: lines with URLs."""
    slugs: set[str] = set()
    leads: list[dict] = []
    for rel in ("funnels/inputs/jobs.csv", "handoffs/screen-apply-backlog-1120.tsv"):
        try:
            slugs |= ats_slugs_from_text((queue / rel).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
    cutoff = time.time() - window_h * 3600
    for d in Path(home).glob("T-*"):
        try:
            res = d / "RESULT.md"
            if not res.is_file() or res.stat().st_mtime < cutoff:
                continue
            rt = d / "evidence" / "roles.tsv"
            if rt.is_file():
                for line in rt.read_text(encoding="utf-8", errors="replace").splitlines()[1:]:
                    if "\tfit\t" in line:
                        slugs |= {s + "|fit" for s in ats_slugs_from_text(line)}
            text = res.read_text(encoding="utf-8", errors="replace")[:20000]
            for m in LEAD_RE.finditer(text):
                body = m.group(2)
                u = re.search(r"https?://[^\s)>\]]+", body)
                if not u or "rodneyg/" in u.group(0) or "docs.google" in u.group(0):
                    continue
                kind = "buying" if re.search(r"buy|pay|hire|contract", m.group(1) + body, re.I) else "pain"
                leads.append(opp("harvest-lead", "harvest", kind, clean(body, 120), u.group(0), "", body,
                                 res.stat().st_mtime, [u.group(0), str(d.name)], parent=d.name, harvested=True))
        except OSError:
            continue
    return slugs, leads


def _rel_seen_keys(queue: Path, home: Path, now: float) -> set[str]:
    """Keys and slugs already owned by COS-30 followups or existing tickets, so we do not double-stage."""
    seen: set[str] = set()
    try:
        import outcome_engine as oe
        for item in oe.plan_followups(Path(queue), now=now, since=now - 36 * 3600) or []:
            for k in (item.get("key"), item.get("slug"), item.get("title")):
                if k:
                    seen.add(str(k).lower())
    except Exception:
        pass
    for root in (Path(home), Path(queue) / "ready", Path(queue) / "next-queue"):
        try:
            for d in root.glob("T-*"):
                name = d.name.lower()
                seen.add(name)
                if "followup" in name or "opp-buyer-rel" in name:
                    try:
                        txt = (d / "TASK.md").read_text(encoding="utf-8", errors="replace")[:3000].lower()
                        for m in re.finditer(r"(thread[_/]?id[=:/ ]+|conversation_key[=: ]+|mailto:)([\w.:=+/-]+)", txt):
                            seen.add(m.group(2).strip())
                    except OSError:
                        pass
        except OSError:
            continue
    # LinkedIn conversations already owned by Instinct / COS-30 (not pending ones)
    try:
        import csv
        p = Path(queue) / "linkedin-instinct-staged.tsv"
        if p.is_file():
            with p.open(encoding="utf-8") as fh:
                for row in csv.DictReader(fh, delimiter="\t"):
                    action = (row.get("status") or row.get("action") or "").lower()
                    if action not in ("sent", "already_replied", "covered-by-inbox-sweep"):
                        continue
                    for k in ("conversation_key", "link", "task_id"):
                        if row.get(k):
                            seen.add(row[k].strip().lower())
    except Exception:
        pass
    try:
        import csv
        p = Path(queue) / "handoffs" / "buying-signal-drafts.tsv"
        if p.is_file():
            with p.open(encoding="utf-8") as fh:
                for row in csv.DictReader(fh, delimiter="\t"):
                    if row.get("url"):
                        seen.add(row["url"].strip().lower())
    except Exception:
        pass
    return seen


def _rel_excluded(blob: str) -> bool:
    b = (blob or "").lower()
    return any(x in b for x in EXCLUDED) or "Person-02" in b or "Person-01" in b


def _read_tsv(path: Path) -> list[dict]:
    import csv
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            return list(csv.DictReader(fh, delimiter="\t"))
    except OSError:
        return []


def fetch_relationships(arm: str, ctx: dict) -> list[dict]:
    """Follow-up drafts from sent and replied threads. Never sends. Dedupes COS-30 followups."""
    q = Path(ctx.get("queue") or Path.home() / "agent-queue")
    home = Path(ctx.get("home") or Path.home())
    now = float(ctx.get("now") or time.time())
    seen = _rel_seen_keys(q, home, now)
    out: list[dict] = []

    def add(source, title, url, company, text, posted, evidence, **sig):
        key = (url or title).strip().lower()
        if not url or key in seen or _rel_excluded(f"{title} {company} {text}"):
            return
        if any(k in seen for k in (url.lower(), (sig.get("thread_id") or "").lower(), (company or "").lower()) if k):
            return
        seen.add(key)
        out.append(opp(source, "relationships", "buying", title, url, company, text, posted, evidence,
                       relationship=True, **sig))

    if arm == "gmail-threads":
        cache = q / "funnels" / "inputs" / "gmail-relationship-threads.json"
        threads = []
        try:
            threads = json.loads(cache.read_text(encoding="utf-8")).get("threads") or []
        except (OSError, ValueError):
            threads = []
        for t in threads:
            if not t.get("last_inbound"):
                continue
            tid = str(t.get("thread_id") or "")
            url = t.get("url") or (f"https://mail.google.com/mail/u/0/#inbox/{tid}" if tid else "")
            subj = t.get("subject") or "(no subject)"
            who = t.get("last_from") or t.get("from") or ""
            add("rel-gmail", f"Reply in thread: {subj[:80]}", url, who,
                f"Inbound reply from {who}. {t.get('snippet') or ''}", t.get("last_at") or now,
                [url], thread_id=tid, direct=True)
        # sent-ledger / gmail-sent-index: a later Re: in the same thread is a conversation we can follow up
        by_thread: dict = {}
        for rel in ("sent-ledger.tsv", "gmail-sent-index.tsv"):
            for row in _read_tsv(q / rel):
                tid = (row.get("thread_id") or "").strip()
                if tid:
                    by_thread.setdefault(tid, []).append(row)
        for tid, rows in by_thread.items():
            if len(rows) < 2:
                continue
            last = rows[-1]
            subj = last.get("subject") or last.get("subject_norm") or ""
            if not re.match(r"(?i)\s*re:", subj):
                continue
            url = f"https://mail.google.com/mail/u/0/#inbox/{tid}"
            add("rel-gmail", f"Continue thread: {subj[:80]}", url, last.get("to") or "",
                f"Multi-message thread with {last.get('to')}. Last logged send: {subj}",
                last.get("sent_at_et") or now, [url], thread_id=tid)
        # Recruiter replies already on the Jobs Sheet: draft only, never apply or send
        try:
            import csv
            jobs = q / "funnels" / "inputs" / "jobs.csv"
            if jobs.is_file():
                for row in csv.DictReader(jobs.open(encoding="utf-8", errors="replace")):
                    reply = (row.get("Recruiter reply") or "").strip()
                    if not reply or reply.lower() in ("false", "true", "n", "no", "none", "-", "n/a"):
                        continue
                    st = (row.get("Status") or row.get("Stage") or "").lower()
                    if "reject" in st or "closed" in st or "skipped" in st:
                        continue
                    url = (row.get("URL") or "").strip() or f"mailto:jobs-sheet:{row.get('Company')}"
                    co = row.get("Company") or ""
                    add("rel-gmail", f"Draft a recruiter follow-up: {co} {row.get('Role') or ''}".strip()[:120],
                        url, co, f"Jobs Sheet recruiter reply: {reply[:400]}", row.get("Last update") or now,
                        [url], jobs_sheet=True)
        except Exception:
            pass
    elif arm == "linkedin-logged":
        for row in _read_tsv(q / "linkedin-instinct-staged.tsv"):
            action = (row.get("status") or row.get("action") or "").lower()
            if action in ("sent", "already_replied", "covered-by-inbox-sweep"):
                continue  # COS-30 / Instinct already owns these
            link = (row.get("link") or "").strip()
            person = row.get("person") or ""
            add("rel-linkedin", f"Draft a LinkedIn follow-up: {person} at {row.get('company') or ''}".strip()[:120],
                link, row.get("company") or person, f"Logged LinkedIn conversation with {person}",
                row.get("staged_at_et") or now, [link], conversation_key=row.get("conversation_key") or "")
        for row in _read_tsv(q / "sent-ledger.tsv"):
            if (row.get("source") or "").lower() != "linkedin":
                continue
            # already sent; only a further inbound would be new, which the gmail/linkedin cache covers
    for o in out:
        o["fp"] = fingerprint(o)
    return out


# ---------------------------------------------------------------------------
# scoring and kill checks
# ---------------------------------------------------------------------------
MAX_AGE_D = {"role": 45, "buying": 21, "pain": 21, "bounty": 30, "product-gap": 180}


def kill_reason(o: dict, now: float | None = None) -> str:
    now = now or time.time()
    blob = f"{o.get('title')} {o.get('company')} {o.get('text')}".lower()
    if any(x in blob for x in EXCLUDED):
        return "excluded company or person"
    if not o.get("url"):
        return "no source link"
    if not o.get("posted"):
        return "no source date"
    age_d = (now - float(o["posted"])) / 86400
    if age_d > MAX_AGE_D.get(o["kind"], 30):
        return f"stale ({age_d:.0f} days old)"
    text = o.get("text") or ""
    if o["kind"] in ("pain", "buying", "product-gap") and TEMPORARY_RE.search(text):
        return "temporary pain (outage or one-off update)"
    if o["kind"] in ("pain", "buying") and SOLVED_RE.search(text):
        return "already solved or built-in fix"
    if o["kind"] == "pain" and re.search(r"\b(alternative to|like) ([A-Z][\w.]+)", o.get("text") or "") and \
            not re.search(r"(too expensive|shut ?down|discontinued|doesn'?t|missing|can'?t|lacks)", text, re.I):
        return "an existing named tool already answers it"
    if o["kind"] in ("pain", "buying") and re.match(r"(?i)\s*(show hn|launch hn)\b", o.get("title") or ""):
        return "maker launch (already built), not a buyer"
    if o.get("source") == "hn-pain":
        ask = (o.get("signals") or {}).get("ask") or ""
        if not ask:
            return "no first-person ask sentence (phrase used in debate or third person)"
        if not TOPIC_RE.search(ask) and not ((o.get("signals") or {}).get("ask_hn") and TOPIC_RE.search(text[:600])):
            return "the ask is outside Rodney's skills and products"
    if o["kind"] in ("pain", "buying") and not FIRST_PERSON_RE.search(text[:400]):
        return "not a direct buyer (no first-person ask)"
    if o["kind"] == "buying":
        try:
            import discover_expand as de
            if de.BUY_FALSE.search(text) and not re.match(r"\s*seeking freelancer", text, re.I):
                return "rhetorical pay wording, not an offer"
        except Exception:
            pass
        if (o.get("family") == "hn-freelance" or o.get("source") in ("hn-freelance", "hn-contract")) and \
                not (BUDGET_SIGNAL_RE.search(text) or BUDGET_SIGNAL_RE.search(o.get("title") or "")):
            return "no budget signal (T-10111: do not stage HN freelancer outreach without one)"
    if o["kind"] == "product-gap" and (not COMPETITOR_RE.search(o.get("company") or "")
                                       or NOT_COMPETITOR_RE.search(o.get("company") or "")):
        return "not a SafeDose competitor"
    if o["kind"] == "bounty":
        if BOUNTY_SPAM_RE.search(f"{o.get('title')} {o.get('company')} {text[:400]}"):
            return "bounty farm, crypto wave, proposal spam, or cheat request"
        if float((o.get("signals") or {}).get("amount") or 0) < 50:
            return "no stated cash amount of $50 or more"
        try:
            import discover_expand as de
            if not de.is_real_bounty(o.get("title", ""), text, o.get("company", "")):
                return "no real paid bounty"
        except Exception:
            if not MONEY_RE.search(text):
                return "no real paid bounty"
    return ""


def score(o: dict, now: float | None = None) -> dict:
    """Return components in 0..1 and total. Weighted toward evidence, not volume."""
    now = now or time.time()
    text = f"{o.get('title')} {o.get('text')}"
    s = o.get("signals") or {}
    k = o["kind"]
    problem = 0.3
    wtp = 0.2
    fit = 0.3
    execu = 0.6
    if k == "role":
        problem, wtp, execu = 0.6, 0.8, 0.8
        fit = 0.5 + 0.25 * bool(re.search(r"\b(ios|swift|mobile|react native)\b", text, re.I)) \
            + 0.25 * bool(re.search(r"\b(ai|llm|applied ai|agent|ml)\b", text, re.I))
    elif k == "buying":
        problem = 0.8 if (s.get("direct") or PAIN_RE.search(text) or BUYER_RE.search(text)) else 0.5
        wtp = 0.9 if (BUDGET_SIGNAL_RE.search(text) or MONEY_RE.search(text)) else 0.4
        fit = min(1.0, 0.3 + 0.15 * len(set(m.group(0).lower() for m in TOPIC_RE.finditer(text)))
                  + 0.2 * bool(DOMAIN_RE.search(text)))
        execu = 0.7
    elif k == "pain":
        problem = min(1.0, 0.5 + 0.1 * math.log1p(int(s.get("points") or 0) + int(s.get("comments") or 0)))
        wtp = 0.7 if re.search(r"(pay|paid|price|budget|\$)", text, re.I) else 0.3
        fit = min(1.0, 0.2 + 0.2 * len(set(m.group(0).lower() for m in TOPIC_RE.finditer(text))))
        execu = 0.6
    elif k == "bounty":
        amt = float(s.get("amount") or 0)
        wtp = min(1.0, 0.3 + amt / 1000.0)
        problem = 0.8
        fit = 0.4 + 0.4 * bool(re.search(r"\b(swift|ios|typescript|react|next|python|llm|ai)\b", text, re.I))
        execu = 0.5 - min(0.3, 0.05 * int(s.get("comments") or 0))  # crowded bounties are worse
    elif k == "product-gap":
        n = int(s.get("complaints") or 0)
        problem = min(1.0, 0.4 + 0.15 * n)
        wtp = 0.5 + 0.2 * bool(re.search(r"(subscription|paid|paywall|price|money)", text, re.I))
        fit = 0.9
        execu = 0.8
    age_d = max(0.0, (now - float(o.get("posted") or now)) / 86400)
    fresh = max(0.2, 1.0 - age_d / max(1, MAX_AGE_D.get(k, 30)))
    total = (problem * 0.25 + wtp * 0.25 + fit * 0.25 + execu * 0.15 + fresh * 0.10)
    return {"problem": round(problem, 2), "wtp": round(wtp, 2), "fit": round(fit, 2), "exec": round(execu, 2),
            "fresh": round(fresh, 2), "total": round(total, 3)}


def qualify(o: dict, precision: float = 0.5, now: float | None = None) -> tuple[bool, str, dict]:
    why = kill_reason(o, now)
    sc = score(o, now)
    if why:
        return False, why, sc
    bar = QUALIFY_MIN + (0.12 if precision < 0.2 else 0.0) - (0.05 if precision > 0.6 else 0.0)
    if o["kind"] in ("pain", "buying") and sc["fit"] < 0.4:
        return False, "outside Rodney's skills and products", sc
    if sc["total"] < bar:
        return False, f"score {sc['total']:.2f} below bar {bar:.2f}", sc
    return True, "", sc


# ---------------------------------------------------------------------------
# state: arms, ledger, backlog, outcomes
# ---------------------------------------------------------------------------
def p_state(q: Path) -> Path:
    return q / "dispatch" / "opportunity-engine.json"


def p_backlog(q: Path) -> Path:
    return q / "dispatch" / "opportunity-backlog.json"


def p_ledger(q: Path) -> Path:
    return q / "funnels" / "opportunity-ledger.tsv"


def p_yield(q: Path) -> Path:
    return q / "funnels" / "opportunity-yield.tsv"


def load_json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, p)


LEDGER_HEADER = "fp\tfirst_seen_et\tlast_seen_epoch\tsource\tkind\tstate\tscore\ttask\turl\ttitle\treason\tstrategy\n"


def load_ledger(q: Path) -> dict:
    out = {}
    try:
        for line in p_ledger(q).read_text(encoding="utf-8").splitlines()[1:]:
            c = line.split("\t")
            if len(c) >= 11:
                out[c[0]] = {"first": c[1], "epoch": float(c[2] or 0), "source": c[3], "kind": c[4],
                             "state": c[5], "score": c[6], "task": c[7], "url": c[8], "title": c[9], "reason": c[10],
                             "strategy": c[11] if len(c) > 11 else ""}
    except OSError:
        pass
    return out


def save_ledger(q: Path, led: dict, keep_days: int = 60) -> None:
    p = p_ledger(q)
    p.parent.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - keep_days * 86400
    rows = [LEDGER_HEADER]
    for fp, r in sorted(led.items(), key=lambda kv: kv[1]["epoch"]):
        if r["epoch"] < cutoff:
            continue
        rows.append("\t".join(str(x).replace("\t", " ").replace("\n", " ") for x in (
            fp, r["first"], f"{r['epoch']:.0f}", r["source"], r["kind"], r["state"], r["score"], r["task"],
            r["url"], r["title"][:140], r["reason"][:140], r.get("strategy", ""))) + "\n")
    tmp = p.with_suffix(".tmp")
    tmp.write_text("".join(rows), encoding="utf-8")
    os.replace(tmp, p)


def blocked_by_ledger(led: dict, fp: str, now: float) -> bool:
    r = led.get(fp)
    if not r:
        return False
    ttl = {"staged": STAGED_TTL_D, "rejected": REJECTED_TTL_D, "qualified": 365}.get(r["state"], 14)
    return now - r["epoch"] < ttl * 86400


def sheet_roles(q: Path) -> set[str]:
    """company|title keys already in the Jobs Sheet snapshot or the apply backlog."""
    keys = set()
    for rel, ci, ti in (("funnels/inputs/jobs.csv", 0, 1), ("handoffs/screen-apply-backlog-1120.tsv", 0, 1)):
        try:
            text = (q / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rows = csv.reader(text.splitlines(), delimiter="\t" if rel.endswith(".tsv") else ",")
        for r in rows:
            if len(r) > max(ci, ti):
                keys.add(role_key(r[ci], r[ti]))
    return keys


def known_elsewhere(q: Path, home: Path) -> tuple[set, str]:
    """discover_expand's seen URLs and system history (Jobs Sheet, TASKS, task names)."""
    try:
        import discover_expand as de
        return de.load_seen(q), de.history_text(q, home)
    except Exception:
        return set(), ""


def grade_task(folder: Path) -> int | None:
    """+1 good, -1 bad, None ungraded, from the ticket's own evidence (not its SUCCESS line)."""
    ev = folder / "evidence"
    try:
        rt = ev / "roles.tsv"
        if rt.is_file():
            rows = rt.read_text(encoding="utf-8", errors="replace").splitlines()[1:]
            fits = sum("\tfit\t" in r for r in rows)
            skips = sum("\tskip\t" in r for r in rows)
            if fits + skips:
                return 1 if fits * 2 >= skips else -1
        for name, good, bad in (("draft.md", r"^Decision:\s*reply", r"^Decision:\s*skip"),
                                ("decision.md", r"^Decision:\s*(build|reply|attempt|pursue)", r"^Decision:\s*skip"),
                                ("fix.md", r"/pull/\d+|^Already handled:", r"^(Blocked|Not reproducible):")):
            f = ev / name
            if f.is_file():
                t = f.read_text(encoding="utf-8", errors="replace")
                if re.search(good, t, re.M):
                    return 1
                if re.search(bad, t, re.M):
                    return -1
    except OSError:
        return None
    return None


SRC_LINE = re.compile(r"Source: opportunity_engine\.([\w-]+)")


def outcomes(home: Path, window_d: int = 14) -> dict:
    """Per-source good/bad counts from finished engine tickets."""
    stats: dict = {}
    cutoff = time.time() - window_d * 86400
    for d in Path(home).glob("T-*"):
        try:
            res = d / "RESULT.md"
            if not res.is_file() or res.stat().st_mtime < cutoff:
                continue
            m = SRC_LINE.search((d / "TASK.md").read_text(encoding="utf-8", errors="replace")[:3000])
        except OSError:
            continue
        if not m:
            continue
        g = grade_task(d)
        s = stats.setdefault(m.group(1), {"good": 0, "bad": 0, "ungraded": 0})
        s["good" if g == 1 else "bad" if g == -1 else "ungraded"] += 1
    return stats


# prior evidence from discover_expand tickets graded at design time (Nov 21 9:30 AM ET)
PRIORS = {"hn-pain": (0, 9), "remote-api": (6, 20), "ats": (2, 4), "hn-freelance": (2, 1),
          "appstore-gaps": (1, 1), "gh-bounty": (1, 2), "harvest": (1, 1), "relationships": (1, 1)}


def precision(family: str, sources: list[str], outc: dict) -> float:
    g, b = PRIORS.get(family, (1, 1))
    for s in sources:
        o = outc.get(s) or {}
        g += o.get("good", 0)
        b += o.get("bad", 0)
    return (g + 1) / (g + b + 2)


# ---------------------------------------------------------------------------
# arms and scheduling
# ---------------------------------------------------------------------------
FAMILY_SOURCES = {"ats": ["ats-greenhouse", "ats-lever", "ats-ashby"],
                  "remote-api": ["remote-jobicy", "remote-remotive", "remote-remoteok", "remote-himalayas",
                                 "remote-arbeitnow"],
                  "hn-freelance": ["hn-freelance", "hn-contract"], "hn-pain": ["hn-pain"],
                  "gh-bounty": ["gh-bounty"], "appstore-gaps": ["appstore-gaps"], "harvest": ["harvest-lead"],
                  "relationships": ["rel-gmail", "rel-linkedin"]}

FETCHERS = {"ats": fetch_ats, "remote-api": fetch_remote, "hn-freelance": fetch_hn_freelance,
            "hn-pain": fetch_hn_pain, "gh-bounty": fetch_gh_bounty, "appstore-gaps": fetch_appstore,
            "relationships": fetch_relationships}


YC_HIRING_URL = "https://yc-oss.github.io/api/companies/hiring.json"
YC_REFRESH_SEC = 3 * 86400


def yc_probe_slugs(q: Path, get, now: float) -> set[str]:
    """YC companies marked hiring with a remote, US-eligible footprint -> 'probe:<slug>' arms (cached 3 days)."""
    cache = q / "dispatch" / "yc-hiring.json"
    data = None
    try:
        if cache.is_file() and now - cache.stat().st_mtime < YC_REFRESH_SEC:
            data = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if data is None:
        try:
            data = get(YC_HIRING_URL)
            slim = [{k: c.get(k) for k in ("slug", "name", "regions", "status", "industries", "one_liner")}
                    for c in data if isinstance(c, dict)]
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(slim), encoding="utf-8")
            data = slim
        except Exception:
            return set()
    out = set()
    for c in data or []:
        regions = " ".join(c.get("regions") or [])
        if c.get("status") not in (None, "Active") or "Remote" not in regions:
            continue
        if not re.search(r"United States|America|Remote", regions) or any(x in (c.get("name") or "").lower()
                                                                          for x in EXCLUDED):
            continue
        if c.get("slug"):
            out.add(f"probe:{c['slug']}")
    return out


def ensure_arms(state: dict, ats_slugs: set[str]) -> int:
    arms = state.setdefault("arms", {})
    before = len(arms)
    static = ([("remote-api", a) for a in REMOTE_ARMS] + [("hn-freelance", "seeking-freelancer"),
              ("hn-freelance", "who-is-hiring-contract")] + [("hn-pain", a) for a in HN_PAIN_ARMS]
              + [("gh-bounty", a) for a in GH_BOUNTY_ARMS] + [("appstore-gaps", a) for a in APPSTORE_ARMS]
              + [("relationships", a) for a in ("gmail-threads", "linkedin-logged")])
    wanted = {f"{fam}|{q}" for fam, q in static}
    for k in [k for k, a in arms.items() if a.get("origin") == "registry" and k not in wanted]:
        arms.pop(k)  # retired registry arms (for example arbeitnow: EU-only, 0 yield, 6 MB pages)
    for fam, q in static:
        arms.setdefault(f"{fam}|{q}", {"family": fam, "query": q, "runs": 0, "fetched": 0, "new": 0,
                                       "qualified": 0, "zero_streak": 0, "next_due": 0, "origin": "registry"})
    for s in ats_slugs:
        slug, _, tag = s.partition("|")
        key = f"ats|{slug}"
        a = arms.setdefault(key, {"family": "ats", "query": slug, "runs": 0, "fetched": 0, "new": 0,
                                  "qualified": 0, "zero_streak": 0, "next_due": 0, "origin": tag or "history"})
        if tag == "fit" and a.get("origin") != "fit":
            a["origin"] = "fit"
            a["next_due"] = 0  # a confirmed fit makes its company board worth an early recheck
    return len(arms) - before


# t2012u (Dec 3 2026): on Dec 2, hn-pain (84 rows) and gh-bounty (81) were 165 of 170 rows entered and
# nearly all of the 165 rejected (lifetime: hn-pain 0 of 397 staged, gh-bounty 9 of 770). Per-arm backoff
# never bit because evolve() kept adding fresh arms (next_due=0) and the round-robin gave every family a turn.
# A family whose lifetime ledger yield is under LOW_YIELD_MAX_RATE after LOW_YIELD_MIN_ROWS rows gets one arm
# per run, a x LOW_YIELD_COOLDOWN_MULT cooldown on empty runs, and no new generated arms. It is still sampled
# every run (never blacklisted), and it leaves the gate on its own once its yield rises.
LOW_YIELD_MIN_ROWS = 150
LOW_YIELD_MAX_RATE = 0.02
LOW_YIELD_COOLDOWN_MULT = 4
LOW_YIELD: set = set()


def low_yield_families(led: dict, min_rows: int = LOW_YIELD_MIN_ROWS, max_rate: float = LOW_YIELD_MAX_RATE) -> dict:
    src_fam = {src: fam for fam, srcs in FAMILY_SOURCES.items() for src in srcs}
    tot: dict = {}
    good: dict = {}
    for r in (led or {}).values():
        fam = src_fam.get(r.get("source") or "")
        if not fam:
            continue
        tot[fam] = tot.get(fam, 0) + 1
        if r.get("state") in ("staged", "qualified"):
            good[fam] = good.get(fam, 0) + 1
    return {f: {"rows": n, "kept": good.get(f, 0), "rate": round(good.get(f, 0) / n, 4)}
            for f, n in tot.items() if n >= min_rows and good.get(f, 0) / n < max_rate}


def arm_priority(a: dict, fam_prec: float) -> float:
    rate = (a.get("qualified", 0) + 1.0) / (a.get("runs", 0) + 2.0)
    novelty = 0.6 if a.get("runs", 0) == 0 else 0.0
    boost = 0.5 if a.get("origin") == "fit" else 0.3 if a.get("promoted") else 0.0
    return FAMILY_WEIGHT.get(a["family"], 1.0) * (0.5 + fam_prec) * (rate + novelty + boost)


def pick_arms(state: dict, now: float, max_arms: int, fam_prec: dict, retired=None, low_yield=None) -> list[str]:
    due = [(k, a) for k, a in state.get("arms", {}).items() if a.get("next_due", 0) <= now]
    if retired:  # t1460u: strategies the operating loop retired for low fit are skipped until their window ends
        try:
            import discovery_strategies as _ds
            _sid = _ds.strategy_of
        except Exception:  # noqa: BLE001
            def _sid(k, a):
                return (a or {}).get("strategy") or ""
        due = [(k, a) for k, a in due if _sid(k, a) not in retired]
    by_fam: dict = {}
    for k, a in sorted(due, key=lambda kv: -arm_priority(kv[1], fam_prec.get(kv[1]["family"], 0.5))):
        by_fam.setdefault(a["family"], []).append(k)
    for f in (low_yield or ()):
        if f in by_fam:
            by_fam[f] = by_fam[f][:1]  # t2012u: sampled, not blacklisted
    order = sorted(by_fam, key=lambda f: -FAMILY_WEIGHT.get(f, 1.0) * (0.5 + fam_prec.get(f, 0.5)))
    picked: list[str] = []
    while len(picked) < max_arms and any(by_fam.values()):
        for f in order:  # round-robin: every family with a due arm gets a turn (source diversity)
            if by_fam[f] and len(picked) < max_arms:
                picked.append(by_fam[f].pop(0))
    return picked


def reschedule(a: dict, qualified: int, now: float, error: bool = False) -> None:
    base = BASE_COOLDOWN.get(a["family"], 4 * 3600)
    if error:
        a["zero_streak"] = a.get("zero_streak", 0) + 1
        a["next_due"] = now + min(MAX_COOLDOWN, base * (2 ** min(6, a["zero_streak"])))
        return
    if qualified:
        a["zero_streak"] = 0
        a["next_due"] = now + base / 2
    else:
        a["zero_streak"] = a.get("zero_streak", 0) + 1
        mult = LOW_YIELD_COOLDOWN_MULT if a.get("family") in LOW_YIELD else 1
        a["next_due"] = now + min(MAX_COOLDOWN, mult * base * (2 ** min(6, a["zero_streak"] - 1)))


# ---------------------------------------------------------------------------
# tickets
# ---------------------------------------------------------------------------
NO_DASH = ("if LC_ALL=C grep -q -e $'\\xe2\\x80\\x93' -e $'\\xe2\\x80\\x94' \"$f\"; then "
           "echo 'em or en dash in draft'; exit 1; fi\n")


def _slug(text: str, n: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:n] or "item"


def _evidence_block(items: list[dict]) -> str:
    sids = sorted({o.get("strategy") or "" for o in items} - {""})
    lines = [f"Strategy: {', '.join(sids)}"] if sids else []
    for o in items:
        sc = o.get("score") or {}
        when = stamp(o["posted"]) if o.get("posted") else "unknown"
        lines.append(f"- {o['title']} | {o['url']} | posted {when} | score {sc.get('total')} "
                     f"(problem {sc.get('problem')}, pay {sc.get('wtp')}, fit {sc.get('fit')}, exec {sc.get('exec')}) | "
                     f"evidence: {' '.join(o.get('evidence') or [])}\n  quote: {(o.get('text') or '')[:400]}")
    return "\n".join(lines)


def build_specs(items: list[dict]) -> list[dict]:
    import overnight_topup as ot
    import discover_expand as de
    specs = []
    roles = sorted([o for o in items if o["kind"] == "role"], key=lambda o: -o["score"]["total"])
    others = [o for o in items if o["kind"] != "role"]
    for i in range(0, len(roles), ROLES_PER_TICKET):
        batch = roles[i:i + ROLES_PER_TICKET]
        sp = ot._spec(
            slug=_slug(f"opp-roles-{batch[0]['source']}-{batch[0]['company']}"),
            title=f"Screen {len(batch)} pre-qualified roles and add fits to the apply backlog (do not apply)",
            purpose="Pre-scored roles from the opportunity engine (senior, fit domain, US-remote, dated).",
            outcome="evidence/roles.tsv with header url, decision, reason and one fit or skip row per role. "
                    "Fits appended to ~/agent-queue/handoffs/screen-apply-backlog-1120.tsv under flock.",
            verify="VERIFY.sh checks every listed URL has a fit or skip row with a reason.",
            estimate=20, keys=[f"opp:{o['fp']}" for o in batch], source=f"opportunity_engine.{batch[0]['source']}",
            extra="Workstream: jobs.\nRoles (engine evidence):\n" + _evidence_block(batch) +
                  "\n\nOpen each posting with curl or a public page only. Skip if closed, not US-remote, "
                  "or an excluded/past employer (playbooks/apply-exclusions.txt, candidate/base.txt). "
                  "Do not apply. Do not open Rodney's signed-in Chrome.",
            category="source", area="Jobs", value="B", score=2.0 + batch[0]["score"]["total"], kind="system")
        sp["verify"] = de._verify_roles([o["url"] for o in batch])
        sp["stream"] = "jobs"
        sp["fps"] = [o["fp"] for o in batch]
        specs.append(sp)
    for o in others:
        ev = _evidence_block([o])
        k = o["kind"]
        common = dict(keys=[f"opp:{o['fp']}"], source=f"opportunity_engine.{o['source']}")
        if k == "buying":
            rel = (o.get("family") == "relationships") or (o.get("signals") or {}).get("relationship")
            sp = ot._spec(
                slug=_slug(f"opp-buyer-{o['source']}-{o['title']}"),
                title=(f"Draft a follow-up (do not send): {o['title'][:70]}" if rel
                       else f"Qualify a direct buyer and draft a reply: {o['title'][:70]}"),
                purpose="A public, dated ask to hire or pay for work that fits Rodney's skills.",
                outcome="evidence/draft.md with the thread URL, a Decision: reply or skip line with the reason, "
                        "the buyer's need in one line, and (if reply) a specific reply under 900 characters. Do not post.",
                verify="VERIFY.sh checks the URL, the Decision line, length, and no em or en dashes.",
                estimate=15, extra=f"Workstream: revenue.\nEvidence:\n{ev}\n\nSkip if it is not a real buyer, is "
                "filled or answered, or the community forbids pitches. Drafts are for Rodney's approval; never post. "
                "Append the URL and decision to ~/agent-queue/handoffs/buying-signal-drafts.tsv. Never mention any business entity.",
                category="draft", area="Revenue", value="A", score=3.0 + o["score"]["total"], kind="system", **common)
            sp["verify"] = de._verify_draft(o["url"])
            sp["stream"] = "revenue"
        elif k == "pain":
            sp = ot._spec(
                slug=_slug(f"opp-pain-{o['title']}"),
                title=f"Validate a public pain point and decide build, reply, or skip: {o['title'][:60]}",
                purpose="Product and service ideas must start from dated, first-person pain with evidence.",
                outcome="evidence/decision.md with the source URL, Decision: build, reply, or skip, two or more "
                        "corroborating public links (or why none), named existing tools checked, and the cheapest test.",
                verify="VERIFY.sh checks the URL and a Decision line.",
                estimate=20, extra=f"Workstream: opportunity.\nEvidence:\n{ev}\n\nKill it if an existing named tool "
                "already solves it, the pain is temporary, it is solved in-thread, or the asker is not the payer. "
                "If reply: draft only in evidence/draft.md, never post.",
                category="analysis", area="Revenue", value="B", score=2.4 + o["score"]["total"], kind="system", **common)
            sp["verify"] = _verify_decision(o["url"])
            sp["stream"] = "opportunity"
        elif k == "bounty":
            sp = ot._spec(
                slug=_slug(f"opp-bounty-{o['title']}"),
                title=f"Assess a paid bounty for a fast, clean win: {o['title'][:60]}",
                purpose="Public paid bounties are direct, small revenue with a clear acceptance test.",
                outcome="evidence/decision.md with the issue URL, Decision: attempt or skip, amount, competing "
                        "claims or open PRs, estimated hours, and the repo's contribution rules.",
                verify="VERIFY.sh checks the URL and a Decision line.",
                estimate=20, extra=f"Workstream: revenue.\nEvidence:\n{ev}\n\nDo not comment, claim, or open a PR on "
                "the external repo; that needs Rodney. Skip if already assigned or claimed with an open PR.",
                category="analysis", area="Revenue", value="B", score=2.2 + o["score"]["total"], kind="system", **common)
            sp["verify"] = _verify_decision(o["url"])
            sp["stream"] = "revenue"
        elif k == "product-gap":
            sp = ot._spec(
                slug=_slug(f"opp-gap-{o['company']}"),
                title=f"Turn competitor complaints into a SafeDose improvement: {o['company'][:50]}",
                purpose="Low-star competitor reviews are dated evidence of unmet demand in SafeDose's market.",
                outcome="evidence/fix.md with the competitor URL and one of: an opened SafeDose PR URL for the "
                        "smallest change that answers a complaint, 'Already handled:' with where SafeDose does it, "
                        "or 'Blocked:' with the reason.",
                verify="VERIFY.sh checks the URL and a PR link, Already handled, or Blocked line.",
                estimate=30, extra=f"Workstream: product.\nEvidence:\n{ev}\n\nOne small PR in rodneyg/SafeDose in "
                "the mandatory PR format, with tests. Do not merge from this ticket. No medical claims.",
                category="code", area="Product", value="A", score=2.8 + o["score"]["total"], kind="pr",
                repo="rodneyg/SafeDose", **common)
            sp["verify"] = _verify_gap(o["url"])
            sp["stream"] = "product"
        else:
            continue
        sp["fps"] = [o["fp"]]
        specs.append(sp)
    try:
        specs = [sp for sp in specs if not ot.is_blocked(title=sp["title"], category=sp.get("category", ""),
                                                         slug=sp["slug"], purpose=sp.get("purpose", ""))]
    except Exception:
        pass
    return specs


def _verify_decision(url: str) -> str:
    return ("#!/bin/bash\nset -euo pipefail\nf=evidence/decision.md\ntest -s \"$f\"\n"
            f"grep -qF -- {json.dumps(url)} \"$f\"\n"
            "grep -Eq '^Decision: (build|reply|attempt|pursue|skip)' \"$f\"\n" + NO_DASH +
            "test -f RESULT.md && grep -q '^STATUS:' RESULT.md\n")


def _verify_gap(url: str) -> str:
    return ("#!/bin/bash\nset -euo pipefail\nf=evidence/fix.md\ntest -s \"$f\"\n"
            f"grep -qF -- {json.dumps(url)} \"$f\"\n"
            "grep -Eq 'https://github.com/rodneyg/SafeDose/pull/[0-9]+|^Already handled:|^Blocked:' \"$f\"\n"
            "test -f RESULT.md && grep -q '^STATUS:' RESULT.md\n")


KIND_CAP_PER_RUN = {"product": 2, "revenue": 6, "opportunity": 4, "jobs": 4}
# Most engine tickets of one stream allowed waiting or running at once (SafeDose PRs must not pile up).
OUTSTANDING_CAP = {"product": 3, "revenue": 8, "opportunity": 5, "jobs": 6}
PREFIX_STREAM = {"opp-gap-": "product", "opp-buyer-": "revenue", "opp-bounty-": "revenue",
                 "opp-pain-": "opportunity", "opp-roles-": "jobs"}


def outstanding(q: Path, home: Path) -> dict:
    """Engine tickets per stream still queued, ready, or running without a RESULT.md."""
    out: dict = {}
    for root in (q / "next-queue", q / "ready", Path(home)):
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for d in entries:
            m = re.match(r"T-\d+-(opp-[a-z]+-)", d.name)
            if not m or not d.is_dir() or (d / "RESULT.md").exists():
                continue
            st = PREFIX_STREAM.get(m.group(1))
            if st:
                out[st] = out.get(st, 0) + 1
    return out


def product_outstanding_cap(home: Path, gh=None, now: float | None = None) -> int:
    """SafeDose PR tickets: default 3. Raise to 5 only when recent engine PRs merged cleanly
    and no open engine PR is conflicted. Never raise when merge pace or conflicts are unknown."""
    base, raised = 3, 5
    now = now or time.time()
    prs = []
    for d in Path(home).glob("T-*-opp-gap-*"):
        try:
            text = (d / "evidence" / "fix.md").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = re.search(r"github\.com/rodneyg/SafeDose/pull/(\d+)", text)
        if m:
            prs.append(m.group(1))
    if not prs:
        return base
    try:
        fn = gh or _gh_api
        merged_24 = 0
        open_unmerged = 0
        open_conflict = 0
        for num in prs:
            pr = fn(["repos/rodneyg/SafeDose/pulls/" + num])
            merged = pr.get("merged_at") or ""
            if merged:
                ts = parse_time(merged)
                if ts and now - ts < 86400:
                    merged_24 += 1
            elif (pr.get("state") or "").lower() == "open":
                open_unmerged += 1
                if pr.get("mergeable") is False or (pr.get("mergeable_state") or "") in ("dirty", "blocked"):
                    open_conflict += 1
        if open_conflict:
            return base
        if merged_24 >= 2 and open_unmerged <= 2:
            return raised
    except Exception:
        return base
    return base


def interleave(specs: list[dict], limit: int, busy: dict | None = None, caps: dict | None = None) -> list[dict]:
    caps = caps or OUTSTANDING_CAP
    by: dict = {}
    taken: dict = {}
    for sp in sorted(specs, key=lambda x: -float(x.get("score") or 0)):
        st = sp.get("stream", "other")
        taken[st] = taken.get(st, 0) + 1
        if taken[st] > KIND_CAP_PER_RUN.get(st, 4) or \
                taken[st] + (busy or {}).get(st, 0) > caps.get(st, OUTSTANDING_CAP.get(st, 6)):
            continue  # e.g. no more than 2 SafeDose PR tickets per run, so PRs do not pile up
        by.setdefault(sp.get("stream", "other"), []).append(sp)
    order = sorted(by, key=lambda k: -float(by[k][0].get("score") or 0))
    out: list[dict] = []
    while len(out) < limit and any(by.values()):
        for k in order:
            if by[k] and len(out) < limit:
                out.append(by[k].pop(0))
    return out


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------
def coverage(q: Path, home: Path, when) -> tuple[float, int]:
    try:
        import overnight_topup as ot
        mins, n = ot.staged_minutes(q, when, home=home)
        return ot.coverage_hours(mins, ot.lane_capacity(q, None)), n
    except Exception:
        return 0.0, 0


def run(queue: Path, home: Path | None = None, dry_run: bool = False, stage: bool = True,
        max_arms: int = DEFAULT_MAX_ARMS, now: float | None = None, get=None, gh=None, log=None,
        alloc_fn=None, budget_sec: float = RUN_BUDGET_SEC, only_arms: list | None = None) -> dict:
    q = Path(queue)
    home = Path(home) if home else Path.home()
    t0 = time.time()
    now = now or time.time()
    when = now_et(now)
    state = load_json(p_state(q), {})
    backlog = load_json(p_backlog(q), {})
    led = load_ledger(q)
    seen_urls, history = known_elsewhere(q, home)
    applied = sheet_roles(q)
    ctx = {"get": get or http_json, "gh": gh or _gh_api, "queue": q, "home": home, "now": now}
    slugs, leads = harvest(q, home, state)
    slugs |= yc_probe_slugs(q, ctx["get"], now)
    known_boards = {k.split("|", 1)[1].split(":", 1)[1].lower() for k in state.get("arms", {})
                    if k.startswith("ats|") and not k.startswith("ats|probe:")}
    slugs = {s for s in slugs if not (s.startswith("probe:") and s.split(":", 1)[1].lower() in known_boards)}
    added = ensure_arms(state, slugs)
    import discovery_strategies as ds
    revisited = ds.revisit_on_change(state, now)
    outc = outcomes(home)
    fam_prec = {f: precision(f, srcs, outc) for f, srcs in FAMILY_SOURCES.items()}
    # An empty or thin queue triggers a coverage investigation, never a "no work" conclusion.
    cov0, _ = coverage(q, home, when)
    investigating = cov0 < ds.COVERAGE_LOW_H and not only_arms
    if investigating:
        max_arms = max(max_arms, ds.COVERAGE_MAX_ARMS)
        budget_sec = max(budget_sec, ds.COVERAGE_BUDGET_SEC)
    try:  # t1460u operating loop retirements (low-fit or exhausted strategies)
        import operating_loop as _oploop
        _retired = _oploop.retired_strategies(q)
    except Exception:  # noqa: BLE001
        _retired = {}
    LOW_YIELD.clear()
    _low = low_yield_families(led)
    LOW_YIELD.update(_low)
    if _low and log:
        log("discovery", "low-yield-gate", "; ".join(f"{f} {v['kept']}/{v['rows']} kept: 1 arm per run, "
                                                     f"x{LOW_YIELD_COOLDOWN_MULT} cooldown, no new arms" for f, v in sorted(_low.items())))
    picked = [k for k in only_arms if k in state["arms"]] if only_arms else pick_arms(state, now, max_arms, fam_prec,
                                                                                       retired=_retired, low_yield=_low)
    yields = []
    fresh: list[dict] = []
    batches = [("harvest|leads", leads)] if leads else []
    for key in picked:
        if time.time() - t0 > budget_sec:
            break
        a = state["arms"][key]
        t1 = time.time()
        try:
            got = FETCHERS[a["family"]](a["query"], ctx)
            err = ""
        except Exception as exc:  # noqa: BLE001
            got, err = [], f"{type(exc).__name__}: {str(exc)[:100]}"
        batches.append((key, got, err, time.time() - t1))
    per_co: dict = {}
    for b in batches:
        key, got = b[0], b[1]
        err = b[2] if len(b) > 2 else ""
        secs = b[3] if len(b) > 3 else 0.0
        new = qual = 0
        sid = ds.strategy_of(key, state.get("arms", {}).get(key))
        why_counts: dict = {}

        def bump(reason):
            why_counts[reason] = why_counts.get(reason, 0) + 1
        for o in got:
            o["fp"] = fingerprint(o)
            o["strategy"] = sid
            u = norm_url(o["url"])
            if blocked_by_ledger(led, o["fp"], now) or o["fp"] in backlog:
                bump("dup-known")
                continue
            if u and (u in seen_urls or u in history):
                bump("dup-other-pipeline")
                continue
            if o["kind"] == "role":
                ck = role_key(o["company"], o["title"])
                if ck in applied:
                    bump("dup-jobs-sheet")
                    continue
                per_co[norm(o["company"])] = per_co.get(norm(o["company"]), 0) + 1
                if per_co[norm(o["company"])] > 2:
                    bump("company-cap")
                    continue
            new += 1
            fam = o["family"]
            ok, why, sc = qualify(o, fam_prec.get(fam, 0.5), now)
            o["score"] = sc
            led[o["fp"]] = {"first": stamp(when), "epoch": now, "source": o["source"], "kind": o["kind"],
                            "state": "qualified" if ok else "rejected", "score": f"{sc['total']:.2f}", "task": "",
                            "url": o["url"], "title": o["title"], "reason": why, "strategy": sid}
            if not ok:
                bump(re.split(r"[(:;,]| \d", why or "rejected")[0].strip()[:40] or "rejected")
            if ok:
                qual += 1
                o["found"] = now
                backlog[o["fp"]] = o
                fresh.append(o)
        if key in state.get("arms", {}):
            a = state["arms"][key]
            a["runs"] = a.get("runs", 0) + 1
            a["fetched"] = a.get("fetched", 0) + len(got)
            a["new"] = a.get("new", 0) + new
            a["qualified"] = a.get("qualified", 0) + qual
            a["last_run"] = stamp(when)
            a["last_error"] = err
            reschedule(a, qual, now, error=bool(err))
        dup = sum(v for k, v in why_counts.items() if k.startswith("dup-"))
        yields.append({"key": key, "fetched": len(got), "new": new, "qualified": qual, "secs": round(secs, 1),
                       "error": err, "strategy": sid, "dup": dup,
                       "reasons": ";".join(f"{k}:{v}" for k, v in sorted(why_counts.items(), key=lambda kv: -kv[1])[:6])})
    for probe, board in (ctx.get("probe_hits") or {}).items():
        old = state["arms"].pop(f"ats|{probe}", None) or {}
        state["arms"].setdefault(f"ats|{board}", dict(old, query=board, origin="yc-probe"))
    if ctx.get("new_arms"):
        summary_added = ensure_arms(state, set(ctx["new_arms"]))
        added += summary_added
    # re-check the backlog against today's rules (rules tighten as outcomes come in) and expire stale items
    for fp, o in list(backlog.items()):
        why = kill_reason(o, now)
        if why:
            backlog.pop(fp)
            if fp in led:
                led[fp]["state"], led[fp]["reason"], led[fp]["epoch"] = "rejected", "recheck: " + why, now
            continue
        if now - float(o.get("found") or now) > BACKLOG_TTL_D.get(o["kind"], 14) * 86400:
            backlog.pop(fp)
            if fp in led:
                led[fp]["state"], led[fp]["reason"], led[fp]["epoch"] = "rejected", "expired in backlog", now
    # adaptive discovery: declining families get materially different strategies to test next run
    hist_rows = ds.read_yield(q, now - 3 * 86400) + [
        {"epoch": now, "family": y["key"].split("|", 1)[0], "qualified": y["qualified"]} for y in yields]
    generated = ds.evolve(state, hist_rows, led, now, log=log, skip_families=set(LOW_YIELD))
    # stage
    cov, nq = coverage(q, home, when)
    staged = []
    dispatch_on = (q / "DISPATCH_ON").exists()
    if stage and backlog and dispatch_on:
        limit = STAGE_MAX_SHORT if cov < COVER_TARGET_H else STAGE_MAX_TOPUP
        pool = sorted(backlog.values(), key=lambda o: -o["score"]["total"])
        if cov >= COVER_TARGET_H:
            pool = [o for o in pool if o["score"]["total"] >= 0.75]
        caps = dict(OUTSTANDING_CAP)
        caps["product"] = product_outstanding_cap(home, gh=ctx.get("gh"), now=now)
        specs = interleave(build_specs(pool), limit, outstanding(q, home), caps=caps)
        # The 9:30 PM top-up also reads this backlog (overnight_backlogs.fetch_opportunity_backlog) and can
        # stage the same item under its own task id. A slug already on disk is consumed, not re-staged.
        taken = existing_slugs(q, home)
        for sp in [sp for sp in specs if sp["slug"] in taken]:
            specs.remove(sp)
            for fp in sp.get("fps", []):
                backlog.pop(fp, None)
                if fp in led:
                    led[fp].update({"state": "staged", "task": taken[sp["slug"]], "epoch": now})
        if specs:
            import overnight_topup as ot
            res = ot.stage_specs(q, specs, want_minutes=sum(int(s["estimate"]) for s in specs), log=log,
                                 dry_run=dry_run, when=when, max_jobs=limit, alloc_fn=alloc_fn)
            by_slug = {s["slug"]: s for s in specs}
            for r in res:
                sp = by_slug.get(r.get("slug")) or {}
                for fp in sp.get("fps", []):
                    if not dry_run:
                        backlog.pop(fp, None)
                    if fp in led:
                        led[fp].update({"state": "staged", "task": r["id"], "epoch": now})
                staged.append({"id": r["id"], "title": r.get("title"), "fps": sp.get("fps", [])})
    summary = {"when": stamp(when), "arms_run": len(yields), "arms_total": len(state.get("arms", {})),
               "arms_added": added, "fetched": sum(y["fetched"] for y in yields),
               "new": sum(y["new"] for y in yields), "qualified": sum(y["qualified"] for y in yields),
               "staged": [s["id"] for s in staged], "backlog": len(backlog),
               "backlog_min": backlog_minutes(backlog), "coverage_h": round(cov, 2), "secs": round(time.time() - t0, 1),
               "family_precision": {k: round(v, 2) for k, v in fam_prec.items()}, "investigating": investigating,
               "generated": generated, "revisited": revisited, "yields": yields}
    if not dry_run:
        try:
            op = ds.queue_daily_summary(q, home, led, state, now)
            if op and log:
                log("discovery", "strategy-summary-queued", op["range"])
        except Exception as exc:  # noqa: BLE001  the summary must never break discovery
            if log:
                log("discovery", "strategy-summary-error", f"{type(exc).__name__}: {str(exc)[:120]}")
    if not dry_run:
        runs = state.setdefault("runs", [])
        runs.append({k: v for k, v in summary.items() if k != "yields"})
        del runs[:-300]
        save_json(p_state(q), state)
        save_json(p_backlog(q), backlog)
        save_ledger(q, led)
        write_yield(q, when, yields)
        write_hours_snapshot(q, home, now)
    if investigating and not dry_run:
        rep = ds.coverage_investigation(q, state, led, cov0, now)
        summary["coverage_report"] = "dispatch/discovery-coverage.json"
        if log:
            log("discovery", "coverage-investigation",
                f"coverage {cov0:.2f}h: ran {len(yields)} arms, {sum(rep['never_searched_arms_by_strategy'].values())} never-searched arms left")
    return summary


def iter_engine_tickets(q: Path, home: Path):
    """Yield dicts for opportunity-engine tickets in home, ready, next-queue, and dropped."""
    roots = [Path(home), Path(q) / "ready", Path(q) / "next-queue", Path(q) / "next-queue" / "dropped"]
    seen = set()
    for root in roots:
        try:
            entries = list(root.glob("T-*-opp-*"))
        except OSError:
            continue
        for d in entries:
            if d.name in seen or not d.is_dir():
                continue
            seen.add(d.name)
            try:
                task = (d / "TASK.md").read_text(encoding="utf-8", errors="replace")[:4000]
            except OSError:
                continue
            if "opportunity_engine" not in task and "Strategy:" not in task:
                continue
            lane = "headless"
            try:
                lane = (d / "LANE").read_text(encoding="utf-8").strip() or "headless"
            except OSError:
                pass
            est = 20
            try:
                est = int((d / "ESTIMATE_MIN").read_text().strip() or 20)
            except (OSError, ValueError):
                pass
            status, done_at = "", None
            res = d / "RESULT.md"
            if res.is_file():
                try:
                    body = res.read_text(encoding="utf-8", errors="replace")[:2000]
                    m = re.search(r"^STATUS:\s*(\w+)", body, re.M)
                    status = (m.group(1) if m else "unknown")
                    done_at = res.stat().st_mtime
                except OSError:
                    pass
            sid = ""
            m = re.search(r"Strategy: (DS-[A-Z0-9-]+)", task)
            if m:
                sid = m.group(1)
            else:
                m2 = re.search(r"Source: opportunity_engine\.([\w-]+)", task)
                if m2:
                    import discovery_strategies as ds
                    sid = ds.strategy_from_source(m2.group(1))
            yield {"id": d.name.split("-")[0] + "-" + d.name.split("-")[1] if d.name.startswith("T-") else d.name,
                   "folder": d.name, "path": str(d), "lane": lane, "est": est, "status": status or "pending",
                   "created": d.stat().st_ctime, "done_at": done_at, "strategy": sid,
                   "dropped": "dropped" in str(d)}


def headless_hours(q: Path, home: Path, since: float, until: float | None = None) -> dict:
    """Measured staged and completed headless minutes for engine tickets in [since, until]."""
    until = until or time.time()
    staged = []
    completed = []
    for r in iter_engine_tickets(q, home):
        if r["lane"] != "headless" or r["dropped"]:
            continue
        if since <= r["created"] <= until:
            staged.append(r)
        if r["status"] == "SUCCESS" and r.get("done_at") and since <= r["done_at"] <= until:
            completed.append(r)
    by_s, by_c = {}, {}
    for r in staged:
        by_s[r["strategy"] or "unknown"] = by_s.get(r["strategy"] or "unknown", 0) + r["est"]
    for r in completed:
        by_c[r["strategy"] or "unknown"] = by_c.get(r["strategy"] or "unknown", 0) + r["est"]
    return {"since": since, "until": until, "staged_n": len(staged), "staged_min": sum(r["est"] for r in staged),
            "completed_n": len(completed), "completed_min": sum(r["est"] for r in completed),
            "staged_h": round(sum(r["est"] for r in staged) / 60.0, 2),
            "completed_h": round(sum(r["est"] for r in completed) / 60.0, 2),
            "by_strategy_staged_min": by_s, "by_strategy_completed_min": by_c,
            "staged_ids": [r["folder"] for r in staged], "completed_ids": [r["folder"] for r in completed]}


def write_hours_snapshot(q: Path, home: Path, now: float) -> dict:
    p_base = Path(q) / "dispatch" / "discovery-hours-baseline.json"
    try:
        since = float(json.loads(p_base.read_text(encoding="utf-8")).get("epoch") or now)
    except (OSError, ValueError):
        since = now - 10 * 3600
    snap = headless_hours(q, home, since, now)
    snap["when_et"] = stamp(now_et(now))
    dest = Path(q) / "dispatch" / "discovery-hours.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    save_json(dest, snap)
    # After 8:00 PM ET, freeze the afternoon yield report once per day for the 9:15 PM readout.
    when = now_et(now)
    if when.hour + when.minute / 60.0 >= 20.0:
        dayp = Path(q) / "dispatch" / f"discovery-afternoon-yield-{when.strftime('%Y-%m-%d')}.json"
        if not dayp.exists():
            save_json(dayp, snap)
            lines = [f"Afternoon discovery yield {when.strftime('%Y-%m-%d')} (measured, not estimated)",
                     f"Window: {now_et(since).strftime('%H:%M')} to {when.strftime('%H:%M')} ET",
                     f"Headless staged: {snap['staged_n']} tickets, {snap['staged_h']} hours",
                     f"Headless completed: {snap['completed_n']} tickets, {snap['completed_h']} hours",
                     "By strategy staged min: " + ", ".join(f"{k} {v}" for k, v in snap["by_strategy_staged_min"].items()),
                     "By strategy completed min: " + ", ".join(f"{k} {v}" for k, v in snap["by_strategy_completed_min"].items())]
            (Path(q) / "dispatch" / "discovery-afternoon-yield.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return snap


def existing_slugs(q: Path, home: Path) -> dict:
    """slug -> task id for every engine task folder in the queue or home (staged, running, or finished)."""
    out = {}
    dirs = [q / "next-queue", q / "ready", q / "next-queue" / "dropped", q / "dispatch" / "claimed", home]
    for d in dirs:
        try:
            for p in d.glob("T-*-opp-*"):
                m = re.match(r"(T-[0-9]+)-(.+)$", p.name)
                if m:
                    out.setdefault(m.group(2), m.group(1))
        except OSError:
            continue
    return out


def backlog_minutes(backlog: dict) -> int:
    roles = sum(1 for o in backlog.values() if o["kind"] == "role")
    other = {"buying": 15, "pain": 20, "bounty": 20, "product-gap": 30}
    return int(math.ceil(roles / ROLES_PER_TICKET) * 20 + sum(other.get(o["kind"], 20)
                                                             for o in backlog.values() if o["kind"] != "role"))


def write_yield(q: Path, when, yields: list[dict]) -> None:
    p = p_yield(q)
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.exists()
    with p.open("a", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        if new:
            fh.write("when_et\tepoch\tfamily\tarm\tfetched\tnew\tqualified\tsecs\terror\tstrategy\tdup\treasons\n")
        for y in yields:
            fam = y["key"].split("|", 1)[0]
            fh.write(f"{stamp(when)}\t{now_et(when).timestamp():.0f}\t{fam}\t{y['key']}\t{y['fetched']}\t{y['new']}\t"
                     f"{y['qualified']}\t{y['secs']}\t{y['error']}\t{y.get('strategy', '')}\t{y.get('dup', 0)}\t"
                     f"{y.get('reasons', '')}\n")


def audit(q: Path, hours: float = 24) -> str:
    cutoff = time.time() - hours * 3600
    fam: dict = {}
    try:
        for line in p_yield(q).read_text(encoding="utf-8").splitlines()[1:]:
            c = line.split("\t")
            if len(c) < 9 or float(c[1]) < cutoff:
                continue
            f = fam.setdefault(c[2], {"runs": 0, "fetched": 0, "new": 0, "qualified": 0, "errors": 0})
            f["runs"] += 1
            f["fetched"] += int(c[4])
            f["new"] += int(c[5])
            f["qualified"] += int(c[6])
            f["errors"] += bool(c[8].strip())
    except OSError:
        pass
    backlog = load_json(p_backlog(q), {})
    st = load_json(p_state(q), {})
    lines = [f"opportunity engine, last {hours:g}h (family: arm runs, fetched, new, qualified, errors)"]
    for k, v in sorted(fam.items(), key=lambda kv: -kv[1]["qualified"]):
        lines.append(f"  {k}: runs={v['runs']} fetched={v['fetched']} new={v['new']} qualified={v['qualified']} "
                     f"errors={v['errors']}")
    kinds: dict = {}
    for o in backlog.values():
        kinds[o["kind"]] = kinds.get(o["kind"], 0) + 1
    lines.append(f"  backlog: {len(backlog)} qualified ({kinds}), about {backlog_minutes(backlog)} agent-minutes")
    lines.append(f"  arms: {len(st.get('arms', {}))} total, "
                 f"{sum(1 for a in st.get('arms', {}).values() if a.get('next_due', 0) <= time.time())} due now")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-stage", action="store_true")
    ap.add_argument("--audit", action="store_true")
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--max-arms", type=int, default=DEFAULT_MAX_ARMS)
    ap.add_argument("--arm", action="append", help="run only this arm key (repeatable), e.g. 'hn-pain|alternative to'")
    ap.add_argument("--strategy", action="append", help="run only arms of this strategy ID (repeatable), e.g. DS-HN-PAIN-ADJ")
    ap.add_argument("--summary", action="store_true", help="print the strategy table; with --queue-summary also queue the Proof Sheet tab")
    ap.add_argument("--queue-summary", action="store_true")
    ap.add_argument("--hours-report", action="store_true", help="print measured headless hours since the morning baseline")
    args = ap.parse_args(argv)
    q = Path(args.queue).expanduser()
    import discovery_strategies as ds
    if args.audit:
        print(audit(q, args.hours))
        return 0
    if args.hours_report:
        snap = write_hours_snapshot(q, Path.home(), time.time())
        print(json.dumps(snap, indent=1))
        return 0
    if args.summary:
        st, led = load_json(p_state(q), {}), load_ledger(q)
        tab = ds.strategy_table(q, Path.home(), led, st, time.time(), days=args.hours / 24.0)
        for t in tab:
            print("\t".join(str(t[k]) for k in ("id", "runs", "zero_runs", "candidates", "new", "dup", "qualified",
                                                "unique_qualified", "staged", "done", "good", "bad", "prs", "trend",
                                                "secs", "top_rejections")))
        if args.queue_summary:
            op = ds.queue_daily_summary(q, Path.home(), led, st, time.time(), force=True)
            save_json(p_state(q), st)
            print("queued", op["range"], len(op["values"]), "rows")
        return 0
    if args.strategy:
        st = load_json(p_state(q), {})
        want = set(args.strategy)
        cand = [(k, a) for k, a in st.get("arms", {}).items() if ds.strategy_of(k, a) in want]
        if not cand:  # a generated strategy not yet created: seed its first arms so it can be measured
            for fam in ("hn-pain", "appstore-gaps", "remote-api", "gh-bounty"):
                for qy, sid in ds.generator_candidates(fam):
                    if sid in want and len(cand) < args.max_arms:
                        a = {"family": fam, "query": qy, "runs": 0, "fetched": 0, "new": 0, "qualified": 0,
                             "zero_streak": 0, "next_due": 0, "origin": "generated", "strategy": sid,
                             "why": "manual measurement", "created": time.time()}
                        st["arms"][f"{fam}|{qy}"] = a
                        cand.append((f"{fam}|{qy}", a))
            if cand and not args.dry_run:
                save_json(p_state(q), st)
        cand.sort(key=lambda kv: (kv[1].get("runs", 0) > 0, kv[1].get("next_due", 0)))
        args.arm = [k for k, _ in cand[:args.max_arms]] or ["none"]
    lock = q / "dispatch" / "opportunity-engine.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("w") as lf:
        try:
            fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("opportunity_engine: another run holds the lock")
            return 0

        def log(task, event, detail):
            print(f"{task}\t{event}\t{detail}", flush=True)
            if not args.dry_run:
                try:
                    with (q / "events.log").open("a", encoding="utf-8") as fh:
                        fh.write(f"{now_et().strftime('%Y-%m-%d %H:%M:%S ET')}\t{task}\topportunity-{event}\t{detail}\n")
                except OSError:
                    pass

        res = run(q, dry_run=args.dry_run, stage=not args.no_stage, max_arms=args.max_arms, log=log,
                  only_arms=args.arm)
    y = res.pop("yields")
    print(json.dumps(res, indent=1))
    for r in y:
        print(f"  {r['key']}: fetched={r['fetched']} new={r['new']} qualified={r['qualified']} {r['secs']}s {r['error']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
