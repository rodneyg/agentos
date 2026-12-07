#!/usr/bin/env python3
"""Grok budget mode, Grok heartbeat, and offline autonomy for the Mini queue.

Rodney (Nov 20, 2026, 9:21 PM ET, t1098u): the system must keep discovering,
dispatching, executing, verifying, recovering and replenishing work within
real Grok usage limits, and keep going when Grok is unavailable. Grok stays
the chat interface and Chief of Staff.

State (all under ~/agent-queue/state/):
  grok_budget.json       effective mode ABUNDANT | CONSERVE | OFFLINE, measured
                         usage, last heartbeat, offline_since, reasons
  grok_usage.csv         usage measurements (manual or CSV input)
  grok_heartbeats.tsv    one row per minute a Grok-originated shell was seen on
                         the Mini, plus explicit `heartbeat` calls
  grok_budget.log        mode transitions and actions
  grok_offline_sim.json  controlled OFFLINE test window (proof run)
  while_grok_away.md/.tsv one catch-up summary for the first Grok call back
  grok_efficiency.tsv    daily efficiency rows (Proof Sheet tab Grok Efficiency)

Modes (no fixed quotas or fixed windows):
  measured mode comes from the latest usage sample: weekly % used, the reset
  time, the burn rate between samples (or since week start), extra credits
  left and the on-demand share. Projected use at reset >= 100 or >= 90% used
  -> CONSERVE. Paid overflow nearly gone (credits < $15 with on-demand share
  >= 25%) -> CONSERVE. Exhausted (>= 99.5% and no credits) -> OFFLINE.
  effective mode = active offline simulation, else a manual force, else
  OFFLINE when no Grok heartbeat for `stale_hours` (default 3), else measured.

Heartbeat: the tick samples `ps` for shells whose ancestor is the Grok Bot app
(how every Grok routine and chat turn runs commands on the Mini). No routine
edit is needed for detection; routines may also call `heartbeat --source`.

Run every minute by LaunchAgent com.exampleowner.agentqueue.grok-budget:
  grok_budget.py tick
CLI:
  grok_budget.py status [--json]
  grok_budget.py usage --weekly-pct 56.4 --reset "2026-11-21 13:21" [--extra-credits 10] [--on-demand-share 0.39]
  grok_budget.py usage --csv FILE           (ts_et,weekly_pct,reset_at,extra_credits_usd,on_demand_share)
  grok_budget.py heartbeat --source ROUTINE [--detail TEXT]
  grok_budget.py gate --class routine|discovery|strategy|novel-failure   exit 0 = use Grok, 3 = script-only
  grok_budget.py force --mode OFFLINE --minutes 90 | force --clear
  grok_budget.py sim-start --minutes 75 | sim-end | sim-report
  grok_budget.py away-report [--since ISO]
  grok_budget.py efficiency [--date YYYY-MM-DD] [--grok-day-pct N] [--interventions N]
  grok_budget.py stamp-provenance DIR --script NAME
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import sys
from pathlib import Path

QUEUE_DEFAULT = Path.home() / "agent-queue"
MODES = ("ABUNDANT", "CONSERVE", "OFFLINE")
DEFAULT_STALE_HOURS = 3.0
DISCOVERY_EVERY_MIN = 45
AWAY_REFRESH_MIN = 10
HOLD_MARK = "GROK-OFFLINE-SIM"
PROOF_SHEET = "11KE5RspPIfF3yYsS9uAqFtDMhq0aaPMWtg2GN5qi1GQ"
DISCOVERY_EVENTS = (
    "headless-guard-generated", "overnight-topup-staged", "pipeline-ahead-staged",
    "grok-offline-discovery", "discover-staged", "cloud-fill",
)
RUNNER_NAMES = ("headless.sh", "screen.sh", "cloud.sh", "gemini.sh", "browser-parallel.sh",
                "dispatch_pass.py")
GROK_APP_MARK = "Grok Bot.app/Contents"
GROK_SHELL_MARK = "__cursor_command"
# Routine classes that may still use Grok in CONSERVE.
CONSERVE_ALLOWED = {"discovery", "strategy", "novel-failure", "chat"}


# ---------------------------------------------------------------- basics
def now_et(when: dt.datetime | None = None) -> dt.datetime:
    if when is not None:
        return when if when.tzinfo else when.astimezone()
    return dt.datetime.now().astimezone()


def stamp(when: dt.datetime | None = None) -> str:
    return now_et(when).strftime("%Y-%m-%d %H:%M:%S ET")


def iso(when: dt.datetime | None) -> str | None:
    return now_et(when).isoformat(timespec="seconds") if when else None


def parse_time(value) -> dt.datetime | None:
    if not value:
        return None
    if isinstance(value, dt.datetime):
        return now_et(value)
    text = str(value).strip().replace(" ET", "")
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            got = dt.datetime.fromisoformat(text) if fmt is None else dt.datetime.strptime(text, fmt)
            return now_et(got) if got.tzinfo is None else got
        except ValueError:
            continue
    return None


def sdir(queue: Path) -> Path:
    path = Path(queue) / "state"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _append(path: Path, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.write(line if line.endswith("\n") else line + "\n")
        fcntl.flock(fh, fcntl.LOCK_UN)


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def event(queue: Path, ev: str, detail: str, when=None) -> None:
    _append(Path(queue) / "events.log", f"{stamp(when)}\tgrok-budget\t{ev}\t{detail}")


def blog(queue: Path, msg: str, when=None) -> None:
    _append(sdir(queue) / "grok_budget.log", f"{stamp(when)}\t{msg}")


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def load_state(queue: Path) -> dict:
    return load_json(sdir(queue) / "grok_budget.json", {})


def save_state(queue: Path, st: dict) -> None:
    _write_atomic(sdir(queue) / "grok_budget.json", json.dumps(st, indent=2, sort_keys=True) + "\n")


# ---------------------------------------------------------------- usage
USAGE_FIELDS = ["ts_et", "weekly_pct", "reset_at", "extra_credits_usd", "on_demand_share", "source"]


def record_usage(queue: Path, weekly_pct: float, reset_at, extra_credits=None,
                 on_demand_share=None, source="manual", when=None) -> dict:
    path = sdir(queue) / "grok_usage.csv"
    new = not path.exists()
    row = {
        "ts_et": iso(now_et(when)), "weekly_pct": f"{float(weekly_pct):.1f}",
        "reset_at": iso(parse_time(reset_at)) or "",
        "extra_credits_usd": "" if extra_credits is None else f"{float(extra_credits):.2f}",
        "on_demand_share": "" if on_demand_share is None else f"{float(on_demand_share):.2f}",
        "source": source,
    }
    with open(path, "a", encoding="utf-8", newline="") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        w = csv.DictWriter(fh, fieldnames=USAGE_FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)
        fcntl.flock(fh, fcntl.LOCK_UN)
    return row


def import_usage_csv(queue: Path, src: Path) -> int:
    n = 0
    with open(src, encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if not row.get("weekly_pct"):
                continue
            record_usage(queue, float(row["weekly_pct"]), row.get("reset_at"),
                         float(row["extra_credits_usd"]) if row.get("extra_credits_usd") else None,
                         float(row["on_demand_share"]) if row.get("on_demand_share") else None,
                         source=row.get("source") or f"csv:{src.name}", when=parse_time(row.get("ts_et")))
            n += 1
    return n


def usage_rows(queue: Path) -> list[dict]:
    path = sdir(queue) / "grok_usage.csv"
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as fh:
        return [r for r in csv.DictReader(fh) if r.get("weekly_pct")]


def measured_mode(rows: list[dict], when=None) -> tuple[str, list[str], dict]:
    """Return (mode, reasons, metrics) from usage samples. Pure, for tests."""
    when = now_et(when)
    if not rows:
        return "CONSERVE", ["no usage measurement yet; routine checks stay script-only"], {}
    last = rows[-1]
    pct = float(last["weekly_pct"])
    reset = parse_time(last.get("reset_at"))
    credits = float(last["extra_credits_usd"]) if last.get("extra_credits_usd") else None
    od = float(last["on_demand_share"]) if last.get("on_demand_share") else None
    metrics = {"pct": pct, "reset_at": iso(reset), "extra_credits_usd": credits,
               "on_demand_share": od, "measured_at": last.get("ts_et")}
    if reset and reset <= when:
        return "ABUNDANT", [f"weekly limit reset at {stamp(reset)} since the last sample ({pct}%)"], metrics
    hours_left = max(0.0, (reset - when).total_seconds() / 3600) if reset else None
    rate = None
    same_week = [r for r in rows if r.get("reset_at") == last.get("reset_at")]
    if len(same_week) >= 2:
        a, b = same_week[-2], same_week[-1]
        ta, tb = parse_time(a["ts_et"]), parse_time(b["ts_et"])
        if ta and tb and (tb - ta).total_seconds() >= 1800:
            rate = (float(b["weekly_pct"]) - float(a["weekly_pct"])) / ((tb - ta).total_seconds() / 3600)
    if rate is None and hours_left is not None:
        elapsed = max(1.0, 168.0 - hours_left)
        rate = pct / elapsed
    projected = pct + (rate or 0.0) * (hours_left or 0.0)
    metrics.update({"hours_to_reset": round(hours_left, 2) if hours_left is not None else None,
                    "burn_pct_per_h": round(rate, 3) if rate is not None else None,
                    "projected_pct_at_reset": round(projected, 1)})
    reasons = []
    if pct >= 99.5 and (credits is None or credits <= 0.5):
        return "OFFLINE", [f"weekly limit exhausted ({pct}%) and no extra credits"], metrics
    if pct >= 90:
        reasons.append(f"{pct}% of weekly limit used")
    if projected >= 100:
        reasons.append(f"projected {projected:.0f}% at reset at {rate:.2f}%/h")
    if credits is not None and od is not None and credits < 15 and od >= 0.25:
        reasons.append(f"paid overflow nearly gone: ${credits:.2f} extra credits left, on-demand share {od:.0%}")
    if reasons:
        return "CONSERVE", reasons, metrics
    return "ABUNDANT", [f"{pct}% used, projected {projected:.0f}% at reset"], metrics


# ---------------------------------------------------------------- heartbeat
def _ps_rows(ps_text: str | None = None) -> dict[int, tuple[int, str]]:
    if ps_text is None:
        try:
            ps_text = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,command="], capture_output=True,
                                     text=True, timeout=20).stdout
        except (OSError, subprocess.SubprocessError):
            return {}
    procs = {}
    for line in ps_text.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        procs[int(parts[0])] = (int(parts[1]), parts[2] if len(parts) > 2 else "")
    return procs


def _ancestors(pid: int, procs: dict) -> list[int]:
    chain, seen = [], set()
    while pid in procs and pid not in seen and pid > 1:
        seen.add(pid)
        pid = procs[pid][0]
        chain.append(pid)
    return chain


def grok_processes(ps_text: str | None = None, exclude: set[int] | None = None) -> dict:
    """Grok-originated shells and any runner they started (a Grok-side dispatch)."""
    procs = _ps_rows(ps_text)
    exclude = exclude or set()
    shells, runners = [], []
    for pid, (_, cmd) in procs.items():
        if pid in exclude:
            continue
        chain = _ancestors(pid, procs)
        under_grok = any(GROK_APP_MARK in procs.get(a, (0, ""))[1] for a in chain)
        if not under_grok:
            continue
        if GROK_SHELL_MARK in cmd and GROK_APP_MARK in procs.get(chain[0], (0, ""))[1] if chain else False:
            shells.append(pid)
        base = [os.path.basename(t) for t in cmd.split()[:3]]
        if any(t in RUNNER_NAMES for t in base):
            runners.append({"pid": pid, "cmd": cmd[:160]})
    return {"shells": shells, "runners": runners}


def origin_of_current_process() -> str:
    if os.environ.get("CURSOR_AGENT") or os.environ.get("CURSOR_CONVERSATION_ID"):
        return "grok"
    procs = _ps_rows()
    chain = _ancestors(os.getpid(), procs)
    if any(GROK_APP_MARK in procs.get(a, (0, ""))[1] for a in chain):
        return "grok"
    return "mini"


def record_heartbeat(queue: Path, source: str, detail: str = "", when=None) -> None:
    _append(sdir(queue) / "grok_heartbeats.tsv", f"{iso(now_et(when))}\t{source}\t{detail}")
    st = load_state(queue)
    st["last_heartbeat"] = iso(now_et(when))
    st["last_heartbeat_source"] = source
    save_state(queue, st)


def heartbeat_rows(queue: Path) -> list[tuple[dt.datetime, str, str]]:
    path = sdir(queue) / "grok_heartbeats.tsv"
    out = []
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split("\t")
        t = parse_time(parts[0]) if parts else None
        if t:
            out.append((t, parts[1] if len(parts) > 1 else "", parts[2] if len(parts) > 2 else ""))
    return out


# ---------------------------------------------------------------- provenance + sim gate
def stamp_provenance(folder: Path, script: str) -> str:
    """Called by Mini generators right after they stage a folder."""
    origin = origin_of_current_process()
    try:
        (Path(folder) / "PROVENANCE").write_text(
            f"origin={origin}\nscript={script}\npid={os.getpid()}\nstamped={iso(now_et())}\n", encoding="utf-8")
    except OSError:
        pass
    return origin


def _birth(folder: Path) -> dt.datetime | None:
    try:
        st = folder.stat()
    except OSError:
        return None
    ts = getattr(st, "st_birthtime", None) or st.st_ctime
    return dt.datetime.fromtimestamp(ts).astimezone()


def provenance(folder: Path) -> str:
    text = ""
    try:
        text = (Path(folder) / "PROVENANCE").read_text(encoding="utf-8", errors="replace")
    except OSError:
        pass
    m = re.search(r"(?m)^origin=(\w+)", text)
    return m.group(1) if m else ""


def load_sim(queue: Path) -> dict:
    return load_json(sdir(queue) / "grok_offline_sim.json", {})


def sim_active(queue: Path, when=None) -> dict | None:
    sim = load_sim(queue)
    if not sim or sim.get("ended_at"):
        return None
    start, end = parse_time(sim.get("start")), parse_time(sim.get("end"))
    when = now_et(when)
    if start and end and start <= when < end:
        return sim
    return None


def _launched_index(queue: Path) -> dict[str, dt.datetime]:
    out = {}
    try:
        for line in (Path(queue) / "dispatch" / "launched.tsv").read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split("\t")
            if len(parts) >= 3:
                t = parse_time(parts[2])
                if t:
                    out[parts[0].split(".a")[0]] = t
    except OSError:
        pass
    return out


def mini_worker_parent(folder: Path, born: dt.datetime | None, queue: Path | None = None,
                       window_h: float = 6) -> str:
    """A folder with no PROVENANCE that names another task launched by the Mini
    dispatcher shortly before it was born is that worker's output (for example a
    pipeline-ahead hunt staging what it found). Grok-staged batches only name
    their own Board row."""
    folder = Path(folder)
    queue = Path(queue) if queue else folder.parent.parent
    own = re.match(r"(T-\d+)", folder.name)
    own_id = own.group(1) if own else ""
    text = ""
    for name in ("APPROVED", "TASK.md", "CHECKPOINT.md", "SOURCE"):
        try:
            text += (folder / name).read_text(encoding="utf-8", errors="replace")[:4000]
        except OSError:
            continue
    ids = {m for m in re.findall(r"\bT-\d{3,5}\b", text) if m != own_id}
    if not ids or born is None:
        return ""
    launched = _launched_index(queue)
    for tid in sorted(ids):
        t = launched.get(tid)
        if t and t <= born and (born - t).total_seconds() <= window_h * 3600:
            return tid
    return ""


def sim_admits(folder: Path, sim: dict) -> tuple[bool, str]:
    """During a simulated outage only pre-window backlog, Mini-generated folders and
    Mini recovery retries may enter dispatch. Anything else is Grok-staged."""
    folder = Path(folder)
    start = parse_time(sim.get("start"))
    born = _birth(folder)
    if born is None or start is None or born < start:
        return True, "pre-window backlog"
    origin = provenance(folder)
    if origin == "mini":
        return True, "mini generator"
    if (folder / "ATTEMPT").exists() or any(folder.glob("attempt-*")):
        return True, "mini retry of existing task"
    parent = mini_worker_parent(folder, born)
    if parent:
        return True, f"output of Mini-dispatched worker {parent}"
    return False, f"born {stamp(born)} in OFFLINE window with origin={origin or 'none'}"


def sim_blocks(directory, queue: Path | None = None) -> bool:
    """Hook for dispatch_pass.approval_time. Fail open on any error."""
    try:
        queue = Path(queue) if queue else QUEUE_DEFAULT
        directory = Path(directory)
        # Only gate folders that live in this queue's ready/ or next-queue/
        # (test suites build temp queues and must never be touched).
        if directory.resolve().parent not in ((queue / "ready").resolve(), (queue / "next-queue").resolve()):
            return False
        sim = sim_active(queue)
        if not sim:
            return False
        ok, why = sim_admits(Path(directory), sim)
        if not ok:
            hold_folder(queue, Path(directory), why)
        return not ok
    except Exception:  # noqa: BLE001
        return False


def hold_folder(queue: Path, folder: Path, why: str) -> None:
    hold = folder / "HOLD"
    if hold.exists():
        return
    try:
        hold.write_text(f"{HOLD_MARK}: {why}\nheld_at={iso(now_et())}\n", encoding="utf-8")
    except OSError:
        return
    _append(sdir(queue) / "grok_offline_sim_held.tsv", f"{iso(now_et())}\t{folder}\t{why}")
    event(queue, "grok-sim-held", f"{folder.name}: {why}")


def gate_ready(queue: Path, sim: dict) -> list[str]:
    held = []
    for root in (Path(queue) / "ready", Path(queue) / "next-queue"):
        if not root.is_dir():
            continue
        for folder in root.iterdir():
            if not folder.is_dir() or not folder.name.startswith("T-") or (folder / "HOLD").exists():
                continue
            ok, why = sim_admits(folder, sim)
            if not ok:
                hold_folder(queue, folder, why)
                held.append(folder.name)
    return held


def release_sim_holds(queue: Path) -> list[str]:
    """Clear every GROK-OFFLINE-SIM HOLD, including folders never written to the TSV."""
    released = []
    seen = set()
    paths = []
    tsv = sdir(queue) / "grok_offline_sim_held.tsv"
    if tsv.exists():
        for line in tsv.read_text(encoding="utf-8").splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                paths.append(Path(parts[1]))
    for root in (Path(queue) / "ready", Path(queue) / "next-queue"):
        if root.is_dir():
            paths.extend(root.iterdir())
    for folder in paths:
        if folder in seen or not folder.is_dir():
            continue
        seen.add(folder)
        hold = folder / "HOLD"
        try:
            if hold.exists() and hold.read_text(encoding="utf-8").startswith(HOLD_MARK):
                hold.unlink()
                released.append(folder.name)
        except OSError:
            continue
    return released


# ---------------------------------------------------------------- effective mode
def effective_mode(queue: Path, st: dict, when=None) -> tuple[str, list[str]]:
    when = now_et(when)
    sim = sim_active(queue, when)
    if sim:
        return "OFFLINE", [f"controlled OFFLINE test until {sim.get('end')}"]
    force = st.get("force") or {}
    until = parse_time(force.get("until"))
    if force.get("mode") in MODES and (until is None or when < until):
        return force["mode"], [f"forced: {force.get('reason', 'manual')}"]
    stale_h = float(st.get("stale_hours") or DEFAULT_STALE_HOURS)
    last = parse_time(st.get("last_heartbeat"))
    if last is None or (when - last).total_seconds() > stale_h * 3600:
        age = "never" if last is None else f"{(when - last).total_seconds() / 3600:.1f} h ago"
        return "OFFLINE", [f"no Grok instruction or check on the Mini for {stale_h:g} h (last {age})"]
    mode, reasons, _ = measured_mode(usage_rows(queue), when)
    return mode, reasons


def gate(queue: Path, klass: str, when=None) -> tuple[bool, str]:
    st = load_state(queue)
    mode = st.get("mode") or effective_mode(queue, st, when)[0]
    if mode == "ABUNDANT":
        return True, f"{mode}: use Grok"
    if mode == "CONSERVE" and klass in CONSERVE_ALLOWED:
        return True, f"{mode}: allowed for {klass}"
    return False, f"{mode}: script-only for {klass}; read state/while_grok_away.md and build_monitor_brief.py output, no Grok reasoning unless a novel failure"


# ---------------------------------------------------------------- data for reports
def read_events(queue: Path, since: dt.datetime, until: dt.datetime | None = None) -> list[list[str]]:
    path = Path(queue) / "events.log"
    out = []
    lo = since.strftime("%Y-%m-%d %H:%M:%S")
    hi = until.strftime("%Y-%m-%d %H:%M:%S") if until else "9999"
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            # events.log is append-only and large; read the tail that can cover the window.
            fh.seek(max(0, size - 40 * 1024 * 1024))
            data = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return out
    for line in data.splitlines():
        parts = line.split("\t")
        if len(parts) >= 3 and lo <= parts[0][:19] < hi:
            out.append(parts)
    return out


def read_outcomes(queue: Path, since: dt.datetime, until: dt.datetime | None = None) -> list[list[str]]:
    path = Path(queue) / "dispatch" / "outcomes.tsv"
    out = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        parts = line.split("\t")
        if len(parts) < 4:
            continue
        end = parse_time(parts[2])
        if end and end >= since and (until is None or end < until):
            out.append(parts)
    return out


def eligible_ready(queue: Path) -> int:
    n = 0
    root = Path(queue) / "ready"
    if not root.is_dir():
        return 0
    for f in root.iterdir():
        if f.is_dir() and (f / "APPROVED").exists() and not (f / "HOLD").exists():
            n += 1
    return n


def next_queue_count(queue: Path) -> int:
    root = Path(queue) / "next-queue"
    return sum(1 for f in root.iterdir() if f.is_dir() and f.name.startswith("T-")) if root.is_dir() else 0


def runway_hours(queue: Path) -> float | None:
    """Ready + next-queue tasks divided by measured completions per hour (COS-26 data)."""
    data = load_json(Path(queue) / "dispatch" / "measured-throughput.json", {})
    rate = sum(float(v.get("tasks_per_h") or 0) for v in (data.get("consumption_6h") or {}).values())
    if rate <= 0:
        return None
    return round((eligible_ready(queue) + next_queue_count(queue)) / rate, 2)


def summarize(queue: Path, since: dt.datetime, until: dt.datetime | None = None) -> dict:
    evs = read_events(queue, since, until)
    outs = read_outcomes(queue, since, until)
    counts: dict[str, int] = {}
    for e in evs:
        counts[e[2]] = counts.get(e[2], 0) + 1
    verified = [o for o in outs if o[3] == "SUCCESS" and o[-1].strip() == "PASS"]
    failed = [o for o in outs if o[3] != "SUCCESS" or o[-1].strip() != "PASS"]
    staged = [e for e in evs if e[2] in DISCOVERY_EVENTS or e[2].endswith("-staged") or e[2] == "headless-guard-generated"]
    retried = [e for e in evs if e[2] in ("attempt-requeued", "capacity-retried")]
    alerts = [e for e in evs if e[2].startswith("ALERT") or e[2] in ("capacity-alert", "IDLE-ALERT", "escalated")]
    launched = [e for e in evs if e[2] == "dispatch-launched"]
    # MO-17 (Nov 29 08:43): "20 of 31 launches failing verification" mixed two
    # different counts: launches in the window vs finished-without-PASS outcomes
    # (which include EMPTY/DEFERRED and tickets launched before the window).
    # In-flight launches are not failures.
    from collections import Counter
    verdicts = Counter((o[-1] or "").strip() or "?" for o in outs)
    finished_ids = {(o[0] or "").split(".")[0] for o in outs}
    in_flight = 0
    for e in launched:
        tid = (e[1] or "").split(".")[0]
        if tid not in finished_ids:
            in_flight += 1
    return {
        "since": stamp(since), "until": stamp(until) if until else stamp(),
        "launched": len(launched), "verified": len(verified), "not_passed": len(failed),
        "finished": len(outs),
        "verdicts": dict(verdicts),
        "verify_fail": verdicts.get("FAIL", 0),
        "empty": verdicts.get("EMPTY", 0),
        "deferred": verdicts.get("DEFERRED", 0) + verdicts.get("PR_OPEN_UNVERIFIED", 0),
        "in_flight": in_flight,
        "verified_ids": [o[0] for o in verified], "failed_rows": failed,
        "staged_events": staged, "retries": retried, "alerts": alerts,
        "event_counts": counts,
        "eligible_ready": eligible_ready(queue), "next_queue": next_queue_count(queue),
        "runway_hours": runway_hours(queue),
    }


def write_away_report(queue: Path, since: dt.datetime, until: dt.datetime | None = None,
                      title: str = "While Grok was away") -> dict:
    s = summarize(queue, since, until)
    st = load_state(queue)
    lines = [
        f"# {title}",
        "",
        f"Window: {s['since']} to {s['until']}. Mode now: {st.get('mode', '?')} ({'; '.join(st.get('reasons', []))}).",
        "",
        "## Numbers",
        f"- Jobs launched by the Mini dispatcher: {s['launched']}",
        f"- Finished with verify_gate PASS: {s['verified']}",
        f"- Finished without PASS (failed, blocked or verify fail): {s['not_passed']}",
        f"- Recovery actions (requeue or guardian retry): {len(s['retries'])}",
        f"- Discovery and staging events by Mini generators: {len(s['staged_events'])}",
        f"- Alerts raised: {len(s['alerts'])}",
        f"- Backlog now: {s['eligible_ready']} eligible in ready/, {s['next_queue']} in next-queue/, runway {s['runway_hours']} h at measured throughput",
        "",
        "## Needs a Grok decision (only these)",
    ]
    needs = needs_grok_rows(s["failed_rows"])[:25]
    if not needs and not s["alerts"]:
        lines.append("- Nothing. The Mini handled the window on its own.")
    for o in needs:
        lines.append(f"- {o[0]} ended {o[3]} at {o[2]}")
    for a in s["alerts"][:15]:
        lines.append(f"- alert {a[0]} {a[2]}: {a[3][:160] if len(a) > 3 else ''}")
    lines += ["", "## Recovery actions"]
    lines += [f"- {e[0]} {e[1]} {e[2]} {e[3][:140] if len(e) > 3 else ''}" for e in s["retries"][:30]] or ["- none"]
    lines += ["", "## Discovery and staging"]
    lines += [f"- {e[0]} {e[1]} {e[2]} {e[3][:140] if len(e) > 3 else ''}" for e in s["staged_events"][:40]] or ["- none"]
    lines += ["", "## Verified results (ids)", ", ".join(s["verified_ids"][:300]) or "none", ""]
    text = "\n".join(lines) + "\n"
    _write_atomic(sdir(queue) / "while_grok_away.md", text)
    row = [s["since"], s["until"], st.get("mode", ""), str(s["launched"]), str(s["verified"]),
           str(s["not_passed"]), str(len(s["retries"])), str(len(s["staged_events"])),
           str(len(s["alerts"])), str(s["eligible_ready"]), str(s["next_queue"]), str(s["runway_hours"])]
    _append(sdir(queue) / "while_grok_away.tsv", "\t".join(row))
    publish_outbox(queue, "While Grok Away", row)
    return s


# ---------------------------------------------------------------- publishing
def _google_token(queue: Path) -> str:
    """Reuse the docs_freshness auth path (COS-27 owns it). Never logs the token."""
    try:
        sys.path.insert(0, str(Path(queue) / "tools"))
        import docs_freshness  # type: ignore
        return docs_freshness.google_token(Path(queue)) or ""
    except Exception:  # noqa: BLE001
        return ""


def publish_outbox(queue: Path, tab: str, row: list[str]) -> str:
    """Append a row to the Proof Sheet tab when a Google token exists, else
    leave it in state/sheet-outbox.tsv for the screen-lane publisher or the
    next Grok catch-up. Returns 'sheet', 'outbox'."""
    token = _google_token(queue)
    if token:
        import urllib.parse
        import urllib.request
        rng = urllib.parse.quote(f"'{tab}'!A1")
        url = (f"https://sheets.googleapis.com/v4/spreadsheets/{PROOF_SHEET}/values/{rng}:append"
               "?valueInputOption=USER_ENTERED&insertDataOption=INSERT_ROWS")
        req = urllib.request.Request(url, data=json.dumps({"values": [row]}).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {token}",
                                              "Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=30).read()
            event(queue, "grok-publish", f"sheet tab={tab}")
            return "sheet"
        except Exception as error:  # noqa: BLE001
            event(queue, "grok-publish-error", f"tab={tab} {type(error).__name__}")
    _append(sdir(queue) / "sheet-outbox.tsv", "\t".join([tab] + [str(c) for c in row]))
    return "outbox"


def outbox_rows(queue: Path) -> list[list[str]]:
    path = sdir(queue) / "sheet-outbox.tsv"
    if not path.exists():
        return []
    return [l.split("\t") for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def stage_screen_publish(queue: Path, home: Path | None = None, when=None, launch: bool = True) -> Path | None:
    """Mini-side Google write with no API token: one screen-lane Codex job pastes
    the outbox rows into the Proof Sheet in Rodney's signed-in Chrome (the same
    path earlier Mini jobs used for the Task Board). Deduped: one open job."""
    home = Path(home) if home else Path.home()
    rows = outbox_rows(queue)
    if not rows:
        return None
    for f in home.glob("T-GROK-PUBLISH-*"):
        if f.is_dir() and not (f / "RESULT.md").exists():
            return None
    tickets = Path(queue) / "tickets"
    if tickets.is_dir() and sum(1 for _ in tickets.iterdir()) >= 3:
        event(queue, "grok-publish-deferred", "3 or more screen tickets waiting")
        return None
    when = now_et(when)
    folder = home / f"T-GROK-PUBLISH-{when.strftime('%m%d-%H%M')}"
    folder.mkdir(parents=True, exist_ok=True)
    snapshot = folder / "rows.tsv"
    snapshot.write_text("\n".join("\t".join(r) for r in rows) + "\n", encoding="utf-8")
    tabs = sorted({r[0] for r in rows})
    (folder / "TASK.md").write_text(
        f"# Paste Mini proof rows into the Proof Sheet\n\n"
        f"Prefer tools/google_outbox.py (no browser). If a browser is needed, open https://docs.google.com/spreadsheets/d/{PROOF_SHEET}/edit in the Mini's agent browser (agent-parallel profile); prefer that profile first, and if it is signed out of Google or blocked by a passkey wall, fall back to Rodney's regular Chrome already running on the Mini rather than failing. Still never click unapproved pay, spend, binding signature, or send.\n"
        f"For each tab in {tabs}: open that tab, find the first empty row in column A, and paste the rows from rows.tsv whose first column is that tab name, without that first column (one row per line, tab separated). Prefer tools/google_outbox.py. If a screen paste is unavoidable, run tools/desktop_guard.py check first and never pbcopy or Cmd+V while the user is active.\n"
        "Do not edit or delete any existing row. Do not touch any other tab or file.\n"
        "Then reload the tab and confirm the pasted rows are visible.\n\n"
        "Finish: RESULT.md first line `STATUS: SUCCESS` or `STATUS: FAILED`, then the tab names, the row numbers written, and a section `## How we verified` naming two checks (reloaded tab shows rows; row count matches rows.tsv).\n",
        encoding="utf-8")
    (folder / "TIMEOUT_MIN").write_text("15\n", encoding="utf-8")
    (folder / "PROVENANCE").write_text(f"origin=mini\nscript=grok_budget.py\nstamped={iso(when)}\n", encoding="utf-8")
    # Rows handed off: clear the outbox (the snapshot is the record).
    _write_atomic(sdir(queue) / "sheet-outbox.tsv", "")
    _append(sdir(queue) / "sheet-outbox.sent.tsv", f"{iso(when)}\t{folder}\t{len(rows)} rows")
    if launch:
        try:  # Rodney t1392u: one shared policy entry point for every launch path
            import policy
            pd = policy.check({"kind": "launch", "queue": str(queue), "task_dir": str(folder), "manual": True,
                               "caller": "grok_budget"})
            launch = pd.allowed
            if not launch:
                event(queue, "grok-publish-policy-hold", f"{folder.name}: {pd.reason}")
        except Exception:  # noqa: BLE001
            pass
    if launch:
        subprocess.Popen(["/usr/bin/nohup", str(Path(queue) / "screen.sh"), str(folder)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    event(queue, "grok-publish-screen", f"{folder.name} rows={len(rows)} tabs={','.join(tabs)}")
    return folder


# ---------------------------------------------------------------- routine digest
def _ai_learning_line(queue: Path) -> str:
    try:
        sys.path.insert(0, str(Path(queue) / "tools"))
        import ai_learn
        m = ai_learn.metrics()
        return f"improved={m['improved_share']:.0%} vs_fixed={m['vs_fixed_rule']} corrections={m['corrections_rollbacks']} cost/improved=${m['cost_per_improved']:.6f}"
    except Exception:
        return "no evaluated outcomes"



def needs_grok_rows(failed_rows: list) -> list:
    """RESULT FAILED/BLOCKED that still need a Grok look.

    A BLOCKED result with a DEFERRED (or EMPTY/PASS) verify verdict is already
    scheduled for the Mini to retry. Those are not a Grok decision.
    """
    out = []
    for row in failed_rows:
        result = (row[3] if len(row) > 3 else "").strip()
        verdict = (row[-1] if row else "").strip()
        if result not in ("FAILED", "BLOCKED"):
            continue
        if verdict in {"DEFERRED", "PR_OPEN_UNVERIFIED", "EMPTY", "PASS"}:
            continue
        out.append(row)
    return out


def digest(queue: Path, minutes: int = 60, when=None) -> str:
    """One compact block for Grok routines (target under 1.5 KB): mode, last
    window numbers, live ALERT flags, and only the items that need a Grok
    decision. Replaces re-reading events.log, LESSONS.md and TASK_RULES.md."""
    when = now_et(when)
    st = load_state(queue)
    s = summarize(queue, when - dt.timedelta(minutes=minutes), when)
    flags = sorted(p.name for p in Path(queue).glob("ALERT-*.flag"))
    needs = needs_grok_rows(s["failed_rows"])
    lines = [
        f"grok_mode={st.get('mode')} ({'; '.join(st.get('reasons', []))[:160]})",
        f"last {minutes} min: launched={s['launched']} finished={s.get('finished', 0)} "
        f"verify_pass={s['verified']} verify_fail={s.get('verify_fail', 0)} "
        f"empty={s.get('empty', 0)} deferred={s.get('deferred', 0)} in_flight={s.get('in_flight', 0)} "
        f"(finished_without_pass={s['not_passed']}; not a launch fail rate) "
        f"recoveries={len(s['retries'])} staged={len(s['staged_events'])} alerts={len(s['alerts'])}",
        f"backlog: ready={s['eligible_ready']} next_queue={s['next_queue']} runway_h={s['runway_hours']}",
        f"live_alert_flags={','.join(flags) or 'none'}",
        "ai_learning: " + _ai_learning_line(queue),
        "needs_grok: " + (", ".join(f"{o[0]}:{o[3]}" for o in needs[:12]) or "none"),
        "action: " + ("none, end the routine" if not needs and not flags else "look only at the ids and flags above"),
    ]
    return "\n".join(lines)


def refresh_brief_cache(queue: Path, when=None, max_age_min: int = 10) -> bool:
    """build_monitor_brief.py takes about 60 s; keep a cached copy fresh so a
    Grok routine reads state/monitor_brief.txt instantly instead of waiting."""
    when = now_et(when)
    out = sdir(queue) / "monitor_brief.txt"
    lock = sdir(queue) / "monitor_brief.refreshing"
    try:
        if out.exists() and (when.timestamp() - out.stat().st_mtime) < max_age_min * 60:
            return False
        # A brief used to take 5+ minutes once leftover pending files piled up.
        # Treat the lock as live for 20 minutes so a slow run cannot overlap.
        if lock.exists() and (when.timestamp() - lock.stat().st_mtime) < 20 * 60:
            return False
    except OSError:
        pass
    lock.write_text(iso(when) + "\n", encoding="utf-8")
    cmd = (f"/usr/bin/python3 {Path(queue) / 'tools' / 'build_monitor_brief.py'} > {out}.tmp 2>/dev/null "
           f"&& mv {out}.tmp {out}; rm -f {lock}")
    subprocess.Popen(["/usr/bin/nice", "-n", "15", "/bin/bash", "-c", cmd], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True, cwd=str(queue))
    return True


# ---------------------------------------------------------------- offline autonomy
def last_event_time(queue: Path, names: tuple[str, ...], lookback_h: float = 6) -> dt.datetime | None:
    since = now_et() - dt.timedelta(hours=lookback_h)
    last = None
    for e in read_events(queue, since):
        if e[2] in names or e[2].endswith("-staged"):
            last = parse_time(e[0])
    return last


def offline_discovery(queue: Path, st: dict, when=None, dry_run: bool = False) -> str:
    """Keep discovery going without Grok: if no Mini generator staged anything in
    the last DISCOVERY_EVERY_MIN minutes, open a Codex discovery hunt for the
    shallowest workstream (pipeline_ahead) and mine real signals (discover.py)."""
    when = now_et(when)
    last_run = parse_time(st.get("last_offline_discovery"))
    if last_run and (when - last_run).total_seconds() < DISCOVERY_EVERY_MIN * 60:
        return "cooldown"
    last_stage = last_event_time(queue, DISCOVERY_EVENTS)
    if last_stage and (when - last_stage).total_seconds() < DISCOVERY_EVERY_MIN * 60:
        st["last_offline_discovery_check"] = iso(when)
        return f"fresh staging at {stamp(last_stage)}"
    st["last_offline_discovery"] = iso(when)
    if dry_run:
        return "would-run"
    actions = []
    try:
        sys.path.insert(0, str(Path(queue) / "tools"))
        import pipeline_ahead as pa  # type: ignore

        def log(task, ev, detail):
            _append(Path(queue) / "events.log", f"{stamp()}\t{task}\t{ev}\t{detail}")

        depths = []
        for stream in pa.STREAMS:
            d = pa.workstream_depth(Path(queue), stream)
            ratio = (d.get("staged_min") or 0) / max(1, d.get("target_min") or 1)
            depths.append((ratio, stream))
        for _, stream in sorted(depths)[:2]:
            made = pa.stage_discovery(Path(queue), stream, [], log, False)
            actions.append(f"{stream}:{len(made)}")
    except Exception as error:  # noqa: BLE001
        actions.append(f"pipeline_ahead-error:{type(error).__name__}")
    try:
        r = subprocess.run([sys.executable, str(Path(queue) / "tools" / "discover.py"), "--stage", "--limit", "4",
                            "--queue", str(queue)], capture_output=True, text=True, timeout=240)
        actions.append(f"discover rc={r.returncode}")
    except (OSError, subprocess.SubprocessError) as error:
        actions.append(f"discover-error:{type(error).__name__}")
    detail = " ".join(actions)
    event(queue, "grok-offline-discovery", detail)
    blog(queue, f"offline discovery: {detail}")
    return detail


# ---------------------------------------------------------------- efficiency
EFF_FIELDS = ["date", "grok_weekly_pct_start", "grok_weekly_pct_end", "grok_pct_used_day",
              "verified_outcomes", "apps_receipted", "prs_merged", "sends", "revenue_usd",
              "autonomous_hours_no_grok_turn", "grok_active_minutes", "rodney_interventions",
              "grok_pct_per_100_verified", "notes"]


def _econ(queue: Path, date: str) -> dict:
    out = {}
    path = Path(queue) / "dispatch" / "econ-today.tsv"
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            parts = line.split("\t")
            if len(parts) >= 3 and parts[0] == date:
                m = re.match(r"\s*\$?([\d.]+)", parts[2])
                out[parts[1]] = m.group(1) if m else parts[2][:40]
    except OSError:
        pass
    return out


def _count_lines_on(path: Path, date: str) -> int:
    try:
        return sum(1 for l in path.read_text(encoding="utf-8", errors="replace").splitlines() if date in l[:40])
    except OSError:
        return 0


def _prs_merged(date: str) -> str:
    try:
        r = subprocess.run(["gh", "search", "prs", "--author", "@me", "--merged", f"--merged-at={date}",
                            "--json", "number", "--limit", "200"], capture_output=True, text=True, timeout=40)
        if r.returncode == 0:
            return str(len(json.loads(r.stdout or "[]")))
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return ""


def autonomous_hours(beats: list[dt.datetime], day_start: dt.datetime, day_end: dt.datetime,
                     gap_min: float = 30) -> tuple[float, int]:
    """Hours in [day_start, day_end) with no Grok heartbeat for gap_min or more,
    and Grok-active minutes (distinct minutes with a heartbeat)."""
    pts = sorted(b for b in beats if day_start <= b < day_end)
    edges = [day_start] + pts + [day_end]
    free = 0.0
    for a, b in zip(edges, edges[1:]):
        gap = (b - a).total_seconds() / 60
        if gap >= gap_min:
            free += gap
    active = len({b.strftime("%H:%M") for b in pts})
    return round(free / 60, 2), active


def efficiency_row(queue: Path, date: str, grok_day_pct: float | None = None,
                   interventions: int | None = None, prs: str | None = None, when=None) -> dict:
    day = dt.datetime.strptime(date, "%Y-%m-%d").astimezone()
    day_end = min(day + dt.timedelta(days=1), now_et(when))
    rows = [r for r in usage_rows(queue) if (r.get("ts_et") or "").startswith(date)]
    start = float(rows[0]["weekly_pct"]) if rows else None
    end = float(rows[-1]["weekly_pct"]) if rows else None
    if grok_day_pct is None and start is not None and len(rows) >= 2:
        grok_day_pct = round(max(0.0, end - start), 1)
    outs = read_outcomes(queue, day, day_end)
    verified = sum(1 for o in outs if o[3] == "SUCCESS" and o[-1].strip() == "PASS")
    econ = _econ(queue, date)
    beats = [b[0] for b in heartbeat_rows(queue)]
    first_beat = min(beats) if beats else None
    span_start = max(day, first_beat) if first_beat else day
    auto_h, active = autonomous_hours(beats, span_start, day_end)
    if interventions is None:
        interventions = _count_lines_on(sdir(queue) / "rodney_interventions.tsv", date)
    per100 = round(grok_day_pct / verified * 100, 2) if grok_day_pct is not None and verified else ""
    notes = "heartbeat tracking started " + (stamp(first_beat) if first_beat else "n/a") if first_beat and first_beat > day else ""
    return {
        "date": date, "grok_weekly_pct_start": "" if start is None else start,
        "grok_weekly_pct_end": "" if end is None else end,
        "grok_pct_used_day": "" if grok_day_pct is None else grok_day_pct,
        "verified_outcomes": verified, "apps_receipted": econ.get("apps_receipted", ""),
        "prs_merged": _prs_merged(date) if prs is None else prs,
        "sends": _count_lines_on(Path(queue) / "sent-ledger.tsv", date),
        "revenue_usd": econ.get("revenue_usd", ""),
        "autonomous_hours_no_grok_turn": auto_h, "grok_active_minutes": active,
        "rodney_interventions": interventions, "grok_pct_per_100_verified": per100, "notes": notes,
    }


def upsert_efficiency(queue: Path, row: dict) -> Path:
    path = sdir(queue) / "grok_efficiency.tsv"
    existing = []
    if path.exists():
        existing = [l.split("\t") for l in path.read_text(encoding="utf-8").splitlines()[1:] if l.strip()]
    existing = [r for r in existing if r and r[0] != row["date"]]
    existing.append([str(row[k]) for k in EFF_FIELDS])
    existing.sort(key=lambda r: r[0])
    _write_atomic(path, "\t".join(EFF_FIELDS) + "\n" + "\n".join("\t".join(r) for r in existing) + "\n")
    return path


# ---------------------------------------------------------------- tick
def tick(queue: Path, when=None, ps_text: str | None = None, dry_run: bool = False) -> dict:
    queue = Path(queue)
    when = now_et(when)
    st = load_state(queue)
    st.setdefault("stale_hours", DEFAULT_STALE_HOURS)
    prev = st.get("mode")
    grok = grok_processes(ps_text, exclude={os.getpid()})
    sim = sim_active(queue, when)
    if grok["shells"]:
        st["last_heartbeat"] = iso(when)
        st["last_heartbeat_source"] = "grok-shell"
        _append(sdir(queue) / "grok_heartbeats.tsv", f"{iso(when)}\tgrok-shell\tshells={len(grok['shells'])}{' in-sim' if sim else ''}")
    if sim and grok["runners"]:
        for r in grok["runners"]:
            _append(sdir(queue) / "grok_offline_sim_violations.tsv", f"{iso(when)}\tgrok-runner\t{r['cmd']}")
        event(queue, "grok-sim-violation", f"Grok-started runner(s): {len(grok['runners'])}")
    mode, reasons = effective_mode(queue, st, when)
    measured, mreasons, metrics = measured_mode(usage_rows(queue), when)
    st.update({"mode": mode, "reasons": reasons, "measured_mode": measured,
               "measured_reasons": mreasons, "usage": metrics, "updated": iso(when)})
    result = {"mode": mode, "prev": prev, "grok_shells": len(grok["shells"]), "actions": []}
    if mode != prev:
        blog(queue, f"mode {prev} -> {mode}: {'; '.join(reasons)}")
        event(queue, "grok-mode", f"{prev} -> {mode}: {'; '.join(reasons)}")
        if mode == "OFFLINE":
            st["offline_since"] = (sim or {}).get("start") or iso(when)
        if prev == "OFFLINE" and st.get("offline_since"):
            s = write_away_report(queue, parse_time(st["offline_since"]), when)
            result["actions"].append(f"away-report verified={s['verified']}")
            st["last_away_report"] = iso(when)
            st["offline_since"] = None
    if sim:
        held = gate_ready(queue, sim)
        if held:
            result["actions"].append(f"held={len(held)}")
        inj_at = parse_time(sim.get("start"))
        if sim.get("inject_failure") and not sim.get("injected") and inj_at and when >= inj_at + dt.timedelta(minutes=2):
            if not dry_run:
                folder = stage_injected_failure(queue, when)
                sim["injected"] = {"folder": str(folder), "at": iso(when)}
                _write_atomic(sdir(queue) / "grok_offline_sim.json", json.dumps(sim, indent=2) + "\n")
                result["actions"].append(f"injected {folder.name}")
        pub_at = parse_time(sim.get("publish_after"))
        if pub_at and when >= pub_at and not sim.get("mid_published"):
            # Mid-window proof row: written by the Mini, not by Grok.
            write_away_report(queue, parse_time(sim["start"]), when, title="Controlled Grok OFFLINE test (mid-window)")
            sim["mid_published"] = iso(when)
            sim["publish_now"] = True
            _write_atomic(sdir(queue) / "grok_offline_sim.json", json.dumps(sim, indent=2) + "\n")
            result["actions"].append("sim mid-window row queued")
    if mode == "OFFLINE":
        result["actions"].append("discovery:" + offline_discovery(queue, st, when, dry_run))
        last = parse_time(st.get("last_away_refresh"))
        if not last or (when - last).total_seconds() >= AWAY_REFRESH_MIN * 60:
            since = parse_time(st.get("offline_since")) or when - dt.timedelta(hours=1)
            # Refresh the file only; the Sheet row is written at the end of the window.
            s = summarize(queue, since, when)
            _write_atomic(sdir(queue) / "while_grok_away.md",
                          f"# While Grok is away (live, refreshed {stamp(when)})\n\nSince {s['since']}: launched {s['launched']}, verify_gate PASS {s['verified']}, not passed {s['not_passed']}, recovery actions {len(s['retries'])}, staging events {len(s['staged_events'])}, alerts {len(s['alerts'])}. Backlog {s['eligible_ready']} ready, {s['next_queue']} next-queue, runway {s['runway_hours']} h.\n")
            st["last_away_refresh"] = iso(when)
    # Close a finished simulation (window end passed).
    simfile = load_sim(queue)
    if simfile and not simfile.get("ended_at") and parse_time(simfile.get("end")) and when >= parse_time(simfile["end"]):
        result["actions"].append(finish_sim(queue, when))
    # Hourly efficiency upsert for today; publish yesterday's final row once.
    last_eff = parse_time(st.get("last_efficiency"))
    if not dry_run and (not last_eff or (when - last_eff).total_seconds() >= 3600):
        try:
            upsert_efficiency(queue, efficiency_row(queue, when.strftime("%Y-%m-%d"), when=when))
            y = (when - dt.timedelta(days=1)).strftime("%Y-%m-%d")
            if st.get("efficiency_published") != y and when.hour >= 0 and st.get("efficiency_seen_day") == y:
                row = efficiency_row(queue, y, when=when)
                upsert_efficiency(queue, row)
                publish_outbox(queue, "Grok Efficiency", [str(row[k]) for k in EFF_FIELDS])
                st["efficiency_published"] = y
            st["efficiency_seen_day"] = when.strftime("%Y-%m-%d")
        except Exception as error:  # noqa: BLE001
            blog(queue, f"efficiency error {type(error).__name__}: {error}")
        st["last_efficiency"] = iso(when)
    # Mini-side Google write: hand outbox rows to one screen-lane job.
    if not dry_run and outbox_rows(queue):
        last_pub = parse_time(st.get("last_screen_publish"))
        if not last_pub or (when - last_pub).total_seconds() >= 3600 or simfile.get("publish_now"):
            folder = stage_screen_publish(queue, when=when)
            if folder:
                st["last_screen_publish"] = iso(when)
                if simfile.get("publish_now"):
                    simfile["publish_now"] = False
                    _write_atomic(sdir(queue) / "grok_offline_sim.json", json.dumps(simfile, indent=2) + "\n")
                result["actions"].append(f"screen-publish {folder.name}")
    if not dry_run:
        try:
            if refresh_brief_cache(queue, when):
                result["actions"].append("brief-cache refresh")
        except OSError:
            pass
    save_state(queue, st)
    return result


# ---------------------------------------------------------------- simulation
INJECT_VERIFY = """#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
A=$(cat ATTEMPT 2>/dev/null || echo 1)
if [ "$A" -lt 2 ]; then
  echo "INJECTED FAILURE: attempt $A fails VERIFY on purpose (Grok OFFLINE proof, t1098u)"
  exit 1
fi
test -f RESULT.md
head -1 RESULT.md | grep -q '^STATUS: SUCCESS$'
grep -q 'grok offline proof' evidence/proof.txt
echo "PASS on attempt $A"
"""


def _allocate_id(queue: Path) -> str:
    try:
        r = subprocess.run([sys.executable, str(Path(queue) / "tools" / "task_ids.py"), "--allocate", "1"],
                           capture_output=True, text=True, timeout=60)
        m = re.search(r"T-(\d+)", r.stdout)
        if m:
            return f"T-{m.group(1)}"
    except (OSError, subprocess.SubprocessError):
        pass
    return "T-9" + now_et().strftime("%H%M%S")


def stage_injected_failure(queue: Path, when=None, tid: str | None = None) -> Path:
    """Mini-side chaos drill: a harmless task whose first attempt fails VERIFY on
    purpose, so the attempt lifecycle must recover it with no Grok involvement."""
    when = now_et(when)
    tid = tid or _allocate_id(queue)
    folder = Path(queue) / "ready" / f"{tid}-grok-offline-injected-failure"
    (folder / "evidence").mkdir(parents=True, exist_ok=True)
    (folder / "TASK.md").write_text(
        f"# {tid} Grok OFFLINE proof: injected failure and recovery\n\n"
        f"Board row: {tid} on the Agent Task Board.\n\n"
        "Purpose: prove the Mini recovers a failed job with no Grok involvement (Rodney t1098u, Nov 20 2026).\n"
        "Outcome: evidence/proof.txt exists and RESULT.md reports SUCCESS. Attempt 1 fails VERIFY on purpose; "
        "the attempt lifecycle must requeue it and attempt 2 must pass.\n\n"
        "Steps:\n1. Write the output of `date` and the line \"grok offline proof\" into evidence/proof.txt.\n"
        "2. Write RESULT.md. First line exactly `STATUS: SUCCESS`. Then one line saying evidence/proof.txt was written, "
        "a `## ATTEMPTS` section with one line, and a section headed exactly `## How we verified` naming two checks: "
        "the file exists, and it contains \"grok offline proof\".\n\n"
        "Rules: do nothing else. No network, no browser, no sends, no purchases. Plain text, no em dashes or en dashes.\n",
        encoding="utf-8")
    (folder / "APPROVED").write_text(
        "Approved by: grok_budget.py chaos drill (Rodney t1098u, Nov 20 2026 9:21 PM ET: prove failures recover without Grok)\n"
        f"Approved at: {now_et(when).strftime('%Y-%m-%d %H:%M')}\nBoard row: {tid}\n", encoding="utf-8")
    for name, value in (("LANE", "headless"), ("MODEL", "gpt-6-luna"), ("EFFORT", "low"),
                        ("ESTIMATE_MIN", "5"), ("TIMEOUT_MIN", "10"), ("VALUE", "A")):
        (folder / name).write_text(value + "\n", encoding="utf-8")
    (folder / "VERIFY.sh").write_text(INJECT_VERIFY, encoding="utf-8")
    (folder / "VERIFY.sh").chmod(0o755)
    stamp_provenance(folder, "grok_budget.py chaos drill")
    event(queue, "grok-sim-injected-failure", f"{folder.name} staged; attempt 1 will fail VERIFY on purpose")
    return folder


def start_sim(queue: Path, minutes: int, when=None, publish_after_min: int = 25, inject_failure: bool = False) -> dict:
    when = now_et(when)
    sim = {"start": iso(when), "end": iso(when + dt.timedelta(minutes=minutes)), "minutes": minutes,
           "publish_after": iso(when + dt.timedelta(minutes=publish_after_min)),
           "inject_failure": inject_failure,
           "baseline": {"eligible_ready": eligible_ready(queue), "next_queue": next_queue_count(queue)}}
    _write_atomic(sdir(queue) / "grok_offline_sim.json", json.dumps(sim, indent=2) + "\n")
    for name in ("grok_offline_sim_held.tsv", "grok_offline_sim_violations.tsv"):
        p = sdir(queue) / name
        if p.exists():
            p.rename(p.with_name(p.name + "." + when.strftime("%Y%m%d-%H%M")))
    blog(queue, f"SIM START OFFLINE {sim['start']} -> {sim['end']}")
    event(queue, "grok-sim-start", f"OFFLINE window {sim['start']} -> {sim['end']}")
    return sim


def finish_sim(queue: Path, when=None) -> str:
    when = now_et(when)
    sim = load_sim(queue)
    start, end = parse_time(sim["start"]), min(parse_time(sim["end"]), when)
    released = release_sim_holds(queue)
    s = write_away_report(queue, start, end, title="Controlled Grok OFFLINE test")
    st = load_state(queue)
    st["offline_since"] = None  # the test row is the catch-up row; no second row on the next tick
    save_state(queue, st)
    sim.update({"ended_at": iso(when), "released_holds": released, "summary": {
        k: s[k] for k in ("launched", "verified", "not_passed", "eligible_ready", "next_queue", "runway_hours")},
        "retries": len(s["retries"]), "staged_events": len(s["staged_events"])})
    _write_atomic(sdir(queue) / "grok_offline_sim.json", json.dumps(sim, indent=2) + "\n")
    blog(queue, f"SIM END released={len(released)} verified={s['verified']} retries={len(s['retries'])}")
    event(queue, "grok-sim-end", f"verified={s['verified']} retries={len(s['retries'])} staged={len(s['staged_events'])} released_holds={len(released)}")
    return f"sim-ended verified={s['verified']}"


# ---------------------------------------------------------------- CLI
def pace(queue: Path, reserve_pct: float = 20.0) -> dict | None:
    """Single source of Grok pace, from state/grok_usage.csv: cycle average, last interval, sustainable pace.
    None when there is no usable reading."""
    rows = [r for r in usage_rows(queue) if r.get("weekly_pct")]
    if not rows:
        return None
    last = rows[-1]
    try:
        pct = float(last["weekly_pct"])
    except (TypeError, ValueError):
        return None
    t_last, reset = parse_time(last.get("ts_et")), parse_time(last.get("reset_at"))
    if not t_last or not reset:
        return None
    start = reset - dt.timedelta(days=7)
    days = (t_last - start).total_seconds() / 86400
    if days <= 0.25:
        return None
    out = {"avg_pct_per_day": pct / days, "pct": pct, "days": days, "cycle_start": start,
           "last_pct_per_day": None, "last_delta": None, "last_hours": None,
           "reserve_pct": reserve_pct, "sustain_pct_per_day": (100.0 - reserve_pct) / 7.0}
    cyc = [r for r in rows if r.get("reset_at") == last.get("reset_at") and parse_time(r.get("ts_et"))]
    if len(cyc) >= 2:
        a, b = cyc[-2], cyc[-1]
        h = (parse_time(b["ts_et"]) - parse_time(a["ts_et"])).total_seconds() / 3600
        if h >= 1:
            d = float(b["weekly_pct"]) - float(a["weekly_pct"])
            out.update(last_pct_per_day=d / h * 24, last_delta=d, last_hours=h)
    return out


def pace_text(p: dict | None) -> str:
    if not p:
        return "pace: no usable readings in state/grok_usage.csv"
    last = ("n/a" if p["last_pct_per_day"] is None else f"{p['last_pct_per_day']:.1f}%/day")
    return (f"cycle_average={p['avg_pct_per_day']:.1f}%/day last_interval={last} "
            f"sustainable={p['sustain_pct_per_day']:.1f}%/day (reserve {p['reserve_pct']:.0f}%)")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--queue", default=str(QUEUE_DEFAULT))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pace")
    sub.add_parser("tick").add_argument("--dry-run", action="store_true")
    p = sub.add_parser("status"); p.add_argument("--json", action="store_true")
    p = sub.add_parser("usage")
    p.add_argument("--weekly-pct", type=float); p.add_argument("--reset")
    p.add_argument("--extra-credits", type=float); p.add_argument("--on-demand-share", type=float)
    p.add_argument("--csv"); p.add_argument("--source", default="manual")
    p = sub.add_parser("heartbeat"); p.add_argument("--source", required=True); p.add_argument("--detail", default="")
    p = sub.add_parser("gate"); p.add_argument("--class", dest="klass", default="routine")
    p = sub.add_parser("force"); p.add_argument("--mode", choices=MODES); p.add_argument("--minutes", type=int)
    p.add_argument("--clear", action="store_true"); p.add_argument("--reason", default="manual")
    p = sub.add_parser("sim-start"); p.add_argument("--minutes", type=int, default=75)
    p.add_argument("--publish-after", type=int, default=25)
    p.add_argument("--inject-failure", action="store_true")
    sub.add_parser("sim-end")
    p = sub.add_parser("away-report"); p.add_argument("--since")
    p = sub.add_parser("efficiency"); p.add_argument("--date"); p.add_argument("--grok-day-pct", type=float)
    p.add_argument("--interventions", type=int); p.add_argument("--publish", action="store_true")
    p = sub.add_parser("intervention"); p.add_argument("--note", required=True)
    p = sub.add_parser("digest"); p.add_argument("--minutes", type=int, default=60)
    p = sub.add_parser("stamp-provenance"); p.add_argument("dir"); p.add_argument("--script", default="manual")
    a = ap.parse_args(argv)
    q = Path(a.queue)
    if a.cmd == "pace":
        print(pace_text(pace(q)))
    elif a.cmd == "tick":
        print(json.dumps(tick(q, dry_run=a.dry_run)))
    elif a.cmd == "status":
        st = load_state(q)
        if a.json:
            print(json.dumps(st, indent=2))
        else:
            print(f"mode={st.get('mode')} measured={st.get('measured_mode')} last_heartbeat={st.get('last_heartbeat')}"
                  f" usage={st.get('usage')} reasons={'; '.join(st.get('reasons', []))}")
    elif a.cmd == "usage":
        if a.csv:
            print(f"imported {import_usage_csv(q, Path(a.csv))} rows")
        else:
            if a.weekly_pct is None or not a.reset:
                ap.error("usage needs --weekly-pct and --reset, or --csv")
            print(record_usage(q, a.weekly_pct, a.reset, a.extra_credits, a.on_demand_share, a.source))
        print(measured_mode(usage_rows(q)))
    elif a.cmd == "heartbeat":
        record_heartbeat(q, a.source, a.detail)
        print("ok")
    elif a.cmd == "gate":
        ok, why = gate(q, a.klass)
        print(why)
        return 0 if ok else 3
    elif a.cmd == "force":
        st = load_state(q)
        if a.clear:
            st.pop("force", None)
        else:
            until = iso(now_et() + dt.timedelta(minutes=a.minutes)) if a.minutes else None
            st["force"] = {"mode": a.mode, "until": until, "reason": a.reason}
        save_state(q, st)
        print(st.get("force"))
    elif a.cmd == "sim-start":
        print(json.dumps(start_sim(q, a.minutes, publish_after_min=a.publish_after, inject_failure=a.inject_failure)))
    elif a.cmd == "sim-end":
        print(finish_sim(q))
    elif a.cmd == "away-report":
        since = parse_time(a.since) or parse_time(load_state(q).get("offline_since")) or now_et() - dt.timedelta(hours=8)
        s = write_away_report(q, since)
        print(f"verified={s['verified']} launched={s['launched']} -> {sdir(q) / 'while_grok_away.md'}")
    elif a.cmd == "efficiency":
        date = a.date or now_et().strftime("%Y-%m-%d")
        row = efficiency_row(q, date, a.grok_day_pct, a.interventions)
        upsert_efficiency(q, row)
        if a.publish:
            print(publish_outbox(q, "Grok Efficiency", [str(row[k]) for k in EFF_FIELDS]))
        print(json.dumps(row))
    elif a.cmd == "digest":
        print(digest(q, a.minutes))
    elif a.cmd == "intervention":
        _append(sdir(q) / "rodney_interventions.tsv", f"{iso(now_et())}\t{a.note}")
        print("ok")
    elif a.cmd == "stamp-provenance":
        print(stamp_provenance(Path(a.dir), a.script))
    return 0


if __name__ == "__main__":
    sys.exit(main())
