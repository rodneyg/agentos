#!/usr/bin/env python3
"""Demonstrated-demand discovery, daily rerun (Workstream 5 of t1466u, Nov 26 2026).

Extends tools/opportunity_engine.py instead of duplicating it. The engine hunts first-person asks
(hn-pain, gh-bounty, appstore-gaps) every 20 min; its ledger shows ~99% rejection for hn-pain and
gh-bounty and the only producing family is appstore-gaps (SafeDose competitor complaints). What it
never looks at is CROWD demand: high-engagement threads where many people share a problem. This
script adds that one signal, matches it to Rodney's existing products first, and keeps the
workstream log. Zero AI calls, public no-login endpoints only. Nothing posts, sends or buys.

Each run appends JSON lines to state/workstreams/demand-discovery.jsonl:
  evidence   one per new high-engagement thread (deduped by url forever)
  qualified  product fit + crowd demand + a known buyer channel, with next_action
  rejected   with reason (no fit, no buyer path, temporary, excluded, saturated list)
  metrics    engine family precision + 24h ledger counts for pain/product-gap/bounty
  verdict    more / hold / less, from evidence (7-day qualified and responses), not guesses
and rewrites state/workstreams/demand-discovery-latest.md. When something qualifies and no
demand-qualify ticket is open, it stages ONE headless ticket (cap 1 per day) so a model checks
saturation and takes the concrete next action within the standing rules.

Exploration: query arms rotate by day so the search space keeps moving; when the 7-day verdict
is 'less', the run doubles the rotation width instead of repeating the same queries.

  demand_discovery.py [--dry-run] [--no-stage] [--days 7]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
Q = Path(os.environ.get("AGENT_QUEUE", Path.home() / "agent-queue"))
LOG_REL = "state/workstreams/demand-discovery.jsonl"
LATEST_REL = "state/workstreams/demand-discovery-latest.md"
UA = "Mozilla/5.0 agent-queue-demand-discovery/1.0"
ALGOLIA = "https://hn.algolia.com/api/v1/search"

CROWD_MIN_POINTS = 150
CROWD_MIN_COMMENTS = 100
ASK_MIN_POINTS = 20

# Query arms. Each run uses ROTATE of them (by day), plus all on the first run.
CROWD_QUERIES = ["leak", "exposed", "banned", "shutting down", "price increase", "closed my account",
                 "AI generated", "bots", "vibe coded", "peptide", "GLP-1", "privacy", "locked out",
                 "alternative", "screenshot", "chrome extension", "reddit", "spam", "fake reviews",
                 "supabase", "stripe", "iMessage", "encryption", "PGP", "dose", "subscription"]
ASK_QUERIES = ["is there a tool", "is there an app", "i would pay", "looking for a tool", "how do you manage",
               "alternative to", "anyone know", "recommend a", "what do you use for", "how do you verify"]
ROTATE = 8

# Products first. keywords -> product key; channel = where its buyers already gather.
# promo_hold: do not promote until production verification passes (standing rule).
PRODUCTS = {
    "vouch": {"re": r"\b(ai[- ]generated|ai[- ]edited|llm[- ]generated|generated (text|comments?)|bots?\b.*(comment|hn|forum)|"
                    r"slop|human[- ]written|verify (a )?human|proof of (humanity|personhood)|sign(ed)? comments?)",
              "channel": "HN, Lobsters, community moderators (r/ModSupport), Vouch community pilot",
              "promo_hold": False},
    "screenhawk": {"re": r"\b(screenshot|screen (capture|grab)|ask (ai|chatgpt) about (my|the) screen|"
                         r"select (an )?area|chrome extension.*(ai|gpt))",
                   "channel": "Chrome Web Store, r/chrome_extensions, productivity communities",
                   "promo_hold": True},
    "safedose": {"re": r"\b(peptide|reconstitut|glp-?1|semaglutide|tirzepatide|retatrutide|injection tracker|"
                       r"dose calculator|syringe|bac(teriostatic)? water)",
                 "channel": "r/Peptides, r/Semaglutide, r/Biohackers, App Store search",
                 "promo_hold": True},
    "safe": {"re": r"\b(pgp|gpg|end[- ]to[- ]end encrypt|encrypt(ed)? (messages?|imessage)|imessage privacy)",
             "channel": "App Store, privacy communities", "promo_hold": True},
    "reddit-analytics": {"re": r"\b(best time to post|subreddit (analytics|timing))",
                         "channel": "r/SideProject, marketers", "promo_hold": False},
}
SATURATED = {  # checked by hand Nov 26 2026, links in the jsonl; re-check monthly
    "reddit-analytics": "ChatterAPI, Postpone, Delay for Reddit, KissMyPost already free",
    "screenhawk": "5+ Chrome extensions (Screenshot to ChatGPT, Snip to AI, Ask Screenshot) plus native browser AI",
}
SKILLS_RE = re.compile(r"\b(ios|swift|android|react native|expo|mobile app|supabase|rls|stripe|chrome extension|"
                       r"ai agent|llm|bluetooth|ble)\b", re.I)
TEMPORARY_RE = re.compile(r"\b(outage|is down|down for|incident|status page|today only)\b", re.I)
EXCLUDED_RE = re.compile(r"\b(company-01|company-02|company-03|company-04|company-05|company-06|company-07|company-08|company-09 studios|"
                         r"company-10|company-11|formerco|partnerco|Person-02|Person-01)\b", re.I)


def now_et() -> str:
    return dt.datetime.now(ET).strftime("%Y-%m-%d %H:%M ET")


def log_path(q: Path = Q) -> Path:
    return q / LOG_REL


def read_log(q: Path = Q) -> list[dict]:
    p = log_path(q)
    out = []
    if p.is_file():
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def append(q: Path, rows: list[dict]) -> None:
    p = log_path(q)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=True) + "\n")


def get_json(url: str, timeout: int = 12):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(6_000_000).decode("utf-8", "replace"))


def algolia(query: str, tags: str, since: int, min_points: int, get=get_json) -> list[dict]:
    qs = urllib.parse.urlencode({"query": query, "tags": tags, "hitsPerPage": 20,
                                 "numericFilters": f"created_at_i>{since},points>={min_points}"})
    try:
        hits = get(f"{ALGOLIA}?{qs}").get("hits", [])
    except Exception as e:  # network errors are logged as zero yield, never fatal
        return [{"_error": f"{type(e).__name__}: {str(e)[:120]}", "_query": query}]
    out = []
    for h in hits:
        out.append({"url": f"https://news.ycombinator.com/item?id={h.get('objectID')}",
                    "title": (h.get("title") or "")[:200], "points": int(h.get("points") or 0),
                    "comments": int(h.get("num_comments") or 0), "created": (h.get("created_at") or "")[:10],
                    "link": h.get("url") or "", "query": query, "tags": tags})
    return out


def pick_arms(arms: list[str], day: int, width: int) -> list[str]:
    width = max(1, min(width, len(arms)))
    start = (day * width) % len(arms)
    return [arms[(start + i) % len(arms)] for i in range(width)]


# Explicit SafeDose mention required before a feature/improvement ticket (Rodney
# Nov 29 2026 6:12 PM ET: trust and reliability only, no unrequested features).
# Generic peptide / GLP-1 / dose-calculator language is not enough.
SAFEDOSE_NAMED_RE = re.compile(
    r"safedose|safedose\.exampleowner\.com|safe-dose(?:-landing-page)?\.vercel\.app",
    re.I,
)


def evidence_names_safedose(text: str) -> bool:
    """True when the evidence text explicitly names SafeDose or its live host."""
    return bool(SAFEDOSE_NAMED_RE.search(text or ""))


def evidence_text(item: dict) -> str:
    """Title, URL/link, and any body/snippet fields the fetcher may include."""
    return " ".join(str(item.get(k) or "") for k in
                    ("title", "link", "url", "text", "story_text", "comment_text", "body"))


def match_product(text: str, evidence: str | None = None) -> str | None:
    blob = text if evidence is None else evidence
    for key, p in PRODUCTS.items():
        if re.search(p["re"], text, re.I):
            if key == "safedose" and not evidence_names_safedose(blob):
                continue
            return key
    return None


def judge(item: dict) -> dict:
    """Return a qualified or rejected record for one evidence item. Rules, not probabilities."""
    text = item["title"] + " " + item.get("link", "")
    crowd = item["points"] >= CROWD_MIN_POINTS or item["comments"] >= CROWD_MIN_COMMENTS
    ask = item["tags"] == "ask_hn" and item["points"] >= ASK_MIN_POINTS
    base = {"ts_et": now_et(), "url": item["url"], "title": item["title"], "points": item["points"],
            "comments": item["comments"]}
    if EXCLUDED_RE.search(text):
        return {**base, "type": "rejected", "reason": "excluded company or person"}
    if TEMPORARY_RE.search(text):
        return {**base, "type": "rejected", "reason": "temporary pain (outage or incident)"}
    if not (crowd or ask):
        return {**base, "type": "rejected", "reason": "engagement below bar"}
    prod = match_product(text, evidence=evidence_text(item))
    if prod:
        if prod in SATURATED:
            return {**base, "type": "rejected", "product": prod,
                    "reason": f"product fit but market saturated: {SATURATED[prod]}"}
        p = PRODUCTS[prod]
        nxt = ("stage product improvement or positioning from the thread's asks; no public promotion until "
               "production verification passes") if p["promo_hold"] else (
               "hand evidence to product distribution (WS3) and stage one community-native draft for approval")
        return {**base, "type": "qualified", "product": prod, "channel": p["channel"], "next_action": nxt}
    if SKILLS_RE.search(text):
        return {**base, "type": "qualified", "product": None, "channel": "service (WS1 agent-powered services)",
                "next_action": "check saturation and named buyers; route to WS1 if a buyer with budget is visible"}
    return {**base, "type": "rejected", "reason": "no product or skills fit"}


def engine_metrics(q: Path) -> dict:
    m = {"family_precision": {}, "ledger_24h": {}}
    try:
        st = json.loads((q / "dispatch/opportunity-engine.json").read_text())
        m["family_precision"] = st.get("family_precision") or st.get("last_run", {}).get("family_precision") or {}
    except Exception:
        pass
    try:
        cutoff = time.time() - 86400
        for line in (q / "funnels/opportunity-ledger.tsv").read_text(errors="replace").splitlines()[1:]:
            c = line.split("\t")
            if len(c) > 5 and c[4] in ("pain", "product-gap", "bounty") and c[2].isdigit() and int(c[2]) >= cutoff:
                k = f"{c[3]}|{c[5]}"
                m["ledger_24h"][k] = m["ledger_24h"].get(k, 0) + 1
    except Exception:
        pass
    return m


def responses(q: Path) -> int:
    """External responses on demand-discovery actions (demand/actions.jsonl rows sourced here)."""
    n = 0
    try:
        latest = {}
        for line in (q / "demand/actions.jsonl").read_text(errors="replace").splitlines():
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "demand-discovery" in str(r.get("source", "")) and r.get("id"):
                latest[r["id"]] = r
        n = sum(1 for r in latest.values() if r.get("status") in ("replied", "meeting", "proposal", "won"))
    except OSError:
        pass
    return n


def verdict(rows: list[dict], q: Path, days: int = 7) -> dict:
    cutoff = (dt.datetime.now(ET) - dt.timedelta(days=days)).strftime("%Y-%m-%d")
    recent = [r for r in rows if str(r.get("ts_et", ""))[:10] >= cutoff]
    qual = sum(1 for r in recent if r.get("type") == "qualified")
    acts = sum(1 for r in recent if r.get("type") == "action")
    resp = responses(q)
    if resp > 0:
        v, why = "more", f"{resp} external responses in {days}d"
    elif qual == 0:
        v, why = "less", f"0 qualified in {days}d; widen rotation and try new query arms"
    elif acts == 0:
        v, why = "hold", f"{qual} qualified but 0 actions taken in {days}d; the bottleneck is follow-through"
    else:
        v, why = "hold", f"{qual} qualified, {acts} actions, 0 responses yet in {days}d"
    return {"type": "verdict", "ts_et": now_et(), "window_days": days, "qualified": qual, "actions": acts,
            "responses": resp, "verdict": v, "why": why}


def open_ticket(q: Path, home: Path) -> str | None:
    for base in (q / "ready", home):
        for d in base.glob("T-*-demand-qualify-*"):
            if not (d / "RESULT.md").is_file():
                return d.name
    return None


def stage_ticket(q: Path, home: Path, quals: list[dict], dry: bool) -> str | None:
    today = dt.datetime.now(ET).strftime("%Y%m%d")
    # t1725u: do not stage a qualify ticket unless a candidate feeds a binding constraint.
    # Isolated tests have no objectives file, so generator_may_stage allows them.
    try:
        import specialist_objectives as _so
        blob = " ".join((str(x.get("title") or "") + " " + str(x.get("product") or "") + " " + str(x.get("next_action") or "")) for x in quals)
        if not _so.generator_may_stage(q, blob or "demand-qualify"):
            return None
    except Exception:
        pass
    if any(today in d.name for base in (q / "ready", home) for d in base.glob("T-*-demand-qualify-*")):
        return None
    if open_ticket(q, home) or not quals:
        return None
    sys.path.insert(0, str(q / "tools"))
    try:
        import task_ids
        (q / "dispatch").mkdir(parents=True, exist_ok=True)
        tid = f"T-{task_ids.allocate_task_ids(1, home=home, queue=q, holder='demand_discovery')[0]}"
    except Exception:
        return None
    name = f"{tid}-demand-qualify-{today}"
    if dry:
        return name
    d = q / "ready" / name
    (d / "evidence").mkdir(parents=True, exist_ok=True)
    (d / "evidence" / "candidates.json").write_text(json.dumps(quals[:5], indent=1))
    (d / "LANE").write_text("headless\n")
    (d / "MODEL").write_text("gpt-6.2-sol\n")   # qualification is a judgment call (LESSONS T-394)
    (d / "EFFORT").write_text("medium\n")
    (d / "ESTIMATE_MIN").write_text("25\n")
    (d / "APPROVED").write_text(
        "Approved by: Example Owner (t1466u, Nov 26 2026 4:52 PM ET, own words: \"Continuously investigate "
        "problems with evidence that people or businesses are actively seeking solutions... I don't want to "
        "manually schedule these activities or approve routine internal decisions.\"; staged by tools/demand_discovery.py, recurring parent FW-4)\n"
        f"Approved at: {now_et()}\nBoard row: {tid}\n")
    (d / "VALUE").write_text("B\n")   # t1669u: stage_lint requires VALUE A to D; APPROVED must be exactly 3 lines
    (d / "TASK.md").write_text(TASK_TMPL.replace("__TID__", tid))
    (d / "VERIFY.sh").write_text(VERIFY_TMPL)
    os.chmod(d / "VERIFY.sh", 0o755)
    rows = q / "next-queue" / f"pending-board-rows-{today}-demand-discovery.tsv"
    rows.parent.mkdir(parents=True, exist_ok=True)
    hdr = "ID\tLinear ID\tTitle\tDescription / acceptance criteria\tProduct/Area\tStatus\tAgent\tSent to agent\tDone at\tTurnaround\n"
    line = (f"{tid}\t\tDemand discovery: qualify {len(quals[:5])} crowd-demand candidates and take one next action\t"
            f"See TASK.md in ready/{name}\tIncome\tReady\tCodex (Mini)\t{now_et()}\t\t\n")
    with rows.open("a", encoding="utf-8") as f:
        if rows.stat().st_size == 0:
            f.write(hdr)
        f.write(line)
    return name


TASK_TMPL = """# __TID__ Demand discovery: qualify crowd-demand candidates, take one next action

Recurring parent: FW-4 (flywheels/FW-4-demand-discovery.md). Workstream 5 of Rodney's t1466u.
Board row: __TID__ on the Agent Task Board. Stage Board updates in pending-board-update.tsv.

Read ~/agent-queue/TASK_RULES.md and ~/agent-queue/LESSONS.md first. Keep CHECKPOINT.md current (ET).

## Input
evidence/candidates.json: up to 5 high-engagement threads that tools/demand_discovery.py matched to an
existing product or to Rodney's skills. Prior verdicts and rejections: ~/agent-queue/state/workstreams/demand-discovery.jsonl.

## Goal
For each candidate, decide ADVANCE or REJECT with evidence links:
1. Demand: quote the specific asks (comment links) showing people want a solution, not just discussing it.
2. Existing products first: does Vouch, ScreenHawk, SafeDose, Safe, TempleToss or a site offer already answer it?
   Read products.tsv. SafeDose, Phantom, Safe and ScreenHawk are on promotion hold until verified.
3. Saturation: name the top 3 existing solutions with links and prices. Saturated with free options = REJECT.
4. Buyer path: a specific community, marketplace or named buyer you can reach. None = REJECT.
5. ADVANCE only with all three (demand links, buyer path, concrete next action). Take the next action if it is
   internal and reversible (a GitHub issue draft in a file, a product PR on a fresh branch, a positioning note).
   Anything public (posts, comments, emails, DMs) is a DRAFT in drafts.md only; outreach to people goes to the
   Monday queue through the approval-record gate, never sent from here.

## Output
- report.tsv header: url	decision	product	reason	next_action	evidence_links
- Append one JSON line per decision to ~/agent-queue/state/workstreams/demand-discovery.jsonl
  (type qualified or rejected, plus type action for anything you did), with source "__TID__".
- RESULT.md first line STATUS: SUCCESS | BLOCKED | FAILED, then counts, then `## ATTEMPTS`, `## How we verified`.

## Hard limits
No posts, sends, purchases, sign-ups or logins. Use a clean isolated browser profile (not regular Chrome as the first path). No captcha bypass.
No em or en dashes. No personal info, no business entity name. Excluded companies: Company-01, Company-02, Company-03, Company-04,
Company-05, Company-06, Company-07, Company-08, Company-09 Studios, Company-10, Company-11. Never contact Person-02 or Person-01.
"""

VERIFY_TMPL = """#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
test -f RESULT.md || { echo "FAIL no RESULT.md"; exit 1; }
head -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$' || { echo "FAIL bad status line"; exit 1; }
grep -Fxq '## How we verified' RESULT.md || { echo "FAIL no How we verified"; exit 1; }
if ! head -1 RESULT.md | grep -q '^STATUS: SUCCESS$'; then echo "PASS reported-not-success"; exit 0; fi
python3 - <<'VPY'
import csv
from pathlib import Path
rows = list(csv.DictReader(open('report.tsv', encoding='utf-8-sig'), delimiter='\\t'))
assert rows, 'empty report.tsv'
for r in rows:
    assert r.get('decision') in ('ADVANCE', 'REJECT'), r
    assert (r.get('reason') or '').strip(), 'missing reason'
    if r['decision'] == 'ADVANCE':
        assert 'http' in (r.get('evidence_links') or ''), 'advance without links'
        assert (r.get('next_action') or '').strip(), 'advance without next action'
for f in ('RESULT.md', 'report.tsv'):
    t = Path(f).read_text(errors='ignore')
    assert '\\u2014' not in t and '\\u2013' not in t, 'dash in ' + f
print('PASS')
VPY
"""


def write_latest(q: Path, run: dict, quals: list[dict], rej: int, v: dict, m: dict, staged: str | None) -> None:
    lines = [f"# Demand discovery, latest run {run['ts_et']}", "",
             f"New evidence: {run['evidence']}. Qualified: {len(quals)}. Rejected: {rej}. Errors: {run['errors']}.",
             f"Verdict ({v['window_days']}d): {v['verdict'].upper()}: {v['why']}.",
             f"Ticket staged: {staged or 'none'}", "", "## Qualified this run"]
    lines += [f"- [{x['title']}]({x['url']}) {x['points']} pts, {x['comments']} comments; product "
              f"{x.get('product') or 'service'}; next: {x['next_action']}" for x in quals] or ["- none"]
    lines += ["", "## Engine family precision (opportunity_engine)",
              json.dumps(m.get("family_precision", {})), "", "## Engine ledger, last 24h (pain, product-gap, bounty)",
              json.dumps(m.get("ledger_24h", {}))]
    p = q / LATEST_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(q: Path = Q, home: Path | None = None, dry: bool = False, stage: bool = True, days: int = 7,
        get=get_json) -> dict:
    home = home or Path.home()
    prior = read_log(q)
    seen = {r.get("url") for r in prior if r.get("type") in ("evidence", "qualified", "rejected")}
    last_v = next((r for r in reversed(prior) if r.get("type") == "verdict"), None)
    width = ROTATE * (2 if last_v and last_v.get("verdict") == "less" else 1)
    first = not prior
    day = dt.datetime.now(ET).timetuple().tm_yday
    since = int(time.time()) - days * 86400
    crowd_q = CROWD_QUERIES if first else pick_arms(CROWD_QUERIES, day, width)
    ask_q = ASK_QUERIES if first else pick_arms(ASK_QUERIES, day, max(3, width // 2))
    items, errors = [], 0
    for qq in crowd_q:
        items += algolia(qq, "story", since, CROWD_MIN_POINTS, get)
    for qq in ask_q:
        items += algolia(qq, "ask_hn", since, ASK_MIN_POINTS, get)
    new, out, quals, rej = {}, [], [], 0
    for it in items:
        if "_error" in it:
            errors += 1
            continue
        if it["url"] in seen or it["url"] in new:
            continue
        new[it["url"]] = it
    for it in sorted(new.values(), key=lambda x: -(x["points"] + x["comments"])):
        out.append({"type": "evidence", "ts_et": now_et(), "source": "hn-crowd" if it["tags"] == "story" else "hn-ask",
                    **{k: it[k] for k in ("url", "title", "points", "comments", "created", "link", "query")}})
        j = judge(it)
        out.append(j)
        if j["type"] == "qualified":
            quals.append(j)
        else:
            rej += 1
    m = engine_metrics(q)
    runrec = {"type": "metrics", "ts_et": now_et(), "evidence": len(new), "qualified": len(quals), "rejected": rej,
              "errors": errors, "arms": len(crowd_q) + len(ask_q), "width": width, **m}
    out.append(runrec)
    staged = None
    if stage and quals:
        staged = stage_ticket(q, home, quals, dry)
        if staged:
            out.append({"type": "action", "ts_et": now_et(), "action": "staged qualify ticket", "target": staged,
                        "candidates": [x["url"] for x in quals[:5]]})
    v = verdict(prior + out, q, days)
    out.append(v)
    if not dry:
        append(q, out)
        write_latest(q, runrec, quals, rej, v, m, staged)
    return {"evidence": len(new), "qualified": len(quals), "rejected": rej, "errors": errors,
            "staged": staged, "verdict": v["verdict"], "why": v["why"]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-stage", action="store_true")
    ap.add_argument("--days", type=int, default=7)
    a = ap.parse_args(argv)
    if (Q / "PAUSED").exists() and not a.dry_run:
        print(now_et(), "PAUSED present, skipping")
        return 0
    r = run(Q, dry=a.dry_run, stage=not a.no_stage, days=a.days)
    print(now_et(), json.dumps(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
