#!/usr/bin/env python3
"""Reconcile Dots and Instinct application batches against ATS confirmation mail (Nov 26 2026 overnight review).

Root cause: 167 Dots and Instinct rows were handed off on Nov 25 to 26 and 1 application was confirmed by ATS mail
(EngFlow 21:38 ET). Handoff sends were counted as "execute", so a channel that was not executing looked healthy
and kept receiving batches all night.

Rule: 2 hours after a batch is sent (handoffs/sent.tsv rows with a real URL; alt batches excluded), count the
roles with a matching ATS confirmation email in Gmail (read-only, tools/gmail_read.py on the Mini's isolated
profile). Confirmed rows go to state/external_confirmations.tsv (the only thing night_watch counts as "execute").
If the agent's latest judged batches are under 20% confirmed, the channel stays open at TUNE_SIZE (2) apps per
batch and failed variants (ATS type, form path, company) are skipped (state/handoff-tune-<agent>.json). The stall
detector is alerted (stall-detector-handoff-yield-tune). A whole-channel pause is never set.
A later re-check that lifts any judged batch to >= 20% clears the pause. Never sends anything.

  handoff_reconcile.py [--queue Q] [--dry-run] [--now 'YYYY-MM-DD HH:MM']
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
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
QUEUE = Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))
AGENTS = ("dots", "instinct")
WAIT_H = 2.0
LOOKBACK_D = 3
MIN_ROLES = 3
THRESHOLD = 0.20
PROBE_AFTER_H = 6.0
GMAIL_QUERY = ('newer_than:4d ("thank you for applying" OR "thanks for applying" OR "application received" OR '
               '"received your application" OR "thank you for your application" OR "application has been received" OR '
               '"application was submitted" OR "your application to" OR "your application for" OR '
               '"thank you for your interest" OR "application confirmation")')
_STOP = {"inc", "llc", "ltd", "labs", "lab", "ai", "the", "co", "corp", "company", "technologies", "technology", "tech",
         "hq", "io", "app", "group", "systems", "software", "health", "studio", "studios"}
CONF_FIELDS = ["confirmed_at", "task", "agent", "company", "role", "url", "gmail_id", "subject"]
REC_FIELDS = ["batch", "agent", "sent_at", "roles", "confirmed", "ratio", "verdict", "checked_at", "submitted", "skipped"]


def now_et() -> dt.datetime:
    return dt.datetime.now(ET)


def parse_sent(raw: str):
    try:
        return dt.datetime.strptime(raw.replace(" ET", "").strip()[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET)
    except ValueError:
        return None


def parse_gmail_date(raw: str, now: dt.datetime):
    s = (raw or "").replace("\u202f", " ").replace("\xa0", " ").strip()
    s = re.sub(r"\s*\(.*\)$", "", s)
    for fmt in ("%a, %b %d, %Y, %I:%M %p", "%b %d, %Y, %I:%M %p", "%a, %d %b %Y %H:%M:%S %z"):
        try:
            d = dt.datetime.strptime(s, fmt)
            return d.astimezone(ET) if d.tzinfo else d.replace(tzinfo=ET)
        except ValueError:
            continue
    m = re.match(r"^(\d{1,2}):(\d{2})\s*([AP]M)$", s, re.I)
    if m:  # Gmail shows only a time for today's mail
        h = int(m.group(1)) % 12 + (12 if m.group(3).upper() == "PM" else 0)
        return now.replace(hour=h, minute=int(m.group(2)), second=0, microsecond=0)
    return None


GENERIC = {"talent", "solutions", "partners", "senior", "software", "engineer", "engineering", "global", "digital",
           "careers", "hiring", "team", "remote", "systems", "health", "capital", "ventures", "group", "labs", "true"}


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def company_tokens(company: str, url: str = "") -> set:
    """Distinctive names only: "s:" squashed full company name and ATS board slug (matched anywhere in sender,
    subject or snippet), "w:" a first word of 5+ letters that is not generic (whole word in subject or sender name).
    Loose word tokens (talent, solutions, develop) matched unrelated mail."""
    toks = set()
    full = _squash(re.sub(r"(?i)\b(inc|llc|ltd|corp|co|hq)\b\.?", "", company or ""))
    if len(full) >= 4:
        toks.add("s:" + full)
    m = re.search(r"jobs\.(?:ashbyhq|lever)\.co/([^/?#]+)|greenhouse\.io/([^/?#]+)|apply\.workable\.com/([^/?#]+)", url or "")
    if m:
        slug = next(g for g in m.groups() if g)
        sq = _squash(re.sub(r"(?i)-(inc|labs|hq|ai|careers|jobs)$", "", slug))
        if len(sq) >= 4:
            toks.add("s:" + sq)
    words = [w for w in re.findall(r"[a-z0-9]+", (company or "").lower()) if w not in _STOP]
    if words and len(words[0]) >= 5 and words[0] not in GENERIC:
        toks.add("w:" + words[0])
    return toks


CONFIRM_RX = re.compile(r"thank|thanks|received|confirm|submitted|application (to|for)", re.I)
NOT_CONFIRM_RX = re.compile(r"security code|verification code|verify your email|complete your application|"
                            r"action required|finish your application|^re:|opportunity$", re.I)


def is_confirmation(msg: dict) -> bool:
    subj = (msg.get("subject") or "").strip()
    text = subj + " " + (msg.get("snippet") or "")
    return bool(CONFIRM_RX.search(text)) and not NOT_CONFIRM_RX.search(subj)


def matches(tokens: set, msg: dict) -> bool:
    if not is_confirmation(msg):
        return False
    names = " ".join((s.get("name") or "") for s in msg.get("senders") or [])
    domains = " ".join((s.get("email") or "").split("@")[-1] for s in msg.get("senders") or [])
    head = (msg.get("subject") or "") + " " + names
    squashed = _squash(head + " " + domains)
    snippet = _squash(msg.get("snippet") or "")
    head_words = set(re.findall(r"[a-z0-9]+", head.lower()))
    for t in tokens:
        kind, val = t[:2], t[2:]
        if kind == "s:" and ((val in squashed and (len(val) >= 5 or val in head_words)) or (len(val) >= 8 and val in snippet)):
            return True
        if kind == "w:" and val in head_words:
            return True
    return False


def _tsv(path: Path) -> list:
    try:
        with path.open(errors="replace", newline="") as fh:
            return list(csv.reader(fh, delimiter="\t"))
    except OSError:
        return []


def _dict_tsv(path: Path) -> list:
    try:
        with path.open(errors="replace", newline="") as fh:
            return list(csv.DictReader(fh, delimiter="\t"))
    except (OSError, csv.Error):
        return []


def batches(queue: Path, now: dt.datetime) -> dict:
    out = {}
    for r in _tsv(queue / "handoffs" / "sent.tsv"):
        if len(r) < 6:
            continue
        when = parse_sent(r[0])
        agent = (r[2] or "").strip().lower()
        if not when or agent not in AGENTS or not r[5].startswith("http") or r[3].startswith("alt:"):
            continue
        if when < now - dt.timedelta(days=LOOKBACK_D):
            continue
        # jobbet Dec 4 2026: LinkedIn replies/follow-ups and lane-reported skips are not ATS applications.
        # T-ingrid-followup-t2001u (5 LinkedIn rows) was judged 0/5 ATS-confirmed and shrank Instinct to 2 per batch.
        try:
            from apply_receipt_reconcile import is_application_handoff
            if not is_application_handoff(r[5], r[4], r[6] if len(r) > 6 else ""):
                continue
        except ImportError:
            pass
        b = out.setdefault(r[1], {"batch": r[1], "agent": agent, "sent_at": when, "rows": []})
        b["sent_at"] = min(b["sent_at"], when)
        if not any(x["url"] == r[5] for x in b["rows"]):
            b["rows"].append({"company": r[3], "role": r[4], "url": r[5]})
    return out


def fetch_mail(queue: Path) -> list:
    import gmail_read
    res = gmail_read.read_gmail(GMAIL_QUERY, queue=queue, key="ats")
    if not res.get("ok"):
        raise RuntimeError(str(res.get("error") or res)[:200])
    qres = (res.get("results") or {}).get("ats") or {}
    if qres.get("error") or qres.get("complete") is False:
        # 09:00 ET Nov 26: a closed browser returned ok with 0 rows; judging on that would pause every agent
        raise RuntimeError("gmail read incomplete: " + str(qres.get("error") or "complete=false")[:160])
    return qres.get("rows") or []


def parse_done_report(text: str, sent_rows: list) -> dict:
    """Map a DONE reply onto the sent rows. Agent-reported skips are skips, not failed confirmations."""
    text = text or ""
    skip_map = {}
    for row in parse_done_skips(text):
        key = _company_key(row.get("company") or "")
        if key:
            skip_map[key] = row
    roles = []
    for sent in sent_rows or []:
        company = sent.get("company") or ""
        key = _company_key(company)
        item = {"company": company, "role": sent.get("role") or "", "url": sent.get("url") or "",
                "status": "unknown", "reason": ""}
        if key and key in skip_map:
            sk = skip_map[key]
            item["status"] = "skipped"
            item["reason"] = sk.get("variant") or sk.get("line") or "skipped"
        elif company and re.search(r"\bsubmitted\b.{0,80}" + re.escape(company), text, re.I):
            item["status"] = "submitted"
            item["reason"] = "agent reported submitted"
        elif company and re.search(re.escape(company) + r".{0,80}\bsubmitted\b", text, re.I):
            item["status"] = "submitted"
            item["reason"] = "agent reported submitted"
        roles.append(item)
    nothing = bool(re.search(
        r"(?i)nothing (was )?(entered or )?submitted|\b0 submitted\b|all(?: \d+)? skipped", text))
    if nothing:
        for item in roles:
            if item["status"] == "unknown":
                item["status"] = "skipped"
                item["reason"] = item["reason"] or "agent reported nothing submitted"
    submitted = sum(1 for r in roles if r["status"] == "submitted")
    skipped = sum(1 for r in roles if r["status"] == "skipped")
    return {"roles": roles, "submitted": submitted, "skipped": skipped,
            "unknown": sum(1 for r in roles if r["status"] == "unknown")}


def judge(bs: dict, mail: list, now: dt.datetime, dones: dict | None = None) -> tuple:
    """Pure: (records, confirmations). A batch is judged once it is WAIT_H old.

    Agent-reported skips are removed from the confirmation denominator so a batch of
    policy skips is not treated as a failed confirmation rate.
    """
    recs, confs = [], []
    used = set()
    dones = dones or {}
    for b in sorted(bs.values(), key=lambda x: x["sent_at"]):
        due = now - b["sent_at"] >= dt.timedelta(hours=WAIT_H)
        report = parse_done_report(dones.get(b["batch"]) or "", b["rows"]) if b["batch"] in dones else None
        skip_keys = {_company_key(r["company"]) for r in (report["roles"] if report else []) if r["status"] == "skipped"}
        n_ok = 0
        for row in b["rows"]:
            if _company_key(row["company"]) in skip_keys:
                continue
            toks = company_tokens(row["company"], row["url"])
            for m in mail:
                mid = m.get("id") or ""
                when = parse_gmail_date(m.get("date") or "", now)
                if mid in used or (when and when < b["sent_at"] - dt.timedelta(minutes=5)):
                    continue
                if toks and matches(toks, m):
                    used.add(mid)
                    n_ok += 1
                    confs.append({"confirmed_at": (when or now).strftime("%Y-%m-%d %H:%M"), "task": b["batch"],
                                  "agent": b["agent"], "company": row["company"], "role": row["role"], "url": row["url"],
                                  "gmail_id": mid, "subject": (m.get("subject") or "")[:120]})
                    break
        n = len(b["rows"])
        n_skip = report["skipped"] if report else 0
        if report:
            n_sub = report["submitted"]
            if report["unknown"] and not report["submitted"] and report["skipped"] != n:
                n_sub = n - n_skip
        else:
            n_sub = n
        if report and n_sub == 0:
            ratio = 0.0
            verdict = "pending" if not due else "all-skipped"
        else:
            den = n_sub
            ratio = n_ok / den if den else 0.0
            verdict = "pending" if not due else ("ok" if ratio >= THRESHOLD else ("low" if den >= MIN_ROLES else "small"))
        recs.append({"batch": b["batch"], "agent": b["agent"], "sent_at": b["sent_at"].strftime("%Y-%m-%d %H:%M"),
                     "roles": n, "confirmed": n_ok, "ratio": round(ratio, 3), "verdict": verdict,
                     "checked_at": now.strftime("%Y-%m-%d %H:%M"),
                     "submitted": n_sub if report else "", "skipped": n_skip if report else ""})
    return recs, confs



def pause_path(queue: Path, agent: str) -> Path:
    return Path(queue) / "state" / f"handoff-pause-{agent}.json"


def tune_path(queue: Path, agent: str) -> Path:
    return Path(queue) / "state" / f"handoff-tune-{agent}.json"


TUNE_SIZE = 2  # reduced batch when ATS-confirmed share is under THRESHOLD
AGG_ROLES = 5
_SKIP_VARIANT = (
    (re.compile(r"SKIP-PHONE-NOT-ON-FILE", re.I), "phone-not-on-file"),
    (re.compile(r"SKIP-ADDRESS-OR-PHONE|SKIP-ADDRESS\b|phone required|street address", re.I), "phone-or-address"),
    (re.compile(r"not (the )?US remote|not US remote|Brazil|Porto Alegre|S[aã]o Paulo|hybrid in", re.I), "location-non-us"),
    (re.compile(r"two-applications-per-company|company cap", re.I), "company-cap"),
    (re.compile(r"required degree|degree required", re.I), "degree-required"),
    (re.compile(r"below \$170|tops out at", re.I), "pay-floor"),
    (re.compile(r"SKIP-UNVERIFIED|couldn.t verify|unverified", re.I), "unverified-answers"),
)


def parse_done_skips(text: str) -> list:
    """Pull company skip variants from an agent's DONE reply. Pure; no iMessage."""
    out = []
    for raw in (text or "").splitlines():
        line = raw.strip(" \t•-")
        line = re.sub(r"^\d+\.\s*", "", line)
        if not line:
            continue
        variant = next((v for rx, v in _SKIP_VARIANT if rx.search(line)), None)
        if not variant and not re.search(r"(?i)\bskipped\b", line):
            continue
        variant = variant or "skipped"
        m = re.match(r"(?i)SKIP-(?:ADDRESS-OR-PHONE|PHONE-NOT-ON-FILE|ADDRESS|UNVERIFIED-ANSWERS)\s+([^:,]+)", line)
        if m:
            company = m.group(1).strip()
        else:
            company = re.split(r"[,:]", line, 1)[0]
            company = re.sub(r"(?i)\s+(Senior|Staff|Principal|Lead|Full[- ]Stack|Software|Engineer).*$", "", company)
            company = re.sub(r"(?i)^(SKIP-ADDRESS-OR-PHONE|SKIP-PHONE-NOT-ON-FILE|SKIP-ADDRESS|SKIP-UNVERIFIED-ANSWERS)\s+", "", company).strip()
        company = re.sub(r"\s+", " ", company).strip(" .")
        if company and 1 < len(company) < 80:
            out.append({"company": company, "variant": variant, "line": line[:200]})
    return out


def _company_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


def migrate_pause(queue: Path, agent: str) -> None:
    """A whole-channel pause file becomes a within-channel tune (smaller batches). The channel stays open."""
    p = pause_path(queue, agent)
    if not p.exists():
        return
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    t = tune_path(queue, agent)
    if not t.exists():
        st["batch_size"] = TUNE_SIZE
        st["why"] = (st.get("why") or
                     f"{agent} ATS-confirmed share low; channel stays open at {TUNE_SIZE} apps per batch")
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_text(json.dumps(st, indent=1) + "\n", encoding="utf-8")
    try:
        p.unlink()
    except OSError:
        pass


def channel_tune(queue: Path, agent: str) -> dict:
    migrate_pause(queue, agent)
    try:
        st = json.loads(tune_path(queue, agent).read_text(encoding="utf-8"))
        st.setdefault("batch_size", TUNE_SIZE)
        return st
    except (OSError, ValueError):
        return {}


def paused(queue: Path, agent: str, now: dt.datetime | None = None) -> tuple:
    """Never pauses a whole application channel (Rodney: only tune within channels)."""
    migrate_pause(queue, agent)
    return False, ""


def batch_limit(queue: Path, agent: str, default: int) -> int:
    st = channel_tune(queue, agent)
    try:
        n = int(st.get("batch_size") or 0)
    except (TypeError, ValueError):
        n = 0
    if n > 0:
        return max(1, min(n, int(default)))
    return int(default)


def skip_companies(queue: Path, agent: str) -> set:
    st = channel_tune(queue, agent)
    return {_company_key(c) for c in (st.get("skip_companies") or []) if c}


def company_skipped(queue: Path, agent: str, company: str) -> bool:
    key = _company_key(company)
    return bool(key and key in skip_companies(queue, agent))


def decide_pauses(recs: list, now: dt.datetime) -> dict:
    """Pure: agent -> ("tune", rec) | ("clear", rec) | None. Kept name for callers.
    Low ATS-confirmed share shrinks the next batch; it never pauses the channel."""
    out = {}
    for agent in AGENTS:
        judged = [r for r in recs if r["agent"] == agent and r["verdict"] not in ("pending", "all-skipped")]
        roles = conf = 0
        group = []
        for r in reversed(judged):
            group.append(r["batch"])
            submitted = r.get("submitted")
            try:
                add = int(submitted) if submitted not in ("", None) else int(r["roles"])
            except (TypeError, ValueError):
                add = int(r["roles"])
            roles += add
            conf += int(r["confirmed"])
            if roles >= AGG_ROLES:
                break
        if roles < MIN_ROLES:
            out[agent] = None
            continue
        ratio = conf / roles
        rec = {"batch": group[0], "batches": ",".join(group), "agent": agent, "roles": roles, "confirmed": conf,
               "ratio": round(ratio, 3), "sent_at": judged[-1]["sent_at"], "batch_size": TUNE_SIZE}
        out[agent] = ("tune", rec) if ratio < THRESHOLD else ("clear", rec)
    return out


def decide_tunes(recs: list, now: dt.datetime) -> dict:
    return decide_pauses(recs, now)

def _write_tsv(path: Path, fields: list, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, delimiter="\t", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    tmp.replace(path)


def _event(queue: Path, event: str, detail: str) -> None:
    stamp = now_et().strftime("%Y-%m-%d %H:%M:%S ET")
    with (queue / "events.log").open("a", encoding="utf-8") as fh:
        fh.write(f"{stamp}\thandoff-reconcile\t{event}\t{detail}\n")


def run(queue: Path, now: dt.datetime | None = None, mail=None, dry_run: bool = False, dones=None) -> dict:
    queue = Path(queue)
    now = now or now_et()
    bs = batches(queue, now)
    if mail is None:
        mail = fetch_mail(queue)
    recs, confs = judge(bs, mail, now, dones=dones)
    out = {"at": now.strftime("%Y-%m-%d %H:%M ET"), "batches": len(recs), "mail": len(mail),
           "confirmed": len(confs), "records": recs, "actions": []}
    if dry_run:
        out["decisions"] = {a: (d[0], d[1]["batch"]) if d else None for a, d in decide_pauses(recs, now).items()}
        return out
    for agent in AGENTS:
        migrate_pause(queue, agent)
    _write_tsv(queue / "state" / "handoff-reconcile.tsv", REC_FIELDS, recs)
    cpath = queue / "state" / "external_confirmations.tsv"
    old = _dict_tsv(cpath)
    seen = {(r.get("task"), r.get("url")) for r in old}
    merged = old + [c for c in confs if (c["task"], c["url"]) not in seen]
    _write_tsv(cpath, CONF_FIELDS, merged)
    skip_from_done = {}
    for batch, text in (dones or {}).items():
        for row in parse_done_skips(text):
            skip_from_done.setdefault(batch, []).append(row)
    # Always record skip variants from DONE replies, even when the batch is all-skipped
    # (those are not failed confirmations and do not shrink the channel by themselves).
    if skip_from_done:
        by_agent = {}
        for b in bs.values():
            by_agent.setdefault(b["agent"], []).append(b["batch"])
        for agent, batches_for in by_agent.items():
            tpath = tune_path(queue, agent)
            try:
                prev = json.loads(tpath.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                prev = {}
            companies = list(prev.get("skip_companies") or [])
            variants = list(prev.get("skip_variants") or [])
            added = False
            for batch in batches_for:
                for row in skip_from_done.get(batch, []):
                    if row["company"] not in companies:
                        companies.append(row["company"])
                        added = True
                    if row["variant"] not in variants:
                        variants.append(row["variant"])
                        added = True
            if added:
                prev["skip_companies"] = companies
                prev["skip_variants"] = variants
                if not prev.get("why"):
                    prev["why"] = f"{agent} skip variants recorded from DONE replies; channel stays open"
                tpath.parent.mkdir(parents=True, exist_ok=True)
                tpath.write_text(json.dumps(prev, indent=1) + "\n", encoding="utf-8")
    try:
        import handoff_runner as _runner
        _runner.record_dones_for_queue(queue, dones or {}, bs)
    except Exception:
        pass
    for agent, d in decide_pauses(recs, now).items():
        if not d:
            continue
        kind, rec = d
        tpath = tune_path(queue, agent)
        ppath = pause_path(queue, agent)
        if ppath.exists():
            try:
                ppath.unlink()
            except OSError:
                pass
        if kind == "tune":
            try:
                prev = json.loads(tpath.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                prev = {}
            companies = list(prev.get("skip_companies") or [])
            variants = list(prev.get("skip_variants") or [])
            for batch in (rec.get("batches") or rec.get("batch") or "").split(","):
                for row in skip_from_done.get(batch.strip(), []):
                    if row["company"] not in companies:
                        companies.append(row["company"])
                    if row["variant"] not in variants:
                        variants.append(row["variant"])
            st = {**rec, "batch_size": TUNE_SIZE, "skip_companies": companies, "skip_variants": variants,
                  "tuned_at": now.isoformat(),
                  "why": (f"{agent} batch {rec['batch']}: {rec['confirmed']}/{rec['roles']} ATS-confirmed "
                          f"({rec['ratio']:.0%} < {THRESHOLD:.0%}) 2 h after send; channel stays open at "
                          f"{TUNE_SIZE} apps per batch, skipping failed variants")}
            tpath.parent.mkdir(parents=True, exist_ok=True)
            tpath.write_text(json.dumps(st, indent=1) + "\n", encoding="utf-8")
            why = st["why"]
            with (queue / "state" / "stall-alerts.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"at": now.isoformat(), "kind": "handoff-yield-tune", "agent": agent, **rec}) + "\n")
            _event(queue, "handoff-reconcile-tune", why)
            _event(queue, "stall-detector-handoff-yield-tune", why)
            out["actions"].append(("tune", agent, rec["batch"]))
        elif kind == "clear":
            if tpath.exists():
                tpath.unlink()
            _event(queue, "handoff-reconcile-clear",
                   f"{agent} batch {rec['batch']}: {rec['confirmed']}/{rec['roles']} confirmed; tune cleared")
            out["actions"].append(("clear", agent, rec["batch"]))
    return out


# --- acknowledged-owner claims (Advisor ADV-20261205-063005 S2, extends D-0072) ---------------------------------------
# One ledger, state/handoff_claims.json, keyed task|step. A route that acknowledges a handoff (box browser, Dots, Codex)
# records its handoff ID here. self_recovery.py calls reserve_retry() immediately before any relaunch: the owner check
# and the retry reservation happen under one flock, so duplicate DEAD_PID events (cooldown expiry, restart) cannot
# launch an old route over an acknowledged receiver. A stalled receiver is only replaced by reassign_stalled().
import fcntl  # noqa: E402
import time  # noqa: E402

CLAIM_STALL_MIN = 120.0


def claims_path(queue) -> Path:
    return Path(queue) / "state" / "handoff_claims.json"


def _claim_key(task: str, step: str) -> str:
    return f"{task}|{step}"


def _claims_txn(queue, fn, readonly=False):
    """Run fn(claims: dict) -> result under an exclusive lock; write back atomically. readonly: no lock, no files."""
    path = claims_path(queue)
    if readonly:
        try:
            return fn(json.loads(path.read_text()))
        except (OSError, ValueError):
            return fn({})
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path) + ".lock", "a") as lock:  # lock file only; see test for dry-run snapshot
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            claims = json.loads(path.read_text())
        except (OSError, ValueError):
            claims = {}
        before = json.dumps(claims, sort_keys=True)
        result = fn(claims)
        if json.dumps(claims, sort_keys=True) == before:
            return result  # read-only or no-op: write nothing (dry runs leave no file)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(claims, indent=1, sort_keys=True))
        tmp.replace(path)
        return result


def acknowledged_owner(queue, task: str, step: str):
    """The live claim for this task and step, or None. Read only."""
    try:
        return json.loads(claims_path(queue).read_text()).get(_claim_key(task, step))
    except (OSError, ValueError):
        return None


def ack_handoff(queue, task: str, step: str, handoff_id: str, owner: str, route: str = "", now: float | None = None) -> dict:
    """Record that `owner` acknowledged handoff `handoff_id` for this step. Idempotent; never reopens a closed step."""
    now = now or time.time()

    def fn(claims):
        k = _claim_key(task, step)
        cur = claims.get(k)
        if cur and cur.get("status") == "closed":
            return cur
        if cur and cur.get("owner") == owner and cur.get("handoff_id") == handoff_id:
            cur["at"] = now
            return cur
        claims[k] = dict(task=task, step=step, handoff_id=handoff_id, owner=owner, route=route, status="acknowledged",
                         at=now, retries=[], history=((cur or {}).get("history") or []) + [dict(at=now, event="ack", owner=owner)])
        return claims[k]
    return _claims_txn(queue, fn)


def reserve_retry(queue, task: str, step: str, handoff_id: str, receiver: str, retry_key: str,
                  now: float | None = None, stall_min: float = CLAIM_STALL_MIN, commit: bool = True) -> tuple:
    """Check the acknowledged owner and reserve this retry in one locked operation. Returns (ok, reason).
    ok=False: step closed, another owner holds it (live or stalled; stalled needs reassign_stalled), or this exact
    retry_key was already reserved (duplicate event). Same owner with a new retry_key is a legitimate next rung."""
    now = now or time.time()

    def fn(claims):
        k = _claim_key(task, step)
        cur = claims.get(k)
        if cur:
            if cur.get("status") == "closed":
                return False, "step-closed"
            if cur.get("owner") != receiver:
                stalled = now - float(cur.get("at") or 0) >= stall_min * 60
                return False, f"owned-by:{cur.get('owner')}:{cur.get('handoff_id')}" + (":stalled-needs-reassign" if stalled else "")
            if retry_key in (cur.get("retries") or []):
                return False, "already-reserved"
        if not commit:
            return True, "would-reserve"
        if not cur:
            cur = claims[k] = dict(task=task, step=step, handoff_id=handoff_id, owner=receiver, route="self_recovery",
                                   status="reserved", at=now, retries=[], history=[])
        cur["retries"].append(retry_key)
        cur["at"] = now
        cur["history"].append(dict(at=now, event="reserve", owner=receiver, retry_key=retry_key))
        return True, "reserved"
    return _claims_txn(queue, fn, readonly=not commit)


def reassign_stalled(queue, task: str, step: str, new_receiver: str, reason: str, handoff_id: str = "",
                     now: float | None = None, stall_min: float = CLAIM_STALL_MIN) -> tuple:
    """Explicit takeover of a receiver that acknowledged but went quiet for stall_min. Refuses a live claim."""
    now = now or time.time()

    def fn(claims):
        cur = claims.get(_claim_key(task, step))
        if not cur:
            return False, "no-claim"
        if cur.get("status") == "closed":
            return False, "step-closed"
        if now - float(cur.get("at") or 0) < stall_min * 60:
            return False, "owner-not-stalled"
        old = cur.get("owner")
        cur.update(owner=new_receiver, status="acknowledged", at=now, retries=[],
                   handoff_id=handoff_id or cur.get("handoff_id"))
        cur["history"].append(dict(at=now, event="reassign", from_owner=old, to_owner=new_receiver, reason=reason[:200]))
        return True, f"reassigned:{old}->{new_receiver}"
    return _claims_txn(queue, fn)


def close_step(queue, task: str, step: str, evidence: str, now: float | None = None) -> tuple:
    """Verified output closes exactly this step; other steps of the task stay open."""
    now = now or time.time()
    if not (evidence or "").strip():
        return False, "evidence-required"

    def fn(claims):
        k = _claim_key(task, step)
        cur = claims.setdefault(k, dict(task=task, step=step, handoff_id="", owner="", status="open", at=now, retries=[], history=[]))
        cur.update(status="closed", at=now, evidence=evidence[:300])
        cur["history"].append(dict(at=now, event="close"))
        return True, "closed"
    return _claims_txn(queue, fn)


def claims_main(argv) -> int:
    ap = argparse.ArgumentParser(prog="handoff_reconcile.py claim")
    ap.add_argument("--queue", default=str(QUEUE))
    sub = ap.add_subparsers(dest="cmd", required=True)
    a1 = sub.add_parser("ack"); a1.add_argument("task"); a1.add_argument("step"); a1.add_argument("handoff_id")
    a1.add_argument("owner"); a1.add_argument("--route", default="")
    a2 = sub.add_parser("reassign"); a2.add_argument("task"); a2.add_argument("step"); a2.add_argument("new_receiver")
    a2.add_argument("--reason", required=True)
    a3 = sub.add_parser("close"); a3.add_argument("task"); a3.add_argument("step"); a3.add_argument("--evidence", required=True)
    a4 = sub.add_parser("show"); a4.add_argument("task"); a4.add_argument("step")
    a = ap.parse_args(argv)
    if a.cmd == "ack":
        out = ack_handoff(a.queue, a.task, a.step, a.handoff_id, a.owner, a.route)
    elif a.cmd == "reassign":
        out = reassign_stalled(a.queue, a.task, a.step, a.new_receiver, a.reason)
    elif a.cmd == "close":
        out = close_step(a.queue, a.task, a.step, a.evidence)
    else:
        out = acknowledged_owner(a.queue, a.task, a.step)
    print(json.dumps(out, default=str))
    return 0


def main(argv=None) -> int:
    if (argv if argv is not None else sys.argv[1:])[:1] == ["claim"]:
        return claims_main((argv if argv is not None else sys.argv[1:])[1:])
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(QUEUE))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    q = Path(a.queue)
    if any((q / f).exists() for f in ("PAUSED", "MEETING_PAUSE")):
        print(json.dumps({"skip": "paused"}))
        return 0
    try:
        res = run(q, dry_run=a.dry_run)
    except Exception as error:  # noqa: BLE001
        print(json.dumps({"error": f"{type(error).__name__}: {error}"[:300]}))
        return 1
    print(json.dumps({k: v for k, v in res.items() if k != "records"}, default=str))
    for r in res["records"][-12:]:
        print("\t".join(str(r[k]) for k in REC_FIELDS))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
