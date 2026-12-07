#!/usr/bin/env python3
"""Single PRODUCTS registry (~/agent-queue/products.tsv) and its checks.

Why this exists (Rodney, Nov 20 2026 6:56 PM ET): the recurring product loop worked from
hard-coded lists of five products, so anything that existed only on exampleowner.com (the
Reddit Post Time Analyzer, Did TikTok Get Banned?, SeenClearly, Nearby Awareness, the AI
safety demos) was tested once by hand and never again, and nothing noticed that their fix
PRs stayed open. Now:

* products.tsv is the one list. discover.REPOS and headless_guard standing sources read it.
* `--check-site` fetches the live portfolio bundle, extracts every project card title,
  demoUrl and githubUrl, and fails if any is missing from the registry. A new product on the
  site cannot be silently skipped.
* `--smoke` hits every live product (HTTP 200, expected text present, forbidden text absent,
  optional API probe) and prints a TSV. Exit 1 on any FAIL.

Usage: products_registry.py [--check-site] [--smoke]
"""
from __future__ import annotations

import csv
import re
import subprocess
import sys
from pathlib import Path

QUEUE = Path(__file__).resolve().parent.parent
REGISTRY = QUEUE / "products.tsv"
FORBIDDEN = QUEUE / "forbidden_domains.tsv"
SITE = "https://exampleowner.com"
FIELDS = ["key", "name", "kind", "url", "aliases", "repo", "vercel", "expect", "forbid", "probe", "loop"]


def load(path: Path | None = None) -> list[dict]:
    path = path or REGISTRY
    with open(path, newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter="\t"))
    out = []
    for r in rows:
        r = {k: (r.get(k) or "").strip() for k in FIELDS}
        if r["key"]:
            out.append(r)
    return out


def loop_products(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r["loop"].lower() == "yes"]


def repo_tuples(rows: list[dict] | None = None) -> list[tuple[str, str, str]]:
    """(repo, area, product) for discover.REPOS style loops. Deduped by repo, loop=yes only."""
    rows = load() if rows is None else rows
    seen, out = set(), []
    for r in loop_products(rows):
        if r["repo"] and r["repo"].lower() not in seen:
            seen.add(r["repo"].lower())
            out.append((r["repo"], r["name"], re.sub(r"[^a-z0-9]+", "", r["key"].lower())))
    return out


def all_urls(r: dict) -> set[str]:
    urls = {r["url"]} | set(filter(None, r["aliases"].split("|")))
    return {u.rstrip("/").lower() for u in urls if u}


def _curl(url: str, timeout: int = 30) -> tuple[int, str]:
    try:
        p = subprocess.run(
            ["curl", "-sL", "-m", str(timeout), "-A", "Mozilla/5.0 products-registry", "-w", "\n%{http_code}", url],
            capture_output=True, text=True, timeout=timeout + 10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 0, ""
    body, _, code = p.stdout.rpartition("\n")
    return (int(code) if code.isdigit() else 0), body


def site_inventory(fetch=_curl) -> dict:
    """{'titles': [...], 'urls': [...]} from the live portfolio bundle."""
    code, html = fetch(SITE)
    m = re.search(r'src="(/assets/index-[^"]+\.js)"', html)
    if code != 200 or not m:
        raise RuntimeError(f"portfolio HTML or bundle not found (HTTP {code})")
    code, js = fetch(SITE + m.group(1), 60)
    if code != 200 or len(js) < 1000:
        raise RuntimeError(f"portfolio bundle fetch failed (HTTP {code})")
    return inventory_from_js(js)


def inventory_from_js(js: str) -> dict:
    titles = re.findall(r'title:"([^"]{2,80})",(?:inspiration|insight):', js)
    urls = re.findall(r'(?:demoUrl|githubUrl):"(https?://[^"]+)"', js)
    return {"titles": titles, "urls": sorted(set(urls))}


def drift(inv: dict, rows: list[dict]) -> list[str]:
    """Things the site shows that the registry does not know about."""
    known_urls: set[str] = set()
    known_names = set()
    for r in rows:
        known_urls |= all_urls(r)
        known_names.add(r["name"].lower())
    problems = []
    for t in inv["titles"]:
        if t.lower() not in known_names:
            problems.append(f"site card not in registry: {t}")
    for u in inv["urls"]:
        if u.rstrip("/").lower() not in known_urls:
            problems.append(f"site link not in registry: {u}")
    return problems


def load_forbidden(path: Path | None = None) -> list[str]:
    """Domains that were sold, lapsed or are otherwise no longer Rodney's. They must never appear in a live product."""
    path = path or FORBIDDEN
    if not path.exists():
        return []
    with open(path, newline="") as fh:
        return [r["domain"].strip().lower() for r in csv.DictReader(fh, delimiter="\t") if (r.get("domain") or "").strip()]


def forbidden_hits(text: str, domains: list[str]) -> list[str]:
    low = text.lower()
    return [d for d in domains if re.search(r"(?<![a-z0-9-])" + re.escape(d) + r"(?![a-z0-9-])", low)]


def smoke_target(r: dict) -> str:
    if r["kind"] == "concept" or not (r["url"] or r["aliases"]):
        return ""
    cands = [r["url"]] + [a for a in r["aliases"].split("|") if a]
    for c in cands:
        if c and "github.com" not in c:
            return c
    return r["url"]


def smoke_one(r: dict, fetch=_curl, domains: list[str] | None = None) -> tuple[str, str]:
    target = smoke_target(r)
    if not target:
        return "SKIP", "concept or no URL; repo " + (r["repo"] or "none")
    code, body = fetch(target, 30)
    low = body.lower()
    if code != 200:
        return "FAIL", f"HTTP {code}"
    if r["expect"] and r["expect"].lower() not in low:
        return "FAIL", f"missing expected text '{r['expect']}'"
    for bad in filter(None, r["forbid"].split("|")):
        if bad.lower() in low:
            return "FAIL", f"forbidden text present '{bad}'"
    # sold or lapsed domains: scan the HTML and its same-origin scripts (single page apps keep links in the bundle)
    scan = body
    if "github.com" not in target:
        base = re.match(r"https?://[^/]+", target)
        for src in re.findall(r'<script[^>]+src="(/[^"]+\.js[^"]*)"', body)[:6]:
            _, js = fetch(base.group(0) + src, 60) if base else (0, "")
            scan += "\n" + js
        hits = forbidden_hits(scan, domains if domains is not None else load_forbidden())
        if hits:
            return "FAIL", "sold or lapsed domain still present: " + ", ".join(hits)
    if r["probe"]:
        path, _, marker = r["probe"].partition("|")
        base = target.rstrip("/") if "github.com" not in target else ""
        code, body = fetch(base + path, 75)
        if code != 200 or (marker and marker.lower() not in body.lower()):
            return "FAIL", f"probe {path} HTTP {code}" + ("" if code != 200 else f" missing '{marker}'")
    return "PASS", f"HTTP 200 {target}"


VERCEL_FLAG = Path.home() / "agent-queue" / "state" / "VERCEL_PAUSED.flag"


def vercel_paused(flag: Path | None = None, fetch=None) -> bool:
    """True while the Vercel team is billing-paused (HTTP 402 on the portfolio). Self-clears when the site returns 200.

    R5 Nov 23 2026: this used to call an undefined name `fetch`, the NameError was swallowed and the
    flag was reported as paused forever (vouch-usage rested on 'vercel-paused' while the sites returned 200)."""
    flag = Path(flag) if flag is not None else VERCEL_FLAG
    fetch = fetch or _curl
    if not flag.exists():
        return False
    try:
        code, _ = fetch("https://exampleowner.com/", 15)
    except Exception:
        return True
    if code == 200:
        try:
            flag.rename(flag.with_suffix(".flag.cleared"))
        except OSError:
            pass
        return False
    return True


def standing_specs(rows: list[dict] | None = None) -> list[dict]:
    """Recurring headless_guard specs: one live-verify-and-fix job per loop product, plus a drift check."""
    paused = rows is None and vercel_paused()  # live gate only; explicit rows (tests) are unaffected
    rows = load() if rows is None else rows
    specs = []
    for r in loop_products(rows):
        key = r["key"]
        if paused and "github.com" not in (r["url"] or ""):
            continue  # Vercel team billing pause: every hosted check would block on HTTP 402 (T-10602)
        specs.append({
            "slug": f"{key}-live-verify-fix-merge",
            "title": f"{r['name']}: verify the live product, and if anything is broken fix it, merge the fix when CI is green, redeploy and re-verify",
            "area": r["name"], "repo": r["repo"], "kind": "pr", "estimate": 25, "model": "gpt-6.2-sol",
            "recur_hours": 12, "keys": [f"{key}-live-verify-fix-merge"],
            "body": (
                f"Registry row: `python3 ~/agent-queue/tools/products_registry.py --smoke` (key {key}, URL {smoke_target(r) or r['url'] or 'none'}, "
                f"repo {r['repo']}). Run the smoke, then exercise the real core flow in a throwaway Playwright profile "
                "(headless, never Rodney's Chrome). "
                "Bot-protected routes (PM-702, T-99484123229959212179548394): a 403 from BotID or another bot gate on a HeadlessChrome request is "
                "the gate working, not a product defect. Do not retry it, spoof it, or set ABUSE_SKIP_BOTID. Verify that route instead with "
                f"`vercel logs requests --scope rodneygs-projects -p {r.get('vercel') or key} -e production --since 7d -q 'requestPath:\"<route>\"' --json` "
                "(genuine non-headless 2xx = PASS; only headless traffic = SKIP bot-protected, no real-user evidence) plus the unprotected UI and API checks. "
                "Mark that check SKIP (bot-protected), never FAIL, and finish STATUS: SUCCESS when every other check passes. A bot-gate 403 alone is never BLOCKED. "
                "If it fails: open a PR with the mandatory 5-part body (screenshots, evidence of need, "
                "before vs now, plain language) and pr_body_check.py PASS. Rodney approved merging fixes on his own products "
                "(Nov 20 2026 6:56 PM ET): when all checks are green and mergeable, run `gh pr merge <N> --squash` (never --auto), "
                "wait for the Production deployment of the merge SHA, then re-run the live check and record the evidence. Also merge any "
                "of your own earlier open fix PRs for this product that are green. Do not merge reserved SafeDose PRs. "
                "If only Rodney can fix it (account, DNS, purchase), add a row only through python3 ~/agent-queue/tools/needs_rodney_guard.py append (the guard will reject asks that do not need him). "
                "RESULT.md must say pass or fail per check, and name the merged PR and live re-verify."
            ),
        })
    if paused:
        return specs
    specs.append({
        "slug": "products-registry-site-drift",
        "title": "Products registry: compare exampleowner.com project cards and links with products.tsv and add any missing product",
        "area": "System", "repo": "", "kind": "system", "estimate": 10, "model": "gpt-6.2-sol",
        "recur_hours": 12, "keys": ["products-registry-site-drift"],
        "body": (
            "Run `python3 ~/agent-queue/tools/products_registry.py --check-site`. For every line it prints, add a row to "
            "~/agent-queue/products.tsv (key, name equal to the site card title, kind, url, aliases, repo, vercel, expect, forbid, probe, loop) "
            "and rerun until it prints OK. Then run `python3 ~/agent-queue/tools/test_products_registry.py`. No sends, no purchases."
        ),
    })
    return specs


def main(argv: list[str]) -> int:
    rows = load()
    rc = 0
    if "--check-site" in argv:
        try:
            problems = drift(site_inventory(), rows)
        except RuntimeError as exc:
            print(f"SITE CHECK UNAVAILABLE: {exc}")
            return 2
        for p in problems:
            print(p)
        print("OK registry covers every portfolio card and link" if not problems else f"DRIFT {len(problems)}")
        rc = 1 if problems else rc
    if "--smoke" in argv or not argv:
        print("key\tname\turl\tstatus\tdetail")
        for r in rows:
            st, detail = smoke_one(r)
            print(f"{r['key']}\t{r['name']}\t{smoke_target(r) or '-'}\t{st}\t{detail}")
            if st == "FAIL":
                rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
