#!/usr/bin/env python3
"""Move a staged next-queue task to next-queue/dropped/ and append DROPPED.md.

Moving, never deleting. Usage:
  python3 ~/agent-queue/drop_item.py <task_id> "<reason>" [--evidence PATH]
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import shutil
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path.home() / 'agent-queue'
NEXT = ROOT / 'next-queue'
DROPPED_DIR = NEXT / 'dropped'
LOG = NEXT / 'DROPPED.md'
ID_RE = re.compile(r'^(T-\d+)(?:-|$)'
)
ET = ZoneInfo('America/Detroit')


def read(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return ''


def normalize_id(raw: str) -> str:
    text = raw.strip()
    if re.fullmatch(r'\d+', text):
        text = 'T-' + text
    if not re.fullmatch(r'T-\d+', text, re.I):
        raise SystemExit(f'bad task id: {raw!r} (expected T-1234)')
    return 'T-' + text.split('-', 1)[1]


def find_folder(task_id: str) -> Path:
    matches = sorted(
        p for p in NEXT.iterdir()
        if p.is_dir() and p.name != 'dropped' and ID_RE.match(p.name)
        and ID_RE.match(p.name).group(1) == task_id
    )
    if matches:
        return matches[0]
    already = sorted(
        p for p in DROPPED_DIR.iterdir()
        if p.is_dir() and ID_RE.match(p.name) and ID_RE.match(p.name).group(1) == task_id
    ) if DROPPED_DIR.is_dir() else []
    if already:
        raise SystemExit(f'{task_id} is already in {already[0]}')
    raise SystemExit(f'{task_id} not found in {NEXT}')


def title_of(folder: Path, task_id: str) -> str:
    task = read(folder / 'TASK.md')
    for line in task.splitlines():
        if line.startswith('# '):
            text = line[2:].strip()
            if text.upper().startswith(task_id.upper()):
                text = text[len(task_id):].lstrip(' :-')
            return text or folder.name
    return folder.name


def append_log(timestamp: str, task_id: str, title: str, reason: str, evidence: str) -> None:
    DROPPED_DIR.mkdir(parents=True, exist_ok=True)
    if not LOG.exists():
        LOG.write_text(
            '# Dropped next-queue items (append-only)\n\n'
            'Every removal from next-queue is logged here. Items are moved to '
            'next-queue/dropped/, never deleted.\n\n',
            encoding='utf-8',
        )
    entry = (
        f'## {timestamp} - {task_id} - {title}\n'
        f'- Reason: {reason}\n'
        f'- Evidence: {evidence}\n\n'
    )
    with LOG.open('a', encoding='utf-8') as fh:
        fh.write(entry)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('task_id', help='Task id, e.g. T-1238')
    parser.add_argument('reason', help='Why this item is being dropped')
    parser.add_argument('--evidence', default='', help='Path or pointer to supporting evidence')
    args = parser.parse_args()
    if not args.reason.strip():
        raise SystemExit('reason is required')
    task_id = normalize_id(args.task_id)
    folder = find_folder(task_id)
    title = title_of(folder, task_id)
    DROPPED_DIR.mkdir(parents=True, exist_ok=True)
    dest = DROPPED_DIR / folder.name
    if dest.exists():
        raise SystemExit(f'destination already exists: {dest}')
    shutil.move(str(folder), str(dest))
    evidence = args.evidence.strip() or str(dest)
    timestamp = dt.datetime.now(ET).strftime('%Y-%m-%d %H:%M ET')
    append_log(timestamp, task_id, title, args.reason.strip(), evidence)
    print(f'MOVED {task_id} -> {dest}')
    print(f'LOGGED {LOG}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
