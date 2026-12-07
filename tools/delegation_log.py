#!/usr/bin/env python3
"""Delegation success and failure log (rules/DELEGATION_LOG_RULE.md, schema_version 2, Dec 4 2026).

Source of truth: ~/agent-queue/state/delegation_log.tsv. APPEND ONLY. Every add or update appends a
new revision line (same id, rev + 1); the current state of a task is its highest rev. History is never
rewritten or deleted. Writes take an exclusive lock (state/delegation_log.lock).

Usage:
  delegation_log.py add --task "..." --task-type booking/appointment --bot Instinct --tool Squire [--delegated-by "Chief of Staff"] [--evidence ...] [--learned ...]
  delegation_log.py update D-0001 --outcome success|partial|failed|pending|cancelled [--failure-reason ...] [--learned ...] [--evidence ...]
      success needs proof (rules/PROOF_OF_WORK_RULE.md): [--proof-spec JSON | --proof-dir TICKETDIR | --proof "checkable reference"]
      enforced when state/PROOF_GATE_MODE says mode=enforce; a failed smoke test records outcome failed with the reason
  delegation_log.py current [--json]      latest revision per id
  delegation_log.py history D-0001        every revision of one id
  delegation_log.py snapshot              dated copy to state/delegation_log_history/ (idempotent per day)
  delegation_log.py validate              exit 1 on a schema problem
  delegation_log.py migrate               one-time v1 to v2 (adds rev and recorded_at); backs up first
  delegation_log.py reassign D-0018 --recorded-at "YYYY-MM-DD HH:MM" --to D-0019 --reason "..."
Options: --queue PATH (default $AGENT_QUEUE or ~/agent-queue). No secrets, passwords, codes or message bodies.

Writes take an exclusive lock on both state/delegation_log.lock and the TSV inode so two writers
cannot issue the same D-####. A mistaken duplicate id is never rewritten: record it with reassign,
which appends state/delegation_log_corrections.tsv; validate then skips that historical row.
"""
import argparse, csv, fcntl, io, json, os, re, shutil, sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

SCHEMA_VERSION = 2
COLUMNS = ["id", "date_et", "task", "task_type", "bot", "tool", "outcome", "failure_reason",
           "learned", "delegated_by", "evidence", "rev", "recorded_at"]
V1_COLUMNS = COLUMNS[:11]
OUTCOMES = {"pending", "success", "partial", "failed", "cancelled"}
FINISHED = {"success", "partial", "failed"}
# Dec 4 2026 (Rodney 9:10 PM, zombie-loop fix): every non-success, non-pending write carries an explicit
# failure_reason. A blank one is auto-filled from the evidence (RESULT.md / YIELD.md / HOLD in a ticket folder
# named in the evidence); if nothing concrete is found the write is refused. "blocked" is accepted as input and
# recorded as failed with a "blocked: " reason, so readers keep the five outcomes.
NEEDS_REASON = {"partial", "failed", "cancelled"}
OUTCOME_ALIASES = {"blocked": "failed"}
TICKET_PATH_RE = re.compile(r"(~?/[^\s;|,]+|(?:agent-queue/)?(?:ready|next-queue|completed|failed|held|cancelled|superseded|parked)/T-[\w.-]+)")
KNOWN_BOTS = {"codex", "codex cloud", "muse", "instinct", "chatgpt", "dots", "chatgpt/dots", "claude code",
              "claude", "gemini", "grok bot", "chief of staff", "jobs", "products", "launch lead", "mini ops",
              "content engine", "revenue ops"}
ID_RE = re.compile(r"^D-\d{4,}$")
DASH_RE = re.compile("[\u2013\u2014]")
SECRET_RE = re.compile(r"(password|passcode|api[_ -]?key|secret|token)\s*[:=]\s*\S+|sk_(live|test)_\w+|\b\d{6}\b(?=.*\bcode\b)", re.I)


def queue(p=None):
    return Path(p or os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")


def log_path(q):
    return q / "state" / "delegation_log.tsv"


def now_et():
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")


@contextmanager
def locked(q):
    # Exclusive lock for add/update/reassign. Holds both the lock file and the TSV inode.
    # The sidecar lock serializes official writers. Flocking the TSV itself also serializes any
    # other process that locks the same file, so two writers cannot mint the same D-####.
    q = Path(q)
    (q / "state").mkdir(parents=True, exist_ok=True)
    lp = q / "state" / "delegation_log.lock"
    tsv = log_path(q)
    lock_fh = open(lp, "a")
    tsv_fd = None
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX)
        tsv_fd = os.open(str(tsv), os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(tsv_fd, fcntl.LOCK_EX)
        yield
    finally:
        if tsv_fd is not None:
            try:
                fcntl.flock(tsv_fd, fcntl.LOCK_UN)
            finally:
                os.close(tsv_fd)
        try:
            fcntl.flock(lock_fh, fcntl.LOCK_UN)
        finally:
            lock_fh.close()


def read_rows(q):
    p = log_path(q)
    if not p.exists():
        return []
    rows = list(csv.DictReader(io.StringIO(p.read_text(encoding="utf-8")), delimiter="\t"))
    for r in rows:
        r.setdefault("rev", "1")
        r["rev"] = r.get("rev") or "1"
        r.setdefault("recorded_at", r.get("date_et", ""))
    return rows


def current(rows):
    cur = {}
    for r in rows:
        k = r["id"]
        if k not in cur or int(r["rev"]) >= int(cur[k]["rev"]):
            cur[k] = r
    return [cur[k] for k in sorted(cur, key=lambda x: int(x[2:]))]


def clean(v):
    v = (v or "").replace("\t", " ").replace("\r", " ").replace("\n", " ").strip()
    return v


def check_row(r):
    errs = []
    if not ID_RE.match(r.get("id", "")):
        errs.append(f"bad id {r.get('id')!r}")
    if r.get("outcome") not in OUTCOMES:
        errs.append(f"{r.get('id')}: bad outcome {r.get('outcome')!r}")
    for k in ("task", "task_type", "bot", "tool", "date_et"):
        if not r.get(k):
            errs.append(f"{r.get('id')}: {k} is required")
    if r.get("outcome") == "failed" and not (r.get("failure_reason") or "").strip():
        errs.append(f"{r.get('id')}: failed needs failure_reason")
    blob = " ".join(str(r.get(k, "")) for k in COLUMNS)
    if DASH_RE.search(blob):
        errs.append(f"{r.get('id')}: contains an em or en dash")
    if SECRET_RE.search(blob):
        errs.append(f"{r.get('id')}: looks like it contains a secret or code")
    return errs


def append(q, row):
    errs = check_row(row)
    if row.get("outcome") in NEEDS_REASON and not (row.get("failure_reason") or "").strip():
        errs.append(f"{row.get('id')}: {row.get('outcome')} needs an explicit failure_reason (no blanks)")
    if errs:
        raise SystemExit("delegation_log: " + "; ".join(errs))
    p = log_path(q)
    new = not p.exists() or p.stat().st_size == 0
    with open(p, "a", encoding="utf-8", newline="") as fh:
        if new:
            fh.write("\t".join(COLUMNS) + "\n")
        fh.write("\t".join(clean(row.get(c, "")) for c in COLUMNS) + "\n")
        fh.flush(); os.fsync(fh.fileno())


def header_ok(q):
    p = log_path(q)
    if not p.exists():
        return True
    first = p.read_text(encoding="utf-8").splitlines()[:1]
    return not first or first[0].split("\t") == COLUMNS


CORRECTION_COLUMNS = ["original_id", "original_recorded_at", "reassigned_to", "reason", "written_at", "written_by"]


def corrections_path(q):
    return Path(q) / "state" / "delegation_log_corrections.tsv"


def read_corrections(q):
    p = corrections_path(q)
    if not p.exists() or p.stat().st_size == 0:
        return []
    return list(csv.DictReader(io.StringIO(p.read_text(encoding="utf-8")), delimiter="\t"))


def row_reassigned(r, corrections=None, q=None):
    if corrections is None:
        corrections = read_corrections(q)
    rec_at = (r.get("recorded_at") or "").strip()
    for c in corrections:
        if c.get("original_id") == r.get("id") and (c.get("original_recorded_at") or "").strip() == rec_at:
            return c
    return None


def next_free_id(rows):
    """Next unused D-####, computed only while the caller holds locked(). Never reuses an existing id."""
    used = set()
    for r in rows:
        ident = r.get("id") or ""
        if ID_RE.match(ident):
            used.add(int(ident[2:]))
    n = (max(used) if used else 0) + 1
    while n in used:
        n += 1
    return f"D-{n:04d}"


def append_correction(q, row):
    p = corrections_path(q)
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.exists() or p.stat().st_size == 0
    with open(p, "a", encoding="utf-8", newline="") as fh:
        if new:
            fh.write("\t".join(CORRECTION_COLUMNS) + "\n")
        fh.write("\t".join(clean(row.get(c, "")) for c in CORRECTION_COLUMNS) + "\n")
        fh.flush(); os.fsync(fh.fileno())


def cmd_add(q, a):
    with locked(q):
        if not header_ok(q):
            raise SystemExit("delegation_log: run 'migrate' first (header is not schema v2)")
        rows = read_rows(q)
        ident = next_free_id(rows)
        ts = now_et()
        row = dict(id=ident, date_et=a.date or ts, task=a.task, task_type=a.task_type, bot=a.bot,
                   tool=a.tool, outcome="pending", failure_reason="", learned=a.learned or "",
                   delegated_by=a.delegated_by, evidence=a.evidence or "", rev="1", recorded_at=ts)
        append(q, row)
    print(row["id"])
    if not getattr(a, "no_advice", False):
        try:  # t2210u area 3: history-backed route advice before the work starts (stderr; stdout stays the id)
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import route_advisor as _ra
            print(_ra.summary_line(_ra.advise(a.task, a.task_type, f"{a.bot}|{a.tool}", q)), file=sys.stderr)
        except Exception as e:  # noqa: BLE001 - advice never blocks logging
            print(f"route_advisor unavailable: {type(e).__name__}", file=sys.stderr)
    return row


def proof_gate(q, a):
    """rules/PROOF_OF_WORK_RULE.md: a success needs a passing type-specific smoke test. Runs outside the
    lock (it may use the network). Returns (outcome, failure_reason, evidence_suffix, exit_code).
    exit_code 3 = refused (no proof supplied, row left unchanged), 1 = smoke test failed (row recorded failed)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import proof_of_work as pow_
    except Exception as e:  # the gate must not make the log unwritable; say so loudly
        print(f"delegation_log: proof gate unavailable ({e}); success recorded unverified", file=sys.stderr)
        return a.outcome, None, " | proof gate unavailable", 0
    rows = {r["id"]: r for r in current(read_rows(q))}
    if a.id not in rows:
        return a.outcome, None, "", 0  # cmd_update reports the missing id
    cfg = pow_.mode_config(q)
    ev = pow_.gate_for_log(rows[a.id].get("task_type", ""), spec=a.proof_spec, proof_dir=a.proof_dir,
                           proof_text=a.proof, queue=q,
                           evidence_hint=(a.evidence or "") + " " + (rows[a.id].get("evidence") or ""))
    line = ev.get("evidence_line", "")
    stored = ""
    try:
        d = q / "state" / "proof"
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{a.id}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
        f.write_text(json.dumps(ev, indent=2, default=str) + "\n")
        stored = f" (state/proof/{f.name})"
    except OSError:
        pass
    is_unknown = ev.get("type") == "unknown"
    mode = cfg["unknown"] if (is_unknown and not ev.get("supplied")) else cfg["mode"]
    if ev["ok"]:
        return a.outcome, None, " | " + line + stored, 0
    why = pow_.clean_reason(ev.get("reason") or "proof not supplied", 250)
    if mode != "enforce":
        print(f"delegation_log: proof gate WARN (not enforced): {why}", file=sys.stderr)
        return a.outcome, None, " | " + pow_.clean_reason("proof NOT verified (warn mode): " + why, 250) + stored, 0
    if not ev.get("supplied"):
        print(f"delegation_log: success REFUSED for {a.id}, no proof: {why}. Re-run update with --proof-spec JSON "
              f"or --proof-dir TICKETDIR (type {ev.get('type')}); unknown task types take --proof 'checkable reference'. "
              "See rules/PROOF_OF_WORK_RULE.md.", file=sys.stderr)
        return None, None, "", 3
    print(f"delegation_log: proof gate FAILED for {a.id}: {why}. Recording failed.", file=sys.stderr)
    return "failed", "proof gate: " + why, " | " + line + stored, 1


def _evidence_dirs(q, evidence):
    out = []
    home = Path.home()
    for m in TICKET_PATH_RE.finditer(evidence or ""):
        raw = m.group(1).rstrip(".:)")
        if raw.startswith("~/"):
            cand = home / raw[2:]
        elif raw.startswith("/"):
            cand = Path(raw)
        else:
            cand = Path(q) / raw.replace("agent-queue/", "", 1)
        for c in (cand, cand.parent):
            if c.is_dir() and c not in out and c != Path("/") and c != home:
                out.append(c)
                break
    return out


def derive_reason(q, row, outcome):
    """Concrete reason from the evidence, or "" when there is none. Never invents one."""
    for d in _evidence_dirs(q, row.get("evidence", "")):
        for name in ("RESULT.md", "RESULT.cloud.md", "PARKED.md", "YIELD.md", "HOLD", "BLOCKED.md"):
            f = d / name
            if not f.is_file():
                continue
            lines = [l.strip() for l in f.read_text(errors="replace").splitlines() if l.strip()]
            if not lines:
                continue
            head = lines[0]
            detail = next((l for l in lines[1:] if not l.startswith("#")), "")
            text = f"{d.name}/{name}: {head}" + (f"; {detail}" if detail else "")
            return clean(DASH_RE.sub(",", text))[:280]
    return ""


def cmd_update(q, a):
    if a.outcome in OUTCOME_ALIASES:
        orig = a.outcome
        a.outcome = OUTCOME_ALIASES[orig]
        if a.failure_reason and not a.failure_reason.lower().startswith(orig):
            a.failure_reason = f"{orig}: {a.failure_reason}"
    gate_rc = 0
    gate_outcome, gate_reason, gate_ev = a.outcome, None, ""
    if a.outcome == "success":
        gate_outcome, gate_reason, gate_ev, gate_rc = proof_gate(q, a)
        if gate_outcome is None:
            raise SystemExit(gate_rc)
    with locked(q):
        if not header_ok(q):
            raise SystemExit("delegation_log: run 'migrate' first (header is not schema v2)")
        cur = {r["id"]: r for r in current(read_rows(q))}
        if a.id not in cur:
            raise SystemExit(f"delegation_log: no such id {a.id}")
        row = dict(cur[a.id])
        row["outcome"] = gate_outcome
        for k, v in (("failure_reason", a.failure_reason), ("learned", a.learned), ("evidence", a.evidence)):
            if v is not None:
                row[k] = v
        if gate_reason:
            row["failure_reason"] = gate_reason
        if row["outcome"] in NEEDS_REASON:
            if not (row.get("failure_reason") or "").strip():
                row["failure_reason"] = derive_reason(q, row, row["outcome"])
            if not row["failure_reason"].strip():
                raise SystemExit(f"delegation_log: {a.id} {row['outcome']} refused: pass --failure-reason with the "
                                 "concrete cause (no blank reasons; none found in the evidence either)")
        if gate_ev:
            row["evidence"] = (row.get("evidence") or "") + gate_ev
        row["rev"] = str(int(row["rev"]) + 1)
        row["recorded_at"] = now_et()
        append(q, row)
    print(f"{a.id} rev {row['rev']} {row['outcome']}")
    if row["outcome"] in FINISHED and not a.no_flag_check:
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import reliability_report
            reliability_report.raise_flags(q, notify=not a.no_notify)
        except Exception as e:  # flag check must never lose the logged outcome
            print(f"delegation_log: flag check skipped ({e})", file=sys.stderr)
    if gate_rc:
        raise SystemExit(gate_rc)
    return row


def cmd_snapshot(q, a):
    src = log_path(q)
    d = q / "state" / "delegation_log_history"
    d.mkdir(parents=True, exist_ok=True)
    dst = d / f"delegation_log-{a.date or datetime.now().strftime('%Y-%m-%d')}.tsv"
    if dst.exists() and dst.read_bytes() == src.read_bytes():
        print(f"unchanged {dst}"); return dst
    if dst.exists():
        dst = dst.with_name(dst.stem + datetime.now().strftime("-%H%M%S") + ".tsv")
    shutil.copy2(src, dst)
    print(f"snapshot {dst}")
    return dst


def cmd_reassign(q, a):
    # Append a correction row. The original log line is never rewritten or deleted.
    reason = clean(a.reason)
    recorded = clean(a.recorded_at)
    target = clean(a.to)
    original = clean(a.id)
    if not ID_RE.match(original) or not ID_RE.match(target):
        raise SystemExit("delegation_log: reassign requires D-#### ids")
    if original == target:
        raise SystemExit("delegation_log: reassign target must be a different id")
    if not recorded:
        raise SystemExit("delegation_log: --recorded-at is required")
    if not reason:
        raise SystemExit("delegation_log: --reason is required")
    with locked(q):
        rows = read_rows(q)
        src = [r for r in rows if r.get("id") == original and (r.get("recorded_at") or "").strip() == recorded]
        if not src:
            raise SystemExit(f"delegation_log: no {original} row with recorded_at {recorded}")
        if not any(r.get("id") == target for r in rows):
            raise SystemExit(f"delegation_log: target {target} does not exist yet")
        existing = read_corrections(q)
        for c in existing:
            if c.get("original_id") == original and (c.get("original_recorded_at") or "").strip() == recorded:
                print(f"already reassigned {original} at {recorded} -> {c.get('reassigned_to')}")
                return c
        blob = " ".join([original, recorded, target, reason])
        if DASH_RE.search(blob):
            raise SystemExit("delegation_log: contains an em or en dash")
        if SECRET_RE.search(blob):
            raise SystemExit("delegation_log: looks like it contains a secret or code")
        row = dict(original_id=original, original_recorded_at=recorded, reassigned_to=target,
                   reason=reason, written_at=now_et(), written_by=a.written_by or "Chief of Staff")
        append_correction(q, row)
    print(f"reassigned {original} at {recorded} -> {target}")
    return row


def cmd_validate(q, a=None):
    errs = []
    if not header_ok(q):
        errs.append("header is not schema v2")
    corrections = read_corrections(q)
    seen = {}
    skipped = 0
    for r in read_rows(q):
        errs += check_row(r)
        if row_reassigned(r, corrections):
            skipped += 1
            continue
        prev = seen.get(r["id"], 0)
        if int(r["rev"]) != prev + 1:
            errs.append(f"{r['id']}: rev {r['rev']} follows {prev}")
        seen[r["id"]] = int(r["rev"])
    for r in current([r for r in read_rows(q) if not row_reassigned(r, corrections)]):
        if r.get("outcome") in NEEDS_REASON and not (r.get("failure_reason") or "").strip():
            errs.append(f"{r['id']}: current {r['outcome']} has a blank failure_reason")
    for e in errs:
        print(e)
    extra = f", {skipped} reassigned row(s) skipped" if skipped else ""
    print(f"delegation_log validate: {len(seen)} task(s), {len(errs)} problem(s){extra}")
    return 1 if errs else 0


def cmd_migrate(q, a=None):
    p = log_path(q)
    with locked(q):
        text = p.read_text(encoding="utf-8")
        lines = text.splitlines()
        if lines and lines[0].split("\t") == COLUMNS:
            print("already schema v2"); return 0
        if not lines or lines[0].split("\t") != V1_COLUMNS:
            raise SystemExit("delegation_log: unknown header, not migrating")
        bak = p.with_name(p.name + ".pre-v2-" + datetime.now().strftime("%Y%m%d%H%M%S"))
        shutil.copy2(p, bak)
        out = ["\t".join(COLUMNS)]
        for ln in lines[1:]:
            if not ln.strip():
                continue
            parts = (ln.split("\t") + [""] * 11)[:11]
            out.append("\t".join(parts + ["1", parts[1]]))
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
        os.replace(tmp, p)
    print(f"migrated to schema v2 (backup {bak.name})")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--queue")
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("add")
    s.add_argument("--task", required=True); s.add_argument("--task-type", required=True)
    s.add_argument("--bot", required=True); s.add_argument("--tool", required=True)
    s.add_argument("--delegated-by", default="Chief of Staff"); s.add_argument("--evidence")
    s.add_argument("--no-advice", action="store_true", help="skip the route_advisor line on stderr")
    s.add_argument("--learned"); s.add_argument("--date")
    s = sp.add_parser("update")
    s.add_argument("id"); s.add_argument("--outcome", required=True, choices=sorted(OUTCOMES | set(OUTCOME_ALIASES)))
    s.add_argument("--failure-reason"); s.add_argument("--learned"); s.add_argument("--evidence")
    s.add_argument("--proof-spec", help="JSON proof for a success (rules/PROOF_OF_WORK_RULE.md), e.g. {\"type\":\"deploy\",\"url\":...,\"marker\":...}")
    s.add_argument("--proof-dir", help="ticket folder holding PROOF.json; the gate runs on it")
    s.add_argument("--proof", help="explicit proof text with a checkable reference (task types with no smoke test)")
    s.add_argument("--no-notify", action="store_true", help="queue review items but skip the needs-rodney gate")
    s.add_argument("--no-flag-check", action="store_true")
    s = sp.add_parser("current"); s.add_argument("--json", action="store_true")
    s = sp.add_parser("history"); s.add_argument("id")
    s = sp.add_parser("snapshot"); s.add_argument("--date")
    sp.add_parser("validate"); sp.add_parser("migrate")
    s = sp.add_parser("reassign")
    s.add_argument("id")
    s.add_argument("--recorded-at", required=True)
    s.add_argument("--to", required=True)
    s.add_argument("--reason", required=True)
    s.add_argument("--written-by", default="Chief of Staff")

    a = ap.parse_args(argv)
    q = queue(a.queue)
    if a.cmd == "add": cmd_add(q, a); return 0
    if a.cmd == "update": cmd_update(q, a); return 0
    if a.cmd == "snapshot": cmd_snapshot(q, a); return 0
    if a.cmd == "validate": return cmd_validate(q)
    if a.cmd == "migrate": return cmd_migrate(q)
    if a.cmd == "reassign":
        cmd_reassign(q, a)
        return 0
    rows = read_rows(q)
    if a.cmd == "history":
        rows = [r for r in rows if r["id"] == a.id]
        for c in read_corrections(q):
            if c.get("original_id") == a.id or c.get("reassigned_to") == a.id:
                print(f"correction: {c.get('original_id')} recorded_at {c.get('original_recorded_at')} "
                      f"reassigned to {c.get('reassigned_to')}: {c.get('reason')}")
    else:
        rows = current(rows)
    if getattr(a, "json", False):
        print(json.dumps(rows, indent=1))
    else:
        for r in rows:
            print(f"{r['id']} rev{r['rev']} {r['outcome']:9} {r['bot']:12} {r['task_type']:20} {r['task'][:70]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
