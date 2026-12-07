#!/usr/bin/env python3
"""Second consulting-lead source (Rodney Nov 23 7:34 AM ET: fill the 80 cap with qualified leads).

lead_scout.py is exhausted (791 dockets, 0 new). This reads public Shopify store lists and directories (no login, no browser),
keeps domains that are real Shopify storefronts (cart.js) with a first-party published generic email, drops anything already
contacted (sent ledger, bounced, domain seen), and writes T-11165-style report rows that outreach_stager.docket_candidates
already reads. A store only becomes a send candidate after its axe scan has real findings, exactly as before.

  python3 tools/lead_scout_lists.py [--max 60] [--scan] [--dry-run]
"""
from __future__ import annotations
import argparse, csv, re, sys, concurrent.futures as cf
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import lead_scout as ls

HOME, Q = ls.HOME, ls.Q
SEEDS = [
    "https://www.shopify.com/examples", "https://www.shopify.com/plus/customers", "https://www.shopify.com/blog/shopify-stores",
    "https://www.shopify.com/blog/shopify-store-examples", "https://webinopoly.com/blogs/news/best-shopify-stores",
    "https://storeleads.app/reports/shopify/US/top-stores",
]
SKIP_DOM = re.compile(r"(shopify|google|facebook|instagram|twitter|youtube|linkedin|pinterest|tiktok|apple|amazon|cloudflare|gstatic|wp\.com|wordpress|"
                      r"github|medium|reddit|trustpilot|stripe|paypal|klaviyo|yotpo|stamped|judge\.me|storeleads|webinopoly|oberlo|bigcommerce|"
                      r"squarespace|wix|godaddy|mailchimp|hubspot|zendesk|gorgias|typekit|jsdelivr|unpkg|w3\.org|schema\.org|quora|bing|yahoo)")


def seed_pages():
    pages = list(SEEDS)
    _, _, idx = ls.get("https://storeleads.app/reports/shopify/US/top-stores", 20)
    pages += ["https://storeleads.app" + p.replace("&amp;", "&") for p in dict.fromkeys(re.findall(r'href="(/reports/shopify/category/[^"]+)"', idx))]
    return pages


def domains_from(html: str) -> set[str]:
    out = set()
    for m in re.finditer(r'https?://(?:www\.)?([a-z0-9][a-z0-9-]{2,40}\.(?:com|co|shop|store|us|net))(?=[/"\'?#\s<])', html, re.I):
        d = m.group(1).lower()
        if not SKIP_DOM.search(d):
            out.add(d)
    return out


def collect() -> set[str]:
    doms = set()
    with cf.ThreadPoolExecutor(8) as ex:
        for _, _, h in ex.map(lambda u: ls.get(u, 25), seed_pages()):
            doms |= domains_from(h)
    return doms


def resolve(dom: str):
    if not ls.shopify(dom):
        return None
    em = ls.emails(dom)
    return {"domain": dom, "email": em, "name": dom.split(".")[0]} if em else None


def run(max_n=60, dry=False):
    ledger_emails, seen = ls.known()
    cand = sorted(d for d in collect() if d not in seen and not ls.NOT_STORE.search(d.split(".")[0]))
    hits = []
    with cf.ThreadPoolExecutor(8) as ex:
        for r in ex.map(resolve, cand):
            if r and r["email"][0] not in ledger_emails and r["email"][0].split("@")[1] not in seen:
                hits.append(r); seen.add(r["domain"])
            if len(hits) >= max_n:
                break
    if dry or not hits:
        return hits, len(cand)
    t = datetime.now().strftime("%m%d-%H%M")
    folder = HOME / f"T-11165-ada-shopify-docket-leads-{t}-lists"
    (folder / "evidence").mkdir(parents=True, exist_ok=True)
    cols = ["Result", "Source URL", "Caption or legal name", "Filed date", "Case number", "Docket URL", "Court evidence URL", "Court verification",
            "Store URL", "Shopify source URL", "Shopify evidence", "Contact type", "Public contact", "Contact source URL", "Dedupe result"]
    with open(folder / "evidence" / "report.tsv", "w", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n"); w.writerow(cols)
        for h in hits:
            w.writerow(["Qualified", "public Shopify store list", h["name"].title(), "", "", "", "", "n/a (store list lead, no docket)",
                        f"https://{h['domain']}/", f"https://{h['domain']}/cart.js", "HTTP 200 JSON with items from cart.js", "Email",
                        h["email"][0], h["email"][1], "not in sent ledger"])
    return hits, len(cand)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--max", type=int, default=60); ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--scan", action="store_true")
    a = ap.parse_args()
    hits, n = run(a.max, a.dry_run)
    print(f"candidate_domains={n} new_shopify_leads={len(hits)}")
    for h in hits:
        print(h["domain"], h["email"][0])
    if a.scan and hits and not a.dry_run:
        ls.scan_new_leads([h["domain"] for h in hits])
