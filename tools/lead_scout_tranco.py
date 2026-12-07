#!/usr/bin/env python3
"""Third outreach-lead source (t1166u, Nov 23 2026 evening): the docket source (791 dockets, 0 new) and the public
store-list source (0 new at 19:05) were exhausted, so only 14 leads waited for the 00:00 cap reset (cap 150).

This walks the public Tranco top-sites list (tranco-list.eu, research ranking of ~1M popular domains) from a saved
rank cursor, so no run repeats an earlier range. It keeps .com domains that are live Shopify storefronts selling in
USD (cart.js), with a first-party published generic email, not already contacted (sent ledger, bounced, domain
seen). Rows use the T-11165 report format that outreach_stager.docket_candidates reads, and a store only becomes a
send candidate after its axe scan has real findings, the same bar as the other two sources. No login, no browser,
no Codex, no sends.

  python3 tools/lead_scout_tranco.py [--max 150] [--scan] [--dry-run]
"""
from __future__ import annotations
import argparse, csv, io, json, re, sys, time, zipfile, urllib.request, concurrent.futures as cf
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import lead_scout as ls

HOME, Q = ls.HOME, ls.Q
TRANCO_URL = "https://tranco-list.eu/top-1m.csv.zip"
LIST_REL = "state/tranco-top-1m.csv"
CURSOR_REL = "state/lead-scout-tranco.json"
START_RANK = 300000       # Nov 23 sample: 5% of ranks 300k-700k are USD Shopify stores vs 0.3% near 20k
LIST_MAX_AGE = 7 * 86400
CHUNK = 1500
MAX_CHECK_PER_RUN = 24000
CHUNK_DEADLINE_SEC = 90


def load_list(q: Path, fetch=None) -> list[tuple[int, str]]:
    p = q / LIST_REL
    if not p.exists() or time.time() - p.stat().st_mtime > LIST_MAX_AGE:
        try:
            raw = (fetch or (lambda u: urllib.request.urlopen(urllib.request.Request(u, headers=ls.UA), timeout=60).read()))(TRANCO_URL)
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(z.read(z.namelist()[0]))
        except Exception:  # noqa: BLE001
            if not p.exists():
                return []
    out = []
    for row in csv.reader(open(p, encoding="utf-8", errors="ignore")):
        if len(row) == 2 and row[0].isdigit():
            out.append((int(row[0]), row[1].strip().lower()))
    return out


def usd_shopify(dom: str, get=None) -> bool:
    s, final, body = (get or ls.get)(f"https://{dom}/cart.js", 8)
    if not (s == 200 and body.lstrip().startswith("{") and '"items"' in body[:2000]):
        return False
    if dom.split(".")[0][:5] not in final:
        return False
    m = re.search(r'"currency"\s*:\s*"([A-Z]{3})"', body)
    return bool(m and m.group(1) == "USD")


def candidate_domains(ranked, start: int) -> list[tuple[int, str]]:
    return [(r, d) for r, d in ranked if r >= start and d.endswith(".com") and d.count(".") == 1
            and not ls.NOT_STORE.search(d.split(".")[0]) and not re.search(r"(shopify|myshopify)", d)]


def run(max_n=150, dry=False, q: Path | None = None, get=None, emails=None, fetch=None, workers=32, home: Path | None = None, known=None):
    q = Path(q or Q)
    home = Path(home or HOME)
    ranked = load_list(q, fetch)
    try:
        cur = json.loads((q / CURSOR_REL).read_text())
    except (OSError, ValueError):
        cur = {}
    start = int(cur.get("next_rank") or START_RANK)
    pool = candidate_domains(ranked, start)
    ledger_emails, seen = (known or ls.known)()
    hits, checked, last_rank, shopify_n = [], 0, start, 0
    emails = emails or ls.emails

    def one(item):
        r, d = item
        if d in seen or not usd_shopify(d, get):
            return r, d, None, False
        return r, d, emails(d), True
    i = 0
    while i < len(pool) and len(hits) < max_n and checked < MAX_CHECK_PER_RUN:
        chunk = pool[i:i + CHUNK]
        i += len(chunk)
        # A store that trickles bytes can hold a urllib read far past its timeout (19:45 run hung 13 min on one
        # socket), so each chunk gets a hard deadline and stragglers are abandoned, not joined.
        ex = cf.ThreadPoolExecutor(workers)
        futs = [ex.submit(one, it) for it in chunk]
        done, _late = cf.wait(futs, timeout=CHUNK_DEADLINE_SEC)
        ex.shutdown(wait=False)
        checked += len(chunk)
        last_rank = max(last_rank, chunk[-1][0] + 1)
        for f in done:
            try:
                r, d, em, is_shop = f.result()
            except Exception:  # noqa: BLE001
                continue
            shopify_n += is_shop
            if em and em[0] not in ledger_emails and em[0].split("@")[1] not in seen and d not in seen:
                hits.append({"domain": d, "email": em, "name": d.split(".")[0], "rank": r})
                seen.add(d)
        print(f"progress checked={checked} usd_shopify={shopify_n} leads={len(hits)} late={len(_late)}", file=sys.stderr, flush=True)
    stats = {"start_rank": start, "next_rank": last_rank, "checked": checked, "usd_shopify": shopify_n, "leads": len(hits)}
    if not dry:
        (q / CURSOR_REL).parent.mkdir(parents=True, exist_ok=True)
        (q / CURSOR_REL).write_text(json.dumps(dict(stats, at=datetime.now().isoformat(timespec="seconds"))) + "\n")
    if dry or not hits:
        return hits, stats
    t = datetime.now().strftime("%m%d-%H%M")
    folder = home / f"T-11165-ada-shopify-docket-leads-{t}-tranco"
    (folder / "evidence").mkdir(parents=True, exist_ok=True)
    cols = ["Result", "Source URL", "Caption or legal name", "Filed date", "Case number", "Docket URL", "Court evidence URL", "Court verification",
            "Store URL", "Shopify source URL", "Shopify evidence", "Contact type", "Public contact", "Contact source URL", "Dedupe result"]
    with open(folder / "evidence" / "report.tsv", "w", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n"); w.writerow(cols)
        for h in hits:
            w.writerow(["Qualified", f"Tranco top-sites list rank {h['rank']}", h["name"].title(), "", "", "", "", "n/a (top-sites lead, no docket)",
                        f"https://{h['domain']}/", f"https://{h['domain']}/cart.js", "HTTP 200 JSON with items, currency USD, from cart.js", "Email",
                        h["email"][0], h["email"][1], "not in sent ledger"])
    stats["folder"] = folder.name
    return hits, stats


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--max", type=int, default=150); ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--scan", action="store_true")
    a = ap.parse_args()
    hits, st = run(a.max, a.dry_run)
    print(json.dumps(st))
    for h in hits:
        print(h["domain"], h["email"][0])
    if a.scan and hits and not a.dry_run:
        ls.scan_new_leads([h["domain"] for h in hits])
