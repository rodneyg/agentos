#!/usr/bin/env python3
"""t1151u stall detector: notice productivity collapse and switch strategy automatically.

Nov 22-23 overnight: Instinct and Dots ran out of application supply at 01:43 and 02:09 (every later
handoff: "No eligible roles"), outreach stopped at 00:10 (cap reservation), and Codex was held, yet
nothing changed strategy for 5+ hours.

Rules (decide() is pure and unit tested):
  R1 agent silent > 45 min with a batch delivered and unanswered -> nudge once per batch (re-hand).
  R2 agent idle because supply is empty (>= 2 consecutive empty handoffs) -> expand discovery
     (ATS sweep + lead scout) and hand the agent the distribution fallback queue.
  R3 economic floor broken > 20 min (all lanes: headless + instinct + dots + outreach) -> release
     outreach within the daily cap and expand discovery.
  R4 Codex held and headless supply all Codex-only -> mark headless lane 'held' so the forecast and
     alerts stop counting it as idle capacity.
State: state/stall-detector.json. Events: stall-detector-*.  Usage: stall_detector.py [--dry-run]
"""
import argparse, datetime as dt, json, re, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
SILENT_MIN = 45
FLOOR_BREAK_MIN = 20
EMPTY_STREAK = 2
FLOOR = 3  # economic lanes that should be working at night: Instinct, Dots, outreach or headless


def decide(snap: dict, state: dict) -> list[dict]:
    acts = []
    for agent in ("instinct", "dots"):
        a = snap.get("agents", {}).get(agent, {})
        batch = a.get("open_batch")
        if batch and a.get("open_batch_age_min", 0) > SILENT_MIN and a.get("last_reply_age_min", 0) > SILENT_MIN \
                and batch not in state.get("nudged", []):
            acts.append({"action": "nudge", "agent": agent, "batch": batch,
                         "why": f"{agent} silent {a.get('last_reply_age_min'):.0f} min with {batch} unanswered"})
        if not batch and a.get("empty_streak", 0) >= EMPTY_STREAK:
            acts.append({"action": "expand-discovery", "agent": agent,
                         "why": f"{agent} supply empty: {a['empty_streak']} empty handoffs in a row"})
            if agent == "instinct" and a.get("fallback_ready", 0) > 0:
                acts.append({"action": "hand-fallback", "agent": agent, "why": "Instinct idle: hand the distribution fallback queue"})
    live = snap.get("economic_live", 0)
    if live < FLOOR and snap.get("below_floor_min", 0) > FLOOR_BREAK_MIN:
        if snap.get("outreach_room", 0) > 0 and not snap.get("outreach_open"):
            acts.append({"action": "release-outreach", "why": f"floor broken {snap['below_floor_min']:.0f} min, {snap['outreach_room']} cap slots left"})
        if not any(x["action"] == "expand-discovery" for x in acts):
            acts.append({"action": "expand-discovery", "agent": "all", "why": f"floor broken {snap['below_floor_min']:.0f} min at live={live}"})
    for agent, why in (snap.get("handoff_tune") or {}).items():  # R5: low ATS-confirm share; tune within the channel, never pause it
        acts.append({"action": "handoff-yield-tune", "agent": agent, "why": why})
    if snap.get("codex_held") and snap.get("headless_codex_only", 0) > 0:
        acts.append({"action": "mark-headless-held", "why": "Codex held: headless tickets are not executable"})
    # one expand-discovery per run
    seen, out = set(), []
    for x in acts:
        k = (x["action"], x.get("agent") if x["action"] != "expand-discovery" else "")
        if k in seen:
            continue
        seen.add(k); out.append(x)
    return out


def _handoffs(home: Path, agent: str, since_ts: float):
    rows = []
    for d in home.glob(f"T-*-handoff-{agent}-apply-*"):
        try:
            if d.stat().st_mtime < since_ts:
                continue
            lines = (d / "RESULT.md").read_text().splitlines()
        except OSError:
            continue
        rows.append((d.stat().st_mtime, d.name.split("-handoff")[0], lines[1] if len(lines) > 1 else ""))
    return sorted(rows)


def snapshot(queue: Path, now=None) -> dict:
    now = now or time.time()
    home = queue.parent
    snap = {"agents": {}, "now": now}
    handles = {"instinct": "+15555550101", "dots": "+15555550102"}
    for agent, handle in handles.items():
        hs = _handoffs(home, agent, now - 8 * 3600)
        streak = 0
        for _, _, line in reversed(hs):
            if line.startswith("No eligible roles"):
                streak += 1
            elif line.startswith("Sent "):
                break
        msgs = ""
        try:
            msgs = subprocess.run([sys.executable, str(HERE / "imsg_read.py"), handle, "600"], capture_output=True, text=True, timeout=30).stdout
        except Exception:
            pass
        last_reply = None; done = set(re.findall(r"DONE (T-\d+)", msgs))
        for line in msgs.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and parts[1].strip().lower() == agent:
                try:
                    last_reply = dt.datetime.strptime(parts[0][:19], "%Y-%m-%d %H:%M:%S").timestamp()
                except ValueError:
                    pass
        open_batch, open_age = None, 0
        for mt, tid, line in reversed(hs):
            if line.startswith("Sent "):
                if tid not in done:
                    open_batch, open_age = tid, (now - mt) / 60
                break
        fallback = len(list((queue / "handoffs" / "instinct-fallback").glob("*.txt"))) if agent == "instinct" else 0
        snap["agents"][agent] = {"empty_streak": streak, "open_batch": open_batch, "open_batch_age_min": open_age,
                                 "last_reply_age_min": (now - last_reply) / 60 if last_reply else 999, "fallback_ready": fallback}
    # economic lanes live: headless from the latest dispatch-capacity line, agents with an open batch, outreach running
    headless_live = 0; below = 0.0
    try:
        ev = (queue / "events.log").read_text(errors="replace").splitlines()[-4000:]
        caps = [l for l in ev if "\tdispatch-capacity\t" in l]
        if caps:
            m = re.search(r"\blive=(\d+)", caps[-1]); headless_live = int(m.group(1)) if m else 0
    except OSError:
        ev = []
    try:
        import codex_quota
        held = codex_quota.launch_allowance(queue)[0] == 0 if hasattr(codex_quota, "launch_allowance") else False
    except Exception:
        held = (queue / "CODEX_QUOTA.txt").exists()
    outreach_open = any((queue / "ready").glob("T-*-ada-outreach-send-*")) or any(
        not (d / "RESULT.md").exists() for d in home.glob("T-*-ada-outreach-send-*") if d.stat().st_mtime > now - 3600)
    live = (0 if held else min(headless_live, 1)) + sum(1 for a in snap["agents"].values() if a["open_batch"]) + (1 if outreach_open else 0)
    st = _load(queue)
    if live < FLOOR:
        since = st.get("below_since") or now
        below = (now - since) / 60
        st["below_since"] = since
    else:
        st.pop("below_since", None)
    _save(queue, st)
    try:
        import outreach_stager as o
        w = o.now_et(None)
        import outreach_cap
        room = max(0, outreach_cap.daily_cap(queue) - o.sent_today(queue, w))
    except Exception:
        room = 0
    tuned_agents = {}
    try:
        import handoff_reconcile as _hr
        for _a in ("dots", "instinct"):
            _hr.migrate_pause(queue, _a)
            _t = _hr.channel_tune(queue, _a)
            if _t:
                tuned_agents[_a] = _t.get("why") or f"{_a} batch size {_t.get('batch_size', 2)}"
    except Exception:
        pass
    snap["handoff_tune"] = tuned_agents
    snap["handoff_paused"] = {}  # never a whole-channel pause (Rodney: only tune within channels)
    snap.update({"economic_live": live, "below_floor_min": below, "codex_held": held, "outreach_room": room,
                 "outreach_open": outreach_open, "headless_codex_only": 1 if held else 0})
    return snap


def _load(queue):
    try:
        return json.loads((queue / "state" / "stall-detector.json").read_text())
    except (OSError, ValueError):
        return {}


def _save(queue, st):
    p = queue / "state" / "stall-detector.json"; p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(st, indent=1))


def _log(queue, event, detail):
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S ET")
    with (queue / "events.log").open("a") as fh:
        fh.write(f"{stamp}\twatchdog\t{event}\t{detail}\n")


def execute(queue: Path, acts: list[dict], dry_run=False) -> list[dict]:
    st = _load(queue); done = []
    for a in acts:
        res = "dry-run"
        if not dry_run:
            try:
                if a["action"] == "nudge":
                    handle = "+15555550101" if a["agent"] == "instinct" else "+15555550102"
                    f = queue / "handoffs" / f"nudge-{a['batch']}.txt"
                    f.write_text(f"Checking in on {a['batch']}: please send DONE {a['batch']} with what was submitted or skipped, "
                                 f"or tell me what is blocking it.\n")
                    res = subprocess.run(["bash", str(HERE / "imsg_send.sh"), handle, str(f)], capture_output=True, text=True, timeout=60).stdout.strip()[-120:]
                    st.setdefault("nudged", []).append(a["batch"])
                elif a["action"] == "handoff-yield-tune":
                    res = "alert logged; channel stays open at a reduced batch size (no message sent, not paused)"
                elif a["action"] == "handoff-yield-low":
                    res = "ignored: whole-channel pause is not allowed; use handoff-yield-tune"
                elif a["action"] == "expand-discovery":
                    last = float(st.get("discovery_last") or 0)
                    try:  # Nov 26 2026 review: no extra discovery while jobs and consulting backlogs exceed 2 business days
                        import supply_gate as _sg
                        _gate = _sg.closed(queue, "jobs")[0] and _sg.closed(queue, "consulting")[0]
                    except Exception:
                        _gate = False
                    if _gate:
                        res = "skip: supply gate closed for jobs and consulting (backlog > 2 business days of execution)"
                    elif time.time() - last < 3600:
                        res = "skip: discovery ran < 60 min ago"
                    else:
                        subprocess.Popen([sys.executable, str(HERE / "ats_board_sweep.py")], cwd=str(queue),
                                         stdout=open(queue / "stall-discovery.log", "a"), stderr=subprocess.STDOUT)
                        subprocess.Popen([sys.executable, str(HERE / "lead_scout.py"), "--max", "40", "--scan"], cwd=str(queue),
                                         stdout=open(queue / "stall-discovery.log", "a"), stderr=subprocess.STDOUT)
                        st["discovery_last"] = time.time(); res = "started ats_board_sweep + lead_scout"
                elif a["action"] == "release-outreach":
                    import outreach_stager as o
                    res = json.dumps(o.stage(queue, queue.parent))[:160]
                elif a["action"] == "hand-fallback":
                    files = sorted((queue / "handoffs" / "instinct-fallback").glob("*.txt"))
                    if files:
                        res = subprocess.run(["bash", str(HERE / "imsg_send.sh"), "+15555550101", str(files[0])], capture_output=True, text=True, timeout=60).stdout.strip()[-120:]
                        files[0].rename(files[0].with_suffix(".sent"))
                elif a["action"] == "mark-headless-held":
                    (queue / "state" / "HEADLESS_HELD").write_text(a["why"] + "\n"); res = "marked"
            except Exception as error:  # noqa: BLE001
                res = f"error {type(error).__name__}: {error}"
        _log(queue, f"stall-detector-{a['action']}", f"{a['why']} -> {res}")
        done.append({**a, "result": res})
    if not any(a["action"] == "mark-headless-held" for a in acts):
        try:
            (queue / "state" / "HEADLESS_HELD").unlink()
        except OSError:
            pass
    _save(queue, {**_load(queue), **{k: v for k, v in st.items() if k != "below_since"}})
    return done


def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--queue", default=str(Path.home() / "agent-queue")); ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv); q = Path(a.queue)
    if any((q / f).exists() for f in ("PAUSED", "MEETING_PAUSE")):
        print(json.dumps({"skip": "paused"})); return 0
    snap = snapshot(q); acts = decide(snap, _load(q))
    print(json.dumps({"snapshot": {k: v for k, v in snap.items() if k != "now"}, "actions": execute(q, acts, a.dry_run)}, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
