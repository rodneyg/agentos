#!/usr/bin/env python3
"""Scan every used Mini task ID and allocate the next unused ones.

Sources (structural IDs only, not prose mentions in LESSONS or TASK_RULES):
  ~/T-* folders
  ~/agent-queue/{ready,parked,held,superseded,next-queue,next-queue/dropped}
  staging* task folders and tasks.json
  dispatch/claimed, dispatch/launched.tsv, dispatch/outcomes.tsv
  live pid files under headless/, cloud/, screen/, browser-parallel/
  pending-board-update.tsv task_id columns
  Board snapshots (monitor-*/board-*.json, staging-*/board_rows*.json)
  optional Board export: ~/agent-queue/board-export.{tsv,csv} with an ID column
  TASKS.tsv when the id column is a T- id

Usage:
  python3 ~/agent-queue/tools/task_ids.py
  python3 ~/agent-queue/tools/task_ids.py --allocate 3
  python3 ~/agent-queue/tools/task_ids.py --self-test
"""
from __future__ import annotations

import argparse
import fcntl
import csv
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

HOME = Path.home()
QUEUE = HOME / 'agent-queue'
RESERVED_REL = 'dispatch/task-ids-reserved.tsv'
LOCK_REL = 'dispatch/task-ids.lock'
RESERVED_HEADER = 'id' + chr(9) + 'reserved_at' + chr(9) + 'holder' + chr(10)
RESERVE_MAX_AGE_H = 24.0
DIR_ID = re.compile(r'^T-(\d+)(?:-|$)', re.I)
BARE_ID = re.compile(r'^T-(\d+)$', re.I)
ANY_ID = re.compile(r'\bT-(\d+)\b')
FOLDER_ROOTS = (
    'ready', 'parked', 'held', 'superseded', 'candidate',
    'next-queue', 'handoffs', 'handoffs/backlog',
)
PID_ROOTS = ('headless', 'cloud', 'screen', 'browser-parallel', 'windows')
SKIP_DIR_NAMES = {'.git', '__pycache__', 'node_modules', 'resumes', 'apply-locks'}


def _add(used: dict[int, list[str]], number: int, source: str) -> None:
    used.setdefault(number, []).append(source)


def _add_name(used: dict[int, list[str]], name: str, source: str) -> None:
    match = DIR_ID.match(name) or BARE_ID.match(name)
    if match:
        _add(used, int(match.group(1)), source)


def _walk_json_ids(obj, used: dict[int, list[str]], source: str) -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            match = BARE_ID.match(str(key).strip())
            if match:
                _add(used, int(match.group(1)), source)
            if str(key).lower() in {'id', 'task_id', 'task', 'board_row', 'board row', 'board id'}:
                if isinstance(value, str) and BARE_ID.match(value.strip()):
                    _add(used, int(BARE_ID.match(value.strip()).group(1)), source)
            _walk_json_ids(value, used, source)
    elif isinstance(obj, list):
        for item in obj:
            _walk_json_ids(item, used, source)
    elif isinstance(obj, str) and BARE_ID.match(obj.strip()):
        _add(used, int(BARE_ID.match(obj.strip()).group(1)), source)


def _scan_tsv_first_or_id_column(path: Path, used: dict[int, list[str]], source: str) -> None:
    try:
        text = path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return
    lines = text.splitlines()
    if not lines:
        return
    header = lines[0].split('\t')
    id_idx = 0
    lowered = [h.strip().lower() for h in header]
    for name in ('id', 'task_id', 'task id', 'board row', 'board id', 'task'):
        if name in lowered:
            id_idx = lowered.index(name)
            break
    start = 1 if any(h in lowered for h in ('id', 'task_id', 'task id', 'board row', 'board id', 'task')) else 0
    for line in lines[start:]:
        cols = line.split('\t')
        if not cols:
            continue
        cell = cols[id_idx].strip() if id_idx < len(cols) else cols[0].strip()
        match = BARE_ID.match(cell) or DIR_ID.match(cell)
        if match:
            _add(used, int(match.group(1)), source)


def _scan_board_export(path: Path, used: dict[int, list[str]]) -> None:
    try:
        raw = path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return
    dialect = csv.excel_tab if path.suffix.lower() == '.tsv' else csv.excel
    try:
        rows = list(csv.reader(raw.splitlines(), dialect=dialect))
    except csv.Error:
        return
    if not rows:
        return
    header = [c.strip().lower() for c in rows[0]]
    idx = None
    for name in ('id', 'task id', 'task_id', 'board row', 'board id'):
        if name in header:
            idx = header.index(name)
            break
    if idx is None:
        return
    for row in rows[1:]:
        if idx >= len(row):
            continue
        match = BARE_ID.match(row[idx].strip()) or DIR_ID.match(row[idx].strip())
        if match:
            _add(used, int(match.group(1)), f'board-export:{path.name}')


def used_task_ids(home: Path | None = None, queue: Path | None = None) -> dict[int, list[str]]:
    """Return {number: [sources]} for every allocated task ID found on the Mini."""
    home = home or HOME
    queue = queue or (home / 'agent-queue' if home == HOME else home / 'agent-queue')
    if home == HOME and not queue.exists() and QUEUE.exists():
        queue = QUEUE
    used: dict[int, list[str]] = {}

    if home.is_dir():
        for path in home.iterdir():
            if path.is_dir():
                _add_name(used, path.name, f'home:{path.name}')

    if queue.is_dir():
        for rel in FOLDER_ROOTS:
            root = queue.joinpath(*rel.split('/'))
            if not root.is_dir():
                continue
            for path in root.iterdir():
                if path.is_dir() or path.name.startswith('T-'):
                    _add_name(used, path.name, f'{rel}:{path.name}')
            dropped = root / 'dropped'
            if dropped.is_dir():
                for path in dropped.iterdir():
                    if path.is_dir() or path.name.startswith('T-'):
                        _add_name(used, path.name, f'{rel}/dropped:{path.name}')

        claimed = queue / 'dispatch' / 'claimed'
        if claimed.is_dir():
            for path in claimed.iterdir():
                _add_name(used, path.name, f'dispatch/claimed:{path.name}')

        for rel in PID_ROOTS:
            root = queue / rel
            if not root.is_dir():
                continue
            for path in root.glob('T-*.pid'):
                _add_name(used, path.name, f'{rel}:{path.name}')

        for name in ('launched.tsv', 'outcomes.tsv'):
            path = queue / 'dispatch' / name
            if path.is_file():
                for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
                    match = re.match(r'(T-\d+)', line)
                    if match:
                        _add(used, int(match.group(1).split('-')[1]), f'dispatch/{name}')

        for path in queue.glob('staging*'):
            if not path.is_dir():
                continue
            for child in path.iterdir():
                if child.is_dir():
                    _add_name(used, child.name, f'{path.name}:{child.name}')
            tasks = path / 'tasks.json'
            if tasks.is_file():
                try:
                    _walk_json_ids(json.loads(tasks.read_text(encoding='utf-8', errors='replace')), used, f'{path.name}/tasks.json')
                except (OSError, ValueError):
                    pass
            for snap in path.glob('board_rows*.json'):
                try:
                    _walk_json_ids(json.loads(snap.read_text(encoding='utf-8', errors='replace')), used, f'{path.name}/{snap.name}')
                except (OSError, ValueError):
                    pass

        for snap in queue.glob('monitor-*/board*.json'):
            try:
                _walk_json_ids(json.loads(snap.read_text(encoding='utf-8', errors='replace')), used, str(snap.relative_to(queue)))
            except (OSError, ValueError):
                pass

        tasks_tsv = queue / 'TASKS.tsv'
        if tasks_tsv.is_file():
            _scan_tsv_first_or_id_column(tasks_tsv, used, 'TASKS.tsv')

        for export in (queue / 'board-export.tsv', queue / 'board-export.csv'):
            if export.is_file():
                _scan_board_export(export, used)

        # pending Board updates: shallow globs only (do not walk repo clones)
        pending_paths = []
        for rel in ('ready', 'parked', 'held', 'superseded'):
            root = queue / rel
            if root.is_dir():
                pending_paths.extend(root.glob('*/pending-board-update.tsv'))
        nq = queue / 'next-queue'
        if nq.is_dir():
            pending_paths.extend(nq.glob('*/pending-board-update.tsv'))
            pending_paths.extend(nq.glob('dropped/*/pending-board-update.tsv'))
        if home.is_dir():
            pending_paths.extend(home.glob('T-*/pending-board-update.tsv'))
        for path in pending_paths:
            try:
                with path.open(encoding='utf-8-sig', newline='') as fh:
                    reader = csv.DictReader(fh, delimiter='\t')
                    if reader.fieldnames and 'task_id' in reader.fieldnames:
                        for row in reader:
                            cell = (row.get('task_id') or '').strip()
                            match = BARE_ID.match(cell)
                            if match:
                                _add(used, int(match.group(1)), f'pending-board:{path}')
            except (OSError, csv.Error):
                continue

    return used



# dispatch_pass.py TASK_NAME (and reddit_guard, workday_hours) only accept T-### with 3+ digits.
# Fault test Nov 20 2026 (empty-queue-discovery): on a fresh queue the allocator handed out T-13
# and every generated ticket was dispatch-ineligible forever.
MIN_TASK_ID = 100



def _lock_path(queue: Path) -> Path:
    path = Path(queue) / LOCK_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def reserved_path(queue: Path) -> Path:
    return Path(queue) / RESERVED_REL


def load_reserved_ids(queue: Path, now: float | None = None, max_age_h: float = RESERVE_MAX_AGE_H) -> dict[int, str]:
    """IDs reserved under the lock that have not expired and are not yet in a folder."""
    path = reserved_path(queue)
    out: dict[int, str] = {}
    if not path.is_file():
        return out
    now = time.time() if now is None else now
    try:
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return out
    for line in lines:
        if not line.strip() or line.startswith('id' + chr(9)):
            continue
        parts = line.split(chr(9))
        if len(parts) < 2:
            continue
        try:
            number = int(parts[0])
            reserved_at = float(parts[1])
        except ValueError:
            continue
        if now - reserved_at > max_age_h * 3600:
            continue
        out[number] = parts[2] if len(parts) > 2 else ''
    return out


def _write_reserved(queue: Path, rows: list[tuple[int, float, str]]) -> None:
    path = reserved_path(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [RESERVED_HEADER.rstrip(chr(10))]
    for n, ts, holder in rows:
        lines.append(chr(9).join([str(n), f"{ts:.6f}", str(holder)]))
    body = chr(10).join(lines) + chr(10)
    tmp = path.with_suffix(".tsv.tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(path)


def _open_lock(queue: Path):
    path = _lock_path(queue)
    fh = path.open('a+')
    fcntl.flock(fh, fcntl.LOCK_EX)
    return fh


def _pick_ids(count: int, taken: set[int], floor: int) -> list[int]:
    if count < 1:
        raise ValueError('count must be >= 1')
    start = max((max(taken) + 1) if taken else 1, floor)
    out: list[int] = []
    candidate = start
    while len(out) < count:
        if candidate not in taken:
            out.append(candidate)
        candidate += 1
    return out


def allocate_task_ids(count: int, used: dict[int, list[str]] | set[int] | None = None, home: Path | None = None,
                      queue: Path | None = None, floor: int = MIN_TASK_ID, reserve: bool | None = None,
                      holder: str = '') -> list[int]:
    """Return `count` fresh IDs (never below `floor`) that do not appear in the used set.

    When a queue is available (or `used` is omitted so we scan the disk), IDs are
    reserved atomically under dispatch/task-ids.lock so two stagers cannot be
    handed the same number before either folder exists. Pass reserve=False for
    pure in-memory tests.
    """
    if reserve is None:
        reserve = used is None or queue is not None
    if not reserve:
        if used is None:
            used_map = used_task_ids(home=home, queue=queue)
            taken = set(used_map)
        elif isinstance(used, dict):
            taken = set(used)
        else:
            taken = set(used)
        return _pick_ids(count, taken, floor)

    q = Path(queue) if queue is not None else (Path(home) / 'agent-queue' if home is not None else QUEUE)
    fh = _open_lock(q)
    try:
        if used is None:
            taken = set(used_task_ids(home=home, queue=q))
        elif isinstance(used, dict):
            taken = set(used)
        else:
            taken = set(used)
        reserved = load_reserved_ids(q)
        taken |= set(reserved)
        # Drop reservations that have already materialized as folders or other sources.
        live = set(used_task_ids(home=home, queue=q))
        kept = [(n, time.time(), reserved[n]) for n in reserved if n not in live]
        # Re-read reserved timestamps
        path = reserved_path(q)
        ts_map: dict[int, float] = {}
        if path.is_file():
            for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
                parts = line.split(chr(9))
                if len(parts) >= 2 and parts[0].isdigit():
                    try:
                        ts_map[int(parts[0])] = float(parts[1])
                    except ValueError:
                        pass
        kept = [(n, ts_map.get(n, time.time()), h) for n, _, h in kept]
        picked = _pick_ids(count, taken, floor)
        now = time.time()
        held = holder or f'pid:{os.getpid()}'
        kept.extend((n, now, held) for n in picked)
        _write_reserved(q, kept)
        return picked
    finally:
        try:
            fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()


def next_task_id(used=None, home=None, queue=None, reserve=None) -> int:
    return allocate_task_ids(1, used=used, home=home, queue=queue, reserve=reserve)[0]


def self_test() -> None:
    with tempfile.TemporaryDirectory(prefix='task-ids-') as tmp:
        home = Path(tmp)
        queue = home / 'agent-queue'
        (home / 'T-10-example').mkdir()
        (queue / 'ready' / 'T-12-ready').mkdir(parents=True)
        (queue / 'next-queue' / 'dropped').mkdir(parents=True)
        (queue / 'next-queue' / 'T-13-staged').mkdir()
        (queue / 'next-queue' / 'dropped' / 'T-14-dropped').mkdir()
        (queue / 'dispatch').mkdir()
        (queue / 'dispatch' / 'claimed' / 'T-15').mkdir(parents=True)
        (queue / 'dispatch' / 'launched.tsv').write_text('T-16\t/tmp/T-16\t2026-11-20T08:00:00-05:00\t1\n')
        (queue / 'dispatch' / 'outcomes.tsv').write_text('T-17\t2026-11-20T08:00:00-05:00\t2026-11-20T08:01:00-05:00\tSUCCESS\n')
        (queue / 'headless').mkdir()
        (queue / 'headless' / 'T-18-run.pid').write_text('1\n')
        staging = queue / 'staging-test'
        staging.mkdir()
        (staging / 'tasks.json').write_text('[{"id": "T-19", "title": "x"}]\n')
        (queue / 'monitor-test').mkdir()
        (queue / 'monitor-test' / 'board-upd.json').write_text('{"T-20": ["Done"]}\n')
        (queue / 'board-export.tsv').write_text('id\tStatus\nT-21\tDone\n')
        (home / 'T-10-example' / 'pending-board-update.tsv').write_text(
            'task_id\tsheet\ttab\trow_or_key\tfield\tvalue\trecorded_at_et\nT-10\tboard\tTasks\tT-10\tStatus\tIn progress\t2026-11-20 08:00\n'
        )
        used = used_task_ids(home=home, queue=queue)
        expected = {10, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21}
        missing = expected - set(used)
        extra = set(used) - expected
        assert not missing, missing
        assert not extra, extra
        allocated = allocate_task_ids(3, used=used, floor=1)
        assert allocate_task_ids(1, used=set()) == [MIN_TASK_ID]
        assert allocated == [22, 23, 24], allocated
        # colliding requested numbers must be skipped
        taken = set(used) | {22}
        assert allocate_task_ids(2, used=taken, floor=1) == [23, 24]
        print(f'PASS: {len(expected)} sources, allocate {allocated}')
        a = allocate_task_ids(2, home=home, queue=queue)
        b = allocate_task_ids(2, home=home, queue=queue)
        assert not set(a) & set(b), (a, b)
        print(f'PASS: reserved {a} then {b} without overlap')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--allocate', type=int, metavar='N', help='print N fresh IDs')
    parser.add_argument('--json', action='store_true', help='print used IDs as JSON')
    parser.add_argument('--self-test', action='store_true')
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    used = used_task_ids()
    if args.json and not args.allocate:
        json.dump({f'T-{n}': srcs for n, srcs in sorted(used.items())}, sys.stdout)
        print()
        return 0
    if args.allocate:
        ids = allocate_task_ids(args.allocate, used=used, home=HOME, queue=QUEUE)
        print(' '.join(f'T-{n}' for n in ids))
        return 0
    maximum = max(used) if used else 0
    nxt = allocate_task_ids(1, used=used, home=HOME, queue=QUEUE)[0]
    print(f'used={len(used)} max=T-{maximum} next=T-{nxt}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
