#!/usr/bin/env python3
"""Audit local dispatch records without changing task state or running verifiers."""
import argparse
import csv
import datetime as dt
import hashlib
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from subprocess import run
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
ID = re.compile(r"T-(\d{3,})")
ATTEMPT_KEY = re.compile(r"(T-\d{3,})(?:\.a([1-9]\d*))?")
FOLDER = re.compile(r"(T-\d{3,})(?:-[a-z0-9][a-z0-9-]*)?")
STATUS = re.compile(r"STATUS: (SUCCESS|BLOCKED|FAILED)")
CLOSED = {"done", "done-unverified", "dropped", "cancelled", "canceled", "skipped", "superseded"}
ADMIN = {"RESULT.md", "TASK.md", "CHECKPOINT.md", "ATTEMPTS.md", "VERIFY.sh",
         "VERIFIED.md", "TIMEOUT.md", "codex.log", "error.log", "verify.log",
         "ATTEMPT.json", "attempts.json", "gemini.json", "gemini.log"}
DATA = re.compile(r"[\w./-]+\.(?:tsv|csv|jsonl?|png|jpe?g|webp|pdf|html|eml|xml|txt|log|sha256|patch)\b")
EXTERNAL = ("apply.tsv", "listings.tsv", "sent.tsv", "posted.tsv")
APPROVAL = re.compile(r"^Approved at: (\d{4}-\d{2}-\d{2})", re.MULTILINE)


def dated_queue_item(paths, queue, date):
    for folder in paths:
        if folder.parent not in {queue / name for name in ("ready", "held", "parked", "next-queue")}:
            continue
        for name in ("APPROVED", "NOT_BEFORE"):
            path = folder / name
            if not path.is_file():
                continue
            value = path.read_text(encoding="utf-8", errors="replace")
            approved = APPROVAL.search(value) if name == "APPROVED" else None
            if (approved and approved[1] == str(date)) or (name == "NOT_BEFORE" and value.startswith(str(date))):
                return True
    return False


def running_task(folder, launches, processes, queue):
    pids = [row[2] for _, row in launches]
    if folder is None:
        return False
    for lane in ("headless", "cloud"):
        registration = queue / lane / (folder.name + ".pid")
        try:
            pids.append(registration.read_text().strip())
        except FileNotFoundError:
            continue
    task_path = re.compile(r"(?<!\S)" + re.escape(str(folder)) + r"(?!\S)")
    return any(task_path.search(processes.get(pid, "")) for pid in pids)



def write_tsv(path, header, rows):
    with path.open("w", newline="", encoding="utf-8") as stream:
        csv.writer(stream, delimiter="\t", lineterminator="\n").writerows([header, *rows])


def ledger(path, width):
    raw = path.read_bytes()
    records = defaultdict(list)
    for number, row in enumerate(csv.reader(raw.decode("utf-8-sig").splitlines(), delimiter="\t"), 1):
        if not row or not ATTEMPT_KEY.fullmatch(row[0]):
            continue
        if len(row) != width:
            raise ValueError(f"{path}:{number}: expected {width} columns, got {len(row)}")
        records[row[0]].append((number, row[1:]))
    return records, (hashlib.sha256(raw).hexdigest(), len(raw))


def instant(timestamp):
    value = dt.datetime.fromisoformat(timestamp)
    return value.astimezone(ET) if value.tzinfo else value.replace(tzinfo=ET)


def day(timestamp):
    return instant(timestamp).date()


def attempt_key(key):
    match = ATTEMPT_KEY.fullmatch(key)
    return match[1], int(match[2] or 1)


def timeout_attempt(key, row, keys, launches, outcomes):
    """The wrapper logs timeouts under the base ID, even on retries."""
    if len(keys) == 1 or key != attempt_key(key)[0]:
        return key
    start, end = map(instant, row[:2])
    candidates = {}
    for candidate in keys:
        starts = [instant(item[1]) for _, item in launches.get(candidate, ())]
        starts.extend(instant(item[0]) for _, item in outcomes.get(candidate, ())
                      if item[2].upper() != "TIMEOUT")
        distances = [abs((start - value).total_seconds()) for value in starts if value <= end]
        if distances:
            candidates[candidate] = min(distances)
    ranked = sorted((distance, candidate) for candidate, distance in candidates.items())
    if ranked and ranked[0][0] <= 120 and (len(ranked) == 1 or ranked[0][0] < ranked[1][0]):
        return ranked[0][1]
    return None


def task_folders(home, queue):
    folders = defaultdict(list)
    for root in (home, *(queue / sub for sub in
                  ("ready", "held", "parked", "completed", "superseded", "cancelled", "canceled", "next-queue"))):
        for path in sorted(root.glob("T-*")):
            match = FOLDER.fullmatch(path.name)
            if match and path.is_dir():
                folders[match[1]].append(path)
    return folders


def lane_events(queue, date):
    events = defaultdict(list)
    pattern = re.compile(r"^(\w{3}\s+\w{3}\s+\d+ \d\d:\d\d:\d\d) [A-Z]+ (\d{4}) "
                         r"(?:(?:bp|cloud|headless|gemini) )?(start|done) (/\S+)")
    for filename in ("screen.log", "bp.log", "cloud.log"):
        path = queue / filename
        if not path.is_file():
            continue
        with path.open(encoding="utf-8", errors="replace") as stream:
            for number, line in enumerate(stream, 1):
                match = pattern.match(line)
                if not match:
                    continue
                when = dt.datetime.strptime(f"{match[1]} {match[2]}", "%a %b %d %H:%M:%S %Y")
                folder = Path(match[4])
                task = FOLDER.fullmatch(folder.name)
                if task and when.date() == date:
                    event = (when, match[3], folder, f"{filename}:{number}")
                    if event[:3] not in [item[:3] for item in events[task[1]]]:
                        events[task[1]].append(event)
    return events


def resolve_folder(paths, recorded_paths):
    names = {path.name for path in recorded_paths}
    if len(names) > 1:
        return None, True
    preferred = [path for path in recorded_paths if path.is_dir()]
    if preferred:
        return preferred[0], False
    exact = [path for path in paths if path.name in names] if names else paths
    if exact and len({path.name for path in exact}) == 1:
        return exact[0], False
    return None, len({path.name for path in exact or paths}) > 1 or bool(names and paths)


def attempt_folder(folder, number):
    if folder is None:
        return None
    marker = folder / "ATTEMPT"
    try:
        current = int(marker.read_text().strip())
    except (FileNotFoundError, ValueError):
        current = 1
    archived = folder / f"attempt-{number}"
    moved = archived / "run"
    if number == current and (folder / "RESULT.md").is_file():
        return folder
    if (moved / "RESULT.md").is_file() or (moved / "TIMEOUT.md").is_file():
        return moved
    if archived.is_dir():
        return archived
    return folder if number == current else archived


def read_result(folder):
    if folder is None:
        return "", ""
    path = folder / "RESULT.md"
    if not path.is_file():
        return "MISSING", ""
    body = path.read_text(encoding="utf-8", errors="replace")
    first = body.splitlines()[0] if body else ""
    match = STATUS.fullmatch(first)
    return (match[1] if match else "INVALID"), body


def artifacts(folder, body):
    candidates = set()
    for path in (folder / "evidence").rglob("*"):
        if not path.name.startswith(".") and path.name not in ADMIN:
            candidates.add(path)
    for name in DATA.findall(body):
        if not name.startswith(("http", "//")) and Path(name).name not in ADMIN:
            path = folder / name
            if path.resolve().is_relative_to(folder.resolve()):
                candidates.add(path)
    for path in folder.iterdir() if folder.is_dir() else ():
        if path.is_file() and DATA.fullmatch(path.name) and path.name not in ADMIN:
            if not path.name.startswith(("pending-", "PR_URL", "CLOUD_")):
                candidates.add(path)
    for path in sorted(candidates):
        if path.name in ADMIN or path.name.startswith("pending-") or not path.resolve().is_relative_to(folder.resolve()) or not path.is_file() or not path.stat().st_size:
            continue
        if path.suffix in {".tsv", ".csv"}:
            with path.open(encoding="utf-8-sig", errors="replace") as stream:
                if sum(bool(line.strip()) for line in stream) < 2:
                    continue
        yield str(path.relative_to(folder))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", type=Path, default=Path.home() / "agent-queue")
    parser.add_argument("--home", type=Path, default=Path.home())
    parser.add_argument("--date", type=dt.date.fromisoformat, required=True)
    parser.add_argument("--start", type=int, required=True)
    parser.add_argument("--end", type=int, required=True)
    parser.add_argument("--board-scope", type=Path, help="Optional TSV with task_id and board_status columns")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    if args.start > args.end:
        parser.error("--start must not exceed --end")
    paths = [args.queue / "dispatch" / name for name in ("launched.tsv", "outcomes.tsv")]
    launches, launch_hash = ledger(paths[0], 4)
    outcomes, outcome_hash = ledger(paths[1], 7)
    folders = task_folders(args.home, args.queue)
    events = lane_events(args.queue, args.date)
    board = defaultdict(list)
    if args.board_scope:
        with args.board_scope.open(newline="", encoding="utf-8") as stream:
            for row in csv.DictReader(stream, delimiter="\t"):
                if ID.fullmatch(row["task_id"]):
                    board[row["task_id"]].append(row)

    required = {f"T-{n:03d}" for n in range(args.start, args.end + 1)}
    own_folder = FOLDER.fullmatch(args.output.resolve().parent.name)
    own_id = own_folder[1] if own_folder else None
    ps = run(["ps", "-ww", "-axo", "pid=,args="], check=True, text=True, capture_output=True)
    processes = dict(line.strip().split(maxsplit=1) for line in ps.stdout.splitlines()
                     if len(line.strip().split(maxsplit=1)) == 2)
    evidence_rows, report = [], []
    counts = Counter()
    keys_by_task = defaultdict(set)
    for key in launches.keys() | outcomes.keys():
        keys_by_task[attempt_key(key)[0]].add(key)
    timeouts = defaultdict(list)
    unmatched = defaultdict(list)
    for key, rows in outcomes.items():
        task_id, _ = attempt_key(key)
        for line, row in rows:
            if row[2].upper() == "TIMEOUT":
                target = timeout_attempt(key, row, keys_by_task[task_id], launches, outcomes)
                if target is None:
                    unmatched[task_id].append((line, row))
                else:
                    timeouts[target].append((line, row))

    work = []
    for task_id in sorted(required | board.keys() | keys_by_task.keys() | events.keys() | folders.keys(),
                          key=lambda key: int(key[2:])):
        if task_id == own_id and task_id not in required:
            continue
        keys = sorted(keys_by_task[task_id] or {task_id}, key=lambda key: attempt_key(key)[1])
        latest = keys[-1]
        active_rows = [row for row in board.get(task_id, [])
                       if row["board_status"].strip().casefold() not in CLOSED
                       and not row["board_status"].strip().casefold().startswith("closed")]
        board_status = [row["board_status"] for row in board.get(task_id, [])]
        board_open = any(
            any(str(row.get(field, "")).startswith(str(args.date))
                for field in ("created_et", "started_et", "finished_et", "sent_et", "done_et"))
            or "created_et" not in row  # Backwards-compatible prefiltered scope export.
            for row in active_rows
        )
        open_or_unlisted = bool(active_rows) or not board_status
        all_lane = sorted(events.get(task_id, []))
        recent = bool(all_lane) or any(
            day(row[index]) == args.date
            for records, indices in ((launches, (1,)), (outcomes, (0, 1)))
            for key in keys for _, row in records.get(key, []) for index in indices
        )
        queued = open_or_unlisted and dated_queue_item(folders.get(task_id, []), args.queue, args.date)
        if task_id not in required and not board_open and not queued and not (open_or_unlisted and recent):
            continue

        latest_rows = [row for _, row in outcomes.get(latest, []) if row[2].upper() != "TIMEOUT"]
        latest_paths = [Path(row[0]) for _, row in reversed(launches.get(latest, []))]
        if not latest_paths and all_lane:
            latest_paths.append(all_lane[-1][2])
        latest_root, _ = resolve_folder(folders.get(task_id, []), latest_paths)
        latest_result, _ = read_result(attempt_folder(latest_root, attempt_key(latest)[1]))
        latest_verified = (latest_result == "SUCCESS" and bool(latest_rows)
                           and latest_rows[-1][2].upper() == "SUCCESS" and latest_rows[-1][5].upper() == "PASS")
        scopes = []
        if task_id in required:
            scopes.append("range")
        if board_open or (active_rows and (recent or queued)):
            scopes.append("board_open")
        if queued:
            scopes.append("dated_queue_item")
        if recent and open_or_unlisted and not latest_verified:
            scopes.append("day_unresolved")
        if scopes:
            for key in keys:
                work.append((task_id, key, scopes, board_status, all_lane, latest))

    for task_id, key, scopes, board_status, all_lane, latest in work:
        launch_rows = launches.get(key, [])
        normal = [(n, row) for n, row in outcomes.get(key, []) if row[2].upper() != "TIMEOUT"]
        timeout_rows = [n for n, _ in timeouts[key]]
        outcome = normal[-1][1][2].upper() if normal else ""
        verdict = normal[-1][1][5].upper() if normal else ""
        # Lane logs without attempt keys are supplemental evidence for single-attempt tasks.
        lane = all_lane if len(keys_by_task[task_id]) <= 1 else []
        recorded = [Path(row[0]) for _, row in reversed(launch_rows)]
        if not recorded and lane:
            recorded.append(lane[-1][2])
        if not recorded and key != latest:
            recorded = [Path(row[0]) for _, row in reversed(launches.get(latest, []))]
        if not recorded:
            recorded = [Path(row[0]) for _, row in reversed(launches.get(task_id, []))]
        root, ambiguous = resolve_folder(folders.get(task_id, []), recorded)
        folder = attempt_folder(root, attempt_key(key)[1])
        result, body = read_result(folder)
        proof = list(artifacts(folder, body)) if folder and "SUCCESS" in (outcome, result) else []
        external = ""
        checker = args.queue / "tools" / "check_task_evidence.py"
        if result == "SUCCESS" and checker.is_file() and any((folder / name).is_file() for name in EXTERNAL):
            check = run([sys.executable, "-B", str(checker), str(folder)],
                        capture_output=True, check=False, env={**os.environ, "DELIVERY_AUDIT": "0"})
            external = {0: "PASS", 1: "FAIL"}.get(check.returncode, "ERROR")

        timeout = bool(timeout_rows or (folder and (folder / "TIMEOUT.md").is_file()))
        launched = bool(launch_rows or lane or timeout or normal)
        flags = []
        if len({path.name for path in folders.get(task_id, [])}) > 1:
            flags.append("duplicate_task_id")
        if ambiguous:
            flags.append("ambiguous_folder")
        elif not root:
            flags.append("task_folder_missing")
        if unmatched[task_id] and key == latest:
            flags.append("timeout_attempt_ambiguous")
        if launched and result in ("", "MISSING") and not ambiguous:
            flags.append("missing_result")
        if launched and timeout and result in ("", "MISSING") and not ambiguous:
            flags.append("timeout_no_result")
        if result == "INVALID":
            flags.append("invalid_result_status")
        if outcome in ("SUCCESS", "BLOCKED", "FAILED") and result in ("SUCCESS", "BLOCKED", "FAILED") and outcome != result:
            flags.append("status_drift")
        if "SUCCESS" in (outcome, result) and not ambiguous and not proof:
            flags.append("success_no_proof_artifact")
        if external in ("FAIL", "ERROR"):
            flags.append("external_evidence_" + external.lower())
        if outcome == "SUCCESS" and verdict == "FAIL":
            flags.append("success_verifier_fail")
        if not normal and result in ("SUCCESS", "BLOCKED", "FAILED"):
            flags.append("result_no_dispatch_outcome")
        if not launched and not body and folder:
            flags.append("no_launch_record")
        elif not normal and not timeout and not body and launched:
            if running_task(root, launch_rows, processes, args.queue):
                flags.append("running_no_result")
            elif lane and lane[-1][1] == "done":
                flags.append("lane_ended")
            else:
                flags.append("completion_pending")
        counts.update(flags)
        counts.update(["in_scope"])
        report.append([task_id, ",".join(scopes), " | ".join(board_status), str(folder or ""),
                       outcome or ("TIMEOUT" if timeout_rows else ""), result, verdict, external,
                       len(proof), ",".join(flags), key])
        evidence_rows.append([task_id, str(folder / "RESULT.md") if folder else "",
                              ",".join(str(n) for n, _ in launch_rows),
                              ",".join(map(str, sorted([n for n, _ in normal] + timeout_rows))),
                              ",".join(event[3] for event in lane),
                              str(folder / "TIMEOUT.md") if folder and (folder / "TIMEOUT.md").is_file() else "",
                              ",".join(str(n) for n in timeout_rows), " | ".join(proof),
                              " | ".join(str(p) for p in folders.get(task_id, [])), key,
                              ",".join(str(n) for n, _ in unmatched[task_id]) if key == latest else ""])

    args.evidence.mkdir(parents=True, exist_ok=True)
    write_tsv(args.output, ["task_id", "scope", "board_status", "folder", "outcome_status",
                            "result_status", "verifier", "external_evidence", "proof_count", "flags", "attempt_key"], report)
    write_tsv(args.evidence / "sources.tsv", ["task_id", "result_path", "launch_lines", "outcome_lines",
              "lane_log_lines", "timeout_path", "timeout_outcome_lines", "proof_paths_relative_to_folder",
              "folder_candidates", "attempt_key", "unmatched_timeout_lines"], evidence_rows)
    write_tsv(args.evidence / "input-hashes.tsv", ["path", "sha256", "bytes"],
              ((str(path), *snapshot) for path, snapshot in zip(paths, (launch_hash, outcome_hash))))
    counts["attempt_rows"] = counts.pop("in_scope", 0)
    counts["unique_tasks"] = len({row[0] for row in report})
    print(f"Audit date ET: {args.date}. Required range: T-{args.start} through T-{args.end}.")
    for flag, count in sorted(counts.items()):
        print(f"{flag}\t{count}")


if __name__ == "__main__":
    main()
