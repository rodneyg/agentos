#!/usr/bin/env python3
"""Mark staged rows applied through the supplied cutoff, in ET.

Call only after successfully applying every staged row at or before the cutoff.
Capture the cutoff before reading/applying the files, so later rows stay pending.
"""
import argparse
import datetime as dt
import os
from pathlib import Path
import tempfile
from zoneinfo import ZoneInfo

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--through', required=True, help='ISO timestamp captured before reading rows, including UTC offset')
parser.add_argument('task_dirs', nargs='+', type=Path)
args = parser.parse_args()
try:
    cutoff = dt.datetime.fromisoformat(args.through)
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValueError('timezone offset required')
except ValueError as exc:
    parser.error(str(exc))
for directory in args.task_dirs:
    if not directory.is_dir():
        parser.error(f'not a directory: {directory}')
for directory in args.task_dirs:
    marker = directory / 'APPLIED_AT'
    if marker.exists():
        previous = dt.datetime.fromisoformat(marker.read_text().strip())
        if previous.tzinfo is None or previous.utcoffset() is None or cutoff < previous:
            raise ValueError(f'cannot move marker backward or replace invalid marker: {marker}')
    fd, name = tempfile.mkstemp(prefix='.applied-', dir=directory, text=True)
    try:
        with os.fdopen(fd, 'w') as fh:
            fh.write(cutoff.astimezone(ZoneInfo('America/Detroit')).isoformat() + '\n')
        os.replace(name, marker)
    finally:
        if os.path.exists(name):
            os.unlink(name)
