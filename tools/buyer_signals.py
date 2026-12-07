#!/usr/bin/env python3
"""Public buyer-signal scraper and qualifier (T-22307).

Sources (no login, no posting): Hacker News Algolia (Ask/Show HN stories and
comments), Reddit (skipped cleanly on 403/429), GitHub issue search, GitHub
Discussions Q&A (public read via gh GraphQL), SAM.gov public opportunity
search, and verified procurement RSS feeds (PROC_FEEDS).
v2 (T-9948): a score of 3+ needs an explicit ask (ASK_RE); otherwise capped at 2.
Scores 0-5 for two offers: agent-reliability and accelerator.
Output: state/buyer-signals/YYYY-MM-DD.tsv. Dedupe by URL via seen.json.

One-line refill command:
  python3 ~/agent-queue/tools/buyer_signals.py --days 7 --min-score 2
"""
from __future__ import annotations
import argparse, csv, datetime as dt, html, json, re, sys, time
import urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

QUEUE = Path.home() / "agent-queue"
STATE = QUEUE / "state" / "buyer-signals"
POLICY = QUEUE / "config" / "policy_rules.json"
UA = "Mozilla/5.0 (compatible; buyer-signals/1.0; public research)"
SUBS = ["AI_Agents", "LangChain", "LocalLLaMA", "cscareerquestions", "ExperiencedDevs", "learnmachinelearning"]
REPOS = ["langchain-ai/langgraph", "crewAIInc/crewAI", "openai/openai-agents-python"]
# Discussions only exist on repos with the feature on. langgraph, crewAI and openai-agents-python have it off
# (checked 2026-12-01), so their Q&A is covered by issue search; autogen and ag2 have Discussions on.
DISC_REPOS = ["microsoft/autogen", "ag2ai/ag2", "langchain-ai/langgraph", "crewAIInc/crewAI", "openai/openai-agents-python"]
SAM_KEYWORDS = ["artificial intelligence", "AI agent", "software reliability", "software assurance", "LLM"]
# Verified-by-hand RSS feeds of public procurement notices. None verified on 2026-12-01 (candidates returned
# 404, 403 or news feeds); add a URL here only after confirming it returns bid notices.
PROC_FEEDS: list[str] = []
# T-994841232299592121795516479602: rotate sources with no 3+ rows across the
# last two runs. GitHub and HN produced candidates but none passed the buyer
# intent threshold; the other four sources also produced no qualifying rows.
DISABLED_SOURCES = {"github", "hn", "reddit", "gh-discussions", "sam", "procurement-rss"}
# Explicit ask: the only thing that can lift a score to 3 or more.
ASK_RE = re.compile(
    r"\b(looking for|we(?:'| a)?re looking|i(?:'m| am) looking|need(?:s|ed)? (?:a |an |some )?(?:help|review\w*|contractor|consultant|freelanc\w*|engineer|advice)|"
    r"(?:can|could|would) (?:someone|anyone|somebody) (?:review|look|help|recommend)|"
    r"hiring (?:a |an )?(?:contractor|consultant|freelanc\w*)|budget|\brfp\b|\brfq\b|request for (?:proposals?|quotations?|quotes)|"
    r"solicitation|sources sought|willing to pay|will pay|paid (?:gig|work|engagement)|bounty|seeking (?:a |an )?(?:vendor|contractor|consultant|help))", re.I)
ASK_ACC_RE = re.compile(r"\b(how (?:do|can|should) i|where (?:do|to) (?:i )?start|any advice|roadmap)\b", re.I)
COLS = ["offer", "score", "url", "date", "author", "title", "pain_quote", "why"]
EXTRA_HOLD = ["company-01", "company-02", "company-03", "company-03", "company-04", "company-05", "company-06", "company-07",
              "company-08 health", "company-09 studios", "company-10", "company-14", "company-13", "company-11",
              "formerco", "partnerco", "Person-02", "Person-01", "Person-52", "Person-56"]

# (regex, points, label)
REL_RULES = [
    (r"\b(infinite loop|stuck in a loop|loops?|looping)\b", 1, "loop"),
    (r"\b(silent(ly)? fail\w*|fails? silently|no error|swallow\w* error)", 1, "silent failure"),
    (r"\b(no evals?|without evals?|how (do|to) (you )?eval\w*|evals?\b.{0,20}\b(missing|hard|struggl\w*))", 1, "evals gap"),
    (r"\b(in production|production|prod)\b", 1, "production"),
    (r"\b(hallucinat\w*|flaky|non-?determinis\w*|unreliable|inconsistent|regress\w*)", 1, "flaky behavior"),
    (r"\b(rag|retriev\w*)\b.{0,60}\b(wrong|bad|flaky|fail\w*|poor|irrelevant)", 1, "flaky RAG"),
    (r"\b(agents?|langgraph|crewai|tool calls?|artificial intelligence|llms?|machine learning|software (?:reliability|assurance)|ai)\b", 1, "agent context"),
    (r"\b(can someone (review|look)|need (a )?(review|help|advice)|any (advice|tips|help)|how (do|can) (i|we)|anyone (else )?(seen|hit|dealing))", 1, "asking for help"),
    (r"\b(reviewer|code review|audit)\b", 1, "wants reviewer"),
]
ACC_RULES = [
    (r"\b(\d{1,2}\+? years?|years of experience|yoe|senior|staff|backend|software engineer)\b", 1, "experienced engineer"),
    (r"\b(transition|pivot|move|switch|break) (in)?to\b.{0,40}\b(ai|ml|llm|machine learning)", 2, "wants AI move"),
    (r"\b(ai engineer\w*|ml engineer\w*|llm engineer\w*)\b", 1, "AI engineer target"),
    (r"\b(how (do|can|should) i|roadmap|where (do|to) (i )?start|advice|path)\b", 1, "asking how"),
    (r"\b(upskill\w*|reskill\w*|learn(ing)? (ai|llms?|ml))\b", 1, "learning intent"),
]
YEARS = re.compile(r"\b(\d{1,2})\+?\s*(?:years?|yrs?|yoe)\b", re.I)


def load_hold() -> list[str]:
    needles = {n.lower() for n in EXTRA_HOLD}
    try:
        d = json.loads(POLICY.read_text())
        needles.update(n.lower() for n in d.get("always_block_names", []))
        needles.update(n.lower() for n in d.get("always_block_orgs", []))
        for h in d.get("interview_hold", []):
            needles.update(x.lower() for x in h.get("needles", []))
    except Exception:
        pass
    return sorted(needles)


def on_hold(item: dict, hold: list[str]) -> str | None:
    hay = " ".join(str(item.get(k, "")) for k in ("author", "title", "text")).lower()
    for n in hold:
        if re.search(r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z0-9])", hay):
            return n
    return None


def quote(text: str, pattern_hits: list[str], limit: int = 29) -> str:
    """Exact contiguous span of the source, under 30 words, centered on the first pain match."""
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()
    words = text.split(" ")
    if not text:
        return ""
    idx = 0
    low = text.lower()
    for pat in pattern_hits:
        m = re.search(pat, low)
        if m:
            idx = len(low[: m.start()].split(" ")) - 1
            break
    start = max(0, min(idx - 6, len(words) - limit))
    return " ".join(words[start:start + limit]).replace("\t", " ")


SKIP_TITLE = re.compile(r"who (wants to be hired|is hiring)|seeking freelancer|freelancer\? seeking|\bhiring\b", re.I)


def score(item: dict) -> list[tuple[str, int, str, str]]:
    """Return [(offer, score, why, quote)] for offers scoring >= 1."""
    text = f"{item.get('title','')} . {item.get('text','')}"
    low = text.lower()
    if SKIP_TITLE.search(item.get("title", "")):
        return []
    out = []
    for offer, rules in (("agent-reliability", REL_RULES), ("accelerator", ACC_RULES)):
        pts, why, pats = 0, [], []
        for pat, p, label in rules:
            if re.search(pat, low):
                pts += p; why.append(label); pats.append(pat)
        if offer == "accelerator":
            ys = [int(y) for y in YEARS.findall(low)]
            if ys and max(ys) >= 3:
                pts += 1; why.append(f"{max(ys)}+ yrs")
            if "wants AI move" not in why and not ("AI engineer target" in why and "asking how" in why):
                pts = min(pts, 1)  # needs an actual AI-move signal
            if "wants AI move" in why and not ys:
                pts = min(pts, 3)
        else:
            if "agent context" not in why:
                pts = min(pts, 1)
            if "agent context" in why and ASK_RE.search(low):
                pts += 1; why.append("explicit ask")
            elif "asking for help" not in why and "wants reviewer" not in why:
                pts = min(pts, 2)  # a pain statement with no ask is not a buyer
        pts = min(pts, 5)
        asked = bool(ASK_RE.search(low)) or (offer == "accelerator" and bool(ASK_ACC_RE.search(low)))
        if pts >= 3 and not asked:
            pts = 2  # v2: 3+ needs an explicit ask
        if pts >= 1:
            out.append((offer, pts, ", ".join(why), quote(text, pats)))
    return out


def get(url: str, timeout: int = 20) -> str | None:
    # sam.gov answers 406 to an explicit application/json Accept, so ask for anything.
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except Exception as e:
        print(f"warn: {url[:80]} -> {e}", file=sys.stderr)
        return None


def fetch_hn(days: int, now: dt.datetime) -> list[dict]:
    since = int((now - dt.timedelta(days=days)).timestamp())
    items = []
    queries = [("agent production failure", "(ask_hn,comment)"), ("LLM agent evals", "(ask_hn,comment)"),
               ("transition into AI engineer", "(ask_hn,comment)"), ("langgraph", "(ask_hn,comment)"),
               ("looking for help AI agents reliability", "(ask_hn,show_hn,comment)"),
               ("need contractor LLM budget", "(ask_hn,show_hn)"), ("agent evals", "(show_hn)")]
    for q, tags in queries:
        url = "https://hn.algolia.com/api/v1/search_by_date?" + urllib.parse.urlencode(
            {"query": q, "tags": tags, "numericFilters": f"created_at_i>{since}", "hitsPerPage": 50})
        raw = get(url)
        time.sleep(0.5)
        if not raw:
            continue
        for h in json.loads(raw).get("hits", []):
            oid = h.get("objectID")
            items.append({"source": "hn", "url": f"https://news.ycombinator.com/item?id={oid}",
                          "date": (h.get("created_at") or "")[:10], "author": h.get("author") or "",
                          "title": h.get("title") or (h.get("story_title") or ""),
                          "text": h.get("comment_text") or h.get("story_text") or ""})
    return items


def fetch_reddit(days: int, now: dt.datetime, sleep: float = 2.0) -> list[dict]:
    items, cutoff = [], now - dt.timedelta(days=days)
    for sub in SUBS:
        raw = get(f"https://www.reddit.com/r/{sub}/new.json?limit=100")
        time.sleep(sleep)
        if raw and raw.lstrip().startswith("{"):
            for c in json.loads(raw).get("data", {}).get("children", []):
                d = c.get("data", {})
                t = dt.datetime.fromtimestamp(d.get("created_utc", 0), dt.timezone.utc)
                if t < cutoff:
                    continue
                items.append({"source": "reddit", "url": "https://www.reddit.com" + d.get("permalink", ""),
                              "date": t.strftime("%Y-%m-%d"), "author": d.get("author", ""),
                              "title": d.get("title", ""), "text": d.get("selftext", "")})
            continue
        raw = get(f"https://www.reddit.com/r/{sub}/new.rss?limit=100")
        time.sleep(sleep)
        if raw and "<entry" in raw:
            ns = {"a": "http://www.w3.org/2005/Atom"}
            for e in ET.fromstring(raw).findall("a:entry", ns):
                upd = (e.findtext("a:updated", "", ns) or "")[:10]
                link = e.find("a:link", ns)
                items.append({"source": "reddit", "url": link.get("href") if link is not None else "",
                              "date": upd, "author": (e.findtext("a:author/a:name", "", ns) or "").replace("/u/", ""),
                              "title": e.findtext("a:title", "", ns) or "",
                              "text": e.findtext("a:content", "", ns) or ""})
        else:
            print(f"warn: reddit r/{sub} blocked or empty, skipping Reddit this run", file=sys.stderr)
            break  # 403/429 from this host applies to every sub; do not hammer it
    return items


def fetch_github(days: int, now: dt.datetime) -> list[dict]:
    since = (now - dt.timedelta(days=days)).strftime("%Y-%m-%d")
    items = []
    for repo in REPOS:
        q = f"repo:{repo} is:issue created:>={since}"
        raw = get("https://api.github.com/search/issues?" + urllib.parse.urlencode({"q": q, "per_page": 50, "sort": "created"}))
        time.sleep(2)
        if not raw:
            continue
        for i in json.loads(raw).get("items", []):
            items.append({"source": "github", "url": i.get("html_url", ""), "date": (i.get("created_at") or "")[:10],
                          "author": (i.get("user") or {}).get("login", ""), "title": i.get("title", ""),
                          "text": i.get("body") or ""})
    return items


def fetch_discussions(days: int, now: dt.datetime) -> list[dict]:
    """GitHub Discussions, Q&A category, via the signed-in gh CLI (GraphQL needs a token). Skips if gh is missing."""
    import shutil, subprocess
    if not shutil.which("gh"):
        print("warn: gh missing, discussions skipped", file=sys.stderr)
        return []
    since = (now - dt.timedelta(days=days)).strftime("%Y-%m-%d")
    q = ("query($s:String!){search(query:$s,type:DISCUSSION,first:50){nodes{... on Discussion{url title body createdAt "
         "author{login} category{name} repository{nameWithOwner}}}}}")
    items = []
    for repo in DISC_REPOS:
        try:
            r = subprocess.run(["gh", "api", "graphql", "-f", f"query={q}", "-f", f"s=repo:{repo} created:>={since}"],
                               capture_output=True, text=True, timeout=40)
        except Exception as e:
            print(f"warn: discussions {repo} {e}", file=sys.stderr); continue
        if r.returncode != 0:
            print(f"warn: discussions {repo} rc={r.returncode}", file=sys.stderr); continue
        items += parse_discussions(r.stdout)
        time.sleep(1)
    return items


def parse_discussions(raw: str) -> list[dict]:
    out = []
    for n in (json.loads(raw).get("data", {}).get("search", {}).get("nodes") or []):
        if not n or (n.get("category") or {}).get("name", "").lower() not in ("q&a", "q & a", "help", "questions"):
            continue
        out.append({"source": "gh-discussions", "url": n.get("url", ""), "date": (n.get("createdAt") or "")[:10],
                    "author": (n.get("author") or {}).get("login", ""), "title": n.get("title", ""), "text": n.get("body") or ""})
    return out


def parse_sam(raw: str) -> list[dict]:
    out = []
    for r in json.loads(raw).get("_embedded", {}).get("results", []):
        nid = r.get("_id") or r.get("noticeId") or ""
        desc = " ".join(d.get("content", "") for d in r.get("descriptions", []))
        org = (r.get("organizationHierarchy") or [{}])[0].get("name", "")
        typ = (r.get("type") or {}).get("value", "")
        out.append({"source": "sam", "url": f"https://sam.gov/opp/{nid}/view" if nid else "",
                    "date": (r.get("publishDate") or "")[:10], "author": org,
                    "title": r.get("title", ""), "text": f"{typ}. {desc}"})
    return out


def fetch_sam(days: int, now: dt.datetime) -> list[dict]:
    """SAM.gov public search endpoint used by the sam.gov site itself (no key, no login)."""
    items = []
    cutoff = (now - dt.timedelta(days=days)).strftime("%Y-%m-%d")
    for kw in SAM_KEYWORDS:
        raw = get("https://sam.gov/api/prod/sgs/v1/search/?" + urllib.parse.urlencode(
            {"index": "opp", "page": 0, "size": 25, "q": kw, "sort": "-modifiedDate", "mode": "search", "is_active": "true"}))
        time.sleep(1)
        if raw and raw.lstrip().startswith("{"):
            items += [i for i in parse_sam(raw) if i["date"] >= cutoff]
    return items


def parse_rss(raw: str, source: str = "procurement-rss") -> list[dict]:
    out = []
    for e in ET.fromstring(raw).iter("item"):
        out.append({"source": source, "url": e.findtext("link", "") or "", "date": _rss_date(e.findtext("pubDate", "")),
                    "author": e.findtext("author", "") or "", "title": e.findtext("title", "") or "",
                    "text": e.findtext("description", "") or ""})
    return out


def _rss_date(s: str) -> str:
    from email.utils import parsedate_to_datetime
    try:
        return parsedate_to_datetime(s).strftime("%Y-%m-%d")
    except Exception:
        return ""


def fetch_proc_rss(days: int, now: dt.datetime) -> list[dict]:
    items, cutoff = [], (now - dt.timedelta(days=days)).strftime("%Y-%m-%d")
    for u in PROC_FEEDS:
        raw = get(u)
        if raw and "<item" in raw:
            items += [i for i in parse_rss(raw) if not i["date"] or i["date"] >= cutoff]
    return items


def load_seen(path: Path) -> set[str]:
    try:
        return set(json.loads(path.read_text()))
    except Exception:
        return set()


def qualify(items: list[dict], seen: set[str], hold: list[str], min_score: int = 2):
    """Returns (rows, new_seen_urls, stats). Pure function, no network."""
    rows, stats, local = [], {"seen": 0, "hold": 0, "low": 0, "kept": 0}, set()
    for it in items:
        url = it.get("url", "")
        if not url or url in seen or url in local:
            stats["seen"] += 1; continue
        local.add(url)
        if on_hold(it, hold):
            stats["hold"] += 1; continue
        best = [s for s in score(it) if s[1] >= min_score]
        if not best:
            stats["low"] += 1; continue
        for offer, sc, why, q in best:
            rows.append({"offer": offer, "score": sc, "url": url, "date": it["date"], "author": it["author"],
                         "title": re.sub(r"\s+", " ", it["title"]).strip(), "pain_quote": q, "why": why})
        stats["kept"] += 1
    rows.sort(key=lambda r: (-r["score"], r["date"]), reverse=False)
    return rows, local, stats


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--min-score", type=int, default=2)
    ap.add_argument("--out-dir", default=str(STATE))
    ap.add_argument("--date", default="", help="output file date YYYY-MM-DD (default today)")
    ap.add_argument("--seen-file", default="", help="read seen URLs from this file instead of out-dir/seen.json")
    ap.add_argument("--no-state", action="store_true", help="do not update seen.json")
    a = ap.parse_args(argv)
    now = dt.datetime.now(dt.timezone.utc)
    out_dir = Path(a.out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    seen_path = Path(a.seen_file) if a.seen_file else out_dir / "seen.json"
    fetchers = [("hn", fetch_hn), ("reddit", fetch_reddit), ("github", fetch_github),
                ("gh-discussions", fetch_discussions), ("sam", fetch_sam), ("procurement-rss", fetch_proc_rss)]
    items = []
    for name, fn in fetchers:
        if name not in DISABLED_SOURCES:
            items += fn(a.days, now)
    by_src = {}
    for i in items:
        by_src[i["source"]] = by_src.get(i["source"], 0) + 1
    rows, new, stats = qualify(items, load_seen(seen_path), load_hold(), a.min_score)
    tsv = out_dir / f"{a.date or dt.datetime.now().strftime('%Y-%m-%d')}.tsv"
    exists = tsv.exists() and tsv.stat().st_size > 0
    with tsv.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS, delimiter="\t", lineterminator="\n")
        if not exists:
            w.writeheader()
        w.writerows(rows)
    if not a.no_state:
        seen_path.write_text(json.dumps(sorted(load_seen(seen_path) | new)))
    print(json.dumps({"fetched": by_src, **stats, "rows": len(rows), "tsv": str(tsv)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
