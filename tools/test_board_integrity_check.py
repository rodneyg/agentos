#!/usr/bin/env python3
"""Tests for tools/board_integrity_check.py (Dec 4 2026). Builds a throwaway queue; never touches the real one."""
import json, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import board_integrity_check as bi

fails = 0


def check(name, cond):
    global fails
    print(("PASS " if cond else "FAIL ") + name)
    fails += 0 if cond else 1


NOW = time.time()
DRIFT_HDR = "date_et\tstatus\tchecked\tmatched\tdrift_pct\n"


def et(ts):
    return bi.dt.datetime.fromtimestamp(ts, bi.ET).strftime("%Y-%m-%d %H:%M")


def mkq(holds=(), ops=(), last_success_h=0.1, quarantine=0, export_h=1.0, drift=(100, 99), drift_h=1.0):
    q = Path(tempfile.mkdtemp())
    for sub in ("state/taskboard", "dispatch"):
        (q / sub).mkdir(parents=True)
    for name, text, age_h in holds:
        p = q / "state" / name
        p.write_text(text)
        os.utime(p, (NOW - age_h * 3600, NOW - age_h * 3600))
    with open(q / "dispatch/google-outbox.jsonl", "w") as fh:
        for age_h, sheet in ops:
            fh.write(json.dumps({"spreadsheet_id": sheet, "tab": "Tasks", "queued_at": NOW - age_h * 3600}) + "\n")
    (q / "dispatch/google-outbox-state.json").write_text(json.dumps({"last_success_ts": NOW - last_success_h * 3600}))
    with open(q / "dispatch/google-outbox-quarantine.jsonl", "w") as fh:
        for _ in range(quarantine):
            fh.write(json.dumps({"spreadsheet_id": bi.BOARD_ID}) + "\n")
    snap = q / "state/taskboard/board-snapshot.csv"
    snap.write_text("ID,Linear ID\n")
    os.utime(snap, (NOW - export_h * 3600, NOW - export_h * 3600))
    if drift is not None:
        (q / "state/taskboard_drift.tsv").write_text(DRIFT_HDR + "%s\tok\t%d\t%d\t1\n" % (et(NOW - drift_h * 3600), drift[0], drift[1]))
    return q


def kinds(res):
    return sorted({f["kind"] for f in res["findings"]})


B = bi.BOARD_ID
# healthy
q = mkq(ops=[(0.5, B)])
r = bi.run(q, NOW, save_state=False)
check("healthy queue: ok, no findings", r["ok"] and r["findings"] == [])

# holds
q = mkq(holds=[("BOARD_WRITES_HOLD", "restored after flush\n", 30)])
check("hold older than 24 h with no owner/expires is flagged", kinds(bi.run(q, NOW, save_state=False)) == ["hold-no-owner"])
q = mkq(holds=[("BOARD_WRITES_HOLD", "owner: Mini Ops\nexpires: %s\n" % et(NOW + 3600), 30)])
check("hold with owner and future expiry passes", bi.run(q, NOW, save_state=False)["ok"])
q = mkq(holds=[("BOARD_WRITES_HOLD", "owner: Mini Ops\n", 30)])
check("hold with owner but no expiry is flagged", kinds(bi.run(q, NOW, save_state=False)) == ["hold-no-owner"])
q = mkq(holds=[("RESUME_INTEGRITY_HOLD.flag", "owner: x\nexpires: %s\n" % et(NOW - 3600), 2)])
check("expired hold is flagged even when young", kinds(bi.run(q, NOW, save_state=False)) == ["hold-expired"])
q = mkq(holds=[("BOARD_WRITES_HOLD", "no owner\n", 5)])
check("young hold without owner is not flagged yet", bi.run(q, NOW, save_state=False)["ok"])
q = mkq(holds=[("BOARD_WRITES_HOLD.lifted-20261204-1938", "x", 200), ("BOARD_WRITES_HOLD.bak-1", "x", 200),
               ("VOUCH_HOLD.flag.cleared-20261126-1700", "x", 200)])
check("lifted, bak and cleared hold files are ignored", bi.run(q, NOW, save_state=False)["ok"])

# outbox
q = mkq(ops=[(3, B), (0.1, B)])
check("oldest Board op over 2 h is flagged", kinds(bi.run(q, NOW, save_state=False)) == ["op-age"])
q = mkq(ops=[(30, "other-sheet")])
check("non-Board ops do not count", bi.run(q, NOW, save_state=False)["ok"])
q = mkq(ops=[(0.5, B)], last_success_h=5)
check("last success over 2 h with Board ops pending is flagged", kinds(bi.run(q, NOW, save_state=False)) == ["flush-stale"])
q = mkq(ops=[], last_success_h=50)
check("old last success with nothing pending is fine", bi.run(q, NOW, save_state=False)["ok"])

# quarantine growth uses the saved count
q = mkq(quarantine=3)
check("first run records the quarantine count without flagging", bi.run(q, NOW)["ok"])
with open(q / "dispatch/google-outbox-quarantine.jsonl", "a") as fh:
    fh.write(json.dumps({"spreadsheet_id": B}) + "\n")
check("quarantine growth is flagged on the next run", kinds(bi.run(q, NOW)) == ["quarantine-grew"])
check("no further growth is ok again", bi.run(q, NOW)["ok"])

# export and drift
q = mkq(export_h=7)
check("export snapshot over 6 h is flagged", kinds(bi.run(q, NOW, save_state=False)) == ["export-stale"])
q = mkq(export_h=7)
fresh = q / "state/taskboard/board-live-20261204-1932.csv"
fresh.write_text("ID\n")
check("a fresh board-live export counts as the newest snapshot", bi.run(q, NOW, save_state=False)["ok"])
q = mkq(drift=(100, 90))
check("sync below 97 percent is flagged", kinds(bi.run(q, NOW, save_state=False)) == ["drift-low"])
q = mkq(drift_h=20)
check("a drift row older than 14 h is flagged", kinds(bi.run(q, NOW, save_state=False)) == ["drift-stale"])
q = mkq(drift=None)
check("missing drift log is flagged", kinds(bi.run(q, NOW, save_state=False)) == ["drift-stale"])

# Nov 28 to Dec 4 replay: hold with no owner, 90 h old ops, flush never succeeding for Board -> several findings
q = mkq(holds=[("BOARD_WRITES_HOLD", "restored after flush\n", 154)], ops=[(91.6, B)], last_success_h=0.1)
check("the Nov 28 to Dec 4 state fails on day 1", {"hold-no-owner", "op-age"} <= set(kinds(bi.run(q, NOW, save_state=False))))

# CLI: JSON and exit code, and --alert uses raise_alert (flag written, then cleared on an ok run)
q = mkq(ops=[(3, B)])
p = subprocess.run([sys.executable, str(HERE / "board_integrity_check.py"), "--queue", str(q), "--now", str(NOW), "--no-state", "--alert"],
                   capture_output=True, text=True)
out = json.loads(p.stdout)
check("CLI exits 1 with JSON findings", p.returncode == 1 and out["findings"][0]["kind"] == "op-age")
check("--alert writes ALERT-BOARD-INTEGRITY.flag through raise_alert", (q / "ALERT-BOARD-INTEGRITY.flag").exists() and out["alert"] == "raised")
(q / "dispatch/google-outbox.jsonl").write_text("")
p = subprocess.run([sys.executable, str(HERE / "board_integrity_check.py"), "--queue", str(q), "--now", str(NOW), "--no-state", "--alert"],
                   capture_output=True, text=True)
check("an ok run exits 0 and clears the flag", p.returncode == 0 and not (q / "ALERT-BOARD-INTEGRITY.flag").exists())

# the ask gate lets both Board alerts through (TASKBOARD-SYNC was silently rejected before Dec 4)
import needs_rodney_guard as nrg
check("gate_alert allows TASKBOARD-SYNC and BOARD-INTEGRITY",
      nrg.gate_alert("TASKBOARD-SYNC", "Task Board sync check failed 2 runs in a row: drift 12%").action == "ALLOW"
      and nrg.gate_alert("BOARD-INTEGRITY", "Board integrity: oldest pending Board op is 3.0 h old").action == "ALLOW")

# health sweep wiring
try:
    import health_sweep as hs
    check("health sweep lists the board check", "board" in hs.ALL_CHECKS and "board" in hs.CHECKS)
    q = mkq(ops=[(3, B)])
    items = hs.CHECKS["board"]({"queue": q, "now_ts": NOW, "dry_run": True})
    check("health sweep board check returns routine items", items and items[0]["source"] == "board" and items[0]["severity"] == "routine")
    check("dry-run sweep check writes no flag", not (q / "ALERT-BOARD-INTEGRITY.flag").exists())
except ImportError as e:
    check("health_sweep importable: %s" % e, False)

src = (HERE / "board_integrity_check.py").read_text()
check("no em dash in the tool", chr(0x2014) not in src)
print("ALL PASS" if not fails else "%d FAILED" % fails)
sys.exit(1 if fails else 0)
