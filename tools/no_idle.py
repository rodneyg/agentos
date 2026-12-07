#!/usr/bin/env python3
"""No-idle rule (rules/NO_IDLE_RULE.md, Rodney voice Dec 4 2026 7:4x PM ET).

No lane sits idle while the queue holds work it could run. Called by work_feeder.py on every pass
(launchd com.exampleowner.agentqueue.work-feeder, every 240 s). This module has no loop of its own.

Per lane: idle = free slots under the live effective cap AND eligible tickets AND no legitimate hold.
Legitimate holds (never violations): PAUSED / STOP_LAUNCH / CUTOFF, meeting pause, HID yield on the
screen and Muse lanes (Rodney active in the last 5 min), Claude weekly quota at the pacer ceiling,
load-aware caps (a full lane is not idle).
Idle more than GRACE_SEC (10 min) -> one auto-fill attempt (dispatcher kickstart, or a Claude pacer tick)
plus a log row. Still idle REATTEMPT_SEC after the attempt -> one routine item in the health sweep inbox
(digest only, never severe), at most once per lane per 6 h. Also flags T- folders in ready/ the dispatcher
cannot parse (TASK_NAME) once they are older than 30 min.
Never deletes, never sends, never raises a cap.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ET = dt.timezone(dt.timedelta(hours=-5))
GRACE_SEC = 600
REATTEMPT_SEC = 600
UNPARSED_SEC = 1800
DIGEST_EVERY_SEC = 6 * 3600
HID_YIELD_SEC = 300
# Mirror of dispatch_pass.py TASK_NAME (read-only copy; dispatch_pass.py stays the authority).
TASK_NAME = re.compile(r"(T-[0-9]{3,})-[a-z0-9]+(?:-[a-z0-9]+)*-?")
STATE_REL = "state/no-idle-state.json"
TSV_REL = "state/no-idle.tsv"
STATUS_REL = "state/no-idle-status.json"
INBOX_REL = "state/health-sweep/inbox"
DISPATCHER_LABEL = "com.exampleowner.agentqueue.dispatcher"
TSV_HEADER = "when\tlane\tevent\tcap\tlive\teligible\tidle_min\tdetail\n"


def stamp(ts=None) -> str:
    return dt.datetime.fromtimestamp(ts or time.time(), ET).strftime("%Y-%m-%d %H:%M ET")


def _load(p: Path, default):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return default


def _save(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True, default=str) + "\n")
    tmp.replace(p)


def hid_idle_sec():
    try:
        out = subprocess.run(["ioreg", "-c", "IOHIDSystem"], capture_output=True, text=True, timeout=10).stdout
        m = re.search(r'"HIDIdleTime" = (\d+)', out)
        return int(m.group(1)) / 1e9 if m else None
    except Exception:  # noqa: BLE001
        return None


def _int(v, d=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return d


def lanes(q: Path, caps: dict, util: dict, pause: dict, hid=None) -> list[dict]:
    g = _load(q / "dispatch" / "capacity-guardian.state.json", {}).get("lanes", {})
    pacer = _load(q / "state" / "CLAUDE_PACER.json", {})
    strained = "strained" in str(caps.get("headless_state", "")) or _int(caps.get("pressure_level")) >= 3
    glob_hold = next((f for f in ("PAUSED", "STOP_LAUNCH", "CUTOFF") if pause.get(f)), None)
    meeting = bool(pause.get("MEETING_PAUSE")) or (q / "MEETING_SCREEN_HOLD").exists()
    out = []

    def add(name, cap, live, elig, hold=None, since=0.0, note=""):
        if glob_hold:
            hold = f"{glob_hold} flag present"
        out.append({"lane": name, "cap": cap, "live": live, "eligible": elig, "free": max(0, cap - live),
                    "hold": hold, "guardian_idle_since": since or 0.0, "note": note})

    eff, cfg = _int(caps.get("codex_effective")), _int(caps.get("codex_configured"))
    h_live, h_elig = _int(util.get("codex_live")), _int(util.get("codex_eligible"))
    add("codex-local", eff, h_live, h_elig, note=f"configured {cfg}, load-aware {eff} ({caps.get('headless_state') or 'ok'})",
        since=(g.get("headless") or {}).get("idle_since", 0))
    add("codex-cloud", _int(util.get("cloud_slots")) or _int(caps.get("cloud")), _int(util.get("cloud_live")),
        _int(util.get("cloud_eligible")), since=(g.get("cloud") or {}).get("idle_since", 0))
    c_cap = min(_int(caps.get("claude")), 2) if strained else _int(caps.get("claude"))
    overflow = max(0, h_elig - max(0, eff - h_live))
    c_hold = None
    if pacer.get("throttle") and not pacer.get("active_window"):
        c_hold = f"Claude quota: {pacer.get('window_reason') or 'pacer throttle'}"
    add("claude", c_cap, _int(util.get("claude_live")), overflow, hold=c_hold,
        note=str(util.get("claude_provider") or ""))
    hid_s = hid if hid is not None else hid_idle_sec()
    for name, cap in (("gemini", _int(caps.get("gemini"), 2)), ("screen", 1), ("muse", 1), ("instinct", 1), ("dots", 1)):
        gl = g.get(name) or {}
        hold = None
        if name in ("screen", "muse"):
            if meeting:
                hold = "meeting guard"
            elif hid_s is not None and hid_s < HID_YIELD_SEC:
                hold = f"HID yield: Rodney active {int(hid_s)} s ago"
        live = _int(gl.get("last_live"))
        if name == "gemini":  # guardian state can lag 10+ min; capacity_view (util) is read this pass
            live = max(live, _int(util.get("gemini_live")))
        add(name, cap, live, _int(gl.get("last_eligible")), hold=hold,
            since=gl.get("idle_since", 0), note=str(gl.get("last_why") or ""))
    return out


def _tsv(q: Path, row: list) -> None:
    p = q / TSV_REL
    new = not p.exists()
    with p.open("a") as fh:
        if new:
            fh.write(TSV_HEADER)
        fh.write("\t".join(str(x).replace("\t", " ").replace("\n", " ") for x in row) + "\n")


def _inbox(q: Path, key: str, title: str, detail: str, dry: bool) -> str:
    d = q / INBOX_REL
    name = f"no-idle-{re.sub(r'[^a-z0-9]+', '-', key.lower())}-{int(time.time())}.json"
    if not dry:
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(json.dumps({"id": f"no-idle:{key}", "source": "no-idle", "title": title,
                                          "detail": detail, "auto": "work_feeder no-idle auto-fill attempted"}) + "\n")
    return name


def default_kick(q: Path, lane: str) -> str:
    if lane == "claude":
        p = subprocess.run([sys.executable, str(q / "tools" / "claude_pacer.py"), "--queue", str(q), "tick"],
                           capture_output=True, text=True, timeout=120)
        return f"claude_pacer tick rc={p.returncode}"
    p = subprocess.run(["launchctl", "kickstart", f"gui/{os.getuid()}/{DISPATCHER_LABEL}"],
                       capture_output=True, text=True, timeout=30)
    return f"dispatcher kickstart rc={p.returncode}{(' ' + p.stderr.strip()[:120]) if p.returncode else ''}"


def unparsed_folders(q: Path, now: float) -> list[tuple[str, int]]:
    out = []
    rd = q / "ready"
    for e in rd.iterdir() if rd.is_dir() else []:
        if not e.is_dir() or not e.name.startswith("T-") or TASK_NAME.fullmatch(e.name):
            continue
        if (e / "RESULT.md").exists() or (e / "HOLD").exists():
            continue
        age = now - e.stat().st_mtime
        if age >= UNPARSED_SEC:
            out.append((e.name, int(age // 60)))
    return out


def check(q: Path, caps: dict, util: dict, pause: dict, dry: bool = False, now: float | None = None,
          kick=None, hid=None) -> dict:
    q = Path(q)
    now = now or time.time()
    kick = kick or default_kick
    st = _load(q / STATE_REL, {"lanes": {}, "unparsed": {}})
    st.setdefault("lanes", {})
    st.setdefault("unparsed", {})
    rows, events = lanes(q, caps, util, pause, hid=hid), []
    for r in rows:
        name = r["lane"]
        ls = st["lanes"].get(name) or {}
        idle = r["free"] > 0 and r["eligible"] > 0 and not r["hold"]
        r["state"] = "working" if r["live"] > 0 and not idle else ("idle-with-work" if idle else
                     ("held" if r["hold"] and r["eligible"] > 0 else "idle-empty" if r["free"] > 0 else "full"))
        if r["live"] > 0 and r["free"] == 0:
            r["state"] = "full"
        if not idle:
            if ls.get("first_seen"):
                mins = int((now - ls["first_seen"]) // 60)
                _tsv(q, [stamp(now), name, "resolved", r["cap"], r["live"], r["eligible"], mins,
                         r["hold"] or r["state"]]) if not dry else None
                events.append(f"{name}: resolved after {mins} min")
            st["lanes"][name] = {}
            continue
        first = ls.get("first_seen") or (r["guardian_idle_since"] if 0 < r["guardian_idle_since"] < now else now)
        ls["first_seen"] = first
        dur = now - first
        r["idle_min"] = int(dur // 60)
        if not ls.get("logged_start"):
            _tsv(q, [stamp(now), name, "idle-start", r["cap"], r["live"], r["eligible"], r["idle_min"], r["note"]]) if not dry else None
            ls["logged_start"] = True
        if dur >= GRACE_SEC and now - float(ls.get("last_attempt", 0)) >= REATTEMPT_SEC:
            detail = "dry-run" if dry else kick(q, name)
            ls["last_attempt"] = now
            ls["attempts"] = int(ls.get("attempts", 0)) + 1
            _tsv(q, [stamp(now), name, "auto-fill", r["cap"], r["live"], r["eligible"], r["idle_min"], detail]) if not dry else None
            events.append(f"{name}: auto-fill attempt {ls['attempts']} ({detail})")
        if int(ls.get("attempts", 0)) >= 2 and now - float(ls.get("last_digest", 0)) >= DIGEST_EVERY_SEC:
            title = f"Lane {name} idle {r['idle_min']} min with {r['eligible']} eligible tickets after {ls['attempts']} auto-fill attempts"
            f = _inbox(q, name, title, f"cap {r['cap']}, live {r['live']}; {r['note']}. Log: {TSV_REL}.", dry)
            ls["last_digest"] = now
            _tsv(q, [stamp(now), name, "digest", r["cap"], r["live"], r["eligible"], r["idle_min"], f]) if not dry else None
            events.append(f"{name}: unresolved, routine digest item {f}")
        st["lanes"][name] = ls
    flagged = []
    for fname, age_min in unparsed_folders(q, now):
        last = float(st["unparsed"].get(fname, 0))
        if now - last >= DIGEST_EVERY_SEC:
            f = _inbox(q, "unparsed-" + fname, f"Task folder {fname} cannot be parsed by the dispatcher ({age_min} min in ready)",
                       "Name must match T-<digits>-slug (dispatch_pass.py TASK_NAME); self_recovery.py normalizes it, "
                       "or rename it by hand (move, never delete).", dry)
            st["unparsed"][fname] = now
            _tsv(q, [stamp(now), "dispatcher", "unparsed-folder", "", "", "", age_min, f"{fname} -> {f}"]) if not dry else None
            flagged.append(fname)
    st["last_run"] = stamp(now)
    res = {"when": stamp(now), "lanes": rows, "events": events, "unparsed_flagged": flagged}
    if not dry:
        _save(q / STATE_REL, st)
        _save(q / STATUS_REL, res)
    return res
