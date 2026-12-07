#!/usr/bin/env python3
"""Board outbox catch-up under BOARD_WRITES_HOLD (MO, Dec 1 2026).

The outbox held ~1000 Board writes: keyed singles that drained at 8 per flush (each one a full
Tasks CSV export) and old coalesced 20-row bulks that the hold blocks because some are
column-misaligned. This tool rebuilds the backlog as *keyed-batch* ops:

  * every Board Tasks keyed single and every row of a held bulk that passes the alignment check
    becomes per-cell candidates (ID, field) -> value; newest wins (central TSV refreshes a value
    when its recorded time is not older than the queued op);
  * cells already equal to the live Tasks tab (writer norm) are superseded and dropped;
  * Status writes that would regress the live Status are dropped (the writer drops them too);
  * fields that are not live headers are dropped (the writer fails a whole op on a missing header);
  * survivors are packed into sheet_bulk_update_by_key ops keyed 'keyed-batch:...' with
    keyed_batch=True, rows built by construction (one row per ID, values aligned to fields, blank
    padding is skipped by the writer and never clears a cell).

Misaligned bulks and all range writes (sheet_values) stay held untouched. Superseded and replaced
ops are copied to an audit JSONL before the outbox is rewritten; nothing is deleted.

  python3 tools/board_outbox_catchup.py --live state/.../tasks.csv            # dry run
  python3 tools/board_outbox_catchup.py --live state/.../tasks.csv --apply    # rewrite outbox
"""
import argparse, csv, datetime as dt, hashlib, json, re, sys
from collections import Counter, defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import google_outbox as g

ET = ZoneInfo("America/Detroit")
KEYED_BATCH_PREFIX = "keyed-batch:"
DATE_FIELDS = {"Done at (ET)", "Sent to agent", "Created (ET)", "Started (ET)", "Finished (ET)"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")
ID_RE = re.compile(r"^T-\d+$")
csv.field_size_limit(10**9)


def norm(v):
    """Python port of sheets_code_writer.mjs norm()."""
    s = re.sub(r"\s+", " ", str(v if v is not None else "")).strip()
    m = re.match(r"^(\d{4}-\d{2}-\d{2})[T ]0?(\d{1,2}):(\d{2})(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?(?: ?ET)?$", s)
    if m:
        s = f"{m.group(1)} {int(m.group(2))}:{m.group(3)}"
    return s.upper() if re.match(r"^(true|false)$", s, re.I) else s


_RANK = {"backlog": 0, "todo": 1, "ready": 1, "staged": 1, "queued": 1, "in progress": 2, "in review": 3, "done": 4}


def _rank(v):
    s = norm(v).lower()
    if not s:
        return -1
    # Dec 4 2026: mirrors sheets_code_writer.mjs statusRank (rules/BOARD_STATUS_MAPPING.md)
    if re.match(r"(canceled|cancelled|superseded|skipped|won.?t do)", s):
        return "canceled"
    if re.match(r"(failed|verify failed|check failed|needs attention)", s):
        return "failed"
    if re.match(r"(deferred|parked|snoozed|later)", s):
        return "deferred"
    if re.match(r"(blocked|waiting|needs rodney|pending rodney|on hold|hold\b)", s):
        return "blocked"
    if s in _RANK:
        return _RANK[s]
    for k in ("done", "in review", "in progress", "ready", "todo", "backlog"):
        if s.startswith(k):
            return _RANK[k]
    return None


def status_regresses(cur, want):
    a, b = _rank(cur), _rank(want)
    if a in (-1, None) or b in (-1, None):
        return False
    if a in (4, "canceled"):
        return a != b  # Done and Canceled are terminal
    if a == "failed" and b == "blocked":
        return True  # Failed is never rewritten to Blocked
    if a in ("blocked", "failed", "deferred") or b in ("blocked", "failed", "deferred", "canceled"):
        return False
    return b < a


def canon_field(f):
    f = str(f or "").strip()
    return "Why (evidence)" if f == "Evidence" else g.alias_tasks_field(f)


def load_live(path):
    rows = list(csv.reader(open(path, encoding="utf-8", newline="")))
    headers = [norm(h) for h in rows[0]]
    live = {}
    for r in rows[1:]:
        if r and r[0].strip():
            live[norm(r[0])] = {headers[i]: (r[i] if i < len(r) else "") for i in range(len(headers))}
    return headers, live, len(rows) - 1


def row_aligned(row, fields):
    """Reject rows whose values are shifted against the field list (seen Nov 30: ID landed in Title)."""
    if not row or len(row) != len(fields) + 1 or not ID_RE.match(str(row[0]).strip()):
        return False
    rid = str(row[0]).strip()
    for f, v in zip(fields, row[1:]):
        v = str(v if v is not None else "").strip()
        if not v:
            continue
        f = canon_field(f)
        if f in DATE_FIELDS and not DATE_RE.match(v):
            return False
        if f == "Status" and (DATE_RE.match(v) or ID_RE.match(v) or len(v) > 40):
            return False
        if f in {"Title", "Agent"} and (v == rid or DATE_RE.match(v)):
            return False
        if f == "Agent" and (len(v) > 60 or ID_RE.match(v)):
            return False
    return True


def op_aligned(op):
    fields = list(op.get("fields") or [])
    return bool(fields) and all(row_aligned(r, fields) for r in op.get("rows") or [])


def is_board_tasks(op):
    return op.get("spreadsheet_id") == g.BOARD_ID and (op.get("tab") or "Tasks") == "Tasks"


DEFERRED_PREFIX = "keyed-batch-deferred:"


def is_keyed_batch(op):
    return g.is_keyed_batch_op(op) or str(op.get("key") or "").startswith(DEFERRED_PREFIX)


def tsv_latest(path):
    out = {}
    try:
        fh = open(path, encoding="utf-8", errors="replace", newline="")
    except OSError:
        return out
    with fh:
        for row in csv.DictReader((l.replace("\0", "") for l in fh), delimiter="\t"):
            if (row.get("sheet") or "").strip().lower() != "board":
                continue
            tid = (row.get("row_or_key") or row.get("task_id") or "").strip()
            f = canon_field(row.get("field"))
            rec = (row.get("recorded_at_et") or "").strip()
            if not tid or not f:
                continue
            try:
                ts = dt.datetime.strptime(rec[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET).timestamp()
            except ValueError:
                continue
            prev = out.get((tid, f))
            if not prev or ts >= prev[1]:
                out[(tid, f)] = (row.get("value") or "", ts)
    return out


def plan(ops, headers, live, tsv=None, batch_rows=None, defer_ids=None, live_before=None,
         include_keyed=False, row_level=False, no_overwrite=False):
    """defer_ids: IDs another writer (board_steps restore append) will still upsert; their cells are
    packed into keyed-batch-deferred ops that stay held under the hold (no stale/new race)."""
    tsv = tsv or {}
    batch_rows = batch_rows or g.KEYED_BATCH_ROWS
    defer_ids = set(defer_ids or ())
    # live_before: an earlier snapshot. A cell another writer changed between the two snapshots is
    # left alone (their newer write wins; Dec 1 21:15 ET the Chief of Staff GSYNC fix wrote via API).
    hset = set(headers)
    # MO-29 (Dec 4 2026): include_keyed re-plans existing keyed-batch ops too (66 were stuck because one
    # bad-ID row failed the whole batch); row_level consumes the aligned rows of a bulk and returns the
    # bad rows (non-allocator ID or shifted values) in parked_rows instead of holding the whole op.
    keep, consumed, held_bulk = [], [], []
    parked_rows = []
    cand = {}  # (id, field) -> (value, ts)
    stats = Counter()
    for op in ops:
        quarantined = int(op.get("attempts") or 0) >= g.MAX_ATTEMPTS
        orig_op = None
        old_keyed = include_keyed and str(op.get("key") or "").startswith(KEYED_BATCH_PREFIX)
        if not is_board_tasks(op) or quarantined or (is_keyed_batch(op) and not old_keyed) or (
                str(op.get("key") or "").startswith(DEFERRED_PREFIX)):
            keep.append(op)
            continue
        ts = float(op.get("queued_at") or 0)
        if op.get("kind") == "sheet_update_by_key" and op.get("row_key") and op.get("field") \
                and str(op.get("value") or "").strip() and op.get("key_header", "ID") == "ID":
            pairs = [(str(op["row_key"]).strip(), canon_field(op["field"]), op["value"])]
            stats["singles_in"] += 1
        elif op.get("kind") == "sheet_bulk_update_by_key" and op.get("key_header", "ID") == "ID":
            if row_level and op.get("fields"):
                orig_op = op
                good = [r for r in op.get("rows") or [] if row_aligned(r, list(op.get("fields") or []))]
                bad = [r for r in op.get("rows") or [] if not row_aligned(r, list(op.get("fields") or []))]
                for r in bad:
                    parked_rows.append({"op_id": op.get("id"), "op_key": op.get("key"), "fields": op.get("fields"), "row": r})
                stats["rows_parked_bad"] += len(bad)
                op = dict(op, rows=good)
            if not op_aligned(op) and not (row_level and not op.get("rows")):
                held_bulk.append(op)
                keep.append(op)
                stats["bulk_misaligned_held"] += 1
                stats["bulk_misaligned_rows"] += len(op.get("rows") or [])
                continue
            fields = [canon_field(f) for f in op.get("fields") or []]
            pairs = [(str(r[0]).strip(), f, v) for r in op.get("rows") or [] for f, v in zip(fields, r[1:])
                     if str(v if v is not None else "").strip()]
            stats["bulk_aligned_in"] += 1
            stats["bulk_aligned_rows"] += len(op.get("rows") or [])
        else:
            keep.append(op)
            continue
        consumed.append(orig_op if orig_op is not None else op)  # audit keeps the full original op
        for tid, f, v in pairs:
            stats["cells_in"] += 1
            prev = cand.get((tid, f))
            if not prev or ts >= prev[1]:
                cand[(tid, f)] = (v, ts)
    rows = defaultdict(dict)
    for (tid, f), (v, ts) in cand.items():
        t = tsv.get((tid, f))
        if t and t[1] >= ts and str(t[0]).strip():
            if norm(t[0]) != norm(v):
                stats["cells_refreshed_from_tsv"] += 1
            v = t[0]
        if f not in hset:
            stats["cells_dropped_unknown_header"] += 1
            continue
        cur = (live.get(norm(tid)) or {}).get(f, "")
        if live_before is not None and norm((live_before.get(norm(tid)) or {}).get(f, "")) != norm(cur):
            stats["cells_skipped_changed_by_other_writer"] += 1
            continue
        if norm(cur) == norm(v):
            stats["cells_superseded_equal_live"] += 1
            continue
        if no_overwrite and norm(cur):
            stats["cells_skipped_live_nonblank"] += 1  # MO-29: queued values are days old; never replace a live value
            continue
        if f == "Status":
            v = g.canon_board_status(v)
            if status_regresses(cur, v):
                stats["cells_dropped_status_regress"] += 1
                continue
            if norm(cur) == norm(v):
                stats["cells_superseded_equal_live"] += 1
                continue
        rows[tid][f] = v
    new_ops = []
    ids = sorted(rows, key=lambda t: (t not in live, t))
    go_ids = [t for t in ids if t not in defer_ids]
    held_ids = [t for t in ids if t in defer_ids]
    now = g.now_ts()
    chunks = [(go_ids[n:n + batch_rows], True) for n in range(0, len(go_ids), batch_rows)]
    chunks += [(held_ids[n:n + batch_rows], False) for n in range(0, len(held_ids), batch_rows)]
    for n, (chunk, flush_ok) in enumerate(chunks):
        fields = []
        for tid in chunk:
            for f in rows[tid]:
                if f not in fields:
                    fields.append(f)
        brow = [[tid] + [rows[tid].get(f, "") for f in fields] for tid in chunk]
        sig = hashlib.sha1(json.dumps(brow, sort_keys=True).encode()).hexdigest()[:10]
        new_ops.append({"kind": "sheet_bulk_update_by_key", "spreadsheet_id": g.BOARD_ID, "tab": "Tasks",
                        "key_header": "ID", "fields": fields, "rows": brow, "keyed_batch": flush_ok,
                        "key": f"{KEYED_BATCH_PREFIX if flush_ok else DEFERRED_PREFIX}{sig}", "id": sig,
                        "source": "board_outbox_catchup.py", "queued_at": now + n / 1000.0, "attempts": 0})
    stats["ids_out"] = len(ids)
    stats["ids_out_new_rows"] = sum(1 for t in ids if t not in live)
    stats["cells_out"] = sum(len(v) for v in rows.values())
    stats["ops_out"] = len(new_ops)
    stats["ops_out_flushable"] = sum(1 for o in new_ops if o["keyed_batch"])
    stats["ops_out_deferred_held"] = sum(1 for o in new_ops if not o["keyed_batch"])
    stats["ids_deferred_runner"] = len(held_ids)
    stats["cells_deferred_runner"] = sum(len(rows[t]) for t in held_ids)
    stats["ops_consumed"] = len(consumed)
    if row_level or include_keyed:
        return keep + new_ops, consumed, new_ops, stats, parked_rows
    return keep + new_ops, consumed, new_ops, stats


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(g.QUEUE_DEFAULT))
    ap.add_argument("--live", required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--audit", default="")
    ap.add_argument("--live-before", default="", help="earlier snapshot; skip cells changed since")
    ap.add_argument("--defer-ids", default="", help="file with one Task ID per line to keep held")
    ap.add_argument("--include-keyed-batches", action="store_true", help="MO-29: re-plan existing keyed-batch ops too")
    ap.add_argument("--no-overwrite", action="store_true", help="MO-29: only create rows and fill blank cells")
    ap.add_argument("--row-level", action="store_true", help="MO-29: park bad rows, keep the good rows of a bulk")
    ap.add_argument("--park-dir", default="", help="where --apply parks bad rows (default parked/board-outbox-YYYYMMDD)")
    a = ap.parse_args(argv)
    q = Path(a.queue)
    if not g.board_writes_held(q):
        print(json.dumps({"refused": "BOARD_WRITES_HOLD is off; this tool only runs under the hold"}))
        return 2
    headers, live, nrows = load_live(a.live)
    tsv = tsv_latest(q / "pending-board-update.tsv")
    with g._Lock(q):
        ops = g._read_jsonl(q / g.OUTBOX_REL)
        defer = set()
        if a.defer_ids:
            defer = {l.strip() for l in Path(a.defer_ids).read_text().splitlines() if l.strip()}
        before = load_live(a.live_before)[1] if a.live_before else None
        parked_rows = []
        if a.include_keyed_batches or a.row_level:
            out, consumed, new_ops, stats, parked_rows = plan(ops, headers, live, tsv, defer_ids=defer, live_before=before,
                                                              include_keyed=a.include_keyed_batches, row_level=a.row_level,
                                                              no_overwrite=a.no_overwrite)
        else:
            out, consumed, new_ops, stats = plan(ops, headers, live, tsv, defer_ids=defer, live_before=before)
        result = {"pending_before": len(ops), "pending_after": len(out), "live_rows": nrows,
                  "live_ids": len(live), "stats": dict(stats), "applied": False}
        if a.apply:
            stamp = dt.datetime.now(ET).strftime("%Y%m%d-%H%M%S")
            audit = Path(a.audit or q / "state" / f"gsync-catchup-20261201/consumed-{stamp}.jsonl")
            audit.parent.mkdir(parents=True, exist_ok=True)
            with audit.open("a", encoding="utf-8") as fh:
                for op in consumed:
                    fh.write(json.dumps(op, default=str) + "\n")
            (q / g.OUTBOX_REL).with_name(f"google-outbox.jsonl.bak-20261201-catchup-{stamp}").write_text(
                (q / g.OUTBOX_REL).read_text())
            if parked_rows:
                pdir = Path(a.park_dir or Path.home() / "agent-queue" / "parked" / f"board-outbox-{stamp[:8]}")
                pdir.mkdir(parents=True, exist_ok=True)
                with (pdir / f"bad-rows-{stamp}.jsonl").open("a", encoding="utf-8") as fh:
                    for r in parked_rows:
                        fh.write(json.dumps(r, default=str) + "\n")
                result["parked_rows_file"] = str(pdir / f"bad-rows-{stamp}.jsonl")
            g._write_jsonl(q / g.OUTBOX_REL, out)
            result.update(applied=True, audit=str(audit))
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
