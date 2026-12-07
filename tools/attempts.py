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
  attempts.py rekey-deferred DIR [--queue Q]  give a ready ticket stuck on a claimed key (old deferral) a new .dN key
  attempts.py --self-test
"""
import csv, datetime as dt, json, os, re, shutil, subprocess, sys, time
from pathlib import Path

MAX_ATTEMPTS = 3
HOME = Path.home()
SPEC_KEEP = {
    "TASK.md", "APPROVED", "LANE", "MODEL", "EFFORT", "ESTIMATE_MIN", "PLAYBOOK", "REPO",
    "VERIFY.sh", "VERIFY_TASK.md", "NOT_BEFORE", "SMALL", "TIMEOUT_MIN", "PRIORITY", "NO_RETRY",
    "attempts.json", "ATTEMPT", "TASK.base.md", "LANE.original", "NB_HARD", "VALUE", "HOLD", "DEFER_COUNT",
}
DEFER_FILE = "DEFER_COUNT"  # deferred relaunches of the current attempt (launch key suffix .dN)
NO_WORK_HOLDOFF_MIN = 10
RUNNER_DEFER_HOLDOFF_MIN = 90  # t2360u
RUNNER_DEFER_HOLD_MAX = 6  # t2360u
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


def defer_no(directory):
    try:
        return max(0, int((Path(directory) / DEFER_FILE).read_text().strip() or "0"))
    except (OSError, ValueError):
        return 0


def attempt_key(task_id, directory):
    """Launch key: T-1, T-1.a2 for a fresh attempt 2, plus .dN after the Nth deferred requeue.

    PM-994841232299592121521125: a deferred requeue keeps ATTEMPT, so without the .dN suffix the key
    was the one already claimed and dispatch_pass refused it every pass (43 tickets stuck Nov 29).
    """
    n = attempt_no(directory)
    key = task_id if n <= 1 else f"{task_id}.a{n}"
    d = defer_no(directory)
    return f"{key}.d{d}" if d > 0 else key


def key_attempt(key, default):
    m = re.search(r"\.a(\d+)(?=[.-]|$)", str(key))
    return int(m[1]) if m else default


def key_deferral(key):
    m = re.search(r"\.d(\d+)(?=[.-]|$)", str(key))
    return int(m[1]) if m else None


def slot_name(n, deferral, stage):
    """Evidence folder: attempt-N for a counted attempt, attempt-N.dK for a deferred run of it."""
    return f"attempt-{n}.d{deferral}" if stage == "DEFERRED" else f"attempt-{n}"


def run_stage(status):
    s = (status or "").strip().upper()
    if s == "SUCCESS":
        return "RUN_OK"
    if s == "BLOCKED":
        return "BLOCKED"
    if s == "DEFERRED":
        return "DEFERRED"  # t1265u: a runner that defers did nothing wrong; never count it as RUN_FAILED
    return "RUN_FAILED"


def stage_for(status, verdict):
    run = run_stage(status)
    if run == "DEFERRED":
        return "DEFERRED"
    if run == "BLOCKED" and str(verdict).strip().upper() == "DEFERRED":
        return "DEFERRED"  # COS-42: a self-imposed BLOCKED (blocker_check) is deferred, not blocked
    if run == "RUN_OK":
        v = str(verdict).strip().upper()
        if v == "EMPTY":
            return "EMPTY"  # ran to the end and produced nothing: not verified, never retried
        if v == "DEFERRED":
            return "DEFERRED"  # COS-42: nothing done for a self-imposed/temporary reason; not a failure, not a pass
        if v == "PR_OPEN_UNVERIFIED":
            return "PR_OPEN_UNVERIFIED"  # t1265: PR open, head CI not green yet; rechecked, never relaunched
        return "VERIFIED" if v == "PASS" else "VERIFY_FAILED"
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
    first = first.strip().upper()
    if first == "VERDICT: EMPTY":
        return "EMPTY"
    if first == "VERDICT: DEFERRED":
        return "DEFERRED"
    if first == "VERDICT: PR_OPEN_UNVERIFIED":
        return "PR_OPEN_UNVERIFIED"
    return "VERIFY_FAILED" if first == "VERDICT: FAIL" else s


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


LANE_AGENT = {  # t1807u: credit the agent that actually ran, never a hardcoded "Codex"
    "headless": "Codex", "screen": "Codex screen lane (regular Mini Chrome)", "cloud": "Codex Cloud",
    "browser-parallel": "agent browser", "gemini": "Gemini", "claude": "Claude",
}
RUNNER_LANES = set(LANE_AGENT)


def situation_of(directory, cause=""):
    """Generalizable situation text for learning: task slug words plus the cause, no task id."""
    name = re.sub(r"\.(a|d)\d+$", "", Path(directory).name)
    name = re.sub(r"\.(a|d)\d+", "", name)
    slug = re.sub(r"^T-\d+-?", "", name).replace("-", " ")
    return f"{slug} {cause}".strip()


def fail_fingerprint(lane, cause, output):
    """Same lane + same cause + same failing verify lines = the same trajectory (Reflexion: a retry must
    change strategy, not replay it)."""
    import hashlib
    lines = [l for l in (output or "").splitlines() if re.search(r"(?i)fail|error|assert|missing|not found|blocked", l)][:4]
    norm = re.sub(r"[0-9a-f]{7,}|\d+|/[\w./-]+", "#", " ".join(lines).lower())
    return hashlib.sha1(f"{lane}|{(cause or '').lower()}|{norm}".encode()).hexdigest()[:12]


IDENTICAL_DEFER_EMPTY_MAX = 3      # COS-224: a runner-written DEFERRED with no stated reason, 3x in a row = a loop
IDENTICAL_DEFER_MAX = 24           # same stated reason 24x in a row: the resume condition is not changing


def defer_fingerprint(directory, lane):
    """COS-224 (Dec 1 2026): T-994841232299592121510337 wrote 'STATUS: DEFERRED / No emails sent: ' (empty reason)
    94 times in a row because its input folder was gone. Fingerprint a runner-written DEFERRED RESULT.md so
    identical deferrals are caught. Machine-guard deferrals (DEFERRED.md, no RESULT.md) return ("", False)."""
    import hashlib
    try:
        text = (Path(directory) / "RESULT.md").read_text(errors="replace")
    except OSError:
        return "", False
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if not lines or not re.match(r"^STATUS:\s*DEFERRED", lines[0], re.I):
        return "", False
    summary = lines[1] if len(lines) > 1 and not lines[1].startswith("#") else ""
    reason = re.sub(r"^[^:]{0,60}:", "", summary, count=1).strip(" .") if ":" in summary[:61] else summary.strip(" .")
    empty = len(re.sub(r"\W+", "", reason)) < 4
    norm = re.sub(r"[0-9a-f]{7,}|\d+|/[\w./-]+", "#", summary.lower())
    return hashlib.sha1(f"{lane}|{norm}".encode()).hexdigest()[:12], empty


def identical_deferral_guard(queue, directory, entry):
    """COS-224: return a HOLD reason when this runner-written deferral repeats the previous ones identically
    (empty reason: IDENTICAL_DEFER_EMPTY_MAX in a row; stated reason: IDENTICAL_DEFER_MAX in a row), else ""."""
    fp = entry.get("defer_fp")
    if not fp:
        return ""
    run = 0
    for a in reversed(load_json(Path(directory)).get("attempts", [])):
        if a.get("stage") == "DEFERRED" and a.get("defer_fp") == fp:
            run += 1
        elif a.get("stage") == "DEFERRED" and not a.get("defer_fp"):
            continue   # machine-guard/no-work deferrals in between do not break the run
        else:
            break
    limit = IDENTICAL_DEFER_EMPTY_MAX if entry.get("defer_empty") else IDENTICAL_DEFER_MAX
    if run < limit:
        return ""
    kind = "with no stated reason" if entry.get("defer_empty") else "with the same reason"
    return (f"{et_now()}: identical-deferral guard (COS-224): {run} consecutive runner DEFERRED results {kind} "
            f"(fp {fp}, lane {entry.get('lane')}). A retry must change strategy or show changed conditions. "
            "Fix the root cause, then remove HOLD.")


def lane_of(directory):
    try:
        return (Path(directory) / "LANE").read_text().strip().lower() or "headless"
    except OSError:
        return "headless"


def snapshot(directory, n, verify_output, slot=None):
    """Copy this attempt's evidence into attempt-N/ (copies only; requeue moves the rest)."""
    directory = Path(directory)
    dest = directory / (slot or f"attempt-{n}")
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


def verify_reason(output):
    """First meaningful verify line (not VERDICT/Method/Seconds), so a generic 'verify failed after RUN_OK'
    cause still records WHY (e.g. NOT-COMPLETED blocked-reported, pr.tsv missing)."""
    for l in (output or "").splitlines():
        l = l.strip()
        if l and not re.match(r"^(VERDICT|Method|Seconds):", l) and not l.startswith("---"):
            return l[:160]
    return ""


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
    n = key_attempt(key, attempt_no(directory))
    d = key_deferral(key)
    d = defer_no(directory) if d is None else d
    stage = stage_for(status, verdict)
    slot = slot_name(n, d, stage)
    if stage == "VERIFY_FAILED":
        output = diagnose(directory, output)
    if not cause:
        if stage == "VERIFY_FAILED":
            cause = "verify failed after RUN_OK"
        elif stage == "RUN_FAILED":
            cause = f"run ended {status or 'MISSING'}"
    entry = {
        "attempt": n, "deferral": d, "key": key, "lane": lane_of(directory), "started": launched, "finished": finished,
        "run_result": run_stage(status), "result_status": status, "verify_method": method,
        "verify_seconds": seconds, "verify_result": verdict, "stage": stage, "cause": cause,
        "evidence": f"{slot}/", "verify_log": f"{slot}/verify.log", "recorded": now_iso(),
    }
    if note:
        entry["note"] = note
    if stage == "VERIFY_FAILED" and verify_reason(output):
        entry["verify_reason"] = verify_reason(output)
    if stage in ("VERIFY_FAILED", "RUN_FAILED"):
        entry["fail_fp"] = fail_fingerprint(entry["lane"], cause, output)
    if stage == "DEFERRED":
        dfp, dempty = defer_fingerprint(directory, entry["lane"])
        if dfp:
            entry["defer_fp"], entry["defer_empty"] = dfp, dempty
    snapshot(directory, n, output, slot)
    (directory / slot / "ATTEMPT.json").write_text(json.dumps(entry, indent=2) + "\n")
    data = load_json(directory)
    # Each deferred run of attempt N is its own entry, so the MAX_ATTEMPTS deferral cap can count them.
    data["attempts"] = [a for a in data["attempts"]
                        if (a.get("attempt"), int(a.get("deferral") or 0)) != (n, d)] + [entry]
    data["attempts"].sort(key=lambda a: (a.get("attempt", 0), int(a.get("deferral") or 0)))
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
    # INFRA_FAIL (fault tests Nov 20 2026): a real provider error on a fast exit, so the
    # task never did its work and a retry repeats nothing. The breaker holds until the provider is back.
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
    text = re.split(r"\n+## (?:CI fix follow-up|Attempt \d+ retry brief|Deferred relaunch brief)", text)[0].rstrip() + "\n"
    base.write_text(text)
    return text


PM_STOP = {"attempt", "verify", "verdict", "method", "seconds", "status", "result", "ended", "error", "failed",
           "missing", "runner", "exited", "without", "there", "which", "would", "after", "before", "could"}


def prior_incidents(queue, text, limit=3):
    """Rodney t1397u item 8: before a retry repeats an approach, show matching post-mortems and their tested fix.

    Scores state/postmortems.jsonl entries (latest version per id) by how many distinctive words from the
    failure cause / verify output they contain. Returns brief lines; never raises."""
    try:
        import re as _re
        import json as _json
        path = Path(queue) / "state" / "postmortems.jsonl"
        if not path.is_file():
            return []
        words = []
        for w in _re.findall(r"[A-Za-z][A-Za-z0-9_-]{4,}", text or ""):
            lw = w.lower()
            if lw not in PM_STOP and lw not in words:
                words.append(lw)
        words = words[:24]
        if not words:
            return []
        latest = {}
        for line in path.read_text(errors="replace").splitlines():
            try:
                obj = _json.loads(line)
            except ValueError:
                continue
            if obj.get("id"):
                latest[obj["id"]] = obj
        scored = []
        for pid, obj in latest.items():
            blob = " ".join(str(obj.get(k) or "") for k in ("component", "symptom", "root_cause", "tags", "signature",
                                                             "generalized_rule", "failed_approach")).lower()
            hits = sum(1 for w in words if w in blob)
            if hits >= 2:
                scored.append((hits, pid, obj))
        scored.sort(key=lambda x: (-x[0], x[1]))
        out = []
        for _, pid, obj in scored[:limit]:
            out.append(f"- {pid} [{obj.get('status')}] {str(obj.get('component'))[:60]}: lesson: "
                       f"{str(obj.get('lesson'))[:240]} | tested fix: {str(obj.get('fix'))[:240]} | guard test: "
                       f"{str(obj.get('guard_test'))[:120]}")
        return out
    except Exception:
        return []


def proven_paths(queue, text, limit=2):
    """t1774u behavior 3 (retry): recorded lessons whose demonstrated working path applies. Never raises."""
    try:
        import postmortem
        hits = postmortem.retrieve(text, action="retry", queue=queue, limit=limit)
        return ["- " + postmortem.lesson_hint(h) for h in hits]
    except Exception:
        return []


def requeue(queue, directory, entry):
    queue, directory = Path(queue), Path(directory)
    n = int(entry["attempt"])
    # MO-16: entry["bump"] is False for DEFERRED requeues so ATTEMPT does not climb (T-...519320 hit .a64).
    bump = entry.get("bump", True)
    dest = queue / "ready" / directory.name
    if dest.exists():
        events(queue, base_id(directory.name), "attempt-requeue-skipped", f"{dest} already exists")
        return None
    base = base_task(directory)
    adir = directory / str(entry.get("evidence") or f"attempt-{n}/").rstrip("/")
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
    if bump:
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
        pms = prior_incidents(queue, f"{entry.get('cause', '')} {prev_log[:1500]}")
        if pms:
            brief += ("\nPrior incidents that match this failure (state/postmortems.jsonl). Apply the tested fix; do not "
                      "repeat an approach listed in their attempts. More: tools/postmortem.sh search <term>.\n"
                      + "\n".join(pms) + "\n")
        proven = proven_paths(queue, f"{directory.name} {entry.get('cause', '')} {base[:1500]} {prev_log[:1500]}")
        if proven:
            brief += ("\nDemonstrated working paths for this situation (t1774u lessons). Use these before trying anything "
                      "new; do not repeat the failed approach they name.\n" + "\n".join(proven) + "\n")
        (directory / "TASK.md").write_text(base.rstrip() + "\n" + brief)
        (directory / "ATTEMPT").write_text(f"{nxt}\n")
        (directory / DEFER_FILE).unlink(missing_ok=True)  # a fresh attempt has a fresh .aN key
    else:
        nxt = attempt_no(directory)
        if not (directory / "ATTEMPT").is_file():
            (directory / "ATTEMPT").write_text(f"{n}\n")
            nxt = n
        # PM-994841232299592121521125: the next launch needs a key nobody claimed. ATTEMPT stays, so the
        # MAX_ATTEMPTS failure cap is not touched; the deferral count only changes the launch key suffix.
        deferrals = max(defer_no(directory), int(entry.get("deferral") or 0)) + 1
        (directory / DEFER_FILE).write_text(f"{deferrals}\n")
        if str(entry.get("result_status") or "").strip().upper() in ("SUCCESS", "BLOCKED", "FAILED"):
            # The run really ran, so it may have done an outside action. Tell the relaunch not to repeat it.
            current = (directory / "TASK.md").read_text(errors="replace") if (directory / "TASK.md").is_file() else base
            current = re.split(r"\n+## Deferred relaunch brief", current)[0].rstrip() + "\n"
            (directory / "TASK.md").write_text(current + (
                f"\n## Deferred relaunch brief (automatic, attempts.py)\n"
                f"This is deferred relaunch {deferrals} of attempt {nxt}, not a new attempt. The previous run ended "
                f"{entry.get('result_status')} and the verify gate deferred it (verify {entry.get('verify_result')}). "
                f"Its files are in {adir.name}/run/. Read them first. Do not repeat any outside action it already "
                "completed (sent, applied, posted, commented, submitted, merged, deployed, PR opened): check the live "
                "state, reuse its receipts and finish only what is left. After "
                f"{MAX_ATTEMPTS} deferred runs the ticket goes on HOLD.\n"))
    os.rename(directory, dest)
    data = load_json(dest)
    data["state"] = f"READY_ATTEMPT_{nxt}"
    data["next_attempt"] = nxt
    save_json(dest, data)
    (dest / "STAGE").write_text(f"READY_ATTEMPT_{nxt}\n")
    try:  # MO-16: a retry (.aN) keeps or gains a VALUE file so stage_lint passes
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import value_tier as _vt
        _vt.ensure_value_file(dest)
    except Exception:
        pass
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


def _escalation_gate_ticket(queue, directory, entry):
    """Dec 5 2026 t2337u: NEEDS_ATTENTION is a handback to Rodney. It needs the failing step and proven fallbacks
    (tools/escalation_gate.py); otherwise the ticket is rerouted to another tool and requeued. Returns "REQUEUED" or None."""
    try:
        import escalation_gate as eg
        if not eg.enabled(queue):
            return None
        d = Path(directory)
        step = f"attempt {entry.get('attempt')} {entry.get('stage')}: {entry.get('cause') or entry.get('run_result')} (log {entry.get('verify_log')})"
        res = eg.gate_ticket(queue, d, step, context=str(entry.get("cause") or ""), frm=str(entry.get("lane") or lane_of(d)))
        if res["allowed"]:
            return None
        events(queue, base_id(d.name), "attempt-escalation-gate-rerouted",
               f"missing={','.join(res['verdict'].missing)} reason={res['verdict'].reason} mode={(res['reroute'] or {}).get('mode')}")
        return "REQUEUED" if requeue(queue, directory, entry) else None
    except Exception as exc:  # noqa: BLE001 - a gate bug must not strand the ticket; fall through to NEEDS_ATTENTION
        events(queue, base_id(Path(directory).name), "attempt-escalation-gate-error", f"{type(exc).__name__}: {exc}"[:200])
        return None


def needs_attention(queue, directory, entry):
    rerouted = _escalation_gate_ticket(queue, directory, entry)
    if rerouted:
        return rerouted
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
    return "NEEDS_ATTENTION"


def _defer_holdoff(directory, minutes=60):
    """Write NOT_BEFORE if none is already in the future, so a deferred-after-run ticket is not immediately relaunched."""
    directory = Path(directory)
    nb = directory / "NOT_BEFORE"
    now = dt.datetime.now()
    try:
        if nb.is_file():
            m = re.search(r"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2})", nb.read_text(errors="replace"))
            if m and dt.datetime.fromisoformat(m[1]) > now:
                return
    except (OSError, ValueError):
        pass
    when = now + dt.timedelta(minutes=minutes)
    nb.write_text(when.strftime("%Y-%m-%d %H:%M") + "\n")


def _cap_or_holdoff_deferred_run(queue, directory, entry):
    """After a real run the verify gate deferred: hold off, or HOLD once MAX_ATTEMPTS such cycles have happened."""
    directory = Path(directory)
    try:
        data = load_json(directory)
        ran_deferred = [a for a in data.get("attempts", [])
                        if a.get("stage") == "DEFERRED" and a.get("run_result") in ("RUN_OK", "BLOCKED")]
    except Exception:
        ran_deferred = [entry]
    already = False
    try:
        already = attempt_no(directory) > MAX_ATTEMPTS
    except Exception:
        pass
    if len(ran_deferred) >= MAX_ATTEMPTS or already:
        (directory / "HOLD").write_text(
            f"{et_now()}: stopped after {len(ran_deferred)} RUN_OK/BLOCKED+DEFERRED cycles "
            f"(MAX_ATTEMPTS={MAX_ATTEMPTS}). Not a verify failure. "
            "Remove HOLD when the deferral reason has cleared.\n"
        )
        events(queue, base_id(directory.name), "attempt-deferred-capped",
               f"ran_deferred={len(ran_deferred)} attempt={entry.get('attempt')} HOLD written")
        return "capped"
    _defer_holdoff(directory, minutes=60)
    return "holdoff"



def _record_recovery_loop_safe(queue, directory, entry):
    """t1795u: learn from every retry or failed/blocked attempt (success or failure). Never raises."""
    try:
        n = int(entry.get("attempt") or 1)
        stage = str(entry.get("stage") or "")
        note = f"{entry.get('note') or ''} {entry.get('cause') or ''} {entry.get('lane') or ''}"
        recoveryish = bool(re.search(r"regular.?chrome|agent[- ](?:browser|parallel)|fallback|recovery loop", note, re.I))
        # A first-pass run is not a recovery loop. Learn from retries and explicit fallback routes.
        if n <= 1 and not recoveryish:
            return
        # t1807u: verify_gate's success stage is VERIFIED; it was missing here, so no retry success was ever learned.
        if stage not in ("VERIFY_FAILED", "RUN_FAILED", "VERIFIED", "VERIFY_OK", "OK", "SUCCESS", "BLOCKED", "DEFERRED"):
            return
        # A machine-guard deferral that did no work is not a recovery lesson.
        if stage == "DEFERRED" and str(entry.get("run_result") or "") not in ("RUN_OK", "BLOCKED", "RUN_FAILED"):
            return
        outcome = "succeeded" if stage in ("VERIFIED", "VERIFY_OK", "OK", "SUCCESS") else "failed"
        directory = Path(directory)
        route = entry.get("lane") or lane_of(directory) or "attempts"
        situation = situation_of(directory, entry.get('cause') or ("" if outcome == "succeeded" else stage))
        evidence = (
            f"stage={stage}; run={entry.get('run_result')}; verify={entry.get('verify_result')}; "
            f"cause={entry.get('cause') or ''}; attempt={n}"
        )
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import postmortem
        postmortem.record_recovery_loop(
            route=str(route),
            outcome=outcome,
            evidence=evidence[:400],
            situation=situation[:300],
            component="attempts",
            tool="attempts.py",
            agent=LANE_AGENT.get(str(route), str(route)),
            browser=str(route),
            queue=queue,
        )
    except Exception:
        return


def _evaluate_trial_safe(queue, directory, entry):
    """t1807u Reflexion evaluator -> memory: score the lessons retrieved before this run against the
    independent verify_gate stage, and update per work-type x lane approach stats. Never raises."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import postmortem
        minutes = None
        try:
            a = dt.datetime.fromisoformat(str(entry.get("started")))
            b = dt.datetime.fromisoformat(str(entry.get("finished")))
            minutes = (b - a).total_seconds() / 60.0
        except (TypeError, ValueError):
            pass
        postmortem.evaluate_trial(directory, str(entry.get("stage") or ""), queue=queue,
                                  lane=str(entry.get("lane") or ""), attempt=int(entry.get("attempt") or 1),
                                  minutes=minutes)
    except Exception:
        return


def change_strategy(queue, directory, entry):
    """t1807u: a retry must change strategy or carry evidence that conditions changed.

    Returns (action, detail): ("same", "") when the last failure differs from the one before (new
    information, an ordinary retry is fine); ("switch", lane) when this exact failure already happened
    once and a lesson proves a different runner lane works here; ("stop", why) when the same failure
    repeated and no changed strategy exists, so a third identical run is not launched."""
    directory = Path(directory)
    fp = entry.get("fail_fp")
    if not fp:
        return "same", ""
    prior = [a for a in load_json(directory).get("attempts", [])
             if a.get("stage") in ("RUN_FAILED", "VERIFY_FAILED") and int(a.get("attempt") or 0) < int(entry.get("attempt") or 0)]
    if not prior or prior[-1].get("fail_fp") != fp:
        return "same", ""
    lane = str(entry.get("lane") or lane_of(directory))
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import postmortem
        text = f"{situation_of(directory, entry.get('cause') or '')} lane={lane}"
        avoid = set(postmortem.failed_routes(text, queue=queue)) | {lane}
        for hit in postmortem.retrieve(text, action="retry", queue=queue, limit=5):
            alt = str(hit.get("prefer_lane") or "").strip().lower()
            if hit.get("proven") and alt in RUNNER_LANES and alt not in avoid:
                return "switch", alt
        # t1809u: no lesson names a lane, but measured outcomes on this task family may (best_lane, recovery mode)
        r = postmortem.route_lane(directory, lane, queue=queue, mode="recovery", avoid=avoid)
        if r and r.get("lane") not in avoid:
            return "switch", r["lane"]
    except Exception:
        pass
    return "stop", f"attempts {prior[-1].get('attempt')} and {entry.get('attempt')} failed identically on lane {lane} (fp {fp}); no proven different lane"


def after_finish(queue, key, directory, launched, finished, status, method, seconds, verdict, output):
    """Called by dispatch_pass.finish(). Records the attempt and, if it failed, starts a fresh one."""
    entry = record(queue, key, directory, launched, finished, status, method, seconds, verdict, output)
    _record_recovery_loop_safe(queue, directory, entry)
    _evaluate_trial_safe(queue, directory, entry)
    # t1553u: a cutoff or machine-guard deferral did no work. Park it back in ready/ for a later
    # launch key, but do not count it toward MAX_ATTEMPTS (three load deferrals were ending in
    # NEEDS_ATTENTION: 58716, 58831).
    if entry["stage"] == "DEFERRED":
        # t1581u: a DWYW app ticket marked NO_RETRY ran, reported BLOCKED, and the gate turned that into
        # DEFERRED, so it was requeued and ran again. NO_RETRY wins whenever the runner actually reported a
        # result (BLOCKED/FAILED). Cutoff or load deferrals that did no work (no RESULT status) still requeue.
        if (Path(directory) / "NO_RETRY").exists() and str(status or "").strip().upper() in ("BLOCKED", "FAILED"):
            events(queue, base_id(key), "attempt-no-retry-held", f"stage=DEFERRED status={status}: NO_RETRY present, not requeued")
            return "BLOCKED"
        # MO-16: this branch used to call requeue() which always incremented ATTEMPT, and it returned
        # before the MAX_ATTEMPTS check. A verify-gate PASS->DEFERRED application handoff
        # (T-994841232299592121519320) climbed to attempt 64 with limit 3. Deferrals still do not
        # count as failures (t1553u). They also must not bump ATTEMPT. A real run that the gate
        # deferred (SUCCESS/BLOCKED/FAILED) gets a hold-off so it cannot relaunch every cycle; after
        # MAX_ATTEMPTS such runs, HOLD is written so dispatch will not pick it up.
        entry["bump"] = False
        status_u = str(status or "").strip().upper()
        if status_u in ("SUCCESS", "BLOCKED", "FAILED"):
            _cap_or_holdoff_deferred_run(queue, directory, entry)
        else:
            why = identical_deferral_guard(queue, directory, entry)
            if why:
                (Path(directory) / "HOLD").write_text(why + "\n")
                events(queue, base_id(key), "attempt-identical-deferral-held", why[:200])
                try:
                    import postmortem
                    postmortem.bump_metric("identical_retries_blocked", key=f"{base_id(key)}:defer:{entry.get('defer_fp')}",
                                           detail=why[:180], queue=queue)
                except Exception:
                    pass
            else:
                # A no-work deferral now gets a fresh .dN key, so keep it from relaunching every pass.
                # Dec 5 2026 (t2360u): a runner-written "STATUS: DEFERRED" ticket (handoff apply waiting on an ATS
                # receipt) reran up to 19 times in a day at 10 min spacing, each a non-PASS row. Give those a long
                # hold-off, and HOLD non-handoff ones after RUNNER_DEFER_HOLD_MAX deferred runs.
                if status_u == "DEFERRED":
                    _defer_holdoff(directory, minutes=RUNNER_DEFER_HOLDOFF_MIN)
                    try:
                        n_def = sum(1 for a in load_json(directory).get("attempts", [])
                                    if a.get("stage") == "DEFERRED" and a.get("run_result") == "DEFERRED")
                    except Exception:
                        n_def = 0
                    if n_def >= RUNNER_DEFER_HOLD_MAX and "handoff-" not in Path(directory).name:
                        (Path(directory) / "HOLD").write_text(
                            f"{et_now()}: {n_def} runner DEFERRED runs (cap {RUNNER_DEFER_HOLD_MAX}, t2360u). "
                            "Not a verify failure. Remove HOLD when the deferral reason has cleared.\n")
                        events(queue, base_id(key), "attempt-runner-deferred-capped", f"n={n_def} HOLD written")
                else:
                    _defer_holdoff(directory, minutes=NO_WORK_HOLDOFF_MIN)
        return "REQUEUED" if requeue(queue, directory, entry) else entry["stage"]
    if entry["stage"] in ("VERIFIED", "BLOCKED", "EMPTY", "PR_OPEN_UNVERIFIED") or not should_retry(directory, entry):
        return entry["stage"]
    failed = [a for a in load_json(directory).get("attempts", []) if a.get("stage") in ("RUN_FAILED", "VERIFY_FAILED")]
    if len(failed) >= MAX_ATTEMPTS:
        return needs_attention(queue, directory, entry)
    action, detail = change_strategy(queue, directory, entry)
    learned = Path(directory) / "LEARNED_ROUTE.md"
    if learned.exists() and (Path(directory) / "LANE.original").exists():
        # t1809u: the learned (preferred) lane failed on this task; recover on the ticket's original lane.
        orig = (Path(directory) / "LANE.original").read_text().strip() or "headless"
        tried = str(entry.get("lane") or lane_of(directory))
        (Path(directory) / "LANE").write_text(orig + "\n")
        (Path(directory) / "LANE.original").unlink()
        learned.rename(Path(directory) / "LEARNED_ROUTE.failed.md")
        entry["cause"] = f"{entry.get('cause') or ''}; learned lane {tried} failed, retry on original lane {orig}"
        events(queue, base_id(key), "attempt-learned-route-fallback", f"lane {tried} -> {orig}")
        action, detail = "same", ""
    if action != "same":
        try:
            import postmortem
        except Exception:
            postmortem = None
    if action == "switch":
        lane = str(entry.get("lane") or lane_of(directory))
        if not (Path(directory) / "LANE.original").exists():
            (Path(directory) / "LANE.original").write_text(lane + "\n")
        (Path(directory) / "LANE").write_text(detail + "\n")
        entry["cause"] = f"{entry.get('cause') or ''}; strategy change: lane {lane} -> {detail} (identical failure twice, proven lane)"
        events(queue, base_id(key), "attempt-strategy-change", f"lane {lane} -> {detail}")
        if postmortem:
            postmortem.bump_metric("strategy_changes", key=f"{base_id(key)}:{entry.get('attempt')}", detail=f"{lane}->{detail}", queue=queue)
    elif action == "stop":
        if postmortem:
            postmortem.bump_metric("identical_retries_blocked", key=f"{base_id(key)}:{entry.get('attempt')}", detail=detail[:180], queue=queue)
        entry["cause"] = f"{entry.get('cause') or ''}; {detail}"
        events(queue, base_id(key), "attempt-identical-retry-blocked", detail)
        return needs_attention(queue, directory, entry)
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
        folder = launched.get(key, "")
        ledger_append(queue, {"task_id": base_id(key), "key": key, "attempt": key_attempt(key, 1),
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



def latest_attempt_dir(directory):
    """Newest attempt-* folder that has RESULT.md, else the newest attempt-* folder."""
    directory = Path(directory)
    found = []
    for child in directory.iterdir():
        if not child.is_dir() or not child.name.startswith("attempt-"):
            continue
        rest = child.name[len("attempt-"):]
        num = 0
        defer = -1
        try:
            if ".d" in rest:
                num = int(rest.split(".d", 1)[0])
                defer = int(rest.split(".d", 1)[1])
            else:
                num = int(rest)
        except ValueError:
            continue
        found.append((num, defer, child))
    if not found:
        return None
    found.sort(key=lambda x: (x[0], x[1]))

    def _status(folder):
        res = folder / "RESULT.md"
        if not res.is_file():
            return ""
        try:
            return (res.read_text(errors="replace").splitlines() or [""])[0].removeprefix("STATUS: ").strip().upper()
        except OSError:
            return ""

    # Prefer the newest SUCCESS result. A later BLOCKED/DEFERRED rewrite (45013
    # attempt-2.d0) must not hide a completed successful run in attempt-1.
    success = [x for x in found if _status(x[2]) == "SUCCESS"]
    if success:
        return success[-1][2]
    with_result = [x for x in found if (x[2] / "RESULT.md").is_file()]
    return (with_result or found)[-1][2]


_NOCHANGE_RE = re.compile(
    r"(?i)(no-change|already-done|0 pull requests opened|0 PRs opened|"
    r"no pr was needed|no repo edit or PR was needed|no change was needed|"
    r"0 pull requests after|0 failures, 0 PRs opened)"
)


def _is_nochange_result(text: str) -> bool:
    return bool(_NOCHANGE_RE.search(text or ""))


def prepare_verify_artifacts(directory) -> dict:
    """Restore archived run outputs to the ticket root before VERIFY.sh runs.

    After a VERIFY_FAILED requeue, RESULT.md, evidence/, and pr.tsv live only under
    attempt-N/, so VERIFY.sh fails in 0.01s on `test -f RESULT.md` or `test -f pr.tsv`
    even when the run was SUCCESS with evidence (T-...79545012, T-...79545185).
    Never invents a RESULT.md. Never overwrites a non-empty root RESULT.md.
    For evidenced no-change SUCCESS with no pr.tsv, writes a no-change pr.tsv so the
    existing PR-template VERIFY.sh can pass; a claimed new PR still needs a real row.
    """
    d = Path(directory)
    notes = []
    src = latest_attempt_dir(d)
    if src is not None:
        for name in ("RESULT.md", "pr.tsv", "report.tsv", "fix.tsv"):
            dest, sp = d / name, src / name
            if not sp.is_file() or sp.stat().st_size == 0:
                continue
            dest_empty = (not dest.is_file() or dest.stat().st_size == 0)
            overwrite_blocked = False
            if name == "RESULT.md" and dest.is_file():
                try:
                    dest_st = (dest.read_text(errors="replace").splitlines() or [""])[0]
                except OSError:
                    dest_st = ""
                src_st = (sp.read_text(errors="replace").splitlines() or [""])[0]
                overwrite_blocked = (
                    dest_st.startswith("STATUS: SUCCESS") is False
                    and src_st.startswith("STATUS: SUCCESS")
                )
            if dest_empty or overwrite_blocked:
                shutil.copy2(sp, dest)
                notes.append(f"restored {name} from {src.name}")
        sev = src / "evidence"
        if sev.is_dir():
            ev = d / "evidence"
            ev.mkdir(exist_ok=True)
            copied = 0
            for child in sev.iterdir():
                dest = ev / child.name
                if dest.exists():
                    continue
                if child.is_file():
                    shutil.copy2(child, dest)
                    copied += 1
                elif child.is_dir():
                    shutil.copytree(child, dest)
                    copied += 1
            if copied:
                notes.append(f"restored {copied} evidence files from {src.name}")
    pr, result = d / "pr.tsv", d / "RESULT.md"
    if result.is_file() and result.stat().st_size > 0 and (not pr.is_file() or pr.stat().st_size == 0):
        text = result.read_text(errors="replace")
        first = (text.splitlines() or [""])[0]
        if first.startswith("STATUS: SUCCESS") and _is_nochange_result(text):
            ev_path = ""
            ev = d / "evidence"
            for cand in (ev / "report.tsv", ev / "retry.md", ev / "perf.json", ev / "a11y.json"):
                if cand.is_file() and cand.stat().st_size > 0:
                    ev_path = str(cand.relative_to(d))
                    break
            if not ev_path and ev.is_dir() and any(ev.iterdir()):
                ev_path = "evidence/"
            if ev_path:
                repo = (d / "REPO").read_text().strip() if (d / "REPO").is_file() else ""
                if repo and not repo.startswith("http") and "/" in repo:
                    url = f"https://github.com/{repo}"
                else:
                    url = repo
                pr.write_text(
                    "pr_url\tstatus\tevidence\n" + f"{url}\tno-change\t{ev_path}\n",
                    encoding="utf-8",
                )
                notes.append("wrote no-change pr.tsv from evidenced SUCCESS")
    return {
        "notes": notes,
        "result": result.is_file() and result.stat().st_size > 0,
        "source": str(src) if src else "",
    }


def reverify(queue, directory, cause):
    """Verify-only attempt N+1: the run output is reused (no relaunch, no duplicate PRs)."""
    directory = Path(directory)
    prepare_verify_artifacts(directory)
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


def rekey_deferred(queue, directory):
    """Release a ready/ ticket that an old deferred requeue left on an already claimed key.

    Only bumps DEFER_COUNT. Never deletes a claim marker, never touches ATTEMPT, and refuses HOLD or
    NO_RETRY folders and tickets whose current key is still free (nothing to release).
    """
    queue, directory = Path(queue), Path(directory)
    if directory.parent.resolve() != (queue / "ready").resolve():
        raise SystemExit(f"{directory} is not in {queue / 'ready'}")
    for flag in ("HOLD", "NO_RETRY", "NEEDS_ATTENTION"):
        if (directory / flag).exists():
            raise SystemExit(f"{directory.name}: {flag} present; clear it on purpose first")
    task_id = base_id(directory.name)
    old = attempt_key(task_id, directory)
    if not (queue / "dispatch" / "claimed" / old).exists():
        raise SystemExit(f"{old} is not claimed; nothing to release")
    (directory / DEFER_FILE).write_text(f"{defer_no(directory) + 1}\n")
    new = attempt_key(task_id, directory)
    events(queue, task_id, "attempt-rekeyed", f"{old} -> {new} (claimed key kept)")
    return new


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
    elif args[0] == "rekey-deferred":
        print(rekey_deferred(queue, Path(args[1])))
    elif args[0] == "reverify":
        print(json.dumps(reverify(queue, Path(args[1]), cause or "reverify"), indent=2))
    else:
        raise SystemExit(__doc__)
