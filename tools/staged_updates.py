#!/usr/bin/env python3
"""Normalize pending task updates. TSV goes to stdout; diagnostics go to stderr.

With no arguments, scan ~/T-*/pending-*.tsv. Paths or glob patterns may be
provided for a narrower scan. Unknown or partially parsed files are reported.
Known T-795..T-809 board ID errors are corrected from their task directory.
Undated rows sort before dated rows in their file; if all rows are undated,
file mtime supplies ordering. Rows break ties.
"""
import csv
import glob
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

COLUMNS = ['task_id', 'sheet', 'tab', 'row_or_key', 'field', 'value', 'recorded_at_et']
ET = ZoneInfo('America/Detroit')
ID = re.compile(r'^T-\d+$', re.I)
FIELD = {'status': 'Status', 'done at': 'Done at (ET)', 'done at et': 'Done at (ET)',
         'result': 'Result', 'result pr link': 'Result', 'started at': 'Started at (ET)'}

def norm(s):
    return re.sub(r'[^a-z0-9]+', ' ', s.lower()).strip()

def field_name(s):
    key = norm(s)
    if key.startswith('status column'): return 'Status'
    if key.startswith('done at et column'): return 'Done at (ET)'
    if key.startswith('result column'): return 'Result'
    return FIELD.get(key, s.strip())

def timestamp(s, fallback):
    s = s.strip()
    if not s: return fallback
    try:
        clean = re.sub(r'\s+(?:ET|EST|EDT)$', '', s)
        dt = datetime.fromisoformat(clean)
        return (dt.replace(tzinfo=ET) if dt.tzinfo is None else dt).timestamp()
    except ValueError:
        return fallback

def parse(path):
    owner_match = re.match(r'(T-\d+)(?:-|$)', path.parent.name, re.I)
    owner = owner_match.group(1).upper() if owner_match else ''
    fallback = path.stat().st_mtime
    with path.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.reader(stream, delimiter='\t', strict=True))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows: return [], ['empty file']
    header = [norm(c) for c in rows[0]]
    has_header = not any(ID.fullmatch(c.strip()) for c in rows[0]) and any(
        x in header for x in ('task id', 'id', 't id', 'board row', 'board id', 'issue', 'field', 'tab', 'task', 'sheet', 'row'))
    data = rows[1:] if has_header else rows
    # Undated updates in a dated file precede its earliest dated update.
    dated = [timestamp(cell, float('inf')) for row in data for cell in row if re.match(r'^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}', cell.strip())]
    dated = [t for t in dated if t != float('inf')]
    if dated: fallback = min(dated) - 1
    out, errors = [], []
    def add(task, sheet, tab, key, field, value, recorded, line):
        task, sheet, tab, key, field, value, recorded = [str(x).strip() for x in (task, sheet, tab, key, field, value, recorded)]
        if not task: task = owner
        task = task.upper()
        if not ID.fullmatch(task) or not field or not value:
            errors.append(f'line {line}: missing task, field, or value'); return
        if owner and task == 'T-759' and owner != task and 795 <= int(owner[2:]) <= 809 and 'board' in path.name:
            task = owner
            if key.upper() == 'T-759': key = owner
        sheet = sheet.lower() if sheet.lower() in ('board', 'jobs') else ('jobs' if tab.lower() == 'jobs' or 'jobs' in path.name else 'board')
        tab = tab or ('Jobs' if sheet == 'jobs' else 'Tasks')
        key = key or task
        f = field_name(field)
        if f == 'Status' and re.search(r'\bthen\s+Done\b', value, re.I): value = 'Done'
        out.append(([task, sheet, tab, key, f, value, recorded], timestamp(recorded, fallback), line))
    for n, row in enumerate(data, 2 if has_header else 1):
        row = [c.strip() for c in row]
        before = len(out)
        if has_header:
            if len(row) != len(header):
                errors.append(f'line {n}: column count mismatch'); continue
            d = dict(zip(header, row))
            get = lambda *keys: next((d[k] for k in keys if d.get(k)), '')
            task = get('task id', 'id', 't id', 'board row', 'board id', 'issue', 'task') or owner
            tab = get('tab') or (get('sheet') if get('sheet').lower() in ('tasks', 'jobs') else '')
            sheet = get('sheet')
            key = get('row or key', 'row')
            rec = get('recorded at et', 'recorded at', 'timestamp et')
            if get('field'):
                add(task, sheet, tab, key, get('field'), get('value'), rec, n)
            elif get('cell', 'range'):
                cell = get('cell', 'range')
                if '!' in cell: tab, cell = cell.split('!', 1)
                col = re.match(r'([A-Z]+)(\d+)$', cell, re.I)
                if not col: errors.append(f'line {n}: invalid cell'); continue
                key = cell
                field = {'F':'Status', 'H':'Started at (ET)', 'I':'Done at (ET)', 'K':'Result'}.get(col.group(1).upper(), col.group(1).upper()) if tab.lower() == 'tasks' else col.group(1).upper()
                value = get('proposed value', 'proposed value or note', 'requested value or addition')
                add(task, sheet, tab, key, field, value, rec, n)
            else:
                for h, value in zip(header, row):
                    if h in ('status', 'done at et', 'done at', 'result', 'status column f', 'done at et column i', 'result column k', 'applied date', 'note to append') and value:
                        add(task, sheet, tab, key, h, value, rec or get('done at et', 'done at', 'done at et column i'), n)
        else:
            task_i = next((i for i, v in enumerate(row) if ID.fullmatch(v)), None)
            if task_i is None: errors.append(f'line {n}: no task ID'); continue
            task = row[task_i]
            rec = row[0] if task_i > 0 and re.match(r'\d{4}-\d\d-\d\d', row[0]) else ''
            rest = row[task_i + 1:]
            if rest and rest[0].lower() == 'tasks': rest = rest[1:]
            if rest and '=' in rest[0]:
                for part in re.split(r';\s*|\t', '\t'.join(rest)):
                    if '=' in part:
                        f, v = part.split('=', 1); add(task, '', '', '', f, v, rec, n)
            elif len(rest) >= 2 and norm(rest[0]) in FIELD:
                add(task, '', '', '', rest[0], rest[1], rest[2] if len(rest) > 2 else rec, n)
            elif len(rest) >= 3:
                for f, v in zip(('Status', 'Done at (ET)', 'Result'), rest[:3]):
                    if v: add(task, '', '', '', f, v, rec or rest[1], n)
        if len(out) == before and not any(e.startswith(f'line {n}:') for e in errors): errors.append(f'line {n}: unrecognized or empty update')
    return out, errors

def main():
    patterns = sys.argv[1:] or [str(Path.home() / 'T-*' / 'pending-*.tsv')]
    paths = sorted({Path(p) for pattern in patterns for p in glob.glob(os.path.expanduser(pattern))})
    latest, problems = {}, []
    for path in paths:
        try:
            rows, errors = parse(path)
            for item, when, line in rows:
                key = (item[0], item[4].casefold())
                order = (when, str(path), line)
                if key not in latest or order > latest[key][0]: latest[key] = (order, item)
            if errors: problems.append((path, '; '.join(errors)))
        except (OSError, UnicodeError, csv.Error) as e:
            problems.append((path, str(e)))
    writer = csv.writer(sys.stdout, delimiter='\t', lineterminator='\n')
    writer.writerow(COLUMNS)
    for key in sorted(latest): writer.writerow(latest[key][1])
    print('Files not fully parsed:', file=sys.stderr)
    for path, reason in problems: print(f'{path}: {reason}', file=sys.stderr)
    print(f'{len(paths)} files scanned; {len(problems)} files not fully parsed', file=sys.stderr)
if __name__ == '__main__': main()
