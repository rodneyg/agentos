#!/usr/bin/env python3
"""Promote lint-clean next-queue tasks into ready/ so dispatch_pass can launch them.

Official checks still review with review_batch.py and cut with drop_item.py.
This helper does not drop items, does not raise caps, does not start screen
jobs, and does not move a folder whose id is already in ready/, claimed, or
a live home task directory.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT_DEFAULT = Path.home() / 'agent-queue'
ID_RE = re.compile(r'^(T-\d+)(?:-|$)')


def _print_log(task: str, event: str, detail: str) -> None:
    print(f"{task}\t{event}\t{detail}", flush=True)


def _task_id(folder: Path) -> str | None:
    match = ID_RE.match(folder.name)
    return match.group(1) if match else None


def _home_collision(home: Path, task_id: str) -> Path | None:
    hits = sorted(p for p in home.glob(f'{task_id}-*') if p.is_dir())
    return hits[0] if hits else None


def _ready_collision(ready: Path, task_id: str) -> Path | None:
    hits = sorted(p for p in ready.glob(f'{task_id}-*') if p.is_dir())
    return hits[0] if hits else None


def run_review_batch(queue: Path, log) -> dict:
    script = queue / 'review_batch.py'
    result = {'ran': False, 'returncode': None, 'suggested_drops': 0, 'staged': 0}
    if not script.is_file():
        log('watchdog', 'dispatch-promote-review-skip', 'review_batch.py missing')
        return result
    proc = subprocess.run(
        [sys.executable, str(script)],
        cwd=str(Path.home()),
        capture_output=True,
        text=True,
        timeout=120,
    )
    result['ran'] = True
    result['returncode'] = proc.returncode
    out = (proc.stdout or '') + (('STDERR:\n' + proc.stderr) if proc.stderr else '')
    log_path = queue / 'next-queue' / 'review_batch-latest.txt'
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(out, encoding='utf-8')
    for line in out.splitlines():
        if line.startswith('== SUGGESTED DROPS'):
            m = re.search(r'\((\d+)\)', line)
            if m:
                result['suggested_drops'] = int(m.group(1))
        if line.startswith('staged (in next-queue, not dropped):'):
            m = re.search(r'(\d+)\s*$', line)
            if m:
                result['staged'] = int(m.group(1))
    log(
        'watchdog',
        'dispatch-promote-review',
        f"returncode={proc.returncode} suggested_drops={result['suggested_drops']} "
        f"staged={result['staged']} log={log_path}",
    )
    return result


def promote(queue: Path, log=_print_log, run_review: bool = True) -> dict:
    """Move lint-clean next-queue folders into ready/. Returns counts."""
    sys.path.insert(0, str(queue / 'tools'))
    import stage_lint  # noqa: WPS433

    queue = queue.resolve()
    nxt = queue / 'next-queue'
    ready = queue / 'ready'
    home = Path.home()
    claimed = queue / 'dispatch' / 'claimed'
    ready.mkdir(parents=True, exist_ok=True)
    stats = {
        'promoted': 0,
        'skipped_lint': 0,
        'skipped_collision': 0,
        'skipped_other': 0,
        'folders': [],
        'review': {},
    }
    if not nxt.is_dir():
        log('watchdog', 'dispatch-promote-skip', 'next-queue missing')
        return stats
    folders = sorted(
        p for p in nxt.iterdir()
        if p.is_dir() and p.name != 'dropped' and ID_RE.match(p.name)
    )
    if not folders:
        log('watchdog', 'dispatch-promote-skip', 'next-queue empty')
        return stats
    if run_review:
        try:
            stats['review'] = run_review_batch(queue, log)
        except Exception as error:  # noqa: BLE001
            log('watchdog', 'dispatch-promote-review-error', f'{type(error).__name__}: {error}')

    for folder in folders:
        task_id = _task_id(folder)
        if not task_id:
            stats['skipped_other'] += 1
            continue
        issues = stage_lint.lint(folder, queue)
        if issues:
            log(task_id, 'dispatch-promote-lint', f"{folder.name}: {'; '.join(issues)}")
            stats['skipped_lint'] += 1
            continue
        dest = ready / folder.name
        collision = dest if dest.exists() else _ready_collision(ready, task_id)
        home_hit = _home_collision(home, task_id)
        claimed_hit = (claimed / task_id).exists()
        if collision or home_hit or claimed_hit:
            reason = []
            if collision:
                reason.append(f'ready={collision}')
            if home_hit:
                reason.append(f'home={home_hit}')
            if claimed_hit:
                reason.append('claimed')
            log(task_id, 'dispatch-promote-skip', f"{folder.name}: already present ({'; '.join(reason)})")
            stats['skipped_collision'] += 1
            continue
        try:
            folder.rename(dest)
        except OSError as error:
            log(task_id, 'dispatch-promote-error', f'{folder.name}: {error}')
            stats['skipped_other'] += 1
            continue
        log(task_id, 'dispatch-promoted', dest.name)
        stats['promoted'] += 1
        stats['folders'].append(dest.name)

    log(
        'watchdog',
        'dispatch-promote-summary',
        f"promoted={stats['promoted']} lint={stats['skipped_lint']} "
        f"collision={stats['skipped_collision']} other={stats['skipped_other']}",
    )
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('queue', nargs='?', default=str(ROOT_DEFAULT), help='Queue root (default ~/agent-queue)')
    parser.add_argument('--no-review', action='store_true', help='Skip review_batch.py')
    args = parser.parse_args()
    stats = promote(Path(args.queue), run_review=not args.no_review)
    print(f"PROMOTED {stats['promoted']}", flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
