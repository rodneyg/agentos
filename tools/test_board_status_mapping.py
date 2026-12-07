#!/usr/bin/env python3
"""Board status mapping (Dec 4 2026, rules/BOARD_STATUS_MAPPING.md): every writer keeps Failed, Deferred and
Canceled distinct from Blocked, Done and Canceled are terminal, and a Failed row is never rewritten to Blocked.
Covers google_outbox.canon_board_status, board_task_update, sheet_sync.board_status, board_outbox_catchup
status_regresses and the sheets_code_writer.mjs guards (through node)."""
import json, shutil, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import google_outbox as g
import board_task_update as btu
import sheet_sync as ss
import board_outbox_catchup as cu

fails = 0


def check(name, cond):
    global fails
    print(("PASS " if cond else "FAIL ") + name)
    fails += 0 if cond else 1


# google_outbox
check("allowed list has the nine Board values", g.BOARD_STATUS_ALLOWED == (
    "Backlog", "Todo", "In Progress", "In Review", "Done", "Blocked", "Failed", "Deferred", "Canceled"))
for v, want in [("Failed", "Failed"), ("failed", "Failed"), ("Verify failed", "Failed"), ("check failed: lint", "Failed"),
                ("Needs attention", "Failed"), ("Failed: timeout", "Failed"), ("Parked", "Deferred"),
                ("deferred", "Deferred"), ("Snoozed", "Deferred"), ("Canceled", "Canceled"), ("Cancelled", "Canceled"),
                ("superseded", "Canceled"), ("Skipped", "Canceled"), ("won't do", "Canceled"), ("waiting on Rodney", "Blocked"),
                ("Needs Rodney: approve", "Blocked"), ("Hold", "Blocked"), ("Blocked", "Blocked"), ("Done", "Done"),
                ("Ready (staged)", "Todo"), ("Review", "In Review"), ("In progress", "In Progress")]:
    check(f"canon_board_status({v!r}) == {want}", g.canon_board_status(v) == want)
item = {"kind": "sheet_bulk_update_by_key", "spreadsheet_id": g.BOARD_ID, "tab": "Tasks", "key_header": "ID",
        "fields": ["Status", "Notes"], "rows": [["T-1", "Verify failed", ""]]}
check("canon_board_item keeps Failed and moves the detail to Notes",
      g.canon_board_item(item)["rows"][0][1:] == ["Failed", "Status detail: Verify failed"])

# board_task_update
tmp = Path(tempfile.mkdtemp())
f = tmp / "T-1-x"; f.mkdir()
(f / "RESULT.md").write_text("STATUS: FAILED\nno outcome\n")
check("RESULT STATUS: FAILED stages Failed", btu.result_status(f) == "Failed")
(f / "RESULT.md").write_text("STATUS: BLOCKED\n")
check("RESULT STATUS: BLOCKED stages Blocked", btu.result_status(f) == "Blocked")
(f / "RESULT.md").write_text("STATUS: CANCELLED\n")
check("RESULT STATUS: CANCELLED stages Canceled (Board spelling)", btu.result_status(f) == "Canceled")
check("index Verify failed maps to Failed", btu.INDEX_STATUS["verify failed"] == "Failed" == btu.INDEX_STATUS["failed"])
shutil.rmtree(tmp, ignore_errors=True)

# sheet_sync
check("sheet_sync Failed stays Failed", ss.board_status("Failed") == "Failed")
check("sheet_sync Queued -> Todo, Accepted by X -> In Progress",
      ss.board_status("Queued") == "Todo" and ss.board_status("Accepted by Codex") == "In Progress")
check("sheet_sync status list carries Failed and Deferred", {"Failed", "Deferred", "Canceled"} <= set(ss.BOARD_STATUS_LIST))

# board_outbox_catchup mirrors the writer
check("catchup: Failed -> Blocked regresses", cu.status_regresses("Failed", "Blocked"))
check("catchup: Failed -> In Progress allowed", not cu.status_regresses("Failed", "In Progress"))
check("catchup: Done terminal", cu.status_regresses("Done", "Failed") and cu.status_regresses("Done", "In Progress"))
check("catchup: Canceled terminal", cu.status_regresses("Canceled", "Todo") and not cu.status_regresses("Canceled", "Canceled"))

# sheets_code_writer.mjs guards (node)
js = r"""
import(process.env.SCW_PATH).then(m => {
  const out = {};
  for (const [a, b] of JSON.parse(process.env.SCW_PAIRS)) {
    out[a + '>' + b] = [m.statusRegresses(a, b), m.statusForward(a, b), m.protectedChange('Status', a, b)];
  }
  // dropGuarded in both guard modes and the unguarded regression filter
  const grid = [['ID', 'Status'], ['T-1', 'Failed'], ['T-2', 'Done'], ['T-3', 'Canceled'], ['T-4', 'Failed']];
  const w = [[2, 2, 'Blocked'], [3, 2, 'In Progress'], [4, 2, 'Todo'], [5, 2, 'In Progress']];
  out.fill = m.dropGuarded(w, grid, ['ID', 'Status'], new Set(), 'fill-blank').keep.map(x => x[0]);
  out.protect = m.dropGuarded(w, grid, ['ID', 'Status'], new Set(), 'protect').keep.map(x => x[0]);
  out.plain = m.dropStatusRegressions(w, grid, 2).keep.map(x => x[0]);
  out.reopen = m.dropStatusRegressions(w, grid, 2, true).keep.map(x => x[0]);
  console.log(JSON.stringify(out));
});
"""
pairs = [["Failed", "Blocked"], ["Failed", "In Progress"], ["Done", "Failed"], ["Done", "In Progress"],
         ["Canceled", "Todo"], ["In Progress", "Canceled"], ["Blocked", "Failed"], ["Todo", "Failed"],
         ["Deferred", "Todo"], ["In Review", "Todo"], ["Failed: lint", "Blocked"]]
node = shutil.which("node")
if not node:
    check("node available for sheets_code_writer.mjs tests", False)
else:
    import os  # the writer reads its own argv when imported, so inputs go through the environment
    r = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=60,
                       env=dict(os.environ, SCW_PATH=str(HERE / "sheets_code_writer.mjs"), SCW_PAIRS=json.dumps(pairs)))
    try:
        o = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        o = {}
        print(r.stderr[-500:])
    reg = lambda k: o.get(k, [None])[0]
    fwd = lambda k: o.get(k, [None, None])[1]
    prot = lambda k: o.get(k, [None, None, None])[2]
    check("writer: Failed stays Failed (Blocked write regresses in every mode)",
          reg("Failed>Blocked") is True and fwd("Failed>Blocked") is False and prot("Failed>Blocked") is True
          and reg("Failed: lint>Blocked") is True)
    check("writer: Failed -> In Progress allowed (retry)", reg("Failed>In Progress") is False and fwd("Failed>In Progress") is True
          and prot("Failed>In Progress") is False)
    check("writer: Done terminal", reg("Done>Failed") is True and reg("Done>In Progress") is True and fwd("Done>Failed") is False)
    check("writer: Canceled terminal", reg("Canceled>Todo") is True and fwd("Canceled>Todo") is False and prot("Canceled>Todo") is True)
    check("writer: any open row may be Canceled", fwd("In Progress>Canceled") is True and reg("In Progress>Canceled") is False)
    check("writer: Blocked -> Failed and Todo -> Failed allowed", fwd("Blocked>Failed") is True and fwd("Todo>Failed") is True)
    check("writer: Deferred -> Todo lands unguarded/protect, kept under fill-blank (MO-29)",
          reg("Deferred>Todo") is False and prot("Deferred>Todo") is False and fwd("Deferred>Todo") is False)
    check("writer: In Review -> Todo still a regression", reg("In Review>Todo") is True)
    check("writer fill-blank: only the Failed -> In Progress retry lands", o.get("fill") == [5])
    check("writer protect: only the Failed -> In Progress retry lands", o.get("protect") == [5])
    check("writer unguarded: Failed->Blocked, Done->, Canceled-> dropped", o.get("plain") == [5])
    check("writer allow_regress reopen lets every write through", o.get("reopen") == [2, 3, 4, 5])

src = "".join((HERE / n).read_text() for n in ("google_outbox.py", "sheets_code_writer.mjs", "board_task_update.py"))
check("no em dash in the changed code", chr(0x2014) not in src)
print("ALL PASS" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
