#!/usr/bin/env python3
"""Tests for tools/delegation_log.py and tools/reliability_report.py (DELEGATION_LOG_RULE). Uses temp queues only."""
import io, json, sys, tempfile, threading, contextlib
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import delegation_log as dl, reliability_report as rr, action_log_check as alc

def tq():
    q = Path(tempfile.mkdtemp()); (q / "state").mkdir(); return q

def run(f, *a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = f(list(a))
    return rc, buf.getvalue()

def add(q, bot="Instinct", tt="booking/appointment", task="t"):
    rc, out = run(dl.main, "--queue", str(q), "add", "--task", task, "--task-type", tt, "--bot", bot, "--tool", "x")
    return out.strip()

def upd(q, i, oc, reason=None, check=True):
    a = ["--queue", str(q), "update", i, "--outcome", oc, "--no-notify"] + ([] if check else ["--no-flag-check"])
    if reason: a += ["--failure-reason", reason]
    return run(dl.main, *a)

def test_add_update_history_append_only():
    q = tq(); i = add(q); assert i == "D-0001"
    before = dl.log_path(q).read_text()
    upd(q, i, "failed", "site timed out")
    after = dl.log_path(q).read_text()
    assert after.startswith(before), "history rewritten"
    rows = dl.read_rows(q); assert [r["rev"] for r in rows] == ["1", "2"]
    assert dl.current(rows)[0]["outcome"] == "failed"
    assert run(dl.main, "--queue", str(q), "validate")[0] == 0

def test_validation_rejects():
    q = tq(); i = add(q)
    for bad in (["--outcome", "failed"],):
        try:
            run(dl.main, "--queue", str(q), "update", i, *bad, "--no-notify"); assert False
        except SystemExit: pass
    try:
        run(dl.main, "--queue", str(q), "add", "--task", "a \u2014 b", "--task-type", "x", "--bot", "b", "--tool", "t"); assert False
    except SystemExit: pass
    try:
        run(dl.main, "--queue", str(q), "add", "--task", "password: hunter2", "--task-type", "x", "--bot", "b", "--tool", "t"); assert False
    except SystemExit: pass
    try:
        upd(q, "D-0099", "success"); assert False
    except SystemExit: pass

def test_concurrent_adds_unique_ids():
    q = tq(); add(q)
    ts = [threading.Thread(target=add, args=(q,)) for _ in range(8)]
    with contextlib.redirect_stdout(io.StringIO()):
        [t.start() for t in ts]; [t.join() for t in ts]
    ids = [r["id"] for r in dl.read_rows(q)]
    assert len(ids) == 9 and len(set(ids)) == 9, ids

def test_migrate_v1():
    q = tq()
    dl.log_path(q).write_text("\t".join(dl.V1_COLUMNS) + "\nD-0001\t2026-12-04 17:08\tt\tbooking\tInstinct\tSquire\tpending\t\t\tCoS\tev\n")
    run(dl.main, "--queue", str(q), "migrate")
    assert dl.header_ok(q) and dl.read_rows(q)[0]["rev"] == "1"
    assert any(p.name.startswith("delegation_log.tsv.pre-v2-") for p in (q / "state").iterdir())

def test_snapshot():
    q = tq(); add(q)
    run(dl.main, "--queue", str(q), "snapshot", "--date", "2026-12-04")
    run(dl.main, "--queue", str(q), "snapshot", "--date", "2026-12-04")
    snaps = list((q / "state" / "delegation_log_history").iterdir())
    assert len(snaps) == 1

def test_update_auto_raises_flag():
    q = tq()
    for _ in range(3):
        upd(q, add(q, "Muse", "sign-in"), "failed", "2FA wall")
    assert "Muse" in (q / "state" / "reliability_reviews.md").read_text()

def test_streak_flag_and_tie_ins():
    q = tq()
    for _ in range(3):
        upd(q, add(q, "Muse", "sign-in"), "failed", "2FA wall", check=False)
    cur = dl.current(dl.read_rows(q))
    flags, new = rr.raise_flags(q, notify=False, cur=cur)
    assert any(f["kind"] == "3 consecutive failures" for f in flags)
    assert "Muse" in (q / "state" / "reliability_reviews.md").read_text()
    an = (q / "state" / "security_anomalies.jsonl").read_text()
    assert alc.reliability_anomalies(an) and "Muse" in alc.reliability_anomalies(an)[0]
    line = json.loads(an.splitlines()[0]); line["resolved"] = True
    assert alc.reliability_anomalies(an + json.dumps(line) + "\n") == []
    _, again = rr.raise_flags(q, notify=False, cur=cur)
    assert again == [], "flags must dedupe"

def test_queue_when_no_gate():
    q = tq()
    for _ in range(3):
        upd(q, add(q, "Codex", "file-ops"), "failed", "lock", check=False)
    rr.raise_flags(q, notify=True)
    assert "Codex" in (q / "state" / "needs_rodney_pending.tsv").read_text()

def test_low_rate_flag_and_report():
    q = tq()
    for oc in ("success", "failed", "success", "failed", "partial"):
        upd(q, add(q, "Claude", "research"), oc, "wrong source" if oc != "success" else None)
    for _ in range(3):
        upd(q, add(q, "Codex", "research"), "success")
    cur = dl.current(dl.read_rows(q))
    kinds = {f["kind"] for f in rr.compute_flags(cur)}
    assert "under 50 percent" in kinds
    from datetime import datetime
    text = rr.build_report(cur, "2026-12", datetime.now())
    assert "| Claude | 40% (5) | 40% (5) |" in text, text
    assert "research: route to Codex (100% over 3)" in text
    assert "wrong source" in text
    assert "\u2014" not in text and "\u2013" not in text

def test_no_flag_success():
    q = tq()
    for _ in range(4): upd(q, add(q), "success")
    assert rr.compute_flags(dl.current(dl.read_rows(q))) == []

def test_notion_sync_plan_and_mark():
    import delegation_log_notion_sync as ns
    q = tq(); i = add(q)
    with contextlib.redirect_stdout(io.StringIO()):
        assert len(ns.plan(q)) == 1
        ns.mark(q, [f"{i}:1:https://x"])
        assert ns.plan(q) == []
        upd(q, i, "success")
        rows = ns.plan(q)
    assert rows[0]["rev"] == 2 and rows[0]["properties"]["Outcome"] == "success" and rows[0]["page_url"] == "https://x"

# (runner moved to the end of the file so every test below is included)


def test_reassign_duplicate_rev():
    q = tq()
    # Simulate a duplicate allocation: two different tasks both issued as D-0001 rev 1.
    add(q, task="slack cleanup")
    log = dl.log_path(q)
    rows = log.read_text().splitlines()
    # Second writer mistakenly reused D-0001
    rows.append("D-0001\t2026-12-04 19:23\thaircut\tbooking/appointment\tInstinct\tSquire\tpending\t\trules\tCoS\tev\t1\t2026-12-04 19:23")
    log.write_text("\n".join(rows) + "\n")
    assert run(dl.main, "--queue", str(q), "validate")[0] == 1
    # Continue the first task under a new id, then reassign the original row.
    i2 = add(q, bot="Mini Ops", tt="ops/maintenance", task="slack cleanup continued")
    assert i2 == "D-0002"
    first = [r for r in dl.read_rows(q) if r["id"] == "D-0001"][0]
    rc, out = run(dl.main, "--queue", str(q), "reassign", "D-0001",
                  "--recorded-at", first["recorded_at"], "--to", "D-0002",
                  "--reason", "duplicate allocation; slack cleanup continues as D-0002")
    assert rc == 0 and "reassigned D-0001" in out
    rc, out = run(dl.main, "--queue", str(q), "validate")
    assert rc == 0, out
    assert "1 reassigned row(s) skipped" in out
    # History is intact
    assert sum(1 for r in dl.read_rows(q) if r["id"] == "D-0001") == 2
    # Idempotent
    rc, out = run(dl.main, "--queue", str(q), "reassign", "D-0001",
                  "--recorded-at", first["recorded_at"], "--to", "D-0002",
                  "--reason", "duplicate allocation; slack cleanup continues as D-0002")
    assert "already reassigned" in out


def test_next_free_id_skips_used():
    assert dl.next_free_id([]) == "D-0001"
    assert dl.next_free_id([{"id": "D-0001"}, {"id": "D-0005"}]) == "D-0006"


def test_concurrent_adds_two_processes():
    import subprocess, os
    q = tq()
    add(q)
    script = "import sys; sys.path.insert(0, %r); import delegation_log as dl; dl.main([\"--queue\", sys.argv[1], \"add\", \"--task\", \"p\", \"--task-type\", \"file-ops\", \"--bot\", \"Codex\", \"--tool\", \"x\"])" % str(Path(dl.__file__).resolve().parent)
    procs = [subprocess.Popen([sys.executable, "-c", script, str(q)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(8)]
    outs = []
    for p in procs:
        out, err = p.communicate(timeout=30)
        assert p.returncode == 0, err
        outs.append(out.strip())
    ids = [r["id"] for r in dl.read_rows(q)]
    assert len(ids) == 9 and len(set(ids)) == 9, (ids, outs)
    assert run(dl.main, "--queue", str(q), "validate")[0] == 0

def test_non_success_needs_reason_or_evidence():
    # Rodney Dec 4 2026 9:10 PM: no blank reasons on partial, failed, cancelled or blocked writes.
    q = tq()
    for oc in ("partial", "failed", "cancelled", "blocked"):
        i = add(q)
        try:
            upd(q, i, oc); assert False, oc
        except SystemExit as e:
            assert "refused" in str(e) or "failure_reason" in str(e), e
        assert dl.current(dl.read_rows(q))[-1]["outcome"] == "pending"
    # blocked is recorded as failed with a blocked: prefix
    i = add(q); upd(q, i, "blocked", "Twilio campaign rejected 30908")
    r = dl.current(dl.read_rows(q))[-1]
    assert r["outcome"] == "failed" and r["failure_reason"].startswith("blocked: "), r
    # auto-filled from a ticket folder named in the evidence
    t = q / "ready" / "T-1-demo"; t.mkdir(parents=True)
    (t / "RESULT.md").write_text("STATUS: BLOCKED\n\nCodex Cloud env missing for rodneyg/Safe\n")
    rc, out = run(dl.main, "--queue", str(q), "add", "--task", "x", "--task-type", "code-change", "--bot", "Codex Cloud",
                  "--tool", "cloud.sh", "--evidence", str(t))
    i = out.strip(); upd(q, i, "partial")
    r = dl.current(dl.read_rows(q))[-1]
    assert r["outcome"] == "partial" and "STATUS: BLOCKED" in r["failure_reason"] and "env missing" in r["failure_reason"], r
    assert run(dl.main, "--queue", str(q), "validate")[0] == 0


if __name__ == "__main__":
    import traceback
    fails = 0
    for n, f in sorted(globals().items()):
        if n.startswith("test_") and callable(f):
            try:
                f(); print("PASS", n)
            except Exception:
                fails += 1; print("FAIL", n); traceback.print_exc()
    print(f"{'FAILED' if fails else 'OK'} {fails} failure(s)")
    sys.exit(1 if fails else 0)
