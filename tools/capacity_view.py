#!/usr/bin/env python3
"""Single strict executable-capacity view per agent (t1287u). Part of the capacity guardian
(`capacity_guardian.py --capacity`). Zero model calls, read only.

For every agent: provider (available or why not), slots (cap), live, eligible_now (the dispatcher or the
window supervisor would launch it now), held (by reason) and executable_now = 0 when the provider is out,
else min(free slots, eligible_now). Overnight 81.8% of Codex samples were live 0 while the old view showed
"eligible 8": that number counted quota-held tickets. Here held work is never counted as executable.
Metrics for the performance controller: utilization = live / slots, starved = provider up, free slots, nothing
eligible (the replenishment signal), and drain_min = eligible minutes / live (time to empty).

  capacity_view.py [--queue Q] [--json]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
QUEUE = Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")


def _first(p: Path) -> str:
    try:
        return p.read_text(errors="replace").strip().splitlines()[0].strip()
    except (OSError, IndexError):
        return ""


def _est(folder: Path) -> int:
    try:
        return int(_first(folder / "ESTIMATE_CALIBRATED") or _first(folder / "ESTIMATE_MIN") or 30)
    except ValueError:
        return 30


def _guard_cap(queue: Path) -> int | None:
    try:
        lines = (queue / "headless-guard.log").read_text(errors="replace").splitlines()[-5:]
    except OSError:
        return None
    for line in reversed(lines):
        m = re.search(r"\bcap=(\d+)", line)
        if m:
            return int(m.group(1))
    return None


def held_reason(queue: Path, folder: Path, now: dt.datetime) -> str:
    import capacity_guardian as cg
    if (folder / "RESULT.md").is_file():
        return "finished"
    if not (folder / "APPROVED").exists():
        return "not-approved"
    if (folder / "HOLD").exists():
        return "hold"
    nb = _first(folder / "NOT_BEFORE")
    if nb and nb > now.strftime("%Y-%m-%d %H:%M"):
        return "not-before"
    if cg.lane_of(folder) == "gemini" and cg._gemini_blocked_now(queue):
        return "provider-out"
    if cg._budget_refused(queue, folder):
        return "provider-out"
    return ""


def _agent(name, provider_ok, why, slots, live, elig, held):
    free = max((slots or 0) - live, 0)
    execu = min(free, len(elig)) if provider_ok else 0
    mins = sum(_est(f) for f in elig)
    return {"agent": name, "provider": "available" if provider_ok else f"out: {why}", "slots": slots, "live": live,
            "free": free, "eligible_now": len(elig), "eligible_min": mins, "held": held,
            "executable_now": execu,
            "utilization": round(live / slots, 2) if slots else None,
            "starved": bool(provider_ok and free > 0 and not elig),
            "drain_min": round(mins / live, 1) if live else None}


def _depth(queue: Path, a: dict, pool: list, horizon_h: float) -> None:
    """t1900u: backlog depth in USEFUL agent-hours (real minutes from measured throughput; templates and
    deliverables Rodney does not consume are not useful) against a capacity target of slots x horizon."""
    try:
        import operating_loop as ol
    except Exception:  # noqa: BLE001
        return
    mins, n, skipped = 0.0, 0, {}
    for f in pool:
        why = "running" if _claimed(queue, f) else ol.useful_reason(queue, f)
        if why:
            skipped[why] = skipped.get(why, 0) + 1
            continue
        n += 1
        mins += ol.real_minutes(queue, f)
    slots = a.get("slots") or a.get("live") or 0
    a["useful_now"] = n
    a["useful_h"] = round(mins / 60.0, 2)
    a["not_useful"] = skipped
    up = str(a.get("provider") or "").startswith("available")
    try:
        import operating_loop as ol
        cap_h = (ol.load_config(queue).get("lane_depth_horizon_cap") or {}).get(a.get("agent"))
    except Exception:  # noqa: BLE001
        cap_h = None
    hz = min(horizon_h, float(cap_h)) if cap_h else horizon_h
    a["target_h"] = round(float(slots) * hz, 2) if up else 0.0
    a["depth_ratio"] = round(a["useful_h"] / a["target_h"], 2) if a["target_h"] else None


def _gemini_cap(queue: Path) -> int:
    """Same cap dispatch_pass.gemini_cap() enforces (GEMINI_CAP file, default 3); was hard-coded 1."""
    try:
        digits = "".join(ch for ch in (Path(queue) / "GEMINI_CAP").read_text().splitlines()[0] if ch.isdigit())
        return int(digits) if digits else 3
    except (OSError, IndexError, ValueError):
        return 3


def _claimed(queue: Path, folder: Path) -> bool:
    """A ticket is running only if its CURRENT launch key is claimed. Retries use .aN/.dN keys, so the
    base-id claim left by a failed attempt 1 must not count a READY_ATTEMPT_N ticket as in flight
    (Dec 4 2026: 22 gemini tickets showed as 'running' while waiting for their next attempt)."""
    m = re.match(r"^((?:T|OS)-[0-9A-Za-z]+)", folder.name)
    if not m:
        return False
    claimed = Path(queue) / "dispatch" / "claimed"
    key = m.group(1)
    try:
        import attempts as _att
        key = _att.attempt_key(key, folder)
    except Exception:  # noqa: BLE001
        pass
    return (claimed / key).exists()


def _useful_total(queue: Path, pools: dict) -> float:
    """Codex and the Claude window share ready/: each useful ticket's hours count once."""
    try:
        import operating_loop as ol
    except Exception:  # noqa: BLE001
        return 0.0
    seen, mins = set(), 0.0
    for lst in pools.values():
        for f in lst:
            if f.name in seen:
                continue
            seen.add(f.name)
            if not _claimed(queue, f) and not ol.useful_reason(queue, f):
                mins += ol.real_minutes(queue, f)
    return round(mins / 60.0, 2)


def _horizon(queue: Path, now: dt.datetime) -> float:
    try:
        import operating_loop as ol
        return ol._horizon_h(ol.load_config(queue), now.timestamp())
    except Exception:  # noqa: BLE001
        return 2.0


def view(queue: Path = QUEUE, now: dt.datetime | None = None) -> dict:
    import capacity_guardian as cg
    import codex_quota
    queue = Path(queue)
    now = cg.now_et(now)
    ready = cg._iter_task_dirs(queue / "ready")
    by_lane: dict[str, list] = {}
    held: dict[str, dict] = {}
    for f in ready:
        lane = cg.lane_of(f) or "headless"
        why = held_reason(queue, f, now)
        if why:
            held.setdefault(lane, {}).setdefault(why, 0)
            held[lane][why] += 1
        else:
            by_lane.setdefault(lane, []).append(f)
    agents = []
    blocked, _r, why = codex_quota.is_blocked(queue)
    agents.append(_agent("codex", not blocked, why or "provider usage-limit/429", _guard_cap(queue),
                         cg._count_lane_pids(queue, "headless"), by_lane.get("headless", []), held.get("headless", {})))
    agents[-1]["rate_limits"] = live_rate_limits(blocked)
    # Claude window: live window, window cap, supervisor-eligible tickets.
    elig = []
    try:
        import claude_feed
        import claude_window_supervisor as sup
        win = claude_feed.live_window(queue, now)
        cap = None
        live = 0
        if win is not None:
            m = re.search(r"(?m)^cap=(\d+)", (win / "START.txt").read_text(errors="replace"))
            cap = int(m.group(1)) if m else None
            if cap is None:  # t1909u: START.txt says cap=None when the supervisor uses the CLAUDE_CAP file (PM-075)
                try:
                    cap = int(_first(queue / "CLAUDE_CAP"))
                except ValueError:
                    cap = None
            live = sum(1 for p in (win / "pids").glob("*.pid") if cg._pid_alive(_first(p)))
        elig = [f for f in sup.discover(queue, set())] if win is not None else []
        agents.append(_agent("claude-window", win is not None, "no live Claude window", cap, live, elig, {}))
    except Exception as exc:  # noqa: BLE001
        agents.append({"agent": "claude-window", "provider": f"unknown: {type(exc).__name__}", "executable_now": 0})
    gb, gwhy = cg._gemini_blocked(queue)
    if (queue / "state" / "AGY_AUTH_EXPIRED").exists():  # t1900u: an expired Antigravity sign-in is a dead provider
        gb, gwhy = True, "Antigravity sign-in expired (state/AGY_AUTH_EXPIRED); needs Rodney to sign in"
    agents.append(_agent("gemini", not gb, gwhy, _gemini_cap(queue), cg._count_lane_pids(queue, "gemini"),
                         by_lane.get("gemini", []), held.get("gemini", {})))
    try:  # t1900u: the cloud lane's real slot count (CLOUD_CAP via cloud_fill), not a fixed 1
        import cloud_fill
        cloud_slots = int(cloud_fill.cloud_cap(queue)) or 1
    except Exception:  # noqa: BLE001
        cloud_slots = 1
    agents.append(_agent("cloud", True, "", cloud_slots, cg._count_lane_pids(queue, "cloud"), by_lane.get("cloud", []),
                         held.get("cloud", {})))
    scr = [f for lane in ("screen", "browser-parallel", "browser") for f in by_lane.get(lane, [])]
    agents.append(_agent("screen", not ((queue / "MEETING_PAUSE").exists() or (queue / "PAUSED").exists()),
                         "meeting pause", 1, cg._screen_live(queue), scr, held.get("screen", {})))
    pools = {"codex": by_lane.get("headless", []), "claude-window": elig, "gemini": by_lane.get("gemini", []),
             "cloud": by_lane.get("cloud", []), "screen": scr}
    hz = _horizon(queue, now)
    for a in agents:
        if a.get("agent") in pools:
            _depth(queue, a, pools[a["agent"]], hz)
    # Codex and the Claude window draw from the same ready/ pool: a ticket counts once.
    pool = {f.name for f in by_lane.get("headless", [])} | {f.name for f in elig}
    shared = [a for a in agents if a["agent"] in ("codex", "claude-window")]
    tot = sum(a.get("executable_now") or 0 for a in agents if a not in shared)
    tot += min(sum(a.get("executable_now") or 0 for a in shared), len(pool))
    # t1909u (Dec 2 2026): one definition for every report. eligible_h_total = useful, unclaimed ready/ hours on
    # lanes whose provider is up (Codex and the Claude window share ready/, counted once); blocked_h_total = useful
    # hours on a dead provider; held_n = ready/ tickets held by reason (HOLD, not approved, not before, provider).
    up_pools = {k: v for k, v in pools.items()
                if any(a.get("agent") == k and str(a.get("provider") or "").startswith("available") for a in agents)}
    held_n: dict = {}
    for a in agents:
        for k, n in (a.get("held") or {}).items():
            held_n[k] = held_n.get(k, 0) + int(n)
    useful_total = _useful_total(queue, pools)
    eligible_total = _useful_total(queue, up_pools)
    return {"when": now.strftime("%Y-%m-%d %H:%M ET"), "epoch": round(now.timestamp(), 1),
            "definition": "eligible_h = useful unclaimed ready/ hours on provider-up lanes (shared pool once); "
                          "blocked_h = useful hours on provider-out lanes; held_n = held ready/ tickets by reason",
            "executable_now_total": tot,
            "starved": [a["agent"] for a in agents if a.get("starved")], "agents": agents, "host": host_load(),
            "horizon_h": hz, "useful_h_total": useful_total, "eligible_h_total": eligible_total,
            "blocked_h_total": round(max(0.0, useful_total - eligible_total), 2), "held_n": held_n,
            "target_h_total": round(sum(a.get("target_h") or 0 for a in agents), 2)}


def live_rate_limits(blocked: bool = False) -> dict:
    """t1460u follow-up: the 2:35 PM view still said 'codex usage limit until 2026-12-02' while the live
    provider block (state/codex-rate-limits.json, from session logs) showed 1% used. Every view now carries
    the live reading so a stale flag is visible as a contradiction."""
    try:
        import codex_quota
        rl = codex_quota.real_rate_limits()
    except Exception as exc:  # noqa: BLE001
        return {"source": "unavailable", "error": type(exc).__name__}
    if not rl:
        return {"source": "unknown"}
    prim = rl.get("primary") or {}
    used = prim.get("used_percent")
    reset = prim.get("resets_at")
    out = {"source": "codex session rate_limits", "used_percent": used, "reached": rl.get("rate_limit_reached_type"),
           "resets_at": dt.datetime.fromtimestamp(float(reset)).strftime("%Y-%m-%d %H:%M ET") if reset else None}
    if blocked and not rl.get("rate_limit_reached_type") and used is not None and float(used) < 100:
        out["note"] = "local block flag disagrees with live rate limits (headroom left)"
    return out


def host_load() -> dict:
    try:
        l1, l5, _l15 = os.getloadavg()
        n = os.cpu_count() or 1
        return {"load1": round(l1, 1), "load5": round(l5, 1), "cpus": n, "load_per_core": round(l1 / n, 2)}
    except (OSError, AttributeError):
        return {}


def write(queue: Path, v: dict) -> None:
    """Atomic write of state/capacity-view.json (the operating loop refreshes it every tick)."""
    st = Path(queue) / "state" / "capacity-view.json"
    try:
        tmp = st.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(v, indent=1, default=str))
        os.replace(tmp, st)
    except OSError:
        pass


def render(v: dict) -> str:
    out = [f"Executable capacity {v['when']}: {v['executable_now_total']} launchable now; starved: {', '.join(v['starved']) or 'none'}",
           f"  agent-h: eligible {v.get('eligible_h_total')} / target {v.get('target_h_total')} h; blocked {v.get('blocked_h_total')} h; "
           f"held tickets {sum((v.get('held_n') or {}).values())} {v.get('held_n') or {}}"]
    for a in v["agents"]:
        h = ",".join(f"{k}={n}" for k, n in sorted((a.get("held") or {}).items())) or "-"
        out.append(f"  {a['agent']:<13} {a.get('provider','')[:60]:<30} slots={a.get('slots')} live={a.get('live')} "
                   f"eligible={a.get('eligible_now')} ({a.get('eligible_min')} min) useful={a.get('useful_h')}/{a.get('target_h')} h "
                   f"exec={a.get('executable_now')} held[{h}]")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(QUEUE))
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    v = view(Path(a.queue))
    print(json.dumps(v, indent=1, default=str) if a.json else render(v))
    write(Path(a.queue), v)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
