#!/usr/bin/env python3
"""Generated, read-only search indexes over the authoritative records (never edits them).

docs/LESSONS_INDEX.tsv  one row per LESSONS.md bullet or paragraph: line, section, date, task ids,
                        links, and dup_of (the earlier entry it repeats), so duplicates are linked, not deleted.
docs/TASK_INDEX.tsv     one row per T-* task folder: status, result link, and counts of lessons, distribution
                        rows and asks that mention the task, linking tasks, decisions and results.
docs/LESSONS_STATUS.tsv  one row per LESSONS.md "## " lesson: status hypothesis|proven|retired, the change it caused
                        (existing tools/tests files or a TASK_RULES section sharing its turn/task ids), outcome check
                        date, the alert it maps to and that alert's hourly rate before vs after the lesson. Flags:
                        NO_CHANGE (recorded, never applied) and REPEAT (failure continues after the lesson).
docs/LESSONS_DIGEST.md  the short file agents read instead of all of LESSONS.md (Rodney directive, Nov 24 2026).
A "Status: retired|proven|hypothesis <why>" line inside a lesson overrides the computed status (history is kept).
Usage: docs_index.py [--queue DIR] [--home DIR] [--stats]
"""
import argparse, csv, hashlib, os, re, sys, tempfile
from pathlib import Path

TID = re.compile(r"\bT-(\d{1,5})\b")
URL = re.compile(r"https?://[^\s<>\])\"']+")
DATE = re.compile(r"(20\d\d-\d\d-\d\d|(?:Nov|Dec) \d{1,2},? 2026)")
WORD = re.compile(r"[a-z0-9']+")


def norm_words(text):
    return [w for w in WORD.findall(text.lower()) if len(w) > 2]


def lessons_rows(text):
    rows, section, seen = [], "", []
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if s.startswith("## "):
            section = s[3:].strip()
            continue
        if not s or s.startswith("#") or len(s) < 25:
            continue
        words = norm_words(s)[:40]
        wset = set(words)
        dup = ""
        if len(wset) >= 10:
            for pid, pset in seen:
                inter = len(wset & pset)
                if inter / len(wset | pset) >= 0.45:
                    dup = pid
                    break
        eid = f"L{n:04d}"
        seen.append((eid, wset)) if len(wset) >= 10 else None
        m = DATE.search(s) or DATE.search(section)
        rows.append([eid, n, section[:90], m.group(1) if m else "",
                     " ".join(sorted({f"T-{t}" for t in TID.findall(s)}))[:120],
                     len(URL.findall(s)), dup, hashlib.sha1(s.encode()).hexdigest()[:10],
                     s.replace("\t", " ")[:200]])
    return rows


def _queue_task_roots(queue, home):
    """Active queue folders only. Home leftovers are handled incrementally."""
    roots = [queue / rel for rel in ("ready", "held", "parked", "canceled", "cancelled", "superseded", "completed")]
    return [r for r in roots if r.is_dir()]


def _recent_home_task_ids(home, max_age=7 * 24 * 3600):
    ids = set()
    cutoff = __import__("time").time() - max_age
    try:
        import os
        with os.scandir(home) as it:
            for entry in it:
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    m = re.match(r"T-(\d+)", entry.name)
                    if not m:
                        continue
                    if entry.stat(follow_symlinks=False).st_mtime < cutoff:
                        continue
                    ids.add(int(m.group(1)))
                except OSError:
                    continue
    except OSError:
        pass
    return ids


def _load_task_index_rows(path):
    rows = {}
    p = Path(path)
    if not p.is_file():
        return rows
    try:
        with p.open(encoding="utf-8", errors="replace", newline="") as fh:
            reader = csv.reader(fh, delimiter="\t")
            header = next(reader, None)
            for row in reader:
                if not row:
                    continue
                m = re.match(r"T-(\d+)", row[0])
                if m:
                    rows[int(m.group(1))] = row
    except OSError:
        return {}
    return rows


def task_rows(queue, home, lessons_text, dist_text, asks_text):
    """Build TASK_INDEX rows without rescanning every leftover T-* under home.

    A full home glob plus board_backfill_extract.record() per id was taking
    15-20+ minutes on ~10k leftover ticket dirs (Nov 27 2026). Recompute only
    queue folders and recently touched home dirs; keep prior index rows for
    the rest.
    """
    sys.path.insert(0, str(queue / "tools"))
    import board_backfill_extract as bx
    ids = set()
    for root in _queue_task_roots(queue, home):
        try:
            for d in root.iterdir():
                m = re.match(r"T-(\d+)", d.name)
                if d.is_dir() and m:
                    ids.add(int(m.group(1)))
        except OSError:
            continue
    ids |= _recent_home_task_ids(home)
    prior = _load_task_index_rows(Path(queue) / "docs" / "TASK_INDEX.tsv")
    lc = count_mentions(lessons_text); dc = count_mentions(dist_text); ac = count_mentions(asks_text)
    oc = bx.outcomes()
    out_map = dict(prior)
    for n in sorted(ids):
        r = bx.record(n, oc.get(f"T-{n}"))
        if not r:
            continue
        out_map[n] = [r["id"], r["status"], r["area"], r["agent"], r["done"], r["link"][:200], r["folder"],
                      lc.get(n, 0), dc.get(n, 0), ac.get(n, 0), r["flags"][:160]]
    # Refresh mention counts on kept rows so lessons still link.
    for n, row in list(out_map.items()):
        if n in ids:
            continue
        if len(row) >= 11:
            row = list(row)
            row[7] = lc.get(n, 0)
            row[8] = dc.get(n, 0)
            row[9] = ac.get(n, 0)
            out_map[n] = row
    return [out_map[n] for n in sorted(out_map)]


def count_mentions(text):
    c = {}
    for line in text.splitlines():
        for t in set(TID.findall(line)):
            c[int(t)] = c.get(int(t), 0) + 1
    return c


def write_tsv(path, header, rows):
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix="." + path.name, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter="\t", lineterminator="\n")
        w.writerow(header); w.writerows(rows)
    os.replace(tmp, path)


def rd(p):
    try:
        return Path(p).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


# ---- Learning loop (Rodney directive Nov 24 2026: "a lesson isn't learned until it changes future behavior") ----
ALERT_MAP = [  # (alert key in alerts.log, pattern on the lesson title + opening)
    ("GSYNC", r"google (?:sync|write)|gsync|google_outbox|sheets? (?:write|sync)"),
    ("SPOTLIGHT", r"spotlight|\bmds\b"),
    ("GEMINI-QUOTA", r"gemini quota"),
    ("CODEX-DOWN", r"codex (?:usage limit|down)|usage limit hit"),
    ("DOCS-STALE", r"living doc|docs_freshness|skipped doc"),
    ("CHROME", r"chrome (?:pressure|heavy|reaper|renderer)"),
    ("DISCOVERY", r"discovery ran dry|discovery (?:dry|empty)"),
    ("IDLE", r"\bidle\b"),
    ("STALL", r"\bstalls?\b"),
    ("DEAD", r"\bDEAD\b|dead job"),
    ("CAPACITY", r"\bcapacity\b|allocation starved"),
    ("AGENT-QUESTION", r"agent question|agent_auto_answer"),
]
FILE_RE = re.compile(r"((?:tools|tests)/[\w./-]+\.(?:py|mjs|sh)|\b[\w-]+\.(?:py|mjs|sh)\b)")
TURN_RE = re.compile(r"\bt\d{3,5}u\b|\bT-\d{3,5}\b")
STATUS_RE = re.compile(r"^\s*-?\s*Status:\s*(hypothesis|proven|retired)\b[:\s]*(.*)$", re.I | re.M)
MON = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def parse_when(text):
    """Lesson heading date/time -> naive ET datetime (None when absent)."""
    import datetime as _dt
    t = text[:160]
    m = re.search(r"(20\d\d)-(\d\d)-(\d\d)(?:[ T]+(\d{1,2}):(\d\d)(?::\d\d)?\s*(AM|PM)?)?", t, re.I)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3)); hh = int(m.group(4) or 12); mm = int(m.group(5) or 0)
        ap = (m.group(6) or "").upper()
    else:
        m = re.search(r"\b(Nov|Dec|Oct)[a-z]*\.? (\d{1,2}),? ?(20\d\d)?,?(?:[^0-9]{0,12}(\d{1,2})(?::(\d\d))?\s*(AM|PM))?", t, re.I)
        if not m:
            return None
        y, mo, d = int(m.group(3) or 2026), MON[m.group(1)[:3].lower()], int(m.group(2))
        hh = int(m.group(4) or 12); mm = int(m.group(5) or 0); ap = (m.group(6) or "").upper()
    if ap == "PM" and hh < 12:
        hh += 12
    if ap == "AM" and hh == 12:
        hh = 0
    try:
        return _dt.datetime(y, mo, d, min(hh, 23), min(mm, 59))
    except ValueError:
        return None


def lesson_sections(text):
    out, cur = [], None
    for n, line in enumerate(text.splitlines(), 1):
        if line.startswith("## "):
            cur = [n, line[3:].strip(), []]
            out.append(cur)
        elif cur is not None:
            cur[2].append(line)
    return [(n, title, "\n".join(body)) for n, title, body in out]


def alert_times(q):
    """alert key -> sorted naive-ET datetimes from alerts.log (the -IMSG twin rows are the same event)."""
    import datetime as _dt
    out = {}
    for line in rd(q / "alerts.log").splitlines():
        p = line.split("\t")
        if len(p) < 2:
            continue
        key = p[1].strip().replace("-IMSG", "")
        if p[1].strip().endswith("-IMSG"):
            continue
        m = re.match(r"(20\d\d-\d\d-\d\d)[ T](\d\d:\d\d)(:\d\d)?", p[0].strip())
        if not m:
            continue
        when = _dt.datetime.strptime(m.group(1) + " " + m.group(2) + (m.group(3) or ":00"), "%Y-%m-%d %H:%M:%S")
        out.setdefault(key, []).append(when)
    for v in out.values():
        v.sort()
    return out


def rule_sections(rules_text):
    secs = re.split(r"\n(?=## )", "\n" + rules_text)
    return [(s.strip().splitlines()[0][3:].strip(), set(TURN_RE.findall(s))) for s in secs if s.strip().startswith("## ")]



def _norm_lesson_text(s):
    s = re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower())
    return re.sub(r"\s+", " ", s).strip()


def rule_from_title(title, body, rules, rules_text):
    """Treat a lesson as applied when its title matches a TASK_RULES heading or the
    rules body cites the lesson title or an Lxxxx id, even without shared turn IDs."""
    t = _norm_lesson_text(title)
    t = re.sub(r"^(20\d\d \d{1,2} \d{1,2} |[a-z]+ \d{1,2} 20\d\d )", "", t)
    if len(t) >= 20:
        for h, _ in rules:
            hn = _norm_lesson_text(h)
            if len(hn) >= 20 and (hn[:48] in t or t[:48] in hn):
                return h
        blob = _norm_lesson_text(rules_text)
        key = t[:48]
        if len(key) >= 24 and key in blob:
            return "TASK_RULES.md (title match)"
    for lid in re.findall(r"\bL\d{4}\b", title + "\n" + body):
        if lid in (rules_text or ""):
            return "TASK_RULES.md (id cited)"
    return ""


def lesson_status(q, now=None):
    """One row per lesson. Model-free; reads LESSONS.md, TASK_RULES.md, alerts.log, tests/regressions/results.tsv."""
    import datetime as _dt
    now = now or _dt.datetime.now()
    rules = rule_sections(rd(q / "TASK_RULES.md"))
    alerts = alert_times(q)
    passed = {}
    for line in rd(q / "tests" / "regressions" / "results.tsv").splitlines()[1:]:
        p = line.split("\t")
        if len(p) >= 3:
            passed[p[1]] = p[2]
    rows = []
    for n, title, body in lesson_sections(rd(q / "LESSONS.md")):
        when = parse_when(title) or parse_when(body[:200])
        files, tests = [], []
        for f in sorted(set(FILE_RE.findall(title + "\n" + body))):
            base = os.path.basename(f)
            hit = next((c for c in (q / f, q / "tools" / base, q / "tests" / "regressions" / base, q / base) if c.is_file()), None)
            if hit:
                (tests if "test" in base else files).append(base)
        ids = set(TURN_RE.findall(title + "\n" + body))
        rule = next((h for h, rid in rules if ids & rid), "")
        if not rule and "TASK_RULES" in body:
            rule = "TASK_RULES.md (named)"
        if not rule:
            rule = rule_from_title(title, body, rules, rd(q / "TASK_RULES.md"))
        head = title + " " + body[:300]
        key = next((k for k, pat in ALERT_MAP if re.search(pat, head, 0 if k == "DEAD" else re.I)), "")
        before = after = 0.0
        b_n = a_n = r_n = 0
        a_h = recent = 0.0
        if key and when and key in alerts:
            ts = alerts[key]
            start = max(when - _dt.timedelta(hours=72), ts[0])
            b_h = max((when - start).total_seconds() / 3600, 1.0)
            b_n = sum(1 for t in ts if start <= t < when)
            a_h = max((now - when).total_seconds() / 3600, 0.0)
            a_n = sum(1 for t in ts if t >= when)
            before = b_n / b_h
            after = a_n / a_h if a_h >= 1 else 0.0
            r_h = min(24.0, a_h)  # recent window: is it still happening now, not just right after the lesson
            r_n = sum(1 for t in ts if t >= max(when, now - _dt.timedelta(hours=24)))
            recent = r_n / r_h if r_h >= 1 else 0.0
        mark = STATUS_RE.search(body)
        has_change = bool(files or tests or rule)
        tests_ok = [t for t in tests if passed.get(t, "PASS") == "PASS"]
        repeat = bool(key and a_h >= 6 and r_n >= 3 and (b_n == 0 or recent >= 0.5 * before))
        fixed = bool(key and a_h >= 24 and r_n == 0 and (b_n + a_n) >= 3)
        if mark:
            status, why = mark.group(1).lower(), mark.group(2).strip()[:80]
        elif tests_ok and (not key or fixed):
            status, why = "proven", "test exists" + (f"; {key} alerts stopped (0 in last 24h, {b_n + a_n} earlier)" if fixed else "")
        else:
            status, why = "hypothesis", ("no applied change" if not has_change else
                                         f"{key} still firing" if repeat else "awaiting outcome evidence")
        flags = []
        if status != "retired":
            if not has_change:
                flags.append("NO_CHANGE")
            if repeat:
                flags.append("REPEAT")
        check = (when + _dt.timedelta(days=3)).strftime("%Y-%m-%d") if when else ""
        rows.append({"id": f"L{n:04d}", "date": when.strftime("%Y-%m-%d %H:%M") if when else "", "title": title[:110],
                     "status": status, "why": why, "change_files": " ".join(files)[:160], "tests": " ".join(tests)[:160],
                     "rule": rule[:80], "check_date": check, "alert": key, "before_per_h": f"{before:.2f}" if key else "",
                     "after_per_h": f"{recent:.2f}" if key else "", "after_n": r_n if key else "", "flags": " ".join(flags)})
    return rows


STATUS_FIELDS = "id date title status why change_files tests rule check_date alert before_per_h after_per_h after_n flags".split()  # after_* = last 24h


def digest_text(rows, now=None):
    import datetime as _dt
    now = now or _dt.datetime.now()
    c = {k: sum(1 for r in rows if r["status"] == k) for k in ("proven", "hypothesis", "retired")}
    nc = [r for r in rows if "NO_CHANGE" in r["flags"]]
    rep = [r for r in rows if "REPEAT" in r["flags"]]
    out = ["# Lessons digest (generated by tools/docs_index.py; read this first, LESSONS.md only for detail)",
           f"Updated {now.strftime('%Y-%m-%d %H:%M')} ET. {len(rows)} lessons: proven {c['proven']}, hypothesis {c['hypothesis']}, "
           f"retired {c['retired']}. Recorded but never applied: {len(nc)}. Repeat failures: {len(rep)}.",
           "Rule: a lesson is learned only when it changes code, routing or a rule and a test or the alert rate shows it. "
           "On a REPEAT, fix the cause in code (with a test); do not append another lesson saying it failed again.", "",
           "## Repeat failures (lesson exists, failure continues)"]
    seen = set()
    for r in sorted(rep, key=lambda r: r["date"], reverse=True):
        if r["alert"] in seen:
            continue
        seen.add(r["alert"])
        out.append(f"- {r['alert']}: {r['after_n']} alerts in the last 24h after {r['id']} \"{r['title'][:70]}\" ({r['date']}); "
                   f"{r['before_per_h']}/h before the lesson vs {r['after_per_h']}/h now. Change on file: {r['change_files'] or r['rule'] or 'none'}")
    if not seen:
        out.append("- none observed")
    out += ["", "## Proven (changed behavior, with evidence), newest 12"]
    for r in sorted((r for r in rows if r["status"] == "proven"), key=lambda r: r["date"], reverse=True)[:12]:
        out.append(f"- {r['id']} {r['date'][:10]} {r['title'][:80]} | {r['why']} | {r['tests'] or r['change_files']}")
    out += ["", "## Hypotheses past their outcome check date (verify or retire), newest 8"]
    due = [r for r in rows if r["status"] == "hypothesis" and r["check_date"] and r["check_date"] <= now.strftime("%Y-%m-%d") and "NO_CHANGE" not in r["flags"]]
    for r in sorted(due, key=lambda r: r["date"], reverse=True)[:8]:
        out.append(f"- {r['id']} {r['date'][:10]} {r['title'][:80]} | {r['why']}")
    if not due:
        out.append("- none")
    out += ["", f"## Recorded, never applied ({len(nc)}; newest 8). Apply (code/rule/test) or mark 'Status: retired <why>'"]
    for r in sorted(nc, key=lambda r: r["date"], reverse=True)[:8]:
        out.append(f"- {r['id']} {r['date'][:10]} {r['title'][:90]}")
    out += ["", "## Retired (kept in LESSONS.md as history)"]
    ret = [r for r in rows if r["status"] == "retired"]
    out += [f"- {r['id']} {r['title'][:70]} | {r['why']}" for r in ret[:10]] or ["- none"]
    return "\n".join(out) + "\n"


def write_learning(q, now=None):
    rows = lesson_status(q, now)
    (q / "docs").mkdir(exist_ok=True)
    write_tsv(q / "docs" / "LESSONS_STATUS.tsv", STATUS_FIELDS, [[r[k] for k in STATUS_FIELDS] for r in rows])
    p = q / "docs" / "LESSONS_DIGEST.md"
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".digest", suffix=".tmp")
    text = digest_text(rows, now)
    try:  # t1774u behavior 4: learned decision rules are the first thing every agent reads
        import sys as _sys
        _sys.path.insert(0, str(Path(__file__).resolve().parent))
        import postmortem
        block = "\n".join(postmortem.digest_lines(q)) + "\n\n"
        marker = "## Repeat failures (lesson exists, failure continues)"
        text = text.replace(marker, block + marker, 1) if marker in text else text + "\n" + block
    except Exception:
        pass
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, p)
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--stats", action="store_true")
    a = ap.parse_args(argv)
    q = Path(a.queue); docs = q / "docs"; docs.mkdir(exist_ok=True)
    lt = rd(q / "LESSONS.md")
    lr = lessons_rows(lt)
    write_tsv(docs / "LESSONS_INDEX.tsv", "id line section date tasks links dup_of sha text".split(), lr)
    tr = task_rows(q, Path.home(), lt + rd(Path.home() / "Work" / "LEARNING_LOG.md") + rd(q / "LEARNING_LOG.md") + rd(q / "TASK_RULES.md"),
                   rd(q / "distribution-log.tsv"), rd(q / "needs-rodney.tsv"))
    write_tsv(docs / "TASK_INDEX.tsv", "id status area agent done link folder lessons dist_rows asks flags".split(), tr)
    dups = sum(1 for r in lr if r[6])
    st = write_learning(q)
    print(f"LESSONS_INDEX rows={len(lr)} duplicate_links={dups}; TASK_INDEX rows={len(tr)}; LESSONS_STATUS rows={len(st)} "
          f"no_change={sum(1 for r in st if 'NO_CHANGE' in r['flags'])} repeat={sum(1 for r in st if 'REPEAT' in r['flags'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
