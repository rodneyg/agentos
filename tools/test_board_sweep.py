#!/usr/bin/env python3
"""Board sweep: every ticket create and status change stages exactly one Board update (Dec 4 2026)."""
import os, sys, tempfile, json
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import board_task_update as btu

fails = 0
def check(name, cond):
    global fails
    print(("PASS " if cond else "FAIL ") + name)
    fails += 0 if cond else 1

home = Path(tempfile.mkdtemp()); q = home / "agent-queue"; (q / "docs").mkdir(parents=True)
idx = q / "docs" / "TASK_INDEX.tsv"
def write_index(rows):
    idx.write_text("id\tstatus\tarea\tagent\tdone\tlink\tfolder\tlessons\tdist_rows\tasks\tflags\n" +
                   "".join("\t".join([i, st, "Ops", ag, dn, "", f, "0", "0", "0", ""]) + "\n" for i, st, ag, dn, f in rows))
def staged(folder):
    p = home / folder / "pending-board-update.tsv"
    return [l.split("\t") for l in p.read_text().splitlines()[1:]] if p.exists() else []

# new headless ticket, no index row yet, no RESULT.md: create -> In Progress + Sent to agent
a = home / "T-994841232299000000000001-headless-job"; a.mkdir(); (a / "TASK.md").write_text("# Headless job\n")
r = btu.sweep(q, home=home)
rows = staged(a.name)
check("create stages one update with Status In Progress and Sent to agent",
      r["staged"] == 1 and ("Status", "In Progress") in [(x[4], x[5]) for x in rows] and "Sent to agent" in [x[4] for x in rows])
check("rerun with no change stages nothing", btu.sweep(q, home=home)["staged"] == 0 and len(staged(a.name)) == len(rows))

# completes: RESULT.md SUCCESS, index says Done
(a / "RESULT.md").write_text("STATUS: SUCCESS\n\nhttps://github.com/o/r/pull/7\n")
write_index([("T-994841232299000000000001", "Done", "Codex headless (gpt-6.2-sol)", "2026-12-04 18:00", a.name)])
r = btu.sweep(q, home=home); rows2 = staged(a.name)[len(rows):]
f = {x[4]: x[5] for x in rows2}
check("status change stages Done, Done at, PR link, Agent Codex",
      r["staged"] == 1 and f.get("Status") == "Done" and f.get("Done at (ET)") == "2026-12-04 18:00"
      and f.get("Result / PR link") == "https://github.com/o/r/pull/7" and f.get("Agent") == "Codex" and "Sent to agent" not in f)

# verify gate flips it to Failed -> Board word is Failed (Dec 4 2026, rules/BOARD_STATUS_MAPPING.md)
write_index([("T-994841232299000000000001", "Verify failed", "Codex headless", "2026-12-04 18:00", a.name)])
r = btu.sweep(q, home=home)
check("Verify failed stages Failed (never Blocked)", r["staged"] == 1 and staged(a.name)[-1][5] == "Failed")

# a ticket counts as covered only when a Board op exists, not when the agent says it staged one
b = home / "T-994841232299000000000002-agent-staged"; b.mkdir(); (b / "TASK.md").write_text("# B\n")
(b / "pending-board-update.tsv").write_text(btu.HEADER + "\nT-994841232299000000000002\tboard\tTasks\tticket:T-994841232299000000000002\tStatus\tDone\tx\n")
c2 = home / "T-994841232299000000000004-has-op"; c2.mkdir(); (c2 / "TASK.md").write_text("# C\n")
(q / "dispatch").mkdir(exist_ok=True)
(q / "dispatch" / "google-outbox-done.jsonl").write_text(json.dumps({"kind": "sheet_bulk_update_by_key", "spreadsheet_id": btu.BOARD_SHEET,
    "tab": "Tasks", "key_header": "ID", "fields": ["Status", "Title"], "rows": [["T-994841232299000000000004", "Done", "C"]]}) + "\n")
write_index([("T-994841232299000000000001", "Verify failed", "Codex", "", a.name),
             ("T-994841232299000000000002", "Done", "Gemini", "2026-12-04 17:00", b.name),
             ("T-994841232299000000000004", "Done", "Codex", "2026-12-04 17:00", c2.name)])
r = btu.sweep(q, home=home)
check("agent-staged TSV with no op behind it is staged again (Agent Gemini)", staged(b.name)[-1][4:6] == ["Done at (ET)", "2026-12-04 17:00"] and "Gemini" in [x[5] for x in staged(b.name)])
check("ticket with a Done op already enqueued is not staged again", staged(c2.name) == [] and r["staged"] == 1)

# old folder outside the window is skipped
c = home / "T-994841232299000000000003-old"; c.mkdir(); os.utime(c, (1, 1))
check("folder older than the window is skipped", btu.sweep(q, home=home)["seen"] == 3)
check("ledger written", json.loads((q / btu.LEDGER_REL).read_text()).get("T-994841232299000000000001") == "Failed")

# drain: header-less file with literal backslash-t, 'ticket:' keys and blank keys all become Board ID ops
import google_outbox as g
h2 = Path(tempfile.mkdtemp()); q2 = h2 / "agent-queue"; (q2 / "dispatch").mkdir(parents=True); (q2 / "state").mkdir()
d1 = h2 / "T-994841232299000000000010-noheader"; d1.mkdir()
(d1 / "pending-board-update.tsv").write_text("T-994841232299000000000010\\tboard\\tTasks\\t\\tStatus\\tIn progress\\tx\nT-994841232299000000000010\tboard\tTasks\t\tStatus\tDone\tx\n")
d2 = h2 / "T-994841232299000000000011-ticketkey"; d2.mkdir()
(d2 / "pending-board-update.tsv").write_text(btu.HEADER + "\nT-994841232299000000000011\tboard\tTasks\tticket:T-994841232299000000000011\tResult\tok\tx\n")
queued = []
orig = g.enqueue
g.enqueue = lambda queue, op, now=None: queued.append(op)
try:
    g.drain_task_pending(q2, home=h2)
finally:
    g.enqueue = orig
rows = {r[0]: r for op in queued if op.get("tab") == "Tasks" for r in op["rows"]}
check("drain: header-less literal-tab file lands as T-10 Status Done", "T-994841232299000000000010" in rows and "Done" in rows["T-994841232299000000000010"])
check("drain: 'ticket:' key lands as the plain Board ID", "T-994841232299000000000011" in rows and not any(k.startswith("ticket:") for k in rows))
check("drain: APPLIED_AT is the newest mtime read, so later writes re-drain",
      abs(g._dt.datetime.fromisoformat((d1 / "APPLIED_AT").read_text().strip()).timestamp() - (d1 / "pending-board-update.tsv").stat().st_mtime) < 0.01
      if hasattr(g, "_dt") else abs(__import__("datetime").datetime.fromisoformat((d1 / "APPLIED_AT").read_text().strip()).timestamp() - (d1 / "pending-board-update.tsv").stat().st_mtime) < 0.01)

# two folders, one ID: TASK_INDEX picks the folder, no flip-flop between runs
h3 = Path(tempfile.mkdtemp()); q3 = h3 / "agent-queue"; (q3 / "docs").mkdir(parents=True)
x1 = h3 / "T-11165-first"; x1.mkdir(); (x1 / "RESULT.md").write_text("STATUS: SUCCESS\n")
x2 = h3 / "T-11165-second"; x2.mkdir()
(q3 / "docs" / "TASK_INDEX.tsv").write_text("id\tstatus\tarea\tagent\tdone\tlink\tfolder\tlessons\tdist_rows\tasks\tflags\nT-11165\tReady\tOps\tCodex\t\t\tT-11165-second\t0\t0\t0\t\n")
btu.sweep(q3, home=h3)
check("same ID in two folders: second sweep stages nothing", btu.sweep(q3, home=h3)["staged"] == 0 and not (x1 / "pending-board-update.tsv").exists())

print("ALL PASS" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
