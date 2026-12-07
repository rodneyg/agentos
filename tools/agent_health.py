#!/usr/bin/env python3
"""Unified agent health collector (Rodney voice, Dec 4 2026 7:51 PM ET). Read-only on every source.

One row per agent: status (green/yellow/red/unknown), queue depth, current task, last success, last error,
uptime or last seen, flags. Writes state/agent_health.json (full, private) and
state/agent_health_public.json (sanitized for the phone app: no task titles, no free text from logs).
Doc: docs/components/AGENT_HEALTH.md.

Usage:
  agent_health.py [--queue Q] [--json] [--md] [--no-write] [--no-alert] [--no-push] [--now EPOCH]
Launchd: com.exampleowner.agentqueue.agent-health every 300 s runs it with default flags.

THRESHOLDS (documented in docs/components/AGENT_HEALTH.md; change both together):
  RED     last run failed with no success since (per agent event stream, retried-then-passed tasks do not count)
  RED     2 or more unresolved failures in the last 24 h (repeat failure)
  RED     high-volume agent (10+ runs in 24 h): 50%+ of runs failed unresolved, or last run failed and no success in 2 h
  YELLOW  high-volume agent with a failed last run or 2+ unresolved failures but under the 50% rate
  RED     a core launchd job is not loaded, a daemon has no pid, or a core job last exit status is nonzero
  RED     a running task has had no progress for more than 60 min
  YELLOW  a running task has had no progress for more than 30 min (stalled)
  YELLOW  eligible queued work with a free slot and no pickup for 2 h or more (red at 6 h)
  YELLOW  handoff rows still pending after 2 h with no update
  YELLOW  heartbeat older than 15 min (red at 45 min, the takeover threshold)
  UNKNOWN no data source exists for the agent
Never deletes, never writes outside state/, never prints secrets.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import plistlib
import re
import subprocess
import sys
import time
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/Detroit")
except Exception:  # noqa: BLE001
    ET = dt.timezone(dt.timedelta(hours=-5))

STALL_YELLOW_MIN = 30
STALL_RED_MIN = 60
QUEUE_YELLOW_MIN = 120
QUEUE_RED_MIN = 360
PENDING_YELLOW_MIN = 120
HEARTBEAT_YELLOW_MIN = 15
HEARTBEAT_RED_MIN = 45
REPEAT_FAIL_N = 2
WINDOW_H = 24
ALERT_MIN_GAP_MIN = 60
VOLUME_N = 10
RATE_RED = 0.5
STALE_SUCCESS_H = 2
LAUNCHD_PREFIX = "com.exampleowner.agentqueue."
LA_DIR = Path.home() / "Library" / "LaunchAgents"
NEEDS_RODNEY_CHANNEL_ID = "C0CMW7XT85N"

# Lane agents. lane = capacity lane in no-idle-status.json; attempt_lane = dispatch/attempts.tsv lane value.
LANE_AGENTS = [
    dict(id="codex", name="Codex (local)", lane="codex-local", attempt_lanes=["headless"], bots=["Codex"]),
    dict(id="codex-cloud", name="Codex Cloud", lane="codex-cloud", attempt_lanes=["cloud"], bots=["Codex Cloud"]),
    dict(id="claude", name="Claude Code", lane="claude", attempt_lanes=["claude"], bots=["Claude Code subagent"]),
    dict(id="gemini", name="Gemini", lane="gemini", attempt_lanes=["gemini"], bots=["Gemini"]),
    dict(id="screen", name="Screen (computer use)", lane="screen", attempt_lanes=["screen", "browser-parallel"], bots=[]),
    dict(id="muse", name="Muse", lane="muse", attempt_lanes=["muse"], bots=["Muse"], handoff=True),
    dict(id="instinct", name="Instinct", lane="instinct", attempt_lanes=["instinct"], bots=["Instinct"], handoff=True),
    dict(id="chatgpt", name="ChatGPT (Dots)", lane="dots", attempt_lanes=["dots"], bots=["ChatGPT", "Dots"], handoff=True),
]
LANE_TO_AGENT = {}
for _a in LANE_AGENTS:
    for _l in _a["attempt_lanes"]:
        LANE_TO_AGENT[_l] = _a["id"]
# Core launchd jobs: (label suffix, heartbeat file relative to queue or None, max age min or None)
MINI_OPS_JOBS = [
    ("guardian", "dispatch/capacity-guardian.state.json", 10),
    ("watchdog", None, None),
    ("operating-loop", None, None),
    ("dispatcher", None, None),
    ("health-sweep", "state/health-sweep/sweep.log.tsv", 45),
    ("self-recovery", "state/self_recovery/last_run.json", 20),
    ("stall-detector", "state/stall-detector.json", 20),
    ("operating-loop-watchdog", None, None),
]
BOT_GROUPS = {
    "mini-ops": ["Mini Ops", "Mini"],
    "cos": ["Chief of Staff", "Chief of Staff (Grok Bot)"],
    "feeder": ["Feeder"],
    "executors": ["Grok Bot executor"],
}
ATTEMPT_OK = {"VERIFIED"}
ATTEMPT_FAIL = {"VERIFY_FAILED", "RUN_FAILED", "NEEDS_ATTENTION"}

PATH_RE = re.compile(r"(/Users/[^\s,;]+|/home/[^\s,;]+|~/[^\s,;]+)")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_RE = re.compile(r"(?<![\w-])(?:\+?\d{1,2}[\s.-])?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\d)")
SECRET_RE = re.compile(r"(?i)(sk-[a-z0-9]{8,}|xox[a-z]-[\w-]+|ghp_\w+|eyJ[\w-]{10,}|bearer\s+\S+|token[=:]\S+|password[=:]\S+)")


def clean(text, n=140):
    s = str(text or "").replace("\n", " ").replace("\t", " ")
    s = SECRET_RE.sub("[redacted]", s)
    s = EMAIL_RE.sub("[email]", s)
    s = PATH_RE.sub("[path]", s)
    s = PHONE_RE.sub("[phone]", s)
    s = s.replace("\u2014", "-").replace("\u2013", "-")
    s = re.sub(r"\s+", " ", s).strip()
    return s[: n - 1] + "..." if len(s) > n else s


def et(ts):
    if not ts:
        return None
    return dt.datetime.fromtimestamp(ts, ET).strftime("%Y-%m-%d %H:%M ET")


def ago(ts, now):
    if not ts:
        return "unknown"
    m = max(0, int((now - ts) // 60))
    if m < 1:
        return "just now"
    if m < 90:
        return f"{m} min ago"
    if m < 48 * 60:
        return f"{m // 60} h ago"
    return f"{m // 1440} d ago"


def parse_local(s):
    """'YYYY-MM-DD HH:MM[:SS][ ET]' or ISO with offset -> epoch."""
    s = (s or "").strip().replace(" ET", "")
    if not s:
        return None
    try:
        if "T" in s:
            return dt.datetime.fromisoformat(s).timestamp()
        fmt = "%Y-%m-%d %H:%M:%S" if s.count(":") == 2 else "%Y-%m-%d %H:%M"
        return dt.datetime.strptime(s, fmt).replace(tzinfo=ET).timestamp()
    except (ValueError, TypeError):
        return None


def jload(p, default=None):
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return default


def tail_lines(path, n):
    try:
        size = Path(path).stat().st_size
        with open(path, "rb") as fh:
            fh.seek(max(0, size - n * 700))
            data = fh.read().decode("utf-8", "replace").splitlines()
        return data[-n:]
    except OSError:
        return []


def mtime(p):
    try:
        return Path(p).stat().st_mtime
    except OSError:
        return None


def run(cmd, timeout=15):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:  # noqa: BLE001
        return ""


def etime_text(s):
    return (s or "").strip() or "unknown"


# ---------------- sources ----------------

def launchd_state():
    out = {}
    for line in run(["launchctl", "list"]).splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and "exampleowner" in parts[2]:
            pid = None if parts[0] == "-" else int(parts[0])
            try:
                code = int(parts[1])
            except ValueError:
                code = None
            out[parts[2]] = {"pid": pid, "exit": code}
    return out


def pid_etime(pid):
    return etime_text(run(["ps", "-p", str(pid), "-o", "etime="]))


def plist_info(label):
    try:
        with open(LA_DIR / f"{label}.plist", "rb") as fh:
            d = plistlib.load(fh)
        return {"daemon": "KeepAlive" in d, "interval": d.get("StartInterval")}
    except Exception:  # noqa: BLE001
        return {"daemon": False, "interval": None}


def delegation_rows(q):
    p = q / "state" / "delegation_log.tsv"
    latest = {}
    try:
        with open(p, newline="") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                if not r.get("id") or not r["id"].startswith("D-"):
                    continue
                try:
                    rev = int(r.get("rev") or 1)
                except ValueError:
                    rev = 1
                cur = latest.get(r["id"])
                if cur is None or rev >= cur[0]:
                    latest[r["id"]] = (rev, r)
    except OSError:
        return []
    rows = []
    for _, r in latest.values():
        r["_ts"] = parse_local(r.get("recorded_at") or r.get("date_et"))
        r["_start"] = parse_local(r.get("date_et"))
        rows.append(r)
    return rows


def attempts(q, since):
    rows = []
    for line in tail_lines(q / "dispatch" / "attempts.tsv", 4000):
        f = line.split("\t")
        if len(f) < 11 or f[0] == "task_id":
            continue
        fin = parse_local(f[5])
        if not fin or fin < since:
            continue
        rows.append(dict(task=f[0].split(".")[0], key=f[1], lane=f[3], finished=fin, run=f[6], verify=f[8],
                         stage=f[9], cause=f[10]))
    return rows


def live_runs(q, now):
    runs = []
    lines = tail_lines(q / "dispatch" / "launched.tsv", 300)
    ent = []
    for line in lines:
        f = line.split("\t")
        if len(f) >= 4 and f[3].strip().isdigit():
            ent.append((f[0], f[1], f[2], int(f[3])))
    if not ent:
        return runs
    pids = sorted({e[3] for e in ent})
    ps = run(["ps", "-p", ",".join(str(p) for p in pids), "-o", "pid=,etime=,command="])
    alive = {}
    for line in ps.splitlines():
        m = re.match(r"\s*(\d+)\s+(\S+)\s+(.*)", line)
        if m:
            alive[int(m.group(1))] = (m.group(2), m.group(3))
    for key, folder, started, pid in ent:
        a = alive.get(pid)
        if not a:
            continue
        base = os.path.basename(folder.rstrip("/"))
        # PID reuse guard: the process line must name this ticket folder or its shell wrapper.
        if base not in a[1] and not re.search(r"(cloud|gemini|screen|claude|headless|codex)\.sh", a[1]):
            continue
        shell = re.search(r"/(cloud|gemini|screen|claude|headless|codex)\.sh", a[1])
        lane_file = Path(folder) / "LANE"
        try:
            lane = lane_file.read_text().strip()
        except OSError:
            lane = shell.group(1) if shell else ""
        if not lane:
            lane = "headless"
        # progress = newest mtime in the folder, one level down
        newest = mtime(folder) or 0
        try:
            with os.scandir(folder) as it:
                for e in it:
                    newest = max(newest, e.stat().st_mtime)
                    if e.is_dir():
                        try:
                            with os.scandir(e.path) as it2:
                                for e2 in it2:
                                    newest = max(newest, e2.stat().st_mtime)
                        except OSError:
                            pass
        except OSError:
            pass
        runs.append(dict(key=key, folder=base, lane=lane, started=parse_local(started), pid=pid,
                         etime=a[0], progress_ts=newest))
    return runs


def ready_counts(q):
    out = {}
    rd = q / "ready"
    try:
        entries = [e for e in os.scandir(rd) if e.is_dir() and e.name.startswith("T-")]
    except OSError:
        return out
    for e in entries:
        try:
            lane = (Path(e.path) / "LANE").read_text().strip() or "headless"
        except OSError:
            lane = "headless"
        held = (Path(e.path) / "HOLD").exists() or (Path(e.path) / "RESULT.md").exists()
        o = out.setdefault(lane, {"total": 0, "held": 0})
        o["total"] += 1
        o["held"] += 1 if held else 0
    return out


# ---------------- evaluation ----------------

class Agent:
    def __init__(self, aid, name, kind):
        self.d = dict(id=aid, name=name, kind=kind, status="green", queue_depth=None, queue_note=None,
                      current_task=None, last_success=None, last_error=None, uptime=None, last_seen=None,
                      flags=[], reasons=[], sources=[], unknown_fields=[])
        self.events = []  # (epoch, 'ok'|'fail', ref, reason)

    def flag(self, level, text):
        self.d["flags"].append({"level": level, "text": text})
        self.d["reasons"].append(text)

    def red(self, text):
        self.flag("red", text)

    def yellow(self, text):
        self.flag("yellow", text)


def eval_events(ag, now, resolved_fn):
    """Fill last_success / last_error and apply the failure rules from the event stream."""
    ev = sorted(ag.events, key=lambda e: e[0])
    oks = [e for e in ev if e[1] == "ok"]
    fails = [e for e in ev if e[1] == "fail"]
    if oks:
        t, _, ref, why = oks[-1]
        ag.d["last_success"] = {"at": et(t), "epoch": t, "ref": ref, "note": clean(why, 80)}
    if fails:
        t, _, ref, why = fails[-1]
        ag.d["last_error"] = {"at": et(t), "epoch": t, "ref": ref, "reason": clean(why, 120)}
    if not ev:
        return
    last = ev[-1]
    win = [e for e in ev if now - e[0] <= WINDOW_H * 3600]
    unresolved = [e for e in fails if now - e[0] <= WINDOW_H * 3600 and not resolved_fn(ag, e)]
    last_fail_open = last[1] == "fail" and now - last[0] <= WINDOW_H * 3600 and not resolved_fn(ag, last)
    share = (len(unresolved) / len(win)) if win else 0.0
    ag.d["failure_stats"] = {"events_24h": len(win), "unresolved_failures_24h": len(unresolved), "share": round(share, 2)}
    if len(win) >= VOLUME_N:
        # high-volume agent: one failed run among many is normal; judge by rate and by time since last success
        stale_ok = (not oks) or (now - oks[-1][0] > STALE_SUCCESS_H * 3600)
        if share >= RATE_RED or (last_fail_open and stale_ok):
            why = f"{len(unresolved)} of {len(win)} runs failed unresolved in {WINDOW_H} h"
            if stale_ok:
                why += f", no success since {ago(oks[-1][0], now) if oks else 'never in window'}"
            ag.red(f"repeat failure: {why}")
        elif last_fail_open or len(unresolved) >= REPEAT_FAIL_N:
            ag.yellow(f"elevated failures: {len(unresolved)} of {len(win)} runs unresolved in {WINDOW_H} h; last failed {ago(last[0], now)}")
        return
    if last_fail_open:
        ag.red(f"last run failed with no success since ({ago(last[0], now)}): {clean(last[3], 80)}")
    if len(unresolved) >= REPEAT_FAIL_N:
        ag.red(f"repeat failure: {len(unresolved)} unresolved failures in {WINDOW_H} h")


def collect(q, now):
    q = Path(q)
    since = now - 3 * 86400
    ld = launchd_state()
    status = jload(q / "state" / "no-idle-status.json", {}) or {}
    status_mt = mtime(q / "state" / "no-idle-status.json")
    lanes = {l["lane"]: l for l in status.get("lanes", [])}
    drows = delegation_rows(q)
    arows = attempts(q, since)
    runs = live_runs(q, now)
    rc = ready_counts(q)
    agents = {}
    gaps = []

    # task-level resolution: a failed task id with a later success on the same base id is resolved
    ok_by_task = {}
    for a in arows:
        if a["stage"] in ATTEMPT_OK:
            ok_by_task[a["task"]] = max(ok_by_task.get(a["task"], 0), a["finished"])
    for r in drows:
        if r.get("outcome") == "success" and r["_ts"]:
            ok_by_task[r["id"]] = max(ok_by_task.get(r["id"], 0), r["_ts"])

    def resolved(ag, e):
        return ok_by_task.get(e[2], 0) > e[0]

    # ---- lane agents
    for spec in LANE_AGENTS:
        ag = Agent(spec["id"], spec["name"], "lane")
        agents[spec["id"]] = ag
        ls = lanes.get(spec["lane"])
        ag.d["sources"].append("state/no-idle-status.json (lane state)")
        if ls:
            elig = int(ls.get("eligible") or 0)
            ag.d["queue_depth"] = elig
            tot = sum(rc.get(l, {}).get("total", 0) for l in spec["attempt_lanes"])
            ag.d["queue_note"] = f"{elig} eligible, {tot} in ready/ ({ls.get('live', 0)} live of cap {ls.get('cap')})"
            ag.d["lane_state"] = ls.get("state")
            if status_mt and now - status_mt > 30 * 60:
                ag.yellow(f"lane state file is {ago(status_mt, now)} old (work feeder pass stalled?)")
            if ls.get("hold"):
                ag.d["hold"] = clean(ls["hold"], 100)
            if ls.get("state") == "idle-with-work":
                idle_min = int(ls.get("idle_min") or 0)
                if idle_min * 60 >= QUEUE_RED_MIN * 60:
                    ag.red(f"stalled: {elig} eligible tickets, free slot, no pickup for {idle_min} min")
                elif idle_min >= QUEUE_YELLOW_MIN:
                    ag.yellow(f"stalled: {elig} eligible tickets, free slot, no pickup for {idle_min} min")
                elif idle_min >= 30:
                    ag.d["notes"] = ag.d.get("notes", []) + [f"work waiting {idle_min} min (auto-fill attempted by no-idle)"]
            if ls.get("hold") and elig > 0 and ls.get("state") == "held":
                ag.d["notes"] = ag.d.get("notes", []) + [f"held: {clean(ls['hold'], 90)}"]
        else:
            ag.d["unknown_fields"].append("queue_depth")
            gaps.append(f"{spec['name']}: lane '{spec['lane']}' missing from no-idle-status.json")
        # events
        for a in arows:
            if a["lane"] in spec["attempt_lanes"]:
                if a["stage"] in ATTEMPT_OK:
                    ag.events.append((a["finished"], "ok", a["task"], "verified"))
                elif a["stage"] in ATTEMPT_FAIL:
                    ag.events.append((a["finished"], "fail", a["task"], f"{a['stage']} {a['cause']}"))
        ag.d["sources"].append("dispatch/attempts.tsv")
        ag._bots = spec["bots"]
        ag._handoff = spec.get("handoff", False)

    # ---- bot-keyed agents
    for aid, name in (("mini-ops", "Mini Ops"), ("cos", "Chief of Staff"), ("feeder", "Feeder"),
                      ("executors", "Grok Bot executors")):
        ag = Agent(aid, name, "service")
        agents[aid] = ag
        ag._bots = BOT_GROUPS[aid]
        ag._handoff = True
    sec = Agent("security", "Security bot", "external")
    sec.d["status"] = "unknown"
    sec.d["unknown_fields"] = ["queue_depth", "current_task", "last_success", "last_error", "uptime"]
    sec.d["flags"].append({"level": "unknown", "text": "no heartbeat or state source on the Mini"})
    gaps.append("Security bot: lives in Grok Bot, no file, log or heartbeat on the Mini to read")
    agents["security"] = sec

    # ---- delegation rows into agents
    for ag in agents.values():
        bots = getattr(ag, "_bots", None)
        if not bots:
            continue
        mine = [r for r in drows if r.get("bot") in bots]
        pend = [r for r in mine if r.get("outcome") == "pending"]
        ag.d["sources"].append("state/delegation_log.tsv")
        ag.d["pending_handoffs"] = len(pend)
        for r in mine:
            if not r["_ts"]:
                continue
            if r.get("outcome") == "success":
                ag.events.append((r["_ts"], "ok", r["id"], r.get("task", "")))
            elif r.get("outcome") == "failed":
                ag.events.append((r["_ts"], "fail", r["id"], r.get("failure_reason") or r.get("task", "")))
        if getattr(ag, "_handoff", False) or ag.d["kind"] == "service":
            ag.d["queue_depth"] = (ag.d["queue_depth"] or 0) + len(pend)
            qn = f"{len(pend)} pending handoffs"
            ag.d["queue_note"] = (ag.d["queue_note"] + "; " if ag.d["queue_note"] else "") + qn
        old = [r for r in pend if r["_start"] and (now - r["_start"]) / 60 >= PENDING_YELLOW_MIN and int(r.get("rev") or 1) == 1]
        if old:
            o = min(old, key=lambda r: r["_start"])
            ag.yellow(f"stalled: {len(old)} handoff(s) pending 2 h+ with no update, oldest {o['id']} ({ago(o['_start'], now)})")
        if pend and not ag.d["current_task"]:
            latest = max(pend, key=lambda r: r["_start"] or 0)
            ag.d["current_task"] = {"ref": latest["id"], "title": clean(latest.get("task"), 90),
                                    "since": et(latest["_start"]), "kind": latest.get("task_type", ""), "source": "delegation_log (pending)"}

    # ---- live runs into lane agents
    for r in runs:
        aid = LANE_TO_AGENT.get(r["lane"])
        if not aid or aid not in agents:
            continue
        ag = agents[aid]
        prog_min = int((now - r["progress_ts"]) // 60) if r["progress_ts"] else None
        ag.d.setdefault("running", []).append(dict(ref=r["key"], title=clean(r["folder"], 80), started=et(r["started"]),
                                                 elapsed=r["etime"], last_progress=et(r["progress_ts"]),
                                                 no_progress_min=prog_min))
        if prog_min is not None:
            if prog_min > STALL_RED_MIN:
                ag.red(f"stalled: {r['key']} running with no progress for {prog_min} min")
            elif prog_min > STALL_YELLOW_MIN:
                ag.yellow(f"stalled: {r['key']} running with no progress for {prog_min} min")
    for ag in agents.values():
        runs_here = ag.d.get("running")
        if runs_here:
            first = runs_here[0]
            extra = f" (+{len(runs_here) - 1} more)" if len(runs_here) > 1 else ""
            ag.d["current_task"] = {"ref": first["ref"], "title": first["title"] + extra, "since": first["started"],
                                    "kind": "ticket", "source": "dispatch/launched.tsv + ps"}

    # ---- Mini Ops: launchd
    mo = agents["mini-ops"]
    mo.d["sources"] += ["launchctl list", "plist KeepAlive/StartInterval"]
    for suffix, hb, maxmin in MINI_OPS_JOBS:
        label = LAUNCHD_PREFIX + suffix
        info = plist_info(label)
        st = ld.get(label)
        if st is None:
            mo.red(f"launchd job {suffix} is not loaded")
            continue
        if info["daemon"] and st["pid"] is None:
            mo.red(f"launchd daemon {suffix} has no running pid")
        if st["exit"] not in (0, None) and st["pid"] is None:
            mo.red(f"launchd job {suffix} last exit status {st['exit']}")
        if hb and maxmin:
            m = mtime(q / hb)
            if suffix == "health-sweep":
                lines = tail_lines(q / hb, 1)
                m = parse_local(lines[0].split("\t")[0]) if lines else m
            if m and (now - m) / 60 > maxmin:
                mo.yellow(f"{suffix} heartbeat is {ago(m, now)} (expected within {maxmin} min)")
    g = ld.get(LAUNCHD_PREFIX + "guardian")
    if g and g.get("pid"):
        mo.d["uptime"] = f"guardian up {pid_etime(g['pid'])}"
    others = sorted(k.replace(LAUNCHD_PREFIX, "") for k, v in ld.items()
                    if k.startswith(LAUNCHD_PREFIX) and v["exit"] not in (0, None) and v["pid"] is None
                    and k.replace(LAUNCHD_PREFIX, "") not in [s for s, _, _ in MINI_OPS_JOBS])
    if others:
        mo.yellow(f"{len(others)} other launchd job(s) last exited nonzero: {', '.join(others[:6])}")
    sr = jload(q / "state" / "self_recovery" / "last_run.json", {}) or {}
    if sr:
        _t = parse_local(sr.get("at"))
        if _t:
            mo.d["_sr_ok"] = _t
        mo.d["notes"] = [f"self-recovery last run {sr.get('at')}: {sr.get('findings', 0)} findings, {sr.get('actions', 0)} actions"]
    loaded = [k for k in ld if k.startswith(LAUNCHD_PREFIX)]
    mo.d["queue_note"] = (mo.d["queue_note"] or "") + f"; {len(loaded)} agentqueue launchd jobs loaded"
    # unparsed ready folders
    unp = status.get("unparsed_flagged") or []
    if unp:
        mo.yellow(f"{len(unp)} unparsed ready/ folder(s) older than 30 min")

    # ---- Feeder
    fd = agents["feeder"]
    fd.d["sources"] += ["launchctl list", "logs/work_feeder.log mtime"]
    st = ld.get(LAUNCHD_PREFIX + "work-feeder")
    fm = mtime(q / "logs" / "work_feeder.log")
    if st is None:
        fd.red("launchd job work-feeder is not loaded")
    elif st["exit"] not in (0, None) and st["pid"] is None:
        fd.red(f"launchd job work-feeder last exit status {st['exit']}")
    fd.d["last_seen"] = {"at": et(fm), "epoch": fm, "note": "last log write"}
    if fm and (now - fm) / 60 > 20:
        fd.yellow(f"work feeder log last written {ago(fm, now)} (interval 4 min)")
    fd.d["uptime"] = f"last pass {ago(fm, now)}"
    fd.d["current_task"] = fd.d["current_task"] or {"ref": None, "title": "feeder pass (interval job, no long task)", "kind": "service"}

    # ---- Chief of Staff
    cs = agents["cos"]
    cs.d["sources"] += ["state/grok_heartbeats.tsv", "state/followups.tsv", "state/GROK_COORDINATOR_DOWN"]
    hb = tail_lines(q / "state" / "grok_heartbeats.tsv", 1)
    hbt = parse_local(hb[0].split("\t")[0]) if hb else None
    if hbt:
        age = (now - hbt) / 60
        cs.d["last_seen"] = {"at": et(hbt), "epoch": hbt, "note": "Grok shell heartbeat"}
        cs.d["uptime"] = f"heartbeat {ago(hbt, now)}"
        if age > HEARTBEAT_RED_MIN:
            cs.red(f"Grok heartbeat {int(age)} min old (takeover threshold {HEARTBEAT_RED_MIN} min)")
        elif age > HEARTBEAT_YELLOW_MIN:
            cs.yellow(f"Grok heartbeat {int(age)} min old")
    else:
        cs.d["unknown_fields"].append("uptime")
    down = q / "state" / "GROK_COORDINATOR_DOWN"
    if down.exists() and hbt and (mtime(down) or 0) > hbt:
        cs.yellow("GROK_COORDINATOR_DOWN flag is newer than the last heartbeat (script takeover active)")
    fups = {}
    try:
        with open(q / "state" / "followups.tsv", newline="") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                if r.get("id", "").startswith("F-"):
                    fups[r["id"]] = r
    except OSError:
        pass
    openf = [r for r in fups.values() if (r.get("status") or "") == "open"]
    over = [r for r in openf if parse_local(r.get("due_at")) and parse_local(r["due_at"]) < now]
    cs.d["notes"] = [f"{len(openf)} open follow-ups, {len(over)} overdue"]
    if over:
        cs.yellow(f"{len(over)} follow-up(s) overdue, oldest {min(over, key=lambda r: r['due_at'])['id']}")

    # ---- Muse and others: last seen when no event exists
    mu = agents["muse"]
    mm = None
    try:
        mm = max((e.stat().st_mtime for e in os.scandir(q / "muse-out")), default=None)
    except OSError:
        pass
    if mm:
        mu.d["last_seen"] = {"at": et(mm), "epoch": mm, "note": "newest file in muse-out/"}
        mu.d["sources"].append("muse-out/ mtime")

    # ---- evaluate events, finalize
    for ag in agents.values():
        if ag.d["id"] == "security":
            continue
        eval_events(ag, now, resolved)
        if ag.d["id"] == "mini-ops" and ag.d.get("_sr_ok") and not ag.d["last_success"]:
            ag.d["last_success"] = {"at": et(ag.d["_sr_ok"]), "epoch": ag.d["_sr_ok"], "ref": "self-recovery", "note": "last self-recovery pass completed"}
        ag.d.pop("_sr_ok", None)
        if not ag.events and ag.d["id"] not in ("mini-ops", "feeder"):
            ag.d["unknown_fields"].append("last_success")
        if not ag.d["last_seen"]:
            evs = [e[0] for e in ag.events]
            if evs:
                ag.d["last_seen"] = {"at": et(max(evs)), "epoch": max(evs), "note": "last recorded run"}
        if not ag.d["uptime"]:
            ls = ag.d["last_seen"]
            if ls:
                ag.d["uptime"] = f"last seen {ago(ls['epoch'], now)}"
            else:
                ag.d["uptime"] = None
                ag.d["unknown_fields"].append("uptime")
        if ag.d["current_task"] is None:
            ag.d["current_task"] = {"ref": None, "title": "idle", "kind": "idle"}
        lv = [f["level"] for f in ag.d["flags"]]
        ag.d["status"] = "red" if "red" in lv else "yellow" if "yellow" in lv else "green"
        if ag.d["id"] in ("mini-ops", "feeder", "cos") and not ag.d["sources"]:
            ag.d["status"] = "unknown"
    # no-data agents: lane agents with nothing but lane state stay green only if the lane state exists
    for spec in LANE_AGENTS:
        ag = agents[spec["id"]]
        if not ag.d["queue_depth"] and "queue_depth" in ag.d["unknown_fields"] and not ag.d["last_seen"]:
            ag.d["status"] = "unknown"
    gaps += [
        "Uptime for lane agents is last-seen from run records; no per-agent process uptime exists (Muse, Instinct, ChatGPT are browser or app agents).",
        "Instinct, Muse, ChatGPT: no success or error stream beyond delegation_log rows and dispatch/attempts.tsv; blank means no recorded runs, not health.",
        "Other Grok Bot teammates (Recon, Revenue Ops, Content Engine, Products, Privacy, Launch Lead, Burn Watch, Jobs, Time Ledger) are not readable from the Mini; not listed.",
        "Claude app and Claude Code share one lane (claude) in the queue data; they are not separated.",
    ]
    order = ["codex", "codex-cloud", "claude", "gemini", "muse", "instinct", "chatgpt", "screen",
             "security", "mini-ops", "cos", "feeder", "executors"]
    out = [agents[i].d for i in order]
    for d in out:
        d["unknown_fields"] = sorted(set(d["unknown_fields"]))
    return out, gaps


def build(q, now):
    items, gaps = collect(q, now)
    cnt = {"green": 0, "yellow": 0, "red": 0, "unknown": 0}
    for d in items:
        cnt[d["status"]] += 1
    red = [d for d in items if d["status"] == "red"]
    yel = [d for d in items if d["status"] == "yellow"]
    if not red and not yel:
        summary = "All green" if not cnt["unknown"] else f"All reporting agents green, {cnt['unknown']} unknown"
    else:
        bits = []
        if red:
            bits.append("red: " + ", ".join(d["name"] for d in red))
        if yel:
            bits.append("stalled or warning: " + ", ".join(d["name"] for d in yel))
        summary = "; ".join(bits)
    return dict(generated_at=et(now), generated_epoch=int(now), agent_count=len(items), counts=cnt,
                summary=summary, agents=items, gaps=gaps, thresholds=dict(
                    stall_yellow_min=STALL_YELLOW_MIN, stall_red_min=STALL_RED_MIN, queue_yellow_min=QUEUE_YELLOW_MIN,
                    queue_red_min=QUEUE_RED_MIN, pending_yellow_min=PENDING_YELLOW_MIN, repeat_fail_n=REPEAT_FAIL_N,
                    window_h=WINDOW_H, heartbeat_yellow_min=HEARTBEAT_YELLOW_MIN, heartbeat_red_min=HEARTBEAT_RED_MIN))


def short_ref(ref):
    """T-994841232299592121795516480538.a2 -> T-...0538 (readable aloud, still unique within a day)."""
    m = re.match(r"^(T-\d{6,})(\.\w+)*$", ref or "")
    return ("T-..." + m.group(1)[-4:]) if m else (ref or None)


def pub_text(text, n=90):
    t = re.sub(r"https?://\S+", "[link]", str(text or ""))
    t = re.sub(r"T-\d{6,}(\.\w+)*", lambda m: short_ref(m.group(0)), t)
    return clean(t, n)


def messaging_card(q=None):
    """Messaging card for the phone view: sanitized per-channel status from tools/comms_scorecard.py (no names, no subjects).
    Marked stale when the scorecard is over 45 minutes old, so a dead scorecard job shows as a problem instead of a stale green."""
    p = Path(q or Path(__file__).resolve().parents[1]) / "state" / "comms_scorecard_public.json"
    try:
        card = json.loads(p.read_text())
        age_min = (time.time() - p.stat().st_mtime) / 60.0
        card["stale"] = age_min > 45
        card["age_min"] = int(age_min)
        return card
    except (OSError, ValueError):
        return {"unavailable": True, "stale": True}


def public_view(doc):
    """Sanitized copy for the phone app: no task titles, no folder slugs, no URLs, short ticket refs only."""
    pub = {k: doc[k] for k in ("generated_at", "generated_epoch", "agent_count", "counts", "summary", "thresholds")}
    pub["agents"] = []
    for d in doc["agents"]:
        ct = d.get("current_task") or {}
        le = d.get("last_error")
        ls = d.get("last_success")
        run = d.get("running") or []
        if run:
            cur = f"ticket {short_ref(run[0]['ref'])}" + (f" and {len(run) - 1} more running" if len(run) > 1 else "")
        elif ct.get("kind") in ("idle", None):
            cur = "idle"
        elif ct.get("kind") == "service":
            cur = "feeder pass (interval job)"
        else:
            cur = f"{ct.get('ref') or 'handoff'} ({ct.get('kind') or 'work'})"
        pub["agents"].append(dict(
            id=d["id"], name=d["name"], status=d["status"], queue_depth=d["queue_depth"],
            queue_note=pub_text(d["queue_note"], 90) if d["queue_note"] else None, current_task=cur,
            last_success=({"at": ls["at"], "ref": short_ref(ls["ref"])} if ls else None),
            last_error=({"at": le["at"], "ref": short_ref(le["ref"]), "ref_full": le["ref"], "reason": pub_text(le["reason"], 70)} if le else None),
            uptime=d["uptime"], flags=[pub_text(f["text"], 110) for f in d["flags"]][:4],
            flag_levels=[f["level"] for f in d["flags"]][:4]))
    pub["gaps"] = doc["gaps"][:3]
    pub["messaging"] = messaging_card()
    return pub


def md_table(doc):
    lines = [f"Agent health, generated {doc['generated_at']}: {doc['summary']}", "",
             "| Agent | Status | Queue | Current task | Last success | Last error | Uptime or last seen | Flags |",
             "|---|---|---|---|---|---|---|---|"]
    for d in doc["agents"]:
        ct = d["current_task"] or {}
        ls, le = d["last_success"], d["last_error"]
        lines.append("| {} | {} | {} | {} | {} | {} | {} | {} |".format(
            d["name"], d["status"], "unknown" if d["queue_depth"] is None else d["queue_depth"],
            clean(ct.get("title") or "unknown", 50), f"{ls['at']}" if ls else "unknown",
            f"{le['at']}: {clean(le['reason'], 50)}" if le else "none recorded", d["uptime"] or "unknown",
            "; ".join(clean(f["text"], 70) for f in d["flags"]) or "none"))
    lines += ["", "Data gaps:"] + [f"- {g}" for g in doc["gaps"]]
    return "\n".join(lines)


def alert_pass(q, doc, now, dry):
    sp = q / "state" / "agent_health_alert_state.json"
    st = jload(sp, None)
    cur = {d["id"]: d for d in doc["agents"]}
    first = st is None
    st = st or {"red": [], "last_alert": {}}
    prev_red = set(st.get("red", []))
    now_red = {i for i, d in cur.items() if d["status"] == "red"}
    new = sorted(now_red - prev_red)
    posted = []
    if first:
        new = []  # seed silently: current reds are reported by the Page and the first run, not as new events
    to_post = []
    for i in new:
        last = st.get("last_alert", {}).get(i, 0)
        if now - last >= ALERT_MIN_GAP_MIN * 60:
            to_post.append(i)
    if to_post:
        lines = []
        for i in to_post:
            d = cur[i]
            lines.append(f"{d['name']}: {clean(d['reasons'][0] if d['reasons'] else 'red', 110)}")
        text = "Agent health: newly red. " + " | ".join(lines)
        if not dry:
            r = subprocess.run([sys.executable, str(q / "tools" / "slack_post.py"), "needs-rodney", text, "--now"],
                               capture_output=True, text=True, timeout=60)
            ok = r.returncode == 0
        else:
            ok = None
        for i in to_post:
            st.setdefault("last_alert", {})[i] = now if ok else st.get("last_alert", {}).get(i, 0)
        posted = to_post if ok else []
        doc["alert"] = {"newly_red": to_post, "posted": bool(ok), "dry": dry}
    st["red"] = sorted(now_red)
    st["updated"] = et(now)
    if not dry:
        tmp = sp.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, indent=1) + "\n")
        tmp.replace(sp)
    return posted


def write_json(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, default=str) + "\n")
    tmp.replace(p)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--queue", default=os.environ.get("AGENT_QUEUE") or str(Path.home() / "agent-queue"))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--md", action="store_true")
    ap.add_argument("--no-write", action="store_true")
    ap.add_argument("--no-alert", action="store_true")
    ap.add_argument("--no-push", action="store_true")
    ap.add_argument("--now", type=float, default=None)
    a = ap.parse_args(argv)
    q = Path(a.queue)
    now = a.now or time.time()
    doc = build(q, now)
    if not a.no_alert:
        alert_pass(q, doc, now, dry=a.no_write)
    if not a.no_write:
        write_json(q / "state" / "agent_health.json", doc)
        write_json(q / "state" / "agent_health_public.json", public_view(doc))
        if not a.no_push:
            pusher = q / "tools" / "agent_health_push.py"
            if pusher.exists():
                subprocess.run([sys.executable, str(pusher), "--queue", str(q)], capture_output=True, text=True, timeout=60)
    if a.json:
        print(json.dumps(doc, indent=1, default=str))
    if a.md or not a.json:
        print(md_table(doc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
