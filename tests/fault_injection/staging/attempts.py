#!/usr/bin/env python3
"""Task attempt lifecycle for the Mini queue (Rodney, voice, Nov 20 2026 10:52 AM ET).

Stages per attempt:
  run stage    RUN_OK (RESULT.md STATUS: SUCCESS) | RUN_FAILED (FAILED or missing) | BLOCKED
  verify stage VERIFIED (RUN_OK and VERIFY PASS) | VERIFY_FAILED (RUN_OK and VERIFY FAIL)
  task stage   NEEDS_ATTENTION after MAX_ATTEMPTS failed attempts
Only VERIFIED counts as done or success anywhere (Board, hours_today, brief, Delegation Log).

Each attempt keeps its own evidence in <task>/attempt-N/ (RESULT.md, VERIFIED.md, verify.log,
small output files, ATTEMPT.json). <task>/attempts.json lists every attempt. dispatch/attempts.tsv
is the queue-wide ledger. A VERIFY_FAILED attempt (or a RUN_FAILED attempt on a repo task) is moved
back to ready/ as a FRESH attempt N+1: its outputs move into attempt-N/, TASK.md becomes the original
spec plus a retry brief with the previous verify output, and ATTEMPT holds N+1. The dispatcher keys
attempt N>1 as T-123.aN so launched/outcomes rows never collide. Old folders default to attempt 1.

CLI:
  attempts.py --status [--queue Q]            one-line summary for the brief
  attempts.py --report [--queue Q] [--date D] per-task table for today
  attempts.py backfill [--date D]             add today's outcomes rows to attempts.tsv (idempotent)
  attempts.py record-existing DIR --cause C [--no-requeue]   record a finished run as attempt N
  attempts.py reverify DIR --cause C          verify-only attempt N+1 after fixing a verify/contract bug
  attempts.py --self-test
"""
import csv, datetime as dt, json, os, re, shutil, subprocess, sys, time
from pathlib import Path

MAX_ATTEMPTS = 3
HOME = Path.home()
SPEC_KEEP = {
    "TASK.md", "APPROVED", "LANE", "MODEL", "EFFORT", "ESTIMATE_MIN", "PLAYBOOK", "REPO",
    "VERIFY.sh", "VERIFY_TASK.md", "NOT_BEFORE", "SMALL", "TIMEOUT_MIN", "PRIORITY", "NO_RETRY",
    "attempts.json", "ATTEMPT", "TASK.base.md", "LANE.original", "NB_HARD",
}
COPY_MAX = 5 * 1024 * 1024
FIELDS = ["task_id", "key", "attempt", "lane", "started", "finished", "run_result", "verify_method",
          "verify_result", "stage", "cause", "folder", "recorded"]
ID = re.compile(r"T-\d+")
PR_FORMAT_LINE = ("If this task opens or updates a pull request, follow the mandatory pull request format in "
                  "TASK_RULES.md and verify the PR body with `python3 ~/agent-queue/tools/pr_body_check.py`.\n")
NO_OUTPUT = "(verify produced no output; it most likely stopped at a silent `test -f` or `set -e` line)"
DASH = {"\u2014": ", ", "\u2013": "-"}


def now_iso():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def et_now():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M ET")


def base_id(key):
    m = ID.match(str(key))
    return m[0] if m else str(key)


def attempt_no(directory):
    try:
        n = int((Path(directory) / "ATTEMPT").read_text().strip() or "1")
        return max(1, n)
    except (OSError, ValueError):
        return 1


def attempt_key(task_id, directory):
    n = attempt_no(directory)
    return task_id if n <= 1 else f"{task_id}.a{n}"


def run_stage(status):
    s = (status or "").strip().upper()
    if s == "SUCCESS":
        return "RUN_OK"
    if s == "BLOCKED":
        return "BLOCKED"
    return "RUN_FAILED"


def stage_for(status, verdict):
    run = run_stage(status)
    if run == "RUN_OK":
        return "VERIFIED" if str(verdict).strip().upper() == "PASS" else "VERIFY_FAILED"
    return run


def verified_status(folder, status):
    """Map a RESULT.md status to the lifecycle view used for counting.
    SUCCESS only stays SUCCESS when the dispatcher verify did not fail."""
    s = (status or "").upper()
    folder = Path(folder) if folder else None
    if folder and (folder / "NEEDS_ATTENTION").is_file():
        return "NEEDS_ATTENTION"
    if s != "SUCCESS" or not folder:
        return s
    try:
        first = (folder / "VERIFIED.md").read_text(errors="replace").splitlines()[0]
    except (OSError, IndexError):
        return s
    return "VERIFY_FAILED" if first.strip().upper() == "VERDICT: FAIL" else s


def _under_dispatcher():
    main = sys.modules.get("__main__")
    return "dispatch_pass" in str(getattr(main, "__file__", ""))


def events(queue, task, event, detail):
    detail = str(detail).replace("\t", " ").replace("\n", " ")[:500]
    if _under_dispatcher():
        # The watchdog already copies dispatcher stdout into events.log with a timestamp.
        print("\t".join([task, event, detail]), flush=True)
        return
    line = "\t".join([dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S ET"), task, event, detail])
    try:
        with (Path(queue) / "events.log").open("a") as f:
            f.write(line + "\n")
    except OSError:
        pass
    print(line, flush=True)


def ledger_path(queue):
    return Path(queue) / "dispatch" / "attempts.tsv"


def ledger_rows(queue):
    p = ledger_path(queue)
    if not p.is_file():
        return []
    with p.open(newline="", errors="replace") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def ledger_append(queue, row):
    p = ledger_path(queue)
    new = not p.is_file()
    with p.open("a", newline="") as f:
        w = csv.DictWriter(f, FIELDS, delimiter="\t", lineterminator="\n", extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow({k: str(row.get(k, "")).replace("\t", " ").replace("\n", " ") for k in FIELDS})


def load_json(directory):
    p = Path(directory) / "attempts.json"
    try:
        data = json.loads(p.read_text())
        if isinstance(data, dict) and isinstance(data.get("attempts"), list):
            return data
    except (OSError, ValueError):
        pass
    return {"task_id": base_id(Path(directory).name), "max_attempts": MAX_ATTEMPTS, "attempts": [], "state": ""}


def save_json(directory, data):
    p = Path(directory) / "attempts.json"
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(p)


def lane_of(directory):
    try:
        return (Path(directory) / "LANE").read_text().strip().lower() or "headless"
    except OSError:
        return "headless"


def snapshot(directory, n, verify_output):
    """Copy this attempt's evidence into attempt-N/ (copies only; requeue moves the rest)."""
    directory = Path(directory)
    dest = directory / f"attempt-{n}"
    dest.mkdir(exist_ok=True)
    (dest / "verify.log").write_text((verify_output or "").strip() + "\n" if (verify_output or "").strip() else NO_OUTPUT + "\n")
    for child in directory.iterdir():
        if child.name.startswith("attempt-") or child.is_symlink() or not child.is_file():
            continue
        if child.name in SPEC_KEEP and child.name != "TASK.md":
            continue
        try:
            if child.stat().st_size <= COPY_MAX and not (dest / child.name).exists():
                shutil.copy2(child, dest / child.name)
        except OSError:
            pass
    ev = directory / "evidence"
    if ev.is_dir() and any(ev.iterdir()) and not (dest / "evidence").exists():
        shutil.copytree(ev, dest / "evidence", symlinks=True, dirs_exist_ok=True)
    return dest


def diagnose(directory, output):
    """A verify that failed silently gets a bash -x trace so the next attempt sees the failing line."""
    body = "\n".join(l for l in (output or "").splitlines()
                     if l.strip() and not re.match(r"^(VERDICT|Method|Seconds):", l))
    script = Path(directory) / "VERIFY.sh"
    if body.strip() or not script.is_file():
        return output
    try:
        p = subprocess.run(["/bin/bash", "-x", "VERIFY.sh"], cwd=directory, capture_output=True, text=True,
                           timeout=120, stdin=subprocess.DEVNULL)
        trace = "\n".join((p.stdout + p.stderr).splitlines()[-30:])
    except Exception as error:
        trace = f"trace failed: {type(error).__name__}"
    return (output or "").rstrip() + ("\n\n--- bash -x VERIFY.sh trace (added because verify printed nothing; "
                                      "the last + line is the check that failed) ---\n" + trace + "\n")


def record(queue, key, directory, launched, finished, status, method, seconds, verdict, output,
           cause="", note=""):
    directory = Path(directory)
    task_id = base_id(key)
    m = re.search(r"\.a(\d+)$", str(key))
    n = int(m[1]) if m else attempt_no(directory)
    stage = stage_for(status, verdict)
    if stage == "VERIFY_FAILED":
        output = diagnose(directory, output)
    if not cause:
        if stage == "VERIFY_FAILED":
            cause = "verify failed after RUN_OK"
        elif stage == "RUN_FAILED":
            cause = f"run ended {status or 'MISSING'}"
    entry = {
        "attempt": n, "key": key, "lane": lane_of(directory), "started": launched, "finished": finished,
        "run_result": run_stage(status), "result_status": status, "verify_method": method,
        "verify_seconds": seconds, "verify_result": verdict, "stage": stage, "cause": cause,
        "evidence": f"attempt-{n}/", "verify_log": f"attempt-{n}/verify.log", "recorded": now_iso(),
    }
    if note:
        entry["note"] = note
    snapshot(directory, n, output)
    (directory / f"attempt-{n}" / "ATTEMPT.json").write_text(json.dumps(entry, indent=2) + "\n")
    data = load_json(directory)
    data["attempts"] = [a for a in data["attempts"] if a.get("attempt") != n] + [entry]
    data["attempts"].sort(key=lambda a: a.get("attempt", 0))
    data["state"] = stage
    data["attempt_count"] = len(data["attempts"])
    save_json(directory, data)
    (directory / "STAGE").write_text(stage + "\n")
    ledger_append(queue, {**entry, "task_id": task_id, "verify_result": verdict, "folder": str(directory)})
    events(queue, task_id, "attempt-recorded", f"attempt={n} stage={stage} run={entry['run_result']} verify={verdict} cause={cause}")
    return entry


def should_retry(directory, entry):
    directory = Path(directory)
    if (directory / "NO_RETRY").exists() or str(entry.get("key", "")).endswith("-verify"):
        return False
    if entry["stage"] == "VERIFY_FAILED":
        return True
    # INFRA_FAIL (Nov 20 2026 fault tests): dispatch saw a real provider error line (usage limit,
    # 5xx, lost network) on a fast exit, so the task never did its work and a retry repeats nothing.
    # The provider breaker holds the retry until the provider is back.
    if entry["stage"] == "RUN_FAILED" and (directory / "INFRA_FAIL").is_file():
        return True
    # Run failures retry only on repo tasks: no outside sends, so no duplicate risk.
    return entry["stage"] == "RUN_FAILED" and (directory / "REPO").is_file()


def clean_text(text, limit=4000):
    text = text or ""
    for k, v in DASH.items():
        text = text.replace(k, v)
    text = text.strip()
    if len(text) > limit:
        text = text[:limit] + "\n...(truncated, full log in the attempt folder)"
    return text or NO_OUTPUT


def base_task(directory):
    directory = Path(directory)
    base = directory / "TASK.base.md"
    if base.is_file():
        return base.read_text(errors="replace")
    text = (directory / "TASK.md").read_text(errors="replace")
    # Drop runner-appended follow-ups so each attempt starts from the reviewed spec.
    text = re.split(r"\n+## (?:CI fix follow-up|Attempt \d+ retry brief)", text)[0].rstrip() + "\n"
    base.write_text(text)
    return text


def requeue(queue, directory, entry):
    queue, directory = Path(queue), Path(directory)
    n = int(entry["attempt"])
    dest = queue / "ready" / directory.name
    if dest.exists():
        events(queue, base_id(directory.name), "attempt-requeue-skipped", f"{dest} already exists")
        return None
    base = base_task(directory)
    adir = directory / f"attempt-{n}"
    adir.mkdir(exist_ok=True)
    run_dir = adir / "run"
    run_dir.mkdir(exist_ok=True)
    try:
        started = dt.datetime.fromisoformat(str(entry.get("started"))).timestamp()
    except ValueError:
        started = 0
    for child in list(directory.iterdir()):
        name = child.name
        if name.startswith("attempt-") or name in SPEC_KEEP or name in ("STAGE",):
            continue
        if name == "evidence" and child.is_dir() and not child.is_symlink():
            if any(child.iterdir()):
                shutil.move(str(child), str(run_dir / "evidence"))
                (directory / "evidence").mkdir()
            continue
        try:
            mtime = child.lstat().st_mtime
        except OSError:
            continue
        # Files that existed before the launch and were never touched are part of the spec.
        if started and mtime < started and child.is_file() and not name.startswith(("RESULT", "VERIFIED")):
            continue
        shutil.move(str(child), str(run_dir / name))
    lane = lane_of(directory)
    lane_note = ""
    if lane == "cloud":
        # Codex Cloud cannot push to an existing branch or run network tests; retries run on Mini headless.
        if not (directory / "LANE.original").exists():
            (directory / "LANE.original").write_text("cloud\n")
        (directory / "LANE").write_text("headless\n")
        lane_note = ("This attempt runs on Mini headless (attempt 1 was Codex Cloud). Use a fresh clone under "
                     "this folder. If attempt 1 already opened a PR, fix that PR branch instead of opening a new PR.\n")
    prev_log = (adir / "verify.log").read_text(errors="replace") if (adir / "verify.log").is_file() else ""
    nxt = n + 1
    brief = (
        f"\n\n## Attempt {nxt} retry brief (automatic, attempts.py)\n"
        f"This is a FRESH attempt {nxt} of at most {MAX_ATTEMPTS}. Attempt {n} ended {entry['stage']} "
        f"(run {entry['run_result']}, verify {entry['verify_result']}, cause: {entry['cause']}).\n"
        f"Attempt {n} files are in attempt-{n}/ (its RESULT.md, verify.log and outputs under attempt-{n}/run/). "
        "Read them first. Do not repeat any outside action that attempt already completed (sent, applied, posted, "
        "commented, PR opened); reuse its receipts and only fix what the verify output below says is wrong. "
        "Write fresh RESULT.md and outputs in this folder. VERIFY.sh is unchanged and must pass.\n"
        + lane_note + PR_FORMAT_LINE +
        f"\nVerify output from attempt {n}:\n```\n{clean_text(prev_log)}\n```\n"
    )
    (directory / "TASK.md").write_text(base.rstrip() + "\n" + brief)
    (directory / "ATTEMPT").write_text(f"{nxt}\n")
    os.rename(directory, dest)
    data = load_json(dest)
    data["state"] = f"READY_ATTEMPT_{nxt}"
    data["next_attempt"] = nxt
    save_json(dest, data)
    (dest / "STAGE").write_text(f"READY_ATTEMPT_{nxt}\n")
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import stage_lint
        issues = stage_lint.lint(dest, queue)
        if issues:
            events(queue, base_id(dest.name), "attempt-requeue-lint", "; ".join(issues))
    except Exception:
        pass
    events(queue, base_id(dest.name), "attempt-requeued", f"attempt={nxt} lane={lane_of(dest)} from={entry['stage']} -> {dest}")
    return dest


def needs_attention(queue, directory, entry):
    directory = Path(directory)
    (directory / "NEEDS_ATTENTION").write_text(
        f"{et_now()}: {entry['attempt']} attempts without a verified result. Last: {entry['stage']} ({entry['cause']}).\n"
        f"See attempts.json and attempt-*/verify.log.\n")
    data = load_json(directory)
    data["state"] = "NEEDS_ATTENTION"
    save_json(directory, data)
    (directory / "STAGE").write_text("NEEDS_ATTENTION\n")
    ledger_append(queue, {**entry, "task_id": base_id(directory.name), "stage": "NEEDS_ATTENTION", "folder": str(directory), "recorded": now_iso()})
    events(queue, base_id(directory.name), "attempt-needs-attention", f"attempts={entry['attempt']} last={entry['stage']}")


def after_finish(queue, key, directory, launched, finished, status, method, seconds, verdict, output):
    """Called by dispatch_pass.finish(). Records the attempt and, if it failed, starts a fresh one."""
    entry = record(queue, key, directory, launched, finished, status, method, seconds, verdict, output)
    if entry["stage"] in ("VERIFIED", "BLOCKED") or not should_retry(directory, entry):
        return entry["stage"]
    if int(entry["attempt"]) >= MAX_ATTEMPTS:
        needs_attention(queue, directory, entry)
        return "NEEDS_ATTENTION"
    return "REQUEUED" if requeue(queue, directory, entry) else entry["stage"]


# ---------- reporting ----------

def today_rows(queue, date=None):
    day = date or dt.date.today().isoformat()
    return [r for r in ledger_rows(queue) if (r.get("finished") or r.get("recorded") or "")[:10] == day]


def summary(queue, date=None):
    rows = today_rows(queue, date)
    final = {}
    for r in rows:
        final.setdefault(r["task_id"], []).append(r)
    verified = {t: max(int(x.get("attempt") or 1) for x in rs if x["stage"] == "VERIFIED")
                for t, rs in final.items() if any(x["stage"] == "VERIFIED" for x in rs)}
    vf = sum(1 for r in rows if r["stage"] == "VERIFY_FAILED")
    rf = sum(1 for r in rows if r["stage"] == "RUN_FAILED")
    na = sorted({r["task_id"] for r in rows if r["stage"] == "NEEDS_ATTENTION"})
    multi = {t: n for t, n in verified.items() if n > 1}
    avg = (sum(verified.values()) / len(verified)) if verified else 0.0
    ready = []
    rdir = Path(queue) / "ready"
    if rdir.is_dir():
        for d in rdir.iterdir():
            n = attempt_no(d) if d.is_dir() else 1
            if n > 1:
                ready.append(f"{base_id(d.name)}#a{n}")
    return {"verified": len(verified), "avg_attempts": avg, "verify_failed": vf, "run_failed": rf,
            "needs_attention": na, "multi": multi, "retry_ready": sorted(ready), "rows": rows}


def status_line(queue, date=None):
    s = summary(queue, date)
    parts = [f"verified={s['verified']} avg_attempts_per_verified={s['avg_attempts']:.2f}",
             f"run_ok_but_verify_failed={s['verify_failed']}", f"run_failed={s['run_failed']}"]
    if s["multi"]:
        parts.append("verified_after_retry=" + ",".join(f"{t}:{n}" for t, n in sorted(s["multi"].items())))
    if s["retry_ready"]:
        parts.append(f"retry_queued={len(s['retry_ready'])} ({', '.join(s['retry_ready'][:10])})")
    if s["needs_attention"]:
        parts.append("NEEDS_ATTENTION=" + ",".join(s["needs_attention"]))
    return " | ".join(parts)


def report(queue, date=None):
    rows = today_rows(queue, date)
    by = {}
    for r in rows:
        by.setdefault(r["task_id"], []).append(r)
    print("task_id\tattempts\tstages\tlast_stage\tcauses")
    for t in sorted(by, key=lambda x: int(x[2:])):
        rs = sorted(by[t], key=lambda r: (int(r.get("attempt") or 1), r.get("recorded", "")))
        print("\t".join([t, str(max(int(r.get("attempt") or 1) for r in rs)),
                         " > ".join(f"a{r['attempt']}:{r['stage']}" for r in rs), rs[-1]["stage"],
                         "; ".join(sorted({r['cause'] for r in rs if r.get('cause')}))[:200]]))


def backfill(queue, date=None):
    """Add today's dispatch outcomes to attempts.tsv once each (ledger only, folders untouched)."""
    day = date or dt.date.today().isoformat()
    queue = Path(queue)
    have = {(r["key"], r.get("finished", "")) for r in ledger_rows(queue)}
    launched = {}
    for row in csv.reader((queue / "dispatch" / "launched.tsv").open(errors="replace"), delimiter="\t"):
        if len(row) >= 2:
            launched[row[0]] = row[1]
    added = 0
    for row in csv.reader((queue / "dispatch" / "outcomes.tsv").open(errors="replace"), delimiter="\t"):
        if len(row) < 7 or row[2][:10] != day or row[3].strip().lower() == "timeout" or row[0].endswith("-verify"):
            continue
        key = row[0]
        if (key, row[2]) in have:
            continue
        m = re.search(r"\.a(\d+)$", key)
        folder = launched.get(key, "")
        ledger_append(queue, {"task_id": base_id(key), "key": key, "attempt": int(m[1]) if m else 1,
                              "lane": lane_of(folder) if folder else "", "started": row[1], "finished": row[2],
                              "run_result": run_stage(row[3]), "verify_method": row[4], "verify_result": row[6],
                              "stage": stage_for(row[3], row[6]), "cause": "backfill", "folder": folder,
                              "recorded": now_iso()})
        added += 1
    print(f"backfill: added {added} rows for {day}")


def outcome_row(queue, key):
    found = None
    for row in csv.reader((Path(queue) / "dispatch" / "outcomes.tsv").open(errors="replace"), delimiter="\t"):
        if row and row[0] == key and len(row) >= 7:
            found = row
    return found


def record_existing(queue, directory, cause, requeue_it=True):
    directory = Path(directory)
    task_id = base_id(directory.name)
    key = attempt_key(task_id, directory)
    row = outcome_row(queue, key)
    if not row:
        raise SystemExit(f"no outcomes row for {key}")
    out = (directory / "VERIFIED.md").read_text(errors="replace") if (directory / "VERIFIED.md").is_file() else ""
    # Drop the backfill row for this key so the attempt is counted once.
    rows = [r for r in ledger_rows(queue) if not (r["key"] == key and r.get("cause") == "backfill")]
    p = ledger_path(queue)
    with p.open("w", newline="") as f:
        w = csv.DictWriter(f, FIELDS, delimiter="\t", lineterminator="\n", extrasaction="ignore")
        w.writeheader(); w.writerows(rows)
    entry = record(queue, key, directory, row[1], row[2], row[3], row[4], row[5], row[6], out, cause=cause)
    if requeue_it and should_retry(directory, entry) and int(entry["attempt"]) < MAX_ATTEMPTS:
        return requeue(queue, directory, entry)
    return entry


def reverify(queue, directory, cause):
    """Verify-only attempt N+1: the run output is reused (no relaunch, no duplicate PRs)."""
    directory = Path(directory)
    task_id = base_id(directory.name)
    data = load_json(directory)
    n = max([a.get("attempt", 0) for a in data["attempts"]] + [attempt_no(directory) - 1]) + 1
    key = f"{task_id}.a{n}"
    start = time.monotonic(); started = now_iso()
    p = subprocess.run(["/bin/bash", "VERIFY.sh"], cwd=directory, capture_output=True, text=True, timeout=300,
                       env=dict(os.environ, AGENT_QUEUE=str(queue),
                                PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"))
    out = p.stdout + p.stderr
    checker = Path(queue) / "tools" / "check_task_evidence.py"
    verdict = "PASS" if p.returncode == 0 else "FAIL"
    if verdict == "PASS" and checker.is_file():
        g = subprocess.run(["/usr/bin/python3", str(checker), str(directory)], capture_output=True, text=True, timeout=60)
        out += "\n" + g.stdout + g.stderr
        if g.returncode:
            verdict = "FAIL"
    secs = round(time.monotonic() - start, 3)
    status = (directory / "RESULT.md").read_text(errors="replace").splitlines()[0].removeprefix("STATUS: ").strip()
    (directory / "ATTEMPT").write_text(f"{n}\n")
    receipt = f"VERDICT: {verdict}\nMethod: reverify\nSeconds: {secs}\n\n{out}\n"
    (directory / "VERIFIED.md").write_text(receipt)
    entry = record(queue, key, directory, started, now_iso(), status, "reverify", secs, verdict, out, cause=cause,
                   note="verify-only attempt: reused the previous run's output after fixing the verify contract")
    with (Path(queue) / "dispatch" / "outcomes.tsv").open("a", newline="") as f:
        csv.writer(f, delimiter="\t", lineterminator="\n").writerow([key, started, entry["finished"], status, "reverify", secs, verdict])
    return entry


def write_pr_tsv_from_fix(directory):
    """Legacy repair for cloud runs before the 10:59 AM ET Nov 20 cloud_run.py fix: fix.tsv -> pr.tsv."""
    directory = Path(directory)
    rows = list(csv.DictReader((directory / "fix.tsv").open(errors="replace"), delimiter="\t"))
    out = ["issue\tpr_url\tstatus\tchecks\tevidence"]
    for r in rows:
        url = (r.get("pr_url") or "").strip()
        if not url.startswith("https://github.com/"):
            continue
        state = json.loads(subprocess.check_output(["gh", "pr", "view", url, "--json", "state"], text=True))["state"]
        chk = subprocess.run(["gh", "pr", "checks", url], capture_output=True, text=True, timeout=60)
        low = (chk.stdout + chk.stderr).lower()
        checks = "green" if chk.returncode == 0 and "fail" not in low and "pending" not in low else ("failed" if "fail" in low else "pending")
        out.append(f"\t{url}\t{'open' if state == 'OPEN' else state.lower()}\t{checks}\tPR.log CHECKS.log fix.tsv {r.get('cloud_task','')} (pr.tsv rebuilt from fix.tsv by attempts.py repair-cloud)")
    if len(out) < 2:
        raise SystemExit(f"{directory.name}: fix.tsv has no PR url, not a contract-only failure")
    (directory / "pr.tsv").write_text("\n".join(out) + "\n")
    return out[1:]


def repair_cloud(queue, directory, cause):
    """Undo an automatic requeue whose only failure was the old fix.tsv/pr.tsv contract, then reverify."""
    queue, directory = Path(queue).resolve(), Path(directory).resolve()
    if directory.parent == queue / "ready":
        key = attempt_key(base_id(directory.name), directory)
        for row in csv.reader((queue / "dispatch" / "launched.tsv").open(errors="replace"), delimiter="\t"):
            if row and row[0] == key:
                raise SystemExit(f"{key} already launched; not repairing")
        home = HOME / directory.name
        if home.exists():
            raise SystemExit(f"{home} exists")
        os.rename(directory, home)
        directory = home
        run = directory / "attempt-1" / "run"
        if run.is_dir():
            for child in list(run.iterdir()):
                if child.name == "evidence":
                    shutil.rmtree(directory / "evidence", ignore_errors=True)
                shutil.move(str(child), str(directory / child.name))
            run.rmdir()
        if (directory / "attempt-1" / "TASK.md").is_file():
            shutil.copy2(directory / "attempt-1" / "TASK.md", directory / "TASK.md")
        if (directory / "LANE.original").is_file():
            (directory / "LANE").write_text((directory / "LANE.original").read_text())
            (directory / "LANE.original").unlink()
        (directory / "ATTEMPT").unlink(missing_ok=True)
        events(queue, base_id(directory.name), "attempt-requeue-reverted", "contract-only failure, reverify instead of rerun")
    rows = write_pr_tsv_from_fix(directory)
    print("\n".join(rows))
    return reverify(queue, directory, cause)


def self_test():
    import tempfile
    with tempfile.TemporaryDirectory(prefix="attempts-selftest-") as tmp:
        q = Path(tmp) / "q"; (q / "dispatch").mkdir(parents=True); (q / "ready").mkdir()
        home = Path(tmp) / "home"; home.mkdir()
        d = home / "T-9001-selftest"; d.mkdir()
        for name, text in {"TASK.md": "# T\n- Board row: T-9001\n", "LANE": "cloud\n", "REPO": "x/y\n",
                           "APPROVED": "Approved by: test\nApproved at: 2026-11-20 08:00\nBoard row: T-9001\n",
                           "VERIFY.sh": "#!/bin/bash\nset -e\ntest -f pr.tsv\n"}.items():
            (d / name).write_text(text)
        (d / "evidence").mkdir()
        time.sleep(1.1); launched = now_iso(); time.sleep(1.1)
        (d / "RESULT.md").write_text("STATUS: SUCCESS\n\n## How we verified\n")
        (d / "fix.tsv").write_text("pr_url\nhttps://example/pull/1\n")
        (d / "evidence" / "log.txt").write_text("x")
        assert verified_status(d, "SUCCESS") == "SUCCESS"
        (d / "VERIFIED.md").write_text("VERDICT: FAIL\nMethod: script\nSeconds: 0.02\n\n")
        assert verified_status(d, "SUCCESS") == "VERIFY_FAILED", "verify-failed must not count as success"
        r = after_finish(q, "T-9001", d, launched, now_iso(), "SUCCESS", "script", 0.02, "FAIL", "")
        assert r == "REQUEUED", r
        rd = q / "ready" / d.name
        assert rd.is_dir() and not d.exists()
        assert attempt_no(rd) == 2 and attempt_key("T-9001", rd) == "T-9001.a2"
        assert (rd / "attempt-1" / "verify.log").is_file() and (rd / "attempt-1" / "run" / "RESULT.md").is_file()
        assert not (rd / "RESULT.md").exists() and not (rd / "fix.tsv").exists(), "fresh attempt must not inherit outputs"
        assert (rd / "attempt-1" / "run" / "evidence" / "log.txt").is_file() and (rd / "evidence").is_dir()
        assert (rd / "LANE").read_text().strip() == "headless" and (rd / "LANE.original").is_file()
        t = (rd / "TASK.md").read_text()
        assert "## Attempt 2 retry brief" in t and "+ test -f pr.tsv" in t and "\u2014" not in t
        assert json.loads((rd / "attempts.json").read_text())["attempts"][0]["stage"] == "VERIFY_FAILED"
        # attempt 2 and 3 fail again -> NEEDS_ATTENTION after 3
        for n in (2, 3):
            os.rename(rd, d); launched = now_iso(); time.sleep(1.1)
            (d / "RESULT.md").write_text("STATUS: SUCCESS\n")
            r = after_finish(q, f"T-9001.a{n}", d, launched, now_iso(), "SUCCESS", "script", 0.01, "FAIL", "boom")
            if n == 2:
                assert r == "REQUEUED", r
                assert (rd / "TASK.md").read_text().count("retry brief") == 1, "briefs must not stack"
            else:
                assert r == "NEEDS_ATTENTION", r
        assert (d / "NEEDS_ATTENTION").is_file() and verified_status(d, "SUCCESS") == "NEEDS_ATTENTION"
        # a verified attempt
        e = home / "T-9002-ok"; e.mkdir(); (e / "LANE").write_text("headless\n")
        assert after_finish(q, "T-9002", e, now_iso(), now_iso(), "SUCCESS", "script", 1, "PASS", "PASS") == "VERIFIED"
        f = home / "T-9003-blocked"; f.mkdir(); (f / "LANE").write_text("headless\n")
        assert after_finish(q, "T-9003", f, now_iso(), now_iso(), "BLOCKED", "script", 1, "PASS", "") == "BLOCKED"
        g = home / "T-9004-send"; g.mkdir(); (g / "LANE").write_text("headless\n")
        assert after_finish(q, "T-9004", g, now_iso(), now_iso(), "FAILED", "script", 1, "PASS", "") == "RUN_FAILED", "non-repo run failures are not auto-retried"
        s = summary(q)
        assert s["verified"] == 1 and s["verify_failed"] == 3 and s["needs_attention"] == ["T-9001"], s
        print("PASS attempts self-test:", status_line(q))


if __name__ == "__main__":
    args = sys.argv[1:]
    queue = Path(os.environ.get("AGENT_QUEUE", str(HOME / "agent-queue")))
    if "--queue" in args:
        i = args.index("--queue"); queue = Path(args[i + 1]); del args[i:i + 2]
    date = None
    if "--date" in args:
        i = args.index("--date"); date = args[i + 1]; del args[i:i + 2]
    cause = ""
    if "--cause" in args:
        i = args.index("--cause"); cause = args[i + 1]; del args[i:i + 2]
    if not args or args[0] == "--status":
        print("Attempts: " + status_line(queue, date))
    elif args[0] == "--report":
        report(queue, date)
    elif args[0] == "--self-test":
        self_test()
    elif args[0] == "backfill":
        backfill(queue, date)
    elif args[0] == "record-existing":
        print(record_existing(queue, Path(args[1]), cause or "verify failed after RUN_OK", "--no-requeue" not in args))
    elif args[0] == "repair-cloud":
        print(json.dumps(repair_cloud(queue, Path(args[1]), cause or "verify script bug: fix.tsv vs pr.tsv"), indent=2))
    elif args[0] == "reverify":
        print(json.dumps(reverify(queue, Path(args[1]), cause or "reverify"), indent=2))
    else:
        raise SystemExit(__doc__)
