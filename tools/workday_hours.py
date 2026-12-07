#!/usr/bin/env python3
"""Report dispatch activity for an ET date and current queued estimates."""

import argparse
import csv
import os
import re
import subprocess
import sys
import tempfile
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from math import ceil
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
UTC = timezone.utc
TASK_NAME = re.compile(r"(T-\d{3,})(?:-[a-z0-9-]+)?")
RESULT_STATUSES = ("SUCCESS", "BLOCKED", "FAILED")
STATUSES = (*RESULT_STATUSES, "VERIFY_FAILED", "TIMEOUT", "MISSING")
GOAL_HOURS = 12
LANES = ("headless", "cloud", "browser-parallel", "screen")
WRAPPER_EVENT = re.compile(
    r"^[A-Z][a-z]{2} ([A-Z][a-z]{2} +\d+) (\d\d:\d\d:\d\d) [A-Z]{3,4} (\d{4}) "
    r"(?:(headless|cloud|bp) )?(start|done) (/.+?)(?: \(exit (\d+)\)| model=.*| \(slot.*\))?"
)


def read_lines(path, limit=None):
    try:
        with path.open(encoding="utf-8", errors="replace") as source:
            lines = source if limit is None else (source.readline() for _ in range(limit))
            return [line.strip() for line in lines if line.strip()]
    except FileNotFoundError:
        return []


def parse_time(value):
    try:
        stamp = datetime.fromisoformat(value.strip().removesuffix(" ET"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=ET)
    return stamp.astimezone(UTC)


def ledger_rows(path, width):
    try:
        with path.open(encoding="utf-8", newline="") as source:
            for row in csv.reader(source, delimiter="\t"):
                if len(row) == width:
                    yield row
    except FileNotFoundError:
        return


def estimate(directory):
    lines = read_lines(directory / "ESTIMATE_MIN", 1)
    try:
        minutes = int(lines[0])
    except (IndexError, ValueError):
        return None
    return minutes if minutes >= 0 else None


def result_status(lines):
    if lines and lines[0].startswith("STATUS: "):
        status = lines[0].removeprefix("STATUS: ")
        if status in RESULT_STATUSES:
            return status
    return None


def modified_at(path):
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, UTC).replace(microsecond=0)
    except FileNotFoundError:
        return None


def timeout_at(path):
    for line in read_lines(path):
        if line.startswith("- Timed out: "):
            stamp = parse_time(line.removeprefix("- Timed out: "))
            if stamp is not None:
                return stamp
    return modified_at(path)


def open_queue(root, launched):
    seen = set(launched)
    for name in ("ready", "next-queue"):
        count = minutes = missing = 0
        for directory in sorted((root / name).iterdir()):
            match = TASK_NAME.fullmatch(directory.name)
            if not match or not (directory / "TASK.md").is_file():
                continue
            key = match[1]
            if key in seen or (directory / "RESULT.md").is_file() or (directory / "TIMEOUT.md").is_file():
                continue
            seen.add(key)
            count += 1
            value = estimate(directory)
            minutes += value or 0
            missing += value is None
        yield name, count, minutes, missing


def task_category(directory, categories):
    explicit = read_lines(directory / "CATEGORY", 1)
    if explicit:
        return explicit[0]
    if directory.name in categories:
        return categories[directory.name]
    slug = re.sub(r"^t-\d+-", "", directory.name.lower())
    if slug.startswith(("exp-", "experiment-")):
        return "experiments"
    if slug.startswith(("apply-", "job-", "jobs-", "dots-", "instinct-", "handoff-")):
        return "applications"
    if slug.startswith(("system-", "queue-", "dispatch-", "headless-")):
        return "system"
    if (directory / "REPO").is_file() or slug.startswith(
        ("vouch-", "safedose-", "safe-dose-", "code-", "pr-", "merge-")
    ):
        return "build"
    return "other"


def wrapper_runs(root):
    """Pair starts and finishes by exact path and lane, ignoring repeated log lines."""
    starts = {}
    for name in ("screen.log", "bp.log", "cloud.log"):
        for line in read_lines(root / name):
            match = WRAPPER_EVENT.fullmatch(line)
            if not match:
                continue
            day, clock, year, prefix, event, path, exit_code = match.groups()
            try:
                stamp = datetime.strptime(f"{day} {clock} {year}", "%b %d %H:%M:%S %Y")
            except ValueError:
                continue
            stamp = stamp.replace(tzinfo=ET).astimezone(UTC)
            lane = {None: "screen", "bp": "browser-parallel"}.get(prefix, prefix)
            key = (lane, Path(path))
            if event == "start":
                starts[key] = stamp
            else:
                start = starts.pop(key, None)
                if start is not None and start < stamp:
                    yield Path(path), lane, start, stamp, exit_code == "0"


def runtime_calibration(root, day=None):
    """Return actual minutes for completed tasks in the seven ET days ending on day."""
    start, end = day_bounds(day or datetime.now(ET).date())
    window_start = (start.astimezone(ET) - timedelta(days=6)).astimezone(UTC)
    categories = {}
    manifest = root / "next-queue" / "MANIFEST.tsv"
    for _, category, _, _, _, folder in ledger_rows(manifest, 6):
        if category != "category":
            categories[folder] = category

    dispatch = root / "dispatch"
    launches = defaultdict(list)
    for key, location, stamp, _ in ledger_rows(dispatch / "launched.tsv", 4):
        launched = parse_time(stamp)
        if launched and not key.endswith("-verify"):
            launches[Path(location)].append((launched, key))
    for attempts in launches.values():
        attempts.sort()

    outcomes = {}
    for key, stamp, finished, status, _, _, verdict in ledger_rows(dispatch / "outcomes.tsv", 7):
        launched, finished = parse_time(stamp), parse_time(finished)
        if launched and finished and status.upper() != "TIMEOUT":
            outcomes[key, launched] = finished, status.upper(), verdict.strip().upper()

    samples = defaultdict(list)

    def add(directory, lane, launched, finished):
        if lane in LANES and window_start <= finished < end and launched < finished:
            samples[lane, task_category(directory, categories)].append(
                (finished - launched).total_seconds() / 60
            )

    covered = set()
    runs = defaultdict(list)
    for directory, lane, launched, finished, clean_exit in set(wrapper_runs(root)):
        if not directory.name.endswith("-verify"):
            runs[directory].append((launched, finished, lane, clean_exit))

    for directory, intervals in runs.items():
        outer_end = None
        attempts = launches[directory]
        launch_times = [stamp for stamp, _ in attempts]
        # When cloud or browser-parallel calls headless, the outer interval owns the runtime.
        lane_order = {"cloud": 0, "browser-parallel": 0, "screen": 1, "headless": 2}
        for launched, finished, lane, clean_exit in sorted(
            intervals, key=lambda run: (run[0], -run[1].timestamp(), lane_order[run[2]])
        ):
            if outer_end is not None and finished <= outer_end:
                continue
            outer_end = finished
            index = bisect_right(launch_times, launched + timedelta(seconds=2)) - 1
            attempt = attempts[index] if index >= 0 else None
            if attempt:
                dispatch_start, key = attempt
                outcome = outcomes.get((key, dispatch_start))
                # The result may arrive just before the wrapper records its start.
                if outcome and launched - timedelta(seconds=2) <= outcome[0] <= finished:
                    covered.add((key, dispatch_start))
                    if clean_exit and outcome[1:] == ("SUCCESS", "PASS"):
                        add(directory, lane, launched, finished)
                    continue
            if not clean_exit or not window_start <= finished < end:
                continue
            # Direct jobs may have no dispatch outcome. Credit the run that wrote this result.
            result = directory / "RESULT.md"
            recorded = modified_at(result)
            if recorded is not None and launched <= recorded <= finished:
                receipt = read_lines(directory / "VERIFIED.md", 1)
                if result_status(read_lines(result, 1)) == "SUCCESS" and receipt != ["VERDICT: FAIL"]:
                    add(directory, lane, launched, finished)

    for directory, attempts in launches.items():
        for launched, key in attempts:
            outcome = outcomes.get((key, launched))
            if not outcome or outcome[1:] != ("SUCCESS", "PASS") or (key, launched) in covered:
                continue
            # LANE can change after a retry. Only use it for a single-attempt task.
            if len(attempts) == 1 and window_start <= outcome[0] < end:
                lane = read_lines(directory / "LANE", 1)
                if lane:
                    add(directory, lane[0], launched, outcome[0])
    return samples


def calibrated_estimate(samples, lane, category, default=30):
    minutes = samples.get((lane, category)) or [
        value for (sample_lane, _), values in samples.items() if sample_lane == lane
        for value in values
    ]
    return max(15, ceil(median(minutes)) if minutes else default)


def goal_metric(root, day):
    """Reuse the goal line verbatim so productive wall time has one source."""
    output = subprocess.check_output(
        [sys.executable, "-B", str(Path(__file__).with_name("hours_today.py")),
         "--queue-root", str(root), "--date", day.isoformat(), "--goal", str(GOAL_HOURS)],
        text=True, env={**os.environ, "TZ": ET.key},
    )
    for line in output.splitlines():
        if line.startswith("Done (wall-clock hours") and line.endswith("<- goal metric"):
            return line
    raise OSError("hours_today.py did not print the wall-clock goal metric")


def day_bounds(day):
    return tuple(
        datetime.combine(value, time.min, ET).astimezone(UTC)
        for value in (day, day + timedelta(days=1))
    )


def report(root, day):
    start, end = day_bounds(day)
    dispatch = root / "dispatch"
    launches = {}
    launched_keys = set()
    for key, directory, stamp, _ in ledger_rows(dispatch / "launched.tsv", 4):
        if key.endswith("-verify"):
            continue
        launched_keys.add(key)
        launched = parse_time(stamp)
        if launched and launched < end:
            launches.setdefault(key, (Path(directory), launched))

    outcomes = {}
    timeouts = {}
    for key, _, stamp, status, _, _, verdict in ledger_rows(dispatch / "outcomes.tsv", 7):
        finished = parse_time(stamp)
        status = status.upper()
        if status == "SUCCESS" and verdict.strip().upper() == "FAIL":
            status = "VERIFY_FAILED"  # Nov 20 2026 attempt lifecycle: only verified work counts
        if key not in launches or finished is None or finished < launches[key][1]:
            continue
        if status == "TIMEOUT":
            timeouts[key] = max(finished, timeouts.get(key, finished))
        elif status in (*RESULT_STATUSES, "MISSING", "VERIFY_FAILED"):
            outcomes[key] = (status, finished)

    finished_counts = Counter()
    launched_count = runtime = unfinished = 0
    for key, (directory, launched) in launches.items():
        launched_today = launched >= start
        launched_count += launched_today
        result = directory / "RESULT.md"
        local_status = result_status(read_lines(result, 1))
        timeout = timeouts.get(key) or timeout_at(directory / "TIMEOUT.md")
        status, finished = outcomes.get(key, (None, None))
        if local_status == "SUCCESS" and status == "VERIFY_FAILED":
            local_status = "VERIFY_FAILED"
        if local_status and local_status != status:
            status, finished = local_status, modified_at(result)
        if timeout and timeout >= launched and status not in (*RESULT_STATUSES, "VERIFY_FAILED"):
            status, finished = "TIMEOUT", timeout
        if finished is None or finished < launched:
            unfinished += launched_today
            continue
        runtime_end = max(finished, timeout) if timeout else finished
        runtime += max(0, (min(runtime_end, end) - max(launched, start)).total_seconds())
        if start <= finished < end:
            finished_counts[status] += 1

    # The queue is a current snapshot even when the report date is historical.
    queue = list(open_queue(root, launched_keys))
    samples = runtime_calibration(root, day)
    lines = [
        f"Workday hours for {day.isoformat()} ET",
        f"Tasks launched: {launched_count}",
        f"Tasks finished: {sum(finished_counts.values())}",
        *(f"  {status}: {finished_counts[status]}" for status in STATUSES),
        goal_metric(root, day),
        f"Actual runtime hours: {runtime / 3600:.2f}",
        f"Launches on this date with no recorded end: {unfinished}",
        "Open queue (current snapshot):",
        *(f"  {name}/: {count} tasks, {minutes / 60:.2f} h estimated, {missing} without a valid estimate"
          for name, count, minutes, missing in queue),
        f"  Total: {sum(row[1] for row in queue)} tasks, {sum(row[2] for row in queue) / 60:.2f} h estimated",
        "",
        "Runtime sums recorded dispatch task intervals within the ET day.",
        "Runtime calibration (seven ET days through the report date):",
        "  Lane | Category | Samples | Median actual minutes | Default ESTIMATE_MIN",
        *(f"  {lane} | {category} | {len(values)} | {median(values):.2f} | "
          f"{calibrated_estimate(samples, lane, category)}"
          for (lane, category), values in sorted(samples.items())),
        *([] if samples else ["  No completed task runtimes available."]),
        "  Defaults round up and use a 15-minute minimum.",
        "  Categories without samples use the lane median. Lanes without samples default to 30 minutes.",

    ]
    return "\n".join(lines)


def self_test():
    # Keep generated fixtures under the caller's working directory by default.
    with tempfile.TemporaryDirectory(prefix="workday-hours-", dir=Path.cwd()) as temporary:
        root = Path(temporary)
        for name in ("dispatch", "ready", "next-queue"):
            (root / name).mkdir()

        def task(key, minutes, parent=root):
            directory = parent / f"{key}-fixture"
            directory.mkdir()
            (directory / "TASK.md").touch()
            if minutes is not None:
                (directory / "ESTIMATE_MIN").write_text(str(minutes))
            return directory

        def result(directory, status, stamp):
            path = directory / "RESULT.md"
            path.write_text(f"STATUS: {status}\n")
            seconds = parse_time(stamp).timestamp()
            os.utime(path, (seconds, seconds))

        launches = []
        outcomes = []
        for key, minutes, start, end, status in (
            ("T-1001", 90, "19T23:30", "20T00:30", "SUCCESS"),
            ("T-1002", 120, "20T01:00", "20T01:30", "BLOCKED"),
            ("T-1003", 600, "20T02:00", "20T02:15", "MISSING"),
            ("T-1004", 30, "20T03:00", "20T04:00", None),
            ("T-1005", None, "20T22:30", "21T00:30", "FAILED"),
            ("T-1006", None, "20T05:00", "20T05:30", "SUCCESS"),
            ("T-1007", 42, "20T18:00", "20T19:00", None),
            ("T-1008", 30, "20T06:00", "20T06:30", None),
            ("T-1009", 9, "20T07:00", "20T08:00", "MISSING"),
            ("T-1001-verify", 100, "20T08:00", "20T09:00", "SUCCESS"),
        ):
            directory = task(key, minutes)
            launch_stamp = f"2026-11-{start}:00-05:00"
            finish_stamp = f"2026-11-{end}:00-05:00"
            launches.append((key, directory, launch_stamp, 123))
            if status:
                outcomes.append((key, launch_stamp, finish_stamp, status, "script", 7, "PASS"))
            if key == "T-1003":
                outcomes.append((key, launch_stamp, finish_stamp, "timeout", "wrapper", 900, "timeout"))
            if key == "T-1004":
                result(directory, "SUCCESS", finish_stamp)
            if key == "T-1008":
                (directory / "TIMEOUT.md").write_text("# Timeout\n- Timed out: 2026-11-20 06:30:00 ET\n")
        task("T-1010", 30, root / "ready")
        task("T-1010", 120, root / "next-queue")
        task("T-1011", 60, root / "next-queue")
        task("T-1012", "unknown", root / "next-queue")
        task("T-1004", 120, root / "ready")
        result(task("T-1013", 60, root / "ready"), "FAILED", "2026-11-20T09:00:00-05:00")
        dropped = root / "next-queue" / "dropped"
        dropped.mkdir()
        task("T-1014", 120, dropped)
        for name, rows in (("launched", launches), ("outcomes", outcomes)):
            with (root / "dispatch" / f"{name}.tsv").open("w", newline="") as output:
                csv.writer(output, delimiter="\t").writerows(rows)
        lines = report(root, date(2026, 11, 20)).splitlines()
        expected = (
            "Tasks launched: 8", "Tasks finished: 7", "  SUCCESS: 3", "  BLOCKED: 1",
            "  FAILED: 0", "  TIMEOUT: 2", "  MISSING: 1",
            "Done (wall-clock hours with SUCCESS work underway, since midnight ET): 0.00 h  <- goal metric",
            "Actual runtime hours: 5.75", "Launches on this date with no recorded end: 1",
            "  ready/: 1 tasks, 0.50 h estimated, 0 without a valid estimate",
            "  next-queue/: 2 tasks, 1.00 h estimated, 1 without a valid estimate",
            "  Total: 3 tasks, 1.50 h estimated",
        )
        for line in expected:
            if line not in lines:
                raise AssertionError(f"Expected {line!r}\n" + "\n".join(lines))
        if "  FAILED: 1" not in report(root, date(2026, 11, 21)).splitlines():
            raise AssertionError("Cross-midnight failure belongs to the next day")
        calibration_self_test(root)
    print(f"PASS: {len(expected) + 1} report checks plus calibration fixtures")


def calibration_self_test(root):
    launched = root / "dispatch" / "launched.tsv"
    outcomes = root / "dispatch" / "outcomes.tsv"
    screen = root / "screen.log"
    with launched.open("w", newline="") as launch, outcomes.open("w", newline="") as outcome, screen.open("w") as log:
        for number, slug, lane, actual, verdict, use_wrapper in (
            (1, "system-fast", "headless", 5, "PASS", True),
            (2, "system-slow", "headless", 33, "PASS", True),
            (3, "system-verify-failure", "headless", 50, "FAIL", True),
            (4, "apply-fixture", "browser-parallel", 11, "PASS", False),
            (5, "vouch-fixture", "cloud", 24, "PASS", True),
            (6, "job-screen", "screen", 20, "PASS", True),
        ):
            key = f"T-200{number}"
            folder = root / f"{key}-{slug}"
            folder.mkdir()
            (folder / "LANE").write_text(lane)
            start = f"2026-11-20T1{number}:00:00-05:00"
            end = f"2026-11-20T1{number}:{actual:02}:00-05:00"
            csv.writer(launch, delimiter="\t").writerow((key, folder, start, 123))
            csv.writer(outcome, delimiter="\t").writerow((key, start, end, "SUCCESS", "script", 0.01, verdict))
            if use_wrapper:
                prefix = "" if lane == "screen" else lane + " "
                log.write(f"Fri Nov 20 1{number}:00:00 EST 2026 {prefix}start {folder}\n")
                if lane == "cloud":
                    log.write(f"Fri Nov 20 1{number}:01:00 EST 2026 headless start {folder} model=fixture\n")
                    log.write(f"Fri Nov 20 1{number}:{actual:02}:00 EST 2026 headless done {folder} (exit 0)\n")
                log.write(f"Fri Nov 20 1{number}:{actual:02}:00 EST 2026 {prefix}done {folder} (exit 0)\n")
    day = date(2026, 11, 20)
    samples = runtime_calibration(root, day)
    assert {key: sorted(values) for key, values in samples.items()} == {
        ("headless", "system"): [5, 33],
        ("browser-parallel", "applications"): [11],
        ("cloud", "build"): [24],
        ("screen", "applications"): [20],
    }, samples
    assert calibrated_estimate(samples, "headless", "system") == 19
    assert calibrated_estimate(samples, "browser-parallel", "applications") == 15
    assert not runtime_calibration(root, date(2026, 11, 27))
    lines = report(root, day).splitlines()
    assert "  VERIFY_FAILED: 1" in lines
    assert "  headless | system | 2 | 19.00 | 19" in lines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("date", nargs="?", type=date.fromisoformat, help="ET date (YYYY-MM-DD, default today)")
    parser.add_argument("--queue-root", type=Path, default=Path.home() / "agent-queue",
                        help="Queue directory containing dispatch/, ready/, and next-queue/")
    parser.add_argument("--self-test", action="store_true", help="Run fixture checks under the current directory")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return
    try:
        print(report(args.queue_root, args.date or datetime.now(ET).date()))
    except (OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"workday_hours: {error}\n")


if __name__ == "__main__":
    main()
