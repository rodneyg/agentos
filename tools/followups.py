#!/usr/bin/env python3
"""Promised-step follow-up tracker (rules/PROMISED_STEP_FOLLOWUP_RULE.md, Dec 4 2026, Rodney 7:47 PM).

Why: at 4:20 PM Chief of Staff promised in chat to pull the PostGrid API keys. Nothing tracked the promise, so it
was dropped. Any promised or deferred step in a multi-step task must become a tracked follow-up in the same turn,
with an owner and a due check, and cannot be closed without proof or an explicit decision.

Source of truth: ~/agent-queue/state/followups.tsv. APPEND ONLY: every add or close appends a revision line
(same id, rev + 1); the current state of an item is its highest rev. Nothing is rewritten or deleted.

Usage:
  followups.py add --task "..." --owner "Chief of Staff" --due "2026-12-05 09:00" [--due-when "first real letter is ready"]
                   [--category security|money|destructive|outward|calendar] [--task-id T-123] [--promised-by NAME]
  followups.py list [--all] [--json]
  followups.py overdue [--json] [--now "YYYY-MM-DD HH:MM"]     exit 1 when anything is overdue
  followups.py close F-0001 --proof "checkable reference"      or  --decision "explicit decision and who made it"
  followups.py scan [--file F]                                  find promise phrases in text (stdin or file); exit 1 if any
Category = Rodney's escalation list (rules/ESCALATION_SEVERITY_RULE.md). Only an item with a category is severe, and only
once it is more than 24 h overdue (tools/health_sweep.py, check `followups`). No secrets in any field.
"""
import argparse, csv, datetime as dt, fcntl, io, json, os, re, sys
from contextlib import contextmanager
from pathlib import Path

Q = Path(os.environ.get("AQ_ROOT") or os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")
COLUMNS = ["id", "created_at", "task", "owner", "promised_by", "due_at", "due_when", "category", "task_id", "status", "proof_or_decision", "closed_at", "rev", "recorded_at"]
CATEGORIES = ("security", "money", "destructive", "outward", "calendar")
SEVERE_AFTER_H = 24
DASH = re.compile("[\u2013\u2014]")
SECRET = re.compile(r"(?i)(\b(sk|rk|pk|test|live)_[A-Za-z0-9]{16,}\b|\b(password|passwd|api[_ -]?key|token|secret)\s*[:=]\s*\S{8,})")
PROMISE = re.compile(r"(?i)\b(i still need to|we still need to|still need to|next i will|next i'll|next we will|i'll ask (you )?when|i will ask (you )?when|"
                     r"i'll (do|pull|grab|set up|follow up|come back|check back|circle back)|i will (do|pull|grab|set up|follow up|come back|check back|circle back)|"
                     r"i'm holding .{0,40} until|waiting until .{0,40} then i|once .{0,40} i'll|later i will|will do (that )?later|to do next)\b")


def now_et():
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("America/Detroit"))
    except Exception:  # noqa: BLE001
        return dt.datetime.now().astimezone()


def parse_time(s, tz=None):
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            t = dt.datetime.strptime(s, fmt)
            return t.replace(tzinfo=tz or now_et().tzinfo)
        except ValueError:
            continue
    raise ValueError("bad time %r, use YYYY-MM-DD HH:MM (America/Detroit)" % s)


def path(q=None):
    return Path(q or Q) / "state" / "followups.tsv"


@contextmanager
def locked(q=None):
    p = path(q)
    p.parent.mkdir(parents=True, exist_ok=True)
    lk = open(p.parent / "followups.lock", "a+")
    fcntl.flock(lk, fcntl.LOCK_EX)
    try:
        yield
    finally:
        fcntl.flock(lk, fcntl.LOCK_UN)
        lk.close()


def read_rows(q=None):
    p = path(q)
    if not p.exists():
        return []
    with open(p, newline="", encoding="utf-8") as f:
        return [dict(r) for r in csv.DictReader(f, delimiter="\t")]


def current(q=None):
    cur = {}
    for r in read_rows(q):
        if r["id"] not in cur or int(r["rev"]) >= int(cur[r["id"]]["rev"]):
            cur[r["id"]] = r
    return [cur[k] for k in sorted(cur)]


def append(row, q=None):
    p = path(q)
    new = not p.exists() or p.stat().st_size == 0
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, delimiter="\t", lineterminator="\n", extrasaction="ignore")
    if new:
        w.writeheader()
    w.writerow(row)
    with open(p, "a", encoding="utf-8") as f:
        f.write(buf.getvalue())


def clean(label, v):
    v = (v or "").replace("\t", " ").replace("\n", " ").strip()
    if DASH.search(v):
        raise ValueError("%s has an en or em dash; rewrite it (no em dashes, Rodney rule)" % label)
    if SECRET.search(v):
        raise ValueError("%s looks like a secret; never store keys, tokens or passwords here" % label)
    return v


def add(task, owner, due, due_when="", category="", task_id="", promised_by="", q=None, now=None):
    task, owner = clean("task", task), clean("owner", owner)
    if not task or not owner:
        raise ValueError("a follow-up needs a task and an owner")
    due_t = parse_time(due)
    category = (category or "").strip().lower()
    if category and category not in CATEGORIES:
        raise ValueError("category must be one of %s" % ", ".join(CATEGORIES))
    n = now or now_et()
    with locked(q):
        cur = current(q)
        nid = "F-%04d" % (max([int(r["id"][2:]) for r in cur] or [0]) + 1)
        row = {"id": nid, "created_at": n.strftime("%Y-%m-%d %H:%M"), "task": task, "owner": owner,
               "promised_by": clean("promised_by", promised_by) or owner, "due_at": due_t.strftime("%Y-%m-%d %H:%M"),
               "due_when": clean("due_when", due_when), "category": category, "task_id": clean("task_id", task_id), "status": "open",
               "proof_or_decision": "", "closed_at": "", "rev": 1, "recorded_at": n.strftime("%Y-%m-%d %H:%M")}
        append(row, q)
    return nid


def close(fid, proof="", decision="", q=None, now=None):
    proof, decision = clean("proof", proof), clean("decision", decision)
    if not proof and not decision:
        raise ValueError("close needs --proof (a checkable reference) or --decision (an explicit decision and who made it); a bare done is refused")
    if proof.lower().strip(" .") in ("done", "ok", "complete", "completed", "finished", "yes"):
        raise ValueError("proof must be a checkable reference, not a bare 'done'")
    n = now or now_et()
    with locked(q):
        cur = {r["id"]: r for r in current(q)}
        if fid not in cur:
            raise ValueError("unknown follow-up " + fid)
        r = dict(cur[fid])
        if r["status"] != "open":
            raise ValueError("%s is already %s" % (fid, r["status"]))
        r.update({"status": "closed" if proof else "decided", "proof_or_decision": ("proof: " + proof) if proof else ("decision: " + decision),
                  "closed_at": n.strftime("%Y-%m-%d %H:%M"), "rev": int(r["rev"]) + 1, "recorded_at": n.strftime("%Y-%m-%d %H:%M")})
        append(r, q)
    return r["status"]


def overdue(q=None, now=None):
    """Open items past due. Each gets hours_over and severe (category set AND more than 24 h over)."""
    n = now or now_et()
    out = []
    for r in current(q):
        if r["status"] != "open":
            continue
        try:
            due = parse_time(r["due_at"], n.tzinfo)
        except ValueError:
            continue
        if n > due:
            h = (n - due).total_seconds() / 3600.0
            out.append(dict(r, hours_over=round(h, 1), severe=bool(r["category"]) and h > SEVERE_AFTER_H))
    return out


def scan(text):
    return [m.group(0) for m in PROMISE.finditer(text or "")]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--queue", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a_ = sub.add_parser("add")
    for k in ("task", "owner", "due"):
        a_.add_argument("--" + k, required=True)
    for k in ("due-when", "category", "task-id", "promised-by"):
        a_.add_argument("--" + k, default="")
    l_ = sub.add_parser("list"); l_.add_argument("--all", action="store_true"); l_.add_argument("--json", action="store_true")
    o_ = sub.add_parser("overdue"); o_.add_argument("--json", action="store_true"); o_.add_argument("--now", default="")
    c_ = sub.add_parser("close"); c_.add_argument("id"); c_.add_argument("--proof", default=""); c_.add_argument("--decision", default="")
    s_ = sub.add_parser("scan"); s_.add_argument("--file", default="")
    a = ap.parse_args(argv)
    q = a.queue
    try:
        if a.cmd == "add":
            print(add(a.task, a.owner, a.due, a.due_when, a.category, a.task_id, a.promised_by, q=q))
        elif a.cmd == "list":
            rows = [r for r in current(q) if a.all or r["status"] == "open"]
            if a.json:
                print(json.dumps(rows, indent=1))
            else:
                for r in rows:
                    print("%s [%s] due %s owner %s%s%s: %s" % (r["id"], r["status"], r["due_at"], r["owner"], " cat " + r["category"] if r["category"] else "",
                                                               " (when: " + r["due_when"] + ")" if r["due_when"] else "", r["task"]))
        elif a.cmd == "overdue":
            now = parse_time(a.now) if a.now else None
            rows = overdue(q, now)
            if a.json:
                print(json.dumps(rows, indent=1))
            else:
                for r in rows:
                    print("%s OVERDUE %.1f h%s owner %s: %s" % (r["id"], r["hours_over"], " SEVERE" if r["severe"] else "", r["owner"], r["task"]))
                if not rows:
                    print("no overdue follow-ups")
            return 1 if rows else 0
        elif a.cmd == "close":
            print(a.id, close(a.id, a.proof, a.decision, q=q))
        elif a.cmd == "scan":
            text = Path(a.file).read_text(encoding="utf-8") if a.file else sys.stdin.read()
            hits = scan(text)
            for h in hits:
                print("untracked promise phrase: " + h)
            if hits:
                print("each one must become a tracked follow-up in the same turn: tools/followups.py add ...")
            return 1 if hits else 0
    except ValueError as e:
        print("followups: " + str(e), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
