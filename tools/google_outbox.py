#!/usr/bin/env python3
"""Google write outbox: every Mini write to Sheets/Docs goes through ONE batched, signed-in
Codex call per flush, and fails loud (COS audit, Nov 20 2026).

Incident: the watchdog Sheet sync, distribution_log sync-sheet, the Board sync, the Needs
Rodney tab and the docs_freshness Proof Docs tab write all required
GOOGLE_SHEETS_ACCESS_TOKEN. None exists on the Mini, so each returned "no-token" and moved
on: 102 silent no-token passes in distribution-log-sync.log, Board rows T-1499..T-2352
missing, and "proof Docs tab: skipped (no Google token)". Meanwhile the Mini IS signed in to
Google through the Codex google-drive plugin (the path docs_freshness reads through).

Design (no new service):
  enqueue(queue, op)   append/replace a pending op in dispatch/google-outbox.jsonl (by key).
  flush(queue)         at most one `codex exec` per MIN_INTERVAL_SEC, batching up to MAX_OPS ops
                       and MAX_CELLS cells; results come back as schema-checked JSON; done ops
                       move to google-outbox-done.jsonl; failures stay with attempts+1.
  check_alerts(queue)  ALERT-GSYNC when the oldest pending op is older than STALE_MIN or an op
                       failed MAX_ATTEMPTS times; clears itself when the outbox drains.
Op kinds:
  sheet_values         {spreadsheet_id, range, values}            overwrite an A1 range
  sheet_update_by_key  {spreadsheet_id, tab, key_header, row_key, field, value}  set one cell in the
                       row whose key_header column equals key (append a row if absent)
  doc_append           {document_id, text}                        append text at the end
The watchdog calls `google_outbox.py flush` every pass; it is a no-op when nothing is pending.
Never prints tokens or document contents.
"""
import argparse
import datetime as dt
import fcntl
import hashlib
import json
import shutil
import os
import re
from zoneinfo import ZoneInfo
import subprocess
import sys
import tempfile
import time
from pathlib import Path

QUEUE_DEFAULT = Path.home() / "agent-queue"
OUTBOX_REL = "dispatch/google-outbox.jsonl"
DONE_REL = "dispatch/google-outbox-done.jsonl"
STATE_REL = "dispatch/google-outbox-state.json"
LOCK_REL = "dispatch/google-outbox.lock"
MIN_INTERVAL_SEC = int(os.environ.get("GOOGLE_OUTBOX_MIN_INTERVAL_SEC", "1800"))
FLUSH_RETRY_SEC = int(os.environ.get("GOOGLE_OUTBOX_RETRY_SEC", "90"))
SIGNAL_RETRIES = int(os.environ.get("GOOGLE_OUTBOX_SIGNAL_RETRIES", "2"))
POISON_AFTER = 2
POISON_QUARANTINE_SEC = 1800
MAX_OPS = 8  # small chunks finish before the ~90s SIGTERM that killed 11-op flushes
BACKLOG_SEC = int(os.environ.get("GOOGLE_OUTBOX_BACKLOG_SEC", "120"))  # drain pace while ops remain
# 1123-2100: the code writer pastes one cell at a time, so 120-row Tasks ops (352 cells) always passed the
# 180 s timeout and two Board ops sat 15 h. 20 rows (~60 cells) finish in time.
BULK_MAX_ROWS = int(os.environ.get("GOOGLE_OUTBOX_BULK_MAX_ROWS", "20"))  # rows per coalesced bulk op
VALUES_MAX_RANGES = 40  # sheet_values ranges packed into one op
MAX_CELLS = 2500
CODE_MAX_CELLS = int(os.environ.get("GOOGLE_OUTBOX_CODE_MAX_CELLS", "130"))
MAX_ATTEMPTS = 3
QUARANTINE_REL = "dispatch/google-outbox-quarantine.jsonl"
RETRY_BASE_SEC = int(os.environ.get("GOOGLE_OUTBOX_RETRY_BASE_SEC", "120"))  # per-op backoff: base * 2**(attempts-1)
# t1169u: Tasks!F (Status) carries a ONE_OF_LIST validation; anything else is rejected or flagged.
# Dec 4 2026 (rules/BOARD_STATUS_MAPPING.md): the list now also has Failed, Deferred and Canceled, so a failed
# attempt is never folded into Blocked.
BOARD_STATUS_ALLOWED = ("Backlog", "Todo", "In Progress", "In Review", "Done", "Blocked", "Failed", "Deferred", "Canceled")
# Proof / header writes must not sit behind multi-thousand-cell task drains (Nov 21 5 AM).
PRIORITY_KEY_PREFIXES = ("proof-sheet:", "board-header")
STALE_MIN = 120
ALERT_KIND = "GSYNC"
CODEX_BIN = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")
DEFAULT_MODEL = "gpt-6.2-sol"  # cheapest id verified to drive the Google plugin (docs_freshness)
KINDS = {"sheet_values", "sheet_update_by_key", "doc_append", "sheet_bulk_update_by_key"}
RESULT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["results"],
    "properties": {"results": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["id", "ok", "detail", "headers", "read_back"],
        "properties": {
            "id": {"type": "string"}, "ok": {"type": "boolean"}, "detail": {"type": "string"},
            "headers": {"type": "array", "items": {"type": "string"}},
            "read_back": {"type": "array", "items": {"type": "string"}}}}}},
}


def now_ts(now=None):
    return float(now) if now is not None else time.time()


def stamp(ts=None):
    return dt.datetime.fromtimestamp(now_ts(ts)).strftime("%Y-%m-%d %H:%M:%S ET")


class _Lock:
    def __init__(self, queue):
        path = Path(queue) / LOCK_REL
        path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = path.open("a")

    def __enter__(self):
        fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


def _read_jsonl(path):
    out = []
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def _write_jsonl(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
    tmp.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8")
    tmp.replace(path)


def _append_jsonl(path, row):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True) + "\n")


def load_state(queue):
    try:
        return json.loads((Path(queue) / STATE_REL).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(queue, state):
    path = Path(queue) / STATE_REL
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def cells(op):
    if op.get("kind") == "sheet_bulk_update_by_key":
        return max(1, sum(1 for r in op.get("rows") or [] for v in r[1:] if str(v)))
    if op.get("kind") == "sheet_values":
        parts = op.get("ranges") or [{"values": op.get("values") or []}]
        return sum(len(r) for part in parts for r in (part.get("values") or [])) or 1
    return 1


# Agent Task Board Tasks headers. Writers may emit short names; map them to the
# canonical row-1 labels (including "Done at (ET)").
# Canonical Board header is "Done at (ET)". Row 1 was read on 2026-11-21 05:10 ET as
# the short name "Done at", which stalled writers looking for the exact string
# "Done at (ET)". Map the short name to the canonical one, and tell the flush
# prompt that both labels are the same column so in-flight ops still land.
BOARD_FIELD_ALIASES = {
    "Tasks": {"Done at": "Done at (ET)", "Done at ET": "Done at (ET)",
              "Result": "Result / PR link",
              "Finished": "Finished (ET)", "Started": "Started (ET)", "Created": "Created (ET)",
              "Blocker": "Blocker / needs Rodney", "PR": "Result / PR link",
              "Description": "Description / acceptance criteria", "Sent to agent (ET)": "Sent to agent",
              "Started at (ET)": "Started (ET)", "Result / PR": "Result / PR link",
              # Live Tasks header is "Why (evidence)". Never rename that column.
              "Evidence": "Why (evidence)",
              # Tasks has no Next action column; the recovery step lives in Notes.
              "Next action": "Notes"},
}
BOARD_TASKS_HEADERS = {
    "ID", "Linear ID", "Title", "Description / acceptance criteria", "Product/Area", "Status", "Agent",
    "Sent to agent", "Done at (ET)", "Turnaround", "Result / PR link", "Blocker / needs Rodney", "Notes",
    "Priority", "Why (evidence)", "Created (ET)", "Started (ET)", "Finished (ET)", "Recurrence",
}


def alias_tasks_field(field):
    """Map a writer field name onto the live Tasks header. Does not rename the Sheet column."""
    f = str(field or "").strip()
    return BOARD_FIELD_ALIASES.get("Tasks", {}).get(f, f)


def _collapse_aliased_fields(op):
    """Rewrite fields (and matching row values) so Evidence lands in Why (evidence)."""
    fields = list(op.get("fields") or [])
    if not fields:
        return op
    mapped = [f if str(f).strip() == "Evidence" else alias_tasks_field(f) for f in fields]
    order, idx = [], {}
    for f in mapped:
        if f not in idx:
            idx[f] = len(order)
            order.append(f)
    if order == mapped:
        op["fields"] = mapped
        return op
    new_rows = []
    for r in op.get("rows") or []:
        if not r:
            new_rows.append(r)
            continue
        vals = [""] * len(order)
        for i, f in enumerate(mapped):
            v = r[i + 1] if i + 1 < len(r) else ""
            j = idx[f]
            if v not in ("", None):
                vals[j] = v
        new_rows.append([r[0], *vals])
    op["fields"] = order
    op["rows"] = new_rows
    return op


def normalize_op(op):
    tab = (op.get("tab") or "").strip()
    if (op.get("spreadsheet_id") == "1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90" or tab == "Tasks") and op.get("kind") in {
        "sheet_update_by_key", "sheet_bulk_update_by_key",
    }:
        # Evidence is aliased at write time (resolveField) and in header_mismatch_reason.
        # Do not rewrite it here: sheet_sync still uses a header literally named Evidence
        # when that column exists. The live Tasks tab has only Why (evidence); the writer
        # looks that column up without renaming it.
        if op.get("field") and str(op.get("field")).strip() != "Evidence":
            op["field"] = alias_tasks_field(op["field"])
        if op.get("fields"):
            op = _collapse_aliased_fields(op)
    return op


def canon_board_status(value):
    """Map a free-text Status onto the Board's strict list. Unknown values pass through (and are
    quarantined per cell if Sheets rejects them)."""
    v = str(value or "").strip()
    if not v:
        return v
    low = v.lower()
    for a in BOARD_STATUS_ALLOWED:
        if low == a.lower():
            return a
    # rules/BOARD_STATUS_MAPPING.md: Failed is not Blocked; parked work is Deferred; skipped work is Canceled.
    if (low.startswith(("failed", "verify failed", "check failed", "needs attention")) or "check failed" in low
            or "verify failed" in low):
        return "Failed"
    if low.startswith(("parked", "deferred", "snoozed", "later")):
        return "Deferred"
    if low.startswith(("canceled", "cancelled", "superseded", "skipped", "won't do", "wont do", "won\u2019t do")):
        return "Canceled"
    if low.startswith(("blocked", "needs rodney", "pending rodney", "waiting", "on hold", "hold:", "hold (")) or low in {"agent busy", "hold"}:
        return "Blocked"
    if low.startswith(("done", "success", "closed", "merged", "completed", "complete")):
        return "Done"
    if low in {"staged", "queued", "ready"} or low.startswith(("ready", "staged", "queued")):  # t1287u: "Ready (staged)"
        return "Todo"
    if low.startswith("in progress"):
        return "In Progress"
    if low.startswith(("in review", "follow-up", "follow up")) or low == "review":
        return "In Review"
    return v


def canon_board_item(item):
    """Return a copy of a Board Tasks bulk op with Status values the strict validation accepts.
    The original detail moves into an empty Notes cell when the op carries Notes."""
    item = normalize_op(dict(item))
    if item.get("spreadsheet_id") != BOARD_ID or (item.get("tab") or "") != "Tasks":
        return item
    if item.get("version_field"):
        return item  # sheet_sync.py rows already carry the Board's own status list (Queued, Failed, Accepted by X)
    fields = list(item.get("fields") or ([item.get("field")] if item.get("field") else []))
    if "Status" not in fields:
        return item
    if item.get("kind") == "sheet_update_by_key":
        return dict(item, value=canon_board_status(item.get("value"))) if item.get("field") == "Status" else item
    si = fields.index("Status") + 1
    ni = fields.index("Notes") + 1 if "Notes" in fields else None
    rows = []
    for r in item.get("rows") or []:
        r = list(r)
        if len(r) > si:
            orig = str(r[si] or "")
            new = canon_board_status(orig)
            if new != orig:
                r[si] = new
                if ni and len(r) > ni and not str(r[ni] or "").strip() and new.lower() != orig.strip().lower():
                    r[ni] = f"Status detail: {orig[:200]}"
        rows.append(r)
    return dict(item, rows=rows)


def quarantine(queue, op, reason, now=None):
    """Park an op (or the rejected cells of one) outside the outbox so it never blocks the rest."""
    _append_jsonl(Path(queue) / QUARANTINE_REL, dict(op, quarantined_at=stamp(now), quarantine_reason=str(reason)[:200]))
    _event(queue, "google-outbox-quarantine", f"{op.get('key')} {str(reason)[:120]}")


def _op_targets(op):
    sid = op.get("spreadsheet_id") or ""
    if not sid or op.get("kind") != "sheet_values":
        return set()
    parts = op.get("ranges") or ([{"range": op.get("range")}] if op.get("range") else [])
    return {(sid, str(p.get("range") or "").strip()) for p in parts if p.get("range")}


def reconcile_quarantined(queue, *, succeeded_ops=None, force_ids=None, reason="superseded by newer succeeded write", now=None, check=True):
    """Move parked/quarantined ops out of OUTBOX_REL once superseded or explicitly reconciled."""
    queue = Path(queue)
    force_ids = set(force_ids or ())
    done_rows = _read_jsonl(queue / DONE_REL)[-500:]
    if succeeded_ops:
        done_rows = done_rows + list(succeeded_ops)
    superseded_keys = {}
    superseded_targets = {}
    for d in done_rows:
        if d.get("kind") != "sheet_values":
            continue
        sid = d.get("spreadsheet_id") or ""
        k = str(d.get("key") or "")
        qts = float(d.get("queued_at") or 0)
        if sid and k:
            superseded_keys[(sid, k)] = max(superseded_keys.get((sid, k), 0.0), qts)
        for tgt in _op_targets(d):
            superseded_targets[tgt] = max(superseded_targets.get(tgt, 0.0), qts)
    removed = []
    with _Lock(queue):
        rows = _read_jsonl(queue / OUTBOX_REL)
        keep = []
        for op in rows:
            parked = bool(op.get("quarantined_at")) or (
                int(op.get("attempts") or 0) >= MAX_ATTEMPTS
                and not TRANSIENT_FLUSH_RE.search(str(op.get("last_error") or ""))
            )
            if not parked:
                keep.append(op)
                continue
            oid = str(op.get("id") or "")
            sid = op.get("spreadsheet_id") or ""
            k = str(op.get("key") or "")
            qts = float(op.get("queued_at") or 0)
            tgts = _op_targets(op)
            by_key = bool(sid and k and superseded_keys.get((sid, k), 0.0) > qts)
            by_tgt = bool(tgts and all(superseded_targets.get(t, 0.0) > qts for t in tgts))
            if oid in force_ids or by_key or by_tgt:
                rec_reason = reason if oid in force_ids else "superseded by newer succeeded write"
                _append_jsonl(queue / QUARANTINE_REL, dict(op, reconciled_at=stamp(now), reconciled_reason=rec_reason[:200]))
                _event(queue, "google-outbox-reconcile", f"{oid} {op.get('key')} {rec_reason[:120]}")
                removed.append(op)
            else:
                keep.append(op)
        if removed:
            _write_jsonl(queue / OUTBOX_REL, keep)
    if removed and check:
        check_alerts(queue, now=now)
    return len(removed)


def _carry_failure(ops):
    if not ops:
        return {"attempts": 0}
    """Coalescing must not erase failure history (t1169u: attempts reset to 0 on every flush, so a
    poison op was retried first forever)."""
    worst = max(ops, key=lambda o: (int(o.get("attempts") or 0), float(o.get("retry_after") or 0)))
    out = {"attempts": 0}
    if int(worst.get("attempts") or 0):
        out["attempts"] = int(worst.get("attempts") or 0)
        out["last_error"] = worst.get("last_error") or ""
        if worst.get("retry_after"):
            out["retry_after"] = worst["retry_after"]
    sig = max(ops, key=lambda o: int(o.get("sig_fails") or 0))
    if int(sig.get("sig_fails") or 0):
        out["sig_fails"] = int(sig.get("sig_fails") or 0)
        out["sig_fail_ts"] = sig.get("sig_fail_ts")
    if out.get("attempts", 0) >= MAX_ATTEMPTS and TRANSIENT_FLUSH_RE.search(str(out.get("last_error") or "")):
        out["attempts"] = 0
    return out


def _src_once(source):
    return re.sub(r"(\s*\(coalesced\))+", " (coalesced)", str(source or "")).strip()


def _source_base(source):
    """Source without the coalesce suffix, for grouping and scoped flushes."""
    return re.sub(r"\s*\(coalesced\)", "", str(source or "")).strip()


def enqueue(queue, op, now=None):
    """Add or replace (same key) a pending op. Returns the stored op."""
    op = normalize_op(dict(op))
    if op.get("kind") not in KINDS:
        raise ValueError(f"unknown op kind {op.get('kind')!r}")
    key = op.get("key") or hashlib.sha1(json.dumps(op, sort_keys=True).encode()).hexdigest()[:16]
    op["key"] = key
    if op.get("kind") == "doc_append":
        # Idempotency token: a flush killed after the write (exit -15) is retried, and an append is
        # not idempotent. Nov 21 2026 the Hardening Doc got the same block 3 times.
        marker = f"[ob:{hashlib.sha1(key.encode()).hexdigest()[:8]}]"
        op["marker"] = marker
        if marker not in str(op.get("text") or ""):
            op["text"] = str(op.get("text") or "").rstrip() + " " + marker
    op.setdefault("source", "")
    op["queued_at"] = now_ts(now)
    op["first_enqueued_at"] = float(op.get("first_enqueued_at") or op["queued_at"])
    op["attempts"] = 0
    with _Lock(queue):
        current = _read_jsonl(Path(queue) / OUTBOX_REL)
        rows = [r for r in current if r.get("key") != key]
        # Keep the original queue time for a replaced key so staleness is not reset.
        # Keep the same id when the payload is unchanged so an in-flight flush can
        # still match results if a producer re-enqueues the same write mid-flush.
        for old in current:
            if old.get("key") == key:
                op["queued_at"] = min(op["queued_at"], float(old.get("queued_at") or op["queued_at"]))
                op["first_enqueued_at"] = min(
                    op["first_enqueued_at"],
                    float(old.get("first_enqueued_at") or old.get("queued_at") or op["first_enqueued_at"]),
                )
                if _write_payload(old) == _write_payload(op):
                    op["id"] = old.get("id") or ""
        if not op.get("id"):
            op["id"] = hashlib.sha1(f"{key}:{op['queued_at']}:{_write_payload(op)}".encode()).hexdigest()[:10]
        rows.append(op)
        _write_jsonl(Path(queue) / OUTBOX_REL, rows)
    return op


def _write_payload(op):
    """Comparable write body, ignoring enqueue metadata that may change mid-flush."""
    skip = {"queued_at", "attempts", "id", "last_error", "source", "sig_fails", "sig_fail_ts"}
    return json.dumps({k: op.get(k) for k in sorted(op) if k not in skip}, sort_keys=True, default=str)


def range_tab(a1):
    text = str(a1 or "")
    if "!" not in text:
        return ""
    return text.split("!", 1)[0].strip().strip("'")


def pending(queue):
    return _read_jsonl(Path(queue) / OUTBOX_REL)


def build_prompt(ops):
    items = []
    for op in ops:
        item = {k: op[k] for k in op if k not in {"queued_at", "attempts", "source", "key", "on_done", "last_error"}}
        items.append(item)
    return (
        "Write these updates to Rodney's Google Sheets and Docs with the already-signed-in Google "
        "plugin (google-drive, google-sheets, google-docs). Do not use Linear, the computer, or the "
        "shared screen. Do not create new files. Do not print tokens or document contents.\n"
        "Rules per kind:\n"
        "- sheet_values: overwrite exactly `range` with `values` (RAW, rows as given). If `ranges` is present, overwrite each entry's `range` with its `values` in one batch and report a single result for this op id.\n"
        "- sheet_update_by_key: in tab `tab`, find the header cell equal to `key_header` and the "
        "header equal to `field` in row 1; find the row whose key_header cell equals `row_key`; set that "
        "row's `field` cell to `value`. If no row has the key, write a new row right after the last "
        "non-empty row of column A (read column A first; never use append at A:A, which lands mid-tab) "
        "with row_key and value in their columns. If `if_empty` is true, write the value only "
        "when the target cell is empty; leave a non-empty cell unchanged and report it skipped.\n"
        "- sheet_bulk_update_by_key: in tab `tab`, read row 1 once and the `key_header` column once. "
        "`fields` names row-1 headers; each entry of `rows` is [row_key, value per field]. For each row, set "
        "the non-empty values in the row whose key cell equals row_key, skipping empty strings (leave those "
        "cells unchanged). Write all cells in one batch update. Keys not found go in new rows right after the "
        "last non-empty row of the key column. A field with no exact header is a failure: set ok=false, name the missing header in detail, and include the row-1 headers array. Do not skip it. "
        "If `key_header` is 'row number', each row_key is the 1-based sheet row number (row 1 is the header): write "
        "into that row and never add a row for it. Fields listed in `append_fields` are appended to the existing "
        "cell text after ' | ' (or written if the cell is empty), but only when the cell does not already contain that text; never overwrite them. "
        "ok=true when every found field was written and read back.\n"
        "On the Agent Task Board Tasks tab, 'Done at' and 'Done at (ET)' are the same column. "
        "If row 1 still says 'Done at', rename only that one header cell to 'Done at (ET)' first, "
        "then write values. Do not change any other header and do not change any data cell when renaming.\n"
        "- doc_append: append `text` as a new paragraph at the end of the document, but FIRST search the document for "
        "`marker`; if it is already present, do not append again and report ok=true with detail 'already present'. "
        "After appending, read back the paragraph and confirm `marker` is there.\n"
        "Do each op once. Read back each written range and report ok=true if the read-back "
        "matches, including when the sheet already had the requested values (idempotent success). "
        "Set ok=false only when the write did not land or a required header is missing. "
        "Return ONLY JSON matching the schema: one result per op id, detail <= 120 chars. "
        "Always include headers (row-1 headers only when a header was missing, else []) and read_back "
        "(up to 3 short strings of the cell or text you read back, else []).\n"
        f"Ops:\n{json.dumps(items, indent=1)}\n"
    )


# COS-42 (Nov 22 2026): flushing a queue is ordinary code. The default backend writes through
# tools/sheets_code_writer.mjs (signed-in agent-parallel headless profile, synthetic paste, CSV
# read-back). Codex is opt-in (GOOGLE_OUTBOX_BACKEND=codex) and never launched while
# codex_quota says the limit is active.
CODE_WRITER = Path(__file__).resolve().parent / "sheets_code_writer.mjs"
CODE_KINDS = {"sheet_values", "sheet_update_by_key", "sheet_bulk_update_by_key", "doc_append"}
# t1151u: doc_append runs on tools/docs_code_writer.mjs (agent-parallel profile), so Docs sync never needs Codex.
DOCS_WRITER = Path(__file__).resolve().parent / "docs_code_writer.mjs"


def backend():
    return (os.environ.get("GOOGLE_OUTBOX_BACKEND") or "code").strip().lower()


# R3 (Nov 23 2026): 900 s let one hung sheets_code_writer.mjs block every flush from 12:43 ET on.
# t1169u: the writer now self-limits (budget = timeout - 40 s, then 'deferred'), so the hard kill only guards a
# truly hung editor. 180 s fit one 20-row Tasks op (~75 s) per flush; 300 s fits three.
CODE_TIMEOUT_SEC = int(os.environ.get("GOOGLE_OUTBOX_CODE_TIMEOUT_SEC", "300"))


def run_code(ops, queue, timeout=None):
    timeout = CODE_TIMEOUT_SEC if timeout is None else timeout
    node = os.environ.get("NODE_BIN") or shutil.which("node") or "/opt/homebrew/bin/node"
    items = [canon_board_item({k: op[k] for k in op if k not in {"queued_at", "attempts", "source", "key", "on_done", "last_error",
                                                             "retry_after", "sig_fails", "sig_fail_ts"}}) for op in ops]
    env = dict(os.environ)
    # t1169u: the writer must finish (and report) before we would kill it; the docs.google.com site lock
    # wait (was 300 s) must fit inside the timeout too.
    env.setdefault("GS_WRITER_BUDGET_MS", str(max(30, timeout - 40) * 1000))
    env.setdefault("GS_WRITER_LOCK_WAIT_MS", str(max(10, min(60, timeout // 3)) * 1000))
    groups = [(DOCS_WRITER, [i for i in items if i.get("kind") == "doc_append"]),
              (CODE_WRITER, [i for i in items if i.get("kind") != "doc_append"])]
    merged = []
    for writer, group in groups:
        if not group:
            continue
        proc = subprocess.run([node, str(writer)], input=json.dumps({"ops": group}), capture_output=True,
                              text=True, timeout=timeout, check=False, cwd=str(queue), env=env)
        out = (proc.stdout or "").strip().splitlines()
        if not out:
            tail = " ".join(((proc.stderr or "").strip().splitlines() or [""])[-1:])[:140]
            raise RuntimeError(f"code writer exit {proc.returncode} with no result {tail}".strip())
        if len([g for g in groups if g[1]]) == 1:
            return out[-1]
        try:
            merged.extend(json.loads(out[-1]).get("results") or [])
        except ValueError:
            return out[-1]
    return json.dumps({"results": merged})


def codex_quota_blocked(queue):
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import codex_quota
        allowed, why = codex_quota.launch_allowance(Path(queue))
        return (allowed == 0), why
    except Exception:
        return False, ""


def run_codex(prompt, queue, model=None, timeout=int(os.environ.get("GOOGLE_OUTBOX_TIMEOUT_SEC", "900"))):
    model = model or os.environ.get("GOOGLE_OUTBOX_CODEX_MODEL") or DEFAULT_MODEL
    bin_path = Path(os.environ.get("GOOGLE_OUTBOX_CODEX_BIN") or CODEX_BIN)
    if not bin_path.is_file():
        raise RuntimeError("codex binary missing")
    work = Path(queue) / "tmp"
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=work, prefix="gout-schema-", suffix=".json", delete=False) as fh:
        json.dump(RESULT_SCHEMA, fh)
        schema = Path(fh.name)
    out = work / f"gout-result-{os.getpid()}.json"
    try:
        cmd = [str(bin_path), "exec", "--skip-git-repo-check", "--ephemeral",
               "--disable", "computer_use", "--disable", "in_app_local_automation",
               "-s", "danger-full-access", "-c", 'approval_policy="never"',
               "-c", 'plugins."google-drive@openai-curated-remote"={}',
               "-m", model, "--output-schema", str(schema), "--output-last-message", str(out),
               "--color", "never", "-C", str(queue), "--", prompt]
        # Nov 21 2026: codex exec is intermittently SIGTERMed (exit -15) mid-run by something outside the
        # queue tools, before it writes its result. The ops are idempotent (explicit ranges, keyed rows,
        # append-if-absent, doc markers), so retry a signal death a few times before giving up.
        for attempt in range(SIGNAL_RETRIES + 1):
            try:
                out.unlink()
            except OSError:
                pass
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                                  stdin=subprocess.DEVNULL, check=False)
            text = out.read_text(encoding="utf-8") if out.is_file() else ""
            if text.strip() or proc.returncode >= 0:
                break
        if not text.strip():
            tail = " ".join(((proc.stderr or proc.stdout or "").strip().splitlines() or [""])[-1:])[:140]
            raise RuntimeError(f"codex exec exit {proc.returncode} with no result {tail}".strip())
        return text
    finally:
        for p in (schema, out):
            try:
                p.unlink()
            except OSError:
                pass


def _parse_results(text):
    try:
        data = json.loads(text) if isinstance(text, str) else text
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        data = json.loads(text[start:end + 1]) if start >= 0 and end > start else {}
    return {str(r.get("id")): r for r in (data or {}).get("results") or [] if isinstance(r, dict)}


# Codex sometimes sets ok=false after an idempotent write: the sheet already had the
# requested values and the model spot-checked them, then treated that as a failure.
# "All 13 ranges matched the batch write. The batch reused existing values, ..."
# was landing as failed, so the same Log op was retried and never left the outbox.
WRITE_OK_RE = re.compile(
    r"(all \d+ ranges matched the batch write|matched the batch write|"
    r"already (?:present|matches?|in sync)|reused existing values|"
    r"read-?back matches|spot-checked against the request)",
    re.I,
)


def _result_cell_count(res):
    """How many cells the writer claims to have updated. Explicit 0 is a failure."""
    if not res:
        return None
    for k in ("landed_cells", "updatedCells", "updated_cells", "written_cells"):
        if res.get(k) is not None:
            try:
                return int(res[k])
            except (TypeError, ValueError):
                return None
    detail = str(res.get("detail") or "")
    m = re.search(r"wrote\s+(\d+)\s+cells", detail, re.I)
    if m:
        return int(m.group(1))
    return None


def result_ok(res, op=None):
    """True when the write landed, including an idempotent match reported as ok=false.

    An ok response with 0 updated cells is a failure. The writer must read the
    target cells back and only count the op done when the values match and at
    least one cell was accounted for. Failed ops stay pending; they are never
    marked flushed.
    """
    if not res:
        return False
    if header_mismatch_reason(res, op):
        return False
    if _result_cell_count(res) == 0:
        detail = str(res.get("detail") or "")
        # A version-conflict refusal wrote nothing on purpose. Flush records it in
        # done.jsonl so sheet_sync.ack can rebase and requeue; it is not a false
        # success like "wrote 0 cells" with no targets planned.
        if re.search(r"version conflict\s+\S+", detail, re.I):
            return True
        return False
    if res.get("ok") is True:
        return True
    detail = str(res.get("detail") or "")
    return bool(WRITE_OK_RE.search(detail))


def enqueue_sheet_delta(queue, state_key, spreadsheet_id, tab, values, chunk=40, source="", now=None):
    """Queue only rows that changed since the last confirmed write (row hash per index).

    Contiguous changed rows become one sheet_values op of at most `chunk` rows at an explicit
    A-cell. The hash state is updated only when that op is confirmed (on_done), so a failed
    flush re-sends the same rows next time. Returns the number of ops queued.
    """
    state = load_state(queue).get(state_key) or {}
    values = [list(r) for r in values]
    width = max((len(r) for r in values), default=1)
    known = max((int(k) for k in state if str(k).isdigit()), default=0)
    if known > len(values):
        # The table shrank: blank the rows that would otherwise linger below it.
        values += [[""] * width for _ in range(known - len(values))]
    changed = []
    for idx, row in enumerate(values, start=1):
        digest = hashlib.sha1(json.dumps(row, ensure_ascii=False).encode()).hexdigest()[:12]
        if state.get(str(idx)) != digest:
            changed.append((idx, row, digest))
    runs, cur = [], []
    for item in changed:
        if cur and (item[0] != cur[-1][0] + 1 or len(cur) >= chunk):
            runs.append(cur)
            cur = []
        cur.append(item)
    if cur:
        runs.append(cur)
    for run in runs:
        start = run[0][0]
        enqueue(queue, {
            "kind": "sheet_values", "spreadsheet_id": spreadsheet_id,
            "range": f"{tab}!A{start}", "values": [r[1] for r in run],
            "key": f"{state_key}:{start}", "source": source,
            "on_done": {"state_key": state_key, "state": {str(r[0]): r[2] for r in run}},
        }, now=now)
    return len(runs)


BOARD_ID = "1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90"


def drain_board_pending(queue, now=None):
    """Turn new pending-board-update.tsv lines into sheet_update_by_key ops.

    The first run only records the current end of file, so rows already applied by earlier
    monitor passes or the Board backfill are never replayed over newer corrections.
    Later rows become one op per (task, field); a later value replaces an earlier queued one.
    """
    path = Path(queue) / "pending-board-update.tsv"
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return 0
    state = load_state(queue)
    offset = state.get("board_pending_offset")
    if offset is None or int(offset) > len(lines):
        state["board_pending_offset"] = len(lines)
        save_state(queue, state)
        return 0
    header = lines[0].split("\t") if lines else []
    queued = 0
    for line in lines[int(offset):]:
        cols = line.split("\t")
        if not header or cols == header or len(cols) < len(header):
            continue
        row = dict(zip(header, cols))
        if (row.get("sheet") or "").strip().lower() != "board" or not row.get("field"):
            continue
        key = (row.get("row_or_key") or row.get("task_id") or "").strip()
        if not key:
            continue
        enqueue(queue, {
            "kind": "sheet_update_by_key", "spreadsheet_id": BOARD_ID,
            "tab": (row.get("tab") or "Tasks").strip(), "key_header": "ID", "row_key": key,
            "field": row["field"].strip(), "value": row.get("value", ""),
            "key": f"board:{key}:{row['field'].strip()}", "source": "pending-board-update.tsv",
        }, now=now)
        queued += 1
    state = load_state(queue)
    state["board_pending_offset"] = len(lines)
    save_state(queue, state)
    return queued


JOBS_ID = "EXAMPLE_DOC_ID_01"
JOBS_HEADERS = ["Company", "Role", "URL", "Status", "Date", "Notes", "Resume", "Resume changes", "Cover letter",
                "Stage", "Last update", "Next step / owner / deadline", "Applied date", "Is application",
                "Confirmation", "Recruiter reply", "Interview process"]
# Task-authored Jobs updates use loose names. These all mean 'add to the Notes cell'.
JOBS_APPEND_ALIASES = {"Notes (append)": "Notes", "Note to append": "Notes", "Receipt time": "Notes",
                       "Receipt time (ET)": "Notes", "Note": "Notes", "Receipt": "Notes"}
BULK_ROWS = 120


RESUME_LINK_FIELDS = ("Resume", "Cover letter")
RESUME_LINKS_REL = "state/resume-drive-links.json"
RESUME_PENDING_REL = "state/resume-drive-pending.jsonl"
RESUME_UPLOADS_PER_DRAIN = int(os.environ.get("RESUME_UPLOADS_PER_DRAIN", "4"))


def is_local_path(value):
    v = str(value or "").strip()
    return v.startswith(("/", "~/", "file://")) and not v.startswith("//")


def resume_link_cache(queue):
    try:
        return json.loads((Path(queue) / RESUME_LINKS_REL).read_text())
    except (OSError, ValueError):
        return {}


def queue_resume_upload(queue, key, field, path):
    p = Path(queue) / RESUME_PENDING_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as fh:
        fh.write(json.dumps({"key": key, "field": field, "path": str(path).strip()}) + "\n")


def resume_drive_name(path):
    """Content-hash name: the uploader reuses a Drive file with the same name, never a different resume."""
    p = Path(str(path).replace("file://", "")).expanduser()
    digest = hashlib.sha256(p.read_bytes()).hexdigest()[:12]
    return f"{p.stem}-{digest}{p.suffix}"


def run_drive_upload(files, queue):
    node = shutil.which("node") or "/opt/homebrew/bin/node"
    out = subprocess.run([node, str(Path(queue) / "tools/drive_resume_upload.mjs")], input=json.dumps({"files": files}),
                         capture_output=True, text=True, timeout=120 + 60 * len(files))
    return json.loads((out.stdout or "{}").strip().splitlines()[-1] or "{}").get("results", [])


def resolve_resume_links(queue, uploader=None, now=None, max_files=None):
    """Upload queued local resumes to Drive (a few per drain), cache path -> link, and queue the Jobs
    write with the link (keyed like the original row). Unresolved entries stay queued for the next drain."""
    queue = Path(queue)
    p = queue / RESUME_PENDING_REL
    try:
        items = [json.loads(l) for l in p.read_text().splitlines() if l.strip()]
    except (OSError, ValueError):
        return 0
    if not items:
        return 0
    cache = resume_link_cache(queue)
    want = []
    for it in items:
        path = it["path"]
        if path not in cache and path not in [w["path"] for w in want] and Path(path).expanduser().is_file():
            want.append({"path": path, "name": resume_drive_name(path)})
    want = want[: (RESUME_UPLOADS_PER_DRAIN if max_files is None else max_files)]
    if want:
        for r in (uploader or run_drive_upload)(want, queue):
            if r.get("ok") and r.get("link"):
                cache[r["path"]] = r["link"]
        (queue / RESUME_LINKS_REL).write_text(json.dumps(cache, indent=0, sort_keys=True))
    ready = [it for it in items if it["path"] in cache]
    rest = [it for it in items if it["path"] not in cache]
    queued = 0
    by_field = {}
    for it in ready:
        by_field.setdefault(it["field"], {})[it["key"]] = cache[it["path"]]
    for field, keys in sorted(by_field.items()):
        num = {k: v for k, v in keys.items() if str(k).isdigit()}
        url = {k: v for k, v in keys.items() if not str(k).isdigit()}
        for kh, group in (("row number", num), ("URL", url)):
            if group:
                enqueue(queue, {"kind": "sheet_bulk_update_by_key", "spreadsheet_id": JOBS_ID, "tab": "Jobs",
                                "key_header": kh, "fields": [field], "rows": [[k, v] for k, v in sorted(group.items())],
                                "key": f"resume-drive-link:{field}:{kh}:{len(group)}:{hashlib.sha1(json.dumps(sorted(group.items())).encode()).hexdigest()[:8]}",
                                "source": "resume_drive_links", "append_fields": []}, now=now)
                queued += 1
    p.write_text("".join(json.dumps(it) + "\n" for it in rest))
    return queued


TASK_TSV_HEADER = ["task_id", "sheet", "tab", "row_or_key", "field", "value", "recorded_at_et"]


def _task_tsv_rows(fh):
    """Rows of a task pending-*-update.tsv. Agents sometimes wrote a literal backslash-t instead of a tab,
    or left out the header line; both made csv.DictReader drop every row (Dec 4 2026)."""
    import csv as _csv
    lines = [l.replace("\\t", "\t") for l in fh.read().splitlines() if l.strip()]
    if not lines:
        return []
    first = [c.strip().lower() for c in lines[0].split("\t")]
    if "field" in first and "sheet" in first:
        return list(_csv.DictReader(lines, delimiter="\t"))
    return [dict(zip(TASK_TSV_HEADER, l.split("\t"))) for l in lines]


def _board_key(value):
    v = str(value or "").strip()
    if v.lower().startswith("ticket:"):
        v = v[7:].strip()
    m = re.match(r"^T-(\d+)(?:-|$)", v)
    if m:
        return f"T-{m.group(1)}"
    m = re.match(r"^(T-[A-Za-z][A-Za-z0-9._-]*)$", v)
    return m.group(1) if m else ""


def drain_task_pending(queue, home=None, now=None, max_files=None):
    """Drain per-task ~/T-*/pending-{board,jobs}-update.tsv into bulk ops (fix 2026-11-21 05:30 ET).

    Nothing read these files before: only the central queue file was drained and no APPLIED_AT
    marker was ever written, so the monitor brief showed thousands of rows pending. Rows newer than
    a folder's APPLIED_AT are collapsed to the latest value per (sheet, tab, key, field), mapped to
    real headers, grouped into sheet_bulk_update_by_key ops of BULK_ROWS keys, and the marker is
    then written (the outbox retries and alerts on failure).
    """
    import csv as _csv
    import datetime as _dt
    home = Path(home or Path.home())
    et = ZoneInfo("America/Detroit")
    cutoff = _dt.datetime.now(et)
    latest = {}
    append_keys = set()
    unmapped = set()
    touched = []
    files = sorted(home.glob("T-*/pending-board-update.tsv")) + sorted(home.glob("T-*/pending-jobs-update.tsv"))
    seen_mtime = {}
    by_dir = {}
    for f in files:
        by_dir.setdefault(f.parent, []).append(f)
    for n, (folder, fs) in enumerate(sorted(by_dir.items())):
        if max_files and n >= max_files:
            break
        marker = folder / "APPLIED_AT"
        since = None
        if marker.exists():
            try:
                since = _dt.datetime.fromisoformat(marker.read_text().strip()).timestamp()
            except ValueError:
                since = None
        if since and all(f.stat().st_mtime <= since for f in fs):
            continue
        # Dec 4 2026: mark the folder applied at the newest mtime we actually read, not at the drain's
        # start time, so a write that lands while the drain runs is picked up next flush instead of lost.
        try:
            seen_mtime[folder] = max(f.stat().st_mtime for f in fs)
        except OSError:
            seen_mtime[folder] = None
        for f in fs:
            try:
                with f.open(encoding="utf-8", errors="replace", newline="") as fh:
                    for i, row in enumerate(_task_tsv_rows(fh)):
                        sheet = (row.get("sheet") or "").strip().lower()
                        tab = (row.get("tab") or ("Tasks" if sheet == "board" else "Jobs")).strip()
                        field = (row.get("field") or "").strip()
                        key = (row.get("row_or_key") or row.get("task_id") or "").strip()
                        if sheet == "board":
                            # Agents wrote 'ticket:T-1', 'T-1-slug' or a blank key: use the Board ID.
                            key = _board_key(key) or _board_key(row.get("task_id")) or _board_key(folder.name)
                        if sheet not in ("board", "jobs") or not field or not key:
                            continue
                        if sheet == "board" and tab != "Tasks":
                            continue  # other Board tabs keep their own writers
                        value = row.get("value") or ""
                        if sheet == "board":
                            field = BOARD_FIELD_ALIASES.get("Tasks", {}).get(field, field)
                            if field not in BOARD_TASKS_HEADERS or field == "ID":
                                continue
                        else:
                            # Nov 21 2026: Jobs rows were queued with field names that are not Jobs headers
                            # ('Notes (append)', 'Receipt time') and row numbers as keys against a URL column,
                            # so the write could never succeed and raised ALERT-GSYNC. Map to real headers.
                            if field in JOBS_APPEND_ALIASES:
                                if field.lower().startswith("receipt"):
                                    value = f"{field}: {value}"
                                field = JOBS_APPEND_ALIASES[field]
                                append_keys.add((sheet, tab, key, field))
                            if field not in JOBS_HEADERS:
                                unmapped.add(field)
                                continue
                        if sheet == "jobs" and field in RESUME_LINK_FIELDS and is_local_path(value):
                            # Nov 24 2026: 103 Jobs rows showed /Users/... resume paths. Never write a Mini
                            # path to the sheet: use the Drive link, or queue the upload and write it later.
                            link = resume_link_cache(queue).get(str(value).strip())
                            if not link:
                                queue_resume_upload(queue, key, field, value)
                                continue
                            value = link
                        prev = latest.get((sheet, tab, key, field))
                        if prev is not None and sheet == "jobs" and field == "Notes" and (sheet, tab, key, field) in append_keys \
                                and value not in prev[2]:
                            value = f"{prev[2]} | {value}"[:500]  # several aliases land in one Notes cell
                        latest[(sheet, tab, key, field)] = (str(row.get("recorded_at_et") or ""), i, value)
            except OSError:
                continue
        touched.append(folder)
    groups = {}
    for (sheet, tab, key, field), (_ts, _i, value) in latest.items():
        gname = (sheet, tab, "row" if sheet == "jobs" and key.isdigit() else "key")
        cell = groups.setdefault(gname, {}).setdefault(key, {})
        if (sheet, tab, key, field) in append_keys and field in cell:
            cell[field] = f"{cell[field]} | {value}"[:500]  # several aliases land in one Notes cell
        else:
            cell[field] = value
    if unmapped:
        _event(Path(queue), "google-outbox-jobs-unmapped", "dropped Jobs fields with no header: " + ", ".join(sorted(unmapped)))
    queued = 0
    try:
        queued += resolve_resume_links(queue, now=now)
    except Exception as exc:  # never block the drain on Drive
        _event(Path(queue), "resume-drive-link-error", f"{type(exc).__name__}: {str(exc)[:160]}")
    for (sheet, tab, kind_), keys in groups.items():
        fields = sorted({f for v in keys.values() for f in v})
        items = sorted(keys.items())
        for start in range(0, len(items), BULK_ROWS):
            chunk = items[start:start + BULK_ROWS]
            op = {
                "kind": "sheet_bulk_update_by_key",
                "spreadsheet_id": BOARD_ID if sheet == "board" else JOBS_ID, "tab": tab,
                "key_header": "ID" if sheet == "board" else ("row number" if kind_ == "row" else "URL"), "fields": fields,
                "rows": [[k] + [str(v.get(f, ""))[:500] for f in fields] for k, v in chunk],
                "key": f"task-drain:{sheet}:{tab}:{kind_}:{cutoff.strftime('%Y%m%d%H%M')}:{start}",
                "source": "task pending-*-update.tsv",
            }
            if sheet == "jobs":
                op["append_fields"] = ["Notes"] if "Notes" in fields else []
            else:
                # MO-29 (Dec 4 2026): sweep()/task-drain Board rows are fill-blank guarded and get exploded into
                # keyed singles + guarded keyed batches by coalesce_pending (never a bulk Tasks write).
                op["guard"] = BOARD_GUARD
            enqueue(queue, op, now=now)
            queued += 1
    for folder in touched:
        try:
            mt = seen_mtime.get(folder)
            mark = _dt.datetime.fromtimestamp(mt, et) if mt else cutoff
            (folder / "APPLIED_AT").write_text(mark.isoformat() + "\n")
        except OSError:
            pass
    return {"ops": queued, "folders": len(touched), "cells": sum(len(k) for k in groups.values())}


def _apply_on_done(queue, op):
    """Ops may carry on_done: {"state_key": ..., "state": {...}} merged into outbox state."""
    hook = op.get("on_done") or {}
    if hook.get("state_key"):
        state = load_state(queue)
        bucket = state.setdefault(hook["state_key"], {})
        bucket.update(hook.get("state") or {})
        save_state(queue, state)


STARVE_SEC = int(os.environ.get("GOOGLE_OUTBOX_STARVE_SEC", "600"))


def promote_starved(ordered, ts, eligible=lambda op: True, starve_sec=None):
    """t1169u (Nov 24 2026): failed ops sort last and a batch stops at the cell cap, so a 1677-cell Log op sat
    behind a Summary row the producer re-enqueued every pass and never got a turn. The op that has been
    eligible longest (past its retry_after, or since queued) goes first once it has waited starve_sec."""
    starve_sec = STARVE_SEC if starve_sec is None else starve_sec

    def waited(op):
        ra = float(op.get("retry_after") or 0)
        if not eligible(op) or ra > ts:
            return -1.0
        return ts - (ra or float(op.get("queued_at") or ts))
    best = max(ordered, key=waited, default=None)
    if best is None or waited(best) < starve_sec:
        return list(ordered)
    return [best] + [o for o in ordered if o is not best]


def op_sort_key(op):
    """Priority prefixes first (stable), then oldest queued_at."""
    key = str(op.get("key") or "")
    prio = len(PRIORITY_KEY_PREFIXES) + 1
    if op.get("kind") == "doc_append":
        prio = len(PRIORITY_KEY_PREFIXES)  # tiny, user-visible: never behind task drains
    for i, prefix in enumerate(PRIORITY_KEY_PREFIXES):
        if key.startswith(prefix):
            prio = i
            break
    # t1169u: an op that just failed goes behind ops that have not, so one bad op never heads every flush.
    failed = 1 if (int(op.get("attempts") or 0) or int(op.get("sig_fails") or 0) or op.get("last_error")) else 0
    # Dec 4 2026 (board integrity forward test): fresh lifecycle writes (create/start/done) sat behind ~120
    # historical catch-up batches (drain ETA 4-8 AM), so new tickets were not on the Board within the sync
    # interval. Historical catch-up goes after live ops; within each group, oldest first as before.
    backlog = 1 if _source_base(op.get("source")) == "board_outbox_catchup.py" else 0
    return (prio, backlog, failed, float(op.get("queued_at") or 0))


def _union_bulk_rows(ops):
    """Merge sheet_bulk_update_by_key ops that share spreadsheet/tab/key_header.

    Field lists may differ; union them and let a later non-empty cell win.
    """
    fields = []
    for op in ops:
        for f in op.get("fields") or []:
            if f not in fields:
                fields.append(f)
    merged, order = {}, []
    for op in ops:
        op_fields = list(op.get("fields") or [])
        for r in op.get("rows") or []:
            if not r:
                continue
            k = str(r[0])
            mapping = {op_fields[i]: r[i + 1] for i in range(min(len(op_fields), len(r) - 1))}
            if k not in merged:
                merged[k] = {f: "" for f in fields}
                order.append(k)
            for f, v in mapping.items():
                if f not in merged[k]:
                    merged[k][f] = ""
                    if f not in fields:
                        fields.append(f)
                if str(v):
                    merged[k][f] = v
    rows = [[k] + [merged[k].get(f, "") for f in fields] for k in order]
    return fields, rows



def _merge_on_done_hooks(hooks):
    """Union row-hash state from every coalesced range so producers do not re-enqueue landed rows."""
    key = None
    merged = {}
    for hook in hooks:
        hook = hook or {}
        if not hook.get("state_key"):
            continue
        if key is None:
            key = hook["state_key"]
        elif hook["state_key"] != key:
            continue
        merged.update(hook.get("state") or {})
    if key:
        return {"state_key": key, "state": merged}
    return None

_ANCHOR_RE = re.compile(r"^(?P<tab>.+)!(?P<col>[A-Z]+)(?P<row>\d+)$")


def _explode_overlaps(packed, max_cells=None):
    """Nov 21 2026 8:30 PM monitor: a multi-row range (Log!A1152, 36 rows) and a later
    single-anchor range (Log!A1183) overlapped, so Sheets rejected the whole batch
    ("specify different values for row 1187") and 8 writes sat pending for 2 hours.
    Split anchor-only ranges into rows keyed by (tab, column, row); a later part wins
    per row; then rejoin contiguous rows. Ranges that are not a single anchor cell
    (A1:B5 style) pass through unchanged.

    Nov 22 2026 (t1140u part 7): only rewrite when two anchor ranges really overlap. Rejoining
    non-overlapping rows renamed their ranges, which dropped the per-range on_done hooks (rows were
    re-enqueued forever) and could build one part over MAX_CELLS. Each output part now carries
    `_src` (the input ranges it covers) so hooks follow, and rejoined runs split at max_cells."""
    spans = {}
    for part in packed:
        m = _ANCHOR_RE.match(str(part.get("range") or ""))
        if m:
            start = int(m.group("row"))
            spans.setdefault((m.group("tab"), m.group("col")), []).append(
                (start, start + max(1, len(part.get("values") or [])) - 1))
    overlap = False
    for lst in spans.values():
        lst.sort()
        if any(b0 <= a1 for (_, a1), (b0, _) in zip(lst, lst[1:])):
            overlap = True
            break
    if not overlap:
        return [dict(p, _src=[p.get("range")]) for p in packed]
    rows, src, passthrough = {}, {}, []
    for part in packed:
        m = _ANCHOR_RE.match(str(part.get("range") or ""))
        if not m:
            passthrough.append(dict(part, _src=[part.get("range")]))
            continue
        tab, col, start = m.group("tab"), m.group("col"), int(m.group("row"))
        for i, vals in enumerate(part.get("values") or []):
            rows[(tab, col, start + i)] = vals
            src[(tab, col, start + i)] = part.get("range")
    out, run = [], None

    def _close(r):
        out.append({"range": f"{r['tab']}!{r['col']}{r['start']}", "values": r["values"], "_src": r["src"]})

    for (tab, col, r) in sorted(rows, key=lambda k: (k[0], k[1], k[2])):
        vals = rows[(tab, col, r)]
        if (run and run["tab"] == tab and run["col"] == col and run["next"] == r
                and not (max_cells and run["cells"] + (len(vals) or 1) > max_cells)):
            run["values"].append(vals)
            run["next"] += 1
            run["cells"] += len(vals) or 1
            if src[(tab, col, r)] not in run["src"]:
                run["src"].append(src[(tab, col, r)])
            continue
        if run:
            _close(run)
        run = {"tab": tab, "col": col, "start": r, "next": r + 1, "values": [vals], "cells": len(vals) or 1,
               "src": [src[(tab, col, r)]]}
    if run:
        _close(run)
    return out + passthrough


def _coalesce_value_groups(value_ops, now=None):
    """Pack many one-range sheet_values (distribution-log rows) into few ops."""
    groups = {}
    out = []
    for op in value_ops:
        sid = op.get("spreadsheet_id")
        parts = op.get("ranges") or [{"range": op.get("range"), "values": op.get("values") or []}]
        tab = range_tab(parts[0].get("range") if parts else "") or (op.get("tab") or "")
        groups.setdefault((sid, tab), []).append((op, parts))
    for (sid, tab), items in groups.items():
        items.sort(key=lambda it: float(it[0].get("queued_at") or 0))
        if len(items) == 1 and not items[0][0].get("ranges"):
            op = items[0][0]
            if int(op.get("attempts") or 0) >= MAX_ATTEMPTS and TRANSIENT_FLUSH_RE.search(str(op.get("last_error") or "")):
                op = dict(op, attempts=0)
            out.append(op)
            continue
        # later write to the same A1 range wins
        by_range, hooks, order = {}, {}, []
        qat = min(float(it[0].get("queued_at") or now_ts(now)) for it in items)
        source = (items[0][0].get("source") or "")
        for op, parts in items:
            hook = op.get("on_done") or {}
            for part in parts:
                rng = part.get("range")
                if not rng:
                    continue
                if rng not in by_range:
                    order.append(rng)
                by_range[rng] = part.get("values") or []
                if hook.get("state_key"):
                    hooks[rng] = hook
            if op.get("source") and op.get("source") not in source:
                source = (source + " " + str(op.get("source"))).strip()
        packed = _explode_overlaps([{"range": rng, "values": by_range[rng]} for rng in order], MAX_CELLS)
        sig = hashlib.sha1(json.dumps((sid, tab), default=str).encode()).hexdigest()[:8]

        def _part_cells(part):
            return sum(len(r) for r in (part.get("values") or [])) or 1

        chunks, cur, cur_cells = [], [], 0
        for part in packed:
            c = _part_cells(part)
            if cur and (len(cur) >= VALUES_MAX_RANGES or cur_cells + c > MAX_CELLS):
                chunks.append(cur)
                cur, cur_cells = [], 0
            cur.append(part)
            cur_cells += c
        if cur:
            chunks.append(cur)
        for n, chunk in enumerate(chunks):
            key = f"coalesced-values:{tab or 'sheet'}:{sig}:{n}"
            base = {k: v for k, v in items[0][0].items()
                    if k not in {"range", "values", "ranges", "attempts", "last_error", "id", "key", "queued_at", "sig_fails", "sig_fail_ts", "on_done"}}
            merged = _merge_on_done_hooks(hooks.get(r) for p in chunk for r in (p.get("_src") or [p["range"]]))
            chunk = [{k: v for k, v in p.items() if k != "_src"} for p in chunk]
            if merged:
                base["on_done"] = merged
            out.append(dict(
                base,
                kind="sheet_values",
                spreadsheet_id=sid,
                ranges=chunk,
                key=key,
                queued_at=qat + n,
                id=hashlib.sha1(f"{key}:{qat}:{n}:{len(chunk)}".encode()).hexdigest()[:10],
                source=_src_once(source + " (coalesced)"),
                **_carry_failure([it[0] for it in items if any(
                    (pp.get("range") in {q.get("range") for q in chunk}) for pp in it[1])]),
            ))
    return out


def coalesce_pending(queue, now=None):
    """Merge many small ops for the same tab into few ops.

    Nov 21 2026: per-task Board drains queued 109 separate Tasks bulk ops; with one batched
    codex call per flush that cannot ever drain. Rows merge by key (later non-empty cell wins),
    including when field lists differ, chunked to BULK_MAX_ROWS rows.

    Nov 21 11:29 ET: distribution-log still enqueued one sheet_values op per row, so a
    flush of 8 ops landed 1 row (or 0 when a producer re-enqueued mid-flush and changed
    ids). Pack those ranges into few sheet_values ops. Transient failures from earlier
    code (SIGTERM, no result) get their attempts reset so MAX_ATTEMPTS no longer strands
    them. Returns ops before/after.
    """
    queue = Path(queue)
    with _Lock(queue):
        rows = _read_jsonl(queue / OUTBOX_REL)
        before = len(rows)
        keep, bulk_groups, value_ops = [], {}, []
        hold_singles = []
        for op in rows:
            if int(op.get("attempts") or 0) >= MAX_ATTEMPTS and not TRANSIENT_FLUSH_RE.search(str(op.get("last_error") or "")):
                keep.append(op)  # t1169u: parked (exhausted) ops never absorb new rows
                continue
            if str(op.get("key") or "").startswith("keyed-batch"):
                keep.append(op)  # Dec 1 2026: keyed-batch ops are aligned by construction; never re-merged
                continue
            if str(op.get("key") or "").startswith("board-sync:"):
                keep.append(op)  # Nov 27 2026: versioned per-row Board upserts from sheet_sync.py never merge
                continue
            if is_board_tasks_bulk(op) and not str(op.get("key") or "").endswith(":residual"):
                # MO-29 (Dec 4 2026): no bulk/coalesced Tasks writes. Every Board Tasks bulk (sweep task-drain,
                # board_row_flush, old coalesced ops) becomes keyed singles, packed below into guarded
                # keyed batches. Rows whose values are shifted against the field list are parked in place.
                singles, misaligned = explode_board_bulk(op)
                hold_singles.extend(singles)
                if misaligned:
                    why = f"misaligned Board rows from {str(op.get('key'))[:50]} (MO-29)"
                    res = dict(op, rows=misaligned, key=f"{op.get('key')}:misaligned", attempts=MAX_ATTEMPTS,
                               id=hashlib.sha1(f"{op.get('id')}:misaligned".encode()).hexdigest()[:10], last_error=why)
                    quarantine(queue, res, why, now=now)
                    keep.append(dict(res, quarantined_at=stamp(now)))
                continue
            if str(op.get("key") or "").endswith(":residual"):
                if int(op.get("attempts") or 0) >= MAX_ATTEMPTS and TRANSIENT_FLUSH_RE.search(str(op.get("last_error") or "")):
                    op = dict(op, attempts=0)
                keep.append(op)  # rejected-cell residuals retry on their own instead of tainting fresh ops
                continue
            if (op.get("kind") == "sheet_update_by_key" and op.get("tab") and op.get("row_key")
                    and op.get("field") and str(op.get("value") or "").strip()):
                # Nov 30 2026: keep Board keyed singles intact so they never fold into a bulk op.
                # MO-29 (Dec 4 2026): always, not only under BOARD_WRITES_HOLD.
                if op.get("spreadsheet_id") == BOARD_ID:
                    if (op.get("tab") or "Tasks") == "Tasks" and (op.get("key_header") or "ID") == "ID":
                        hold_singles.append(op)  # Dec 1: packed into keyed-batch ops below
                    else:
                        keep.append(op)
                    continue
                # Nov 21 2026 8:30 PM monitor: 46 single-cell Board ops queued one by one behind
                # 120-row bulk ops. Fold them into the bulk group (later non-empty value wins).
                op = {k: v for k, v in op.items() if k not in {"field", "value", "row_key"}} | {
                    "kind": "sheet_bulk_update_by_key", "fields": [op["field"]],
                    "rows": [[op["row_key"], op["value"]]]}
            if op.get("kind") == "sheet_bulk_update_by_key":
                gk = (op.get("spreadsheet_id"), op.get("tab"), op.get("key_header"), _source_base(op.get("source")))
                bulk_groups.setdefault(gk, []).append(op)
                continue
            if op.get("kind") == "sheet_values" and str(op.get("key") or "").startswith(
                ("distribution-log:", "coalesced-values:")
            ):
                value_ops.append(op)
                continue
            if int(op.get("attempts") or 0) >= MAX_ATTEMPTS and TRANSIENT_FLUSH_RE.search(str(op.get("last_error") or "")):
                op = dict(op, attempts=0)
            keep.append(op)
        for gk, ops in bulk_groups.items():
            if len(ops) == 1 and len(ops[0].get("rows") or []) <= BULK_MAX_ROWS:
                op = ops[0]
                if int(op.get("attempts") or 0) >= MAX_ATTEMPTS and TRANSIENT_FLUSH_RE.search(str(op.get("last_error") or "")):
                    op = dict(op, attempts=0)
                keep.append(op)
                continue
            ops.sort(key=lambda o: float(o.get("queued_at") or 0))
            fields, merged_rows = _union_bulk_rows(ops)
            qat = min(float(o.get("queued_at") or now_ts(now)) for o in ops)
            sig = hashlib.sha1(json.dumps(gk, default=str).encode()).hexdigest()[:8]
            for n in range(0, len(merged_rows), BULK_MAX_ROWS):
                chunk = merged_rows[n:n + BULK_MAX_ROWS]
                base = {k: v for k, v in ops[0].items() if k not in {"rows", "fields", "attempts", "last_error", "id", "key", "queued_at", "sig_fails", "sig_fail_ts"}}
                key = f"coalesced:{gk[1]}:{sig}:{n // BULK_MAX_ROWS}"
                ck = {str(r[0]) for r in chunk if r}
                members = [o for o in ops if any(str(r[0]) in ck for r in (o.get("rows") or []) if r)]
                first_enqueued_at = min(
                    float(o.get("first_enqueued_at") or o.get("queued_at") or qat) for o in members
                ) if members else qat
                keep.append(dict(base, rows=chunk, fields=fields, key=key, queued_at=qat + n,
                                 first_enqueued_at=first_enqueued_at,
                                 id=hashlib.sha1(f"{key}:{qat}:{len(chunk)}".encode()).hexdigest()[:10],
                                 source=_src_once((base.get("source") or "") + " (coalesced)"),
                                 **_carry_failure(members)))
        keep.extend(_coalesce_value_groups(value_ops, now=now))
        # MO-29 (Dec 4 2026): one single with a non-allocator ID (T-CFIX-<slug>, OS-...-sweep) made
        # is_keyed_batch_op() false for its whole 15-row batch, so 66 batches sat held under
        # BOARD_WRITES_HOLD with attempts 0 (never quarantined, never alerted). Park such singles
        # loudly (quarantined in place, never dropped) and pack only allocator IDs.
        hold_singles = [dict(o, guard=o.get("guard") or BOARD_GUARD) for o in hold_singles]
        hold_singles, bad_singles = split_keyed_singles(hold_singles)
        parked_at = {o.get("key"): i for i, o in enumerate(keep) if o.get("quarantined_at") and o.get("key")}
        for op in bad_singles:
            why = f"non-allocator Board ID {str(op.get('row_key'))[:60]!r}: not packed (MO-29)"
            rec = dict(op, quarantined_at=stamp(now), attempts=MAX_ATTEMPTS, last_error=why)
            i = parked_at.get(op.get("key"))
            if i is not None:
                # MO-29: the same cell re-staged (exploded from a later bulk) replaces its parked twin in place
                # instead of adding a second parked op and a second quarantine record every flush.
                if str(keep[i].get("value")) != str(op.get("value")):
                    quarantine(queue, op, why, now=now)
                keep[i] = dict(rec, quarantined_at=keep[i].get("quarantined_at"))
                continue
            quarantine(queue, op, why, now=now)
            # attempts at MAX keeps it parked: never selected by flush, never re-merged here
            keep.append(rec)
            parked_at[op.get("key")] = len(keep) - 1
        # Dec 4 2026 8:35 PM (board integrity): the sweep and task drain re-stage every unlanded cell on every
        # flush, and each pass packed them into NEW keyed batches next to the old ones (never re-merged), so the
        # outbox grew ~57 ops (~450 rows, the same 535 IDs) per flush: 497 -> 792 pending in 20 min. Skip singles
        # already queued with the same value, and collapse duplicate cells across queued keyed batches.
        keep = dedupe_keyed_batches(keep)
        queued_cells = keyed_batch_cells(keep)
        hold_singles = [o for o in hold_singles
                        if (str(o.get("row_key") or "").strip(), o.get("field"), str(o.get("value") or "").strip()) not in queued_cells]
        if len(hold_singles) > 1:
            keep.extend(pack_keyed_batches(hold_singles, now=now))
        else:
            keep.extend(hold_singles)
        if len(keep) != before or any(a is not b for a, b in zip(keep, rows)):
            _write_jsonl(queue / OUTBOX_REL, keep)
        return {"before": before, "after": len(keep)}


HEADER_MISS_RE = re.compile(
    r"header not found|missing header|no exact header|unknown header|field with no exact header",
    re.I,
)
TRANSIENT_FLUSH_RE = re.compile(
    r"exit -15|exit -9|timed?\s*out|TimeoutExpired|no result|SIGTERM|SIGKILL|HTTP_429",
    re.I,
)
ALERT_HEADER = "GSYNC"


def header_mismatch_reason(res, op=None):
    """Return a reason string when a flush result reports a renamed or missing header."""
    res = res or {}
    detail = str(res.get("detail") or "")
    headers = res.get("headers")
    required = []
    if op:
        for name in (op.get("field"), None if op.get("key_header") == "row number" else op.get("key_header")):
            if name:
                required.append(str(name))
        for name in op.get("fields") or []:
            if name:
                required.append(str(name))
    if headers:  # [] means 'not reported' (the strict schema forces the key); only a real row 1 counts
        have = {str(h).strip() for h in headers}
        # 'Done at' and 'Done at (ET)' are the same Board column.
        if "Done at (ET)" in have:
            have.add("Done at")
        if "Done at" in have:
            have.add("Done at (ET)")
        if "Why (evidence)" in have:
            have.add("Evidence")
        if "Evidence" in have:
            have.add("Why (evidence)")
        required = [alias_tasks_field(h) if str(h) == "Evidence" or alias_tasks_field(h) else h for h in required]
        # Compare both the live name and the alias so un-normalized ops still match.
        missing = [h for h in required if h not in have and alias_tasks_field(h) not in have]
        if missing:
            return "header mismatch: missing " + ", ".join(missing) + "; row1=" + ", ".join(str(h) for h in headers)
    if HEADER_MISS_RE.search(detail):
        return "header mismatch: " + detail[:160]
    return ""


def _raise_header_alert(queue, reason, now=None, log=None, alert_fn=None):
    queue = Path(queue)
    state = load_state(queue)
    state["header_mismatch"] = reason
    state["header_mismatch_ts"] = now_ts(now)
    save_state(queue, state)
    if log:
        log("watchdog", "google-outbox-header", reason)
    _event(queue, "google-outbox-header", reason)
    if alert_fn:
        alert_fn(queue, ALERT_KIND, reason)
        return
    try:
        import raise_alert
        raise_alert.raise_alert(Path(queue), ALERT_KIND, reason, send_imsg=False)
    except Exception:
        (Path(queue) / f"ALERT-{ALERT_KIND}.flag").write_text(stamp(now) + chr(10) + reason + chr(10))
        (Path(queue) / f"ALERT-{ALERT_KIND}.txt").write_text(stamp(now) + " ET ALERT " + ALERT_KIND + chr(10) + reason + chr(10))


FLUSH_RUN_LOCK_REL = "dispatch/google-outbox-flush.lock"



# Board Tasks flush scope (Nov 28 2026): only IDs already on the live tab, or new
# IDs inside an owner's reserved block (plus the unique out-of-block exceptions).
# Historical keys stay pending for the paced append. T-22300 stays parked.
BOARD_OWNER_BLOCKS = (
    (22000, 22099),  # Products
    (22100, 22199),  # Jobs
    (22200, 22299),  # Launch Lead
    (22300, 22399),  # Chief of Staff
    (22400, 22499),  # Content Engine
    (22500, 22599),  # Instinct
    (22600, 22699),  # Dots
    # Mini Board counter (state/board-id/counter is in the 227xx series).
    # Do not use an open upper bound: Mini ticket-folder IDs (T-99484...) are
    # historical keys and stay pending for the paced append.
    (22700, 22999),  # Mini counter
)
# MO-29 (Dec 4 2026): current Mini ticket IDs are 24 digits (Nov 27-29), 26 digits (Nov 29-Dec 3) and
# 30 digits (since Dec 3) after "T-". Pinning exactly 26 treated the 24- and 30-digit tickets as
# "historical" and parked their rows. Shorter (14-22 digit, Nov 26-27) folder IDs stay historical.
MINI_TASK_ID_RE = re.compile(r"^T-994841232299\d{12,}$")
PARKED_BOARD_IDS = frozenset({"T-22300"})
OOB_IDS_REL = "state/board-id/out-of-block-20261128.tsv"
LIVE_IDS_JSON_REL = "state/board-tasks-live-ids.json"
LIVE_IDS_TXT_REL = "state/board-task-ids-latest.txt"


def parse_ticket_num(ident):
    m = re.fullmatch(r"T-(\d+)", str(ident or "").strip())
    return int(m.group(1)) if m else None


def in_owner_block(ident):
    n = parse_ticket_num(ident)
    if n is None:
        return False
    return any(lo <= n <= hi for lo, hi in BOARD_OWNER_BLOCKS)


def load_out_of_block_ids(queue):
    path = Path(queue) / OOB_IDS_REL
    ids = set()
    if not path.exists():
        return ids
    for i, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines()):
        if not line.strip() or (i == 0 and line.lower().startswith("id")):
            continue
        ident = line.split("\t", 1)[0].strip()
        if ident.startswith("T-"):
            ids.add(ident)
    return ids


def load_live_task_ids(queue):
    """IDs already on the live Tasks tab. Empty means 'unknown': flush no Tasks keyed ops."""
    ids = set()
    q = Path(queue)
    js = q / LIVE_IDS_JSON_REL
    if js.exists():
        try:
            data = json.loads(js.read_text(encoding="utf-8"))
            for ident in data.get("ids") or []:
                ident = str(ident).strip()
                if ident.startswith("T-"):
                    ids.add(ident)
        except (OSError, ValueError):
            pass
    txt = q / LIVE_IDS_TXT_REL
    if txt.exists():
        for line in txt.read_text(encoding="utf-8", errors="replace").splitlines():
            ident = line.strip().split()[0] if line.strip() else ""
            if ident.startswith("T-"):
                ids.add(ident)
    return ids


def board_id_flush_allowed(ident, live_ids, oob_ids):
    ident = str(ident or "").strip()
    if not ident or ident in PARKED_BOARD_IDS:
        return False
    if ident in live_ids:
        return True
    if ident in oob_ids:
        return True
    # New Mini task folder IDs must get a first keyed row. The writer only
    # appends after the last non-empty ID and reads the result back.
    if MINI_TASK_ID_RE.fullmatch(ident):
        return True
    # New ID inside an owner block (not already on the tab, not historical).
    if in_owner_block(ident) and ident not in live_ids:
        return True
    return False


def partition_board_task_rows(op, live_ids, oob_ids):
    """Split a Tasks keyed op into (allowed_rows, deferred_rows). Dedupes by ID (last wins)."""
    if op.get("spreadsheet_id") != BOARD_ID or (op.get("tab") or "Tasks") != "Tasks":
        return None, None  # not in scope of this filter
    if op.get("kind") == "sheet_values":
        return None, None  # range ops are refused on Tasks by the writer anyway
    if op.get("kind") == "sheet_update_by_key":
        ident = op.get("row_key")
        if board_id_flush_allowed(ident, live_ids, oob_ids):
            return "single-allow", None
        return None, "single-defer"
    if op.get("kind") != "sheet_bulk_update_by_key":
        return None, None
    by_id = {}
    deferred = []
    seen_allowed = set()
    for r in op.get("rows") or []:
        if not r:
            continue
        ident = str(r[0] or "").strip()
        if board_id_flush_allowed(ident, live_ids, oob_ids):
            by_id[ident] = r  # last row for an ID wins
        else:
            deferred.append(r)
    allowed = list(by_id.values())
    # If a later deferred row had the same ID as an allowed one, it is not in by_id.
    return allowed, deferred


def flush(queue=QUEUE_DEFAULT, runner=None, now=None, force=False, log=None, only_source=None):
    """One flush at a time. Nov 21 2026: with retry/backlog intervals shorter than a flush, the
    watchdog (and a manual --force) started second and third codex Google runs while one was still
    working; the overlapping runs died with exit -15 and could write the same op twice. A
    non-blocking flock held for the whole flush makes overlapping callers return 'busy'.

    only_source: if set, send only pending ops whose `source` equals this string.
    Other ops stay pending. Use this to flush apply_receipt_reconcile.py Jobs Sheet
    M/N/O writes without draining the rest of the outbox.
    """
    lock_path = Path(queue) / FLUSH_RUN_LOCK_REL
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = lock_path.open("a")
    try:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return {"action": "busy", "pending": len(pending(Path(queue)))}
        return _flush_locked(queue, runner, now, force, log, only_source=only_source)
    finally:
        try:
            fcntl.flock(fh, fcntl.LOCK_UN)
        except OSError:
            pass
        fh.close()


BOARD_HOLD_REL = "state/BOARD_WRITES_HOLD"


def board_writes_held(queue):
    """Nov 27 2026: the Tasks tab was found wiped (row1=Evidence from Nov 26 22:17 ET). While this flag
    exists, bulk and range Board writes stay queued. Keyed single-cell updates (sheet_update_by_key),
    keyed-batch ops, and keyed append-only rows for new Mini ticket IDs may flush with read-back."""
    return (Path(queue) / BOARD_HOLD_REL).exists()


def is_keyed_single_row_op(op):
    """True only for a one-cell update matched by key_header / row_key / field.

    1-row sheet_bulk_update_by_key is excluded: coalesced bulks can be column-misaligned.
    An empty value is allowed (clearing one cell).
    """
    return (op.get("kind") == "sheet_update_by_key"
            and bool(str(op.get("row_key") or "").strip())
            and bool(str(op.get("field") or "").strip())
            and bool(str(op.get("key_header") or "").strip()))


KEYED_BATCH_PREFIX = "keyed-batch:"
KEYED_BATCH_ROWS = int(os.environ.get("GOOGLE_OUTBOX_KEYED_BATCH_ROWS", "15"))


def is_keyed_batch_op(op):
    """Dec 1 2026: a Board Tasks bulk built BY CONSTRUCTION from keyed cells (one row per ID, values
    aligned to an explicit field list). Blank cells are skipped by the writer, so it never clears or
    shifts a row. Old coalesced bulks (possibly misaligned) never carry this flag."""
    if not (op.get("kind") == "sheet_bulk_update_by_key" and op.get("keyed_batch") is True
            and str(op.get("key") or "").startswith(KEYED_BATCH_PREFIX)
            and op.get("spreadsheet_id") == BOARD_ID and (op.get("tab") or "Tasks") == "Tasks"
            and (op.get("key_header") or "ID") == "ID"):
        return False
    fields = list(op.get("fields") or [])
    rows = op.get("rows") or []
    if not fields or not rows or "ID" in fields:
        return False
    return all(r and len(r) == len(fields) + 1 and re.match(r"^T-\d+$", str(r[0]).strip()) for r in rows)


def board_op_allowed_under_hold(op):
    """Under BOARD_WRITES_HOLD, only keyed single-cell updates and keyed-batch ops may flush."""
    if op.get("spreadsheet_id") != BOARD_ID:
        return True
    return is_keyed_single_row_op(op) or is_keyed_batch_op(op)


KEYED_BATCH_ID_RE = re.compile(r"^T-\d+$")  # must match is_keyed_batch_op()
# MO-29 (Dec 4 2026): every Board Tasks keyed write carries this guard. The writer then only fills empty
# cells (or appends new rows); a non-empty cell may change only for a forward Status move, and Done is
# terminal. Proper Titles, Agent names and Sent-to-agent times on existing rows are never replaced.
BOARD_GUARD = "fill-blank"


def is_board_tasks_op(op):
    return (op.get("spreadsheet_id") == BOARD_ID and (op.get("tab") or "Tasks") == "Tasks"
            and (op.get("key_header") or "ID") == "ID"
            and op.get("kind") in ("sheet_bulk_update_by_key", "sheet_update_by_key"))


def is_board_tasks_bulk(op):
    return (is_board_tasks_op(op) and op.get("kind") == "sheet_bulk_update_by_key"
            and not str(op.get("key") or "").startswith(("keyed-batch", "board-sync:"))
            and not op.get("keyed_batch")
            and not op.get("version_field") and not op.get("expect_versions"))  # versioned upserts guard themselves


def explode_board_bulk(op):
    """MO-29: one Board Tasks bulk -> (keyed singles for every non-empty aligned cell, misaligned rows)."""
    import board_outbox_catchup as _c  # lazy: that module imports this one
    fields = list(op.get("fields") or [])
    singles, bad = [], []
    for r in op.get("rows") or []:
        if not r:
            continue
        if not (len(r) == len(fields) + 1 and _c.row_aligned(["T-0"] + list(r[1:]), fields)):
            bad.append(r)
            continue
        for f, v in zip(fields, r[1:]):
            if str(v if v is not None else "").strip():
                singles.append({"kind": "sheet_update_by_key", "spreadsheet_id": BOARD_ID, "tab": "Tasks",
                                "key_header": "ID", "row_key": str(r[0]).strip(), "field": alias_tasks_field(f),
                                "value": v, "queued_at": float(op.get("queued_at") or 0),
                                "first_enqueued_at": float(op.get("first_enqueued_at") or op.get("queued_at") or 0),
                                "key": f"board:{str(r[0]).strip()}:{alias_tasks_field(f)}",
                                "source": _source_base(op.get("source")), "attempts": 0, "guard": BOARD_GUARD})
                singles[-1]["id"] = hashlib.sha1(f"{op.get('id')}:{singles[-1]['key']}".encode()).hexdigest()[:10]
    return singles, bad


def split_keyed_singles(singles):
    """MO-29: (packable, bad). Only allocator-style IDs (T-<digits>) may enter a keyed batch."""
    good, bad = [], []
    for op in singles:
        (good if KEYED_BATCH_ID_RE.match(str(op.get("row_key") or "").strip()) else bad).append(op)
    return good, bad


def pack_keyed_batches(singles, rows_per_op=None, now=None):
    """Pack Board Tasks keyed singles (non-empty values) into keyed-batch ops; later queued wins."""
    rows_per_op = rows_per_op or KEYED_BATCH_ROWS
    singles, _bad = split_keyed_singles(singles)  # MO-29: a bad ID must never poison a batch
    cells = {}
    for op in sorted(singles, key=lambda o: float(o.get("queued_at") or 0)):
        cells[(str(op["row_key"]).strip(), op["field"])] = (op["value"], float(op.get("queued_at") or 0))
    by_id = {}
    for (tid, f), (v, ts) in cells.items():
        d = by_id.setdefault(tid, {"cells": {}, "ts": ts})
        d["cells"][f] = v
        d["ts"] = min(d["ts"], ts)
    ids = sorted(by_id, key=lambda t: by_id[t]["ts"])
    out = []
    for n in range(0, len(ids), rows_per_op):
        chunk = ids[n:n + rows_per_op]
        fields = []
        for tid in chunk:
            for f in by_id[tid]["cells"]:
                if f not in fields:
                    fields.append(f)
        rows = [[tid] + [by_id[tid]["cells"].get(f, "") for f in fields] for tid in chunk]
        sig = hashlib.sha1(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:10]
        out.append({"kind": "sheet_bulk_update_by_key", "spreadsheet_id": BOARD_ID, "tab": "Tasks",
                    "key_header": "ID", "fields": fields, "rows": rows, "keyed_batch": True,
                    "key": KEYED_BATCH_PREFIX + sig, "id": sig, "source": "pending-board-update.tsv (keyed-batch)",
                    "guard": BOARD_GUARD,
                    "queued_at": min(by_id[t]["ts"] for t in chunk),
                    "first_enqueued_at": min(
                        float(op.get("first_enqueued_at") or op.get("queued_at") or 0)
                        for op in singles if str(op.get("row_key") or "").strip() in chunk
                    ), "attempts": 0})
    return out


def _live_keyed_batch(op):
    return (str(op.get("key") or "").startswith(KEYED_BATCH_PREFIX) and not op.get("quarantined_at")
            and int(op.get("attempts") or 0) < MAX_ATTEMPTS)


def keyed_batch_cells(ops):
    """(ID, field, value) for every non-empty cell already queued in a live keyed-batch op."""
    out = set()
    for op in ops:
        if not _live_keyed_batch(op):
            continue
        fields = op.get("fields") or []
        for r in op.get("rows") or []:
            for f, v in zip(fields, r[1:]):
                if str(v or "").strip():
                    out.add((str(r[0]).strip(), f, str(v).strip()))
    return out


def dedupe_keyed_batches(ops):
    """Blank a cell in a later live keyed-batch op when an earlier one already carries the same (ID, field,
    value); drop rows and ops left with no values. Different values are kept (the guard decides on landing).
    Order and every other op are untouched."""
    seen, out = set(), []
    for op in ops:
        if not _live_keyed_batch(op):
            out.append(op)
            continue
        fields = op.get("fields") or []
        rows, changed = [], False
        for r in op.get("rows") or []:
            tid = str(r[0]).strip() if r else ""
            nr = [r[0]] if r else []
            for f, v in zip(fields, r[1:]):
                c = (tid, f, str(v or "").strip())
                if c[2] and c in seen:
                    nr.append(""); changed = True
                else:
                    nr.append(v)
                    if c[2]:
                        seen.add(c)
            if any(str(v or "").strip() for v in nr[1:]):
                rows.append(nr)
            else:
                changed = True
        if not changed:
            out.append(op)
        elif rows:
            out.append(dict(op, rows=rows))
    return out


def strip_ids_from_board_bulk_ops(ops, ids):
    """Drop landed task IDs from held Board bulk ops so a later hold lift cannot overwrite them."""
    drop = {str(i).strip() for i in ids if str(i).strip()}
    if not drop:
        return list(ops)
    out = []
    for op in ops:
        if (op.get("spreadsheet_id") == BOARD_ID
                and op.get("kind") == "sheet_bulk_update_by_key"
                and (op.get("tab") or "Tasks") == "Tasks"
                and not str(op.get("key") or "").startswith("keyed-batch")):
            rows = [r for r in (op.get("rows") or []) if r and str(r[0]).strip() not in drop]
            if not rows:
                continue
            if len(rows) != len(op.get("rows") or []):
                op = dict(op, rows=rows)
        out.append(op)
    return out


def _flush_locked(queue=QUEUE_DEFAULT, runner=None, now=None, force=False, log=None, only_source=None):
    queue = Path(queue)
    rows = pending(queue)
    live_ids = load_live_task_ids(queue)
    oob_ids = load_out_of_block_ids(queue)
    scoped_residuals = {}  # original op id -> residual op (historical / parked / out-of-scope rows)
    scoped_eligible = 0
    if not rows:
        return {"action": "empty"}
    state = load_state(queue)
    last = float(state.get("last_flush_ts") or 0)
    if state.get("last_flush_error"):
        interval = FLUSH_RETRY_SEC
    elif state.get("backlog_pending"):
        interval = BACKLOG_SEC  # a backlog must drain at minutes, not one chunk per 30 minutes
    else:
        interval = MIN_INTERVAL_SEC
    if not force and now_ts(now) - last < interval:
        return {"action": "wait", "pending": len(rows), "next_in_sec": int(interval - (now_ts(now) - last))}
    coalesce_pending(queue, now=now)
    rows = pending(queue)
    # Adaptive chunking: a big mixed batch was SIGTERMed (exit -15) mid-run while the same ops sent
    # one at a time succeed. Halve after a transient failure, double after a success.
    use_code = runner is None and backend() != "codex"
    if runner is None and not use_code:
        blocked, why = codex_quota_blocked(queue)
        if blocked:  # never launch into a known quota failure
            return {"action": "deferred", "pending": len(rows), "reason": why}
    batch_cap = max(1, min(MAX_OPS, int(state.get("batch_cap") or MAX_OPS)))
    # R3 (Nov 23 2026): the code backend used to reset batch_cap to MAX_OPS every flush, so a timeout never
    # bisected the batch, poison quarantine (solo batches only) never engaged, and the same 3 to 8 ops timed
    # out at 900 s for six hours with attempts never rising. Both backends now honor the halved cap.
    fresh_q = [op for op in rows if int(op.get("attempts") or 0) >= MAX_ATTEMPTS and not op.get("quarantined_at")]
    if fresh_q:  # t1169u: exhausted ops stay pending (loud, never dropped) but are parked: logged once,
        with _Lock(queue):  # never selected, and never merged with new rows by coalesce_pending.
            ids = {op["id"] for op in fresh_q}
            for op in fresh_q:
                quarantine(queue, op, f"failed {op.get('attempts')}x: {op.get('last_error') or ''}", now=now)
            _write_jsonl(queue / OUTBOX_REL, [dict(op, quarantined_at=stamp(now)) if op.get("id") in ids else op
                                              for op in pending(queue)])
        rows = pending(queue)
    batch, total = [], 0
    def _eligible(op):
        return not (int(op.get("attempts") or 0) >= MAX_ATTEMPTS
                    or (use_code and op.get("kind") not in CODE_KINDS)
                    or (int(op.get("sig_fails") or 0) >= POISON_AFTER
                        and now_ts(now) - float(op.get("sig_fail_ts") or 0) < POISON_QUARANTINE_SEC))
    board_hold = board_writes_held(queue)
    small_turn, saw_oversize, skipped_oversize = bool(state.get("oversize_small_turn")), False, None
    receipt_review_ok = (queue / "state" / "APPLY_RECEIPT_REVIEW_APPROVED").is_file()
    for op in promote_starved(sorted(rows, key=op_sort_key), now_ts(now), _eligible):
        if board_hold and not board_op_allowed_under_hold(op):
            continue  # hold: keyed single-cell Board updates may flush; bulk/range stay queued
        if only_source and _source_base(op.get("source")) != only_source:
            continue  # scoped flush: leave unrelated outbox ops pending
        if op.get("source") == "apply_receipt_reconcile.py" and not receipt_review_ok:
            continue  # Jobs must approve apply-reconcile-review before M/N/O flushes
        if int(op.get("attempts") or 0) >= MAX_ATTEMPTS:
            continue
        if not force and float(op.get("retry_after") or 0) > now_ts(now):
            continue  # per-op backoff (a manual --force retries now)
        if use_code and op.get("kind") not in CODE_KINDS:
            continue  # doc_append stays queued for a capable backend; never burned against the code writer
        if int(op.get("sig_fails") or 0) >= POISON_AFTER and now_ts(now) - float(op.get("sig_fail_ts") or 0) < POISON_QUARANTINE_SEC:
            continue  # killed or timed out alone repeatedly (either backend): let the rest drain, retry it later
        c = cells(op)
        capc = CODE_MAX_CELLS if use_code else MAX_CELLS
        if c > capc:
            # MO-29 (Dec 4 2026): a 1,200-cell proof-sheet range sorts first (priority prefix) and used to fill
            # every flush alone (writer budget spent on it, 'deferred' with progress). Oversize ops now take
            # every other flush; on the other turn small ops (keyed batches) fill the batch. Read-back unchanged.
            saw_oversize = True
            if small_turn:
                skipped_oversize = skipped_oversize or op
                continue
        # 1123-2100: the code writer pastes row by row; cap a code batch by cells so one call fits the 180 s timeout.
        if batch and len(batch) >= batch_cap:
            break
        if batch and total + c > capc:
            continue  # MO-29: skip what does not fit instead of stopping, so smaller ops still fill the batch
        # Scope Board Tasks keyed ops only when a live-ids file is present (production flush).
        # Isolated tests have no such file and must keep their existing behaviour.
        scope_on = (queue / LIVE_IDS_JSON_REL).exists() or (queue / LIVE_IDS_TXT_REL).exists()
        if scope_on:
            # Under the hold, a keyed single-cell upsert may land even for a historical Mini
            # ID that is not in live_ids (append if the row is absent). Bulk still defers.
            if board_hold and (is_keyed_single_row_op(op) or is_keyed_batch_op(op)):
                scoped_eligible += 1
                allowed, deferred = None, None
            else:
                allowed, deferred = partition_board_task_rows(op, live_ids, oob_ids)
            if allowed is None and deferred is None:
                pass  # not a Tasks keyed op, or hold-allowed keyed single
            elif allowed == "single-allow":
                scoped_eligible += 1
            elif deferred == "single-defer":
                continue  # leave the whole op pending for the paced append
            elif not allowed:
                continue  # bulk op with no in-scope IDs
            else:
                scoped_eligible += 1
                if deferred:
                    residual = dict(op, rows=deferred, key=str(op.get("key") or "") + ":historical",
                                    id=hashlib.sha1((str(op.get("id") or "") + ":historical").encode()).hexdigest()[:10])
                    scoped_residuals[op["id"]] = residual
                op = dict(op, rows=allowed)
                c = cells(op)
        if is_board_tasks_op(op) and not op.get("allow_overwrite") and not op.get("guard"):
            # MO-29: every Board Tasks write is guarded. sheet_sync rows own their state ('protect': real changes
            # land, protected cells do not); everything else only fills blanks.
            op = dict(op, guard="protect" if str(op.get("key") or "").startswith("board-sync:") else BOARD_GUARD)
        batch.append(op)
        total += c
    if not batch and skipped_oversize is not None:
        batch, total = [skipped_oversize], cells(skipped_oversize)  # nothing small to send: do not waste the turn
    if saw_oversize:
        state["oversize_small_turn"] = not small_turn
    state["last_flush_ts"] = now_ts(now)
    save_state(queue, state)
    if not batch:
        return {"action": "all-failed", "pending": len(rows), "scoped_eligible": 0, "sent": 0, "done": 0, "failed": 0}
    prompt = build_prompt(batch)
    error = ""
    try:
        raw = runner(prompt) if runner else (run_code(batch, queue) if use_code else run_codex(prompt, queue))
        results = _parse_results(raw)
    except Exception as exc:  # fail closed: nothing marked done
        results, error = {}, f"{type(exc).__name__}: {str(exc)[:160]}"
    transient = bool(error and TRANSIENT_FLUSH_RE.search(error))
    done, failed = [], []
    header_reasons = []
    with _Lock(queue):
        current = pending(queue)
        by_id = {op["id"]: op for op in batch}
        keep = []
        for op in current:
            res = results.get(op.get("id"))
            mismatch = header_mismatch_reason(res, op) if res else ""
            if mismatch:
                header_reasons.append(mismatch)
                # A renamed or missing header is a hard failure, never a success.
                if res is not None:
                    res = dict(res, ok=False, detail=mismatch)
            bad_cells = (res or {}).get("bad_cells") or []
            if (res or {}).get("status_regress_dropped"):  # t1287u: stale Status writes the writer refused to regress
                for d in res["status_regress_dropped"][:10]:
                    _event(queue, "google-outbox-status-regress-dropped",
                           f"{op.get('key')} row {d.get('rn')} kept {d.get('cur')!r}, dropped stale {d.get('want')!r}")
            if (op.get("id") in by_id and res and not result_ok(res, op) and bad_cells
                    and op.get("kind") == "sheet_bulk_update_by_key" and int(res.get("landed_cells") or 0) > 0):
                # Partial landing: the op is done; only the rejected rows/fields retry (then quarantine).
                bad_keys = {}
                for b in bad_cells:
                    bad_keys.setdefault(str(b.get("row_key")), set()).add(str(b.get("field")))
                fields = list(op.get("fields") or [])
                rrows = []
                for r in op.get("rows") or []:
                    if r and str(r[0]) in bad_keys:
                        rrows.append([r[0]] + [v if f in bad_keys[str(r[0])] else "" for f, v in zip(fields, r[1:])])
                att = int(op.get("attempts") or 0) + 1
                if rrows:
                    residual = dict(op, rows=rrows, key=f"{op.get('key')}:residual", attempts=att,
                                    id=hashlib.sha1(f"{op.get('id')}:residual:{att}".encode()).hexdigest()[:10],
                                    last_error=str(res.get("detail"))[:160], retry_after=now_ts(now) + RETRY_BASE_SEC * 2 ** (att - 1))
                    if att >= MAX_ATTEMPTS:
                        quarantine(queue, residual, f"rejected cells: {json.dumps(bad_cells[:5])[:160]}", now=now)
                        residual["quarantined_at"] = stamp(now)
                    keep.append(residual)
                res = dict(res, ok=True, detail=f"partial: {res.get('landed_cells')} landed, {len(bad_cells)} cells split out")
            if op.get("id") in by_id and result_ok(res, op):
                sent = by_id[op["id"]]  # sliced in-scope rows, not the original full op
                done.append(sent)
                _append_jsonl(queue / DONE_REL, dict(sent, done_at=stamp(now), detail=str(res.get("detail", ""))[:120],
                                                    read_back=res.get("read_back")))
                _apply_on_done(queue, sent)
                residual = scoped_residuals.get(op.get("id"))
                if residual:
                    keep.append(residual)
                continue
            if op.get("id") in by_id:
                err = (str(res.get("detail")) if res else (error or "no result for op"))[:160]
                attempts = int(op.get("attempts") or 0)
                # SIGTERM / timeout / empty result is not a Google write failure; keep the op
                # retryable and do not burn MAX_ATTEMPTS.
                deferred = bool(res) and str(res.get("detail") or "").startswith("deferred")
                if not (transient or mismatch or deferred):
                    attempts += 1
                op = dict(op, attempts=attempts, last_error="" if deferred else err)
                if attempts and not deferred:
                    op["retry_after"] = now_ts(now) + RETRY_BASE_SEC * 2 ** (attempts - 1)
                if transient and len(batch) == 1:
                    # Nov 21 2026: one op whose write kills codex every time (exit -15) sat first in the
                    # sort and blocked 70+ others. Count solo signal deaths; quarantine after POISON_AFTER.
                    op["sig_fails"] = int(op.get("sig_fails") or 0) + 1
                    op["sig_fail_ts"] = now_ts(now)
                failed.append(op)
            keep.append(op)
        landed_keys = {str(op.get("row_key") or "").strip()
                       for op in done
                       if is_keyed_single_row_op(op) and op.get("spreadsheet_id") == BOARD_ID}
        landed_keys |= {str(r[0]).strip() for op in done if is_keyed_batch_op(op)
                        for r in (op.get("rows") or []) if r}
        if landed_keys:
            keep = strip_ids_from_board_bulk_ops(keep, landed_keys)
        _write_jsonl(queue / OUTBOX_REL, keep)
    st = load_state(queue)
    # A flush that writes nothing must not look like success. That used to clear
    # backlog_pending and impose the 30 minute interval while tens of ops waited
    # (sent=8 done=0 failed=0 when ids changed mid-flush).
    st["backlog_pending"] = bool(keep)
    if transient:
        st["batch_cap"] = max(1, min(batch_cap, len(batch)) // 2)  # R3: bisect the batch that actually failed
    elif done and not error:
        st["batch_cap"] = min(MAX_OPS, batch_cap * 2)
    st["last_flush_error"] = 0 if done and not failed and not error else (error or "op-failed")
    if done and not failed and not error:
        st.pop("last_flush_error", None)
        st["last_success_ts"] = now_ts(now)
    if header_reasons:
        st["header_mismatch"] = header_reasons[0]
        st["header_mismatch_ts"] = now_ts(now)
    elif done and not header_reasons:
        st.pop("header_mismatch", None)
        st.pop("header_mismatch_ts", None)
    save_state(queue, st)
    if header_reasons:
        _raise_header_alert(queue, header_reasons[0], now=now, log=log)
    reconciled = reconcile_quarantined(queue, succeeded_ops=done, now=now, check=False) if done else 0
    if reconciled:
        keep = pending(queue)
    summary = {"action": "flushed", "sent": len(batch), "done": len(done), "failed": len(failed),
               "reconciled": reconciled, "pending": len(keep), "error": error,
               "scoped_eligible": scoped_eligible,
               "scoped_residuals": len(scoped_residuals),
               "header_mismatch": header_reasons[0] if header_reasons else ""}
    _event(queue, "google-outbox-flush", f"sent={len(batch)} done={len(done)} failed={len(failed)} pending={len(keep)} {error}".strip())
    check_alerts(queue, now=now, log=log)
    return summary


def _event(queue, event, detail):
    try:
        with (Path(queue) / "events.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp()}\twatchdog\t{event}\t{detail}\n")
    except OSError:
        pass


def check_alerts(queue=QUEUE_DEFAULT, now=None, log=None, alert_fn=None, clear_fn=None):
    all_rows = pending(queue)
    rows, policy_deferred = alert_pending_rows(queue, all_rows)
    # Existing unit tests and callers may pass an isolated queue without loading
    # IDs. In that case the policy scope is unknown, so preserve prior alert behavior.
    if not ((Path(queue) / LIVE_IDS_JSON_REL).exists() or (Path(queue) / LIVE_IDS_TXT_REL).exists()):
        rows, policy_deferred = all_rows, 0
    st = load_state(queue)
    if st.get("header_mismatch"):
        reason = str(st.get("header_mismatch"))
        try:
            if alert_fn:
                alert_fn(queue, ALERT_KIND, reason)
            else:
                import raise_alert
                raise_alert.raise_alert(Path(queue), ALERT_KIND, reason, send_imsg=False)
        except Exception:
            (Path(queue) / f"ALERT-{ALERT_KIND}.flag").write_text(stamp(now) + chr(10) + reason + chr(10))
        return {"alert": True, "reason": reason, "header_mismatch": True}
    worst = max((int(r.get("attempts") or 0) for r in rows), default=0)
    oldest = min((float(r.get("queued_at") or now_ts(now)) for r in rows), default=None)
    age_min = (now_ts(now) - oldest) / 60.0 if oldest else 0.0
    last_ok = float(st.get("last_success_ts") or 0)
    since_ok_min = (now_ts(now) - last_ok) / 60.0
    # Stale means nothing has landed for STALE_MIN while work waits, so a long backfill that
    # keeps landing batches every 30 minutes does not alert.
    if rows and (worst >= MAX_ATTEMPTS or (age_min >= STALE_MIN and since_ok_min >= STALE_MIN)):
        parked = sum(1 for r in rows if int(r.get("attempts") or 0) >= MAX_ATTEMPTS)
        reason = (f"Google writes are not landing: {len(rows)} pending ({parked} parked, see {QUARANTINE_REL}), "
                  f"{policy_deferred} policy-deferred, oldest {age_min:.0f} min, "
                  f"max attempts {worst}. Last error: {(rows[0].get('last_error') or 'none')[:120]}")
        try:
            if alert_fn:
                alert_fn(queue, ALERT_KIND, reason)
            else:
                import raise_alert
                raise_alert.raise_alert(Path(queue), ALERT_KIND, reason, send_imsg=False)  # Chief of Staff flag, not a text to Rodney
        except Exception:
            (Path(queue) / f"ALERT-{ALERT_KIND}.flag").write_text(f"{stamp(now)}\n{reason}\n")
        return {"alert": True, "reason": reason, "pending": len(rows), "policy_deferred": policy_deferred}
    if not rows and policy_deferred == 0 and (Path(queue) / f"ALERT-{ALERT_KIND}.flag").exists():
        try:
            if clear_fn:
                clear_fn(queue, ALERT_KIND)
            else:
                import raise_alert
                raise_alert.clear_alert(Path(queue), ALERT_KIND)
        except Exception:
            pass
    if not rows and policy_deferred:
        return {"alert": False, "pending": 0, "policy_deferred": policy_deferred}
    return {"alert": False, "pending": len(rows), "policy_deferred": policy_deferred}


def alert_pending_rows(queue, rows):
    """Exclude policy-held Board Tasks ops from failure counts, but report them."""
    q = Path(queue)
    live = load_live_task_ids(q)
    oob = load_out_of_block_ids(q)
    deferred = 0
    counted = []
    for op in rows:
        allowed, residual = partition_board_task_rows(op, live, oob)
        if residual == "single-defer" or (allowed == [] and residual):
            deferred += 1
        elif isinstance(residual, list) and residual:
            # A mixed bulk contains both actionable and policy-deferred rows.
            deferred += len(residual)
            counted.append(op)
        else:
            counted.append(op)
    return counted, deferred


def spawn_detached_flush(args, argv):
    """Re-exec the flush in a new session so the caller (watchdog, launchd, a
    supervising shell) cannot SIGTERM it when the parent returns."""
    env = os.environ.copy()
    env["GOOGLE_OUTBOX_DETACHED"] = "1"
    raw = sys.argv[1:] if argv is None else list(argv)
    cmd = [sys.executable, str(Path(__file__).resolve()), *(a for a in raw if a != "--detach")]
    if "flush" not in cmd:
        cmd.append("flush")
    log = Path(args.queue) / "google-outbox.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    fh = open(log, "a")
    subprocess.Popen(
        cmd, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
        stdout=fh, stderr=fh, close_fds=True,
    )
    fh.close()
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["flush", "status", "check", "reconcile"])
    ap.add_argument("--queue", default=str(QUEUE_DEFAULT))
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--id", dest="reconcile_ids", action="append", default=[])
    ap.add_argument("--detach", action="store_true",
                    help="fork into a new session so launchd's cleanup of the caller does not kill the flush")
    args = ap.parse_args(argv)
    if args.detach and args.cmd == "flush" and os.environ.get("GOOGLE_OUTBOX_DETACHED") != "1":
        return spawn_detached_flush(args, argv)
    q = Path(args.queue)
    drained = 0
    if args.cmd == "flush":
        try:
            drained = drain_board_pending(q)
            swept = None
            if os.environ.get("BOARD_SWEEP", "1") == "1":
                # Dec 4 2026: every ticket create and status change must produce a Board op, whichever
                # lane ran it (only the claude lane staged its own). Stage first, drain right after.
                try:
                    sys.path.insert(0, str(Path(__file__).resolve().parent))
                    import board_task_update as _btu
                    swept = _btu.sweep(q)
                except Exception as exc:
                    swept = f"error {type(exc).__name__}"
                    _event(q, "board-sweep-error", f"{type(exc).__name__}: {str(exc)[:160]}")
            if os.environ.get("GOOGLE_OUTBOX_TASK_DRAIN", "1") == "1":
                drained = {"central": drained, "swept": swept, "tasks": drain_task_pending(q)}
        except Exception as exc:  # never block the flush on the Board drain
            drained = f"error {type(exc).__name__}"
    if args.cmd == "status":
        rows = pending(q)
        print(json.dumps({"pending": len(rows), "keys": [r.get("key") for r in rows][:20],
                          "state": {k: v for k, v in load_state(q).items() if k == "last_flush_ts"}}, indent=1))
        return 0
    if args.cmd == "check":
        print(json.dumps(check_alerts(q)))
        return 0
    if args.cmd == "reconcile":
        n = reconcile_quarantined(q, force_ids=args.reconcile_ids)
        print(json.dumps({"reconciled": n, "pending": len(pending(q))}))
        return 0
    out = flush(q, force=args.force)
    out["board_rows_queued"] = drained
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
