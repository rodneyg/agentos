#!/usr/bin/env python3
"""Summarize model/effort routing against dispatch outcomes for one launch date."""
import argparse
import csv
import datetime as dt
import os
import re
import statistics
from collections import defaultdict
from pathlib import Path

QUEUE = Path.home() / 'agent-queue'


def read_tsv(path):
    with path.open(newline='', encoding='utf-8') as f:
        return list(csv.reader(f, delimiter='\t'))


def read_value(folder, name):
    try:
        return (folder / name).read_text(encoding='utf-8').strip()
    except OSError:
        return ''


def result_status(folder):
    first = read_value(folder, 'RESULT.md').splitlines()
    if first:
        m = re.fullmatch(r'STATUS: (SUCCESS|BLOCKED|FAILED)', first[0].strip())
        if m:
            return m.group(1)
    return ''


def duration_minutes(row):
    if len(row) < 3:
        return None
    try:
        start = dt.datetime.fromisoformat(row[1])
        end = dt.datetime.fromisoformat(row[2])
        return max(0.0, (end - start).total_seconds() / 60)
    except (ValueError, TypeError):
        return None


def task_type(folder):
    name = re.sub(r'^T-\d+-', '', folder.name.lower())
    name = re.sub(r'-r\d+$', '', name)
    if any(x in name for x in ('apply', 'application', 'sourcing', 'recruiter', 'greenhouse', 'lever', 'ashby', 'workday', 'workable', 'jobs-', 'job-')):
        return 'jobs and applications'
    if 'vouch' in name:
        return 'Vouch'
    if 'safedose' in name or 'safe-dose' in name:
        return 'SafeDose'
    if any(x in name for x in ('playwright', 'browser', 'flow-', 'preflight')):
        return 'browser flows'
    if any(x in name for x in ('queue', 'dispatch', 'routing', 'monitor', 'report', 'reconcile')):
        return 'queue and operations'
    if any(x in name for x in ('deploy', 'production', 'vercel', 'merge')):
        return 'deployment and release'
    return 'other'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default='2026-11-19', help='Local launch date (YYYY-MM-DD)')
    ap.add_argument('--launched', type=Path, default=QUEUE / 'dispatch/launched.tsv')
    ap.add_argument('--outcomes', type=Path, default=QUEUE / 'dispatch/outcomes.tsv')
    ap.add_argument('--output', type=Path, default=Path('routing.tsv'))
    args = ap.parse_args()

    launches = [r for r in read_tsv(args.launched) if len(r) >= 3 and r[2][:10] == args.date]
    outcomes = {r[0]: r for r in read_tsv(args.outcomes) if len(r) >= 3 and r[1][:10] == args.date}
    records = []
    for row in launches:
        task_id, raw_path, launched_at = row[:3]
        folder = Path(raw_path)
        model = read_value(folder, 'MODEL') or 'UNKNOWN'
        effort = read_value(folder, 'EFFORT') or 'UNKNOWN'
        lane = read_value(folder, 'LANE') or 'UNKNOWN'
        estimate = read_value(folder, 'ESTIMATE_MIN') or 'UNKNOWN'
        result = result_status(folder)
        outcome = outcomes.get(task_id)
        minutes = duration_minutes(outcome) if outcome else None
        retry = (folder / 'CONTINUED').exists() or bool(re.search(r'-r2$', folder.name, re.I))
        records.append(dict(id=task_id, folder=folder, model=model, effort=effort, lane=lane,
                            estimate=estimate, status=result, minutes=minutes, retry=retry,
                            type=task_type(folder)))

    groups = defaultdict(list)
    for r in records:
        groups[(r['model'], r['effort'])].append(r)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('w', newline='', encoding='utf-8') as f:
        w = csv.writer(f, delimiter='\t', lineterminator='\n')
        w.writerow(['model', 'effort', 'tasks', 'success', 'blocked', 'failed', 'retries', 'median_min'])
        for (model, effort), rs in sorted(groups.items()):
            times = [r['minutes'] for r in rs if r['minutes'] is not None]
            w.writerow([model, effort, len(rs), sum(r['status']=='SUCCESS' for r in rs),
                        sum(r['status']=='BLOCKED' for r in rs), sum(r['status']=='FAILED' for r in rs),
                        sum(r['retry'] for r in rs), f'{statistics.median(times):.2f}' if times else ''])

    print(f'Launches: {len(records)}; outcomes joined: {sum(r["id"] in outcomes for r in records)}; missing RESULT status: {sum(not r["status"] for r in records)}')
    print(f'Wrote {args.output}')
    # Compare cheaper models only within task-type buckets where each side has records.
    cheap = {'gpt-6-luna', 'gpt-6.1-terra'}
    shared = set()
    bytype = defaultdict(list)
    for r in records:
        bytype[r['type']].append(r)
    for t, rs in bytype.items():
        models = {r['model'] for r in rs}
        if 'gpt-6.2-sol' in models and models & cheap:
            shared.add(t)
    matched = [r for r in records if r['type'] in shared and (r['model'] in cheap or r['model']=='gpt-6.2-sol')]
    for label, pred in [('cheaper', lambda r:r['model'] in cheap), ('gpt-6.2-sol', lambda r:r['model']=='gpt-6.2-sol')]:
        rs=[r for r in matched if pred(r)]
        eligible=[r for r in rs if r['status'] in {'SUCCESS','BLOCKED','FAILED'}]
        fails=sum(r['status']=='FAILED' for r in eligible)
        retries=sum(r['retry'] for r in rs)
        print(f'{label}: matched tasks={len(rs)}, known statuses={len(eligible)}, failed={fails}/{len(eligible)} ({fails/len(eligible):.1%})' if eligible else f'{label}: matched tasks={len(rs)}, no known statuses')
        print(f'{label} retries={retries}/{len(rs)} ({retries/len(rs):.1%})' if rs else f'{label} retries unavailable')
    print('Shared task types: ' + (', '.join(sorted(shared)) if shared else 'none'))

if __name__ == '__main__':
    main()
