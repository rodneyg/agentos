#!/usr/bin/env python3
"""Flush pending-board-rows-*.tsv files onto the Agent Task Board (t1236u).

Rows sat in next-queue/ from Nov 20 because drain_board_pending only updates
existing IDs and never appends new ones. This module:
  1. Reads unapplied pending-board-rows-*.tsv files (skips .applied).
  2. Dedupes by task ID (latest file mtime, then last row in the file, wins).
  3. Drops IDs already on the board (from a provided set, a cache, or a read).
  4. Enqueues an append through google_outbox, or returns the rows for a dry run.
  5. Marks the source files .applied after a successful enqueue.
  6. Optional read-back compares IDs that should now be on the board.

Never sends email, never touches Chrome, never writes outside the Board sheet.
Usage: python3 tools/board_row_flush.py [--queue Q] [--dry-run] [--existing-ids FILE]
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

BOARD_ID = "1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90"
TAB = "Tasks"
HEADER = [
    "ID", "Linear ID", "Title", "Description / acceptance criteria",
    "Product/Area", "Status", "Agent", "Sent to agent", "Done at", "Turnaround",
]
ID_CACHE = "state/board-ids-cache.json"


def pending_files(queue: Path) -> list[Path]:
    nxt = Path(queue) / "next-queue"
    if not nxt.is_dir():
        return []
    out = []
    for p in sorted(nxt.glob("pending-board-rows-*.tsv"), key=lambda x: x.stat().st_mtime):
        if p.name.endswith(".applied") or p.name.endswith(".tsv.applied"):
            continue
        # skip already-applied siblings: foo.tsv.applied
        if (p.parent / (p.name + ".applied")).exists():
            continue
        out.append(p)
    return out


def _row_id(row: list[str]) -> str:
    return (row[0] if row else "").strip()


def collect_rows(files: list[Path]) -> dict[str, list[str]]:
    """Latest row per ID. Later files override earlier ones; later rows in a file override earlier."""
    latest: dict[str, list[str]] = {}
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = text.splitlines()
        if not lines:
            continue
        reader = csv.reader(lines, delimiter="\t")
        rows = list(reader)
        if not rows:
            continue
        start = 1 if rows[0] and rows[0][0].strip() in {"ID", "id", "task_id"} else 0
        for row in rows[start:]:
            tid = _row_id(row)
            if not tid or not (tid.startswith("T-") or tid.startswith("SAF-") or tid.startswith("OS-")):
                continue
            # pad / trim to HEADER width
            padded = (row + [""] * len(HEADER))[: len(HEADER)]
            latest[tid] = padded
    return latest


def load_existing_ids(queue: Path, extra_file: Path | None = None) -> set[str]:
    ids: set[str] = set()
    cache = Path(queue) / ID_CACHE
    try:
        data = json.loads(cache.read_text())
        ids.update(data.get("ids") or [])
    except (OSError, ValueError):
        pass
    if extra_file and extra_file.is_file():
        for line in extra_file.read_text(encoding="utf-8", errors="replace").splitlines():
            tok = line.strip().split("\t")[0]
            if tok:
                ids.add(tok)
    return ids


def save_existing_ids(queue: Path, ids: set[str]) -> None:
    path = Path(queue) / ID_CACHE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ids": sorted(ids), "updated": time.time()}, indent=1) + "\n")


def new_rows(all_rows: dict[str, list[str]], existing: set[str]) -> list[list[str]]:
    return [row for tid, row in all_rows.items() if tid not in existing]


def source_enqueued_at(path: Path) -> float:
    """Return the enqueue time encoded in a pending filename, falling back to mtime."""
    match = re.search(r"pending-board-rows-(\d{8})-(\d{4,6})", path.name)
    if match:
        clock = match.group(2)
        fmt = "%Y%m%d%H%M%S" if len(clock) == 6 else "%Y%m%d%H%M"
        try:
            return datetime.strptime(match.group(1) + clock, fmt).replace(
                tzinfo=ZoneInfo("America/Detroit")
            ).timestamp()
        except ValueError:
            pass
    return path.stat().st_mtime


def mark_applied(files: list[Path]) -> list[str]:
    marked = []
    for path in files:
        dest = path.with_name(path.name + ".applied")
        try:
            path.rename(dest)
            marked.append(dest.name)
        except OSError:
            try:
                dest.write_text(path.read_text(encoding="utf-8", errors="replace"))
                path.unlink()
                marked.append(dest.name)
            except OSError:
                pass
    return marked


def col_letter(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def enqueue_append(queue: Path, rows: list[list[str]], dry_run: bool = False,
                   queued_at: float | None = None) -> dict:
    if not rows:
        return {"queued": 0, "dry_run": dry_run}
    pending = Path(queue) / "state" / "board-row-flush-pending.json"
    pending.parent.mkdir(parents=True, exist_ok=True)
    first_enqueued_at = float(queued_at if queued_at is not None else time.time())
    payload = {"ids": [r[0] for r in rows], "rows": rows, "ts": first_enqueued_at}
    if dry_run:
        return {"queued": len(rows), "dry_run": True, "ids": payload["ids"]}
    pending.write_text(json.dumps(payload, indent=1) + "\n")
    # Nov 27 2026 Tasks-tab wipe: never write the Board by position. The old path pasted a sheet_values block at
    # A<last_row+1> (clear-then-paste) from a cached last_row, which was empty for days (rows never appended) and
    # would overwrite live rows whenever the cache was stale. Appends are now one keyed upsert by ID: the writer
    # reads row 1 by header NAME, updates a row whose ID already exists and appends missing IDs after the last
    # non-empty ID cell. Empty cells are skipped, so an existing row is never blanked.
    result = {"queued": len(rows), "dry_run": False, "ids": payload["ids"], "pending": str(pending)}
    fields = ["Done at (ET)" if h == "Done at" else h for h in HEADER[1:]]
    try:
        import google_outbox as go
        go.enqueue(queue, {
            "kind": "sheet_bulk_update_by_key",
            "spreadsheet_id": BOARD_ID,
            "tab": TAB,
            "key_header": "ID",
            "fields": fields,
            "rows": [[r[0]] + [("" if v is None else str(v)) for v in r[1:len(HEADER)]] + [""] * max(0, len(HEADER) - len(r)) for r in rows],
            # A timestamp in this key made every retry look like fresh work.
            # A stable ID-set key lets google_outbox retain the first queued_at.
            "key": "board-row-flush:" + hashlib.sha1(
                "\n".join(sorted(str(r[0]).strip() for r in rows)).encode()
            ).hexdigest()[:16],
            "source": "board_row_flush.py",
            "first_enqueued_at": first_enqueued_at,
            # MO-29 (Dec 4 2026): fill-blank guard. google_outbox.coalesce_pending explodes this into keyed singles
            # packed as guarded keyed batches, so an existing row's Title, Agent, Sent to agent or Done is never
            # overwritten; only empty cells fill and new IDs append.
            "guard": "fill-blank",
        }, now=first_enqueued_at)
        result["keyed"] = True
    except Exception as exc:  # noqa: BLE001
        result["enqueue_error"] = f"{type(exc).__name__}: {exc}"[:200]
    return result


def flush(queue: Path, existing: set[str] | None = None, dry_run: bool = False) -> dict:
    queue = Path(queue)
    files = pending_files(queue)
    collected = collect_rows(files)
    exist = set(existing) if existing is not None else load_existing_ids(queue)
    rows = new_rows(collected, exist)
    result = {
        "files": [p.name for p in files],
        "file_count": len(files),
        "collected": len(collected),
        "already_on_board": len(collected) - len(rows),
        "to_append": len(rows),
        "ids": [r[0] for r in rows],
    }
    if not rows:
        # Every collected ID is already on the board. Safe to retire the files.
        if files and not dry_run and collected:
            result["marked_applied"] = mark_applied(files)
        return result
    enqueued_at = min((source_enqueued_at(p) for p in files), default=time.time())
    enq = enqueue_append(queue, rows, dry_run=dry_run, queued_at=enqueued_at)
    result["enqueue"] = enq
    # Only retire files after a write is queued at a known last_row (or a test hook).
    # Never mark applied for unsent rows: a first run with an empty cache must not
    # drop the Nov 20-24 backlog.
    if not dry_run and (enq.get("keyed") or enq.get("range") or enq.get("landed")):
        result["marked_applied"] = mark_applied(files)
        exist.update(r[0] for r in rows)
        cache = {"ids": sorted(exist), "last_row": int(enq.get("last_row_after") or 0) or None, "updated": time.time()}
        path = Path(queue) / ID_CACHE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({k: v for k, v in cache.items() if v is not None}, indent=1) + "\n")
    return result


# ---- Advisor Loop S1 (Dec 5 2026): stale-revision guard for queued status updates -------------------------------
# A queued update carries the delegation_log revision it was built from. Before it is written, the flusher checks
# that revision is still the latest Mini revision for that D-id. An older one is recorded as superseded and never
# written, so catch-up cannot reverse a newer outcome. A repeat of an already delivered revision is a duplicate.
SUPERSEDED_LOG = "state/board-superseded.tsv"
UPDATE_LEDGER = "state/board-update-ledger.json"
SUPERSEDED_COLS = ["recorded_at", "did", "update_rev", "latest_rev", "verdict", "note"]


def latest_mini_rev(queue: Path, did: str) -> int:
    """Highest rev for a D-id in state/delegation_log.tsv (0 when the id is absent)."""
    p = Path(queue) / "state" / "delegation_log.tsv"
    best = 0
    try:
        with open(p, newline="", errors="replace") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                if (r.get("id") or "").strip() != did:
                    continue
                try:
                    best = max(best, int(r.get("rev") or 1))
                except ValueError:
                    best = max(best, 1)
    except OSError:
        pass
    return best


def _log_verdict(queue: Path, did: str, rev: int, latest: int, verdict: str, note: str) -> None:
    p = Path(queue) / SUPERSEDED_LOG
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.exists()
    with open(p, "a") as fh:
        if new:
            fh.write("\t".join(SUPERSEDED_COLS) + "\n")
        fh.write("\t".join([time.strftime("%Y-%m-%d %H:%M:%S"), did, str(rev), str(latest), verdict, note.replace("\t", " ")]) + "\n")


def deliver_update(queue: Path, update: dict, write=None) -> dict:
    """Deliver one queued status update {did, rev, row_id, fields}. write(row_id, fields) does the keyed write
    (default: one keyed upsert through google_outbox). Returns {"verdict": delivered|duplicate|superseded}.
    An update with no revision is never trusted over a known newer one: it counts as rev 0."""
    queue = Path(queue)
    did = str(update.get("did", "")).strip()
    rev = int(update.get("rev") or 0)
    latest = latest_mini_rev(queue, did)
    ledger_p = queue / UPDATE_LEDGER
    try:
        ledger = json.loads(ledger_p.read_text())
    except (OSError, ValueError):
        ledger = {}
    done_rev = int(ledger.get(did, 0))
    if latest and rev < latest:
        _log_verdict(queue, did, rev, latest, "superseded", "queued rev %d is older than Mini rev %d; not written" % (rev, latest))
        return {"verdict": "superseded", "did": did, "rev": rev, "latest": latest}
    if rev <= done_rev:
        _log_verdict(queue, did, rev, latest, "duplicate", "rev %d already delivered; not written again" % rev)
        return {"verdict": "duplicate", "did": did, "rev": rev, "latest": latest}
    if write is None:
        def write(row_id, fields):  # keyed upsert; empty cells never blank an existing row
            import google_outbox as go
            go.enqueue(queue, {"kind": "sheet_bulk_update_by_key", "spreadsheet_id": BOARD_ID, "tab": TAB, "key_header": "ID",
                               "fields": list(fields), "rows": [[row_id] + [str(v) for v in fields.values()]],
                               "key": "board-update:%s:rev%d" % (did, rev), "source": "board_row_flush.py"})
    write(update["row_id"], update["fields"])
    ledger[did] = rev
    ledger_p.parent.mkdir(parents=True, exist_ok=True)
    ledger_p.write_text(json.dumps(ledger, indent=1, sort_keys=True) + "\n")
    return {"verdict": "delivered", "did": did, "rev": rev, "latest": latest}


def read_back_ok(present_ids: set[str], expected: list[str]) -> dict:
    missing = [i for i in expected if i not in present_ids]
    return {"expected": len(expected), "missing": missing, "ok": not missing}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--existing-ids", help="optional text file of IDs already on the board")
    args = ap.parse_args(argv)
    extra = Path(args.existing_ids) if args.existing_ids else None
    existing = load_existing_ids(Path(args.queue), extra)
    print(json.dumps(flush(Path(args.queue), existing=existing, dry_run=args.dry_run), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
