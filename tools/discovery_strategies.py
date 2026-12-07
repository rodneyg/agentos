#!/usr/bin/env python3
"""Discovery strategies: stable IDs, a strategy ledger, adaptive strategy generation, coverage
investigation, and the daily 'Discovery Strategies' Proof Sheet summary (t1105u, t1106u, Nov 21 2026).

Rodney: "An exhausted search strategy is not an exhausted opportunity market." The 9:30 PM top-up
dry run predicted about 1 job because every source it read was an internal list already staged in
the last 36 hours; it never searched outside. This module makes the opportunity engine remember
where it looked, notice when a strategy's yield declines, generate materially different strategies
(new perspective, community, industry, or source), test them, keep the winners, and keep exploring.

Source of truth is existing Mini logging: funnels/opportunity-yield.tsv (one row per arm run, now
with strategy, duplicates and rejection reasons), funnels/opportunity-ledger.tsv (every candidate,
its state and reason), and task folders (downstream outcomes graded from evidence). No new service.
Zero model calls. The Proof Sheet write goes through tools/google_outbox.py.
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import math
import re
import time
from pathlib import Path

ET = dt.timezone(dt.timedelta(hours=-5))
PROOF_SHEET = "11KE5RspPIfF3yYsS9uAqFtDMhq0aaPMWtg2GN5qi1GQ"
TAB = "Discovery Strategies"
SUMMARY_ROWS = 80
SUMMARY_COLS = 11
SUMMARY_AFTER_HOUR = 20.5     # daily summary is queued after 8:30 PM ET (before the 9:30 PM top-up)
RULES_VERSION = 3             # bump when kill checks or query strategies change; zero-yield arms are revisited
COVERAGE_LOW_H = 1.0
COVERAGE_MAX_ARMS = 60
COVERAGE_BUDGET_SEC = 240

# id: (perspective, sources, filters, lane)
META = {
    "DS-JOB-AGG": ("listings from remote job aggregators", "Jobicy, Remotive, Remote OK tags, Himalayas pages",
                   "senior + fit domain + US-remote + dated <=45d", "headless"),
    "DS-JOB-AGG-GEN": ("listings, generated search terms", "Remotive/Jobicy with terms learned from qualified roles",
                       "same as DS-JOB-AGG", "headless"),
    "DS-ATS-PIPELINE": ("companies already in our pipeline", "Greenhouse/Lever/Ashby boards from the Jobs Sheet and backlog",
                        "same role filter; skip roles already in the Jobs Sheet", "headless"),
    "DS-ATS-FIT": ("companies where a role screened as fit", "their public ATS boards", "same role filter", "headless"),
    "DS-ATS-HN": ("companies instead of postings (HN hiring links)", "ATS boards linked in HN Who is hiring",
                  "same role filter", "headless"),
    "DS-ATS-YC": ("companies instead of postings (YC hiring list)", "yc-oss hiring.json -> probe Ashby/Greenhouse/Lever",
                  "remote YC companies; same role filter", "headless"),
    "DS-HN-CONTRACT": ("explicit contract and fractional asks", "HN Who is hiring comments", "contract/part-time, US-remote, not filled, not sales",
                       "headless"),
    "DS-HN-FREELANCE": ("explicit freelancer requests", "HN Seeking freelancer thread", "direct buyer", "headless"),
    "DS-HN-PAIN": ("problems instead of listings", "HN Algolia phrase search, 14 days", "first-person on-topic ask, kill checks", "headless"),
    "DS-HN-PAIN-PRODUCT": ("problems in Rodney's product areas (generated)", "HN Algolia phrase x product topic",
                           "first-person on-topic ask, kill checks", "headless"),
    "DS-HN-PAIN-ADJ": ("problems in adjacent industries (generated)", "HN Algolia phrase x industry",
                       "first-person on-topic ask, kill checks", "headless"),
    "DS-GH-BOUNTY": ("paid bounties", "GitHub issue search, bounty labels", ">= $50 cash, no farms/crypto/cheats", "headless"),
    "DS-GH-BOUNTY-GEN": ("paid bounties, generated languages and labels", "GitHub issue search", "same", "headless"),
    "DS-APPSTORE-GAPS": ("demand signals: competitor complaints", "App Store search + review RSS", "1-2 star, 180d, real SafeDose competitor",
                         "headless"),
    "DS-APPSTORE-GEN": ("demand signals, generated competitor searches", "App Store search + review RSS", "same", "headless"),
    "DS-HARVEST": ("follow-up work from finished tasks", "RESULT.md Opportunity/Lead lines, fit rows", "URL + date", "headless"),
    "DS-REL-THREADS": ("relationships: follow-up drafts from sent and replied threads",
                       "Gmail cache / sent-ledger / Jobs Sheet recruiter replies / LinkedIn logs",
                       "dedupe COS-30 followups and already-staged Instinct threads; drafts only, never send", "headless"),
}

# Nov 22 2026 (t1140u): pipeline-ahead hunt angles and discover_expand feeds are strategies too,
# with stable ids, so their zero-yield runs show in the Discovery Strategies tab.
EXPAND_META = {
    "hn-hiring": ("employment", "HN Who is hiring (monthly thread)"), "remotive": ("employment", "Remotive API, 5 categories"),
    "remoteok": ("employment", "RemoteOK API"), "weworkremotely": ("employment", "We Work Remotely, 5 RSS feeds"),
    "jobicy": ("employment", "Jobicy API, US geo"), "himalayas": ("employment", "Himalayas search API, 7 queries, US"),
    "working-nomads": ("employment", "Working Nomads API"), "hn-buying": ("consulting", "HN buyer posts"),
    "reddit-buying": ("consulting", "Reddit r/forhire and product subs"), "github-bounty": ("consulting", "GitHub bounty issues"),
    "user-issue": ("products", "Outside-user issues on Rodney's repos"), "vouch-usage": ("products", "Vouch install drop-off"),
    "launch-list": ("distribution", "distribution-channels-50.md vs Distribution Log"),
    "hunt-evidence": ("research", "items listed by finished pipeline-ahead hunts"),
    "ats-probe": ("employment", "companies hiring on job feeds -> their own Greenhouse/Ashby/Lever board JSON"),
    "own-issues": ("products", "open issues on Rodney's repos"), "product-health": ("products", "CI and live health of products"),
}


def _dynamic_meta() -> None:
    job_filters = "seen-forever dedupe; US remote; listed pay >= $170K when shown; no required degree; no intro video"
    for name, (cat, src) in EXPAND_META.items():
        sid = "DS-EXP-" + name.upper().replace("_", "-")
        META.setdefault(sid, (f"{cat}: Grok-free feed", src,
                              job_filters if cat == "employment" else "seen-forever dedupe, history dedupe", "headless"))
    try:
        import pipeline_ahead as pa
    except Exception:  # noqa: BLE001
        return
    for stream, angles in pa.HUNT_ANGLES.items():
        for key, cat, text in angles:
            META.setdefault(pa.hunt_strategy_id(stream, key),
                            (f"{cat}: {stream} hunt angle", text, "yield = new items found; backoff after 2 zero hunts",
                             "headless"))
        META.setdefault(pa.hunt_strategy_id(stream, "general"),
                        (f"{pa.hunt_category(stream, 'general')}: {stream} hunt (no angle, before Nov 22)",
                         "model-chosen sources", "yield = new items found", "headless"))


_dynamic_meta()

PHRASES = ("need help fixing", "looking to hire", "paid pilot", "app store rejected", "vibe coded",
           "need a contractor", "budget for", "anyone recommend a contractor")
PRODUCT_TOPICS = ("ios app", "chrome extension", "ai agent", "llm", "app store", "peptide", "injection",
                  "screen recording", "code review", "reddit", "supabase", "stripe",
                  "lovable", "bolt", "cursor", "expo", "vibe code", "shopify theme", "app store review", "mcp server", "supabase rls")
ADJ_TOPICS = ("clinic", "dentist", "law firm", "real estate", "shopify", "accounting", "small business",
              "restaurant", "nonprofit", "recruiting", "insurance", "construction", "telehealth", "b2b portal")
APPSTORE_GEN = ("insulin dose calculator", "semaglutide dose", "tirzepatide tracker", "hormone injection tracker",
                "shot tracker", "vial tracker", "peptide log", "injection site rotation", "glp-1 dose", "trt log")
JOB_GEN = ("remotive:forward deployed", "remotive:applied ai", "remotive:ai agent", "remotive:swiftui",
           "remotive:expo", "remotive:next.js", "remotive:genai", "jobicy:swiftui", "jobicy:kotlin",
           "jobicy:golang", "remoteok:engineer", "remoteok:senior")
BOUNTY_GEN = ('label:bounty state:open is:issue language:kotlin', 'label:bounty state:open is:issue language:go',
              'label:bounty state:open is:issue language:rust', 'label:bounty state:open is:issue language:javascript',
              'label:bounty state:open is:issue language:dart', 'label:paid state:open is:issue',
              'label:reward state:open is:issue', '"bounty" "$" in:body label:"help wanted" state:open is:issue')


def now_et(ts=None):
    return dt.datetime.fromtimestamp(ts if ts is not None else time.time(), tz=ET)


def strategy_of(key: str, arm: dict | None) -> str:
    if key.startswith("harvest|"):
        return "DS-HARVEST"
    if (arm or {}).get("family") == "relationships" or key.startswith("relationships|"):
        return "DS-REL-THREADS"
    arm = arm or {}
    if arm.get("strategy"):
        return arm["strategy"]
    fam = arm.get("family") or key.split("|", 1)[0]
    q = arm.get("query") or key.split("|", 1)[-1]
    origin = arm.get("origin", "")
    if fam == "ats":
        if q.startswith("probe:") or origin == "yc-probe":
            return "DS-ATS-YC"
        return {"fit": "DS-ATS-FIT", "hn": "DS-ATS-HN"}.get(origin, "DS-ATS-PIPELINE")
    if fam == "hn-freelance":
        return "DS-HN-FREELANCE" if q == "seeking-freelancer" else "DS-HN-CONTRACT"
    return {"remote-api": "DS-JOB-AGG", "hn-pain": "DS-HN-PAIN", "gh-bounty": "DS-GH-BOUNTY",
            "appstore-gaps": "DS-APPSTORE-GAPS"}.get(fam, "DS-OTHER")


def strategy_from_source(source: str) -> str:
    """Rows and tickets written before strategy IDs existed carry only the engine source name."""
    s = (source or "").lower()
    if s.startswith("ats"):
        return "DS-ATS-PIPELINE"
    if s.startswith("remote"):
        return "DS-JOB-AGG"
    return {"hn-pain": "DS-HN-PAIN", "hn-contract": "DS-HN-CONTRACT", "hn-freelance": "DS-HN-FREELANCE",
            "appstore-gaps": "DS-APPSTORE-GAPS", "gh-bounty": "DS-GH-BOUNTY", "harvest": "DS-HARVEST",
            "rel-gmail": "DS-REL-THREADS", "rel-linkedin": "DS-REL-THREADS"}.get(s, "")


# ---------------------------------------------------------------------------
# history (from funnels/opportunity-yield.tsv)
# ---------------------------------------------------------------------------
def read_yield(q: Path, since: float = 0.0) -> list[dict]:
    rows = []
    try:
        lines = (Path(q) / "funnels" / "opportunity-yield.tsv").read_text(encoding="utf-8").splitlines()[1:]
    except OSError:
        return rows
    for line in lines:
        c = line.split("\t")
        if len(c) < 9:
            continue
        try:
            ep = float(c[1])
        except ValueError:
            continue
        if ep < since:
            continue
        fam = c[2]
        rows.append({"epoch": ep, "family": fam, "arm": c[3], "fetched": int(c[4] or 0), "new": int(c[5] or 0),
                     "qualified": int(c[6] or 0), "secs": float(c[7] or 0), "error": c[8],
                     "strategy": c[9] if len(c) > 9 and c[9] else strategy_of(c[3], {"family": fam}),
                     "dup": int(c[10]) if len(c) > 10 and c[10].isdigit() else 0,
                     "reasons": c[11] if len(c) > 11 else ""})
    return rows


def family_declining(rows: list[dict], family: str, now: float) -> tuple[bool, str]:
    """Declining = the family's last 6 arm runs found no qualified item, or its last-24h qualified-per-run
    fell below 30% of its best earlier 24h window. Needs at least 3 runs of evidence."""
    fr = sorted((r for r in rows if r["family"] == family), key=lambda r: r["epoch"])
    if len(fr) < 3:
        return False, "not enough runs yet"
    # a family runs many arms per pass, so judge a 6-hour window (at least 6 arm runs), not the last few rows
    last = [r for r in fr if r["epoch"] >= now - 6 * 3600]
    if len(last) < 6:
        last = fr[-6:]
    if sum(r["qualified"] for r in last) == 0:
        return True, f"last {len(last)} arm runs (6h) found 0 qualified"
    day = [r for r in fr if r["epoch"] >= now - 86400]
    older = [r for r in fr if r["epoch"] < now - 86400]
    if day and older:
        rate_now = sum(r["qualified"] for r in day) / len(day)
        rate_old = sum(r["qualified"] for r in older) / len(older)
        if rate_old > 0 and rate_now < 0.3 * rate_old:
            return True, f"qualified per run fell from {rate_old:.2f} to {rate_now:.2f}"
    return False, "steady"


def _diagonal(topics, sid):
    """Every phrase x topic pair, ordered so consecutive arms differ in both phrase and topic."""
    out, seen = [], set()
    nt, np_ = len(topics), len(PHRASES)
    for k in range(nt * np_):
        a, b = divmod(k, nt)
        pair = (PHRASES[(a * (nt + 1) + b) % np_], topics[b])
        if pair not in seen:
            seen.add(pair)
            out.append((f"{pair[0]}::{pair[1]}", sid))
    out += [(f"{p}::{t}", sid) for t in topics for p in PHRASES if (p, t) not in seen]
    return out


STOP = set("senior staff lead principal engineer engineering developer remote the and for with full-time contract "
           "job role team new app apps complaints competitor".split())


def generator_candidates(family: str, learned=None) -> list[tuple[str, str]]:
    """Static pools plus terms learned from qualified items, so the pool keeps growing with evidence."""
    learned_terms = [w for w, _ in (learned or collections.Counter()).most_common(30) if w not in STOP and len(w) > 2]
    if family == "remote-api":
        return [(t, "DS-JOB-AGG-GEN") for t in JOB_GEN] + [(f"remotive:{w}", "DS-JOB-AGG-GEN") for w in learned_terms]
    if family == "appstore-gaps":
        return [(t, "DS-APPSTORE-GEN") for t in APPSTORE_GEN] + [
            (f"{w} tracker", "DS-APPSTORE-GEN") for w in learned_terms
            if re.search(r"(dose|peptide|glp|insulin|inject|shot|vial|hormone|trt|semaglutide|tirzepatide)", w)]
    return _static_candidates(family)


def _static_candidates(family: str) -> list[tuple[str, str]]:
    if family == "hn-pain":
        return _diagonal(PRODUCT_TOPICS, "DS-HN-PAIN-PRODUCT") + _diagonal(ADJ_TOPICS, "DS-HN-PAIN-ADJ")
    if family == "appstore-gaps":
        return [(t, "DS-APPSTORE-GEN") for t in APPSTORE_GEN]
    if family == "remote-api":
        return [(t, "DS-JOB-AGG-GEN") for t in JOB_GEN]
    if family == "gh-bounty":
        return [(t, "DS-GH-BOUNTY-GEN") for t in BOUNTY_GEN]
    return []


def _learned_terms(led: dict, now: float) -> collections.Counter:
    """Words from titles of qualified or staged items in the last 7 days: what has worked."""
    c: collections.Counter = collections.Counter()
    for r in (led or {}).values():
        if r.get("state") in ("qualified", "staged") and now - float(r.get("epoch") or 0) < 7 * 86400:
            for w in re.findall(r"[a-z][a-z0-9+.-]{2,}", (r.get("title") or "").lower()):
                c[w] += 1
    return c


def evolve(state: dict, rows: list[dict], led: dict, now: float, log=None, skip_families=()) -> list[dict]:
    """When a family declines, add materially different arms (new topic, industry, term, language),
    ranked by overlap with what has worked, bounded by the evidence on earlier generated arms."""
    arms = state.setdefault("arms", {})
    gen = state.setdefault("generator", {})
    learned = _learned_terms(led, now)
    added = []
    for family in ("hn-pain", "appstore-gaps", "remote-api", "gh-bounty"):
        dec, why = family_declining(rows, family, now)
        g = gen.setdefault(family, {"tested": 0, "wins": 0, "last_epoch": 0, "untested": 0})
        mine = [a for a in arms.values() if a.get("family") == family and a.get("origin") == "generated"]
        g["tested"] = sum(1 for a in mine if a.get("runs", 0) > 0)
        g["wins"] = sum(1 for a in mine if a.get("qualified", 0) > 0)
        g["untested"] = sum(1 for a in mine if a.get("runs", 0) == 0)
        for a in mine:
            if a.get("qualified", 0) > 0:
                a["promoted"] = True  # a generated strategy that found qualified work recurs like a registry arm
        if not dec or g["untested"] >= 4:
            continue
        if family in (skip_families or ()):  # t2012u: low lifetime yield; keep sampling existing arms, add none
            continue
        # Diminishing returns: after 12 tested generated arms with no win, generate 1 per 12h, never 0.
        cold = g["tested"] >= 12 and g["wins"] == 0
        if cold and now - g.get("last_epoch", 0) < 12 * 3600:
            continue
        n = 1 if cold else min(6, 3 + 2 * g["wins"])
        pool = [(q, sid) for q, sid in generator_candidates(family, learned) if f"{family}|{q}" not in arms]

        def rank(item):
            words = re.findall(r"[a-z][a-z0-9+.-]{2,}", item[0].lower())
            return -sum(learned.get(w, 0) for w in words)
        # alternate product and adjacent perspectives so a decline tries more than one new angle
        pool.sort(key=rank)
        by_sid: dict = {}
        for item in pool:
            by_sid.setdefault(item[1], []).append(item)
        picked = []
        while len(picked) < n and any(by_sid.values()):
            for sid in list(by_sid):
                if by_sid[sid] and len(picked) < n:
                    picked.append(by_sid[sid].pop(0))
        for q, sid in picked:
            arms[f"{family}|{q}"] = {"family": family, "query": q, "runs": 0, "fetched": 0, "new": 0, "qualified": 0,
                                     "zero_streak": 0, "next_due": 0, "origin": "generated", "strategy": sid,
                                     "why": why, "created": now}
            added.append({"family": family, "query": q, "strategy": sid, "why": why})
        if picked:
            g["last_epoch"] = now
            if log:
                log("discovery", "strategy-generated", f"{family}: {why}; testing {', '.join(q for q, _ in picked)}")
    return added


def revisit_on_change(state: dict, now: float, hn_thread_id=None) -> int:
    """Never blacklist: when rules or conditions change, zero-yield non-board arms come due again."""
    n = 0
    arms = state.setdefault("arms", {})
    if state.get("rules_version") != RULES_VERSION:
        for a in arms.values():
            if a.get("family") != "ats" and a.get("qualified", 0) == 0 and a.get("next_due", 0) > now:
                a["next_due"] = now
                n += 1
        state["rules_version"] = RULES_VERSION
    if hn_thread_id and state.get("hn_thread") != hn_thread_id:
        for a in arms.values():
            if a.get("family") == "hn-freelance":
                a["next_due"] = now
                n += 1
        state["hn_thread"] = hn_thread_id
    return n


def coverage_investigation(q: Path, state: dict, led: dict, cov_h: float, now: float) -> dict:
    """Low coverage is a question about our search, not proof of an empty market. Record what was
    searched, what was never searched, and what was excluded and why."""
    rows = read_yield(q, now - 86400)
    arms = state.get("arms", {})
    searched = collections.Counter(r["strategy"] for r in rows)
    never = collections.Counter(strategy_of(k, a) for k, a in arms.items() if a.get("runs", 0) == 0)
    reasons = collections.Counter()
    near = 0
    for r in (led or {}).values():
        if r.get("state") == "rejected" and now - float(r.get("epoch") or 0) < 86400:
            reasons[re.sub(r"\(.*?\)|\d+(\.\d+)?", "#", r.get("reason") or "")[:60]] += 1
            try:
                if r["reason"].startswith("score") and float(r.get("score") or 0) >= 0.5:
                    near += 1
            except ValueError:
                pass
    legacy = {}
    try:
        for name, h in json.loads((Path(q) / "dispatch" / "discovery-sources.json").read_text()).items():
            # discovery-sources.json mixes per-source dicts with scalar metadata (Nov 26 crash fix)
            legacy[name] = h.get("status") if isinstance(h, dict) else h
    except (OSError, ValueError):
        pass
    report = {"when": now_et(now).strftime("%Y-%m-%d %H:%M ET"), "coverage_h": round(cov_h, 2),
              "conclusion": "coverage investigation, not a no-work verdict",
              "searched_24h_by_strategy": dict(searched), "never_searched_arms_by_strategy": dict(never),
              "rejections_24h": dict(reasons.most_common(12)), "near_misses_24h": near,
              "legacy_discover_expand": legacy,
              "action": f"running up to {COVERAGE_MAX_ARMS} arms this pass, never-searched arms first"}
    p = Path(q) / "dispatch" / "discovery-coverage.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    return report


# ---------------------------------------------------------------------------
# outcomes per strategy and the daily summary
# ---------------------------------------------------------------------------
STRAT_LINE = re.compile(r"Strategy: (DS-[A-Z0-9-]+)")


def _jobs_rows(q: Path) -> list[dict]:
    import csv
    p = Path(q) / "funnels" / "inputs" / "jobs.csv"
    try:
        return list(csv.DictReader(p.open(encoding="utf-8", errors="replace")))
    except OSError:
        return []


def _dist_rows(q: Path) -> list[dict]:
    import csv
    for rel in ("distribution-log.tsv", "funnels/distribution-log.tsv"):
        p = Path(q) / rel
        if p.is_file():
            try:
                return list(csv.DictReader(p.open(encoding="utf-8", errors="replace"), delimiter="\t"))
            except OSError:
                return []
    return []


def _stripe_paid(q: Path) -> dict:
    """Paid totals from the existing offer-receipts cache. No secrets printed."""
    p = Path(q) / "revenue" / "offer-receipts-1120" / "state.json"
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
        return {"paid_count": int(st.get("paid_total") or 0),
                "amount_cents": sum(int((v or {}).get("amount_total") or 0)
                                    for v in (st.get("by_link") or {}).values()),
                "as_of": st.get("last_check_at") or ""}
    except (OSError, ValueError):
        return {"paid_count": 0, "amount_cents": 0, "as_of": ""}


def _real_reply(text: str) -> bool:
    t = (text or "").strip()
    return bool(t) and t.lower() not in ("false", "true", "n", "no", "none", "-", "n/a", "0")


def _is_interview(row: dict) -> bool:
    st = " ".join(row.get(k) or "" for k in ("Status", "Stage", "Interview process", "Recruiter reply"))
    if re.search(r"(?i)\b(interview|phone screen|onsite|final round)\b", st):
        return True
    return (row.get("Interview process") or "").strip().upper() == "TRUE"


def _ticket_urls_and_companies(d: Path) -> tuple[set[str], set[str]]:
    import opportunity_engine as oe
    urls, cos = set(), set()
    for rel in ("TASK.md", "evidence/roles.tsv", "evidence/draft.md", "evidence/fix.md", "evidence/decision.md"):
        p = d / rel
        if not p.is_file():
            continue
        try:
            txt = p.read_text(encoding="utf-8", errors="replace")[:20000]
        except OSError:
            continue
        for m in re.finditer(r"https?://[^\s)>\"]+", txt):
            urls.add(oe.norm_url(m.group(0)))
        for m in re.finditer(r"(?im)^-\s+([^|]+)\s+\|\s+https?://", txt):
            cos.add(oe.norm(m.group(1)))
        if rel.endswith("roles.tsv"):
            for line in txt.splitlines()[1:]:
                cols = line.split("\t")
                if cols:
                    urls.add(oe.norm_url(cols[0]))
    return urls, cos


def _pr_state(d: Path, cache: dict, gh=None) -> tuple[int, int]:
    """Return (merged, live) for a product-gap ticket. Live is merged plus production
    evidence, never inferred from merge alone (COS-33)."""
    try:
        text = (d / "evidence" / "fix.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0, 0
    m = re.search(r"github\.com/rodneyg/([^/\s]+)/pull/(\d+)", text)
    if not m:
        return 0, 0
    repo, num = m.group(1), m.group(2)
    key = f"{repo}#{num}"
    if key not in cache:
        info = {"merged": 0, "live": 0}
        try:
            fn = gh or __import__("opportunity_engine", fromlist=["_gh_api"])._gh_api
            pr = fn(["repos/rodneyg/" + repo + "/pulls/" + num])
            if pr.get("merged_at"):
                info["merged"] = 1
                blob = text
                try:
                    blob += (d / "RESULT.md").read_text(encoding="utf-8", errors="replace")[:3000]
                except OSError:
                    pass
                try:
                    import delivery_outcomes as dov
                    ev = {"pull_requests": [{"url": pr.get("html_url") or "", "state": "merged",
                                            "merged_at": pr.get("merged_at")}]}
                    st = dov.classify(blob, ev)
                    deployed = st.get("deployed") if isinstance(st, dict) else None
                    if isinstance(deployed, dict) and deployed.get("state") in ("deployed", "yes", "true", True):
                        info["live"] = 1
                    elif deployed in ("deployed", True, "yes"):
                        info["live"] = 1
                except Exception:
                    pass
                if not info["live"] and re.search(
                        r"(?i)(safedose\.app|publish changelog.*success|deployed to vercel production)", blob):
                    info["live"] = 1
        except Exception:
            if re.search(r"(?i)merged", text):
                info["merged"] = 1
        cache[key] = info
    return cache[key]["merged"], cache[key]["live"]


def strategy_outcomes(home: Path, since: float, q: Path | None = None, gh=None) -> dict:
    import opportunity_engine as oe
    out: dict = {}
    cache = {}
    jobs = _jobs_rows(q) if q else []
    dist = _dist_rows(q) if q else []
    stripe = _stripe_paid(q) if q else {"paid_count": 0, "amount_cents": 0}

    def bucket(sid):
        return out.setdefault(sid, {"done": 0, "good": 0, "bad": 0, "prs": 0, "prs_merged": 0, "prs_live": 0,
                                    "replies": 0, "interviews": 0, "dist_live": 0, "revenue_cents": 0})

    roots = [Path(home)]
    if q:
        roots += [Path(q) / "ready", Path(q) / "next-queue"]
    seen = set()
    for root in roots:
        try:
            folders = list(root.glob("T-*-opp-*"))
        except OSError:
            continue
        for d in folders:
            if d.name in seen:
                continue
            seen.add(d.name)
            try:
                txt = (d / "TASK.md").read_text(encoding="utf-8", errors="replace")[:4000]
            except OSError:
                continue
            m = STRAT_LINE.search(txt)
            sid = m.group(1) if m else ""
            if not sid:
                m2 = re.search(r"Source: opportunity_engine\.([\w-]+)", txt)
                sid = strategy_from_source(m2.group(1)) if m2 else ""
            if not sid:
                continue
            s = bucket(sid)
            res = d / "RESULT.md"
            if res.is_file() and res.stat().st_mtime >= since:
                s["done"] += 1
                g = oe.grade_task(d)
                s["good" if g == 1 else "bad" if g == -1 else "done"] += 0 if g is None else 1
            try:
                if re.search(r"github\.com/rodneyg/[^/\s]+/pull/\d+", (d / "evidence" / "fix.md").read_text()):
                    s["prs"] += 1
                    merged, live = _pr_state(d, cache, gh)
                    s["prs_merged"] += merged
                    s["prs_live"] += live
            except OSError:
                pass
            urls, cos = _ticket_urls_and_companies(d)
            for row in jobs:
                try:
                    ju = oe.norm_url(row.get("URL") or "")
                    co = oe.norm(row.get("Company") or "")
                except Exception:
                    ju, co = (row.get("URL") or "").lower(), (row.get("Company") or "").lower()
                if (ju and ju in urls) or (co and co in cos):
                    if _real_reply(row.get("Recruiter reply") or ""):
                        s["replies"] += 1
                    if _is_interview(row):
                        s["interviews"] += 1
            tid = "-".join(d.name.split("-")[:2])
            for row in dist:
                if (row.get("ticket_id") or "").strip() in (tid, d.name):
                    if (row.get("status") or "").lower() in ("live", "published", "complete", "completed", "verified"):
                        s["dist_live"] += 1
    if stripe.get("amount_cents") or stripe.get("paid_count"):
        bucket("_stripe")["revenue_cents"] = stripe["amount_cents"]
    return out



def strategy_table(q: Path, home: Path, led: dict, state: dict, now: float, days: float = 1.0) -> list[dict]:
    since = now - days * 86400
    rows = read_yield(q, since)
    prev = read_yield(q, since - days * 86400)
    prev = [r for r in prev if r["epoch"] < since]
    staged = collections.Counter()
    qual_unique = collections.Counter()
    for r in (led or {}).values():
        if float(r.get("epoch") or 0) < since:
            continue
        sid = r.get("strategy") or strategy_from_source(r.get("source"))
        if r.get("state") == "staged":
            staged[sid] += 1
        if r.get("state") in ("staged", "qualified"):
            qual_unique[sid] += 1
    outc = strategy_outcomes(home, since, q=q)
    first_run = {}
    for k, a in state.get("arms", {}).items():
        sid = strategy_of(k, a)
        if a.get("runs", 0) > 0:
            first_run[sid] = min(first_run.get(sid, now), float(a.get("created") or 0) or 0)
    table = {}
    for r in rows:
        t = table.setdefault(r["strategy"], {"runs": 0, "zero_runs": 0, "candidates": 0, "new": 0, "dup": 0,
                                             "qualified": 0, "secs": 0.0, "errors": 0, "reasons": collections.Counter(),
                                             "last": 0})
        t["runs"] += 1
        t["zero_runs"] += r["qualified"] == 0
        t["candidates"] += r["fetched"]
        t["new"] += r["new"]
        t["dup"] += r["dup"]
        t["qualified"] += r["qualified"]
        t["secs"] += r["secs"]
        t["errors"] += bool(r["error"])
        t["last"] = max(t["last"], r["epoch"])
        for part in filter(None, r["reasons"].split(";")):
            k, _, v = part.rpartition(":")
            if v.isdigit():
                t["reasons"][k] += int(v)
    prev_q = collections.Counter()
    prev_runs = collections.Counter()
    for r in prev:
        prev_q[r["strategy"]] += r["qualified"]
        prev_runs[r["strategy"]] += 1
    out = []
    for sid, t in table.items():
        o = outc.get(sid, {})
        rate = t["qualified"] / max(1, t["runs"])
        prate = prev_q[sid] / prev_runs[sid] if prev_runs[sid] else None
        trend = "new" if prate is None else ("declined" if rate < 0.5 * prate else
                                            "up" if rate > 1.5 * prate and t["qualified"] > 0 else "steady")
        if t["runs"] >= 3 and t["qualified"] == 0:
            trend = "failed today" if prate is None or prate == 0 else "declined"
        out.append({"id": sid, "perspective": META.get(sid, ("", "", "", "headless"))[0],
                    "sources": META.get(sid, ("", "", "", ""))[1], "filters": META.get(sid, ("", "", "", ""))[2],
                    "lane": META.get(sid, ("", "", "", "headless"))[3], "runs": t["runs"], "zero_runs": t["zero_runs"],
                    "candidates": t["candidates"], "new": t["new"], "dup": t["dup"], "qualified": t["qualified"],
                    "unique_qualified": qual_unique.get(sid, 0), "staged": staged.get(sid, 0),
                    "secs": round(t["secs"], 1), "errors": t["errors"],
                    "top_rejections": ", ".join(f"{k} {v}" for k, v in t["reasons"].most_common(2)),
                    "done": o.get("done", 0), "good": o.get("good", 0), "bad": o.get("bad", 0), "prs": o.get("prs", 0),
                    "prs_merged": o.get("prs_merged", 0), "prs_live": o.get("prs_live", 0),
                    "replies": o.get("replies", 0), "interviews": o.get("interviews", 0),
                    "dist_live": o.get("dist_live", 0), "revenue_cents": o.get("revenue_cents", 0),
                    "trend": trend, "rate": round(rate, 3), "last": now_et(t["last"]).strftime("%H:%M")})
    out.sort(key=lambda x: (-x["unique_qualified"], -x["qualified"], x["id"]))
    return out


def summary_values(table: list[dict], state: dict, when: dt.datetime) -> list[list]:
    head = ["Strategy ID", "Perspective", "Runs (zero-result)", "Candidates / new / duplicate",
            "Qualified (unique)", "Tasks staged (lane)", "Top rejection reasons",
            "Outcomes (done / good / bad / PRs merged / live / replies / interviews / dist live / revenue)",
            "Trend", "Search cost (s)", "Sources and filters"]
    vals = [[f"Discovery Strategies daily summary {when.strftime('%Y-%m-%d')} (updated {when.strftime('%H:%M')} ET, "
             f"Grok-free, source: Mini funnels/opportunity-yield.tsv and opportunity-ledger.tsv)"] + [""] * (SUMMARY_COLS - 1),
            head]
    for t in table:
        vals.append([t["id"], t["perspective"], f"{t['runs']} ({t['zero_runs']})",
                     f"{t['candidates']} / {t['new']} / {t['dup']}", f"{t['qualified']} ({t['unique_qualified']})",
                     f"{t['staged']} ({t['lane']})", t["top_rejections"] or "none",
                     f"{t['done']} / {t['good']} / {t['bad']} / {t['prs_merged']} merged / {t['prs_live']} live / "
                     f"{t['replies']} replies / {t['interviews']} interviews / {t['dist_live']} dist / "
                     f"${t['revenue_cents']/100:.0f}", t["trend"], str(t["secs"]),
                     f"{t['sources']}; {t['filters']}"])
    top = [t for t in table if t["unique_qualified"] > 0][:3]
    new = [t["id"] for t in table if t["trend"] == "new" or "GEN" in t["id"] or t["id"].endswith(("-ADJ", "-PRODUCT"))]
    down = [f"{t['id']} ({t['trend']})" for t in table if t["trend"] in ("declined", "failed today")]
    gen = state.get("generator", {})
    learned = []
    for t in table:
        if t["runs"] >= 3 and t["qualified"] == 0 and t["top_rejections"]:
            learned.append(f"{t['id']}: {t['runs']} runs, 0 qualified; mostly {t['top_rejections'].split(',')[0]}")
        elif t["good"] + t["bad"] >= 2:
            learned.append(f"{t['id']}: {t['good']} of {t['good'] + t['bad']} finished tickets produced a good outcome")
        if t.get("prs_merged"):
            learned.append(f"{t['id']}: {t['prs_merged']} PRs merged, {t.get('prs_live', 0)} live")
        if t.get("replies") or t.get("interviews"):
            learned.append(f"{t['id']}: {t.get('replies', 0)} job replies, {t.get('interviews', 0)} interviews")
    for fam, g in gen.items():
        if g.get("tested"):
            learned.append(f"generated {fam} strategies: {g.get('wins', 0)} of {g.get('tested', 0)} tested found qualified work")
    prio = sorted(table, key=lambda t: -(t["unique_qualified"] + 2 * t["good"] - t["bad"]) / max(1, t["runs"]) ** 0.5)
    rows = [[""] * SUMMARY_COLS,
            ["1. Most qualified", "; ".join(f"{t['id']} {t['unique_qualified']}" for t in top) or "none today"],
            ["2. New strategies tested", ", ".join(new) or "none"],
            ["3. Declined or failed", "; ".join(down) or "none"],
            ["4. What the system learned", " | ".join(learned[:6]) or "not enough runs yet"],
            ["5. Tomorrow's priorities", "exploit: " + ", ".join(t["id"] for t in prio[:3]) +
             "; explore: generated strategies for declining families; zero-result strategies are revisited on cooldown, never blacklisted"]]
    vals += [r + [""] * (SUMMARY_COLS - len(r)) for r in rows]
    vals = [[str(c)[:300] for c in r] for r in vals][:SUMMARY_ROWS]
    while len(vals) < SUMMARY_ROWS:
        vals.append([""] * SUMMARY_COLS)  # clears leftover rows from a longer earlier day
    return vals


def queue_daily_summary(q: Path, home: Path, led: dict, state: dict, now: float, force: bool = False,
                        enqueue=None) -> dict | None:
    when = now_et(now)
    day = when.strftime("%Y-%m-%d")
    if not force and (when.hour + when.minute / 60.0 < SUMMARY_AFTER_HOUR or state.get("summary_day") == day):
        return None
    table = strategy_table(q, home, led, state, now)
    vals = summary_values(table, state, when)
    hist = Path(q) / "funnels" / "discovery-strategies-daily.tsv"
    new = not hist.exists()
    with hist.open("a", encoding="utf-8") as fh:
        if new:
            fh.write("day\tstrategy\truns\tzero_runs\tcandidates\tnew\tdup\tqualified\tunique_qualified\tstaged\t"
                     "done\tgood\tbad\tprs\ttrend\tsecs\tlane\n")
        for t in table:
            fh.write("\t".join(str(x) for x in (day, t["id"], t["runs"], t["zero_runs"], t["candidates"], t["new"],
                                                t["dup"], t["qualified"], t["unique_qualified"], t["staged"], t["done"],
                                                t["good"], t["bad"], t["prs"], t["trend"], t["secs"], t["lane"])) + "\n")
    op = {"kind": "sheet_values", "spreadsheet_id": PROOF_SHEET,
          "range": f"'{TAB}'!A1:K{SUMMARY_ROWS}", "values": vals,
          "key": "proof-sheet:discovery-strategies", "source": "discovery_strategies.py"}
    if enqueue is None:
        import google_outbox
        enqueue = google_outbox.enqueue
    enqueue(Path(q), op)
    state["summary_day"] = day
    return op


# ---- Diminishing returns across discovery AND outreach (Rodney directive, Nov 24 2026) ----
# Intake "qualified" counts are not demand. Judge each source by what happened downstream: discovery families by
# candidates staged into tasks (opportunity-ledger.tsv), outreach templates by human replies (email-reply-sla.tsv,
# auto-acks excluded), bounces and paid receipts. Model-free; zero network.
AUTO_ACK = re.compile(r"^(?:re: )?(?:thanks for (?:your email|contacting|reaching out)|we(?:'ve| have) received|"
                      r"auto(?:matic)?[ -]?reply|out of (?:the )?office|thank you for (?:your|contacting|reaching out)|"
                      r"request (?:has been )?(?:successfully )?received)", re.I)
TEMPLATES = (("a11y-audit", r"contrast|unlabeled|tap target|slideshow|zoom|accessib"), ("podcast-sponsor", r"sponsor"),
             ("investor-catchup", r"catching up|catch up|congrats"), ("reconnect", r"hello from rodney|checking in"),
             ("vouch", r"vouch"), ("recruiter-followup", r"role|engineer|position|application"))
ACK_BODY = re.compile(r"(?:we(?:'ve| have)? received your (?:email|message|request|inquiry)|request has been successfully received|"
                      r"this is an auto(?:matic|mated)?[ -]?(?:reply|response)|auto(?:matic)?[ -]?(?:reply|response)|"
                      r"ticket (?:#|number|has been)|a member of our (?:team|support)|within \d+ (?:business )?(?:hours|days)|"
                      r"thank(?:s| you) for (?:contacting|reaching out)|currently closed|reviewing your request|"
                      r"will be reviewed by our|do not send multiple (?:queries|messages))", re.I)
ZERO_RUNS, ZERO_THREADS, MIN_SAMPLE = 30, 40, 15


def template_of(subject: str) -> str:
    s = (subject or "").lower()
    return next((name for name, pat in TEMPLATES if re.search(pat, s)), "other")


def _tsv(p: Path) -> list[dict]:
    import csv
    try:
        with Path(p).open(errors="replace", newline="") as fh:
            return list(csv.DictReader(fh, delimiter="\t"))
    except OSError:
        return []


def yield_report(q: Path, now: float | None = None, days: float = 3.0) -> dict:
    """{"discovery": [...], "outreach": [...], "flags": [...], "alternatives": [...]} over the last `days`."""
    now = now or time.time()
    since = now - days * 86400
    q = Path(q)
    disc = collections.OrderedDict()
    for r in read_yield(q, since):
        d = disc.setdefault(r["family"], {"source": r["family"], "runs": 0, "intake_qualified": 0, "staged": 0, "rejected": 0,
                                          "secs": 0.0, "runs_24h": 0, "intake_24h": 0})
        d["runs"] += 1; d["intake_qualified"] += r["qualified"]; d["secs"] += r["secs"]
        if r["epoch"] >= now - 86400:
            d["runs_24h"] += 1; d["intake_24h"] += r["qualified"]
    fam_of = lambda src: next((f for f in disc if src == f or src.startswith(f + "-") or src.startswith(f[:3] + "-")
                               or (f == "remote-api" and src.startswith("remote-"))), src)
    for r in _tsv(q / "funnels" / "opportunity-ledger.tsv"):
        try:
            ep = float(r.get("last_seen_epoch") or 0)
        except ValueError:
            ep = 0
        if ep < since:
            continue
        f = fam_of(r.get("source") or "")
        d = disc.setdefault(f, {"source": f, "runs": 0, "intake_qualified": 0, "staged": 0, "rejected": 0, "secs": 0.0,
                                "runs_24h": 0, "intake_24h": 0})
        st = (r.get("state") or "").lower()
        d["staged" if st == "staged" else "rejected" if st == "rejected" else "other"] = d.get(
            "staged" if st == "staged" else "rejected" if st == "rejected" else "other", 0) + 1
    replies = {r.get("thread_id"): r for r in _tsv(q / "email-reply-sla.tsv") if r.get("thread_id")}
    bounced = {(r.get("email") or r.get("address") or "").strip().lower() for r in _tsv(q / "bounced-addresses.tsv")}
    out, seen = collections.OrderedDict(), set()
    try:
        snippets = json.loads((q / "email-sla-snippets.json").read_text(errors="replace"))
    except (OSError, ValueError):
        snippets = {}
    try:
        details = json.loads((q / "funnels" / "inputs" / "gmail_threads_detail.json").read_text(errors="replace"))
    except (OSError, ValueError):
        details = {}
    import datetime as _dt
    for r in _tsv(q / "sent-ledger.tsv"):
        if (r.get("source") or "") == "gmail-sent-backfill" or not r.get("thread_id") or r["thread_id"] in seen:
            continue
        try:
            ep = _dt.datetime.strptime((r.get("sent_at_et") or "")[:16], "%Y-%m-%d %H:%M").replace(tzinfo=ET).timestamp()
        except ValueError:
            continue
        if ep < since:
            continue
        seen.add(r["thread_id"])
        t = out.setdefault(template_of(r.get("subject") or r.get("subject_norm")),
                           {"template": template_of(r.get("subject") or r.get("subject_norm")), "channel": "email",
                            "threads": 0, "human_replies": 0, "auto_acks": 0, "bounced": 0, "threads_24h": 0})
        t["threads"] += 1
        t["threads_24h"] += ep >= now - 86400
        rep = replies.get(r["thread_id"])
        if rep:
            body = snippets.get(r["thread_id"]) if isinstance(snippets, dict) else ""
            body = body if isinstance(body, str) else ((body or {}).get("latest_body") or (body or {}).get("snippet") or "")
            if not body and isinstance(details, dict):
                d_row = details.get(r["thread_id"]) or {}
                msgs = d_row.get("messages") if isinstance(d_row, dict) else None
                if isinstance(msgs, list) and msgs:
                    last_m = msgs[-1] if isinstance(msgs[-1], dict) else {}
                    body = last_m.get("body") or last_m.get("snippet") or ""
                elif isinstance(d_row, dict):
                    body = d_row.get("latest_body") or d_row.get("snippet") or d_row.get("body") or ""
            if AUTO_ACK.search(rep.get("subject") or "") or ACK_BODY.search(body[:800]):
                t["auto_acks"] += 1
            else:
                t["human_replies"] += 1
        t["bounced"] += (r.get("to_norm") or "").lower() in bounced
    paid = _stripe_paid(q)
    flags, alts = [], []
    tracked = {fam_of(r.get("source") or "") for r in _tsv(q / "funnels" / "opportunity-ledger.tsv")}
    for d in disc.values():
        n, s = d["runs"], d["staged"]
        if d["source"] not in tracked:
            d["note"] = "downstream not in ledger (measure before judging)"
            continue
        if n >= ZERO_RUNS and s == 0:
            flags.append({"kind": "discovery", "source": d["source"], "state": "ZERO",
                          "evidence": f"{n} runs, {d['intake_qualified']} intake-qualified, 0 staged in {days:g}d"})
        elif n and n < MIN_SAMPLE:
            d["note"] = "small sample"
    for t in out.values():
        n, h = t["threads"], t["human_replies"]
        t["reply_rate"] = f"{h}/{n}"
        if n >= ZERO_THREADS and h == 0:
            flags.append({"kind": "outreach", "source": t["template"], "state": "ZERO", "evidence": f"{n} threads, 0 human replies"})
        elif n >= ZERO_THREADS and paid["paid_count"] == 0 and h / n < 0.05:
            flags.append({"kind": "outreach", "source": t["template"], "state": "LOW",
                          "evidence": f"{n} threads, {h} human replies ({t['auto_acks']} auto-acks, {t['bounced']} bounced), 0 paid"})
    best_disc = sorted((d for d in disc.values() if d["staged"] > 0), key=lambda d: -d["staged"] / max(d["runs"], 1))
    best_out = sorted((t for t in out.values() if t["threads"] >= 5 and t["human_replies"] > 0),
                      key=lambda t: -t["human_replies"] / t["threads"])
    rate = lambda p: (p["staged"] / max(p["runs"], 1)) if "runs" in p else (p["human_replies"] / max(p["threads"], 1))
    for f in flags:
        pool = best_disc if f["kind"] == "discovery" else best_out
        cur = (disc.get(f["source"]) if f["kind"] == "discovery" else out.get(f["source"])) or {}
        alt = next((p.get("source") or p.get("template") for p in pool
                    if (p.get("source") or p.get("template")) != f["source"]
                    and (p.get("runs") or p.get("threads") or 0) >= MIN_SAMPLE and rate(p) >= 2 * rate(cur)), "")
        f["rotate_to"] = alt or ("new strategy via evolve()" if f["kind"] == "discovery"
                                 else "a new angle or segment (no alternative has 2x the reply rate on 15+ sends yet)")
        alts.append(f"{f['source']} -> {f['rotate_to']}")
    return {"discovery": list(disc.values()), "outreach": list(out.values()), "flags": flags, "alternatives": alts,
            "paid": paid, "days": days}


def write_yield_flags(q: Path, rep: dict) -> Path:
    """state/yield-flags.json: read by outreach_stager and the brief so effort rotates instead of repeating."""
    p = Path(q) / "state" / "yield-flags.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"updated": time.time(), "flags": rep["flags"]}, indent=1))
    tmp.replace(p)
    return p


def format_yields(rep: dict) -> list[str]:
    lines = [f"Yields ({rep['days']:g}d, downstream not intake): discovery " + "; ".join(
        f"{d['source']} {d['runs']} runs/{d['staged']} staged" + (" (untracked)" if "ledger" in d.get("note", "") else "")
        for d in rep["discovery"] if d["runs"] or d["staged"])]
    lines.append("Outreach replies (human/threads): " + "; ".join(
        f"{t['template']} {t['reply_rate']} (+{t['auto_acks']} auto-acks, {t['bounced']} bounced)" for t in rep["outreach"])
        + f"; paid receipts on file: {rep['paid']['paid_count']}")
    for f in rep["flags"]:
        lines.append(f"Diminishing returns {f['state']}: {f['kind']} {f['source']}: {f['evidence']}; rotate to {f['rotate_to']}")
    return lines


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "yields":
        qq = Path(sys.argv[2]) if len(sys.argv) > 2 else Path.home() / "agent-queue"
        r = yield_report(qq)
        write_yield_flags(qq, r)
        print("\n".join(format_yields(r)))
