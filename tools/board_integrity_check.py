#!/usr/bin/env python3
"""Board integrity detector (Dec 4 2026, Board integrity area 1, state/board-integrity-20261204/BRIEF.md task 3).

Why: from Nov 28 to Dec 4 a BOARD_WRITES_HOLD flag with no owner and no expiry kept Board writes queued for six
days, and nothing that ran looked at the age of the hold, the queued ops or the last successful flush.
This check looks at exactly those signals and fails loudly. It is read-only on every source.

Findings (any one makes the exit code 1):
  hold-no-owner    a state/*HOLD* flag file (not *.lifted-*, *.bak*, *.cleared*) older than 24 h without both an
                   "owner:" and an "expires:" line
  hold-expired     a hold whose "expires:" time has passed
  op-age           the oldest pending Board op in dispatch/google-outbox.jsonl is older than 2 h
  flush-stale      dispatch/google-outbox-state.json last_success_ts older than 2 h while Board ops are pending
  quarantine-grew  more Board ops in dispatch/google-outbox-quarantine.jsonl than at the previous run
  export-stale     the newest Board export snapshot (state/taskboard/board-snapshot.csv, board-live-*.csv) older than 6 h
  drift-low        the last tools/taskboard_drift.py sync % (state/taskboard_drift.tsv) below the threshold
  drift-stale      no drift row in the last 14 h (the check itself stopped)

Usage:
  board_integrity_check.py [--queue Q] [--now EPOCH] [--alert] [--no-state] [--sync-min 97]
  --alert     raise ALERT-BOARD-INTEGRITY through tools/raise_alert.py when failing (no iMessage), clear it when ok
  --no-state  do not record the quarantine count (dry runs and tests)
Prints one JSON object. Exit 0 ok, 1 findings, 2 the check itself could not run.
The health sweep (tools/health_sweep.py, check "board") imports run() and folds the findings into its digest.
"""
import argparse, csv, datetime as dt, json, os, re, sys, time
from pathlib import Path

DEFAULT_Q = Path(os.environ.get("AGENT_QUEUE") or (Path.home() / "agent-queue"))
BOARD_ID = "1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90"
ET = dt.timezone(dt.timedelta(hours=-5))
HOLD_MAX_H = 24.0
OP_MAX_H = 2.0
FLUSH_MAX_H = 2.0
EXPORT_MAX_H = 6.0
DRIFT_ROW_MAX_H = 14.0
SYNC_MIN_PCT = 97.0  # taskboard_drift: ok at most 3 percent drift
STATE_REL = "state/board-integrity/state.json"
ALERT_KIND = "BOARD-INTEGRITY"
HOLD_SKIP = re.compile(r"\.(lifted|bak|cleared)", re.I)
OWNER_RE = re.compile(r"(?im)^\s*owner\s*:\s*\S")
EXPIRES_RE = re.compile(r"(?im)^\s*expires\s*:\s*(.+?)\s*$")


def parse_when(v):
    """Epoch seconds from an epoch number or an ISO-ish string (naive means ET). None if unreadable."""
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        pass
    s = str(v).strip().replace(" ET", "").replace("Z", "+00:00")
    for cand in (s, s.replace(" ", "T", 1)):
        try:
            d = dt.datetime.fromisoformat(cand)
            return (d if d.tzinfo else d.replace(tzinfo=ET)).timestamp()
        except ValueError:
            continue
    return None


def is_board_op(op):
    return op.get("spreadsheet_id") == BOARD_ID


def read_jsonl(path):
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        return None
    return out


def check_holds(q, now):
    out = []
    for p in sorted((q / "state").glob("*HOLD*")):
        if not p.is_file() or HOLD_SKIP.search(p.name):
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
            age_h = (now - p.stat().st_mtime) / 3600.0
        except OSError:
            continue
        m = EXPIRES_RE.search(text)
        has_owner = bool(OWNER_RE.search(text))
        exp = parse_when(m.group(1)) if m else None
        if m and exp is not None and exp < now:
            out.append({"id": "hold-expired:" + p.name, "kind": "hold-expired",
                        "title": "%s expired %s and is still in place" % (p.name, m.group(1)[:40]),
                        "age_h": round(age_h, 1)})
        elif age_h > HOLD_MAX_H and not (has_owner and m):
            missing = [w for w, ok in (("owner:", has_owner), ("expires:", bool(m))) if not ok]
            out.append({"id": "hold-no-owner:" + p.name, "kind": "hold-no-owner",
                        "title": "%s is %.0f h old with no %s line" % (p.name, age_h, " or ".join(missing)),
                        "age_h": round(age_h, 1)})
    return out


def check_outbox(q, now, facts):
    out = []
    ops = read_jsonl(q / "dispatch" / "google-outbox.jsonl")
    if ops is None:
        facts["outbox"] = "missing"
        return out
    board = [o for o in ops if is_board_op(o)]
    ages = [now - t for t in (parse_when(o.get("queued_at")) for o in board) if t is not None]
    oldest_h = round(max(ages) / 3600.0, 1) if ages else 0.0
    facts.update({"board_ops_pending": len(board), "oldest_board_op_h": oldest_h})
    if board and oldest_h > OP_MAX_H:
        out.append({"id": "op-age", "kind": "op-age",
                    "title": "oldest pending Board op is %.1f h old (%d Board ops pending)" % (oldest_h, len(board))})
    try:
        st = json.loads((q / "dispatch" / "google-outbox-state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    last = parse_when(st.get("last_success_ts"))
    facts["last_success_h"] = round((now - last) / 3600.0, 1) if last else None
    if board and (last is None or now - last > FLUSH_MAX_H * 3600):
        out.append({"id": "flush-stale", "kind": "flush-stale",
                    "title": "no successful outbox flush for %s h while %d Board ops are pending"
                             % (facts["last_success_h"] if last else "unknown", len(board))})
    return out


def check_quarantine(q, prev, facts):
    rows = read_jsonl(q / "dispatch" / "google-outbox-quarantine.jsonl") or []
    n = sum(1 for o in rows if is_board_op(o))
    facts["board_quarantined"] = n
    before = prev.get("board_quarantined")
    if before is not None and n > before:
        return [{"id": "quarantine-grew", "kind": "quarantine-grew",
                 "title": "Board quarantine grew from %d to %d ops since the last check" % (before, n)}]
    return []


def check_export(q, now, facts):
    snaps = [p for p in [q / "state/taskboard/board-snapshot.csv"] + list((q / "state/taskboard").glob("board-live-*.csv")) if p.is_file()]
    if not snaps:
        facts["export_age_h"] = None
        return [{"id": "export-stale", "kind": "export-stale", "title": "no Board export snapshot found"}]
    newest = max(snaps, key=lambda p: p.stat().st_mtime)
    age_h = round((now - newest.stat().st_mtime) / 3600.0, 1)
    facts.update({"export_age_h": age_h, "export_file": newest.name})
    if age_h > EXPORT_MAX_H:
        return [{"id": "export-stale", "kind": "export-stale", "title": "newest Board export %s is %.1f h old" % (newest.name, age_h)}]
    return []


def check_drift(q, now, sync_min, facts):
    p = q / "state" / "taskboard_drift.tsv"
    try:
        with open(p, encoding="utf-8", errors="replace") as fh:
            rows = list(csv.DictReader(fh, delimiter="\t"))
    except OSError:
        rows = []
    if not rows:
        return [{"id": "drift-stale", "kind": "drift-stale", "title": "no taskboard_drift log rows (%s)" % p.name}]
    last = rows[-1]
    out = []
    try:
        checked, matched = int(last.get("checked") or 0), int(last.get("matched") or 0)
    except ValueError:
        checked = matched = 0
    sync = round(100.0 * matched / checked, 2) if checked else None
    when = parse_when(last.get("date_et"))
    facts.update({"sync_pct": sync, "drift_status": last.get("status"), "drift_row_h": round((now - when) / 3600.0, 1) if when else None})
    if sync is not None and sync < sync_min:
        out.append({"id": "drift-low", "kind": "drift-low",
                    "title": "Board sync %.2f%% is below %.0f%% (%s of %s rows match the records)" % (sync, sync_min, matched, checked)})
    if when is None or now - when > DRIFT_ROW_MAX_H * 3600:
        out.append({"id": "drift-stale", "kind": "drift-stale",
                    "title": "last taskboard_drift row is %s h old" % (facts["drift_row_h"] if when else "unknown")})
    return out


def run(queue=None, now=None, sync_min=SYNC_MIN_PCT, save_state=True, alert=False):
    q = Path(queue or DEFAULT_Q)
    now = float(now if now is not None else time.time())
    sp = q / STATE_REL
    try:
        prev = json.loads(sp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        prev = {}
    facts = {}
    findings = []
    findings += check_holds(q, now)
    findings += check_outbox(q, now, facts)
    findings += check_quarantine(q, prev, facts)
    findings += check_export(q, now, facts)
    findings += check_drift(q, now, sync_min, facts)
    res = {"ok": not findings, "checked_at": dt.datetime.fromtimestamp(now, ET).strftime("%Y-%m-%d %H:%M ET"),
           "findings": findings, "facts": facts}
    if save_state:
        try:
            sp.parent.mkdir(parents=True, exist_ok=True)
            tmp = sp.with_suffix(".tmp")
            tmp.write_text(json.dumps({"board_quarantined": facts.get("board_quarantined"), "at": now}) + "\n", encoding="utf-8")
            tmp.replace(sp)
        except OSError as e:
            res["state_error"] = type(e).__name__
    if alert:
        res["alert"] = send_alert(q, res)
    return res


def send_alert(q, res):
    """Existing alert path only: tools/raise_alert.py writes ALERT-BOARD-INTEGRITY.flag (no iMessage); an ok run clears it."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import raise_alert as ra
    except Exception as e:  # noqa: BLE001
        return "raise_alert unavailable: %s" % type(e).__name__
    if res["ok"]:
        ra.clear_alert(q, ALERT_KIND)
        return "cleared"
    # needs_rodney_guard.gate_alert rejects an alert with no evidence link, so the Board URL rides along.
    reason = ("Board integrity: " + "; ".join(f["title"] for f in res["findings"])[:600]
              + ". Board: https://docs.google.com/spreadsheets/d/%s/edit. Detail: python3 tools/board_integrity_check.py --no-state" % BOARD_ID)
    r = ra.raise_alert(q, ALERT_KIND, reason, send_imsg=False)
    return "raised" if (r or {}).get("wrote") else "raise failed"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--queue", default=str(DEFAULT_Q))
    ap.add_argument("--now", type=float)
    ap.add_argument("--sync-min", type=float, default=SYNC_MIN_PCT)
    ap.add_argument("--alert", action="store_true")
    ap.add_argument("--no-state", action="store_true")
    a = ap.parse_args(argv)
    try:
        res = run(a.queue, a.now, a.sync_min, save_state=not a.no_state, alert=a.alert)
    except Exception as e:  # noqa: BLE001 - the check failing is itself a finding
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:200])}))
        return 2
    print(json.dumps(res, indent=1))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
