#!/usr/bin/env python3
"""Enqueue Task Board field updates for a lane job.

Appends rows to <queue>/pending-board-update.tsv and, when the task lives
under $HOME/T-*, also <task>/pending-board-update.tsv. The existing
google_outbox drain turns those rows into sheet_update_by_key ops.

Never writes a local file path into Result / PR link. Never prints secrets.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
HEADER = "task_id\tsheet\ttab\trow_or_key\tfield\tvalue\trecorded_at_et"
RESULT_FIELD = "Result / PR link"
PATHISH = re.compile(r"(^|[\s=])(/Users/|/home/|~/|file://)")
PR_URL = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/\d+")
ID_RE = re.compile(r"^(T-[A-Za-z0-9][A-Za-z0-9._-]*)")


def canonical_status(value: str) -> str:
    """Map free-text Status onto the Board list. 'Needs Rodney*' is Blocked, not a status."""
    v = str(value or "").strip()
    if not v:
        return v
    # Import at call time so tests can patch, and so this module stays import-light.
    from google_outbox import canon_board_status
    low = v.lower()
    if low in {"cancelled", "canceled"}:
        return "Canceled"  # Board dropdown spelling (rules/BOARD_STATUS_MAPPING.md)
    if low == "backlog":
        return "Backlog"
    return canon_board_status(v)


def now_et(now=None) -> str:
    when = now or dt.datetime.now(ET)
    if when.tzinfo is None:
        when = when.replace(tzinfo=ET)
    return when.astimezone(ET).strftime("%Y-%m-%d %H:%M:%S")


def task_id(folder: Path) -> str:
    name = folder.name
    m = ID_RE.match(name)
    if not m:
        return name
    ident = m.group(1)
    # T-12345-slug -> T-12345; keep T-RETEST-CODEX-linear style ids intact
    parts = ident.split("-")
    if len(parts) >= 2 and parts[1].isdigit():
        return f"T-{parts[1]}"
    return ident


def title_of(folder: Path) -> str:
    task = folder / "TASK.md"
    try:
        text = task.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    for raw in text.splitlines():
        line = raw.strip().lstrip("#").strip()
        if line:
            return line[:200]
    return folder.name


def is_slug_title(title: str, folder: Path) -> bool:
    """MO-29: a Title that is just the folder slug (T-123-some-words) is not a proper Title."""
    import re
    t = str(title or "").strip()
    return t == folder.name or bool(re.match(r"^T-\d+(-[a-z0-9]+)+$", t))


def result_status(folder: Path) -> str:
    try:
        first = (folder / "RESULT.md").read_text(encoding="utf-8", errors="replace").lstrip()
    except OSError:
        first = ""
    m = re.match(r"STATUS:\s*(\w+)", first)
    if not m:
        return "In Progress"
    token = m.group(1).upper()
    if token == "SUCCESS":
        return canonical_status("Done")
    if token == "FAILED":
        return canonical_status("Failed")  # Dec 4 2026: Failed is not Blocked (rules/BOARD_STATUS_MAPPING.md)
    if token == "BLOCKED" or token.startswith("NEEDS"):
        return canonical_status("Blocked")
    if token in {"CANCELLED", "CANCELED"}:
        return canonical_status("Cancelled")
    return canonical_status(m.group(1))


def result_value(folder: Path) -> str:
    try:
        text = (folder / "RESULT.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    urls = PR_URL.findall(text)
    if urls:
        # unique, keep order
        seen = []
        for u in urls:
            if u not in seen:
                seen.append(u)
        return ", ".join(seen[:3])
    # Short text summary: first non-STATUS, non-heading, non-path line
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("STATUS:"):
            continue
        if PATHISH.search(line) or line.startswith("/") or line.startswith("~/"):
            continue
        return line[:240]
    return ""


def append_rows(path: Path, rows: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = ""
    try:
        existing = path.read_text(encoding="utf-8")
    except OSError:
        existing = ""
    parts = []
    if not existing.strip():
        parts.append(HEADER + "\n")
    elif not existing.endswith("\n"):
        parts.append("\n")
    parts.append("".join(rows))
    with path.open("a", encoding="utf-8") as fh:
        if not existing.strip():
            fh.write(HEADER + "\n")
        elif not existing.endswith("\n"):
            fh.write("\n")
        fh.write("".join(rows))


def fields_for(event: str, folder: Path, lane: str, when: str) -> list[tuple[str, str]]:
    agent = {"claude": "Claude", "gemini": "Gemini", "headless": "Codex", "cloud": "Codex", "screen": "Codex",
             "browser": "Codex"}.get(lane, lane or "Claude")
    out: list[tuple[str, str]] = [
        ("Title", title_of(folder)),
        ("Agent", agent),
    ]
    if event == "start":
        out.extend([
            ("Status", canonical_status("In Progress")),
            ("Sent to agent", when),
        ])
    else:
        out.extend([
            ("Status", canonical_status(result_status(folder))),
            ("Done at (ET)", when),
        ])
        value = result_value(folder)
        if value:
            out.append((RESULT_FIELD, value))
    return out


def update(queue: Path, folder: Path, event: str, lane: str = "claude", now=None) -> list[str]:
    ident = task_id(folder)
    when = now_et(now)
    rows = []
    for field, value in fields_for(event, folder, lane.lower().strip(), when):
        # TSV: strip tabs/newlines in values
        clean = str(value).replace("\t", " ").replace("\n", " ").strip()
        rows.append(f"{ident}\tboard\tTasks\t{ident}\t{field}\t{clean}\t{when}\n")
    append_rows(queue / "pending-board-update.tsv", rows)
    # Task-local copy when the job lives under $HOME (standard Mini layout)
    home = Path.home()
    try:
        folder.resolve().relative_to(home.resolve())
        append_rows(folder / "pending-board-update.tsv", rows)
    except (ValueError, OSError):
        # Tests often use a temp HOME; still write a task-local file for read-back
        append_rows(folder / "pending-board-update.tsv", rows)
    return rows


# ---- Backstop sweep (Dec 4 2026, Mini Ops review of the Task Board sync) ----
# Only the claude lane called update() itself. headless, gemini, screen, cloud and the ATS probe
# folders relied on the agent staging pending-board-update.tsv by hand, so about 1 in 5 tickets
# never produced a Board op. sweep() runs on every google_outbox flush (before drain_task_pending)
# and stages one Board update per ticket whose status changed since the last staged value, in the
# task-local pending-board-update.tsv only (drained in bulk ops of 120 rows, not one op per field).
LEDGER_REL = "state/board-op-ledger-v2.json"  # v1 trusted agent-staged TSVs that never became ops
SWEEP_WINDOW_H = float(os.environ.get("BOARD_SWEEP_WINDOW_H", "72"))
INDEX_STATUS = {"done": "Done", "blocked": "Blocked", "needs attention": "Failed", "failed": "Failed",
                "verify failed": "Failed", "in progress": "In Progress", "ready": "Todo", "backlog": "Backlog",
                "cancelled": "Canceled", "canceled": "Canceled", "parked": "Deferred", "deferred": "Deferred"}
AGENT_LANE = (("claude", "Claude"), ("gemini", "Gemini"), ("codex", "Codex"))


def _read_index(queue: Path) -> dict:
    import csv
    out = {}
    try:
        with (queue / "docs" / "TASK_INDEX.tsv").open(encoding="utf-8", errors="replace", newline="") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                if (r.get("folder") or "").strip():
                    out[r["folder"].strip()] = r
    except OSError:
        pass
    return out


BOARD_SHEET = "1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90"


def norm_key(key: str) -> str:
    """Agents write row_or_key as 'ticket:T-123', 'T-123-slug' or blank. The Board key is 'T-123'."""
    k = str(key or "").strip()
    if k.lower().startswith("ticket:"):
        k = k[7:].strip()
    m = ID_RE.match(k)
    if not m:
        return ""
    parts = m.group(1).split("-")
    return f"T-{parts[1]}" if len(parts) >= 2 and parts[1].isdigit() else m.group(1)


def exact_key(key) -> str:
    """An op only lands on the row whose ID cell equals its key, so 'ticket:T-1' does not cover T-1."""
    k = str(key or "").strip()
    return k if norm_key(k) == k else ""


def outbox_statuses(queue: Path) -> dict:
    """Every Status value enqueued per Board ID (a set: file order is not time order after coalescing) across every Board op that was enqueued and not left unresolved in
    quarantine (pending, held, done). Used to seed the ledger, so a ticket counts as covered only when
    an op actually exists, not when an agent says it staged one."""
    import json
    d = Path(queue) / "dispatch"
    out = {}
    files = [d / "google-outbox-done.jsonl", d / "google-outbox-held.jsonl", d / "google-outbox-held-apply-reconcile.jsonl",
             d / "google-outbox.jsonl"]
    for f in files:
        try:
            fh = f.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                if BOARD_SHEET not in line or '"Status"' not in line:
                    continue
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if (o.get("tab") or "Tasks") != "Tasks":
                    continue
                if o.get("kind") == "sheet_update_by_key" and o.get("field") == "Status":
                    k = exact_key(o.get("row_key"))
                    if k:
                        out.setdefault(k, set()).add(canonical_status(o.get("value")))
                elif o.get("kind") == "sheet_bulk_update_by_key" and "Status" in (o.get("fields") or []):
                    i = o["fields"].index("Status") + 1
                    for r in o.get("rows") or []:
                        k = exact_key(r[0] if r else "")
                        if k and len(r) > i and str(r[i]).strip():
                            out.setdefault(k, set()).add(canonical_status(r[i]))
    return out


def ticket_status(folder: Path, index_row) -> str:
    if index_row and (index_row.get("status") or "").strip():
        st = index_row["status"].strip()
        return INDEX_STATUS.get(st.lower()) or canonical_status(st)
    return result_status(folder)


def sweep(queue: Path, home=None, now=None, window_h: float = SWEEP_WINDOW_H, dry_run: bool = False) -> dict:
    import json
    import time
    queue = Path(queue)
    home = Path(home or Path.home())
    when = now_et(now)
    ledger_path = queue / LEDGER_REL
    try:
        ledger = json.loads(ledger_path.read_text())
    except (OSError, ValueError):
        ledger = {}
    index = _read_index(queue)
    # several folders can share one ID (retries, follow-ups): TASK_INDEX names the one that counts;
    # otherwise the newest folder wins. One ID, one status per sweep, so nothing flip-flops.
    canonical = {(r.get("id") or "").strip(): f for f, r in index.items()}
    folders = []
    for folder in home.glob("T-*"):
        try:
            if folder.is_dir() and folder.stat().st_mtime >= time.time() - window_h * 3600:
                folders.append((folder.stat().st_mtime, folder))
        except OSError:
            continue
    chosen = {}
    for _mt, folder in sorted(folders):
        ident = task_id(folder)
        if canonical.get(ident) and canonical[ident] != folder.name:
            continue
        chosen[ident] = folder
    seeded = None
    cutoff = time.time() - window_h * 3600
    staged = 0
    seen = 0
    for ident, folder in sorted(chosen.items()):
        if not ident.startswith("T-"):
            continue
        seen += 1
        row = index.get(folder.name)
        status = ticket_status(folder, row)
        if not status:
            continue
        prev = ledger.get(ident)
        if prev is None:
            if seeded is None:
                seeded = outbox_statuses(queue)
            have = seeded.get(ident)
            prev = status if have and status in have else (sorted(have)[0] if have else None)
        if prev == status:
            ledger[ident] = status
            continue
        agent_raw = (row or {}).get("agent", "") if row else ""
        agent = next((v for k, v in AGENT_LANE if k in agent_raw.lower()), agent_raw.strip() or "Codex")
        if re.match(re.escape(agent) + r"(\s*\([^)]*\))?$", agent_raw.strip(), re.I):
            agent = agent_raw.strip()  # MO-29: keep 'Claude (Mini)', never shorten it to 'Claude'
        title = title_of(folder)
        # MO-29 (Dec 4 2026): every row goes out fill-blank guarded (google_outbox.BOARD_GUARD), so an existing
        # row keeps its Title, Agent, Sent to agent and Done. A slug title (folder name) is only offered the first
        # time an ID is seen, for a brand-new row.
        fields = [] if (is_slug_title(title, folder) and prev is not None) else [("Title", title)]
        fields += [("Agent", agent), ("Status", status)]
        if prev is None:
            fields.append(("Sent to agent", when))
        if status == "Done":
            done_at = ((row or {}).get("done") or "").strip() or when
            fields.append(("Done at (ET)", done_at))
            value = result_value(folder)
            if value:
                fields.append((RESULT_FIELD, value))
        rows = []
        for field, value in fields:
            clean = str(value).replace("\t", " ").replace("\n", " ").strip()
            rows.append(f"{ident}\tboard\tTasks\t{ident}\t{field}\t{clean}\t{when}\n")
        if not dry_run:
            append_rows(folder / "pending-board-update.tsv", rows)
        ledger[ident] = status
        staged += 1
    if not dry_run:
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = ledger_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(ledger, sort_keys=True))
        tmp.replace(ledger_path)
    return {"seen": seen, "staged": staged}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Enqueue Task Board updates for a lane job")
    ap.add_argument("--queue", required=True)
    ap.add_argument("--task")
    ap.add_argument("--event", choices=("start", "done"))
    ap.add_argument("--sweep", action="store_true", help="stage a Board update for every ticket whose status changed")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--lane", default="claude")
    args = ap.parse_args(argv)
    queue = Path(args.queue)
    if args.sweep:
        print(sweep(queue, dry_run=args.dry_run))
        return 0
    if not args.task or not args.event:
        ap.error("--task and --event are required unless --sweep")
    folder = Path(args.task)
    if not folder.is_dir():
        return 2
    update(queue, folder, args.event, args.lane)
    return 0


if __name__ == "__main__":
    sys.exit(main())
