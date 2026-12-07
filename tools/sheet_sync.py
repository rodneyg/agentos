#!/usr/bin/env python3
"""Agent Task Board sync for the Mini queue (Nov 27 2026, Rodney via Chief of Staff).

The queue on disk, events.log and the Google outbox stay the source of truth. This module keeps one
local row per Board ID (state/board-sync/rows.json), records every change in an append-only journal
(dispatch/board-sync-journal.jsonl), and hands the Sheet write to the EXISTING outbox
(tools/google_outbox.py enqueue -> watchdog flush -> sheets_code_writer.mjs). It never talks to Google
itself, so a slow or down Sheet never blocks dispatch: ops wait in the outbox and replay in order.

Write rules (Nov 26 Tasks-tab wipe):
  * one keyed per-row upsert per ID (sheet_bulk_update_by_key, key_header "ID"); columns by header NAME
  * only the cells that changed since the last confirmed write (dirty fields), never a range
  * a version guard: the op carries the Version the Mini last saw; the writer skips a row whose
    Version cell moved (another agent wrote it) and reports "version conflict", which lands in
    dispatch/board-sync-conflicts.jsonl and is re-based on the next pass
Statuses: Queued, In Progress, Handoff pending, Accepted by <X>, Blocked, Failed, Canceled, Done.
Done needs an https Evidence link. Blocked needs a Next action (the recovery step).
Hooks: `tick` tails events.log from a saved offset and maps dispatch-launched, dispatch-verified,
dispatch-parked, capacity-parked, the reroute events and cancel/supersede events onto rows.
No model calls. Never prints tokens.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import re
import sys
from pathlib import Path

QUEUE = Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))
BOARD_ID = "1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90"
TAB = "Tasks"
# canonical field -> Board header (resolved by NAME by the writer; never by position)
HEADERS = {
    "id": "ID", "goal": "Title", "owner": "Agent", "status": "Status", "priority": "Priority",
    "next_action": "Next action", "blocker": "Blocker / needs Rodney", "evidence": "Evidence",
    "last_update": "Last update (ET)", "version": "Version", "last_writer": "Last writer",
    "notes": "Notes", "result": "Result / PR link", "started": "Started (ET)", "finished": "Finished (ET)",
    "created": "Created (ET)",
}
NEW_COLUMNS = []  # Dec 4 2026: no new Board columns; see BOARD_COLUMNS / board_cells
ALIASES = {"title": "goal", "agent": "owner", "next": "next_action", "nextaction": "next_action",
           "link": "evidence", "pr": "result", "writer": "last_writer"}
STATUSES = ["Queued", "In Progress", "Handoff pending", "Blocked", "Failed", "Canceled", "Done",
            "Todo", "Backlog", "In Review"]  # plus "Accepted by <name>"
PRIORITIES = {k.lower(): k for k in ("Urgent", "High", "Medium", "Low", "P0", "P1", "P2", "P3")}


def P_EVENTS_FALLBACK(queue=None):
    return p(queue)["dir"] / "rejected-values.jsonl"


CLEAR = "none"  # the writer skips empty cells, so a cleared Blocker is written as "none"
URL = re.compile(r"https://\S+")
EV_TID = re.compile(r"^(T-\d+)(?:\.[a-z]\d+|\.y\d+)?$")


def p(queue=None):
    q = Path(queue or QUEUE)
    return {"q": q, "dir": q / "state" / "board-sync", "rows": q / "state" / "board-sync" / "rows.json",
            "cursor": q / "state" / "board-sync" / "cursor.json", "lock": q / "state" / "board-sync" / "lock",
            "journal": q / "dispatch" / "board-sync-journal.jsonl",
            "conflicts": q / "dispatch" / "board-sync-conflicts.jsonl",
            "events": q / "events.log", "done": q / "dispatch" / "google-outbox-done.jsonl"}


def now_et():
    return dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")


class Lock:
    def __init__(self, P):
        self.P = P

    def __enter__(self):
        self.P["dir"].mkdir(parents=True, exist_ok=True)
        self.P["journal"].parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.P["lock"], "a")
        fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


def _load(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def _save(path, obj):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, sort_keys=True) + "\n")
    os.replace(tmp, path)


def _append(path, rec):
    with open(path, "a") as fh:
        fh.write(json.dumps(rec, sort_keys=True) + "\n")


def canon_field(name):
    k = re.sub(r"[^a-z_]", "", str(name).strip().lower().replace(" ", "_").replace("-", "_"))
    k = ALIASES.get(k.replace("_", ""), ALIASES.get(k, k))
    if k not in HEADERS or k in ("id", "version", "last_update", "last_writer"):
        raise ValueError(f"unknown or managed field {name!r}; use one of: " + ", ".join(
            f for f in HEADERS if f not in ("id", "version", "last_update", "last_writer")))
    return k


def canon_status(v):
    s = str(v or "").strip()
    low = s.lower()
    if low.startswith("accepted by"):
        who = s[len("accepted by"):].strip()
        if not who:
            raise ValueError("Accepted by needs a name")
        return f"Accepted by {who}"
    for x in STATUSES:
        if low == x.lower():
            return x
    alias = {"in progress": "In Progress", "running": "In Progress", "cancelled": "Canceled",
             "handoff": "Handoff pending", "queued": "Queued", "ready": "Queued", "staged": "Queued"}
    if low in alias:
        return alias[low]
    raise ValueError(f"status {s!r} not allowed; use " + ", ".join(STATUSES[:7]) + ", Accepted by <name>")


class Conflict(Exception):
    pass


def update(ident, changes, writer, queue=None, expect_version=None, source="cli", enqueue=True):
    """Apply changes to one row. Returns the row. Raises ValueError on a rule break, Conflict on a
    stale expect_version."""
    P = p(queue)
    if not re.match(r"^[A-Za-z]+-[A-Za-z0-9-]+$", str(ident or "")):
        raise ValueError(f"bad row id {ident!r}")
    ch = {}
    for k, v in changes.items():
        f = canon_field(k)
        v = "" if v is None else str(v).strip()
        if f == "status" and v:
            v = canon_status(v)
        if f == "priority" and v:
            # Dec 4 2026 (board integrity): a CLI `new --priority Jobs` (an area, not a priority) put 'Jobs'
            # into the Board Priority column. Only real priorities pass; anything else is dropped and logged.
            pv = PRIORITIES.get(v.lower())
            if not pv:
                _append(P_EVENTS_FALLBACK(queue), {"ts": now_et(), "id": ident, "event": "priority-rejected", "value": v[:60]})
                continue
            v = pv
        ch[f] = v
    with Lock(P):
        rows = _load(P["rows"], {})
        row = rows.get(ident) or {"fields": {}, "version": 0, "dirty": {}, "sheet_version": 0}
        if expect_version is not None and int(expect_version) != int(row["version"]):
            raise Conflict(f"{ident} is at version {row['version']}, not {expect_version}; re-read and retry")
        merged = dict(row["fields"]); merged.update({k: v for k, v in ch.items()})
        st = merged.get("status", "")
        if st == "Done" and not URL.match(merged.get("evidence", "")):
            raise ValueError("Done needs an https link in evidence= (verified proof). Not closed.")
        if st == "Blocked" and not merged.get("next_action", "").strip():
            raise ValueError("Blocked needs next_action= with the exact recovery step")
        if st == "Done" and merged.get("blocker") and merged.get("blocker") != CLEAR:
            merged["blocker"] = CLEAR; ch["blocker"] = CLEAR
        diff = {k: v for k, v in ch.items() if row["fields"].get(k) != v}
        if not diff:
            return row
        row["fields"] = merged
        row["version"] = int(row["version"]) + 1
        stamp = now_et()
        row["fields"]["last_update"] = stamp
        row["fields"]["last_writer"] = writer
        for k in diff:
            row["dirty"][k] = merged[k]
        row["dirty"].update({"last_update": stamp, "last_writer": writer, "version": str(row["version"])})
        rows[ident] = row
        _save(P["rows"], rows)
        jr = {"ts": stamp, "id": ident, "version": row["version"], "changes": diff, "writer": writer, "source": source}
        seq = _next_seq(P)
        jr["seq"] = seq
        _append(P["journal"], jr)
        if enqueue:
            enqueue_row(P, ident, row)
    return row


def _next_seq(P):
    cur = _load(P["cursor"], {})
    seq = int(cur.get("seq") or 0) + 1
    cur["seq"] = seq
    _save(P["cursor"], cur)
    return seq


# Dec 4 2026 (Mini Ops review): the Board has no Next action, Evidence, Last update (ET), Version or
# Last writer columns, and none are added. Every op now writes only real row-1 headers:
#   evidence     -> Why (evidence)            (the outbox's own Evidence alias, Nov 28)
#   next_action  -> Blocker / needs Rodney    as "<blocker>. Next: <step>" while Blocked or Handoff pending
#   finished     -> Finished (ET), and Done at (ET) when Status is Done
#   version, last_update, last_writer stay local (rows.json + journal). Without a Version column the
#   writer's version guard cannot run, so ops are plain keyed upserts like every other Board writer.
# Statuses map onto the Board list: Queued -> Todo, Handoff pending -> In Review,
# Accepted by X -> In Progress; Failed, Blocked and Canceled pass through (TASK_RULES: never delete,
# mark Canceled). Dec 4 2026: Failed is no longer folded into Blocked (rules/BOARD_STATUS_MAPPING.md).
BOARD_COLUMNS = ["ID", "Linear ID", "Title", "Description / acceptance criteria", "Product/Area", "Status", "Agent",
                 "Sent to agent", "Done at (ET)", "Turnaround", "Result / PR link", "Blocker / needs Rodney", "Notes",
                 "Priority", "Why (evidence)", "Created (ET)", "Started (ET)", "Finished (ET)", "Recurrence"]
LOCAL_ONLY = ("version", "last_update", "last_writer")
DIRECT = {"goal": "Title", "owner": "Agent", "priority": "Priority", "evidence": "Why (evidence)", "notes": "Notes",
          "result": "Result / PR link", "started": "Started (ET)", "finished": "Finished (ET)", "created": "Created (ET)"}


def board_status(st):
    s = str(st or "").strip()
    low = s.lower()
    if low.startswith("accepted by"):
        return "In Progress"
    return {"queued": "Todo", "handoff pending": "In Review", "failed": "Failed", "cancelled": "Canceled"}.get(low, s)


def board_cells(row):
    """Board header -> value for the dirty fields of one row (only real Board columns)."""
    f, dirty = row["fields"], row["dirty"]
    out = {}
    for k, h in DIRECT.items():
        if k in dirty:
            out[h] = dirty[k]
    st = f.get("status", "")
    if "status" in dirty:
        out["Status"] = board_status(dirty["status"])
        if st == "Done":
            out["Done at (ET)"] = f.get("finished") or f.get("last_update") or now_et()
    if {"blocker", "next_action", "status"} & set(dirty):
        blk = f.get("blocker", "") if f.get("blocker", "") != CLEAR else ""
        nxt = f.get("next_action", "").strip()
        if st in ("Blocked", "Handoff pending") and nxt:
            out["Blocker / needs Rodney"] = (blk.rstrip(". ") + ". Next: " + nxt) if blk else "Next: " + nxt
        elif "blocker" in dirty or (st == "Done" and "status" in dirty):
            out["Blocker / needs Rodney"] = blk or CLEAR
    return {h: (v if v != "" else CLEAR) for h, v in out.items() if h in BOARD_COLUMNS}


def build_op(ident, row):
    cells = board_cells(row)
    headers = [h for h in BOARD_COLUMNS if h in cells]
    return {
        "kind": "sheet_bulk_update_by_key", "spreadsheet_id": BOARD_ID, "tab": TAB, "key_header": "ID",
        "fields": headers, "rows": [[ident] + [cells[h] for h in headers]],
        # MO-29 (Dec 4 2026): no allow_regress. Done is terminal on the Board (a hand-set Done must never
        # step back); Failed and Blocked are unranked, so a Failed -> Queued retry still lands.
        "sync_dirty": {k: v for k, v in row["dirty"].items() if k not in LOCAL_ONLY},
        "key": f"board-sync:{ident}", "source": "sheet_sync.py",
    }


def enqueue_row(P, ident, row, outbox=None):
    """Non-blocking: one local file append under the outbox lock. Same key replaces the older pending
    op for this row, and the new op carries every still-dirty field, so nothing is lost."""
    if outbox is None:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import google_outbox as outbox  # noqa: E402
    return outbox.enqueue(P["q"], build_op(ident, row))


def ack(queue=None):
    """Read outbox results for board-sync ops: clear dirty fields that landed, record conflicts."""
    P = p(queue)
    cur = _load(P["cursor"], {})
    off = int(cur.get("done_offset") or 0)
    acked, conflicts, requeue = 0, 0, []
    try:
        size = P["done"].stat().st_size
    except OSError:
        return {"acked": 0, "conflicts": 0}
    if off > size:
        off = 0
    with Lock(P):
        rows = _load(P["rows"], {})
        with open(P["done"]) as fh:
            fh.seek(off)
            for line in fh:
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if not str(o.get("key", "")).startswith("board-sync:"):
                    continue
                ident = o["key"].split(":", 1)[1]
                row = rows.get(ident)
                if not row:
                    continue
                sent = dict(zip(o.get("fields") or [], (o.get("rows") or [[None]])[0][1:]))
                m = re.search(r"version conflict \S+ have=(\d+)", str(o.get("detail") or ""))
                if m:
                    conflicts += 1
                    requeue.append(ident)
                    row["sheet_version"] = int(m.group(1))
                    row["version"] = max(int(row["version"]), int(m.group(1)) + 1)
                    row["dirty"]["version"] = str(row["version"])
                    _append(P["conflicts"], {"ts": now_et(), "id": ident, "sheet_version": int(m.group(1)),
                                             "pending_fields": sorted(row["dirty"])})
                    continue
                if "sync_dirty" in o:
                    # the op names the canonical fields (and values) it carried
                    for f, v in (o.get("sync_dirty") or {}).items():
                        if f in row["dirty"] and str(row["dirty"][f]) == str(v):
                            del row["dirty"][f]
                    for f in LOCAL_ONLY:
                        row["dirty"].pop(f, None)
                else:  # ops queued before Dec 4 2026
                    inv = {v: k for k, v in HEADERS.items()}
                    for h, v in sent.items():
                        f = inv.get(h)
                        if f in row["dirty"] and str(row["dirty"][f] or CLEAR) == str(v):
                            del row["dirty"][f]
                    if sent.get("Version"):
                        row["sheet_version"] = int(sent["Version"])
                acked += 1
            cur2 = _load(P["cursor"], {})
            cur2["done_offset"] = fh.tell()
            _save(P["cursor"], cur2)
        _save(P["rows"], rows)
        for ident in requeue:  # conflicted rows re-queue on the Sheet's new base version
            if rows[ident]["dirty"]:
                enqueue_row(P, ident, rows[ident])
    return {"acked": acked, "conflicts": conflicts}


def _tail(path, n):
    try:
        return Path(path).read_text().splitlines()[-n:]
    except OSError:
        return []


def _result_link(folder):
    try:
        text = (Path(folder) / "RESULT.md").read_text(errors="replace")[:20000]
    except OSError:
        return ""
    for pat in (r"https://github\.com/\S+/pull/\d+", r"https://docs\.google\.com/\S+", r"https://\S+"):
        m = re.search(pat, text)
        if m:
            return m.group(0).rstrip(").,;]")
    return ""


def _folder_for(ident, queue):
    home = Path(queue).parent if Path(queue).name == "agent-queue" else Path.home()
    for d in sorted(home.glob(f"{ident}-*")):
        if d.is_dir():
            return d
    return None


def map_event(line, queue=None):
    """events.log line -> (row id, changes, writer) or None."""
    parts = line.rstrip("\n").split("\t")
    if len(parts) < 4:
        return None
    _ts, task, ev, detail = parts[0], parts[1], parts[2], parts[3]
    m = EV_TID.match(task)
    if not m:
        return None
    ident = m.group(1)
    if ev == "dispatch-launched":
        return ident, {"status": "In Progress", "next_action": "Mini verifies RESULT.md on finish"}, "dispatcher"
    if ev == "dispatch-verified":
        st = (re.search(r"status=(\w+)", detail) or [None, ""])[1]
        verdict = (re.search(r"verdict=(\w+)", detail) or [None, ""])[1]
        if st == "SUCCESS" and verdict in ("PASS", "EMPTY"):
            link = _result_link(_folder_for(ident, queue or QUEUE) or "")
            if link:
                return ident, {"status": "Done", "evidence": link, "next_action": "none"}, "verify_gate"
            return ident, {"next_action": "Verified; add an https evidence link to close"}, "verify_gate"
        if st == "BLOCKED" or verdict == "BLOCKED":
            return ident, {"status": "Blocked", "next_action": "Unblock per RESULT.md, then requeue"}, "verify_gate"
        if st in ("FAILED", "MISSING") or verdict == "FAIL":
            return ident, {"status": "Failed", "next_action": "Retry on a different approach or lane"}, "verify_gate"
        return None
    if ev in ("dispatch-parked", "capacity-parked"):
        return ident, {"status": "Blocked", "next_action": ("Fix and requeue: " + detail.split(": ", 1)[-1])[:140]}, "dispatcher"
    if ev in ("dispatch-claude-rerouted-codex", "capacity-rerouted"):
        return ident, {"owner": "Codex (Mini)", "notes": "Rerouted to Codex: " + detail.split(": ", 1)[-1][:100]}, "dispatcher"
    if ev == "dispatch-gemini-rerouted":
        return ident, {"owner": "Codex (Mini)", "notes": "Rerouted from Gemini: " + detail.split(": ", 1)[-1][:100]}, "dispatcher"
    if "cancel" in ev or "superseded" in ev:
        return ident, {"status": "Canceled", "next_action": "none"}, "dispatcher"
    return None


def tick(queue=None, tracked_only=True, max_lines=20000):
    """Tail events.log from the saved offset; update rows the Board tracks (rows.json), or all T- rows
    when tracked_only is False. Cheap: reads only new bytes."""
    P = p(queue)
    cur = _load(P["cursor"], {})
    off = int(cur.get("events_offset") if cur.get("events_offset") is not None else -1)
    try:
        size = P["events"].stat().st_size
    except OSError:
        return {"events": 0}
    if off < 0 or off > size:  # first run starts at the end: no replay of history
        off = size
    known = set(_load(P["rows"], {}))
    n = applied = 0
    with open(P["events"], errors="replace") as fh:
        fh.seek(off)
        for line in fh:
            n += 1
            if n > max_lines:
                break
            r = map_event(line, P["q"])
            if not r:
                continue
            ident, changes, writer = r
            if tracked_only and ident not in known:
                continue
            try:
                update(ident, changes, writer, queue=P["q"], source="events.log")
                applied += 1
            except (ValueError, Conflict) as e:
                _append(P["conflicts"], {"ts": now_et(), "id": ident, "rejected": str(e)[:160], "event": line[:160]})
        off = fh.tell()
    cur = _load(P["cursor"], {}); cur["events_offset"] = off; _save(P["cursor"], cur)
    a = ack(P["q"])
    r = replay(P["q"])
    return {"events": n, "applied": applied, **a, **r}


def replay(queue=None, outbox=None):
    """Journal replay: every row with unconfirmed (dirty) fields must have a live outbox op. A long Sheets
    outage can exhaust an op's attempts (the outbox then parks it); re-enqueue resets it with every
    still-dirty field, in journal order of the rows' last change. No loss, and one op per row (no dupes)."""
    P = p(queue)
    if outbox is None:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import google_outbox as outbox  # noqa: E402
    live = {o.get("key"): o for o in outbox.pending(P["q"])}
    rows = _load(P["rows"], {})
    order = {}
    for line in _tail(P["journal"], 10**7):
        try:
            j = json.loads(line); order[j["id"]] = j["seq"]
        except (ValueError, KeyError):
            pass
    requeued = 0
    for ident in sorted((i for i, r in rows.items() if r.get("dirty")), key=lambda i: order.get(i, 0)):
        op = live.get(f"board-sync:{ident}")
        if op and int(op.get("attempts") or 0) < getattr(outbox, "MAX_ATTEMPTS", 3) and not op.get("quarantined_at"):
            continue
        enqueue_row(P, ident, rows[ident], outbox=outbox)
        requeued += 1
    return {"replayed": requeued}


BOARD_STATUS_LIST = ("Backlog", "Todo", "In Progress", "In Review", "Done", "Blocked", "Failed", "Deferred", "Canceled")


def dryrun(queue, headers_file, ids_file=None, extra_rows=None):
    """Build every op sheet_sync would enqueue (rows with pending fields, plus extra_rows for tests) and
    check them against the live Board header row and IDs. Never enqueues, never writes."""
    import csv as _csv
    text = Path(headers_file).read_text(encoding="utf-8", errors="replace")
    lines = [l for l in text.splitlines() if l.strip()]
    live = next(_csv.reader([lines[0]])) if len(lines) == 1 else lines
    live = [h.strip() for h in live]
    ids = None
    if ids_file:
        ids = {l.strip() for l in Path(ids_file).read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()}
    rows = dict(_load(p(queue)["rows"], {}))
    rows.update(extra_rows or {})
    bad, ops, ups, apps, bad_st = set(), 0, 0, 0, set()
    for ident, row in rows.items():
        if not row.get("dirty"):
            continue
        op = build_op(ident, row)
        ops += 1
        bad |= {h for h in op["fields"] if h not in live}
        if "Status" in op["fields"]:
            v = op["rows"][0][1 + op["fields"].index("Status")]
            if v not in BOARD_STATUS_LIST:
                bad_st.add(v)
        if ids is not None:
            if ident in ids:
                ups += 1
            else:
                apps += 1
    missing = [h for h in BOARD_COLUMNS if h not in live]
    return {"rows_checked": len(rows), "ops": ops, "bad_headers": sorted(bad), "columns_missing_on_sheet": missing,
            "updates": ups if ids is not None else None, "appends": apps if ids is not None else None,
            "bad_status": sorted(bad_st), "live_headers": len(live),
            "pass": not bad and not missing and not bad_st}


def get(ident, queue=None):
    return _load(p(queue)["rows"], {}).get(ident)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="board")
    ap.add_argument("--queue", default=None)
    ap.add_argument("--as", dest="writer", default=os.environ.get("BOARD_WRITER") or os.environ.get("USER") or "mini")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("get"); g.add_argument("id"); g.add_argument("--json", action="store_true")
    u = sub.add_parser("update"); u.add_argument("id"); u.add_argument("pairs", nargs="+"); u.add_argument("--expect-version", type=int)
    n = sub.add_parser("new"); n.add_argument("--id"); n.add_argument("--goal", required=True); n.add_argument("--owner", required=True)
    n.add_argument("--priority", default=""); n.add_argument("--next", default=""); n.add_argument("--status", default="Queued")
    h = sub.add_parser("handoff"); h.add_argument("id"); h.add_argument("--to", required=True); h.add_argument("--next", default="")
    c = sub.add_parser("accept"); c.add_argument("id"); c.add_argument("--by", required=True)
    sub.add_parser("tick"); sub.add_parser("status")
    d = sub.add_parser("dryrun", help="build the op for every row with pending fields and check it against the live Board; writes nothing")
    d.add_argument("--headers-file", required=True, help="live Tasks row 1, one header per line or a CSV line")
    d.add_argument("--ids-file", help="live Tasks ID column, one per line (optional: reports appends vs updates)")
    d.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    q = a.queue
    try:
        if a.cmd == "get":
            r = get(a.id, q)
            if not r:
                print(f"{a.id}: not tracked on the Mini"); return 1
            print(json.dumps(r, indent=1, sort_keys=True) if a.json else
                  "\n".join(f"{HEADERS[k]}: {v}" for k, v in sorted(r["fields"].items())) + f"\nVersion: {r['version']}  pending: {sorted(r['dirty']) or 'none'}")
        elif a.cmd == "update":
            ch = {}
            for pair in a.pairs:
                if "=" not in pair:
                    raise ValueError(f"expected field=value, got {pair!r}")
                k, v = pair.split("=", 1); ch[k] = v
            r = update(a.id, ch, a.writer, q, a.expect_version)
            print(f"{a.id} v{r['version']} queued: {', '.join(sorted(r['dirty']))}")
        elif a.cmd == "new":
            ident = a.id
            if not ident:
                sys.path.insert(0, str(Path(__file__).resolve().parent))
                import board_id
                ident = board_id.allocate(a.writer, 1, q)[0]
            r = update(ident, {"goal": a.goal, "owner": a.owner, "priority": a.priority, "next_action": a.next or "Owner starts",
                               "status": a.status, "created": now_et()}, a.writer, q)
            print(f"{ident} v{r['version']} created")
        elif a.cmd == "handoff":
            r = update(a.id, {"status": "Handoff pending", "next_action": a.next or f"{a.to} to accept"}, a.writer, q)
            print(f"{a.id} v{r['version']} Handoff pending to {a.to} (owner unchanged until accept)")
        elif a.cmd == "accept":
            r = update(a.id, {"owner": a.by, "status": f"Accepted by {a.by}"}, a.by, q)
            print(f"{a.id} v{r['version']} Accepted by {a.by}")
        elif a.cmd == "dryrun":
            out = dryrun(q, a.headers_file, a.ids_file)
            print(json.dumps(out, indent=1) if a.json else
                  f"dry run: {out['rows_checked']} rows, {out['ops']} ops, header problems: {out['bad_headers'] or 'none'}, "
                  f"unknown live headers in BOARD_COLUMNS: {out['columns_missing_on_sheet'] or 'none'}, "
                  f"updates {out['updates']} appends {out['appends']}, status values off the Board list: {out['bad_status'] or 'none'}; "
                  f"{'PASS' if out['pass'] else 'FAIL'} (nothing written)")
            return 0 if out["pass"] else 1
        elif a.cmd == "tick":
            print(json.dumps(tick(q)))
        elif a.cmd == "status":
            P = p(q); rows = _load(P["rows"], {})
            print(json.dumps({"rows": len(rows), "dirty_rows": sum(1 for r in rows.values() if r["dirty"]),
                              "journal": len(_tail(P["journal"], 10**7)), "conflicts": len(_tail(P["conflicts"], 10**7)),
                              "hold": (P["q"] / "state" / "BOARD_WRITES_HOLD").exists()}))
    except Conflict as e:
        print(f"conflict: {e}", file=sys.stderr); return 3
    except ValueError as e:
        print(f"refused: {e}", file=sys.stderr); return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
