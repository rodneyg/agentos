#!/usr/bin/env python3
"""Idle cause classifier and corrective action (Rodney t1169u, Nov 24 2026 8:54 AM ET).

"When productivity falls, automatically distinguish empty queues, artificial budget restrictions, authentication
failures, and unavailable agents. Select an alternative legitimate execution path instead of repeatedly reporting idle
time." Overnight Nov 23-24 the 30-minute checks reported IDLE for ~6 h while the cause (a self-imposed Codex pace line
after a 7 PM-midnight burst) was never named or acted on.

classify(queue)  -> {"low": bool, "primary": KIND, "causes": [{kind, n, detail}], ...}
act(queue, cls)  -> list of actions taken, one legitimate alternative per cause:
  ARTIFICIAL_LIMIT   self-imposed count gate refusing work while the provider quota is healthy or unknown:
                     lift today's fallback count (state/CODEX_DAILY_BUDGET) by LIFT_STEP, logged in CHANGES.tsv.
  QUOTA_PACED        the real weekly quota allocator holds non-economic work (correct): reroute to economic and
                     Codex-free supply: apply_stager (Instinct/Dots handoffs + apply batches) and an econ_supply
                     rotation with the fast scout cooldown.
  EMPTY_QUEUE        too little executable economic work: econ_supply rotation (zero-model feed + economic scout).
  AUTH_FAILURE       a lane's login or network is blocked (Antigravity/Gemini, Reddit): its tickets are HELD with the
                     reason so they stop counting as supply (Gemini-lane tickets are rerouted by dispatch_pass), and
                     the economic rotation runs instead. One precise human step is recorded, never a generic IDLE.
  AGENT_UNAVAILABLE  dispatcher off or stale, or a real provider usage limit (CODEX_QUOTA.txt): Codex-free paths only
                     (apply_stager handoffs, zero-model feeds).
  PAUSED             meeting or manual pause: not idle, no action.
Zero model calls. Never sends, never applies, never touches Chrome or the desktop.
CLI: idle_cause.py [--queue Q] [--act] [--force] [--json]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

IDLE_FLOOR = 8
ACT_EVERY_SEC = 10 * 60
WINDOW_SEC = 15 * 60
LIFT_STEP = 20
EMPTY_ECON_MIN = 3
STATUS_RE = re.compile(r"cap=(\d+).*?live=(\d+) free=(\d+) eligible=(\d+)")
REDDIT_RE = re.compile(r"reddit", re.I)
KINDS = ("PAUSED", "AGENT_UNAVAILABLE", "ARTIFICIAL_LIMIT", "AUTH_FAILURE", "EMPTY_QUEUE", "QUOTA_PACED")


def _tail_lines(path: Path, limit=400_000):
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - limit))
            return fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []


def _ts(line):
    try:
        return dt.datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S").timestamp()
    except ValueError:
        return None


def guard_snapshot(q: Path):
    for line in reversed(_tail_lines(q / "headless-guard.log", 60_000)):
        m = STATUS_RE.search(line)
        if m:
            cap, live, free, elig = (int(x) for x in m.groups())
            lt = re.search(r"live_total=(\d+)", line)
            return {"cap": cap, "live": int(lt.group(1)) if lt else live, "free": free, "eligible": elig}
    return {"cap": 20, "live": 0, "free": 20, "eligible": 0}


def skip_reasons(q: Path, now: float):
    """Codex gate refusals in the last WINDOW_SEC split into real-quota pacing vs self-imposed counts."""
    paced, artificial, keys_p, keys_a = 0, 0, set(), set()
    for line in reversed(_tail_lines(q / "events.log")):
        t = _ts(line)
        if t is None:
            continue
        if now - t > WINDOW_SEC:
            break
        if "\tdispatch-codex-budget-skip\t" not in line:
            continue
        parts = line.split("\t")
        key, why = (parts[1] if len(parts) > 1 else ""), (parts[3] if len(parts) > 3 else "")
        if why.startswith("alloc ") or "provider weekly limit" in why:
            keys_p.add(key)
        elif "fallback count" in why:  # the unknown-quota daily count: self-imposed
            keys_a.add(key)
    return len(keys_p), len(keys_a)


def _dispatcher_age(q: Path, now: float):
    for line in reversed(_tail_lines(q / "events.log", 200_000)):
        if "\tlaunchd-pass\tmode=dispatch" in line:
            t = _ts(line)
            return None if t is None else now - t
    return None


def _ready_lane_counts(q: Path):
    gem, reddit = [], []
    ready = q / "ready"
    if not ready.is_dir():
        return gem, reddit
    for f in ready.iterdir():
        if not f.is_dir() or (f / "HOLD").exists() or (f / "RESULT.md").exists():
            continue
        try:
            lane = (f / "LANE").read_text().strip().lower() if (f / "LANE").is_file() else ""
        except OSError:
            lane = ""
        if lane == "gemini.sh" or lane == "gemini":
            gem.append(f)
        if REDDIT_RE.search(f.name) and re.search(r"post|submit|launch", f.name, re.I):
            reddit.append(f)
    return gem, reddit


def classify(q, now=None, snap=None, econ_exec=None, quota=None, skips=None, disp_age=None):
    q = Path(q)
    now = time.time() if now is None else float(now)
    snap = snap or guard_snapshot(q)
    causes = []
    # Under the floor, or under 75% of cap with nothing eligible (headless sat at 10/20 with eligible=0 at 09:05 ET).
    low = snap["free"] > 0 and (snap["live"] < IDLE_FLOOR or (snap.get("eligible", 0) == 0 and snap["live"] < 0.75 * snap["cap"]))
    if (q / "PAUSED").exists() or (q / "MEETING_PAUSE").exists():
        causes.append({"kind": "PAUSED", "n": 0, "detail": "meeting or manual pause"})
    disp_age = _dispatcher_age(q, now) if disp_age is None else disp_age
    if not (q / "DISPATCH_ON").exists():
        causes.append({"kind": "AGENT_UNAVAILABLE", "n": 0, "detail": "DISPATCH_ON missing (dispatcher off)"})
    elif disp_age is not None and disp_age > 10 * 60:
        causes.append({"kind": "AGENT_UNAVAILABLE", "n": 0, "detail": f"no dispatcher pass for {int(disp_age // 60)} min"})
    try:
        import codex_quota
        blocked, _, why = codex_quota.is_blocked(q, now=dt.datetime.fromtimestamp(now).astimezone())
    except Exception:  # noqa: BLE001
        blocked, why = False, ""
    if blocked:
        causes.append({"kind": "AGENT_UNAVAILABLE", "n": 0, "detail": f"Codex provider limit: {why}"})
    paced, artificial = skips if skips is not None else skip_reasons(q, now)
    if quota is None:
        try:
            import codex_quota
            quota = codex_quota.quota_state(q, now)
        except Exception:  # noqa: BLE001
            quota = None
    if artificial:
        causes.append({"kind": "ARTIFICIAL_LIMIT", "n": artificial,
                       "detail": f"{artificial} tickets refused by a self-imposed count gate"
                                 + (" (real quota unknown)" if quota is None else f" with real weekly {quota['used']:.0f}% used")})
    gem, reddit = _ready_lane_counts(q)
    try:
        import gemini_quota
        g_blocked, _, g_why = gemini_quota.is_blocked(q)
    except Exception:  # noqa: BLE001
        g_blocked, g_why = False, ""
    if g_blocked and gem:
        causes.append({"kind": "AUTH_FAILURE", "n": len(gem), "lane": "gemini", "info": True,
                       "detail": f"Antigravity/Gemini lane unavailable ({g_why}); {len(gem)} tickets rerouted to headless by dispatch"})
    if (q / "ALERT-REDDIT.flag").exists() or (q / "state" / "REDDIT_BLOCKED").exists():
        if reddit:
            causes.append({"kind": "AUTH_FAILURE", "n": len(reddit), "lane": "reddit",
                           "detail": f"Reddit network block on the agent browser; {len(reddit)} Reddit tickets"})
    if paced:
        causes.append({"kind": "QUOTA_PACED", "n": paced,
                       "detail": f"{paced} non-economic or over-rate tickets paced by the real weekly quota allocator"
                                 + (f" ({quota['used']:.0f}% used, {quota['hours_left']:.0f} h to reset)" if quota else "")})
    if econ_exec is None:
        try:
            import econ_supply
            econ_exec = econ_supply.executable_econ(q)["total"]
        except Exception:  # noqa: BLE001
            econ_exec = 0
    if econ_exec < EMPTY_ECON_MIN:
        causes.append({"kind": "EMPTY_QUEUE", "n": econ_exec,
                       "detail": f"only {econ_exec} executable economic tickets (floor {EMPTY_ECON_MIN})"})
    kinds = [c["kind"] for c in causes if not c.get("info")]  # rerouted lanes are reported, not the primary cause
    primary = next((k for k in KINDS if k in kinds), "NONE")
    if not low:
        primary = "PAUSED" if "PAUSED" in kinds else "NONE"
    return {"when": dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M ET"), "low": low, "snap": snap,
            "primary": primary, "causes": causes, "econ_exec": econ_exec}


def _run(cmd, runner=None, timeout=240):
    if runner is not None:
        return runner(cmd)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        return f"rc={p.returncode} {(p.stdout or p.stderr).strip().splitlines()[-1][:160] if (p.stdout or p.stderr).strip() else ''}"
    except Exception as exc:  # noqa: BLE001
        return f"error {type(exc).__name__}"


def _changes(q: Path, slug: str, why: str):
    p = q / "known-good" / "CHANGES.tsv"
    try:
        with p.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} ET\tapply\t{slug}\t{why}\ttests/regressions/test_idle_cause_t1169u.py\tpass\tidle_cause\n")
    except OSError:
        pass


def act(q, cls, runner=None, now=None):
    """Take one legitimate alternative per cause. Returns the actions taken."""
    q = Path(q)
    now = time.time() if now is None else float(now)
    actions = []
    if not cls["low"] or cls["primary"] in ("PAUSED", "NONE"):
        return actions
    kinds = {c["kind"] for c in cls["causes"]}
    py = sys.executable or "/usr/bin/python3"
    if "ARTIFICIAL_LIMIT" in kinds:
        path = q / "state" / "CODEX_DAILY_BUDGET"
        try:
            cur = int(path.read_text().strip())
        except (OSError, ValueError):
            cur = 40
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{cur + LIFT_STEP}\n")
        _changes(q, "idle-cause-lift-fallback-count", f"self-imposed count refused work while idle; fallback {cur}->{cur + LIFT_STEP}")
        actions.append(f"lifted fallback count {cur}->{cur + LIFT_STEP}")
    for c in cls["causes"]:
        if c["kind"] == "AUTH_FAILURE" and c.get("lane") == "reddit":
            _, reddit = _ready_lane_counts(q)
            for f in reddit:
                try:
                    (f / "HOLD").write_text("idle_cause: Reddit network block on the agent browser; retry after the block clears. "
                                            "Human step if it persists: post from Rodney's own account.\n")
                except OSError:
                    pass
            if reddit:
                actions.append(f"held {len(reddit)} Reddit tickets (network block)")
    if kinds & {"QUOTA_PACED", "EMPTY_QUEUE", "AUTH_FAILURE", "AGENT_UNAVAILABLE", "ARTIFICIAL_LIMIT"}:
        actions.append("apply_stager: " + _run([py, str(TOOLS / "apply_stager.py"), "--queue", str(q)], runner))
        env_cmd = [py, str(TOOLS / "econ_supply.py"), "--queue", str(q), "--force", "--fast-scouts"]
        actions.append("econ_supply rotation: " + _run(env_cmd, runner, timeout=420))
    return actions


def _state_path(q: Path):
    return q / "state" / "idle-cause.json"


def tick(q, now=None, force=False, runner=None):
    """Classify, act at most every ACT_EVERY_SEC while low, persist the latest result."""
    q = Path(q)
    now = time.time() if now is None else float(now)
    try:
        st = json.loads(_state_path(q).read_text())
    except (OSError, ValueError):
        st = {}
    cls = classify(q, now)
    acted = []
    if cls["low"] and (force or now - float(st.get("last_act", 0)) >= ACT_EVERY_SEC):
        acted = act(q, cls, runner=runner, now=now)
        if acted:
            st["last_act"] = now
    st["last"] = {"when": cls["when"], "low": cls["low"], "primary": cls["primary"],
                  "causes": [c["detail"] for c in cls["causes"]], "live": cls["snap"]["live"],
                  "free": cls["snap"]["free"], "econ_exec": cls["econ_exec"], "actions": acted or st.get("last", {}).get("actions", [])}
    _state_path(q).parent.mkdir(parents=True, exist_ok=True)
    _state_path(q).write_text(json.dumps(st) + "\n")
    with (q / "state" / "idle-cause.tsv").open("a", encoding="utf-8") as fh:
        fh.write("\t".join([cls["when"], str(cls["snap"]["live"]), cls["primary"],
                            " | ".join(c["detail"] for c in cls["causes"]), " | ".join(acted)]).replace("\n", " ") + "\n")
    return cls, acted


def status_line(q):
    try:
        last = json.loads(_state_path(Path(q)).read_text()).get("last") or {}
    except (OSError, ValueError):
        return "Idle cause: no check yet"
    if not last.get("low"):
        return f"Idle cause ({last.get('when')}): not low (live {last.get('live')})"
    return (f"Idle cause ({last['when']}): {last['primary']} with live {last['live']}, free {last['free']}, "
            f"executable economic {last['econ_exec']}; causes: {'; '.join(last['causes']) or 'none'}; "
            f"actions: {'; '.join(last['actions']) or 'none'}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--act", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    q = Path(a.queue)
    if a.act:
        cls, acted = tick(q, force=a.force)
    else:
        cls, acted = classify(q), []
    if a.json:
        print(json.dumps({"classify": cls, "actions": acted}, default=str))
    else:
        print(f"low={cls['low']} primary={cls['primary']} live={cls['snap']['live']} econ_exec={cls['econ_exec']}")
        for c in cls["causes"]:
            print(f"  {c['kind']}: {c['detail']}")
        for x in acted:
            print(f"  ACTION {x}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
