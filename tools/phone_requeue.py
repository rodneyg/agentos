#!/usr/bin/env python3
"""Re-queue roles that were skipped ONLY because the form required a phone number (jobbet, Dec 4 2026).

Rodney approved phone fill at 8:09 PM ET Dec 4 2026 (own words: "Yes, applications can fill my phone
number."). Address requirements still block. Every candidate is re-checked against the current guards
before it re-enters the existing pipeline: hold list and exclusions, title and US-remote rules, the
posting-age cap, the $170K floor (listed top), the 2-per-company cap and already-applied.

Output: a discovery-format folder ~/T-<id>-source-roles-phone-requeue-<mmdd-hhmm>/ (evidence/roles.tsv +
RESULT.md) that apply_stager.eligible() reads like any ats-probe folder; it re-runs its own guards and
routes Ashby to Dots, Lever/Workday to Instinct, the rest to headless. No model, no browser, no send.

    python3 tools/phone_requeue.py [--dry-run] [--since 2026-11-25]
"""
from __future__ import annotations

import argparse
import shutil
import csv
import datetime as dt
import glob
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

PHONE_SKIP = re.compile(r"(?i)(pii-gated:?\s*(form requires )?phone|phone (number )?(is )?required|requires? (a )?phone|"
                        r"form requires phone|personal address/phone:\s*phone\b|phone or address required:\s*[^;]*phone|"
                        r"SKIP-ADDRESS-OR-PHONE|lever form requires phone)")
OTHER = [
    ("address required", re.compile(r"(?i)(street|home|mailing|postal|physical)\s*address|address\s*line|address1|"
                                    r"city and region|\baddress\b(?!/phone)")),
    ("not US remote", re.compile(r"(?i)hybrid|on-?site|non-us|not us remote|brazil|canada|europe|india|uk\b|emea|latam")),
    ("degree required", re.compile(r"(?i)degree")),
    ("pay under floor", re.compile(r"(?i)below (the )?(standing )?\$?170|tops out|salary ceiling|under \$?170")),
    ("company cap", re.compile(r"(?i)company cap|two-applications-per-company|cap \d")),
    ("already applied", re.compile(r"(?i)already (applied|recorded|in jobs sheet)")),
    ("closed or unavailable", re.compile(r"(?i)no longer (live|available)|closed|not found|404|unavailable")),
    ("intro video or consent", re.compile(r"(?i)intro video|video|consent")),
    ("other unfit", re.compile(r"(?i)unverified|passport|clearance|reference|qualification|captcha|security challenge")),
]
REASON_COLS = ("reason", "exclude_reason", "status", "verdict", "new_status", "skip_reason", "questions")


def _rows(path: Path):
    try:
        with path.open(encoding="utf-8", errors="replace", newline="") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                yield r
    except (OSError, csv.Error):
        return


def _pick(r, *names):
    for n in names:
        v = r.get(n)
        if v:
            return str(v).strip()
    return ""


def classify(reason: str) -> str:
    """'' when the only blocker is a phone requirement, else the first other blocker."""
    if not PHONE_SKIP.search(reason or ""):
        return "not a phone skip"
    rest = PHONE_SKIP.sub(" ", reason)
    rest = re.sub(r"(?i)(phone|address/phone|apply_guard blocked:|pii-gated:?|skipped:?|skip:?|unfit|excluded)", " ", rest)
    for name, rx in OTHER:
        if rx.search(rest):
            return name
    return ""


def collect(queue: Path, home: Path, since: dt.date) -> list[dict]:
    out = []
    cutoff = dt.datetime.combine(since, dt.time()).timestamp()
    files = []
    for d in glob.glob(str(home / "T-*")):
        try:
            if not os.path.isdir(d) or os.path.getmtime(d) < cutoff:
                continue
        except OSError:
            continue
        files += [Path(p) for p in glob.glob(d + "/apply.tsv") + glob.glob(d + "/evidence/*.tsv")]
    files += [queue / "handoffs" / n for n in ("prefilter-drops.tsv", "ashby-captcha.tsv", "instinct-apply-backlog.tsv")]
    for f in files:
        for r in _rows(f):
            url = _pick(r, "url", "posting_url", "apply_url", "job_url")
            if not url.startswith("http"):
                continue
            reason = " ".join(str(r.get(c) or "") for c in REASON_COLS)
            if not PHONE_SKIP.search(reason):
                continue
            when = _pick(r, "dropped_at", "queued_at", "noted_at", "sent_at", "posted")
            out.append({"company": _pick(r, "company", "employer"), "title": _pick(r, "title", "role", "job_title"),
                        "location": _pick(r, "location", "remote", "country"), "url": url,
                        "posted": _pick(r, "posted", "first_published", "date_posted"),
                        "pay": _pick(r, "stated_pay", "pay_range", "compensation", "pay"),
                        "reason": reason.strip()[:240], "origin": str(f), "when": when})
    # Form-policy cache: phone-only blocks (URL only; company/title come from discovery roles).
    cache = queue / "state" / "form-policy-cache.json"
    try:
        data = json.loads(cache.read_text())
    except (OSError, ValueError):
        data = {}
    for url, v in data.items():
        why = (v or {}).get("reason") if isinstance(v, dict) else ""
        if why and "address/phone" in why:
            out.append({"company": "", "title": "", "location": "", "url": url, "posted": "", "pay": "",
                        "reason": why, "origin": str(cache), "when": ""})
    return out


def run(queue: Path, home: Path, since: dt.date, dry_run: bool = False, alloc_fn=None, now=None) -> dict:
    import apply_guard as ag
    import apply_prefilter as pf
    import apply_stager as st
    import job_rules
    now = now or dt.datetime.now(ag.ET)
    today = now.date()
    if not job_rules.phone_fill_allowed():
        return {"action": "skip", "reason": "phone fill not allowed by config/policy_rules.json"}
    raw = collect(queue, home, since)
    # Fill company/title for URL-only rows from the discovery roles the stager already knows.
    known = {}
    try:
        for r in st.roles_from_dirs(st.discovery_dirs(home, cache_path=queue / st.DISCOVERY_CACHE_REL),
                                    cache_path=queue / st.DISCOVERY_CACHE_REL):
            known.setdefault(r["url"].rstrip("/"), r)
    except Exception:  # noqa: BLE001
        pass
    by_url = {}
    dropped = Counter()
    for r in raw:
        key = r["url"].split("/application")[0].rstrip("/")
        if not r["company"] and key in known:
            k = known[key]
            r.update(company=k["company"], title=k["title"], location=k.get("location") or "")
        prev = by_url.get(key)
        if prev is None or (not prev["company"] and r["company"]):
            by_url[key] = r
        else:
            prev["reason"] += " | " + r["reason"]
    try:
        cap_state = ag.load_usage(path=ag.jobs_export(), queue=queue, home=home)
    except Exception:  # noqa: BLE001
        cap_state = {"usage": {}, "tokens": set(), "path": ""}
    try:
        exclusions = ag.active_exclusions(ag.EXCLUSIONS, today)
    except Exception:  # noqa: BLE001
        exclusions = {}
    floor = job_rules.rules().get("salary_floor_usd", 170000)
    good = []
    for key, r in by_url.items():
        why = classify(r["reason"])
        comp, title = r["company"], r["title"]
        if not why and not (comp and title):
            why = "no company/title on record"
        if not why and (any(x in (comp + " " + title).lower() for x in st.EXCLUDED)
                        or any(k in exclusions for k in ag.company_keys(pf.employer_name(comp)))
                        or pf.held_reason(comp, {"queue": queue})):
            why = "hold list or exclusion"
        if not why and (not st.TITLE_OK.search(title) or st.TITLE_BAD.search(title)):
            why = "title outside campaign"
        if not why and ((r["location"] and st.NONUS.search(r["location"])) or st.NONUS_MARK.search(title + " " + r["location"])
                        or st.workplace_skip_reason(r["location"], title)):
            why = "not US remote"
        if not why and r["posted"] and st.posting_age_skip_reason({"posted": r["posted"]}, today):
            why = "posting older than cap"
        if not why and r["pay"]:
            top = pf.listed_pay_top(r["pay"])
            if top and top < floor:
                why = "pay under floor"
        if not why and ag.cap_reason(comp, r["url"], cap_state):
            why = "company cap (2)"
        if why:
            dropped[why] += 1
            continue
        ag.note_batch_item(cap_state, comp, r["url"], title)
        good.append(r)
    out = {"candidates": len(by_url), "requeued": len(good), "dropped": dict(dropped.most_common()),
           "folder": "", "dry_run": dry_run}
    if good and not dry_run:
        if alloc_fn is None:
            from task_ids import allocate_task_ids as alloc_fn  # noqa: N813
        n = alloc_fn(1)[0]
        d = home / f"T-{n}-source-roles-phone-requeue-{now.strftime('%m%d-%H%M')}"
        (d / "evidence").mkdir(parents=True, exist_ok=True)
        with (d / "evidence" / "roles.tsv").open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh, delimiter="\t", lineterminator="\n")
            w.writerow(["company", "title", "location", "url", "source", "posted"])
            for r in good:
                w.writerow([r["company"], r["title"], r["location"] or "United States Remote", r["url"],
                            "phone-requeue " + Path(r["origin"]).parent.name[:60], r["posted"]])
        (d / "RESULT.md").write_text(
            f"STATUS: SUCCESS\n\nPhone re-queue {now.strftime('%Y-%m-%d %H:%M')} ET (Rodney approved phone fill Dec 4 "
            f"8:09 PM ET): {len(by_url)} roles had been skipped for a required phone; {len(good)} pass the hold list, "
            f"title, US-remote, posting-age, $170K and 2-per-company checks and are in evidence/roles.tsv. Dropped: "
            f"{json.dumps(dict(dropped))}. apply_stager re-runs its guards. Script-only, no apply.\n", encoding="utf-8")
        out["folder"] = d.name
        rel = release_blocks(queue, good, now)
        reopened = rel.pop("reopened_rows", [])
        if reopened:
            (d / "evidence" / "reopened-backlog-rows.json").write_text(json.dumps(reopened, indent=1), encoding="utf-8")
        out.update(rel)
    return out


def _backup(path: Path, tag: str = ".bak-20261204-jobbet") -> None:
    b = path.with_name(path.name + tag)
    if path.exists() and not b.exists():
        shutil.copy2(path, b)


def release_blocks(queue: Path, good: list, now) -> dict:
    """Clear stale phone-only blocks for the re-queued URLs so the lanes see them again.
    Backs up each file once. Only rows whose recorded reason is a phone-only skip are touched."""
    keys = {r["url"].split("/application")[0].rstrip("/") for r in good}
    def k(u):
        return (u or "").split("/application")[0].rstrip("/")
    res = {"cache_cleared": 0, "backlog_reopened": {}}
    cache = queue / "state" / "form-policy-cache.json"
    try:
        data = json.loads(cache.read_text())
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict):
        drop = [u for u, v in data.items() if k(u) in keys and isinstance(v, dict)
                and "address/phone" in str(v.get("reason") or "") and classify(str(v.get("reason"))) == ""]
        if drop:
            _backup(cache)
            for u in drop:
                data.pop(u, None)
            cache.write_text(json.dumps(data, indent=1), encoding="utf-8")
        res["cache_cleared"] = len(drop)
    stamp = now.strftime("%Y-%m-%d %H:%M")
    for name in ("ashby-captcha.tsv", "instinct-apply-backlog.tsv"):
        path = queue / "handoffs" / name
        if not path.exists():
            continue
        with path.open(newline="", encoding="utf-8") as fh:
            rd = csv.DictReader(fh, delimiter="\t")
            fields = rd.fieldnames or []
            rows = list(rd)
        n = 0
        for r in rows:
            st_ = str(r.get("status") or "")
            if k(r.get("url")) in keys and st_.lower().startswith(("skip", "held", "blocked")) \
                    and classify(st_ + " " + str(r.get("reason") or "")) == "":
                # Exact values the stager reads as open: ashby "pending", instinct "" (apply_stager line ~696).
                r["status"] = "pending" if name == "ashby-captcha.tsv" else ""
                if "reason" in r:
                    r["reason"] = (str(r.get("reason") or "") + f" | phone re-queue {stamp} ET, was: {st_[:100]}").strip(" |")
                res.setdefault("reopened_rows", []).append({"file": name, "url": r.get("url"), "was": st_[:160]})
                n += 1
        if n:
            _backup(path)
            tmp = path.with_suffix(".tmp")
            with tmp.open("w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=fields, delimiter="\t", lineterminator="\n", extrasaction="ignore")
                w.writeheader()
                w.writerows(rows)
            tmp.replace(path)
        res["backlog_reopened"][name] = n
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", type=Path, default=Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue"))
    ap.add_argument("--home", type=Path, default=Path.home())
    ap.add_argument("--since", default="2026-11-25")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    res = run(a.queue, a.home, dt.date.fromisoformat(a.since), dry_run=a.dry_run)
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
