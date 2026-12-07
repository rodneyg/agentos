#!/usr/bin/env python3
"""Per-channel acquisition funnel and channel scorecard. Zero AI calls (Rodney t1499u, Nov 26 2026).

Closes the distribution loop: every link an agent posts carries a ref code, the products count
visits -> store clicks -> installs -> activations -> 7-day repeats by ref (aggregate only), and this
tool turns those counts into a scorecard the agents read before choosing a channel.

  channel_funnel.py link PRODUCT CHANNEL SLUG [--date MMDD]   print a tagged link
  channel_funnel.py report [--dry-run] [--json]                write the scorecard, print the text section
  channel_funnel.py text                                       print the text section from the last scorecard

Ref format: <channel>-<mmdd>-<slug>, lowercase a-z 0-9 and dashes, max 48 chars, e.g. x-1127-macmini.
Links: https://<product site>/?utm_source=<channel>&ref=<ref>. Refs starting with "test-" are internal
test runs and are excluded from every real count.

Rule (same as the operating loop): a ref posted >= 48 h ago with signal (a store click, linked
install or activation) -> EXPAND; >= 72 h with no signal -> REPLACE; otherwise WAIT. Channels roll up
their refs. Numbers come only from sources named in the output; anything unreadable is "unknown".
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

Q = Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")
TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
ET = dt.timezone(dt.timedelta(hours=-5))
REF_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,47}$")
REF_IN_TEXT = re.compile(r"[?&]ref=([a-z0-9][a-z0-9-]{1,47})")
CHANNELS = ("x", "reddit", "hn", "instagram", "newsletter", "podcast", "directory", "awesome-list",
            "community", "partner", "producthunt", "email")
SITES = {
    "vouch": "https://vouch.exampleowner.com/",
    "screenhawk": "https://screenhawk.exampleowner.com/",
}
# ScreenHawk categories use underscores for a few names; map our channel to its fixed category.
SITE_CHANNEL = {"screenhawk": {"awesome-list": "awesome_chrome"}}
EXPAND_H, REPLACE_H = 48, 72
SCORECARD_JSON = Q / "dispatch" / "channel-scorecard.json"
SCORECARD_MD = Q / "docs" / "channel-scorecard.md"
SH_SNAPSHOT = Q / "funnels" / "inputs" / "screenhawk_channels.json"


def now() -> dt.datetime:
    return dt.datetime.now(tz=ET)


def make_ref(channel: str, slug: str, mmdd: str | None = None) -> str:
    if channel not in CHANNELS:
        raise ValueError(f"unknown channel {channel!r}; use one of {', '.join(CHANNELS)}")
    slug = re.sub(r"[^a-z0-9]+", "-", slug.lower()).strip("-")
    ref = f"{channel}-{mmdd or now().strftime('%m%d')}-{slug}"[:48].rstrip("-")
    if not REF_RE.match(ref):
        raise ValueError(f"bad ref {ref!r}")
    return ref


def make_link(product: str, channel: str, slug: str, mmdd: str | None = None) -> str:
    if product not in SITES:
        raise ValueError(f"unknown product {product!r}; known: {', '.join(SITES)}")
    ref = make_ref(channel, slug, mmdd)
    source = SITE_CHANNEL.get(product, {}).get(channel, channel)
    return f"{SITES[product]}?utm_source={source}&ref={ref}"


def channel_of(ref: str) -> str:
    for ch in sorted(CHANNELS, key=len, reverse=True):
        if ref.startswith(ch + "-"):
            return ch
    return ref.split("-", 1)[0]


def ref_date(ref: str, today: dt.datetime) -> dt.datetime | None:
    m = re.match(r"^[a-z-]+?-(\d{2})(\d{2})-", ref)
    if not m:
        return None
    try:
        d = dt.datetime(today.year, int(m.group(1)), int(m.group(2)), 12, tzinfo=ET)
    except ValueError:
        return None
    return d.replace(year=today.year - 1) if d > today + dt.timedelta(days=1) else d


def posted_refs(queue: Path) -> dict[str, dict]:
    """First live post time and URL per ref, from the Distribution Log (ref=... anywhere in the row)."""
    out: dict[str, dict] = {}
    p = queue / "distribution-log.tsv"
    try:
        rows = list(csv.DictReader(p.open(encoding="utf-8", errors="ignore"), delimiter="\t"))
    except OSError:
        return out
    for r in rows:
        if (r.get("status") or "").strip().lower() != "live":
            continue
        blob = " ".join(str(v) for v in r.values() if v)
        refs = set(REF_IN_TEXT.findall(blob)) | set(re.findall(r"\bref=([a-z0-9][a-z0-9-]{1,47})", blob))
        refs |= {m.lower().replace("_", "-") for m in re.findall(r"[?&]src=([A-Za-z0-9_-]{2,48})", blob)}
        for ref in refs:
            when = None
            try:
                when = dt.datetime.strptime((r.get("date_et") or "")[:16], "%Y-%m-%d %H:%M").replace(tzinfo=ET)
            except ValueError:
                pass
            cur = out.get(ref)
            if cur is None or (when and (cur["posted"] is None or when < cur["posted"])):
                out[ref] = {"posted": when, "live_url": r.get("live_url") or "", "product": (r.get("product") or "").lower(),
                            "channel": (r.get("channel") or "").strip().lower().replace(" ", "-")}
    return out


def vouch_rows(stats: dict | None) -> list[dict]:
    rows = []
    for item in (stats or {}).get("refFunnel") or []:
        ref = item.get("ref")
        if not ref or ref.startswith("test-"):
            continue
        counts = item.get("allTime") if isinstance(item.get("allTime"), dict) else item
        rows.append({"product": "vouch", "ref": ref, **{k: counts.get(k) for k in (
            "visitors", "storeClickers", "demoSuccesses", "linkedInstalls", "activations", "repeat7d")}})
    return rows


def screenhawk_rows(queue: Path, today: dt.datetime) -> tuple[list[dict], str]:
    try:
        snap = json.loads(SH_SNAPSHOT.read_text())
    except (OSError, ValueError):
        return [], "ScreenHawk: no channel snapshot (Web Analytics is off on the screenhawk Vercel project)"
    rows = []
    for ch, c in (snap.get("by_source") or {}).items():
        rows.append({"product": "screenhawk", "ref": f"{ch}-*", "visitors": c.get("landing_view"),
                     "storeClickers": c.get("cws_install_click"), "linkedInstalls": c.get("installs"),
                     "activations": None, "repeat7d": c.get("weekly_users")})
    return rows, f"ScreenHawk snapshot {SH_SNAPSHOT.name} as of {snap.get('as_of')}"


def verdict(row: dict, posted: dt.datetime | None, today: dt.datetime) -> str:
    if posted is None:
        return "WAIT (no post time)"
    age = (today - posted).total_seconds() / 3600
    if all(row.get(k) is None for k in ("visitors", "storeClickers", "linkedInstalls", "activations")):
        return "WAIT (no data)"  # unreadable source never triggers REPLACE
    signal = any((row.get(k) or 0) > 0 for k in ("storeClickers", "linkedInstalls", "activations"))
    if age >= EXPAND_H and signal:
        return "EXPAND"
    if age >= REPLACE_H and not signal:
        return "REPLACE"
    return f"WAIT ({int(age)}h)"


def build(queue: Path, today: dt.datetime | None = None, vouch=None) -> dict:
    today = today or now()
    if vouch is None:
        import funnels
        vouch = funnels.vouch_stats(queue)
    vstats, vproblem = vouch
    posts = posted_refs(queue)
    rows = vouch_rows(vstats)
    sh, sh_note = screenhawk_rows(queue, today)
    rows += sh
    seen = {r["ref"] for r in rows}
    for ref, p in posts.items():  # posted refs with no traffic yet still need a verdict
        if ref not in seen and not ref.startswith("test-"):
            prod = "screenhawk" if "screenhawk" in p["product"] else "vouch"
            rows.append({"product": prod, "ref": ref, "visitors": 0 if prod == "vouch" and vstats else None,
                         "storeClickers": 0 if prod == "vouch" and vstats else None,
                         "linkedInstalls": None, "activations": None, "repeat7d": None})
    for r in rows:
        p = posts.get(r["ref"])
        posted = (p or {}).get("posted") or ref_date(r["ref"], today)
        ch = channel_of(r["ref"])
        r["channel"] = ch if ch in CHANNELS else ((p or {}).get("channel") or ch)
        r["posted"] = posted.isoformat() if posted else None
        r["live_url"] = (p or {}).get("live_url", "")
        r["verdict"] = verdict(r, posted, today) if r["ref"].endswith("*") is False else "WAIT (aggregate)"
    channels: dict[str, dict] = {}
    for r in rows:
        c = channels.setdefault(r["channel"], {"refs": 0, "visitors": 0, "storeClickers": 0, "linkedInstalls": 0,
                                                "activations": 0, "repeat7d": 0, "verdicts": []})
        c["refs"] += 1
        for k in ("visitors", "storeClickers", "linkedInstalls", "activations", "repeat7d"):
            c[k] += r.get(k) or 0
        c["verdicts"].append(r["verdict"].split(" ")[0])
    for c in channels.values():
        v = c.pop("verdicts")
        c["verdict"] = "EXPAND" if "EXPAND" in v else ("REPLACE" if v and all(x == "REPLACE" for x in v) else "WAIT")
    totals = None
    if vstats:
        ev = vstats.get("events") or {}
        g = lambda k: (ev.get(k) or {}).get("last7Days")
        totals = {"vouch_7d": {"landing_visits": g("site_visit_landing"), "store_clicks": g("install_click"),
                               "installs": g("extension_installed"), "first_signatures": g("extension_first_signature"),
                               "active_day_pings": g("extension_active_daily")}}
    return {"as_of": today.isoformat(), "rule": f"EXPAND at >= {EXPAND_H}h with signal; REPLACE at >= {REPLACE_H}h without",
            "sources": {"vouch": "https://vouch.exampleowner.com/api/admin/stats refFunnel" if vstats else f"unknown: {vproblem}",
                        "screenhawk": sh_note, "posts": "distribution-log.tsv rows with ref= in any column"},
            "vouch_ref_funnel_available": bool(vstats and "refFunnel" in vstats),
            "refs": rows, "channels": channels, "totals": totals}


def fmt(n) -> str:
    return "unknown" if n is None else str(n)


def text(card: dict) -> str:
    lines = ["Channel funnel (visits > store clicks > installs > activations > 7-day repeats, real counts only)"]
    if not card.get("vouch_ref_funnel_available"):
        lines.append("- Vouch per-ref counts: not live yet (" + card["sources"]["vouch"] + ")")
    t = (card.get("totals") or {}).get("vouch_7d")
    if t:
        lines.append(f"- Vouch 7d all channels: {fmt(t['landing_visits'])} visits, {fmt(t['store_clicks'])} store clicks, "
                     f"{fmt(t['installs'])} installs, {fmt(t['first_signatures'])} first signatures"
                     " (visits and installs still include our own test traffic until vouch PR #196 ships)")
    real = [r for r in card["refs"] if not r["ref"].endswith("*")]
    if not real:
        lines.append("- No ref-tagged links posted yet.")
    for r in sorted(real, key=lambda r: (r["product"], r["ref"]))[:12]:
        lines.append(f"- {r['product']} {r['ref']}: {fmt(r.get('visitors'))} > {fmt(r.get('storeClickers'))} > "
                     f"{fmt(r.get('linkedInstalls'))} > {fmt(r.get('activations'))} > {fmt(r.get('repeat7d'))}  {r['verdict']}")
    lines.append("- " + card["sources"]["screenhawk"])
    return "\n".join(lines)


def markdown(card: dict) -> str:
    out = ["# Channel scorecard (generated, do not edit)", "",
           f"As of {card['as_of']}. Rule: {card['rule']}. Generated by tools/channel_funnel.py report.",
           "Read this before choosing a distribution channel: prefer EXPAND channels, stop REPLACE channels,",
           "and tag every posted link with `python3 tools/channel_funnel.py link PRODUCT CHANNEL SLUG`.", "",
           "| Channel | Refs | Visits | Store clicks | Installs | Activations | 7d repeats | Verdict |",
           "|---|---|---|---|---|---|---|---|"]
    for ch, c in sorted(card["channels"].items()):
        out.append(f"| {ch} | {c['refs']} | {c['visitors']} | {c['storeClickers']} | {c['linkedInstalls']} | "
                   f"{c['activations']} | {c['repeat7d']} | {c['verdict']} |")
    if not card["channels"]:
        out.append("| (none yet) | 0 | | | | | | |")
    out += ["", "Sources: " + "; ".join(f"{k}: {v}" for k, v in card["sources"].items()), ""]
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    lk = sub.add_parser("link"); lk.add_argument("product"); lk.add_argument("channel"); lk.add_argument("slug")
    lk.add_argument("--date")
    rp = sub.add_parser("report"); rp.add_argument("--dry-run", action="store_true"); rp.add_argument("--json", action="store_true")
    sub.add_parser("text")
    a = ap.parse_args(argv)
    if a.cmd == "link":
        print(make_link(a.product, a.channel, a.slug, a.date)); return 0
    if a.cmd == "text":
        try:
            print(text(json.loads(SCORECARD_JSON.read_text())))
        except (OSError, ValueError):
            print("Channel funnel: no scorecard yet")
        return 0
    card = build(Q)
    if not a.dry_run:
        SCORECARD_JSON.parent.mkdir(parents=True, exist_ok=True)
        SCORECARD_JSON.write_text(json.dumps(card, indent=1, default=str))
        SCORECARD_MD.parent.mkdir(parents=True, exist_ok=True)
        SCORECARD_MD.write_text(markdown(card))
    print(json.dumps(card, indent=1, default=str) if a.json else text(card))
    return 0


if __name__ == "__main__":
    sys.exit(main())
