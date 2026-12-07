#!/usr/bin/env python3
"""Post-incident learning layer (Rodney, voice, Dec 4 2026 7:31 PM ET; rule: rules/POST_INCIDENT_LEARNING_RULE.md).

Shared helper any lane can call after a fix or a failure. One learning row per incident, append only,
in state/learning_log.tsv, linked from the delegation log row by D-#### id (the link is written through
tools/delegation_log.py, the only writer of that file).

  incident_log.py record  --title T --delegation-id D-#### --root-cause ... --why-not-caught ... \
                          --fix ... --confidence ... --verify-status passed|pending|failed|partial \
                          [--verify-check ... --verify-result ...] [--keywords k1,k2,k3] [--patterns p1,p2]
  incident_log.py history --keywords k1,k2,k3 [--before "YYYY-MM-DD HH:MM"]   (prior attempts, auto search)
  incident_log.py amend   L-#### [--repeat yes|no|unknown] [--prior-attempts ...] [--review ok]
  incident_log.py verify  L-#### --status passed|failed|partial --check ... --result ...
  incident_log.py show L-####  |  list [--pending]  |  validate
  incident_log.py patterns [--write]        repeated patterns across every log, real counts only

Honesty rules enforced here: a row marked verify-status passed must carry a check and a result; pending rows
must not carry a result; fields never hold secrets, codes or em/en dashes. Unknown root cause is written
as UNKNOWN, never invented, and the row is flagged review=needed.
"""
from __future__ import annotations

import argparse
import collections
import csv
import fcntl
import io
import json
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

COLUMNS = ["lid", "rev", "recorded_at", "occurred_at", "title", "area", "delegation_id", "signature",
           "patterns", "root_cause", "why_not_caught", "prior_attempts", "repeat", "prior_refs", "new_fix",
           "confidence", "verify_status", "verify_check", "verify_result", "review", "written_by", "source_evidence"]
VERIFY_STATUSES = {"passed", "pending", "failed", "partial"}
REPEAT_VALUES = {"yes", "no", "unknown", "candidate"}
LID_RE = re.compile(r"^L-\d{4,}$")
DID_RE = re.compile(r"^D-\d{4,}$")
DASH_RE = re.compile("[\u2013\u2014]")
SECRET_RE = re.compile(r"(password|passcode|api[_ -]?key|secret|token)\s*[:=]\s*\S+|sk_(live|test)_\w+|\b\d{6}\b(?=.*\bcode\b)", re.I)
REQUIRED = ["title", "root_cause", "why_not_caught", "new_fix", "confidence"]


def queue(p=None) -> Path:
    return Path(p or os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")


def log_path(q) -> Path:
    return Path(q) / "state" / "learning_log.tsv"


def now_et() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")


def clean(v) -> str:
    return (str(v or "")).replace("\t", " ").replace("\r", " ").replace("\n", " ").strip()


@contextmanager
def locked(q):
    q = Path(q)
    (q / "state").mkdir(parents=True, exist_ok=True)
    fh = open(q / "state" / "learning_log.lock", "a")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()


def read_rows(q) -> list[dict]:
    p = log_path(q)
    if not p.exists() or p.stat().st_size == 0:
        return []
    return list(csv.DictReader(io.StringIO(p.read_text(encoding="utf-8")), delimiter="\t"))


def current(rows: list[dict]) -> list[dict]:
    cur: dict[str, dict] = {}
    for r in rows:
        k = r["lid"]
        if k not in cur or int(r["rev"]) >= int(cur[k]["rev"]):
            cur[k] = r
    return [cur[k] for k in sorted(cur, key=lambda x: int(x[2:]))]


def next_lid(rows) -> str:
    used = {int(r["lid"][2:]) for r in rows if LID_RE.match(r.get("lid", ""))}
    n = (max(used) if used else 0) + 1
    return f"L-{n:04d}"


def check_row(r: dict) -> list[str]:
    errs = []
    lid = r.get("lid", "")
    if not LID_RE.match(lid):
        errs.append(f"bad lid {lid!r}")
    if r.get("delegation_id") and not DID_RE.match(r["delegation_id"]):
        errs.append(f"{lid}: bad delegation_id {r['delegation_id']!r}")
    if r.get("verify_status") not in VERIFY_STATUSES:
        errs.append(f"{lid}: bad verify_status {r.get('verify_status')!r}")
    if r.get("repeat") not in REPEAT_VALUES:
        errs.append(f"{lid}: bad repeat {r.get('repeat')!r}")
    for k in REQUIRED:
        if not r.get(k):
            errs.append(f"{lid}: {k} is required")
    vs = r.get("verify_status")
    if vs in ("passed", "failed", "partial") and not (r.get("verify_check") and r.get("verify_result")):
        errs.append(f"{lid}: verify_status {vs} needs verify_check and verify_result")
    if vs == "pending" and r.get("verify_result"):
        errs.append(f"{lid}: pending verification must not carry a result")
    blob = " ".join(str(r.get(k, "")) for k in COLUMNS)
    if DASH_RE.search(blob):
        errs.append(f"{lid}: contains an em or en dash")
    if SECRET_RE.search(blob):
        errs.append(f"{lid}: looks like it contains a secret or code")
    return errs


def append(q, row: dict):
    errs = check_row(row)
    if errs:
        raise SystemExit("incident_log: " + "; ".join(errs))
    p = log_path(q)
    new = not p.exists() or p.stat().st_size == 0
    with open(p, "a", encoding="utf-8", newline="") as fh:
        if new:
            fh.write("\t".join(COLUMNS) + "\n")
        fh.write("\t".join(clean(row.get(c, "")) for c in COLUMNS) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


# ---------------------------------------------------------------- corpus (prior attempts and patterns)

DATE_RE = re.compile(r"(20\d\d-\d\d-\d\d)(?:[ T](\d\d:\d\d))?")


def _date(text: str) -> str:
    m = DATE_RE.search(text or "")
    return (m.group(1) + (" " + m.group(2) if m.group(2) else "")) if m else ""


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def corpus(q: Path, deep: bool = False):
    """Yield (source, ref, date, text). Latest revision of every id only. deep adds per-task folder files."""
    q = Path(q)
    # delegation log (current rows)
    try:
        import delegation_log as dl
        for r in dl.current(dl.read_rows(q)):
            yield ("delegation", r["id"], r.get("date_et", ""), " ".join(
                [r.get("task", ""), r.get("failure_reason", ""), r.get("learned", ""), r.get("evidence", "")]))
    except Exception:
        pass
    # learning log (current rows)
    for r in current(read_rows(q)):
        yield ("learning", r["lid"], r.get("occurred_at", ""), " ".join(
            [r.get("title", ""), r.get("root_cause", ""), r.get("new_fix", ""), r.get("signature", "")]))
    # postmortems (latest per id)
    pm = q / "state" / "postmortems.jsonl"
    if pm.exists():
        latest: dict[str, dict] = {}
        for line in _read(pm).splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("id"):
                latest[d["id"]] = d
        for pid, d in latest.items():
            txt = " ".join(str(d.get(k, "")) for k in
                           ("component", "symptom", "actual", "root_cause", "fix", "lesson", "why_original_fix_failed"))
            txt += " " + " ".join(map(str, d.get("attempts") or []))
            src = "postmortem-auto" if d.get("component") in ("attempts", "hold-resolver") else "postmortem"
            yield (src, pid, d.get("opened_at", ""), txt)
    # LESSONS.md bullets
    les = q / "LESSONS.md"
    if les.exists():
        for i, line in enumerate(_read(les).splitlines(), 1):
            if line.startswith("- ") and len(line) > 40:
                yield ("lesson", f"LESSONS.md:{i}", _date(line), line)
    # ALERT history (txt and cleared/handled copies)
    for p in sorted(q.glob("ALERT-*")):
        if p.is_file() and p.suffix in (".txt", ".cleared", ".flag", ".imsg") or ".flag." in p.name:
            if p.is_file() and p.stat().st_size < 20000:
                t = _read(p)
                yield ("alert", p.name, _date(t) or datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M"), t)
    for name in ("ATTEMPTS.md",):
        p = q / name
        for i, line in enumerate(_read(p).splitlines(), 1):
            if line.strip():
                yield ("attempts-root", f"{name}:{i}", _date(line), line)
    dec = q / "state" / "decision_log.tsv"
    for i, line in enumerate(_read(dec).splitlines()[1:], 2):
        yield ("decision", f"decision_log.tsv:{i}", _date(line), line)
    if deep:
        home = Path.home()
        bad = re.compile(r"^\s*STATUS:\s*(BLOCKED|FAILED|PARTIAL)", re.I)
        for d in sorted(home.glob("T-*")) + sorted(home.glob("COS-*")):
            if not d.is_dir():
                continue
            blob = []
            for fn in d.glob("RESULT*.md"):
                t = _read(fn)[:4000]
                if bad.search(t.splitlines()[0] if t.strip() else ""):
                    blob.append(t)
            if blob:
                att = d / "ATTEMPTS.md"
                if att.is_file():
                    blob.append(_read(att)[:3000])
                yield ("task-blocked", d.name, datetime.fromtimestamp(d.stat().st_mtime).strftime("%Y-%m-%d %H:%M"), " ".join(blob))


def find_prior(q: Path, keywords: list[str], before: str = "", limit: int = 8, min_hits: int | None = None,
               exclude_lid: str = "", exclude_did: str = ""):
    kws = [k.strip().lower() for k in keywords if k.strip()]
    if not kws:
        return []
    need = min_hits or (1 if len(kws) == 1 else 2 if len(kws) < 4 else 3)
    out = []
    for src, ref, date, text in corpus(q):
        if ref in (exclude_lid, exclude_did):
            continue
        low = text.lower()
        hits = [k for k in kws if k in low]
        if len(hits) < need:
            continue
        if before and date and date[:16] >= before[:16]:
            continue
        # snippet around first hit
        i = low.find(hits[0])
        snip = clean(text[max(0, i - 60): i + 160])
        out.append((len(hits), src, ref, date, snip))
    out.sort(key=lambda x: (-x[0], x[3] or "9999"))
    return out[:limit]


def summarize_prior(hits) -> tuple[str, str]:
    if not hits:
        return "No earlier log entry matched the keywords.", ""
    parts = [f"{ref} ({src}, {date[:10] or 'undated'}): {snip[:110]}" for _, src, ref, date, snip in hits[:5]]
    return " | ".join(parts), "; ".join(f"{ref}" for _, _, ref, _, _ in hits)


# ---------------------------------------------------------------- delegation link

def link_delegation(q: Path, did: str, lid: str) -> str:
    import delegation_log as dl
    cur = {r["id"]: r for r in dl.current(dl.read_rows(q))}
    if did not in cur:
        return f"no delegation row {did}; link not written"
    row = cur[did]
    if re.search(rf"\b{lid}\b", row.get("evidence", "")):
        return f"{did} already links {lid}"
    ev = (row.get("evidence", "") + "; " if row.get("evidence") else "") + f"learning {lid} in state/learning_log.tsv"
    cmd = [sys.executable, str(TOOLS / "delegation_log.py"), "--queue", str(q), "update", did,
           "--outcome", row["outcome"], "--evidence", ev, "--no-flag-check"]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        return f"link failed: {(p.stderr or p.stdout).strip()[:200]}"
    return f"linked {did} -> {lid} ({p.stdout.strip()})"


# ---------------------------------------------------------------- commands

def cmd_record(q: Path, a):
    kws = [k for k in (a.keywords or "").split(",") if k.strip()] or [w for w in re.findall(r"[A-Za-z][A-Za-z-]{4,}", a.title)][:4]
    occurred = a.occurred_at or now_et()
    root = a.root_cause or "UNKNOWN: root cause not yet established"
    unknown = root.startswith("UNKNOWN")
    hits = find_prior(q, kws, before=occurred, exclude_did=a.delegation_id or "")
    auto_prior, auto_refs = summarize_prior(hits)
    prior = a.prior_note or auto_prior
    repeat = a.repeat or ("candidate" if hits else "no")
    review = "needed" if (unknown or repeat == "candidate" or not a.why_not_caught) else "ok"
    with locked(q):
        rows = read_rows(q)
        lid = next_lid(rows)
        row = dict(lid=lid, rev="1", recorded_at=now_et(), occurred_at=occurred, title=a.title, area=a.area or "",
                   delegation_id=a.delegation_id or "", signature=",".join(k.strip().lower() for k in kws),
                   patterns=a.patterns or "", root_cause=root,
                   why_not_caught=a.why_not_caught or "UNKNOWN: not yet established",
                   prior_attempts=prior, repeat=repeat, prior_refs=a.prior_refs or auto_refs,
                   new_fix=a.fix, confidence=a.confidence, verify_status=a.verify_status,
                   verify_check=a.verify_check or "", verify_result=a.verify_result or "", review=review,
                   written_by=a.written_by or "incident_log", source_evidence=a.evidence or "")
        append(q, row)
    print(lid)
    if a.delegation_id and not a.no_link:
        print(link_delegation(q, a.delegation_id, lid))
    if repeat == "candidate":
        print("note: earlier matching entries found; a human or the calling lane should confirm repeat=yes/no with 'incident_log.py amend L-#### --repeat yes|no --prior-attempts ...'")
    return row


def cmd_verify(q: Path, a):
    with locked(q):
        cur = {r["lid"]: r for r in current(read_rows(q))}
        if a.lid not in cur:
            raise SystemExit(f"incident_log: no such id {a.lid}")
        r = dict(cur[a.lid])
        r.update(verify_status=a.status, verify_check=a.check, verify_result=a.result)
        if a.repeat:
            r["repeat"] = a.repeat
        if a.prior_note:
            r["prior_attempts"] = a.prior_note
        if a.review:
            r["review"] = a.review
        r["rev"] = str(int(r["rev"]) + 1)
        r["recorded_at"] = now_et()
        r["written_by"] = a.written_by or r.get("written_by", "incident_log")
        append(q, r)
    print(f"{a.lid} rev {r['rev']} verify {a.status}")


AMENDABLE = ["patterns", "root_cause", "why_not_caught", "prior_attempts", "repeat", "prior_refs", "new_fix",
             "confidence", "review", "source_evidence"]


def cmd_amend(q: Path, a):
    """Append a new revision that corrects judgement fields (prior-attempt history, repeat flag, review).
    Verification fields change only through 'verify'. History is never rewritten."""
    with locked(q):
        cur = {r["lid"]: r for r in current(read_rows(q))}
        if a.lid not in cur:
            raise SystemExit(f"incident_log: no such id {a.lid}")
        r = dict(cur[a.lid])
        changed = []
        for k in AMENDABLE:
            v = getattr(a, k, None)
            if v is not None:
                r[k] = v
                changed.append(k)
        if not changed:
            raise SystemExit("incident_log: nothing to amend")
        r["rev"] = str(int(r["rev"]) + 1)
        r["recorded_at"] = now_et()
        r["written_by"] = a.written_by or r.get("written_by", "incident_log")
        append(q, r)
    print(f"{a.lid} rev {r['rev']} amended: {', '.join(changed)}")


def cmd_history(q: Path, a):
    kws = [k for k in a.keywords.split(",") if k.strip()]
    hits = find_prior(q, kws, before=a.before or "", limit=a.limit)
    if not hits:
        print("no earlier entries matched")
    for n, src, ref, date, snip in hits:
        print(f"[{n}/{len(kws)}] {src:15} {ref:34} {date[:16]:16} {snip[:150]}")
    return 0


def cmd_show(q: Path, a):
    cur = {r["lid"]: r for r in current(read_rows(q))}
    if a.lid not in cur:
        raise SystemExit(f"incident_log: no such id {a.lid}")
    for c in COLUMNS:
        print(f"{c}: {cur[a.lid][c]}")


def cmd_list(q: Path, a):
    for r in current(read_rows(q)):
        if a.pending and r["verify_status"] != "pending":
            continue
        print(f"{r['lid']} rev{r['rev']} {r['delegation_id'] or '-':7} verify={r['verify_status']:8} repeat={r['repeat']:9} review={r['review']:6} {r['title'][:80]}")


def cmd_validate(q: Path, a=None):
    errs, seen = [], {}
    for r in read_rows(q):
        errs += check_row(r)
        prev = seen.get(r["lid"], 0)
        if int(r["rev"]) != prev + 1:
            errs.append(f"{r['lid']}: rev {r['rev']} follows {prev}")
        seen[r["lid"]] = int(r["rev"])
    try:
        import delegation_log as dl
        dids = {r["id"] for r in dl.read_rows(q)}
        for r in current(read_rows(q)):
            if r["delegation_id"] and r["delegation_id"] not in dids:
                errs.append(f"{r['lid']}: delegation_id {r['delegation_id']} has no delegation row")
    except Exception:
        pass
    for e in errs:
        print(e)
    print(f"incident_log validate: {len(seen)} incident(s), {len(errs)} problem(s)")
    return 1 if errs else 0


# ---------------------------------------------------------------- pattern mining

PATTERNS = {
    "browser-profile-login-block": (
        "Browser, profile or login blocks (isolated profile has no logins, browser host unavailable, not signed in)",
        r"not (signed|logged) in|login (is )?required|sign-?in (is )?required|session (has )?expired|"
        r"lastpass (is )?(not|un)available|lpass status[^.]{0,30}not logged|browser (access )?host (is |was )?unavailable|"
        r"no browsers|isolated (agent )?(browser )?profile[^.]{0,80}(shows log in|no login|lacks|without|not available|unavailable)|"
        r"(blocked|stopped) (at|on) (the )?[a-z ]{0,20}(login|password|sign-?in)|auth(entication)? (expired|required|blocked)|"
        r"requires (the )?(account )?password"),
    "stall-or-hang": (
        "Work that stalled, hung, sat unpicked or never ran (includes silent ones)",
        r"\bstall(ed|s)?\b|\bhung\b|sat idle|sat for \d|never (ran|launched|picked up)|skipped every pass|"
        r"run ended missing|verify was missing|no result\.md|dispatch-unparsed|not a parseable|did not auto-retry"),
    "multi-writer-shared-file": (
        "Several writers on one shared file or id (clobber, duplicate id, lost update)",
        r"clobber|overwritten by|wrote over|lost update|two writers|second writer|multiple writers|"
        r"duplicate d-\d|reused d-|hand.?written|wrong task|concurrent (edit|writ|change|update)|race condition|"
        r"writer collision"),
    "rule-not-enforced-in-code": (
        "A written rule that no code enforced (rule violated, guard missing)",
        r"(written|stated|documented) rule|rule (was )?(not|never) enforced|not enforced|no guard|guard (was )?missing|"
        r"(was|were) supposed to|should have been (blocked|held|stopped)|auto-?merge[^.]{0,60}before review|"
        r"prose only|violation of (the )?(rule|standing)"),
    "done-without-proof": (
        "Reported done or green without proof it works (exit code, CI green, looked failed but worked)",
        r"green ci is not|ci is not release evidence|looked failed|looked like it failed|process exit|"
        r"exit 0 (does|is) not|false (success|pass)\b|reported (done|success|merged)[^.]{0,30}(but|without|before)|"
        r"not reflected (by|in) production|verification gap|no smoke test|(claimed|labelled|labeled) (done|success)|"
        r"unverified success"),
    "idle-capacity-empty-queue": (
        "Capacity idle because the queue or refill sources were empty",
        r"queue_exhausted|lane_underutilized|explore_starved|sources produced nothing|staged nothing|"
        r"no unused (economic )?claude specs|below floor|< floor|idle (agent|lane|capacity)|empty queue"),
    "cpu-memory-strain": (
        "Host CPU or memory strain (Spotlight, Chrome, load)",
        r"spotlight|\bmds\b|mdworker|load average (of )?\d{2}|1 minute load \d{2}|chrome still has|swap pressure|"
        r"memory pressure|host.strain"),
}


def _regs():
    return {k: (d, re.compile(rx, re.I)) for k, (d, rx) in PATTERNS.items()}


def mine(q: Path, deep: bool = True):
    regs = _regs()
    by_pat: dict[str, dict[str, list]] = {k: collections.defaultdict(list) for k in regs}
    totals = collections.Counter()
    for src, ref, date, text in corpus(q, deep=deep):
        totals[src] += 1
        for k, (_, rx) in regs.items():
            if rx.search(text):
                by_pat[k][src].append((ref, date))
    return by_pat, totals


def event_counts(q: Path):
    """Counts of dispatcher event names in events.log (one grep -c each; events.log is large)."""
    p = Path(q) / "events.log"
    out = {}
    if not p.exists():
        return out
    first = last = ""
    try:
        with open(p, "r", errors="replace") as fh:
            first = fh.readline()[:19]
        with open(p, "rb") as fh:
            fh.seek(max(0, p.stat().st_size - 4096))
            last = fh.read().decode("utf-8", "replace").strip().splitlines()[-1][:19]
    except OSError:
        pass
    out["_range"] = f"{first} to {last}"
    for ev in ("dispatch-unparsed-task-folder", "dispatch-yielded", "attempt-requeued"):
        r = subprocess.run(["grep", "-c", "-F", ev, str(p)], capture_output=True, text=True)
        out[ev] = int((r.stdout or "0").strip() or 0)
    return out


def pm_recurrence(q: Path) -> dict:
    """Exact structured counts from the postmortem log: how often the existing system recorded a repeat."""
    latest: dict[str, dict] = {}
    for line in _read(Path(q) / "state" / "postmortems.jsonl").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("id"):
            latest[d["id"]] = d
    v = list(latest.values())
    return {"postmortems": len(v),
            "recurrence_count_gt0": sum(1 for d in v if (d.get("recurrence_count") or 0) > 0),
            "with_prior_pm_ids": sum(1 for d in v if d.get("prior_pm_ids")),
            "reopened": sum(1 for d in v if d.get("status") == "reopened"),
            "why_original_fix_failed_filled": sum(1 for d in v if d.get("why_original_fix_failed")),
            "open": sum(1 for d in v if d.get("status") == "open")}


def curated(q: Path):
    p = Path(q) / "state" / "learning_patterns.tsv"
    if not p.exists():
        return []
    return list(csv.DictReader(io.StringIO(_read(p)), delimiter="\t"))


def cmd_patterns(q: Path, a):
    by_pat, totals = mine(q, deep=not a.shallow)
    lines = [f"# Repeated patterns across incident sources ({now_et()} ET)", ""]
    cur = curated(q)
    if cur:
        lines += ["## Reviewed counts (state/learning_patterns.tsv, each row read and judged by hand)", ""]
        agg: dict[str, list] = collections.defaultdict(list)
        for r in cur:
            agg[r["pattern"]].append(r)
        for k, recs in sorted(agg.items(), key=lambda x: -len(x[1])):
            dates = sorted(r["date"] for r in recs)
            ex = ", ".join(f"{r['ref'][:40]} ({r['date']})" for r in recs[:3])
            lines.append(f"- {k}: {len(recs)} records on {len(set(dates))} distinct days, {dates[0]} to {dates[-1]}; e.g. {ex}")
        lines.append("")
    rec = pm_recurrence(q)
    lines += ["## Postmortem log structured fields (exact)", "- " + ", ".join(f"{k}={v}" for k, v in rec.items()), ""]
    lines += ["## Unreviewed keyword candidates (regex hits; noisy, use only to find rows to review)",
              "Counts are distinct records per source, never summed across sources.",
              "Sources scanned: " + ", ".join(f"{s}={n}" for s, n in sorted(totals.items())), ""]
    for k, (desc, _) in PATTERNS.items():
        srcs = by_pat[k]
        lines.append(f"## {k}: {desc}")
        if not srcs:
            lines += ["- no matches", ""]
            continue
        for s in sorted(srcs, key=lambda x: -len(srcs[x])):
            recs = srcs[s]
            dated = sorted(d[:10] for _, d in recs if d)
            span = f"{dated[0]} to {dated[-1]}" if dated else "undated"
            ex = ", ".join(f"{r}" for r, _ in recs[:4])
            lines.append(f"- {s}: {len(recs)} of {totals[s]} ({span}); e.g. {ex}")
        lines.append("")
    ev = event_counts(q)
    if ev:
        lines += ["## Dispatcher events.log (exact event counts)", f"- range {ev.pop('_range')}"]
        lines += [f"- {k}: {v}" for k, v in ev.items()]
    text = "\n".join(lines)
    print(text)
    if a.write:
        d = Path(q) / "reports" / "learning"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"patterns-{datetime.now().strftime('%Y%m%d-%H%M')}.md"
        p.write_text(text + "\n", encoding="utf-8")
        print(f"\nwrote {p}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--queue")
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("record")
    s.add_argument("--title", required=True)
    s.add_argument("--area")
    s.add_argument("--delegation-id")
    s.add_argument("--occurred-at")
    s.add_argument("--keywords", help="comma list used to search earlier attempts")
    s.add_argument("--patterns", help="comma list of pattern names (see patterns command)")
    s.add_argument("--root-cause")
    s.add_argument("--why-not-caught")
    s.add_argument("--prior-note", help="human judgement of the prior attempts; overrides the auto summary")
    s.add_argument("--prior-refs")
    s.add_argument("--repeat", choices=sorted(REPEAT_VALUES))
    s.add_argument("--fix", required=True)
    s.add_argument("--confidence", required=True)
    s.add_argument("--verify-status", required=True, choices=sorted(VERIFY_STATUSES))
    s.add_argument("--verify-check")
    s.add_argument("--verify-result")
    s.add_argument("--evidence")
    s.add_argument("--written-by")
    s.add_argument("--no-link", action="store_true")
    s = sp.add_parser("verify")
    s.add_argument("lid")
    s.add_argument("--status", required=True, choices=["passed", "failed", "partial"])
    s.add_argument("--check", required=True)
    s.add_argument("--result", required=True)
    s.add_argument("--repeat", choices=sorted(REPEAT_VALUES))
    s.add_argument("--prior-note")
    s.add_argument("--review", choices=["ok", "needed"])
    s.add_argument("--written-by")
    s = sp.add_parser("amend")
    s.add_argument("lid")
    for k in AMENDABLE:
        s.add_argument("--" + k.replace("_", "-"), dest=k)
    s.add_argument("--written-by")
    s = sp.add_parser("history")
    s.add_argument("--keywords", required=True)
    s.add_argument("--before")
    s.add_argument("--limit", type=int, default=8)
    s = sp.add_parser("show"); s.add_argument("lid")
    s = sp.add_parser("list"); s.add_argument("--pending", action="store_true")
    sp.add_parser("validate")
    s = sp.add_parser("patterns")
    s.add_argument("--write", action="store_true")
    s.add_argument("--shallow", action="store_true", help="skip per-task folder files (faster)")
    a = ap.parse_args(argv)
    q = queue(a.queue)
    if a.cmd == "record":
        cmd_record(q, a); return 0
    if a.cmd == "verify":
        cmd_verify(q, a); return 0
    if a.cmd == "amend":
        cmd_amend(q, a); return 0
    if a.cmd == "history":
        return cmd_history(q, a)
    if a.cmd == "show":
        cmd_show(q, a); return 0
    if a.cmd == "list":
        cmd_list(q, a); return 0
    if a.cmd == "validate":
        return cmd_validate(q)
    if a.cmd == "patterns":
        return cmd_patterns(q, a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
