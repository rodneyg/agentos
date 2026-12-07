#!/usr/bin/env python3
"""Summarize the previous Mini batch and flag obsolete next-queue items.

Reads RESULT.md folders, dispatch/outcomes.tsv, launched.tsv, apply.tsv, and
the newest Jobs export. Prints failed, fixed, and succeeded items, then
suggests next-queue drops (does not drop them; use drop_item.py).

Prints the post-cut count of items still staged in next-queue and warns if
it is below 40. Oversize target for a newly built next queue is 65-70.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path.home() / 'agent-queue'
HOME = Path.home()
NEXT = ROOT / 'next-queue'
DROPPED_DIR = NEXT / 'dropped'
OUTCOMES = ROOT / 'dispatch' / 'outcomes.tsv'
LAUNCHED = ROOT / 'dispatch' / 'launched.tsv'
READY = ROOT / 'ready'
SUPERSEDED = ROOT / 'superseded'
PARKED = ROOT / 'parked'
VERIFY = ROOT / 'verify'
STAGING_C = ROOT / 'staging-1120c' / 'tasks.json'
PREV_FILE = NEXT / 'PREVIOUS_BATCH'
EXCLUSIONS = {
    'company-11', 'company-08', 'company-08 health', 'company-01', 'company-02',
    'company-03', 'company-03', 'company-04',
}
ID_RE = re.compile(r'^(T-\d+)(?:-|$)')
STATUS_RE = re.compile(r'^STATUS:\s*(SUCCESS|BLOCKED|FAILED)\s*$', re.M | re.I)
HEADING_RE = re.compile(r'^#\s+(.*)')
ET = ZoneInfo('America/Detroit')
OVERSIZE_TARGET = '65-70'
POST_CUT_MIN = 40


def read(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return ''


def parse_prev_file(path: Path) -> tuple[int, int] | None:
    if not path.is_file():
        return None
    vals = {}
    for line in read(path).splitlines():
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1)
            vals[k.strip().lower()] = v.strip()
    start, end = vals.get('start'), vals.get('end')
    if start and end:
        return id_num(start), id_num(end)
    return None


def id_num(raw: str) -> int:
    m = re.search(r'(\d+)', raw)
    if not m:
        raise SystemExit(f'bad task id: {raw!r}')
    return int(m.group(1))


def tid(n: int) -> str:
    return f'T-{n}'


def find_folders(number: int) -> list[Path]:
    name = tid(number)
    found = []
    for root in (HOME, READY, SUPERSEDED, PARKED, NEXT, NEXT / 'dropped'):
        if not root.is_dir():
            continue
        try:
            for p in root.glob(f'{name}-*'):
                if p.is_dir():
                    found.append(p)
        except OSError:
            continue
    return found


def title_of(folder: Path | None, number: int, fallback: str = '') -> str:
    if folder:
        for line in read(folder / 'TASK.md').splitlines():
            m = HEADING_RE.match(line)
            if m:
                text = m.group(1).strip()
                prefix = tid(number)
                if text.upper().startswith(prefix):
                    text = text[len(prefix):].lstrip(' :-')
                return text or fallback or folder.name
        return fallback or folder.name
    return fallback or tid(number)


def last_outcomes() -> dict[str, list[list[str]]]:
    rows = defaultdict(list)
    if not OUTCOMES.is_file():
        return rows
    for line in read(OUTCOMES).splitlines():
        parts = line.split('\t')
        if len(parts) >= 4 and parts[0].startswith('T-'):
            rows[parts[0].split('-')[0] + '-' + parts[0].split('-')[1] if False else parts[0]].append(parts)
    # keys may be T-1110 only
    cleaned = defaultdict(list)
    for k, v in rows.items():
        m = re.match(r'(T-\d+)', k)
        if m:
            cleaned[m.group(1)].extend(v)
    return cleaned


def launched_paths() -> dict[str, str]:
    out = {}
    if not LAUNCHED.is_file():
        return out
    for line in read(LAUNCHED).splitlines():
        parts = line.split('\t')
        if len(parts) >= 2 and parts[0].startswith('T-'):
            out[parts[0]] = parts[1]
    return out


def newest_jobs_csv() -> Path | None:
    paths = sorted(VERIFY.glob('jobs-all*.csv'), key=lambda p: p.stat().st_mtime, reverse=True)
    return paths[0] if paths else None


def applied_roles() -> list[tuple[str, str, str]]:
    """Return (company, role, source) already applied."""
    found = []
    # apply.tsv in home task folders and ready
    for root in (HOME, READY):
        if not root.is_dir():
            continue
        for path in root.glob('T-*/apply.tsv'):
            try:
                with path.open(encoding='utf-8-sig', newline='') as fh:
                    for row in csv.DictReader(fh, delimiter='\t'):
                        status = (row.get('status') or row.get('submitted') or '').strip().lower()
                        if status in ('applied', 'yes', 'true', '1'):
                            company = (row.get('company') or '').strip()
                            role = (row.get('role') or '').strip()
                            if company:
                                found.append((company, role, str(path)))
            except (OSError, csv.Error):
                continue
    jobs = newest_jobs_csv()
    if jobs:
        try:
            with jobs.open(encoding='utf-8-sig', newline='') as fh:
                reader = csv.DictReader(fh)
                # delimiter may be comma
                for row in reader:
                    keys = {k.lower().strip(): k for k in row}
                    status = (row.get(keys.get('status', ''), '') or '').strip().lower()
                    if 'applied' in status:
                        company = (row.get(keys.get('company', ''), '') or '').strip()
                        role = (row.get(keys.get('role', '') or keys.get('title', ''), '') or '').strip()
                        if company:
                            found.append((company, role, str(jobs)))
        except (OSError, csv.Error):
            pass
    return found


def norm(text: str) -> str:
    text = text.lower()
    text = re.sub(r'[^a-z0-9]+', ' ', text)
    return re.sub(r'\s+', ' ', text).strip()


def tokens(text: str) -> set[str]:
    stop = {
        'a', 'an', 'the', 'and', 'or', 'for', 'of', 'to', 'in', 'on', 'with',
        'up', 'from', 'by', 'at', 'us', 'remote', 'roles', 'role', 'submit',
        'source', 'apply', 'task', 'and', 'the',
    }
    return {t for t in norm(text).split() if len(t) > 2 and t not in stop}


BOILERPLATE = re.compile(
    r'\b(apply|source|experiment|system|'
    r'us[- ]remote|roles?|submit|up to 10|and|for|the|with|'
    r'posted|postings|career pages?|public|boards?|ats)\b'
)

SOURCES = {
    'workable', 'greenhouse', 'jazzhr', 'breezy', 'rippling', 'teamtailor',
    'personio', 'builtin', 'otta', 'jobvite', 'icims', 'dover', 'gem',
    'comeet', 'ashby', 'lever', 'wellfound', 'workday', 'polymer',
    'smartrecruiters', 'recruitee', 'remoteok', 'remotive', 'himalayas',
    'hn', 'hacker', 'ycombinator', 'yc', 'discord', 'discourse', 'firefox',
    'hatch', 'metamcp', 'gmail', 'workable',
}


def core_title(text: str) -> str:
    n = norm(text)
    n = BOILERPLATE.sub(' ', n)
    return re.sub(r'\s+', ' ', n).strip()


def sources_in(text: str) -> set[str]:
    n = norm(text)
    found = {s for s in SOURCES if re.search(r'\b' + re.escape(s) + r'\b', n)}
    return found


def similar(a: str, b: str) -> bool:
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    # Experiment vs product-build, or system vs apply, are not the same work
    kinds = []
    for t in (na, nb):
        if t.startswith('experiment'):
            kinds.append('exp')
        elif t.startswith('system'):
            kinds.append('sys')
        elif t.startswith('apply'):
            kinds.append('apply')
        else:
            kinds.append('other')
    if kinds[0] != kinds[1]:
        return False
    sa, sb = sources_in(a), sources_in(b)
    if sa and sb and sa.isdisjoint(sb):
        return False
    ca, cb = core_title(a), core_title(b)
    if ca and cb and (ca == cb):
        return True
    # Containment only on the distinctive core, and only if the shorter core
    # has enough unique content (avoids "wellfound" matching a follow-up sweep).
    if ca and cb:
        short, long = (ca, cb) if len(ca) <= len(cb) else (cb, ca)
        if short in long and len(short.split()) >= 4:
            return True
    ta, tb = tokens(ca or a), tokens(cb or b)
    if not ta or not tb:
        return False
    overlap = len(ta & tb)
    return overlap >= 5 and overlap / min(len(ta), len(tb)) >= 0.85


def load_batch_titles(start: int, end: int) -> dict[str, str]:
    titles = {}
    import json
    if STAGING_C.is_file():
        try:
            data = json.loads(read(STAGING_C))
            if isinstance(data, list):
                for item in data:
                    if not isinstance(item, dict):
                        continue
                    ident = item.get('id') or item.get('task_id') or ''
                    title = item.get('title') or item.get('name') or ''
                    if ident and title:
                        titles[ident] = title
        except (OSError, ValueError):
            pass
    for n in range(start, end + 1):
        ident = tid(n)
        if ident not in titles:
            folders = find_folders(n)
            titles[ident] = title_of(folders[0] if folders else None, n)
    return titles


def classify(number: int, outcomes: dict[str, list[list[str]]], launched: dict[str, str]) -> dict:
    ident = tid(number)
    folders = find_folders(number)
    folder = folders[0] if folders else None
    if folder is None and ident in launched:
        p = Path(launched[ident])
        if p.is_dir():
            folder = p
            folders = [p]
    result_text = read(folder / 'RESULT.md') if folder else ''
    m = STATUS_RE.search(result_text)
    result_status = m.group(1).upper() if m else ''
    if result_status == 'SUCCESS' and folder is not None:
        vtxt = read(folder / 'VERIFIED.md')
        if vtxt.startswith('VERDICT: FAIL'):
            result_status = 'VERIFY_FAILED'  # Nov 20 2026 attempt lifecycle: not done
    rows = outcomes.get(ident, [])
    outcome_statuses = [r[3].upper() for r in rows if len(r) >= 4]
    last_outcome = outcome_statuses[-1] if outcome_statuses else ''
    status = result_status or last_outcome or ''
    if not status:
        if folder and (READY in folder.parents or folder.parent == READY):
            status = 'READY'
        elif ident in launched or folder:
            status = 'IN_PROGRESS'
        else:
            status = 'MISSING'
    fixed = False
    if len(outcome_statuses) >= 2:
        earlier = set(outcome_statuses[:-1])
        if outcome_statuses[-1] == 'SUCCESS' and earlier & {'FAILED', 'BLOCKED'}:
            fixed = True
    if result_status == 'SUCCESS' and any(s in {'FAILED', 'BLOCKED'} for s in outcome_statuses[:-1] if True):
        if any(s in {'FAILED', 'BLOCKED'} for s in outcome_statuses):
            # success now after a prior non-success
            if any(s != 'SUCCESS' for s in outcome_statuses[:-1]):
                fixed = True
    title = title_of(folder, number)
    return {
        'id': ident,
        'title': title,
        'status': status,
        'fixed': fixed,
        'folder': str(folder) if folder else '',
        'result': result_text,
    }


def next_queue_items() -> list[Path]:
    if not NEXT.is_dir():
        return []
    return sorted(
        p for p in NEXT.iterdir()
        if p.is_dir() and p.name != 'dropped' and ID_RE.match(p.name)
    )


def dropped_items() -> list[Path]:
    if not DROPPED_DIR.is_dir():
        return []
    return sorted(p for p in DROPPED_DIR.iterdir() if p.is_dir() and ID_RE.match(p.name))


def excluded_in(text: str) -> str | None:
    n = norm(text)
    for name in EXCLUSIONS:
        if re.search(r'\b' + re.escape(name) + r'\b', n):
            return name
    return None


def suggest_drops(items: list[Path], batch: list[dict], applied: list[tuple[str, str, str]]) -> list[dict]:
    suggestions = []
    by_status = defaultdict(list)
    for row in batch:
        by_status[row['status']].append(row)
    active = [r for r in batch if r['status'] in {'SUCCESS', 'BLOCKED', 'FAILED', 'IN_PROGRESS', 'READY'}]
    applied_companies = {norm(c) for c, _, _ in applied if c}

    seen_titles = []
    for folder in items:
        m = ID_RE.match(folder.name)
        ident = m.group(1)
        title = title_of(folder, int(ident.split('-')[1]))
        body = read(folder / 'TASK.md')
        blob = title + '\n' + body
        reasons = []
        evidence = []

        ex = excluded_in(title) or excluded_in(body.split('## Rules')[0] if '## Rules' in body else body[:1500])
        # "exclude Company-11" in instructions is not applying to them. Only flag if the task is an apply TO that company as the target.
        if ex and re.search(r'(?i)apply\s+to\s+' + re.escape(ex), title + ' ' + body[:500]):
            reasons.append(f'targets excluded company ({ex})')
            evidence.append('playbooks/apply-exclusions.txt')

        for row in active:
            if similar(title, row['title']):
                label = 'done' if row['status'] == 'SUCCESS' else (
                    'in progress or just sent' if row['status'] in {'IN_PROGRESS', 'READY'} else row['status'].lower()
                )
                reasons.append(f'duplicate of {row["id"]} ({label}): {row["title"]}')
                evidence.append(row['folder'] or row['id'])
                break

        # already-applied company as the sole target (title contains company and Apply)
        if title.lower().startswith('apply') or 'apply:' in title.lower():
            for company, role, src in applied:
                cn = norm(company)
                if cn and len(cn) >= 4 and re.search(r'\b' + re.escape(cn) + r'\b', norm(title)):
                    reasons.append(f'company already applied ({company}' + (f' / {role}' if role else '') + ')')
                    evidence.append(src)
                    break

        for prev_title in seen_titles:
            if similar(title, prev_title[1]):
                reasons.append(f'duplicate of another next-queue item {prev_title[0]}: {prev_title[1]}')
                evidence.append(str(prev_title[2]))
                break
        seen_titles.append((ident, title, folder))

        if reasons:
            suggestions.append({
                'id': ident,
                'title': title,
                'folder': str(folder),
                'reasons': reasons,
                'evidence': evidence,
            })
    return suggestions


def print_section(name: str, rows: list[dict]) -> None:
    print(f'== {name} ({len(rows)}) ==')
    if not rows:
        print('(none)')
        print()
        return
    for row in rows:
        loc = row['folder'] or '-'
        print(f"{row['id']}\t{row['status']}\t{row['title']}\t{loc}")
    print()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', help='first previous-batch id, e.g. T-1101')
    parser.add_argument('--end', help='last previous-batch id, e.g. T-1155')
    args = parser.parse_args()

    rng = None
    if args.start or args.end:
        if not (args.start and args.end):
            parser.error('provide both --start and --end')
        rng = (id_num(args.start), id_num(args.end))
    else:
        rng = parse_prev_file(PREV_FILE)
    if not rng:
        raise SystemExit('no previous batch range (pass --start/--end or write next-queue/PREVIOUS_BATCH)')
    start, end = rng
    if start > end:
        raise SystemExit('start must be <= end')

    outcomes = last_outcomes()
    launched = launched_paths()
    titles = load_batch_titles(start, end)
    batch = []
    for n in range(start, end + 1):
        row = classify(n, outcomes, launched)
        if not row['title'] or row['title'] == tid(n):
            row['title'] = titles.get(tid(n), row['title'])
        # Skip id gaps that were never part of the batch (no folder, no title in staging, missing)
        if row['status'] == 'MISSING' and (not titles.get(tid(n)) or titles.get(tid(n)) == tid(n)):
            # still include if staging had it
            if tid(n) not in titles:
                continue
        batch.append(row)

    succeeded = [r for r in batch if r['status'] == 'SUCCESS']
    failed = [r for r in batch if r['status'] in {'FAILED', 'BLOCKED'}]
    fixed = [r for r in batch if r['fixed']]
    in_progress = [r for r in batch if r['status'] in {'IN_PROGRESS', 'READY'}]
    missing = [r for r in batch if r['status'] == 'MISSING']

    now = dt.datetime.now(ET).strftime('%Y-%m-%d %H:%M ET')
    print(f'review_batch {now}')
    print(f'previous batch: {tid(start)}..{tid(end)} ({len(batch)} tasks in range that exist)')
    print(f'oversize target for next-queue: {OVERSIZE_TARGET} tasks')
    print()
    print_section('SUCCEEDED', succeeded)
    print_section('FAILED OR BLOCKED', failed)
    print_section('FIXED (prior failure, later success)', fixed)
    print_section('IN PROGRESS OR STAGED', in_progress)
    if missing:
        print_section('NO RESULT YET / MISSING', missing)

    counts = Counter(r['status'] for r in batch)
    print('TOTALS\t' + '\t'.join(f'{k}={counts[k]}' for k in sorted(counts)))
    print(f'FIXED={len(fixed)}')
    print()

    items = next_queue_items()
    dropped = dropped_items()
    applied = applied_roles()
    suggestions = suggest_drops(items, batch, applied)

    print(f'== SUGGESTED DROPS ({len(suggestions)}) ==')
    print('These look obsolete given the previous batch. Reviewer drops with:')
    print('  python3 ~/agent-queue/drop_item.py <task_id> "<reason>" [--evidence PATH]')
    if not suggestions:
        print('(none)')
        print()
    else:
        for sug in suggestions:
            reason = '; '.join(sug['reasons'])
            ev = ', '.join(sug['evidence']) or '-'
            print(f"{sug['id']}\t{sug['title']}\n  reason: {reason}\n  evidence: {ev}")
        print()

    staged = len(items)
    already_dropped = len(dropped)
    post_cut = staged  # already excludes dropped/
    print('== NEXT-QUEUE COUNTS ==')
    print(f'staged (in next-queue, not dropped): {staged}')
    print(f'already dropped (in next-queue/dropped): {already_dropped}')
    print(f'post-cut count: {post_cut}')
    print(f'oversize target: {OVERSIZE_TARGET}')
    print(f'post-cut minimum: {POST_CUT_MIN}')
    if post_cut < POST_CUT_MIN:
        print(
            f'WARNING: post-cut count is {post_cut}, below the minimum of {POST_CUT_MIN}. '
            'Seed more real tasks into next-queue before the official check promotes it.'
        )
    else:
        print(f'post-cut count is {post_cut}, at or above the minimum of {POST_CUT_MIN}.')
    if suggestions and (post_cut - len(suggestions)) < POST_CUT_MIN:
        remaining = post_cut - len(suggestions)
        print(
            f'WARNING: if all {len(suggestions)} suggested drops are taken, '
            f'{remaining} would remain, below the minimum of {POST_CUT_MIN}.'
        )
    return 0


if __name__ == '__main__':
    sys.exit(main())
