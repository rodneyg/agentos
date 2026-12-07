#!/usr/bin/env python3
"""Summarize watchdog capacity samples by local ET hour."""
import argparse
import csv
from datetime import datetime, timedelta
from pathlib import Path
import re

ROOT = Path.home() / 'agent-queue'

def timestamp(s):
    return datetime.strptime(s.strip().removesuffix(' ET'), '%Y-%m-%d %H:%M:%S')

def number(value):
    try:
        return float(str(value).rstrip('%'))
    except (ValueError, TypeError):
        return None

def read_samples(load_file, events_file):
    samples = {}
    with load_file.open(newline='') as f:
        for row in csv.DictReader(f):
            try:
                t = timestamp(row['time'])
                samples[t] = {k: number(row.get(v)) for k, v in {
                    'load': 'cpu_load', 'cores': 'cores', 'mem': 'mem_free_pct',
                    'swap': 'swap_mb', 'live': 'live_jobs', 'cap': 'effective_cap'}.items()}
            except (KeyError, ValueError):
                continue
    with events_file.open() as f:
        for line in f:
            parts = line.rstrip('\n').split('\t')
            if len(parts) < 4 or parts[2] != 'dispatch-capacity':
                continue
            try:
                t = timestamp(parts[0])
            except ValueError:
                continue
            fields = dict(re.findall(r'(\w+)=([^\s]+)', parts[3]))
            sample = samples.setdefault(t, {})
            for key, field in [('load', 'load'), ('cores', 'cores'), ('mem', 'mem_free'),
                               ('swap', 'swap_mb'), ('live', 'live'), ('cap', 'cap')]:
                value = number(fields.get(field))
                if value is not None:
                    sample[key] = value
            if fields.get('state') in ('strained', 'normal', 'healthy'):
                sample['strained'] = fields['state'] == 'strained'
    return sorted(samples.items())

def is_strained(s):
    if 'strained' in s:
        return s['strained']
    return ((s.get('mem') is not None and s['mem'] < 15) or
            (s.get('load') is not None and s.get('cores') is not None and s['load'] > 1.5 * s['cores']))

def report(samples, selected_date):
    hours = {}
    for i, (t, sample) in enumerate(samples):
        if selected_date and t.date().isoformat() != selected_date:
            continue
        h = t.replace(minute=0, second=0, microsecond=0)
        bucket = hours.setdefault(h, {'samples': [], 'seconds': 0.0})
        bucket['samples'].append((t, sample))
        if not is_strained(sample) or i + 1 == len(samples):
            continue
        end = samples[i + 1][0]
        # Do not infer state across missing samples or beyond the last sample.
        if end <= t or end - t > timedelta(minutes=5):
            continue
        cursor = t
        while cursor < end:
            hour = cursor.replace(minute=0, second=0, microsecond=0)
            stop = min(end, hour + timedelta(hours=1))
            if not selected_date or hour.date().isoformat() == selected_date:
                hours.setdefault(hour, {'samples': [], 'seconds': 0.0})['seconds'] += (stop - cursor).total_seconds()
            cursor = stop
    def values(rows, key):
        return [(s[key], t) for t, s in rows if s.get(key) is not None]
    def fmt(v):
        return 'n/a' if v is None else f'{v:g}'
    print('hour ET\tmax load (time ET)\tmin free %\tmax swap MB\tcap range\tmax live jobs\tstrained minutes\tstrained sample times ET')
    for h, bucket in sorted(hours.items()):
        rows = bucket['samples']
        loads = values(rows, 'load'); mem = values(rows, 'mem'); swap = values(rows, 'swap')
        caps = values(rows, 'cap'); live = values(rows, 'live')
        peak = max(loads, default=None)
        load_text = f'{peak[0]:g} ({peak[1]:%H:%M:%S})' if peak else 'n/a'
        cap_text = f'{min(v for v, _ in caps):g}-{max(v for v, _ in caps):g}' if caps else 'n/a'
        print(f'{h:%Y-%m-%d %H}:00\t{load_text}\t{fmt(min((v for v, _ in mem), default=None))}\t{fmt(max((v for v, _ in swap), default=None))}\t{cap_text}\t{fmt(max((v for v, _ in live), default=None))}\t{bucket["seconds"]/60:.2f}\t{",".join(t.strftime("%H:%M:%S") for t, s in rows if is_strained(s)) or "none"}')

def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog='Strained minutes sum intervals to the next sample, at most five minutes apart. Final samples and longer gaps are excluded. Event state takes precedence; otherwise load > 1.5 times cores or free memory < 15% indicates strain.')
    parser.add_argument('--date', help='ET date, YYYY-MM-DD')
    parser.add_argument('--load', type=Path, default=ROOT / 'load.csv')
    parser.add_argument('--events', type=Path, default=ROOT / 'events.log')
    args = parser.parse_args()
    if args.date:
        try:
            datetime.strptime(args.date, '%Y-%m-%d')
        except ValueError:
            parser.error('--date must be YYYY-MM-DD')
    report(read_samples(args.load, args.events), args.date)

if __name__ == '__main__':
    main()
