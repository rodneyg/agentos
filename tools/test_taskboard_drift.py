#!/usr/bin/env python3
"""Tests for tools/taskboard_drift.py (Dec 4 2026). Temp queue only; never touches the real board or Slack."""
import csv, json, os, shutil, subprocess, sys, tempfile
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import taskboard_drift as t

bad = []
def check(n, ok):
    print(("PASS " if ok else "FAIL ") + n)
    if not ok:
        bad.append(n)

# status classes
check("class: Done/Verified", t.cls("Done") == "done" and t.cls("Verified") == "done")
check("class: waiting on Rodney is blocked", t.cls("waiting on Rodney") == "blocked" and t.cls("Hold") == "blocked")
# Dec 4 2026 (rules/BOARD_STATUS_MAPPING.md rule 7)
check("class: Needs attention and 'Failed: <text>' are failed", t.cls("Needs attention") == "failed" == t.cls("Failed: lint"))
check("class: Parked/Deferred/Snoozed are deferred", all(t.cls(x) == "deferred" for x in ("Parked", "Deferred", "Snoozed")))
check("class: Skipped/superseded are cancelled", t.cls("Skipped") == t.cls("superseded") == "cancelled")
check("match: Board Blocked no longer matches a record Failed", not t.same_board_status("Blocked", "Failed"))
check("match: Board Failed matches record Verify failed", t.same_board_status("Failed", "Verify failed"))
check("match: Board Deferred matches record Parked", t.same_board_status("Deferred", "Parked"))
check("bundle map: Failed stays Failed", t.BOARD_MAP["Failed"] == "Failed" and t.BOARD_MAP["Verify failed"] == "Failed")
check("class: Todo/Ready/Backlog/blank are open", all(t.cls(x) == "open" for x in ("Todo", "Ready", "Backlog", "", "None")))
check("class: Canceled spellings", t.cls("Canceled") == t.cls("Cancelled") == "cancelled")
check("class: Verify failed is failed", t.cls("Verify failed") == "failed" == t.cls("Failed"))

HDR = ["ID", "Linear ID", "Title", "Description / acceptance criteria", "Product/Area", "Status", "Agent", "Sent to agent", "Done at (ET)", "Turnaround",
       "Result / PR link", "Blocker / needs Rodney", "Notes", "Priority", "Why (evidence)", "Created (ET)", "Started (ET)", "Finished (ET)", "Recurrence"]

def brow(**k):
    r = {h: "" for h in HDR}
    r.update(k)
    return [r[h] for h in HDR]

def mkq(tmp, board, roster, index, deleg, snap_age_h=1, outbox=0):
    q = Path(tmp)
    for d in ("docs", "state/taskboard", "dispatch", "tools"):
        (q / d).mkdir(parents=True, exist_ok=True)
    sp = q / "state/taskboard/board-snapshot.csv"
    with open(sp, "w", newline="") as fh:
        w = csv.writer(fh); w.writerow(HDR); w.writerows(board)
    old = (t.now_et().timestamp() - snap_age_h * 3600)
    os.utime(sp, (old, old))
    with open(q / "state/taskboard/cos_tasks.tsv", "w") as fh:
        fh.write("cos_id\tboard_id\ttitle\tstatus\towner\tblocker\tnext_action\tevidence\tdelegation_id\n")
        for r in roster:
            fh.write("\t".join(r) + "\n")
    with open(q / "docs/TASK_INDEX.tsv", "w") as fh:
        fh.write("id\tstatus\tarea\tagent\tdone\tlink\tfolder\tlessons\tdist_rows\tasks\tflags\n")
        for r in index:
            fh.write("\t".join(r) + "\n")
    with open(q / "state/delegation_log.tsv", "w") as fh:
        fh.write("id\tdate_et\ttask\ttask_type\tbot\ttool\toutcome\tfailure_reason\tlearned\tdelegated_by\tevidence\trev\trecorded_at\n")
        for r in deleg:
            fh.write("\t".join(r) + "\n")
    with open(q / "dispatch/google-outbox.jsonl", "w") as fh:
        for i in range(outbox):
            fh.write(json.dumps({"id": str(i), "queued_at": t.now_et().timestamp() - 3600 * 5}) + "\n")
    # fake alert tools that only leave markers
    (q / "tools/raise_alert.py").write_text("import sys,pathlib\npathlib.Path(sys.argv[sys.argv.index('--queue')+1],'RAISED.marker').write_text(' '.join(sys.argv))\n")
    (q / "tools/slack_post.py").write_text("import sys,pathlib\npathlib.Path(__file__).parent.parent.joinpath('SLACKED.marker').write_text(' '.join(sys.argv[1:]))\n")
    return q

NOW = t.now_et()
today = NOW.strftime("%Y-%m-%d %H:%M")
old = "2026-11-01 10:00"
tmp = tempfile.mkdtemp()
board = [
    brow(**{"ID": "T-1", "Status": "Done", "Notes": "ok", "Done at (ET)": today}),
    brow(**{"ID": "T-2", "Status": "Todo"}),                       # mini says Done -> mismatch
    brow(**{"ID": "T-4", "Status": "In Progress", "Sent to agent": old}),  # stale
    brow(**{"ID": "T-4", "Status": "In Progress"}),                # duplicate id
    brow(**{"ID": "T-22761", "Linear ID": "COS-285", "Status": "waiting on Rodney"}),
    brow(**{"ID": "T-22762", "Linear ID": "COS-168", "Status": "In Progress"}),   # roster says Done
    brow(**{"ID": "T-22765", "Linear ID": "COS-290", "Status": "Done", "Notes": "D-0001 booked"}),
]
roster = [
    ["COS-285", "T-22761", "Drive", "waiting on Rodney", "CoS", "", "", "", ""],
    ["COS-168", "T-22762", "Docs", "Done", "CoS", "", "", "", ""],
    ["COS-999", "T-22999", "Missing row", "In Progress", "CoS", "", "", "", ""],
    ["COS-290", "T-22765", "Page", "Done", "CoS", "", "", "", "D-0001"],
]
index = [
    ["T-1", "Done", "Ops", "Codex", today, "https://x", "T-1-a", "0", "0", "0", ""],
    ["T-2", "Done", "Ops", "Codex", today, "https://x", "T-2-b", "0", "0", "0", ""],
    ["T-3", "Done", "Ops", "Codex", today, "https://x", "T-3-c", "0", "0", "0", ""],       # missing from board
    ["T-5", "Done", "Ops", "Codex", old, "", "T-5-old", "0", "0", "0", ""],                 # out of window
    ["T-6", "Blocked", "Ops", "Codex", old, "", "T-6-blk", "0", "0", "0", ""],              # blocked always in scope, missing
]
deleg = [["D-0001", "2026-12-04 17:00", "task", "x", "Codex", "tool", "success", "", "", "CoS", "", "1", "t"],
         ["D-0002", "2026-12-04 17:00", "task2", "x", "Codex", "tool", "pending", "", "", "CoS", "", "1", "t"]]
q = mkq(tmp, board, roster, index, deleg, outbox=3)
res = t.run_check(q, q / "state/taskboard/board-snapshot.csv", 7, False, NOW)
check("cos scope: 2 of 4 match (missing row and status mismatch fail)", res["scopes"]["cos"] == (2, 4))
check("mini scope: T-1 ok; T-2, T-3, T-6 drift; T-5 out of window", res["scopes"]["mini"] == (1, 4) and res["mini_out_of_scope"] == 1)
check("deleg scope: D-0001 found, D-0002 missing", res["scopes"]["deleg"] == (1, 2))
check("sync %: 4 of 10", res["checked"] == 10 and res["matched"] == 4 and res["drift_pct"] == 60.0)
check("duplicate id counted", res["dup_ids"] == 1)
check("stale 48h counted", res["stale_48h"] >= 1)
# quarantine counts unresolved op ids, not lines
import json as _j
qd = q / "dispatch"
with open(qd / "google-outbox-quarantine.jsonl", "w") as fh:
    for o in [{"id": "a", "key": "k1"}, {"id": "a", "key": "k1"},                      # same op twice, unresolved
              {"id": "b", "key": "k2"}, {"id": "b", "key": "k2", "reconciled_at": "x"},  # reconciled later
              {"id": "c", "key": "k3"},                                               # later landed (done)
              {"id": "d", "key": "k4"}]:                                              # unresolved
        fh.write(_j.dumps(o) + "\n")
    fh.write("not json\n")
with open(qd / "google-outbox-done.jsonl", "w") as fh:
    fh.write(_j.dumps({"id": "c"}) + "\n")
import taskboard_drift as _td
check("quarantine: 7 lines but only 2 unresolved ops (a, d)", _td.count_unresolved_quarantine(q) == 2)
check("outbox backlog read", res["outbox"]["pending"] == 3 and 4.5 < res["outbox"]["oldest_h"] < 5.5)
kinds = {(c[0], c[1]) for c in res["corrections"]}
check("corrections name the missing row and the status fixes", ("T-3", "ROW") in kinds and ("T-2", "Status") in kinds and ("T-22762", "Status") in kinds and ("T-22999", "ROW") in kinds)

# streak and alert: stale snapshot twice -> alert exactly on run 2
def run(extra=()):
    return subprocess.run([sys.executable, str(HERE / "taskboard_drift.py"), "check", "--queue", str(q), "--json"] + list(extra), capture_output=True, text=True)
r1 = run()
check("run 1 broken (60 percent) exits 1 and no alert yet", r1.returncode == 1 and not (q / "SLACKED.marker").exists())
r2 = run()
check("run 2 fails twice in a row: flag raised and one Slack post", (q / "RAISED.marker").exists() and (q / "SLACKED.marker").exists() and "needs-rodney" in (q / "SLACKED.marker").read_text())
check("alert text has no em dash", not any(c in (q / "SLACKED.marker").read_text() for c in "\u2013\u2014"))
(q / "SLACKED.marker").unlink()
r3 = run()
check("run 3 does not re-alert", not (q / "SLACKED.marker").exists())
log = list(csv.DictReader(open(q / "state/taskboard_drift.tsv"), delimiter="\t"))
check("log has 3 rows with growing streak", [r["streak"] for r in log] == ["1", "2", "3"] and log[0]["drift_pct"] == "60.0")

# bundle writes the append rows and status updates
rb = subprocess.run([sys.executable, str(HERE / "taskboard_drift.py"), "bundle", "--queue", str(q), "--event", "test"], capture_output=True, text=True)
ap_rows = (q / "state/taskboard/apply/append_rows.tsv").read_text().splitlines()
check("bundle appends the missing tickets T-3 and T-6 with 19 columns", len(ap_rows) == 2 and all(len(r.split("\t")) == 19 for r in ap_rows) and ap_rows[0].startswith("T-3\t"))
check("bundle status update for T-2", (q / "state/taskboard/apply/status_updates.tsv").read_text().startswith("T-2\tDone\tTodo"))

# drift band 3 to 10 percent is not a failure
bandb = [brow(**{"ID": "T-%d" % i, "Status": "Done", "Notes": "n", "Done at (ET)": today}) for i in range(1, 36)]
bandi = [["T-%d" % i, "Done", "Ops", "Codex", today, "https://x", "T-%d-a" % i, "0", "0", "0", ""] for i in range(1, 38)]
q5 = mkq(tempfile.mkdtemp(), bandb, [], bandi, [])
rb2 = subprocess.run([sys.executable, str(HERE / "taskboard_drift.py"), "check", "--queue", str(q5), "--json"], capture_output=True, text=True)
j = json.loads(rb2.stdout)["row"]
check("drift band (2 of 37 missing is 5.4 percent): status drift, exit 0, streak stays 0", j["status"] == "drift" and rb2.returncode == 0 and j["streak"] == 0)

# healthy board resets the streak
good_board = board + [brow(**{"ID": "T-3", "Status": "Done", "Notes": "n"}), brow(**{"ID": "T-6", "Status": "Blocked"}), brow(**{"ID": "T-22999", "Linear ID": "COS-999", "Status": "In Progress"}),
                      brow(**{"ID": "T-9", "Status": "In Progress", "Notes": "D-0002", "Started (ET)": today})]
good_board[1] = brow(**{"ID": "T-2", "Status": "Done", "Notes": "n"})
good_board[3] = brow(**{"ID": "T-7", "Status": "Done", "Notes": "x"})
good_board[5] = brow(**{"ID": "T-22762", "Linear ID": "COS-168", "Status": "Done"})
q2 = mkq(tempfile.mkdtemp(), good_board, roster, index, deleg, outbox=0)
rr = subprocess.run([sys.executable, str(HERE / "taskboard_drift.py"), "check", "--queue", str(q2), "--json"], capture_output=True, text=True)
check("healthy board: exit 0 and 0 percent drift", rr.returncode == 0 and json.loads(rr.stdout)["row"]["drift_pct"] in (0, 0.0))

# missing snapshot = stale, counted as failure
q3 = Path(tempfile.mkdtemp()); (q3 / "state/taskboard").mkdir(parents=True)
r = subprocess.run([sys.executable, str(HERE / "taskboard_drift.py"), "check", "--queue", str(q3), "--json", "--dry-alert"], capture_output=True, text=True)
check("missing snapshot is a stale failure", r.returncode == 1 and json.loads(r.stdout)["row"]["status"] == "stale")

# old snapshot = stale
q4 = mkq(tempfile.mkdtemp(), good_board, roster, index, [deleg[0]], snap_age_h=40)
r = subprocess.run([sys.executable, str(HERE / "taskboard_drift.py"), "check", "--queue", str(q4), "--json", "--dry-alert"], capture_output=True, text=True)
check("snapshot older than 30 h is stale", json.loads(r.stdout)["row"]["status"] == "stale")

# event runs never change the streak or alert
before = json.load(open(q / "state/taskboard/drift_state.json"))["streak"]
(q / "SLACKED.marker").exists() and (q / "SLACKED.marker").unlink()
subprocess.run([sys.executable, str(HERE / "taskboard_drift.py"), "check", "--queue", str(q), "--event", "delegation_log"], capture_output=True, text=True)
check("event run keeps the streak and sends nothing", json.load(open(q / "state/taskboard/drift_state.json"))["streak"] == before and not (q / "SLACKED.marker").exists())

# Advisor S1: deleg-report classifies each D-id from a live read and writes nothing
_q = Path(tempfile.mkdtemp())
(_q / "state").mkdir()
(_q / "state" / "delegation_log.tsv").write_text(
    "id\trev\toutcome\nD-1\t1\tpending\nD-1\t2\tsuccess\nD-2\t1\tsuccess\nD-3\t1\tpending\n")
_snap = _q / "snap.csv"
_snap.write_text("ID,Status,Notes,Why (evidence),Title\nT-1,Done,D-1,,a\nT-2,In Progress,D-2,,b\n")
_before = _snap.read_bytes()
_rep = {r["did"]: r["verdict"] for r in t.deleg_report(_q, _snap)}
check("deleg_report verdicts per id", _rep == {"D-1": "matched", "D-2": "status_mismatch", "D-3": "no_row"})
check("deleg_report leaves the snapshot untouched", _snap.read_bytes() == _before)
shutil.rmtree(_q, ignore_errors=True)
src = (HERE / "taskboard_drift.py").read_text()
check("no em or en dash in the tool", not any(c in src for c in "\u2013\u2014"))
for d in (tmp,):
    shutil.rmtree(d, ignore_errors=True)
print("\n%d failed" % len(bad) if bad else "\nALL PASS")
sys.exit(1 if bad else 0)
