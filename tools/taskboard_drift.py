#!/usr/bin/env python3
"""Task Board drift check and sync report (Dec 4 2026, Chief of Staff, rules/TASK_BOARD_SYNC_RULE.md).

The Agent Task Board Sheet is a VIEW. The records are: the Chief of Staff roster
(state/taskboard/cos_tasks.tsv), the Mini ticket index (docs/TASK_INDEX.tsv, built from the T-* task
folders) and the delegation log (state/delegation_log.tsv). This tool compares the view with those records,
logs the drift percentage, writes the exact corrections, and raises an alert only when the check itself
fails twice in a row. Read-only on every source. It never writes the Sheet, never deletes a file, never
sends anything except the one escalation described below.

Usage:
  taskboard_drift.py check   [--queue Q] [--snapshot CSV] [--window-days 7] [--all] [--refresh] [--json] [--no-log] [--now ISO]
  taskboard_drift.py sync    same options; also writes state/taskboard/corrections.tsv (what the board should say)
  taskboard_drift.py status  print the last log line and the failure streak
  taskboard_drift.py bundle  after a check: state/taskboard/apply/append_rows.tsv (19 Board columns, rows missing from the Board)
                             and status_updates.tsv (board_id, new status) for Chief of Staff to apply through the Sheets API
  --event NAME               run triggered by a change (delegation_log): logs a row, never alters the streak or alerts

Scopes (sync % = rows matching the record / rows checked):
  cos     every row in cos_tasks.tsv: the board row with that ID exists, carries the COS id, same status class
  mini    TASK_INDEX tickets with activity in the last N days (default 7), plus every ticket the index shows
          as Blocked, Failed, Needs attention, Verify failed or In progress: a board row exists, same class
  deleg   every delegation_log row (latest rev): a board row mentions its D-id, and its status fits the outcome
Reported but not counted in the sync %: duplicate IDs, blank-ID rows, Done rows with no evidence, open rows
with no update for 48 h, outbox backlog (pending ops, oldest op age, unresolved quarantined ops).

Check status: ok when drift <= --max-drift (default 3 %), the snapshot is under 30 h old and every source loaded.
drift (3 to 10 %) is logged and left for Chief of Staff to correct (bundle); it is not a failure. A failure is
broken: drift over --broken-drift (default 10 %), or stale (snapshot over 30 h old, a source missing). Two failed
runs in a row raise ALERT-TASKBOARD-SYNC (flag file through tools/raise_alert.py, no iMessage) and post ONE line
to #needs-rodney through tools/slack_post.py, then again only every 7th consecutive failure. An ok run clears
the flag. `bundle` writes the ready-to-apply files for Chief of Staff (see rules/TASK_BOARD_SYNC_RULE.md).
"""
import argparse, csv, datetime as dt, fcntl, json, os, re, subprocess, sys
from pathlib import Path

csv.field_size_limit(10_000_000)
DEFAULT_Q = Path(os.environ.get("AGENT_QUEUE") or (Path.home() / "agent-queue"))
BOARD_ID = "1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90"
ET = dt.timezone(dt.timedelta(hours=-5))
DASH = re.compile("[\u2013\u2014]")
LOG_COLS = ["date_et", "status", "checked", "matched", "drift_pct", "cos", "mini", "deleg", "dup_ids",
            "blank_ids", "done_no_evidence", "stale_48h", "outbox_pending", "outbox_oldest_h", "outbox_quarantined",
            "snapshot_age_h", "streak", "note"]

DONE = {"done", "verified"}
CANCEL = {"canceled", "cancelled", "superseded", "duplicate", "won't do", "wont do"}


def trigger_type(note):
    """'event' when the logged note says a change (delegation_log) triggered the run, else 'scheduled'.
    Event runs never alter the streak or alert, so a reading with trigger 'event' is not a missed escalation."""
    return "event" if "event:" in (note or "") else "scheduled"


def now_et(iso=None):
    if iso:
        d = dt.datetime.fromisoformat(iso)
        return d if d.tzinfo else d.replace(tzinfo=ET)
    return dt.datetime.now(dt.timezone.utc).astimezone(ET)


def same_board_status(board_val, mini_val):
    """Compare by class (rules/BOARD_STATUS_MAPPING.md rule 7). Since Dec 4 2026 the Board list has Failed,
    Deferred and Canceled, so Board Blocked no longer matches a record Failed (it did before)."""
    return cls(board_val) == cls(mini_val)


def cls(status):
    """Collapse any Board or Mini status wording into one of: done cancelled failed blocked deferred inprog open
    other (rules/BOARD_STATUS_MAPPING.md rule 7). Legacy Board words stay readable: Parked is deferred, Hold and
    waiting on Rodney are blocked, Review is in progress, "Failed: <text>" is failed."""
    s = (status or "").strip().lower()
    if s in DONE or s.startswith("verified"):
        return "done"
    if s in CANCEL or s.startswith("skipped"):
        return "cancelled"
    if s.startswith(("fail", "verify failed", "check failed", "needs attention")):
        return "failed"
    if s.startswith(("parked", "deferred", "snoozed", "later")):
        return "deferred"
    if (s in ("blocked", "waiting on rodney", "hold", "on hold") or s.startswith(("waiting", "blocked", "needs rodney", "pending rodney"))):
        return "blocked"
    if (s in ("in progress", "in review", "review", "scheduled", "handoff pending") or s.startswith("accepted by")
            or s.startswith("pr opened")):
        return "inprog"
    if s in ("todo", "ready", "backlog", "queued", "", "none", "pending", "empty") or s.startswith("pending"):
        return "open"
    return "other"


def parse_dt(s):
    s = (s or "").strip()
    m = re.match(r"(\d{4}-\d{2}-\d{2})[ T](\d{1,2}):(\d{2})", s)
    if m:
        try:
            return dt.datetime.strptime(m.group(1) + " %02d:%s" % (int(m.group(2)), m.group(3)), "%Y-%m-%d %H:%M").replace(tzinfo=ET)
        except ValueError:
            return None
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    if m:
        return dt.datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=ET)
    return None


def read_tsv(path):
    with open(path, newline="", errors="replace") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def load_board(path):
    with open(path, newline="", errors="replace") as fh:
        rows = list(csv.reader(fh))
    hdr = rows[0]
    out = [dict(zip(hdr, r + [""] * (len(hdr) - len(r)))) for r in rows[1:]]
    return hdr, out


def last_activity(row):
    best = None
    for k in ("Done at (ET)", "Finished (ET)", "Started (ET)", "Sent to agent", "Created (ET)"):
        d = parse_dt(row.get(k, ""))
        if d and (best is None or d > best):
            best = d
    return best


def load_outbox(q, now):
    p = q / "dispatch" / "google-outbox.jsonl"
    res = {"pending": None, "oldest_h": None, "quarantined": None}
    try:
        ts = []
        n = 0
        for line in open(p, errors="replace"):
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except ValueError:
                continue
            n += 1
            if o.get("queued_at"):
                ts.append(float(o["queued_at"]))
        res["pending"] = n
        if ts:
            res["oldest_h"] = round((now.timestamp() - min(ts)) / 3600.0, 1)
        else:
            res["oldest_h"] = 0.0
    except OSError:
        pass
    res["quarantined"] = count_unresolved_quarantine(q)
    return res


def count_unresolved_quarantine(q):
    """Unresolved quarantined ops, not lines. The quarantine file is an append-only journal: one op can appear
    several times, and google_outbox.reconcile_quarantined appends a copy with reconciled_at when an op is
    superseded or force-reconciled. An op id is resolved if any of its lines has reconciled_at or the id is in
    google-outbox-done.jsonl. Returns None when the file cannot be read."""
    d = q / "dispatch"
    try:
        ids, resolved = set(), set()
        for line in open(d / "google-outbox-quarantine.jsonl", errors="replace"):
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if not isinstance(o, dict) or not o.get("id"):
                continue
            ids.add(o["id"])
            if o.get("reconciled_at"):
                resolved.add(o["id"])
    except OSError:
        return None
    try:
        for line in open(d / "google-outbox-done.jsonl", errors="replace"):
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if isinstance(o, dict) and o.get("id") in ids:
                resolved.add(o["id"])
    except OSError:
        pass
    return len(ids - resolved)


OUTCOME_FITS = {"pending": ("open", "inprog", "blocked"), "success": ("done",), "partial": ("done", "blocked", "inprog"),
                "failed": ("failed", "done", "cancelled"), "cancelled": ("cancelled",)}


def deleg_report(q, snapshot):
    """Advisor Loop S1 (Dec 5 2026): per-ID classification of every delegation against a live Board read.
    Compares the latest Mini revision, any queued (outbox) update that names the D-id, and the live Board rows
    that mention it, using the same status mapping (cls) as the check. Read-only: it never writes the Board.
    Verdicts: matched (exactly one live row, status fits), duplicate_rows, no_row, status_mismatch,
    queued_update_pending (a queued write would change the row), queued_update_stale (queued rev older than Mini)."""
    _, board = load_board(snapshot)
    dl = {}
    for r in read_tsv(q / "state" / "delegation_log.tsv"):
        if r.get("id", "").startswith("D-"):
            try:
                rev = int(r.get("rev") or 1)
            except ValueError:
                rev = 1
            if r["id"] not in dl or rev >= dl[r["id"]][0]:
                dl[r["id"]] = (rev, r)
    queued = {}
    try:
        for line in open(q / "dispatch" / "google-outbox.jsonl", errors="replace"):
            try:
                o = json.loads(line)
            except ValueError:
                continue
            blob = line
            for did in dl:
                if did in blob:
                    m = re.search(r"%s[:\\\" ]*rev(\d+)" % re.escape(did), blob)
                    queued.setdefault(did, []).append(int(m.group(1)) if m else None)
    except OSError:
        pass
    out = []
    for did, (rev, r) in sorted(dl.items()):
        hits = [b for b in board if did in (b.get("Notes", "") + " " + b.get("Why (evidence)", "") + " " + b.get("Title", ""))]
        oc = (r.get("outcome") or "pending").lower()
        fits_set = OUTCOME_FITS.get(oc)
        live = ";".join("%s=%s" % (b.get("ID", ""), b.get("Status", "")) for b in hits[:3])
        if not hits:
            v = "no_row"
        elif len(hits) > 1:
            v = "duplicate_rows"
        elif fits_set is not None and cls(hits[0].get("Status")) not in fits_set:
            v = "status_mismatch"
        else:
            v = "matched"
        qs = queued.get(did, [])
        if qs:
            known = [x for x in qs if x is not None]
            v = "queued_update_stale" if known and max(known) < rev else ("queued_update_pending" if v != "matched" else v)
        out.append({"did": did, "mini_rev": rev, "mini_outcome": oc, "queued_updates": len(qs),
                    "live_rows": len(hits), "live_status": live, "mapped_class": cls(hits[0].get("Status")) if hits else "",
                    "verdict": v})
    return out


def run_check(q, snapshot, window_days, all_history, now):
    notes = []
    snap_age = None
    if not snapshot.is_file():
        return {"fatal": "no board snapshot at %s" % snapshot}
    snap_age = round((now.timestamp() - snapshot.stat().st_mtime) / 3600.0, 1)
    hdr, board = load_board(snapshot)
    by_id = {}
    for r in board:
        by_id.setdefault(r.get("ID", "").strip(), []).append(r)
    corrections = []  # (board_id, field, board_value, truth_value, source)
    missing_rows = []  # rows that should be appended: dict
    scopes = {}

    # ---- cos roster
    ok = n = 0
    p = q / "state" / "taskboard" / "cos_tasks.tsv"
    roster = read_tsv(p) if p.is_file() else None
    if roster is None:
        notes.append("cos_tasks.tsv missing")
        roster = []
    for t in roster:
        n += 1
        bid = t["board_id"].strip()
        rows = by_id.get(bid, [])
        if not rows:
            corrections.append((bid, "ROW", "", "append: %s %s [%s]" % (t["cos_id"], t["title"], t["status"]), "cos_tasks"))
            missing_rows.append(t)
            continue
        r = rows[0]
        good = True
        if t["cos_id"] and t["cos_id"] not in (r.get("Linear ID", "") + " " + r.get("Title", "")):
            good = False
            corrections.append((bid, "Linear ID", r.get("Linear ID", ""), t["cos_id"], "cos_tasks"))
        if cls(r.get("Status")) != cls(t["status"]) or (cls(t["status"]) == "blocked" and (r.get("Status", "").strip().lower() != t["status"].strip().lower())):
            good = False
            corrections.append((bid, "Status", r.get("Status", ""), t["status"], "cos_tasks"))
        if len(rows) > 1:
            good = False
            corrections.append((bid, "DUPLICATE_ID", str(len(rows)), "1", "cos_tasks"))
        ok += 1 if good else 0
    scopes["cos"] = (ok, n)

    # ---- mini tickets
    ok = n = 0
    p = q / "docs" / "TASK_INDEX.tsv"
    idx = read_tsv(p) if p.is_file() else None
    out_of_scope = 0
    if idx is None:
        notes.append("TASK_INDEX.tsv missing")
        idx = []
    cutoff = now - dt.timedelta(days=window_days)
    attn = {"blocked", "failed", "needs attention", "verify failed", "in progress"}
    for t in idx:
        st = (t.get("status") or "").strip()
        d = parse_dt(t.get("done", ""))
        in_scope = all_history or (d is not None and d >= cutoff) or st.lower() in attn
        if not in_scope:
            out_of_scope += 1
            continue
        n += 1
        tid = t["id"].strip()
        rows = by_id.get(tid, [])
        if not rows:
            corrections.append((tid, "ROW", "", "append: %s [%s]" % (t.get("folder", ""), st), "TASK_INDEX"))
            continue
        if same_board_status(rows[0].get("Status"), st):
            ok += 1
        else:
            corrections.append((tid, "Status", rows[0].get("Status", ""), "Failed" if st.lower() == "needs attention" else st, "TASK_INDEX"))
    scopes["mini"] = (ok, n)

    # ---- delegation log
    ok = n = 0
    p = q / "state" / "delegation_log.tsv"
    dl = {}
    if p.is_file():
        for r in read_tsv(p):
            if r.get("id", "").startswith("D-"):
                try:
                    rev = int(r.get("rev") or 1)
                except ValueError:
                    rev = 1
                if r["id"] not in dl or rev >= dl[r["id"]][0]:
                    dl[r["id"]] = (rev, r)
    else:
        notes.append("delegation_log.tsv missing")
    for did, (_, r) in sorted(dl.items()):
        n += 1
        hit = [b for b in board if did in (b.get("Notes", "") + " " + b.get("Why (evidence)", "") + " " + b.get("Title", ""))]
        if not hit:
            corrections.append((did, "ROW", "", "board row must mention %s (%s)" % (did, r.get("task", "")[:60]), "delegation_log"))
            continue
        oc = (r.get("outcome") or "pending").lower()
        c = cls(hit[0].get("Status"))
        fits = {"pending": c in ("open", "inprog", "blocked"), "success": c == "done", "partial": c in ("done", "blocked", "inprog"),
                "failed": c in ("failed", "done", "cancelled"), "cancelled": c == "cancelled"}.get(oc, True)
        if fits:
            ok += 1
        else:
            corrections.append((hit[0].get("ID", ""), "Status", hit[0].get("Status", ""), "outcome %s for %s" % (oc, did), "delegation_log"))
    scopes["deleg"] = (ok, n)

    # ---- hygiene (not in %)
    dup = sum(1 for k, v in by_id.items() if k and len(v) > 1)
    blank = sum(1 for r in board if not r.get("ID", "").strip() and any(v.strip() for v in r.values()))
    done_noev = sum(1 for r in board if cls(r.get("Status")) == "done" and not (r.get("Result / PR link", "").strip() or r.get("Notes", "").strip() or r.get("Why (evidence)", "").strip()))
    stale = 0
    for r in board:
        if cls(r.get("Status")) in ("inprog", "open", "blocked") and r.get("ID", "").strip():
            la = last_activity(r)
            if la is not None and (now - la).total_seconds() > 48 * 3600 and cls(r.get("Status")) != "open":
                stale += 1
    ob = load_outbox(q, now)
    checked = sum(n for _, n in scopes.values())
    matched = sum(o for o, _ in scopes.values())
    drift = round(100.0 * (checked - matched) / checked, 2) if checked else 0.0
    return {"scopes": scopes, "checked": checked, "matched": matched, "drift_pct": drift, "dup_ids": dup, "blank_ids": blank,
            "done_no_evidence": done_noev, "stale_48h": stale, "outbox": ob, "snapshot_age_h": snap_age, "notes": notes,
            "corrections": corrections, "board_rows": len(board), "mini_out_of_scope": out_of_scope, "missing_rows": missing_rows}


BOARD_MAP = {"Done": "Done", "Blocked": "Blocked", "Needs attention": "Failed", "Failed": "Failed", "Verify failed": "Failed",
             "In progress": "In Progress", "Ready": "Todo", "Backlog": "Backlog", "Cancelled": "Canceled",
             "Canceled": "Canceled", "Parked": "Deferred", "Deferred": "Deferred"}


def _clean(s):
    return DASH.sub(",", (s or "").replace("\t", " ").replace("\r", " ").replace("\n", " ")).strip()


def write_bundle(q, res, now):
    """Files Chief of Staff applies through the Sheets API: rows to append and Status words to set."""
    out = q / "state" / "taskboard" / "apply"
    out.mkdir(parents=True, exist_ok=True)
    idx = {r["id"].strip(): r for r in read_tsv(q / "docs" / "TASK_INDEX.tsv")}
    n_rows = n_status = 0
    with open(out / "append_rows.tsv", "w") as fh:
        for bid, field, _, truth, src in res["corrections"]:
            if src == "TASK_INDEX" and field == "ROW" and bid in idx:
                r = idx[bid]
                st = BOARD_MAP.get(r["status"], r["status"])
                done = r["done"] if st == "Done" else ""
                slug = re.sub(r"^T-\d+-?", "", r.get("folder", "")).replace("-", " ").strip()
                note = "Backfilled from the Mini task folder by the board drift sync %s. Mini status: %s." % (now.strftime("%Y-%m-%d"), r["status"])
                row = [bid, "", _clean((bid + " " + slug).strip()), "", _clean(r.get("area")), st, _clean(r.get("agent")), "", done, "", _clean(r.get("link")),
                       _clean(r.get("flags")) if st in ("Blocked", "Failed") else "", note, "", "Mini task folder: " + _clean(r.get("folder")), "", "", done, ""]
                fh.write("\t".join(row) + "\n")
                n_rows += 1
    with open(out / "status_updates.tsv", "w") as fh:
        for bid, field, bval, truth, src in res["corrections"]:
            if src == "TASK_INDEX" and field == "Status" and bid in idx and not (cls(bval) == "done" and cls(truth) != "done") and not same_board_status(bval, truth):
                fh.write("%s\t%s\t%s\n" % (bid, BOARD_MAP.get(idx[bid]["status"], truth), bval))
                n_status += 1
    return n_rows, n_status


def streak_state(q):
    p = q / "state" / "taskboard" / "drift_state.json"
    try:
        return json.load(open(p))
    except (OSError, ValueError):
        return {"streak": 0}


def save_state(q, st):
    p = q / "state" / "taskboard" / "drift_state.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1))
    os.replace(tmp, p)


def append_log(q, row):
    p = q / "state" / "taskboard_drift.tsv"
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.exists()
    with open(p, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        if new:
            fh.write("\t".join(LOG_COLS) + "\n")
        fh.write("\t".join(str(row.get(c, "")) for c in LOG_COLS) + "\n")


def maybe_refresh(q, snapshot, now, max_age_h=20):
    """Refresh the snapshot with the read-only browser export, only when nothing blocks it. Never raises."""
    age = (now.timestamp() - snapshot.stat().st_mtime) / 3600.0 if snapshot.is_file() else 999
    if age < max_age_h:
        return "snapshot fresh (%.1f h)" % age
    if (q / "PAUSED").exists():
        return "skipped refresh: queue PAUSED"
    if (q / "ALERT-CHROME.flag").exists():
        return "skipped refresh: ALERT-CHROME is raised"
    tool = q / "tools" / "sheets_export_tasks_csv.mjs"
    if not tool.is_file():
        return "skipped refresh: export tool missing"
    tmp = snapshot.with_suffix(".new")
    try:
        r = subprocess.run(["/opt/homebrew/bin/node", str(tool), str(tmp)], capture_output=True, text=True, timeout=300, cwd=str(q))
    except Exception as e:  # noqa
        return "refresh failed: %s" % type(e).__name__
    if r.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 100000 and tmp.read_text(errors="replace").startswith("ID,Linear ID"):
        os.replace(tmp, snapshot)  # the export is columns A:R, which is all the check reads
        return "refreshed"
    return "refresh failed: exit %s" % r.returncode


def alert(q, streak, summary, dry=False):
    msg = "Task Board sync check failed %d runs in a row: %s" % (streak, summary)
    msg = DASH.sub(",", msg)
    if dry:
        return "would alert: " + msg
    # Board integrity (Dec 4 2026): both calls used to be fire-and-forget and the result always said "alerted",
    # while raise_alert refused TASKBOARD-SYNC (needs_rodney_guard allowlist) and wrote no flag. Report what landed.
    got = []
    try:
        r = subprocess.run([sys.executable, str(q / "tools" / "raise_alert.py"), "--queue", str(q), "--kind", "TASKBOARD-SYNC",
                            "--reason", msg, "--no-imsg"], capture_output=True, text=True, timeout=60, cwd=str(q))
        got.append("flag ok" if r.returncode == 0 and (q / "ALERT-TASKBOARD-SYNC.flag").exists() else "flag FAILED rc=%s" % r.returncode)
    except Exception as e:  # noqa
        got.append("flag FAILED %s" % type(e).__name__)
    try:
        r = subprocess.run([sys.executable, str(q / "tools" / "slack_post.py"), "needs-rodney", msg + " (log: state/taskboard_drift.tsv)"],
                           capture_output=True, text=True, timeout=60, cwd=str(q))
        got.append("slack ok" if r.returncode == 0 else "slack FAILED rc=%s" % r.returncode)
    except Exception as e:  # noqa
        got.append("slack FAILED %s" % type(e).__name__)
    return ("alerted" if all(g.endswith("ok") for g in got) else "ALERT DELIVERY FAILED") + " (%s): %s" % (", ".join(got), msg)


def clear_alert(q):
    if (q / "ALERT-TASKBOARD-SYNC.flag").exists():
        try:
            subprocess.run([sys.executable, str(q / "tools" / "raise_alert.py"), "--queue", str(q), "--kind", "TASKBOARD-SYNC",
                            "--reason", "recovered", "--clear"], capture_output=True, timeout=60, cwd=str(q))
        except Exception:
            pass


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["check", "sync", "status", "bundle", "deleg-report"])
    ap.add_argument("--queue", default=str(DEFAULT_Q))
    ap.add_argument("--snapshot")
    ap.add_argument("--window-days", type=int, default=7)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-log", action="store_true")
    ap.add_argument("--dry-alert", action="store_true")
    ap.add_argument("--max-drift", type=float, default=3.0)
    ap.add_argument("--broken-drift", type=float, default=10.0)
    ap.add_argument("--now")
    ap.add_argument("--out", help="deleg-report: write the per-ID TSV here")
    ap.add_argument("--event", help="event-triggered run (for example delegation_log): logged, never changes the failure streak or alerts")
    a = ap.parse_args(argv)
    q = Path(a.queue)
    now = now_et(a.now)
    snap = Path(a.snapshot) if a.snapshot else q / "state" / "taskboard" / "board-snapshot.csv"
    if a.cmd == "status":
        p = q / "state" / "taskboard_drift.tsv"
        lines = p.read_text().splitlines() if p.is_file() else []
        print(lines[-1] if lines else "no runs yet")
        print("streak", streak_state(q).get("streak", 0))
        return 0
    if a.cmd == "deleg-report":
        rep = deleg_report(q, snap)
        cols = ["did", "mini_rev", "mini_outcome", "queued_updates", "live_rows", "live_status", "mapped_class", "verdict"]
        text = "\t".join(cols) + "\n" + "".join("\t".join(str(r[c]) for c in cols) + "\n" for r in rep)
        if a.out:
            Path(a.out).write_text(text)
        counts = {}
        for r in rep:
            counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
        print("deleg-report: %d ids, %s, snapshot %s" % (len(rep), json.dumps(counts, sort_keys=True), snap))
        return 0
    note = []
    if a.refresh:
        note.append(maybe_refresh(q, snap, now))
    res = run_check(q, snap, a.window_days, a.all, now)
    state = streak_state(q)
    if "fatal" in res:
        status, row = "stale", {"date_et": now.strftime("%Y-%m-%d %H:%M"), "note": res["fatal"]}
        res_summary = res["fatal"]
    else:
        stale_snap = res["snapshot_age_h"] is not None and res["snapshot_age_h"] > 30
        if res["notes"] or stale_snap:
            status = "stale"
        elif res["drift_pct"] > a.broken_drift:
            status = "broken"
        elif res["drift_pct"] > a.max_drift:
            status = "drift"
        else:
            status = "ok"
        sc = res["scopes"]
        ob = res["outbox"]
        row = {"date_et": now.strftime("%Y-%m-%d %H:%M"), "status": status, "checked": res["checked"], "matched": res["matched"],
               "drift_pct": res["drift_pct"], "cos": "%d/%d" % sc["cos"], "mini": "%d/%d" % sc["mini"], "deleg": "%d/%d" % sc["deleg"],
               "dup_ids": res["dup_ids"], "blank_ids": res["blank_ids"], "done_no_evidence": res["done_no_evidence"],
               "stale_48h": res["stale_48h"], "outbox_pending": ob["pending"], "outbox_oldest_h": ob["oldest_h"],
               "outbox_quarantined": ob["quarantined"], "snapshot_age_h": res["snapshot_age_h"]}
        res_summary = "drift %.2f%% (%d of %d), snapshot %.1f h old" % (res["drift_pct"], res["checked"] - res["matched"], res["checked"], res["snapshot_age_h"] or 0)
    row["status"] = status
    if a.event:
        note.append("event:" + a.event)
    elif status == "ok":
        state["streak"] = 0
        if not a.no_log:
            clear_alert(q)
    elif status == "drift":
        pass  # logged for Chief of Staff to correct; not a failure of the check itself
    else:
        state["streak"] = int(state.get("streak", 0)) + 1
        if state["streak"] == 2 or (state["streak"] > 2 and state["streak"] % 7 == 2):
            note.append(alert(q, state["streak"], res_summary, dry=a.dry_alert or a.no_log))
    row["streak"] = state["streak"]
    row["note"] = DASH.sub(",", "; ".join(note + res.get("notes", []) + ([res["fatal"]] if "fatal" in res else [])))[:200]
    if not a.no_log:
        append_log(q, row)
        save_state(q, state)
        if a.cmd in ("sync", "bundle") and "fatal" not in res:
            out = q / "state" / "taskboard" / "corrections.tsv"
            with open(out, "w") as fh:
                fh.write("board_id\tfield\tboard_value\ttruth_value\tsource\n")
                for c in res["corrections"]:
                    fh.write("\t".join(x.replace("\t", " ").replace("\n", " ") for x in c) + "\n")
    if a.cmd == "bundle" and "fatal" not in res:
        nr, ns = write_bundle(q, res, now)
        print("bundle: %d rows to append, %d status updates in %s" % (nr, ns, q / "state/taskboard/apply"))
    if a.json:
        print(json.dumps({"row": row, "scopes": res.get("scopes"), "corrections": len(res.get("corrections", [])),
                          "board_rows": res.get("board_rows"), "mini_out_of_scope": res.get("mini_out_of_scope")}, default=str))
    else:
        print("%s %s: checked %s matched %s drift %s%%" % (row["date_et"], status, row.get("checked"), row.get("matched"), row.get("drift_pct")))
        if "fatal" not in res:
            print("  cos %d/%d  mini %d/%d  deleg %d/%d" % (res["scopes"]["cos"] + res["scopes"]["mini"] + res["scopes"]["deleg"]))
            print("  dup_ids %s blank_ids %s done_no_evidence %s stale_48h %s outbox pending %s oldest %s h quarantined %s snapshot %s h" % (
                res["dup_ids"], res["blank_ids"], res["done_no_evidence"], res["stale_48h"], res["outbox"]["pending"], res["outbox"]["oldest_h"], res["outbox"]["quarantined"], res["snapshot_age_h"]))
    return 0 if status in ("ok", "drift") else 1


if __name__ == "__main__":
    sys.exit(main())
