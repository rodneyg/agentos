#!/usr/bin/env python3
"""Per-source liveness for the completeness audit (COS-224, Rodney t1816u, Dec 1 2026).

Every monitored channel (gmail, linkedin, imessage, slack, x_dm) keeps a last-successful-live-read
timestamp and a status in state/source-freshness.json. Missing, empty, failing or stale data is
NEVER treated as zero obligations: each produces a finding. A stale or failing source triggers its
recovery path automatically, after a Reflexion lesson lookup, with bounded retries (MAX_RECOVERIES
per RECOVERY_WINDOW_H, at least RECOVERY_GAP_H apart). Exhausted retries escalate.

slack and x_dm are read only through Grok Bot's connectors, so their heartbeat comes from
`source_freshness.py record --source slack --status ok --detail "..."` after a live read.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
TOOLS = Path(__file__).resolve().parent
STATE_REL = "state/source-freshness.json"
SOURCES = ("gmail", "linkedin", "imessage", "slack", "x_dm")
FRESH_H = {"gmail": 6, "linkedin": 48, "imessage": 24, "slack": 24, "x_dm": 24}
MAX_RECOVERIES = 3
RECOVERY_WINDOW_H = 24
RECOVERY_GAP_H = 2
CHAT_DB = Path.home() / "Library" / "Messages" / "chat.db"


def _stamp(ts: float | None) -> str:
    return dt.datetime.fromtimestamp(ts, ET).strftime("%Y-%m-%d %H:%M ET") if ts else ""


def load(q: Path) -> dict:
    try:
        d = json.loads((Path(q) / STATE_REL).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save(q: Path, st: dict) -> None:
    p = Path(q) / STATE_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1, sort_keys=True))
    os.replace(tmp, p)


def record(q: Path, source: str, status: str, detail: str = "", items: int | None = None,
           data_ts: float | None = None, now: float | None = None) -> dict:
    """Record one live read attempt. status ok|empty|failed."""
    now = time.time() if now is None else now
    st = load(q)
    e = st.setdefault(source, {})
    e["last_attempt_ts"] = now
    e["last_attempt_et"] = _stamp(now)
    e["status"] = status
    e["detail"] = str(detail)[:300]
    if items is not None:
        e["items"] = items
    if data_ts:
        e["newest_data_ts"] = data_ts
        e["newest_data_et"] = _stamp(data_ts)
    if status == "ok":
        e["last_success_ts"] = now
        e["last_success_et"] = _stamp(now)
        e["consecutive_failures"] = 0
    else:
        e["consecutive_failures"] = int(e.get("consecutive_failures", 0)) + 1
    save(q, st)
    return e


# ------------------------------------------------------------------ probes (live reads on the Mini)
def probe_gmail(q: Path, now: float) -> tuple[str, str, int | None, float | None]:
    p = Path(q) / "funnels" / "inputs" / "gmail-days.json"
    try:
        data = json.loads(p.read_text())
    except (OSError, ValueError) as exc:
        return "failed", f"gmail-days.json unreadable: {type(exc).__name__}", None, None
    newest, rows = None, 0
    for day in (data.get("days") or {}).values():
        for kind in ("inbound", "sent"):
            ent = (day or {}).get(kind) or {}
            rows += len(ent.get("rows") or ent.get("messages") or [])
            try:
                t = dt.datetime.fromisoformat(str(ent.get("fetched_at") or "")).timestamp()
            except ValueError:
                continue
            newest = t if newest is None or t > newest else newest
    if newest is None:
        return "empty", "gmail-days.json has no fetched_at stamps", rows, None
    return "ok", f"gmail-days.json fetched {_stamp(newest)}", rows, newest


def probe_linkedin(q: Path, now: float) -> tuple[str, str, int | None, float | None]:
    sys.path.insert(0, str(TOOLS))
    try:
        import linkedin_reply_sla as li
        info = li.linkedin_freshness(Path(q), dt.datetime.fromtimestamp(now, ET))
    except Exception as exc:  # noqa: BLE001
        return "failed", f"linkedin_freshness error {type(exc).__name__}: {exc}", None, None
    if not info.get("newest_read"):
        return "empty", "no LinkedIn rows in opportunities-seen.tsv", 0, None
    t = dt.datetime.strptime(info["newest_read"].replace(" ET", ""), "%Y-%m-%d %H:%M").replace(tzinfo=ET).timestamp()
    return "ok", f"newest LinkedIn inbox read {info['newest_read']}", None, t


def last_audited_read(q: Path, now: float) -> float | None:
    """Time of the newest successful chat.db read in fda-audit.log (imsg-read.sh / imsg_read.py run by a process
    macOS permits, e.g. WatchdogRunner). Proves the store was readable then, not that every thread was reviewed.
    Future stamps and failed reads do not count."""
    newest = None
    try:
        lines = (Path(q) / "fda-audit.log").read_text(errors="replace").splitlines()[-2000:]
    except OSError:
        return None
    for line in lines:
        f = line.split("\t")
        if len(f) < 4 or f[1] not in ("imsg-read.sh", "imsg_read.py") or f[2] != "read-only" \
                or not f[3].endswith("status=ok"):
            continue
        try:
            t = dt.datetime.strptime(f[0], "%Y-%m-%d %H:%M:%S ET").replace(tzinfo=ET).timestamp()
        except ValueError:
            continue
        if t <= now and (newest is None or t > newest):
            newest = t
    return newest


def probe_imessage(q: Path, now: float, db: Path | None = None) -> tuple[str, str, int | None, float | None]:
    db = Path(db or os.environ.get("SOURCE_FRESHNESS_CHAT_DB") or CHAT_DB)
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
        row = con.execute("select count(*), max(date) from message").fetchone()
        con.close()
    except sqlite3.Error as exc:
        if "authorization denied" in str(exc):  # macOS privacy denies THIS process only (launchd python)
            t = last_audited_read(q, now)
            if t:
                return ("ok", f"this process is denied chat.db ({exc}); last successful read by a permitted "
                              f"Mini process per fda-audit.log {_stamp(t)}", None, t)
        return "failed", f"chat.db read failed: {exc}", None, None
    n, mx = row or (0, None)
    if not n or not mx:
        return "empty", "chat.db has no messages", 0, None
    t = mx / 1e9 + 978307200 if mx > 1e12 else mx + 978307200
    return "ok", f"chat.db newest message {_stamp(t)}", n, t


PROBES = {"gmail": probe_gmail, "linkedin": probe_linkedin, "imessage": probe_imessage}


def _recover_cmd(q: Path, source: str) -> list[str] | None:
    q = Path(q)
    real = q.resolve() == (Path.home() / "agent-queue").resolve()
    if source == "gmail":
        if not (q / "tools" / "econ_refresh.py").exists():
            return ["missing-recovery-script", "econ_refresh.py"]
        return ["/usr/bin/python3", str(q / "tools" / "econ_refresh.py"), "--sources", "gmail", "--no-recompute"]
    if source == "linkedin":
        if not (q / "tools" / "launch_opportunity_sweep.sh").exists():
            return ["missing-recovery-script", "launch_opportunity_sweep.sh"]
        return ["/bin/bash", str(q / "tools" / "launch_opportunity_sweep.sh")]
    if source == "imessage":
        if not real:
            return ["missing-recovery-script", "Messages relaunch only runs for the live queue"]
        return ["/usr/bin/open", "-g", "-a", "Messages"]
    return None  # slack / x_dm: only Grok Bot's connectors can read them


def lesson_lookup(q: Path, source: str) -> list[str]:
    try:
        sys.path.insert(0, str(TOOLS))
        import postmortem
        hits = postmortem.retrieve(f"{source} source stale live read freshness monitoring", queue=Path(q), limit=3)
        return [str(h.get("id") or "") + ": " + str(h.get("generalized_rule") or h.get("lesson") or "")[:160] for h in hits]
    except Exception as exc:  # noqa: BLE001
        return [f"lesson lookup failed: {type(exc).__name__}"]


def recover(q: Path, source: str, now: float, runner=None) -> dict:
    """Bounded recovery: at most MAX_RECOVERIES per window, RECOVERY_GAP_H apart."""
    st = load(q)
    e = st.setdefault(source, {})
    hist = [t for t in e.get("recoveries", []) if now - t < RECOVERY_WINDOW_H * 3600]
    if len(hist) >= MAX_RECOVERIES:
        return {"action": "exhausted", "attempts": len(hist)}
    if hist and now - max(hist) < RECOVERY_GAP_H * 3600:
        return {"action": "backoff", "next_after": _stamp(max(hist) + RECOVERY_GAP_H * 3600), "attempts": len(hist)}
    lessons = lesson_lookup(q, source)
    cmd = _recover_cmd(q, source)
    if cmd is None:
        res = {"action": "needs-connector-read", "lessons": lessons,
               "how": f"Grok Bot reads {source} live through its connector, then runs source_freshness.py record"}
        launched = False
    elif cmd[0] == "missing-recovery-script":
        res = {"action": "launch-failed", "error": f"recovery path missing: {cmd[1]}", "lessons": lessons}
        launched = False
    else:
        launched = True
        try:
            (runner or (lambda c: subprocess.Popen(c, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                    start_new_session=True)))(cmd)
            res = {"action": "launched", "cmd": " ".join(cmd[:3]), "lessons": lessons}
        except Exception as exc:  # noqa: BLE001
            res = {"action": "launch-failed", "error": f"{type(exc).__name__}: {exc}", "lessons": lessons}
    hist.append(now)
    st = load(q)
    e = st.setdefault(source, {})
    e["recoveries"] = hist
    e["last_recovery"] = {**res, "at": _stamp(now), "launched": launched}
    save(q, st)
    return res


def check(q: Path, now: float | None = None, recover_stale: bool = True, runner=None) -> list[dict]:
    """Probe local sources, then evaluate every source. Returns one row per source:
    source, status (fresh|stale|failed|empty|unknown), last_success_et, age_h, finding (bool), recovery."""
    now = time.time() if now is None else now
    for src, fn in PROBES.items():
        try:
            status, detail, items, data_ts = fn(q, now)
        except Exception as exc:  # noqa: BLE001
            status, detail, items, data_ts = "failed", f"probe crashed {type(exc).__name__}: {exc}", None, None
        # gmail/linkedin (and imessage when this process is denied): the probe reads a live-read artifact written by
        # another process; its data stamp IS the last live read. A direct chat.db read has an item count.
        if status == "ok" and data_ts and (src in ("gmail", "linkedin") or (src == "imessage" and items is None)):
            st = load(q)
            e = st.setdefault(src, {})
            e.update(status="ok", detail=detail, last_attempt_ts=now, last_attempt_et=_stamp(now),
                     last_success_ts=data_ts, last_success_et=_stamp(data_ts), newest_data_ts=data_ts,
                     newest_data_et=_stamp(data_ts), consecutive_failures=0)
            if items is not None:
                e["items"] = items
            save(q, st)
        else:
            record(q, src, status, detail, items, data_ts, now)
    st = load(q)
    rows = []
    for src in SOURCES:
        e = st.get(src) or {}
        last = e.get("last_success_ts")
        age = None if not last else round((now - float(last)) / 3600, 1)
        raw = e.get("status")
        if not e:
            status = "unknown"
        elif raw in ("failed", "empty"):
            status = raw
        elif age is None or age > FRESH_H[src]:
            status = "stale"
        else:
            status = "fresh"
        row = {"source": src, "status": status, "last_success_et": e.get("last_success_et", ""), "age_h": age,
               "fresh_limit_h": FRESH_H[src], "detail": e.get("detail", ""), "finding": status != "fresh",
               "consecutive_failures": e.get("consecutive_failures", 0)}
        if status != "fresh" and recover_stale:
            row["recovery"] = recover(q, src, now, runner=runner)
        rows.append(row)
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="per-source live-read freshness")
    ap.add_argument("--queue", default=os.environ.get("AGENT_QUEUE", str(Path.home() / "agent-queue")))
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--source", required=True, choices=SOURCES)
    r.add_argument("--status", required=True, choices=("ok", "empty", "failed"))
    r.add_argument("--detail", default="")
    r.add_argument("--items", type=int)
    c = sub.add_parser("check")
    c.add_argument("--no-recover", action="store_true")
    a = ap.parse_args(argv)
    q = Path(a.queue)
    if a.cmd == "record":
        print(json.dumps(record(q, a.source, a.status, a.detail, a.items), indent=1, default=str))
        return 0
    rows = check(q, recover_stale=not a.no_recover)
    print(json.dumps(rows, indent=1, default=str))
    return 0 if all(not r["finding"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
