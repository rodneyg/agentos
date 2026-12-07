#!/usr/bin/env python3
"""Audit dispatcher (COS-287). Reads config/audit_schedule.yaml, finds audits due today, and
stages one queue ticket per due 'mini' audit. Rule: rules/AUDIT_CADENCE_RULE.md.

Usage:
  run_audits.py list                     show every audit and whether it is due
  run_audits.py due [--date YYYY-MM-DD]  print due audit ids (no writes)
  run_audits.py stage [--date ...]       write due tickets into ready/ and log to audits/AUDIT_LOG.tsv
Options: --queue PATH (default ~/agent-queue), --approve (add APPROVED so the dispatcher runs it).
Idempotent: an audit is staged at most once per period (audits/state.json).
A corrupt or non-object state.json no longer crashes every run: it is rebuilt from the staged rows in
audits/AUDIT_LOG.tsv (so nothing is staged twice), and `stage` moves the bad file aside and warns on stderr.
state.json is written atomically (temp file plus rename) so an interrupted write cannot corrupt it.
Never posts, deletes, archives or changes access. Findings needing Rodney go to #needs-rodney via the
existing needs-rodney gate, never from this script.
"""
import argparse, datetime as dt, json, os, re, sys
from pathlib import Path

DEFAULT_Q = Path.home() / "agent-queue"


def parse_schedule(text):
    audits, cur = [], None
    for raw in text.splitlines():
        line = raw.split(" #")[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if not line.strip() or line.strip() == "audits:":
            continue
        m = re.match(r"^\s*(-\s+)?([A-Za-z_]+):\s*(.*)$", line)
        if not m:
            raise ValueError("bad line: " + raw)
        if m.group(1):
            cur = {}
            audits.append(cur)
        if cur is None:
            raise ValueError("key before first entry: " + raw)
        k, v = m.group(2), m.group(3).strip()
        if v.startswith("[") and v.endswith("]"):
            v = [x.strip() for x in v[1:-1].split(",") if x.strip()]
        elif re.fullmatch(r"-?\d+", v):
            v = int(v)
        cur[k] = v
    for a in audits:
        for req in ("id", "system", "cadence", "owner", "runner", "checks", "finding"):
            if req not in a:
                raise ValueError(f"audit {a.get('id')} missing {req}")
        if a["cadence"] not in ("daily", "weekly", "monthly", "quarterly", "continuous"):
            raise ValueError(f"audit {a['id']} bad cadence {a['cadence']}")
    return audits


def period_key(a, d):
    c = a["cadence"]
    if c == "daily": return d.isoformat()
    if c == "weekly":  # week starts Sunday so a Sunday audit fires Sunday
        return "W" + (d - dt.timedelta(days=(d.weekday() + 1) % 7)).isoformat()
    if c == "monthly": return d.strftime("%Y-%m")
    if c == "quarterly": return "%d-Q%d" % (d.year, (d.month - 1) // 3 + 1)
    return None


def is_due(a, d, state):
    c = a["cadence"]
    if c == "continuous":
        return False
    if c == "weekly":
        # weekday uses 0=Sunday .. 6=Saturday (matches launchd)
        if (d.weekday() + 1) % 7 < int(a.get("weekday", 0)):
            return False
    if c == "monthly" and d.day < int(a.get("day", 1)):
        return False
    if c == "quarterly" and ((d.month - 1) % 3 != 0 or d.day < int(a.get("month_day", 1))) and not _past_quarter_day(a, d):
        return False
    return state.get(a["id"]) != period_key(a, d)


def _past_quarter_day(a, d):
    return (d.month - 1) % 3 > 0  # later month in quarter: catch up if missed


def stage_ticket(q, a, d, approve):
    slug = f"T-AUDIT-{a['id']}-{d.strftime('%Y%m%d')}"
    t = q / "ready" / slug
    t.mkdir(parents=True, exist_ok=True)
    (t / "TASK.md").write_text(
        f"# {slug} {a['system']} audit ({a['cadence']})\n\nOwner: {a['owner']}. Rule: rules/AUDIT_CADENCE_RULE.md.\n\n"
        f"Checks: {', '.join(a['checks'])}.\n\nA finding is: {a['finding']}.\n\n"
        "Read-only: do not archive, delete, rename, post or change access. Append each finding as a row to "
        "audits/AUDIT_LOG.tsv (date, audit id, severity, finding, proposed fix, needs_rodney yes/no). "
        "Only needs_rodney=yes rows go to #needs-rodney, through the needs-rodney gate. Write RESULT.md.\n",
        encoding="utf-8")
    if a.get("writes"):  # optional per-audit output file (threat-watch): the one file this audit may write besides the log
        with (t / "TASK.md").open("a", encoding="utf-8") as f:
            f.write(f"\nOutput file: {a['writes']} (relative to the queue root). Append a dated section of findings, each with a "
                    "real source URL and date, mark anything you could not verify as unverified, and refresh its Posture notes "
                    "section. This is the only file you may write besides RESULT.md and audits/AUDIT_LOG.tsv.\n")
            if a.get("notify"):
                f.write(f"Notify: {a['notify']}. Never print credential values.\n")
    for name, val in (("LANE", "headless"), ("CATEGORY", "maintenance"), ("EFFORT", "low"), ("MODEL_TIER", "low"), ("ESTIMATE_MIN", "20")):
        (t / name).write_text(val + "\n")
    v = t / "VERIFY.sh"
    v.write_text('#!/bin/sh\nset -eu\ntest -s "$(dirname "$0")/RESULT.md"\n')
    v.chmod(0o755)
    if approve:
        (t / "APPROVED").write_text(f"Approved by: run_audits.py (AUDIT_CADENCE_RULE)\nApproved at: {dt.datetime.now():%Y-%m-%d %H:%M:%S} ET\n")
    return t


def state_from_log(log, audits):
    """Rebuild {audit_id: period_key} from 'staged' rows in AUDIT_LOG.tsv; later rows win."""
    by_id, state = {x["id"]: x for x in audits}, {}
    try:
        lines = log.read_text(encoding="utf-8").splitlines()[1:]
    except OSError:
        return state
    for line in lines:
        f = line.split("\t")
        if len(f) < 4 or f[1] not in by_id or not f[3].startswith("staged "):
            continue
        try:
            key = period_key(by_id[f[1]], dt.date.fromisoformat(f[0]))
        except ValueError:
            continue
        if key:
            state[f[1]] = key
    return state


def load_state(sp, log, audits, quarantine=False):
    """Read audits/state.json. On unreadable JSON or a non-object, warn, rebuild from the audit log and
    (stage only) move the bad file aside, instead of crashing every later run."""
    if not sp.exists():
        return {}
    try:
        state = json.loads(sp.read_text(encoding="utf-8"))
        if isinstance(state, dict):
            return state
        why = f"top level is {type(state).__name__}, not an object"
    except (ValueError, OSError) as e:
        why = f"{type(e).__name__}: {e}"
    msg = f"run_audits: {sp} unreadable ({why}); rebuilt state from {log.name}"
    if quarantine:
        bad = sp.with_name(f"{sp.name}.corrupt-{dt.datetime.now():%Y%m%d%H%M%S}")
        sp.replace(bad)
        msg += f", moved bad file to {bad.name}"
    print(msg, file=sys.stderr)
    return state_from_log(log, audits)


def save_state(sp, state):
    tmp = sp.with_name(sp.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, sp)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["list", "due", "stage"])
    ap.add_argument("--queue", default=str(DEFAULT_Q))
    ap.add_argument("--date")
    ap.add_argument("--approve", action="store_true")
    a = ap.parse_args(argv)
    q = Path(a.queue)
    d = dt.date.fromisoformat(a.date) if a.date else dt.date.today()
    audits = parse_schedule((q / "config" / "audit_schedule.yaml").read_text(encoding="utf-8"))
    sp = q / "audits" / "state.json"
    log = q / "audits" / "AUDIT_LOG.tsv"
    state = load_state(sp, log, audits, quarantine=a.cmd == "stage")
    due = [x for x in audits if x["runner"] == "mini" and is_due(x, d, state)]
    if a.cmd == "list":
        for x in audits:
            print(f"{x['id']:18} {x['cadence']:10} {x['owner']:15} {'DUE' if x in due else '-':4} {x['runner']}")
        return 0
    if a.cmd == "due":
        print("\n".join(x["id"] for x in due))
        return 0
    log.parent.mkdir(parents=True, exist_ok=True)
    if not log.exists():
        log.write_text("date\taudit_id\tseverity\tfinding\tproposed_fix\tneeds_rodney\n")
    with log.open("a") as f:
        for x in due:
            t = stage_ticket(q, x, d, a.approve)
            state[x["id"]] = period_key(x, d)
            f.write(f"{d}\t{x['id']}\tinfo\tstaged {t.name}\t-\tno\n")
            print("staged", t.name)
    save_state(sp, state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
