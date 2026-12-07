#!/usr/bin/env python3
"""Tests for tools/delegation_throttle.py and its wiring into work_feeder.py and cloud_fill.py (Rodney Dec 4 2026
9:10 PM: generators never outrun execution capacity). Temp queues only, no network."""
import io, contextlib, os, sys, tempfile, time, traceback
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import delegation_log as dl, delegation_throttle as th


def tq(local=3, cloud=4, ceiling=6):
    q = Path(tempfile.mkdtemp()); (q / "state").mkdir(); (q / "dispatch").mkdir()
    (q / "LOCAL_CAP").write_text(f"{local}\n# note\n")
    (q / "CLOUD_CAP").write_text("12\n")
    (q / "dispatch" / "capacity.state").write_text(f"HEADLESS_CAP=2\nCLOUD_CAP={cloud}\n")
    (q / "DELEG_PENDING_CEILING").write_text(f"{ceiling}\n")
    return q


_n = [0]


def add(q, bot, tool, task="", evidence=""):
    if not task:
        _n[0] += 1
        task = f"ticket T-9{_n[0]:08d}: work"
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
        dl.main(["--queue", str(q), "add", "--task", task, "--task-type", "code-change", "--bot", bot, "--tool", tool,
                 "--evidence", evidence, "--no-advice"])
    return buf.getvalue().strip()


def test_caps_from_live_files():
    q = tq()
    assert th.caps(q) == {"local": 3, "cloud": 4, "ceiling": 6}
    (q / "LOCAL_CAP").write_text("0\n")  # gate off: dispatcher headless cap
    assert th.caps(q)["local"] == 2


def test_lane_cap_then_global_ceiling():
    q = tq(local=3, cloud=4, ceiling=6)
    assert th.allowance(q, "cloud")[0] == 4
    for _ in range(4):
        add(q, "Codex Cloud", "cloud.sh (codex cloud exec)")
    room, why = th.allowance(q, "cloud")
    assert room == 0 and "cloud lane full" in why, why
    assert th.allowance(q, "local")[0] == 2  # ceiling 6 minus 4 pending
    add(q, "Feeder", "Codex headless lane"); add(q, "Codex", "headless lane (dispatch)")
    room, why = th.allowance(q, "local")
    assert room == 0 and "global ceiling" in why, why
    add(q, "Instinct", "Squire", "Book haircut")  # human task, no ticket: reported, not counted against lanes
    assert th.pending_counts(q) == {"local": 2, "cloud": 4, "unticketed": 1, "total": 6}


def test_reconcile_closes_parked_orphaned_and_failed_with_reasons():
    q = tq()
    home = Path(tempfile.mkdtemp()); old_home = os.environ.get("HOME"); os.environ["HOME"] = str(home)
    try:
        (q / "parked" / "T-111111111-x").mkdir(parents=True)
        (q / "parked" / "T-111111111-x" / "PARKED.md").write_text("Parked by Mini Ops: low-value queued ticket.\n")
        (home / "T-222222222-y").mkdir()
        (home / "T-222222222-y" / "RESULT.md").write_text("STATUS: BLOCKED\n\nenv has no node 22\n")
        (q / "ready" / "T-444444444-w").mkdir(parents=True)
        a = add(q, "Codex Cloud", "cloud.sh", "Cloud fill ticket T-111111111: tests")
        b = add(q, "Codex Cloud", "cloud.sh", "Cloud fill ticket T-222222222: tests")
        c = add(q, "Feeder", "Codex Cloud", "Feeder ticket T-333333333: gone")
        d = add(q, "Feeder", "Codex Cloud", "Feeder ticket T-444444444: fresh")
        e = add(q, "Instinct", "Squire", "Book haircut")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            res = {r["id"]: r for r in th.reconcile(q, apply=True, proof=lambda d: {"ok": True})}
        cur = {r["id"]: r for r in dl.current(dl.read_rows(q))}
        assert cur[a]["outcome"] == "cancelled" and "parked" in cur[a]["failure_reason"], cur[a]
        assert cur[b]["outcome"] == "failed" and "BLOCKED" in cur[b]["failure_reason"], cur[b]
        assert cur[c]["outcome"] == "cancelled" and "orphaned" in cur[c]["failure_reason"], cur[c]
        assert cur[d]["outcome"] == "pending" and res[d]["action"] == "keep"   # fresh queued work stays
        assert cur[e]["outcome"] == "pending"                                    # human task: owner closes it
        assert all(r["failure_reason"].strip() for r in cur.values() if r["outcome"] in dl.NEEDS_REASON)
    finally:
        os.environ["HOME"] = old_home or ""


def test_cloud_fill_stops_when_throttled():
    import cloud_fill
    q = tq(cloud=1, ceiling=6)
    add(q, "Codex Cloud", "cloud.sh")
    calls = []
    out = cloud_fill.maybe_fill(q, dry_run=True, fetch_blobs=lambda r: calls.append(r) or [], fetch_prs=lambda r: set(),
                                cap=1, force=True, catalog=[])
    assert out["reason"].startswith("throttled"), out
    assert not calls, "listed repos while throttled"


def test_work_feeder_wants_nothing_above_ceiling():
    import work_feeder as wf
    q = tq(ceiling=2)
    add(q, "Codex Cloud", "cloud.sh"); add(q, "Codex", "headless")
    wf.ceilings = lambda q: {"headless_state": "", "pressure_level": 0, "codex_effective": 2, "claude": 0, "cloud": 6, "meeting": None}
    wf.utilization = lambda q: {"cloud_slots": 6, "cloud_eligible": 0, "cloud_live": 0, "codex_eligible": 0,
                                "load_per_core": 0.1, "claude_provider": ""}
    wf.pause_state = lambda q: {"paused": False}
    res = wf.run(q, dry=True)
    assert res["action"] == "throttled" and res["want"] == {"cloud": 0, "headless": 0}, res


if __name__ == "__main__":
    fails = 0
    for n, f in sorted(globals().items()):
        if n.startswith("test_") and callable(f):
            try:
                f(); print("PASS", n)
            except Exception:
                fails += 1; print("FAIL", n); traceback.print_exc()
    print(f"{'FAILED' if fails else 'OK'} {fails} failure(s)")
    sys.exit(1 if fails else 0)
