#!/usr/bin/env python3
"""sheet_sync writes only the Board's real columns (Dec 4 2026, Mini Ops review)."""
import json, sys, tempfile
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import sheet_sync as ss

fails = 0
def check(name, cond):
    global fails
    print(("PASS " if cond else "FAIL ") + name); fails += 0 if cond else 1

q = Path(tempfile.mkdtemp())
(q / "state").mkdir(); (q / "dispatch").mkdir()
sent = []
class FakeOutbox:
    MAX_ATTEMPTS = 3
    @staticmethod
    def enqueue(queue, op): sent.append(op)
    @staticmethod
    def pending(queue): return []
ss.enqueue_row.__defaults__ = (FakeOutbox,)
live = ss.BOARD_COLUMNS

r = ss.update("T-22390", {"goal": "Ship it", "owner": "Codex", "next_action": "Owner starts", "status": "Queued", "created": "2026-12-04 18:00"}, "mini", q)
op = sent[-1]
check("new: only real Board headers", set(op["fields"]) <= set(live) and op["fields"])
check("new: no Version guard, no Version/Last writer/Last update/Next action/Evidence headers",
      "version_field" not in op and not {"Version", "Last writer", "Last update (ET)", "Next action", "Evidence"} & set(op["fields"]))
check("new: Queued is written as Todo", op["rows"][0][1 + op["fields"].index("Status")] == "Todo")
ss.update("T-22390", {"status": "Blocked", "blocker": "Needs the API key", "next_action": "Rodney adds the key"}, "mini", q)
op = sent[-1]; cells = dict(zip(op["fields"], op["rows"][0][1:]))
check("blocked: next action lands in Blocker / needs Rodney", cells.get("Blocker / needs Rodney") == "Needs the API key. Next: Rodney adds the key")
ss.update("T-22390", {"owner": "Gemini", "status": "Accepted by Gemini"}, "gemini", q)
cells = dict(zip(sent[-1]["fields"], sent[-1]["rows"][0][1:]))
check("accept: Accepted by X is In Progress on the Board", cells.get("Status") == "In Progress" and cells.get("Agent") == "Gemini")
ss.update("T-22390", {"status": "Done", "evidence": "https://github.com/o/r/pull/1", "finished": "2026-12-04 18:20"}, "gemini", q)
op = sent[-1]; cells = dict(zip(op["fields"], op["rows"][0][1:]))
check("done: evidence in Why (evidence), Done at (ET) set, blocker cleared",
      cells.get("Why (evidence)") == "https://github.com/o/r/pull/1" and cells.get("Done at (ET)") == "2026-12-04 18:20"
      and cells.get("Blocker / needs Rodney") == ss.CLEAR and cells.get("Status") == "Done")

# ack clears dirty from the op's own record
done = dict(op); done["status"] = "done"
(q / "dispatch" / "google-outbox-done.jsonl").write_text(json.dumps(done) + "\n")
ss.ack(q)
check("ack clears every dirty field the op carried", ss.get("T-22390", q)["dirty"] == {})

# dry run against a header file
hf = q / "headers.csv"; hf.write_text(",".join(live) + "\n")
idf = q / "ids.txt"; idf.write_text("T-1\n")
ss.update("T-22391", {"goal": "x", "owner": "Codex", "next_action": "go", "status": "Queued"}, "mini", q)
out = ss.dryrun(q, hf, idf)
check("dry run passes on the real header row", out["pass"] and out["ops"] == 1 and out["appends"] == 1)
hf.write_text(",".join(h for h in live if h != "Priority") + "\n")
ss.update("T-22391", {"priority": "High"}, "mini", q)
check("dry run fails when a header is missing", not ss.dryrun(q, hf)["pass"])
print("ALL PASS" if not fails else f"{fails} FAILED"); sys.exit(1 if fails else 0)
