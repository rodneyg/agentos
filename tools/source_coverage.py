#!/usr/bin/env python3
"""Central reservation ledger, shared findings, and source-slice claims for every discovery path.

PM-011/012/026/028: concurrent rounds selected the same employers or source slices
before sibling evidence was published. claim() records the slice under a file lock
before exact ATS or source reads. covered() returns names already claimed or seen
in sibling evidence files.

Also: announcement-date eligibility (PM-027), mailto-in-HTML email extraction (PM-028),
and ATS rate-limit recording (PM-035).
"""
from __future__ import annotations

import csv
import datetime as dt
import html as htmlmod
import json
import os
import re
import tempfile
from pathlib import Path

ET = dt.timezone(dt.timedelta(hours=-5))
CLAIM_REL = Path("state") / "source-slices.tsv"
CLAIM_FIELDS = ["claimed_at_et", "ticket", "kind", "key", "label"]
RATE_REL = Path("state") / "ats-rate-limits.jsonl"

_NON = re.compile(r"[^a-z0-9]+")


def norm_key(name: str) -> str:
    return _NON.sub("", (name or "").lower())


def norm_lead_key(url: str) -> str:
    """Canonical lead URL: lowercase host, no trailing slash, no fragment (PM-057)."""
    from urllib.parse import urlparse, urlunparse
    raw = (url or "").strip()
    if not raw.lower().startswith("http"):
        return norm_key(raw)
    parts = urlparse(raw)
    path = (parts.path or "/").rstrip("/") or "/"
    return urlunparse((parts.scheme.lower(), parts.netloc.lower(), path, "", parts.query, ""))


def _now_et(now=None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(ET)
    if now.tzinfo is None:
        return now.replace(tzinfo=ET)
    return now.astimezone(ET)


def _lock_path(queue: Path) -> Path:
    p = Path(queue) / "locks"
    p.mkdir(parents=True, exist_ok=True)
    return p / "source-slices.lock"


def _claims_path(queue: Path) -> Path:
    return Path(queue) / CLAIM_REL


def _read_claims(queue: Path) -> list[dict]:
    path = _claims_path(queue)
    try:
        with path.open(encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh, delimiter="\t"))
    except (OSError, csv.Error):
        return []


def _write_claims(queue: Path, rows: list[dict]) -> None:
    path = _claims_path(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".source-slices.")
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=CLAIM_FIELDS, delimiter="\t", lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in CLAIM_FIELDS})
    os.replace(tmp, path)


class _FileLock:
    def __init__(self, path: Path):
        self.path = path
        self._fh = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a+")
        import fcntl
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        try:
            import fcntl
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()


def covered_keys(queue: Path, ticket: str = "", kind: str = "") -> set[str]:
    """Keys already claimed by another ticket (optionally limited by kind)."""
    out = set()
    me = (ticket or "").strip()
    for r in _read_claims(queue):
        if me and (r.get("ticket") or "").strip() == me:
            continue
        if kind and (r.get("kind") or "").strip() and (r.get("kind") or "").strip() != kind:
            continue
        k = (r.get("key") or "").strip()
        if k:
            out.add(k)
    return out


def claim(queue: Path, ticket: str, names: list[str], kind: str = "employer", now=None) -> dict:
    """Atomically claim names for this ticket. Returns {claimed, rejected, rejected_by}.

    rejected names were already claimed by a sibling ticket.
    """
    now = _now_et(now)
    stamp = now.strftime("%Y-%m-%d %H:%M")
    ticket = (ticket or "").strip()
    kind = (kind or "employer").strip()
    key_fn = norm_lead_key if kind == "lead" else norm_key
    wanted = []
    seen = set()
    for n in names or []:
        k = key_fn(n)
        if not k or k in seen:
            continue
        seen.add(k)
        wanted.append((k, str(n).strip()))
    claimed, rejected, rejected_by = [], [], {}
    with _FileLock(_lock_path(queue)):
        rows = _read_claims(queue)
        owners = {}
        try:  # t1392u: one ledger. A live central reservation by another agent also blocks the claim.
            for _label, _owner in _central_conflicts(queue, kind, wanted, ticket, now).items():
                owners[key_fn(_label)] = _owner
        except Exception:
            pass
        for r in rows:
            if (r.get("ticket") or "").strip() == ticket:
                continue
            if kind and (r.get("kind") or "").strip() and (r.get("kind") or "").strip() != kind:
                continue
            k = (r.get("key") or "").strip()
            if k:
                owners[k] = (r.get("ticket") or "").strip()
        keep = [r for r in rows if not ((r.get("ticket") or "").strip() == ticket and (r.get("kind") or "").strip() == kind)]
        for k, label in wanted:
            if k in owners:
                rejected.append(label)
                rejected_by[label] = owners[k]
                continue
            keep.append({"claimed_at_et": stamp, "ticket": ticket, "kind": kind, "key": k, "label": label})
            claimed.append(label)
        _write_claims(queue, keep)
        try:
            _central_mirror(queue, kind, claimed, ticket, now)
        except Exception:
            pass
    return {"claimed": claimed, "rejected": rejected, "rejected_by": rejected_by}


def is_covered(queue: Path, name: str, ticket: str = "", kind: str = "") -> bool:
    return norm_key(name) in covered_keys(queue, ticket=ticket, kind=kind)


def announcement_eligible(issuer_date: str, coverage_date: str = "", now=None, max_age_days: int = 30) -> tuple[bool, str]:
    """PM-027: use the original issuer announcement date, not a later index/coverage date."""
    now = _now_et(now).date()

    def _parse(val: str):
        s = (val or "").strip()[:10]
        if not s:
            return None
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y"):
            try:
                return dt.datetime.strptime(s, fmt).date()
            except ValueError:
                continue
        return None

    issuer = _parse(issuer_date)
    if issuer is None:
        return False, "no issuer announcement date"
    age = (now - issuer).days
    if age > max_age_days:
        cov = _parse(coverage_date)
        note = f"issuer date {issuer.isoformat()} is {age} days old"
        if cov and cov != issuer:
            note += f" (index/coverage date {cov.isoformat()} ignored)"
        return False, note
    if age < 0:
        return False, f"issuer date {issuer.isoformat()} is in the future"
    return True, f"issuer date {issuer.isoformat()} within {max_age_days} days"


_MAILTO = re.compile(r"mailto:([^\"'\s>]+)", re.I)
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def emails_from_html(html: str) -> list[str]:
    """Extract emails from HTML, including mailto hrefs that wrap the address in span tags (python.org/jobs)."""
    found: list[str] = []
    seen: set[str] = set()

    def add(raw: str):
        text = htmlmod.unescape(re.sub(r"<[^>]+>", "", raw or ""))
        text = text.replace(" [at] ", "@").replace("[at]", "@").strip().rstrip(".,;?!")
        for m in _EMAIL.findall(text):
            e = m.lower()
            if e not in seen:
                seen.add(e)
                found.append(e)

    for href in _MAILTO.findall(html or ""):
        add(href)
    add(html or "")
    return found


def record_rate_limit(queue: Path, board: str, url: str, status: int, now=None) -> None:
    now = _now_et(now)
    path = Path(queue) / RATE_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"at_et": now.strftime("%Y-%m-%d %H:%M:%S"), "board": board, "url": url, "status": int(status)}
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def search_should_stop(consecutive_http_failures: int, limit: int = 2) -> bool:
    """PM-024: stop repeating individual searches after this many consecutive HTTP failures."""
    return int(consecutive_http_failures or 0) >= int(limit)


# ---------------------------------------------------------------------------------------------
# Central reservation ledger + shared findings (Rodney t1392u item 4, Nov 25 2026; PM-011/012/026/
# 028/057/058). claim() above stays for existing callers and now also honors and writes this ledger.
#
#   reserve(queue, kind, value, agent, ttl_hours)   kind: company | person | opportunity | source
#   reserve_many(...) / release(...) / renew via reserve() by the same agent
#   record_findings(queue, kind, value, agent, summary, sources, data)   later agents read these
#   get_findings(queue, kind, value)                                     instead of re-researching
#   recent_coverage(queue, days=7)                   feeds the refill diversity score
#
# Keys are normalized so the same entity collides however an agent spells it: company by domain
# (plus its bare name), person by LinkedIn slug or email (plus name@company when both are known),
# opportunity and source by canonical URL. Reservations expire (TTL) so a crashed agent never
# blocks an entity for good; findings never expire but count as fresh for FINDINGS_FRESH_DAYS.
# ---------------------------------------------------------------------------------------------
RES_REL = Path("state") / "reservations.json"
FIND_REL = Path("state") / "findings.jsonl"
ENTITY_KINDS = ("company", "person", "opportunity", "source")
KIND_ALIASES = {"employer": "company", "org": "company", "lead": "opportunity", "buyer": "person",
                "contact": "person", "slice": "source", "announcement": "source", "board": "source"}
DEFAULT_TTL_H = {"company": 12.0, "person": 12.0, "opportunity": 24.0, "source": 6.0}
FINDINGS_FRESH_DAYS = 7
_CO_SUFFIX = re.compile(r"\b(inc|incorporated|llc|l l c|ltd|limited|corp|corporation|co|company|gmbh|plc|labs?|hq|ai|io|the)\b")
_FREE_MAIL = {"gmail.com", "googlemail.com", "yahoo.com", "outlook.com", "hotmail.com", "icloud.com", "me.com",
              "aol.com", "proton.me", "protonmail.com", "live.com", "msn.com"}


def canon_kind(kind: str) -> str:
    k = (kind or "").strip().lower()
    k = KIND_ALIASES.get(k, k)
    if k not in ENTITY_KINDS:
        raise ValueError(f"unknown entity kind {kind!r}; use one of {ENTITY_KINDS}")
    return k


def _host_of(value: str) -> str:
    from urllib.parse import urlparse
    v = (value or "").strip().lower()
    if "@" in v and "/" not in v:
        return v.rsplit("@", 1)[1]
    if not v.startswith(("http://", "https://")):
        if re.match(r"^[a-z0-9-]+(\.[a-z0-9-]+)+(/.*)?$", v):
            v = "https://" + v
        else:
            return ""
    host = (urlparse(v).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _company_name_key(name: str) -> str:
    return norm_key(_CO_SUFFIX.sub(" ", (name or "").lower()))


def entity_keys(kind: str, value: str, extra: list | tuple = ()) -> list[str]:
    """All normalized keys for one entity. The first key is the primary."""
    kind = canon_kind(kind)
    out: list[str] = []

    def add(k):
        if k and k not in out:
            out.append(k)

    for raw in [value, *list(extra or [])]:
        v = (str(raw or "")).strip()
        if not v:
            continue
        low = v.lower()
        if kind == "company":
            host = _host_of(v)
            if host and host not in _FREE_MAIL and "linkedin.com" not in host:
                add(f"company:dom:{host}")
                add(f"company:name:{norm_key(host.split('.')[-2] if host.count('.') >= 1 else host)}")
            m = re.search(r"linkedin\.com/company/([^/?#]+)", low)
            if m:
                add(f"company:li:{m.group(1).strip('/')}")
            if not host and not m:
                add(f"company:name:{_company_name_key(v)}")
        elif kind == "person":
            m = re.search(r"linkedin\.com/in/([^/?#]+)", low)
            if m:
                add(f"person:li:{m.group(1).strip('/')}")
            elif "@" in low and " " not in low:
                email = re.sub(r"\+[^@]*@", "@", low)
                add("person:email:" + email)
            elif low.startswith(("http://", "https://")):
                add(f"person:url:{norm_lead_key(v)}")
            else:
                add(f"person:name:{norm_key(v)}")
        else:
            if low.startswith(("http://", "https://")) or re.match(r"^[a-z0-9-]+(\.[a-z0-9-]+)+/", low):
                url = v if low.startswith("http") else "https://" + v
                key = norm_lead_key(url).replace("http://", "https://").replace("://www.", "://")
                add(f"{kind}:url:{key}")
            else:
                add(f"{kind}:name:{norm_key(v)}")
    return out


def _res_lock(queue: Path) -> Path:
    p = Path(queue) / "locks"
    p.mkdir(parents=True, exist_ok=True)
    return p / "reservations.lock"


def _read_res(queue: Path) -> dict:
    try:
        return json.loads((Path(queue) / RES_REL).read_text(encoding="utf-8")) or {}
    except (OSError, ValueError):
        return {}


def _write_res(queue: Path, data: dict) -> None:
    path = Path(queue) / RES_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".reservations.")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=0, sort_keys=True)
    os.replace(tmp, path)


def _live(rec: dict, now: dt.datetime) -> bool:
    try:
        return dt.datetime.fromisoformat(rec.get("expires_at") or "") > now
    except ValueError:
        return False


def _read_findings(queue: Path) -> list[dict]:
    out = []
    try:
        with (Path(queue) / FIND_REL).open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def get_findings(queue: Path, kind: str, value: str, extra=(), max_age_days: float | None = None, now=None) -> list[dict]:
    keys = set(entity_keys(kind, value, extra))
    now = _now_et(now)
    hits = []
    for rec in _read_findings(queue):
        if not keys.intersection(rec.get("keys") or []):
            continue
        if max_age_days is not None:
            try:
                if (now - dt.datetime.fromisoformat(rec.get("at") or "")).total_seconds() > max_age_days * 86400:
                    continue
            except ValueError:
                continue
        hits.append(rec)
    return hits


def _reserve_locked(data: dict, queue: Path, kind: str, value: str, agent: str, ttl_hours: float, extra,
                    now: dt.datetime, refresh: bool, note: str, fresh_index: dict | None = None) -> dict:
    keys = entity_keys(kind, value, extra)
    if not keys:
        return {"ok": False, "status": "bad-key", "value": value, "keys": []}
    for k in keys:
        rec = data.get(k)
        if rec and _live(rec, now) and rec.get("agent") != agent:
            return {"ok": False, "status": "held-by-other", "value": value, "key": keys[0], "keys": keys,
                    "owner": rec.get("agent"), "expires_at": rec.get("expires_at")}
    if not refresh:
        fresh = []
        if fresh_index is not None:
            for k in keys:
                fresh.extend(fresh_index.get(k, []))
        else:
            fresh = get_findings(queue, kind, value, extra, max_age_days=FINDINGS_FRESH_DAYS, now=now)
        if fresh:
            return {"ok": False, "status": "fresh-findings", "value": value, "key": keys[0], "keys": keys,
                    "findings": fresh[-3:]}
    exp = (now + dt.timedelta(hours=float(ttl_hours))).isoformat()
    status = "renewed" if any((data.get(k) or {}).get("agent") == agent and _live(data[k], now) for k in keys) else "reserved"
    for k in keys:
        data[k] = {"key": k, "primary": keys[0], "kind": canon_kind(kind), "label": str(value)[:200], "agent": agent,
                   "reserved_at": now.isoformat(), "expires_at": exp, "note": note[:200]}
    return {"ok": True, "status": status, "value": value, "key": keys[0], "keys": keys, "owner": agent, "expires_at": exp}


def _fresh_index(queue: Path, now: dt.datetime) -> dict:
    idx: dict = {}
    for rec in _read_findings(queue):
        try:
            if (now - dt.datetime.fromisoformat(rec.get("at") or "")).total_seconds() > FINDINGS_FRESH_DAYS * 86400:
                continue
        except ValueError:
            continue
        for k in rec.get("keys") or []:
            idx.setdefault(k, []).append(rec)
    return idx


def reserve(queue: Path, kind: str, value: str, agent: str, ttl_hours: float | None = None, extra=(),
            refresh: bool = False, note: str = "", now=None) -> dict:
    """Reserve one entity before researching it. ok=False with status held-by-other (a live sibling owns
    it) or fresh-findings (someone already researched it in the last 7 days: read findings instead)."""
    kind = canon_kind(kind)
    now = _now_et(now)
    ttl = DEFAULT_TTL_H[kind] if ttl_hours is None else ttl_hours
    with _FileLock(_res_lock(queue)):
        data = {k: v for k, v in _read_res(queue).items() if _live(v, now)}
        out = _reserve_locked(data, queue, kind, value, agent, ttl, extra, now, refresh, note)
        _write_res(queue, data)
    return out


def reserve_many(queue: Path, kind: str, values: list, agent: str, ttl_hours: float | None = None,
                 refresh: bool = False, now=None) -> dict:
    kind = canon_kind(kind)
    now = _now_et(now)
    ttl = DEFAULT_TTL_H[kind] if ttl_hours is None else ttl_hours
    reserved, skipped = [], {}
    with _FileLock(_res_lock(queue)):
        data = {k: v for k, v in _read_res(queue).items() if _live(v, now)}
        idx = None if refresh else _fresh_index(queue, now)
        for v in values or []:
            r = _reserve_locked(data, queue, kind, v, agent, ttl, (), now, refresh, "", fresh_index=idx)
            if r["ok"]:
                reserved.append(v)
            else:
                skipped[v] = r["status"] + (f" by {r.get('owner')}" if r.get("owner") else "")
        _write_res(queue, data)
    return {"reserved": reserved, "skipped": skipped}


def release(queue: Path, kind: str, value: str, agent: str, extra=()) -> int:
    keys = set(entity_keys(kind, value, extra))
    with _FileLock(_res_lock(queue)):
        data = _read_res(queue)
        drop = [k for k, v in data.items() if (k in keys or v.get("primary") in keys) and v.get("agent") == agent]
        for k in drop:
            data.pop(k, None)
        _write_res(queue, data)
    return len(drop)


def reserved_by_other(queue: Path, kind: str, value: str, agent: str = "", extra=(), now=None) -> str:
    """Owner of a live reservation held by someone else, or ''. Read only (policy module check)."""
    now = _now_et(now)
    data = _read_res(queue)
    for k in entity_keys(kind, value, extra):
        rec = data.get(k)
        if rec and _live(rec, now) and rec.get("agent") != agent:
            return rec.get("agent") or "?"
    return ""


def record_findings(queue: Path, kind: str, value: str, agent: str, summary: str, sources=(), data=None,
                    outcome: str = "", extra=(), release_after: bool = True, now=None) -> dict:
    """Append a shared findings record for an entity (what was learned, source URLs, verdict)."""
    kind = canon_kind(kind)
    now = _now_et(now)
    rec = {"at": now.isoformat(), "kind": kind, "label": str(value)[:200], "keys": entity_keys(kind, value, extra),
           "agent": agent, "summary": (summary or "")[:2000], "sources": [str(s) for s in (sources or [])][:20],
           "outcome": outcome[:80], "data": data or {}}
    path = Path(queue) / FIND_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    with _FileLock(_res_lock(queue)):
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
    if release_after:
        release(queue, kind, value, agent, extra)
    return rec


def recent_coverage(queue: Path, days: int = 7, now=None) -> dict:
    """Counts of what was covered in the last N days, for exploration diversity.

    Returns {"entities": {kind: n}, "sources": Counter-like dict, "sectors": dict, "labels": set of keys}.
    Reads findings, live reservations, and the legacy source-slices claims."""
    now = _now_et(now)
    cutoff = now - dt.timedelta(days=days)
    ents: dict = {}
    sources: dict = {}
    sectors: dict = {}
    keys: set = set()

    def bump(d, k):
        if k:
            d[k] = d.get(k, 0) + 1

    for rec in _read_findings(queue):
        try:
            if dt.datetime.fromisoformat(rec.get("at") or "") < cutoff:
                continue
        except ValueError:
            continue
        bump(ents, rec.get("kind"))
        d = rec.get("data") or {}
        bump(sources, norm_key(str(d.get("source") or "")))
        bump(sectors, norm_key(str(d.get("sector") or "")))
        keys.update(rec.get("keys") or [])
    for rec in _read_res(queue).values():
        if _live(rec, now):
            keys.add(rec.get("key"))
    for r in _read_claims(queue):
        try:
            when = dt.datetime.strptime((r.get("claimed_at_et") or "")[:16], "%Y-%m-%d %H:%M").replace(tzinfo=ET)
        except ValueError:
            continue
        if when < cutoff:
            continue
        kind = (r.get("kind") or "").strip()
        if kind in ("source", "slice", "board", "announcement"):
            bump(sources, r.get("key"))
        bump(ents, KIND_ALIASES.get(kind, kind))
    return {"entities": ents, "sources": sources, "sectors": sectors, "keys": keys}


def _central_conflicts(queue: Path, kind: str, wanted: list, ticket: str, now) -> dict:
    """claim() bridge: names a live central reservation holds for another agent."""
    try:
        ck = canon_kind(kind)
    except ValueError:
        return {}
    data = _read_res(queue)
    out = {}
    for _k, label in wanted:
        for key in entity_keys(ck, label):
            rec = data.get(key)
            if rec and _live(rec, now) and rec.get("agent") != ticket:
                out[label] = rec.get("agent") or "?"
                break
    return out


def _central_mirror(queue: Path, kind: str, labels: list, ticket: str, now) -> None:
    try:
        ck = canon_kind(kind)
    except ValueError:
        return
    if not labels:
        return
    with _FileLock(_res_lock(queue)):
        data = {k: v for k, v in _read_res(queue).items() if _live(v, now)}
        for label in labels:
            _reserve_locked(data, queue, ck, label, ticket, DEFAULT_TTL_H[ck], (), now, True, "claim()")
        _write_res(queue, data)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Claim or inspect source slices")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("claim")
    c.add_argument("--queue", required=True)
    c.add_argument("--ticket", required=True)
    c.add_argument("--kind", default="employer")
    c.add_argument("names", nargs="+")
    s = sub.add_parser("covered")
    s.add_argument("--queue", required=True)
    s.add_argument("--ticket", default="")
    s.add_argument("--kind", default="")
    a = sub.add_parser("announcement")
    a.add_argument("--issuer-date", required=True)
    a.add_argument("--coverage-date", default="")
    a.add_argument("--days", type=int, default=30)
    r = sub.add_parser("reserve", help="reserve entities before research (exit 2 if any skipped)")
    r.add_argument("--queue", required=True)
    r.add_argument("--agent", required=True)
    r.add_argument("--kind", required=True, help="company | person | opportunity | source")
    r.add_argument("--ttl-hours", type=float, default=None)
    r.add_argument("--refresh", action="store_true", help="re-research even if fresh findings exist")
    r.add_argument("values", nargs="+")
    rl = sub.add_parser("release")
    rl.add_argument("--queue", required=True)
    rl.add_argument("--agent", required=True)
    rl.add_argument("--kind", required=True)
    rl.add_argument("values", nargs="+")
    fp = sub.add_parser("findings-put", help="share what you learned about one entity")
    fp.add_argument("--queue", required=True)
    fp.add_argument("--agent", required=True)
    fp.add_argument("--kind", required=True)
    fp.add_argument("--value", required=True)
    fp.add_argument("--summary", required=True)
    fp.add_argument("--source-url", action="append", default=[])
    fp.add_argument("--outcome", default="")
    fp.add_argument("--sector", default="")
    fp.add_argument("--source", default="", help="source family, e.g. hn-hiring, wellfound, techcrunch")
    fg = sub.add_parser("findings-get")
    fg.add_argument("--queue", required=True)
    fg.add_argument("--kind", required=True)
    fg.add_argument("value")
    rc = sub.add_parser("recent", help="sectors, sources and entity counts covered in the last N days")
    rc.add_argument("--queue", required=True)
    rc.add_argument("--days", type=int, default=7)
    args = ap.parse_args(argv)
    if args.cmd == "reserve":
        out = reserve_many(args.queue, args.kind, args.values, args.agent, ttl_hours=args.ttl_hours, refresh=args.refresh)
        print("reserved", ",".join(out["reserved"]) or "-")
        for v, why in out["skipped"].items():
            print(f"skipped\t{v}\t{why}")
        return 0 if not out["skipped"] else 2
    if args.cmd == "release":
        n = sum(release(args.queue, args.kind, v, args.agent) for v in args.values)
        print(f"released {n}")
        return 0
    if args.cmd == "findings-put":
        rec = record_findings(args.queue, args.kind, args.value, args.agent, args.summary, sources=args.source_url,
                              outcome=args.outcome, data={"sector": args.sector, "source": args.source})
        print(json.dumps({"keys": rec["keys"], "at": rec["at"]}))
        return 0
    if args.cmd == "findings-get":
        print(json.dumps(get_findings(args.queue, args.kind, args.value), indent=1))
        return 0
    if args.cmd == "recent":
        cov = recent_coverage(args.queue, days=args.days)
        top = lambda d: sorted(d.items(), key=lambda kv: -kv[1])[:25]
        print(json.dumps({"entities": cov["entities"], "top_sources": top(cov["sources"]),
                          "top_sectors": top(cov["sectors"]), "keys": len(cov["keys"])}, indent=1))
        return 0
    if args.cmd == "claim":
        out = claim(args.queue, args.ticket, args.names, kind=args.kind)
        print("claimed", ",".join(out["claimed"]) or "-")
        print("rejected", ",".join(out["rejected"]) or "-")
        return 0 if not out["rejected"] else 2
    if args.cmd == "covered":
        keys = sorted(covered_keys(args.queue, ticket=args.ticket, kind=args.kind))
        print("\n".join(keys))
        return 0
    ok, reason = announcement_eligible(args.issuer_date, args.coverage_date, max_age_days=args.days)
    print(("ok" if ok else "no") + "\t" + reason)
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
