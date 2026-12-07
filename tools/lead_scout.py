#!/usr/bin/env python3
"""Codex-free outreach lead step (COS-43). Plain code, public pages only, no browser, no sends.

Finds defendants named in recent website-accessibility dockets (suitcast.com lists them with CourtListener docket links,
the same source family T-11165 used), resolves each to its own Shopify store, reads the address the store itself publishes,
and writes T-11165-style rows that outreach_stager.docket_candidates already consumes. axe scans are run separately by
scan_new_leads() through the isolated headless browser. Dedupe against the sent ledger and EXCLUDE happens again in the stager.

  python3 tools/lead_scout.py [--max 40] [--dry-run]
"""
from __future__ import annotations
import argparse, csv, re, subprocess, sys, urllib.request, concurrent.futures as cf
from datetime import datetime
from pathlib import Path

HOME = Path.home()
Q = HOME / "agent-queue"
UA = {"User-Agent": "Mozilla/5.0 (compatible; lead-scout)"}
SEEDS = ["/lawsuits", "/lawsuits/industry/retail-ecommerce", "/lawsuits/industry/apparel", "/lawsuits/industry/jewelry",
         "/lawsuits/industry/beauty-salon-spa", "/lawsuits/industry/food-beverage", "/lawsuits/industry/entertainment-media",
         "/lawsuits/industry/fitness", "/firms/gottlieb-associates", "/firms/joseph-norinsberg-llc", "/firms/mendez-law-offices-pllc",
         "/firms/law-office-of-pelayo-duran-pa", "/firms/bursor-and-fisher-p-a", "/firms/equal-access-law-group-pllc",
         "/firms/nye-stirling-hale-miller-sweet-llp", "/lawsuits/florida", "/lawsuits/new-york", "/lawsuits/california",
         "/lawsuits/new-jersey", "/lawsuits/illinois", "/lawsuits/texas", "/lawsuits/georgia", "/lawsuits/pennsylvania"]
NOT_STORE = re.compile(r"\b(hospital|university|college|school|bank|insurance|restaurant|hyundai|honda|toyota|ford|dental|clinic|law|church|county|city of|"
                       r"nvidia|google|amazon|apple|walmart|target corp|llp|pllc|medical|health system|realty|properties|hotel|resort|auto|motors)\b", re.I)
SUFFIX = re.compile(r"\b(llc|l l c|inc|incorporated|corp|corporation|co|company|ltd|limited|lp|llp|pllc|group|holdings|the)\b", re.I)
CX_PREFIXES = {"support", "help", "helpdesk", "orders", "customerservice", "customercare", "cs", "care", "service", "customer.service", "customersupport"}
GENERIC = {"accessibility", "a11y", "ada", "compliance", "legal", "engineering", "dev", "tech", "web", "founders", "press", "partnerships",
           "info", "hello", "support", "help", "helpdesk", "contact", "customercare", "customerservice", "cs", "orders", "sales", "shop", "care", "service", "team", "contact.us", "hi", "customer.service", "customersupport"}
PREFER = ["accessibility", "a11y", "ada", "compliance", "legal", "engineering", "dev", "tech", "web", "founders", "press", "partnerships",
          "hello", "info", "contact", "team", "sales", "shop", "care", "service", "support", "help", "customercare", "customerservice", "orders"]


def is_cx_email(email: str) -> bool:
    local = (email or "").strip().lower().split("@", 1)[0]
    return local in CX_PREFIXES


def get(url, timeout=12):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
            return r.status, r.geturl(), r.read(400000).decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001
        return 0, url, ""


def dockets() -> dict[str, dict]:
    out = {}
    seeds = list(SEEDS)
    _, _, idx = get("https://suitcast.com/lawsuits", 25)
    seeds += [x for x in dict.fromkeys(re.findall(r'href="(/(?:firms|lawsuits)/[a-z0-9/-]{2,70})"', idx)) if x not in seeds]
    for p in seeds[:90]:
        _, _, h = get("https://suitcast.com" + p, 25)
        for m in re.finditer(r"courtlistener\.com/docket/(\d+)/([a-z0-9-]+)/", h):
            did, slug = m.groups()
            if "-v-" not in slug or did in out:
                continue
            name = slug.split("-v-", 1)[1]
            out[did] = {"docket": f"https://www.courtlistener.com/docket/{did}/{slug}/", "source": "https://suitcast.com" + p,
                        "caption": slug.replace("-", " ").title(), "name": name}
    return out


def domain_guesses(name_slug: str) -> list[str]:
    words = [w for w in SUFFIX.sub(" ", name_slug.replace("-", " ")).split() if w]
    if not words or len(words) > 4:
        return []
    j = "".join(words)
    cands = [j, "-".join(words)]
    if len(words) > 1:
        cands.append("shop" + j)
        cands.append(j + "shop")
    return [f"{c}.com" for c in dict.fromkeys(cands) if len(c) > 3]


def brand_ok(words, html):
    title = " ".join(re.findall(r"<title[^>]*>(.*?)</title>|og:site_name\"?\s*content=\"([^\"]*)", html[:60000], re.S | re.I)[0] or ()) if re.search(r"<title|og:site_name", html[:60000], re.I) else ""
    t = (title + " " + html[:20000]).lower()
    return all(w in t for w in words[:2])


def shopify(domain):
    s, final, body = get(f"https://{domain}/cart.js", 10)
    return s == 200 and body.lstrip().startswith("{") and '"items"' in body[:2000] and domain.split(".")[0][:5] in final


def emails(domain):
    found = []
    for path in ["/", "/pages/contact", "/pages/contact-us", "/policies/contact-information", "/policies/privacy-policy", "/pages/faq"]:
        _, _, h = get(f"https://{domain}{path}", 10)
        for e in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", h):
            e = e.lower().strip(".")
            if e.endswith((".png", ".jpg", ".webp", ".svg")) or "sentry" in e or "example" in e or "shopify" in e:
                continue
            if e.split("@")[0] not in GENERIC:
                continue
            if e.split("@")[1].endswith(domain.split(".", 1)[0] + ".com") or e.split("@")[1] == domain:
                found.append((e, f"https://{domain}{path}"))
        if found:
            break
    found.sort(key=lambda x: next((i for i, p in enumerate(PREFER) if x[0].split("@")[0] == p), 99))
    return found[0] if found else None


def resolve(d):
    words = [w for w in SUFFIX.sub(" ", d["name"].replace("-", " ")).split() if w]
    if NOT_STORE.search(d["name"].replace("-", " ")):
        return None
    for dom in domain_guesses(d["name"]):
        if not shopify(dom):
            continue
        _, _, home = get(f"https://{dom}/", 12)
        if not brand_ok(words, home):
            continue
        em = emails(dom)
        if em:
            return {**d, "domain": dom, "email": em}
    return None


def known() -> tuple[set[str], set[str]]:
    emails_, doms = set(), set()
    for l in open(Q / "sent-ledger.tsv"):
        f = l.rstrip("\n").split("\t")
        if len(f) > 1 and "@" in f[1]:
            emails_.add(f[1].lower()); doms.add(f[1].split("@")[-1].lower())
    for p in HOME.glob("T-11165-ada-shopify-docket-leads-*/evidence/report.tsv"):
        for r in csv.DictReader(open(p), delimiter="\t"):
            u = re.sub(r"^https?://(www\.)?", "", (r.get("Store URL") or "")).split("/")[0].lower()
            if u:
                doms.add(u)
    return emails_, doms


def run(max_n=40, dry=False, today=None):
    ledger_emails, seen_doms = known()
    ds = dockets()
    todo = [d for d in ds.values() if not NOT_STORE.search(d["name"].replace("-", " "))]
    hits = []
    with cf.ThreadPoolExecutor(8) as ex:
        for r in ex.map(resolve, todo):
            if r and r["domain"] not in seen_doms and r["email"][0] not in ledger_emails and r["email"][0].split("@")[1] not in seen_doms:
                hits.append(r); seen_doms.add(r["domain"])
            if len(hits) >= max_n:
                break
    if not dry and hits:
        # t1392u: one central ledger. Drop domains another agent holds or researched in the last 7 days.
        try:
            import source_coverage as sc
            res = sc.reserve_many(Q, "company", [h["domain"] for h in hits], "lead_scout:docket")
            skip = set(res.get("skipped") or {})
            hits = [h for h in hits if h["domain"] not in skip]
            for h in hits:
                sc.record_findings(Q, "company", h["domain"], "lead_scout:docket",
                                   f"docket defendant store; public contact {h['email'][0]}",
                                   sources=[h["docket"], h["email"][1]], outcome="qualified",
                                   data={"source": "suitcast-dockets", "sector": "ecommerce"})
        except Exception:  # noqa: BLE001
            pass
    if dry or not hits:
        return hits, ds
    t = datetime.now().strftime("%m%d-%H%M")
    folder = HOME / f"T-11165-ada-shopify-docket-leads-{today or t}-scout"
    (folder / "evidence").mkdir(parents=True, exist_ok=True)
    cols = ["Result", "Source URL", "Caption or legal name", "Filed date", "Case number", "Docket URL", "Court evidence URL", "Court verification",
            "Store URL", "Shopify source URL", "Shopify evidence", "Contact type", "Public contact", "Contact source URL", "Dedupe result"]
    with open(folder / "evidence" / "report.tsv", "w", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n"); w.writerow(cols)
        for h in hits:
            w.writerow(["Qualified", h["source"], h["caption"].split(" V ", 1)[-1], "", "", h["docket"], h["docket"], "CourtListener docket via suitcast index",
                        f"https://{h['domain']}/", f"https://{h['domain']}/cart.js", "HTTP 200 JSON with items from cart.js", "Email", h["email"][0], h["email"][1], "not in sent ledger"])
    return hits, ds


def scan_new_leads(domains):
    scratch = Q / "state" / "axe-scratch"
    ev = HOME / "T-10155-ada-shopify-docket-remediation-test" / "evidence"
    import os
    env = dict(os.environ, TASK_SCAN_TEMP=str(scratch))
    for i in range(0, len(domains), 6):
        subprocess.run(["node", str(ev / "axe_scan.mjs"), *[f"https://{d}" for d in domains[i:i + 6]]], cwd=str(ev), env=env, timeout=900, capture_output=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--max", type=int, default=40); ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--scan", action="store_true")
    a = ap.parse_args()
    hits, ds = run(a.max, a.dry_run)
    print(f"dockets={len(ds)} new_shopify_leads={len(hits)}")
    for h in hits:
        print(h["domain"], h["email"][0])
    if a.scan and hits and not a.dry_run:
        scan_new_leads([h["domain"] for h in hits])
    more = []
    if len(hits) < a.max:   # Nov 23: the docket source is exhausted; fall through to the public store-list source
        try:
            import lead_scout_lists
            more, n = lead_scout_lists.run(a.max - len(hits), a.dry_run)
            print(f"store_lists candidate_domains={n} new_shopify_leads={len(more)}")
            if a.scan and more and not a.dry_run:
                scan_new_leads([h["domain"] for h in more])
        except Exception as e:  # noqa: BLE001
            print("store_lists error", type(e).__name__, e)
            more = []
        if len(hits) + len(more) < a.max:   # t1166u Nov 23 evening: both sources exhausted; walk the Tranco top-sites list
            try:
                import lead_scout_tranco
                more2, st = lead_scout_tranco.run(a.max - len(hits) - len(more), a.dry_run)
                print("tranco", st)
                if a.scan and more2 and not a.dry_run:
                    scan_new_leads([h["domain"] for h in more2])
            except Exception as e:  # noqa: BLE001
                print("tranco error", type(e).__name__, e)
