#!/usr/bin/env python3
"""Tests for the products registry (Rodney Nov 20 2026 6:56 PM ET).

Root cause being guarded: the recurring loop used hard-coded product lists, so products that
exist only on exampleowner.com (Reddit Post Time Analyzer, Did TikTok Get Banned?, SeenClearly,
Nearby Awareness, AI safety demos) were never re-tested and their fix PRs sat unmerged.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

os.environ["HG_SELFTEST"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent))

import discover as d  # noqa: E402
import headless_guard as hg  # noqa: E402
import products_registry as pr  # noqa: E402

FAILS = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


rows = pr.load()
keys = [r["key"] for r in rows]
check(len(keys) == len(set(keys)), "registry keys are unique")

# Recurring smoke checks must follow live aliases as production moves.
for r in pr.loop_products(rows):
    if r["kind"] == "live":
        host = urlsplit(r["url"]).hostname or ""
        check(
            not re.search(r"-[a-z0-9]{9}-[a-z0-9-]+-projects\.vercel\.app$", host.rstrip(".")),
            f"live smoke URL avoids a deployment-hash host for {r['key']}",
        )

for must in ("reddit-analytics", "tiktok-ban", "seenclearly", "nearby-awareness", "templetoss", "screenhawk"):
    check(must in keys, f"registry has {must}")

# 1. every loop product repo is in discover.REPOS
have = {r[0].lower() for r in d.REPOS}
for r in pr.loop_products(rows):
    if r["repo"]:
        check(r["repo"].lower() in have, f"discover.REPOS covers {r['repo']}")

# 2. every loop product gets a recurring live-verify spec from the guard
cands = hg._analysis_candidates({}, ignore_recur=True)
slugs = [c["slug"] for c in cands]
import glob
def _staged(slug):
    """Standing specs are skipped while an earlier copy is open, so also accept a staged or launched folder."""
    if any(s.startswith(slug) for s in slugs):
        return True
    q = Path.home() / "agent-queue"
    pats = [str(q / "next-queue" / f"T-*-{slug}*"), str(q / "ready" / f"T-*-{slug}*"), str(Path.home() / f"T-*-{slug}*")]
    return any(glob.glob(p) for p in pats)
for r in pr.loop_products(rows):
    check(_staged(f"{r['key']}-live-verify-fix-merge"), f"guard stages live-verify for {r['key']}")
check(_staged("products-registry-site-drift"), "guard stages the site drift check")
body = pr.standing_specs(rows)[[x["slug"] for x in pr.standing_specs(rows)].index("reddit-analytics-live-verify-fix-merge")]["body"]
check("gh pr merge" in body and "re-run the live check" in body, "live-verify spec merges green fixes and re-verifies live")
check(not re.search("[\u2013\u2014]", body), "spec body has no em or en dashes")

# 3. drift detection: a new card and link on the site that the registry lacks is reported
fake_js = (
    'x={title:"Brand New Tool",inspiration:"i",description:"d",demoUrl:"https://brand-new.example.com/",githubUrl:"https://github.com/rodneyg/brand-new"},'
    'y={title:"Boundary Erosion",insight:"i",demoUrl:"https://v0-interactive-ai-demo.vercel.app/",githubUrl:"https://github.com/rodneyg/AI-Safety-2"}'
)
inv = pr.inventory_from_js(fake_js)
probs = pr.drift(inv, rows)
check(any("Brand New Tool" in p for p in probs), "drift reports an unknown site card")
check(any("brand-new.example.com" in p for p in probs), "drift reports an unknown site link")
check(not any("Boundary Erosion" in p or "AI-Safety-2" in p for p in probs), "drift ignores known products")

# 4. smoke logic
row = {k: "" for k in pr.FIELDS}
row.update(key="t", name="T", kind="live", url="https://t.example/", expect="Hello", forbid="For Sale|v0 App", loop="yes")
ok = lambda u, t=30: (200, "<title>Hello</title>")
check(pr.smoke_one(row, ok)[0] == "PASS", "smoke passes on good page")
check(pr.smoke_one(row, lambda u, t=30: (404, ""))[0] == "FAIL", "smoke fails on 404")
check(pr.smoke_one(row, lambda u, t=30: (200, "Hello Domain For Sale"))[0] == "FAIL", "smoke fails on forbidden text")
check(pr.smoke_one(row, lambda u, t=30: (200, "nothing"))[0] == "FAIL", "smoke fails on missing text")
row["probe"] = "/api/x|heat"
calls = []
def probe(u, t=30):
    calls.append(u)
    return (200, "Hello") if u == "https://t.example" or u == "https://t.example/" else (200, "heat map")
check(pr.smoke_one(row, probe)[0] == "PASS" and calls[-1] == "https://t.example/api/x", "smoke runs the API probe")
row2 = dict(row, kind="concept", url="", aliases="")
check(pr.smoke_one(row2, ok)[0] == "SKIP", "concept products are skipped, not failed")

# 5. Slow Burn and Approver in the Footer, with live site + GitHub URLs (Nov 20 2026 follow-up)
js_cards = (
    'title:"Slow Burn",insight:1,demoUrl:"https://ai-research-2.vercel.app",'
    'githubUrl:"https://github.com/rodneyg/AI-Research-2",'
    'title:"Approver in the Footer",insight:1,demoUrl:"https://ai-research-3.vercel.app",'
    'githubUrl:"https://github.com/rodneyg/AI-Research-3"'
)
issues = pr.drift(pr.inventory_from_js(js_cards), rows)
check(issues == [], "Slow Burn and Approver cards are in the registry" + (f": {issues}" if issues else ""))
keys = {r["key"] for r in rows}
check("slow-burn" in keys and "approver-in-the-footer" in keys, "products.tsv has Slow Burn and Approver rows")
by_key = {r["key"]: r for r in rows}
check(by_key["slow-burn"]["url"] == "https://ai-research-2.vercel.app" and by_key["slow-burn"]["repo"] == "rodneyg/AI-Research-2", "Slow Burn URL and repo match the live site and GitHub")
check(by_key["approver-in-the-footer"]["url"] == "https://ai-research-3.vercel.app" and by_key["approver-in-the-footer"]["repo"] == "rodneyg/AI-Research-3", "Approver URL and repo match the live site and GitHub")
repos = {t[0] for t in pr.repo_tuples(rows)}
check("rodneyg/AI-Research-2" in repos and "rodneyg/AI-Research-3" in repos, "loop=yes repos include AI-Research-2 and AI-Research-3")

# 6. the live portfolio matches the registry right now (skips if offline)

try:
    live = pr.drift(pr.site_inventory(), rows)
    check(live == [], "live exampleowner.com cards and links are all in the registry" + (f": {live}" if live else ""))
except RuntimeError as exc:
    print(f"skip live site check: {exc}")

# 6. sold or lapsed domains must never appear in a live product (HTML or its scripts)
fd = pr.load_forbidden()
check("seenclearly.com" in fd and "safedoseai.com" in fd, "forbidden domain list has seenclearly.com and safedoseai.com")
check(pr.forbidden_hits('<a href="https://seenclearly.com">x</a>', fd) == ["seenclearly.com"], "forbidden_hits finds a sold domain")
check(pr.forbidden_hits("https://v0-human-truths-through-metaphor.vercel.app and notseenclearly.community", fd) == [], "forbidden_hits ignores the vercel app and look-alikes")
spa = {k: "" for k in pr.FIELDS}
spa.update(key="spa", name="Spa", kind="live", url="https://spa.example/", expect="Spa", loop="yes")
def spa_fetch(u, t=30):
    if u.endswith("/assets/app.js"):
        return 200, 'x={demoUrl:"https://seenclearly.com"}'
    return 200, '<title>Spa</title><script src="/assets/app.js"></script>'
st, detail = pr.smoke_one(spa, spa_fetch, domains=fd)
check(st == "FAIL" and "seenclearly.com" in detail, "smoke fails when a sold domain is only in the JS bundle")
clean = lambda u, t=30: (200, '<title>Spa</title><script src="/assets/app.js"></script>') if not u.endswith(".js") else (200, 'x={demoUrl:"https://v0-human-truths-through-metaphor.vercel.app"}')
check(pr.smoke_one(spa, clean, domains=fd)[0] == "PASS", "smoke passes when only current URLs are present")
check(any(r["key"] == "portfolio" for r in rows), "registry covers the portfolio itself")

# 7. T-99484123229959212179548394 regression: a BotID 403 on headless must not end a live-verify ticket BLOCKED
_lv = [s for s in pr.standing_specs(rows) if s["slug"].endswith("-live-verify-fix-merge")]
check(_lv and all("A bot-gate 403 alone is never BLOCKED" in s["body"] and "vercel logs requests" in s["body"] for s in _lv),
      "live-verify specs treat a bot-gate 403 as SKIP with a vercel request-log check, never BLOCKED")
check(all("ABUSE_SKIP_BOTID" in s["body"] for s in _lv), "live-verify specs forbid disabling BotID")

print("FAILED: %d" % len(FAILS) if FAILS else "ALL PASS")
sys.exit(1 if FAILS else 0)
