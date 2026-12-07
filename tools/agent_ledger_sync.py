#!/usr/bin/env python3
"""Agent ledger: one SQLite file for delegations, decisions, lessons and agent usage.

Decision (Rodney, Dec 4 2026, about 7:56 PM ET): SQLite on the Mini, not Postgres or Supabase, for now.
Reasons: one writer on one machine; no extra server load on an overloaded Mini; zero cost; no new cloud
credential (least privilege). Migrate to the Supabase free tier when a second machine or the phone remote
must write.

Name note: tools/ledger_sync.py already exists (T-355 PR mapping refresher, unrelated), so this tool is
tools/agent_ledger_sync.py and never overwrites it.

Idempotent: every row is keyed by a content hash or a natural key, so re-running adds nothing new.
Read only on every source file. Writes only state/agent_ledger.db. No secrets are read or stored.
Timestamps are ISO 8601 with the ET offset. Where an agent has no usage source nothing is invented; the
`gaps` command lists them.

  agent_ledger_sync.py sync     ingest everything, print row counts (default)
  agent_ledger_sync.py counts   row counts only
  agent_ledger_sync.py gaps     agents with no usage rows, with the reason
"""
import csv
import glob
import hashlib
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

Q = Path(os.environ.get("AQ_QUEUE", Path(__file__).resolve().parents[1]))
ET = ZoneInfo("America/Detroit")
DB = Q / "state" / "agent_ledger.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS delegations(
  row_hash TEXT PRIMARY KEY, id TEXT, rev INTEGER, date_et TEXT, ts_iso TEXT, task TEXT, task_type TEXT, bot TEXT,
  tool TEXT, outcome TEXT, failure_reason TEXT, learned TEXT, delegated_by TEXT, evidence TEXT, recorded_at TEXT,
  recorded_iso TEXT);
CREATE INDEX IF NOT EXISTS ix_deleg_id ON delegations(id, rev);
CREATE TABLE IF NOT EXISTS decisions(
  row_hash TEXT PRIMARY KEY, date_et TEXT, ts_iso TEXT, bot TEXT, decision TEXT, why TEXT, undo TEXT);
CREATE TABLE IF NOT EXISTS lessons(
  row_hash TEXT PRIMARY KEY, lid TEXT, rev INTEGER, recorded_at TEXT, recorded_iso TEXT, occurred_at TEXT,
  occurred_iso TEXT, title TEXT, area TEXT, delegation_id TEXT, root_cause TEXT, new_fix TEXT, confidence TEXT,
  verify_status TEXT, verify_result TEXT, written_by TEXT);
CREATE INDEX IF NOT EXISTS ix_lessons ON lessons(lid, rev);
CREATE TABLE IF NOT EXISTS usage(
  agent TEXT NOT NULL, metric TEXT NOT NULL, ts_iso TEXT NOT NULL, source TEXT NOT NULL, day TEXT NOT NULL,
  value REAL, unit TEXT, detail TEXT,
  PRIMARY KEY(agent, metric, ts_iso, source));
CREATE INDEX IF NOT EXISTS ix_usage_day ON usage(day, agent);
CREATE TABLE IF NOT EXISTS sync_meta(key TEXT PRIMARY KEY, value TEXT);
CREATE VIEW IF NOT EXISTS delegations_current AS
  SELECT d.* FROM delegations d JOIN (SELECT id, MAX(rev) r FROM delegations GROUP BY id) m
  ON d.id=m.id AND d.rev=m.r GROUP BY d.id;
CREATE VIEW IF NOT EXISTS lessons_current AS
  SELECT l.* FROM lessons l JOIN (SELECT lid, MAX(rev) r FROM lessons GROUP BY lid) m
  ON l.lid=m.lid AND l.rev=m.r GROUP BY l.lid;
"""


def h(*parts):
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).hexdigest()[:32]


def iso(s):
    """'2026-12-04 17:08', '2026-12-04 17:15 ET', '2026-12-04T19:54:31-05:00', '2026-11-24 21:08:15 ET' -> ET ISO."""
    if not s:
        return None
    s = str(s).strip().replace(" ET", "").replace(" EST", "").replace(" EDT", "")
    try:
        if re.search(r"[+-]\d\d:\d\d$", s) or s.endswith("Z"):
            dt = datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(ET)
        else:
            s2 = s.replace("T", " ")
            fmt = "%Y-%m-%d %H:%M:%S" if s2.count(":") == 2 else "%Y-%m-%d %H:%M"
            dt = datetime.strptime(s2, fmt).replace(tzinfo=ET)
        return dt.isoformat(timespec="seconds")
    except Exception:
        return None


def epoch_iso(e):
    return datetime.fromtimestamp(float(e), ET).isoformat(timespec="seconds")


def tsv(path):
    p = Q / path
    if not p.exists():
        return []
    with p.open(newline="", encoding="utf-8", errors="replace") as f:
        return list(csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE))


def day_of(ts):
    return ts[:10] if ts else None


def put_usage(cur, agent, metric, ts, source, value, unit="", detail=""):
    if not ts:
        return 0
    cur.execute("INSERT OR REPLACE INTO usage VALUES(?,?,?,?,?,?,?,?)",
                (agent, metric, ts, source, day_of(ts), value, unit, detail[:200]))
    return 1


def ingest_delegations(cur):
    for r in tsv("state/delegation_log.tsv"):
        if not r.get("id"):
            continue
        try:
            rev = int(r.get("rev") or 1)
        except ValueError:
            rev = 1
        cur.execute("INSERT OR IGNORE INTO delegations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            h(*[r.get(k) for k in ("id", "rev", "recorded_at", "outcome", "task")]), r["id"], rev, r.get("date_et"),
            iso(r.get("date_et")), r.get("task"), r.get("task_type"), r.get("bot"), r.get("tool"), r.get("outcome"),
            r.get("failure_reason"), r.get("learned"), r.get("delegated_by"), r.get("evidence"),
            r.get("recorded_at"), iso(r.get("recorded_at"))))


def ingest_decisions(cur):
    for r in tsv("state/decision_log.tsv"):
        if not r.get("decision"):
            continue
        cur.execute("INSERT OR IGNORE INTO decisions VALUES(?,?,?,?,?,?,?)", (
            h(r.get("date_et"), r.get("bot"), r.get("decision")), r.get("date_et"), iso(r.get("date_et")),
            r.get("bot"), r.get("decision"), r.get("why"), r.get("undo")))


def ingest_lessons(cur):
    for r in tsv("state/learning_log.tsv"):
        if not r.get("lid"):
            continue
        try:
            rev = int(r.get("rev") or 1)
        except ValueError:
            rev = 1
        cur.execute("INSERT OR IGNORE INTO lessons VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            h(r.get("lid"), r.get("rev"), r.get("recorded_at")), r["lid"], rev, r.get("recorded_at"),
            iso(r.get("recorded_at")), r.get("occurred_at"), iso(r.get("occurred_at")), r.get("title"), r.get("area"),
            r.get("delegation_id"), r.get("root_cause"), r.get("new_fix"), r.get("confidence"),
            r.get("verify_status"), r.get("verify_result"), r.get("written_by")))


def jload(path):
    try:
        return json.loads((Q / path).read_text())
    except Exception:
        return None


def mtime_iso(path):
    try:
        return epoch_iso((Q / path).stat().st_mtime)
    except OSError:
        return None


def ingest_usage(cur):
    n = {}

    def add(agent, k):
        n[agent] = n.get(agent, 0) + k

    # Claude: subscription meter snapshots (taken when the pacer polls) and Mini launches/throttles.
    d = jload("state/claude-usage-latest.json")
    ts = mtime_iso("state/claude-usage-latest.json")
    if d and ts:
        p = d.get("parsed", {})
        for m in ("session_pct", "week_pct"):
            if isinstance(p.get(m), (int, float)):
                add("Claude", put_usage(cur, "Claude", m, ts, "claude-usage-latest.json", p[m], "percent"))
    d = jload("state/CLAUDE_PACER.json")
    if d:
        ts = iso(d.get("now_et")) or mtime_iso("state/CLAUDE_PACER.json")
        add("Claude", put_usage(cur, "Claude", "weekly_pct", ts, "CLAUDE_PACER.json", d.get("weekly_pct"), "percent",
                                f"position={d.get('position')} throttle={d.get('throttle')}"))
    p = Q / "dispatch/claude-launches.tsv"
    if p.exists():
        for line in p.read_text(errors="replace").splitlines():
            f = line.split("\t")
            ts = iso(f[0]) if f else None
            if ts:
                add("Claude", put_usage(cur, "Claude", "launch", ts, "claude-launches.tsv", 1, "launch", f[1] if len(f) > 1 else ""))
    p = Q / "dispatch/claude-throttle.tsv"
    if p.exists():
        for line in p.read_text(errors="replace").splitlines():
            f = line.split("\t")
            ts = iso(f[0]) if f else None
            if ts:
                add("Claude", put_usage(cur, "Claude", "throttle", ts, "claude-throttle.tsv", 1, "event", (f[-1] if f else "")))

    # Codex on the Mini: launches (the dispatcher's own record), weekly rate-limit meter, capacity caps.
    p = Q / "dispatch/codex-launches.tsv"
    if p.exists():
        for line in p.read_text(errors="replace").splitlines():
            f = line.split("\t")
            ts = iso(f[0]) if f else None
            if ts:
                add("Codex", put_usage(cur, "Codex", "launch", ts, "codex-launches.tsv", 1, "launch", f[1] if len(f) > 1 else ""))
    d = jload("state/codex-rate-limits.json")
    if d and isinstance(d.get("primary"), dict):
        ts = epoch_iso(d["_seen_mtime"]) if d.get("_seen_mtime") else mtime_iso("state/codex-rate-limits.json")
        add("Codex", put_usage(cur, "Codex", "weekly_pct", ts, "codex-rate-limits.json", d["primary"].get("used_percent"), "percent"))
    cs = {}
    p = Q / "dispatch/capacity.state"
    if p.exists():
        for line in p.read_text().splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                cs[k.strip()] = v.strip()
    ts = iso((cs.get("UPDATED") or "").replace(" ET", ""))
    if ts:
        for k, agent in (("HEADLESS_CAP", "Codex"), ("CLOUD_CAP", "Codex Cloud")):
            try:
                add(agent, put_usage(cur, agent, "slot_cap", ts, "capacity.state", float(cs[k]), "slots"))
            except (KeyError, ValueError):
                pass

    # Codex Cloud: runs started per day.
    d = jload("dispatch/cloud-fill-state.json")
    if d and isinstance(d.get("by_day"), dict):
        for day, v in d["by_day"].items():
            add("Codex Cloud", put_usage(cur, "Codex Cloud", "cloud_runs_started", f"{day}T00:00:00-05:00", "cloud-fill-state.json", v, "runs"))

    # Grok Bot (Cursor plan meter) and its heartbeats.
    p = Q / "state/grok_usage.csv"
    if p.exists():
        with p.open(newline="") as f:
            for r in csv.DictReader(f):
                ts = iso(r.get("ts_et"))
                try:
                    add("Grok Bot", put_usage(cur, "Grok Bot", "weekly_pct", ts, "grok_usage.csv", float(r["weekly_pct"]), "percent"))
                except (TypeError, ValueError):
                    pass
    p = Q / "state/grok_heartbeats.tsv"
    if p.exists():
        for line in p.read_text(errors="replace").splitlines():
            f = line.split("\t")
            ts = iso(f[0]) if f else None
            if ts:
                add("Grok Bot", put_usage(cur, "Grok Bot", "heartbeat", ts, "grok_heartbeats.tsv", 1, "beat", " ".join(f[1:])))

    # Gemini: one pid file per launched job under gemini/ (mtime is the launch time); last-launch stamp.
    for pf in glob.glob(str(Q / "gemini/*.pid")):
        ts = epoch_iso(os.stat(pf).st_mtime)
        add("Gemini", put_usage(cur, "Gemini", "launch", ts, "gemini/*.pid", 1, "launch", os.path.basename(pf)[:80]))

    # ChatGPT and the Claude fallback: advisor loop provider events (answered rows carry the backend).
    for r in tsv("state/advisor/provider_events.tsv"):
        if r.get("event") != "answered":
            continue
        ts = iso(r.get("at"))
        agent = "ChatGPT" if (r.get("backend") or "").startswith("chatgpt") else "Claude"
        tok = re.search(r'tokens_used\D+(\d+)', r.get("detail") or "")
        add(agent, put_usage(cur, agent, "advisor_answers", ts, "advisor/provider_events.tsv", 1, "answer", f"{r.get('backend')} {r.get('model')}"))
        if tok:
            add(agent, put_usage(cur, agent, "advisor_tokens", ts, "advisor/provider_events.tsv", float(tok.group(1)), "tokens"))
    return n


def counts(cur):
    out = {}
    for t in ("delegations", "decisions", "lessons", "usage"):
        out[t] = cur.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    out["delegations_current"] = cur.execute("SELECT COUNT(*) FROM delegations_current").fetchone()[0]
    out["lessons_current"] = cur.execute("SELECT COUNT(*) FROM lessons_current").fetchone()[0]
    return out


KNOWN_AGENTS = {
    "Claude": None, "Codex": None, "Codex Cloud": None, "Grok Bot": None, "Gemini": None, "ChatGPT": None,
    "Muse": "no usage log; Muse runs as screen tickets under Codex and only the delegation log records it",
    "Instinct": "no usage log; only handoff batches (state/handoff-tune-instinct.json) and delegation rows",
    "Security bot": "no usage log on the Mini; only delegation rows",
    "Mini Ops": "no usage log; only delegation rows",
    "Chief of Staff": "covered by Grok Bot usage (same Cursor plan); no separate meter",
    "Feeder": "no usage log; launchd job work-feeder, no usage meter",
}


def gaps(cur):
    have = {r[0]: r[1] for r in cur.execute("SELECT agent, COUNT(*) FROM usage GROUP BY agent")}
    return {a: (have.get(a, 0), why) for a, why in KNOWN_AGENTS.items()}


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "sync"
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB, timeout=30)
    cur = con.cursor()
    cur.executescript(SCHEMA)
    if cmd == "sync":
        ingest_delegations(cur)
        ingest_decisions(cur)
        ingest_lessons(cur)
        ingest_usage(cur)
        cur.execute("INSERT OR REPLACE INTO sync_meta VALUES('last_sync_et', ?)",
                    (datetime.now(ET).isoformat(timespec="seconds"),))
        con.commit()
    if cmd in ("sync", "counts"):
        print(json.dumps(counts(cur)))
    if cmd in ("sync", "gaps"):
        for a, (n, why) in gaps(cur).items():
            print(f"{a}: {n} usage rows" + (f"  GAP: {why}" if n == 0 else ""))
    con.close()


if __name__ == "__main__":
    main()
