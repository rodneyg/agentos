#!/usr/bin/env python3
"""Demand action log (Rodney, voice Nov 24 2026 1:14 PM ET): one persistent, queryable record of
every demand/revenue action (drafts, sends, calls, offers, follow-ups) with full context.

Store: ~/agent-queue/demand/actions.jsonl (append-only; updates append a new version of the same id,
latest version wins). Sheet mirror: 'Demand Actions' tab on the Agent Task Board via google_outbox.

  demand_log.py add --action ... --why ... --owner ... --target ... --channel ... [--status ...]
                    [--result ...] [--followup-due ...] [--source ...] [--id ...]
  demand_log.py update ID --status sent --result "..."
  demand_log.py query [--owner X] [--status Y] [--target substr] [--channel C] [--since YYYY-MM-DD]
                      [--due-before YYYY-MM-DD] [--json]
  demand_log.py sync-sheet      queue the full table to the sheet tab (google_outbox sheet_values)
"""
import argparse, datetime as dt, hashlib, json, os, sys
from pathlib import Path
from zoneinfo import ZoneInfo

QUEUE = Path(os.environ.get("AGENT_QUEUE", Path.home() / "agent-queue"))
LOG_REL = "demand/actions.jsonl"
SHEET_ID = "1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90"
TAB = "Demand Actions"
FIELDS = ["id", "ts_et", "action", "why", "owner", "target", "channel", "status", "result",
          "followup_due", "source"]
HEADERS = ["ID", "Timestamp (ET)", "Action", "Why", "Owner / agent", "Target", "Channel", "Status",
           "Result", "Follow-up due", "Source link"]
STATUSES = {"planned", "drafted", "needs-rodney", "approved", "sent", "replied", "meeting",
            "proposal", "won", "lost", "blocked", "done", "cancelled"}


def now_et():
    return dt.datetime.now(ZoneInfo("America/Detroit")).strftime("%Y-%m-%d %H:%M ET")


def log_path(queue=None):
    return Path(queue or QUEUE) / LOG_REL


def _read(queue=None):
    p = log_path(queue)
    if not p.exists():
        return []
    out = []
    for line in p.read_text().splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def latest(queue=None):
    """Latest version of each record, keyed by id. Id-less legacy lines are skipped for lookup
    and left in the append-only file for recovery (PM-056)."""
    rows = {}
    order = []
    for r in _read(queue):
        if not isinstance(r, dict):
            continue
        rid = (r.get("id") or "").strip()
        if not rid:
            continue
        if rid not in rows:
            order.append(rid)
        rows[rid] = r
    return [rows[i] for i in order]


def _append(row, queue=None):
    p = log_path(queue)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def add(queue=None, **kw):
    status = (kw.get("status") or "planned").strip().lower()
    if status not in STATUSES:
        raise ValueError(f"status must be one of {sorted(STATUSES)}")
    for req in ("action", "why", "owner", "target", "channel"):
        if not (kw.get(req) or "").strip():
            raise ValueError(f"--{req} is required")
    row = {f: (kw.get(f) or "") for f in FIELDS}
    row["status"] = status
    row["ts_et"] = kw.get("ts_et") or now_et()
    if not row["id"]:
        seed = f"{row['ts_et']}|{row['action']}|{row['target']}|{row['channel']}"
        row["id"] = "D-" + hashlib.sha1(seed.encode()).hexdigest()[:8]
    if any(r["id"] == row["id"] for r in latest(queue)):
        raise ValueError(f"id {row['id']} exists; use update")
    return _append(row, queue)


def update(rid, queue=None, **kw):
    cur = {r["id"]: r for r in latest(queue)}.get(rid)
    if not cur:
        raise KeyError(rid)
    row = dict(cur)
    for k, v in kw.items():
        if v is not None and k in FIELDS:
            row[k] = v
    if row["status"] not in STATUSES:
        raise ValueError("bad status")
    row["updated_et"] = now_et()
    return _append(row, queue)


def query(queue=None, owner=None, status=None, target=None, channel=None, since=None, due_before=None):
    out = []
    for r in latest(queue):
        if owner and owner.lower() not in r["owner"].lower():
            continue
        if status and r["status"] != status.lower():
            continue
        if target and target.lower() not in r["target"].lower():
            continue
        if channel and channel.lower() not in r["channel"].lower():
            continue
        if since and r["ts_et"][:10] < since:
            continue
        if due_before and (not r["followup_due"] or r["followup_due"][:10] > due_before):
            continue
        out.append(r)
    return out


def sync_sheet(queue=None):
    sys.path.insert(0, str(Path(__file__).parent))
    import google_outbox
    values = [HEADERS] + [[r.get(f, "") for f in FIELDS] for r in latest(queue)]
    op = {"kind": "sheet_values", "key": "demand-actions:full", "spreadsheet_id": SHEET_ID,
          "range": f"'{TAB}'!A1", "values": values, "source": "tools/demand_log.py sync-sheet"}
    return google_outbox.enqueue(str(queue or QUEUE), op)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add")
    for f in FIELDS:
        a.add_argument("--" + f.replace("_", "-"))
    a.add_argument("--no-sync", action="store_true")
    u = sub.add_parser("update")
    u.add_argument("id")
    for f in FIELDS[2:]:
        u.add_argument("--" + f.replace("_", "-"))
    u.add_argument("--no-sync", action="store_true")
    q = sub.add_parser("query")
    for f in ("owner", "status", "target", "channel", "since", "due-before"):
        q.add_argument("--" + f)
    q.add_argument("--json", action="store_true")
    sub.add_parser("sync-sheet")
    args = ap.parse_args(argv)
    if args.cmd == "add":
        row = add(**{f: getattr(args, f) for f in FIELDS})
        print(json.dumps(row, ensure_ascii=False))
    elif args.cmd == "update":
        row = update(args.id, **{f: getattr(args, f) for f in FIELDS[2:]})
        print(json.dumps(row, ensure_ascii=False))
    elif args.cmd == "query":
        rows = query(owner=args.owner, status=args.status, target=args.target, channel=args.channel,
                     since=args.since, due_before=args.due_before)
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=1))
        else:
            for r in rows:
                print(f"{r['id']}  {r['ts_et']}  [{r['status']}] {r['owner']} -> {r['target']} ({r['channel']}): {r['action']}  due {r['followup_due'] or '-'}")
            print(f"{len(rows)} action(s)")
        return 0
    elif args.cmd == "sync-sheet":
        op = sync_sheet()
        print(json.dumps({"queued": op["key"], "rows": len(op["values"]) - 1}))
        return 0
    if not getattr(args, "no_sync", False):
        try:
            sync_sheet()
        except Exception as e:  # log stays authoritative; sheet mirror retries on next write
            print(f"sheet sync not queued: {e}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
