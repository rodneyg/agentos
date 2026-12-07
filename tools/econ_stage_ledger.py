#!/usr/bin/env python3
"""Economic stage ledger (t1287u): one row per qualified opportunity with its stage and the next action.

Read-only over what the Mini already records; it never sends, applies, buys or posts. COS-77 owns economic
execution (sends, applies, checkout); this ledger only tells every lane what the next step is and who owns it.
Sources:
  ~/T-*econ*/evidence/*.tsv   scout output; qualified = fit >= 4
  send-queue.tsv              drafts queued or held for a send window
  sent-ledger.tsv             real sends (to_norm)
Stages and next actions:
  qualified      no verified business email  -> verify-email   (Claude window, Mini web, source URL required)
  contactable    verified email, not queued   -> queue-draft    (COS-77 via tools/send_queue.py, next send window)
  queued         in send-queue (not sent)     -> send-window    (COS-77 outreach_sender at send_at; holiday rules)
  sent           in sent-ledger               -> nudge-or-reply (reply watch; one nudge after 3 business days)
Overnight finding (overnight-review-2026-11-25): 97 consulting drafts and 45 sponsor leads, 0 sends, because
drafts never reached a send step. This ledger makes the stuck stage visible per opportunity.

  econ_stage_ledger.py [--queue Q] [--home H] build|status
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import re
import tempfile
from collections import Counter
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/Detroit")
except Exception:  # pragma: no cover
    ET = dt.timezone(dt.timedelta(hours=-5))

QUEUE = Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")
FIT_COLS = ("fit", "fit_1_to_5", "fit_score")
EMAIL_COLS = ("business_email", "public_business_email", "public_email", "email", "public_contact")
EMAIL_SRC_COLS = ("email_source_url", "contact_source")
NAME_COLS = ("company", "buyer", "product", "poster", "slug", "title")
URL_COLS = ("url", "career_url", "product_url", "post_url", "posting_url", "employer_url", "wwr_url", "funding_url")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
FIELDS = ["opp_id", "name", "kind", "fit", "email", "email_source", "url", "source_task", "stage", "next_action",
          "owner", "due_et", "evidence"]
# Never contact (standing rules). Matching rows are kept but parked so nobody acts on them.
EXCLUDE_RE = re.compile(r"(?i)\b(company-01|company-02|company-03|company-04|company-05|company-06|company-07|company-08|formerco|partnerco|"
                        r"Person-02|Person-01)\b")


try:
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parent))
    import lead_fit as _lead_fit
except Exception:  # noqa: BLE001
    _lead_fit = None


def _first(row, cols):
    for c in cols:
        v = (row.get(c) or "").strip()
        if v:
            return v
    return ""


def _fit(row):
    m = re.match(r"\s*(\d+(?:\.\d+)?)", _first(row, FIT_COLS))
    return float(m.group(1)) if m else None


def _kind(task: str) -> str:
    t = task.lower()
    for k, pat in (("sponsor", "sponsor"), ("job", r"wwr|himalayas|remoteok|staff|senior|apply"),
                   ("consulting", r"consult|buyer|fractional|betalist|ask-hn|devto|funded|agency|tinyseed")):
        if re.search(pat, t):
            return k
    return "other"


def scan_leads(home: Path):
    out = []
    for f in sorted(Path(home).glob("T-*econ*/evidence/*.tsv")):
        try:
            with f.open(errors="replace") as fh:
                rows = list(csv.DictReader(fh, delimiter="\t"))
        except (OSError, csv.Error):
            continue
        task = f.parent.parent.name
        for r in rows:
            fit = _fit(r)
            if fit is None or fit < 4:
                continue
            if _lead_fit is not None and _kind(task) != "job" and _lead_fit.reject_reason(r):
                continue  # Nov 26 2026 review: US or English-speaking buyers only (no EU public tenders)
            m = EMAIL_RE.search(_first(r, EMAIL_COLS))
            out.append({
                "name": _first(r, NAME_COLS)[:80], "fit": fit, "email": m.group(0).lower() if m else "",
                "email_source": _first(r, EMAIL_SRC_COLS)[:200], "url": _first(r, URL_COLS)[:300],
                "source_task": task, "kind": _kind(task), "evidence": str(f),
                "decision": (r.get("decision") or "").strip().lower(),
            })
    return out


# t1909u (Dec 2 2026): 206 of 224 "qualified" rows had a finished follow-up (econ-advance-verified-leads) whose
# evidence/qualified.tsv decided them (no-public-email, fit downgraded below 4, stale or not a buyer), but scan_leads
# drops fit < 4 rows and the name/url match missed most decisions, so every lead stayed "qualified -> verify-email"
# forever, inflated the consulting backlog (supply gate closed) and was never handed out again (claude_feed "taken").
# Follow-up rows carry the ledger opp_id: apply their decision by opp_id.
_FU_GLOB = "T-*econ-advance-verified-leads-*/evidence/qualified.tsv"
_NO_EMAIL_RE = re.compile(r"no[-_ ]public[-_ ]email")
_CLOSED_RE = re.compile(r"(^|[-_ ;:])(stale|not[-_ ]?qualified|not[-_ ]a[-_ ]buyer|exclude|decline|drop|no[-_ ]current|"
                        r"need[-_ ]not[-_ ]current|low[-_ ]fit|fit[-_ ]below|downgrad|reclassify|already[-_ ]contacted)")


def followup_decisions(home: Path) -> dict:
    """opp_id -> {"stage": no-public-email|excluded|verified|open, "decision", "evidence"} from finished follow-ups."""
    out = {}
    for f in sorted(Path(home).glob(_FU_GLOB)):
        if not (f.parent.parent / "RESULT.md").exists():
            continue
        for r in _tsv(f):
            oid = (r.get("opp_id") or "").strip().lower()
            if not re.fullmatch(r"[0-9a-f]{10}", oid):
                continue
            d = (r.get("decision") or "").strip().lower()
            fit = _fit(r)
            email = EMAIL_RE.search(_first(r, EMAIL_COLS))
            src = _first(r, EMAIL_SRC_COLS)
            if _NO_EMAIL_RE.search(d) and not (email and src.startswith(("http://", "https://")) and (fit or 0) >= 4):
                stage = "no-public-email"
            elif fit is not None and fit < 4:
                stage = "excluded"
            elif _CLOSED_RE.search(d):
                stage = "excluded"
            elif email and src.startswith(("http://", "https://")):
                stage = "verified"  # the follow-up's own row (fit >= 4, sourced email) is the contactable row
            else:
                stage = "open"  # unresolved (unverified / need unconfirmed): stays qualified
            prev = out.get(oid)
            if prev is None or prev["stage"] == "open":
                out[oid] = {"stage": stage, "decision": d[:80], "evidence": str(f)}
    return out


def _tsv(path: Path):
    try:
        with path.open(errors="replace") as fh:
            return list(csv.DictReader(fh, delimiter="\t"))
    except (OSError, csv.Error):
        return []


def _key(lead):
    if lead["email"]:
        return "e:" + lead["email"]
    return "n:" + (re.sub(r"[^a-z0-9]+", "", lead["name"].lower()) or lead["url"] or lead["source_task"])


def next_send_window(now: dt.datetime) -> str:
    try:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import holidays
        t = holidays.next_send_time(now)
        return t.strftime("%Y-%m-%d %H:%M") if t else ""
    except Exception:  # noqa: BLE001
        return ""


def build(queue: Path = QUEUE, home: Path | None = None, now: dt.datetime | None = None):
    queue = Path(queue)
    home = Path(home) if home else Path.home()
    now = now or dt.datetime.now(ET)
    sent = {r.get("to_norm", "").strip().lower(): r for r in _tsv(queue / "sent-ledger.tsv")}
    queued = {}
    for r in _tsv(queue / "send-queue.tsv"):
        for e in EMAIL_RE.findall(r.get("to") or ""):
            queued[e.lower()] = r
    window = next_send_window(now)
    def _source_backed(lead):
        return (lead.get("email_source") or "").startswith(("http://", "https://"))

    def _better(lead, cur):
        if cur is None:
            return True
        if lead["fit"] > cur["fit"]:
            return True
        if lead["fit"] < cur["fit"]:
            return False
        # Equal fit: prefer a row with email over one without, then a source-backed email (PM-003).
        if lead["email"] and not cur["email"]:
            return True
        if lead["email"] and cur["email"] and _source_backed(lead) and not _source_backed(cur):
            return True
        return False

    best = {}
    for lead in scan_leads(home):
        k = _key(lead)
        if _better(lead, best.get(k)):
            best[k] = lead
    # t1287u live: a follow-up's verified row (keyed by email) must retire the original email-less row (keyed by
    # name), and a "no-public-email" decision closes it, or the same lead is re-verified forever.
    def _norm(v):
        return re.sub(r"[^a-z0-9]+", "", str(v or "").lower())
    def _host(u):
        m = re.match(r"(?i)https?://(?:www\.)?([^/]+)", str(u or ""))
        return m.group(1).lower() if m else ""
    with_email = [l for l in best.values() if l["email"]]
    seen_names = {_norm(l["name"]) for l in with_email if _norm(l["name"])}
    seen_urls = {l["url"].rstrip("/") for l in with_email if l["url"]}
    closed = {l["url"].rstrip("/") for l in best.values() if l.get("decision") == "no-public-email" and l["url"]}
    for k in [k for k, l in best.items() if not l["email"]]:
        l = best[k]
        if (_norm(l["name"]) in seen_names) or (l["url"] and l["url"].rstrip("/") in seen_urls):
            del best[k]
        elif l["url"] and l["url"].rstrip("/") in closed and l.get("decision") != "no-public-email":
            del best[k]
    rows = []
    decided = followup_decisions(home)
    for k, lead in sorted(best.items()):
        e = lead["email"]
        fu = decided.get(hashlib.sha1(k.encode()).hexdigest()[:10]) or {}
        if fu.get("stage") == "verified" and not (e and lead["email_source"].startswith(("http://", "https://"))):
            continue  # t1909u: superseded by the follow-up's verified contact row (its own opp_id)
        if EXCLUDE_RE.search(lead["name"] + " " + e):
            stage, action, owner, due = "parked", "none (standing exclusion)", "-", ""
        elif not e and lead.get("decision") == "no-public-email":
            stage, action, owner, due = "no-public-email", "none: no published business email (reply only on an approved channel)", "-", ""
        elif e and e in sent:
            stage, action, owner, due = "sent", "nudge-or-reply: reply watch; one nudge after 3 business days", "COS-77", ""
        elif e and e in queued:
            q = queued[e]
            stage = "queued" if (q.get("status") or "") not in ("sent",) else "sent"
            action, owner, due = "send-window: outreach_sender at send_at (holiday and caps enforced)", "COS-77", q.get("send_at_et", "")
        elif e and lead["email_source"].startswith(("http://", "https://")):
            stage, action, owner, due = "contactable", "queue-draft: send_queue.py draft for the next send window", "COS-77", window
        elif fu.get("stage") == "no-public-email":
            stage, action, owner, due = "no-public-email", "none: follow-up found no published business email (" + fu["decision"][:40] + ")", "-", ""
        elif fu.get("stage") == "excluded":
            stage, action, owner, due = "excluded", "none: follow-up closed it (" + fu["decision"][:40] + ")", "-", ""
        else:
            stage, action, owner, due = "qualified", "verify-email: find a published business email with its source URL", "claude-window", ""
        rows.append({"opp_id": hashlib.sha1(k.encode()).hexdigest()[:10], "name": lead["name"], "kind": lead["kind"],
                     "fit": f"{lead['fit']:g}", "email": e, "email_source": lead["email_source"], "url": lead["url"],
                     "source_task": lead["source_task"], "stage": stage, "next_action": action, "owner": owner,
                     "due_et": due, "evidence": lead["evidence"]})
    return rows


def write(queue: Path, rows, now=None):
    now = now or dt.datetime.now(ET)
    p = Path(queue) / "state" / "econ-stage-ledger.tsv"
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".econ-stage.")
    with os.fdopen(fd, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS, delimiter="\t", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, p)
    summ = summary(rows)
    summ["built_at"] = now.isoformat(timespec="seconds")
    (Path(queue) / "state" / "econ-stage-summary.json").write_text(json.dumps(summ, indent=1))
    return p, summ


def summary(rows):
    return {"opportunities": len(rows), "by_stage": dict(Counter(r["stage"] for r in rows)),
            "by_kind": dict(Counter(r["kind"] for r in rows)),
            "by_owner_action": dict(Counter(f"{r['owner']}:{r['next_action'].split(':')[0]}" for r in rows))}


def load(queue: Path):
    return _tsv(Path(queue) / "state" / "econ-stage-ledger.tsv")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["build", "status"])
    ap.add_argument("--queue", default=str(QUEUE))
    ap.add_argument("--home")
    a = ap.parse_args(argv)
    if a.cmd == "build":
        p, s = write(Path(a.queue), build(Path(a.queue), a.home))
        print(json.dumps(dict(s, path=str(p)), indent=1))
    else:
        print(json.dumps(summary(load(Path(a.queue))), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
