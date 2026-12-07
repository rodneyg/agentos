#!/usr/bin/env python3
"""Backlog-capacity gate for discovery (Nov 26 2026 overnight review, execution-coupled supply).

Root cause (reports/night-2026-11-25/INDEPENDENT_REVIEW.md): discovery was not coupled to execution. The night
generated 1,265 new entities (473 EU public tenders, 521+ held networking drafts) while 1 application was
confirmed by ATS mail. Discovery themes kept refilling because the only gates were pass rate (decline_yield_gate)
and ready-queue depth, never "is anyone executing what we already found".

Rule: a discovery generator may stage a new round for a pathway only while that pathway's unexecuted backlog is at
most BACKLOG_BDAYS (2) business days of measured execute capacity. Otherwise the round is skipped with a logged
reason, and the slot goes to execute / qualify / product work (tools/value_dispatch.py orders those first).

Pathways and measures (all read-only over files the Mini already writes):
  jobs        backlog = pending rows in handoffs/ashby-captcha.tsv + handoffs/instinct-apply-backlog.tsv
              capacity = ATS-confirmed applications per business day (state/external_confirmations.tsv, 5 bdays),
                         floor config jobs_capacity_floor (default 15)
  consulting  backlog = econ-stage-ledger rows in qualified/contactable/queued + held send-queue drafts
              capacity = median Gmail sends per business day over the last 5 business days (sent-ledger.tsv),
                         floor config consulting_capacity_floor (default 40)
  networking  backlog = creative-networking drafts (*.meta.json) from the last 7 days not yet in send-queue/sent-ledger
              capacity = config networking_capacity (default 10 per business day)
  income      backlog = independent-income qualified rows from the last 7 days
              capacity = config income_capacity (default 5 per business day)
Fails open (gate open) on any error so a bug never stops discovery entirely. Cached 15 min in
state/supply-gate.json. config/supply_gate.json may set "enabled": false to turn the gate off.

  supply_gate.py [--queue Q] status
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import statistics
import time
from pathlib import Path

QUEUE = Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))
BACKLOG_BDAYS = 2.0
CACHE_SEC = 15 * 60
DEFAULTS = {"enabled": True, "backlog_bdays": BACKLOG_BDAYS, "jobs_capacity_floor": 15,
            "consulting_capacity_floor": 40, "networking_capacity": 10, "income_capacity": 5}
PATHWAYS = ("jobs", "consulting", "networking", "income")

# Theme keys used by claude_feed DECLINE_THEMES.
THEME_PATHWAY = {"funding-news-careers": "jobs", "job-discovery": "jobs", "lead-discovery": "consulting",
                 "creative-networking": "networking", "independent-income": "income"}
_NOT_DISCOVERY = re.compile(r"qualif|(^|-)apply|handoff-|draft-repl|verify-email|(^|-)repl(y|ies)|follow-?up|"
                            r"apply-prep|(^|-)send-|nudge")
_RULES = (
    ("networking", re.compile(r"creative-networking|networking-(scout|discovery|leaders)")),
    ("income", re.compile(r"independent-income")),
    ("jobs", re.compile(r"job-discovery|funding-news|discover-roles|discover-[a-z0-9-]*-roles|jobs-src|job-sourc|role-sweep|ats-sweep|"
                        r"pipeline-ahead-jobs|expand-roles|source-roles")),
    ("consulting", re.compile(r"lead-discovery|consult(ing)?-leads|leads-slice|econ-scout-.*(leads|opportunities)|"
                              r"rfp-bid|pipeline-ahead-(revenue|opportunity)|buyer-scout|lead-scout|bid-board")),
)


def now_et():
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("America/Detroit"))
    except Exception:  # noqa: BLE001
        return dt.datetime.now()


def pathway_of(name: str):
    """Discovery pathway for a slug, folder name or theme key; None when it is not discovery work."""
    s = re.sub(r"^(t-\d+[a-z]?|os-\d+-\d+)-", "", Path(str(name or "")).name.lower())
    s = re.sub(r"^topup-", "", s)
    if s in THEME_PATHWAY:
        return THEME_PATHWAY[s]
    if _NOT_DISCOVERY.search(s):
        return None
    for p, rx in _RULES:
        if rx.search(s):
            return p
    return None


def load_config(queue: Path) -> dict:
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads((Path(queue) / "config" / "supply_gate.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    if os.environ.get("SUPPLY_GATE_OFF") == "1":
        cfg["enabled"] = False
    return cfg


def _tsv(path: Path) -> list:
    try:
        with Path(path).open(errors="replace", newline="") as fh:
            return list(csv.DictReader(fh, delimiter="\t"))
    except (OSError, csv.Error):
        return []


def _bdays_back(today: dt.date, n: int) -> list:
    out, d = [], today
    while len(out) < n:
        d -= dt.timedelta(days=1)
        if d.weekday() < 5:
            out.append(d.isoformat())
    return out


_PENDING = re.compile(r"^\s*(pending|todo|queued|)\s*$", re.I)


def jobs_backlog(queue: Path) -> int:
    n = 0
    for rel in ("handoffs/ashby-captcha.tsv", "handoffs/instinct-apply-backlog.tsv"):
        for r in _tsv(Path(queue) / rel):
            if (r.get("url") or "").startswith("http") and _PENDING.match(r.get("status") or ""):
                n += 1
    return n


def jobs_capacity(queue: Path, cfg: dict, today: dt.date) -> float:
    days = set(_bdays_back(today, 5))
    n = sum(1 for r in _tsv(Path(queue) / "state" / "external_confirmations.tsv")
            if (r.get("confirmed_at") or "")[:10] in days)
    return max(float(cfg["jobs_capacity_floor"]), n / 5.0)


def consulting_backlog(queue: Path) -> int:
    n = sum(1 for r in _tsv(Path(queue) / "state" / "econ-stage-ledger.tsv")
            if (r.get("stage") or "") in ("qualified", "contactable", "queued"))
    n += sum(1 for r in _tsv(Path(queue) / "send-queue.tsv") if (r.get("status") or "").startswith("held"))
    return n


def consulting_capacity(queue: Path, cfg: dict, today: dt.date) -> float:
    days = _bdays_back(today, 5)
    per = {d: 0 for d in days}
    for r in _tsv(Path(queue) / "sent-ledger.tsv"):
        d = (r.get("sent_at_et") or "")[:10]
        if d in per and (r.get("status") or "") == "sent":
            per[d] += 1
    vals = [v for v in per.values() if v > 0]
    med = statistics.median(vals) if vals else 0.0
    return max(float(cfg["consulting_capacity_floor"]), float(med))


def _recent_dirs(home: Path, pattern: str, days: int):
    floor = time.time() - days * 86400
    for d in Path(home).glob(pattern):
        try:
            if d.is_dir() and d.stat().st_mtime >= floor:
                yield d
        except OSError:
            continue


def networking_backlog(queue: Path, home: Path) -> int:
    sent = set()
    for rel in ("send-queue.tsv", "sent-ledger.tsv"):
        for r in _tsv(Path(queue) / rel):
            to = (r.get("to") or r.get("to_norm") or "").strip().lower()
            if to:
                sent.add(to)
    n = 0
    for d in _recent_dirs(home, "T-*creative-networking*", 7):
        for m in (d / "evidence").glob("*.meta.json"):
            try:
                meta = json.loads(m.read_text(encoding="utf-8", errors="replace"))
            except (OSError, ValueError):
                meta = {}
            to = str(meta.get("to") or meta.get("email") or meta.get("recipient_email") or "").strip().lower()
            if to and to in sent:
                continue
            n += 1
    return n


def income_backlog(queue: Path, home: Path) -> int:
    n = 0
    for d in _recent_dirs(home, "T-*independent-income*", 7):
        n += len(_tsv(d / "evidence" / "qualified.tsv"))
    return n


def compute(queue: Path, home: Path | None = None, now=None) -> dict:
    queue = Path(queue)
    home = Path(home) if home else Path.home()
    now = now or now_et()
    today = now.date()
    cfg = load_config(queue)
    bd = float(cfg.get("backlog_bdays") or BACKLOG_BDAYS)
    out = {"at": now.strftime("%Y-%m-%d %H:%M ET"), "epoch": time.time(), "enabled": bool(cfg.get("enabled")),
           "backlog_bdays": bd, "pathways": {}}
    measures = {
        "jobs": (lambda: jobs_backlog(queue), lambda: jobs_capacity(queue, cfg, today)),
        "consulting": (lambda: consulting_backlog(queue), lambda: consulting_capacity(queue, cfg, today)),
        "networking": (lambda: networking_backlog(queue, home), lambda: float(cfg["networking_capacity"])),
        "income": (lambda: income_backlog(queue, home), lambda: float(cfg["income_capacity"])),
    }
    for p, (fb, fc) in measures.items():
        try:
            backlog, cap = int(fb()), float(fc())
            closed = bool(cfg.get("enabled")) and cap > 0 and backlog > bd * cap
            out["pathways"][p] = {"backlog": backlog, "capacity_per_bday": round(cap, 1),
                                  "limit": round(bd * cap, 1), "closed": closed}
        except Exception as error:  # noqa: BLE001  fail open
            out["pathways"][p] = {"error": f"{type(error).__name__}: {error}"[:160], "closed": False}
    return out


def state(queue: Path, home: Path | None = None, now=None, fresh: bool = False) -> dict:
    path = Path(queue) / "state" / "supply-gate.json"
    if not fresh:
        try:
            st = json.loads(path.read_text(encoding="utf-8"))
            if time.time() - float(st.get("epoch") or 0) < CACHE_SEC:
                return st
        except (OSError, ValueError, TypeError):
            pass
    st = compute(queue, home, now)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, indent=1) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass
    return st


def closed(queue: Path, pathway: str, home: Path | None = None) -> tuple:
    """(closed, reason) for a pathway. Never raises; errors leave the gate open."""
    if not pathway:
        return False, ""
    try:
        st = state(queue, home)
        p = (st.get("pathways") or {}).get(pathway) or {}
        if p.get("closed"):
            return True, (f"supply gate: {pathway} backlog {p['backlog']} > {st.get('backlog_bdays', 2)} business days "
                          f"of execute capacity ({p['capacity_per_bday']}/bday, limit {p['limit']})")
    except Exception:  # noqa: BLE001
        pass
    return False, ""


def closed_for(queue: Path, name: str, home: Path | None = None) -> tuple:
    return closed(queue, pathway_of(name), home)


def closed_themes(queue: Path, keys, home: Path | None = None) -> set:
    return {k for k in keys if closed(queue, THEME_PATHWAY.get(k) or pathway_of(k), home)[0]}


def log_skip(queue: Path, actor: str, name: str, why: str) -> None:
    try:
        stamp = now_et().strftime("%Y-%m-%d %H:%M:%S ET")
        with (Path(queue) / "events.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp}\t{actor}\tsupply-gate-skip\t{name}: {why}\n")
    except OSError:
        pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(QUEUE))
    ap.add_argument("cmd", nargs="?", default="status", choices=("status",))
    a = ap.parse_args(argv)
    print(json.dumps(state(Path(a.queue), fresh=True), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
