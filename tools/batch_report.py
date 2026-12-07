#!/usr/bin/env python3
"""Report task outcomes for an inclusive range of T-IDs."""
import argparse
from collections import Counter
from pathlib import Path
import re

HOME = Path.home()
SUPERSEDED = HOME / 'agent-queue' / 'superseded'
ID = re.compile(r'^T-(\d+)$', re.I)
PR = re.compile(r'https?://github\.com/[^\s/<>\])]+/[^\s/<>\])]+/pull/\d+', re.I)


def read(path):
    try:
        return path.read_text(encoding='utf-8', errors='replace')
    except (OSError, ValueError):
        return ''


def find_folders(root, number):
    return sorted(p for p in root.glob(f'T-{number}-*') if p.is_dir())


def report(number):
    active = find_folders(HOME, number)
    archived = find_folders(SUPERSEDED, number)
    paths = active or archived
    if not paths:
        return (f'T-{number}', '-', 'MISSING', '-', '-', 'no', '-')
    folder = paths[0]
    result = read(folder / 'RESULT.md')
    status = re.search(r'^STATUS:\s*(SUCCESS|BLOCKED|FAILED)\s*$', result, re.M | re.I)
    status = status.group(1).upper() if status else ('SUPERSEDED' if not active else 'MISSING')
    lane = read(folder / 'LANE').strip() or '-'
    verified = read(folder / 'VERIFIED.md') or read(folder / 'VERIFIED')
    verdict = re.search(r'^VERDICT:\s*(\S+)', verified, re.M | re.I)
    verdict = verdict.group(1) if verdict else '-'
    if status == 'SUCCESS' and verdict.upper() == 'FAIL':
        status = 'VERIFY_FAILED'  # Nov 20 2026 attempt lifecycle

    try:
        from delivery_outcomes import batch_fields, task_delivery
        delivery = batch_fields(result)
        five = task_delivery(folder)
        delivery['category'] = five['category']
        delivery['functional'] = five['functional']['status'] if five['functional']['status'] != 'verified' else 'verified ' + five['functional']['link']
        delivery['result'] = five['result']['status']
        delivery['live_works'] = delivery['live_works'] + ' (HTTP only)' if delivery['live_works'] != 'no' else 'no'
    except Exception:
        delivery = {"pr_opened": "-", "pr_merged": "-", "deploy_ready": "-", "live_works": "-", "overstated": "-", "category": "-", "functional": "-", "result": "-"}
    sources = (read(folder / name) for name in ('TASK.md', 'RESULT.md', 'VERIFIED.md'))
    urls = sorted(set(PR.findall('\n'.join(sources))))
    # Only flag explicit claims that this was the sole blocker, not mere mentions.
    sole = bool(re.search(r'(?is)(?:only|sole)\s+(?:remaining\s+)?(?:blocker|reason)[^\n.]{0,160}(?:isolation|pending[- ]board[- ]update)|(?:isolation|pending[- ]board[- ]update)[^\n.]{0,160}(?:only|sole)\s+(?:remaining\s+)?(?:blocker|reason)', result))
    return (f'T-{number}', lane, status, verdict, ', '.join(urls) or '-', delivery['category'], delivery['pr_opened'], delivery['pr_merged'], delivery['deploy_ready'], delivery['live_works'], delivery['functional'], delivery['result'], delivery['overstated'], 'yes' if sole else 'no', str(folder))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('start', nargs='?', help='first task ID, e.g. T-759 (default: first task folder created today ET)')
    parser.add_argument('end', nargs='?', help='last task ID, e.g. T-810 (default: last task folder created today ET)')
    args = parser.parse_args()
    if not args.start or not args.end:  # routine-facing default (Nov 21 2026): today's range
        import datetime as _dt
        today = _dt.date.today()
        nums = []
        for p in HOME.glob('T-*'):
            m = re.match(r'^T-(\d+)-', p.name)
            if m and p.is_dir() and _dt.date.fromtimestamp(p.stat().st_birthtime if hasattr(p.stat(), 'st_birthtime') else p.stat().st_mtime) == today:
                nums.append(int(m.group(1)))
        if not nums:
            parser.error('no task folders created today; pass START END task IDs')
        args.start = args.start or f'T-{min(nums)}'
        args.end = args.end or f'T-{max(nums)}'
    a, b = ID.fullmatch(args.start), ID.fullmatch(args.end)
    if not a or not b or int(a.group(1)) > int(b.group(1)):
        parser.error('provide an ascending range of task IDs, e.g. T-759 T-810')
    rows = [report(n) for n in range(int(a.group(1)), int(b.group(1)) + 1)]
    print('task\tlane\tresult\tverified\tpr_urls\tcategory\tpr_opened\tpr_merged\tdeploy_ready\tlive_works_http_only\tfunctional\tresult\toverstated\tonly_isolation_or_board_blocker\tfolder')
    for row in rows:
        print('\t'.join(row))
    counts = Counter(row[2] for row in rows)
    print('TOTALS\t' + '\t'.join(f'{k}={counts[k]}' for k in ('SUCCESS', 'BLOCKED', 'FAILED', 'MISSING', 'SUPERSEDED')))


if __name__ == '__main__':
    main()
