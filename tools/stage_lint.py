#!/usr/bin/env python3
"""Check a staged task before dispatch; never modify the task or queue."""
import argparse
import csv
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
import json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from pr_body_check import task_needs_pr_format, task_mentions_format

LANES = {'headless', 'screen', 'cloud', 'browser-parallel', 'gemini', 'claude'}
ID = re.compile(r'^T-\d+(?=-|$)')
ROWS = re.compile(r'(?im)^\s*(?:[-*]\s*)?(?:\*\*)?Board row(?:\*\*)?\s*:\s*(T-\d+)\b')

# t1105u: apply tickets must not carry the generic "write drafts and stop" send
# instruction, which blocked authorized official ATS submits (T-10186..T-10190).
DRAFT_AND_STOP = re.compile(r"Write drafts to evidence/draft\.md and stop", re.I)
APPLY_TASK = re.compile(
    r"(?i)submit applications|standing apply answers|official ATS job-application|"
    r"authorized official ATS"
)
APPLY_NAME = re.compile(
    r"(^|-)(apply-auto|apply-src|apply-t\d|screen-apply|apply-fresh|apply-night|apply-wave)(-|$)"
)


def apply_draft_stop_conflict(task, folder_name=""):
    """Return a lint issue if an apply ticket would block official ATS submits."""
    if not (APPLY_TASK.search(task or "") or APPLY_NAME.search(folder_name or "")):
        return None
    if DRAFT_AND_STOP.search(task or ""):
        return (
            "apply TASK.md must not say write drafts and stop; official ATS application "
            "submits are allowed, while emails and LinkedIn messages stay draft-only"
        )
    return None


def read(path):
    try:
        return path.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return ''

def alive(pid):
    try:
        number = int(pid.strip())
        if number <= 0:
            return False
        os.kill(number, 0)
        return True
    except PermissionError:
        return True
    except (ValueError, OSError):
        return False

# Nov 20 2026 (T-1194..T-1198): cloud VERIFY.sh checked pr.tsv, which cloud_run.py never wrote,
# so verify failed in 0.02 s with no output. Check shebang, syntax and lane output contract.
CLOUD_OUTPUTS = {'RESULT.md', 'RESULT.cloud.md', 'pr.tsv', 'fix.tsv', 'PR_URL', 'PR.log', 'CHECKS.log',
                 'DIFF.patch', 'APPLY.log', 'CLONE.log', 'CHECKPOINT.md', 'CLOUD_STATUS.txt',
                 'CLOUD_TASK_ID', 'CLOUD_TASK_URL', 'TASK.md', 'VERIFIED.md'}
REFS = re.compile(r"""(?:test -[fsd] |\[ -[fsd] |open\(['"])([A-Za-z0-9_./-]+)""")

SCREEN_REQUIRED_RE = re.compile(
    r"(?im)^\s*(?:requires|needs)\s*:\s*(?:screen|gui|screen control)\b"
    r"|\bmust go through[^\n]{0,60}screen\.sh"
    r"|\bscreen[- ]control (?:test|proof)\b"
    r"|\breal (?:gui|screen) test\b"
)


def requires_screen(folder, task_text):
    """True when the task declares or plainly describes work that needs the real screen."""
    if (Path(folder) / 'REQUIRES_SCREEN').exists():
        return True
    return bool(SCREEN_REQUIRED_RE.search(task_text or ''))


# t1578u (Nov 27 2026): a ticket that needs a real browser (signed-in agent profile,
# browser-parallel, withProfileTab) must not land on a headless lane. Marker file or an
# explicit Requires/Needs: browser line. Do not treat a stale Chrome-use prohibition as a Requires/Needs: browser line (current rule: agent browser first, regular Chrome fallback)
# boilerplate as a browser requirement. Screen-requiring tasks stay on the t1576u rule.
BROWSER_REQUIRED_RE = re.compile(
    r"(?im)^\s*(?:requires|needs)\s*:\s*browser\b"
    r"|\bmust (?:use|go through|run (?:in|on))[^\n]{0,80}(browser-parallel|withProfileTab)"
)


def requires_browser(folder, task_text):
    """True when the task declares work that needs a browser, not a headless lane."""
    if (Path(folder) / 'REQUIRES_BROWSER').exists():
        return True
    return bool(BROWSER_REQUIRED_RE.search(task_text or ''))


def verify_contract(folder, verify, lane):
    issues = []
    text = read(verify)
    if not text.startswith('#!'):
        issues.append('VERIFY.sh has no shebang line')
    try:
        import subprocess
        check = subprocess.run(['/bin/bash', '-n', str(verify)], capture_output=True, text=True, timeout=10)
        if check.returncode:
            issues.append('VERIFY.sh bash syntax error: ' + (check.stderr.strip().splitlines() or [''])[0][:120])
    except Exception:
        pass
    if lane == 'cloud':
        for ref in sorted(set(REFS.findall(text))):
            name = ref.removeprefix('./')
            if '/' in name or name.startswith('$'):
                if name.startswith('evidence/'):
                    issues.append(f'cloud VERIFY.sh needs {name}, but the cloud lane never writes evidence/')
                continue
            if name not in CLOUD_OUTPUTS and not (folder / name).exists():
                issues.append(f'cloud VERIFY.sh needs {name}, which cloud_run.py does not write')
    return issues

def coordinator_lease_issue(folder, root):
    """Reject tickets whose explicit holder/epoch no longer owns WORKSTREAM."""
    holder_epoch = read(Path(folder) / 'COORDINATOR').strip()
    ws = read(Path(folder) / 'WORKSTREAM').strip()
    if not holder_epoch and not ws:
        return None
    if not holder_epoch or not ws or '@' not in holder_epoch:
        return 'COORDINATOR and WORKSTREAM must both be present and COORDINATOR must be holder@epoch'
    holder, epoch = holder_epoch.rsplit('@', 1)
    try:
        epoch = int(epoch)
        rec = json.loads((Path(root) / 'state' / 'coordinator-lease' / f'{ws}.json').read_text())
        expires = datetime.fromisoformat(rec['expires_at'])
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires <= datetime.now(expires.tzinfo) or rec.get('holder') != holder or int(rec.get('epoch', -1)) != epoch:
            return 'stale or expired coordinator lease'
    except Exception:
        return 'coordinator lease missing or invalid'
    return None

def lint(folder, root):
    issues = []
    lease_issue = coordinator_lease_issue(folder, root)
    if lease_issue:
        issues.append(lease_issue)
    match = ID.match(folder.name)
    task_id = match.group() if match else None
    if not task_id:
        issues.append('folder has no T-ID')
    task = read(folder / 'TASK.md')
    if not task:
        issues.append('TASK.md missing or empty')
    rows = ROWS.findall(task)
    board_id = read(folder / 'BOARD_ID').strip()
    expected_row = board_id or task_id
    if board_id:
        if not re.fullmatch(r'T-\d+', board_id):
            issues.append('BOARD_ID invalid')
        else:
            try:
                allocated = False
                for raw in (Path(root) / 'dispatch' / 'board-id-ledger.jsonl').read_text(errors='replace').splitlines():
                    rec = json.loads(raw)
                    if board_id in (rec.get('ids') or []): allocated = True; break
                if not allocated: issues.append('BOARD_ID was not allocated by board_id.py')
            except Exception:
                issues.append('BOARD_ID allocation ledger missing or invalid')
    if not rows:
        issues.append('TASK.md Board row missing')
    elif not expected_row or any(row != expected_row for row in rows):
        issues.append('TASK.md Board row does not match folder or BOARD_ID')
    lines = read(folder / 'APPROVED').splitlines()
    fields = {}
    names = ('Approved by', 'Approved at', 'Board row')
    if len(lines) != 3:
        issues.append('APPROVED must have exactly three lines')
    for name in names:
        matches = [line[len(name)+1:].strip() for line in lines if line.startswith(name + ':')]
        if len(matches) != 1 or not matches[0]:
            issues.append('APPROVED ' + name + ' missing or duplicated')
        else:
            fields[name] = matches[0]
    if fields.get('Board row') and fields['Board row'] != expected_row:
        issues.append('APPROVED Board row does not match folder or BOARD_ID')
    if 'Approved at' in fields:
        ts_clean = re.sub(r'\s+E[DS]?T$', '', fields['Approved at'])
        try:
            datetime.strptime(ts_clean, '%Y-%m-%d %H:%M')
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}', ts_clean):
                raise ValueError
        except ValueError:
            issues.append('APPROVED timestamp invalid')
    nb_path = folder / 'NOT_BEFORE'
    if nb_path.exists():
        nb_val = read(nb_path).strip()
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}', nb_val):
            issues.append('NOT_BEFORE timestamp invalid')
    # t1653u (Nov 27 2026): the agent-os sync and estimate-loop tickets were staged with no VALUE file, so they sat at
    # default priority behind ~260 tickets and never ran. Every ticket must declare VALUE A, B, C or D.
    value = read(folder / 'VALUE').strip() if (folder / 'VALUE').exists() else ''
    if value not in {'A', 'B', 'C', 'D'}:
        issues.append(f'VALUE invalid or missing: {value!r} (must be A, B, C or D)')
    lane = read(folder / 'LANE').strip()
    if lane not in LANES:
        issues.append(f'LANE invalid or missing: {lane!r}')
    # t1576u (Nov 27 2026): the Do What You Want screen-control ticket was staged LANE=headless, so it ran with GUI use
    # forbidden and ended BLOCKED while the real screen test never ran. A task that needs the real screen can only
    # go to the screen lane (or browser-parallel for agent-profile browser work).
    if lane in ('headless', 'cloud', 'gemini', 'claude') and requires_screen(folder, task):
        issues.append(f'TASK.md needs the real screen (screen.sh, GUI or screen-control test) but LANE={lane}; screen-requiring tasks must be LANE=screen')
    # t1578u: same dispatcher lint path, for browser work. headless/cloud/gemini/claude have no
    # agent-profile browser. browser-parallel and screen remain valid.
    if lane in ('headless', 'cloud', 'gemini', 'claude') and requires_browser(folder, task):
        issues.append(
            f'TASK.md needs a browser (browser-parallel or a signed-in agent profile) but LANE={lane}; '
            f'browser-requiring tasks must be LANE=browser-parallel or LANE=screen'
        )
    verify = folder / 'VERIFY.sh'
    if not verify.is_file():
        issues.append('VERIFY.sh missing')
    elif not os.access(verify, os.X_OK):
        issues.append('VERIFY.sh not executable')
    if verify.is_file():
        issues += verify_contract(folder, verify, lane)
    if task_id:
        for sub in ('headless', 'cloud'):
            for pidfile in sorted((root / sub).glob(task_id + '*.pid')):
                if ID.match(pidfile.stem) and ID.match(pidfile.stem).group() == task_id and alive(read(pidfile)):
                    issues.append(f'live PID for {task_id}: {pidfile}')
    if task and task_needs_pr_format(task) and not task_mentions_format(task):
        issues.append('PR-opening TASK.md must require the mandatory PR format or pr_body_check.py')
    conflict = apply_draft_stop_conflict(task, folder.name)
    if conflict:
        issues.append(conflict)
    # t1921u (Dec 2 2026, permanent): consequential decisions need Rodney's explicit approval.
    # rules/CONSEQUENTIAL_DECISIONS_RULE.md. Fail closed: if the gate cannot load, the ticket is held.
    try:
        import consequential_gate
        cg_issue = consequential_gate.lint_issue(folder)
    except Exception as error:  # noqa: BLE001
        cg_issue = f"CONSEQUENTIAL_HOLD: consequential gate error {type(error).__name__}: {error}"
    if cg_issue:
        issues.append(cg_issue)
    return issues

def self_test():
    # Fixtures stay under the caller's working directory.
    with tempfile.TemporaryDirectory(prefix='stage-lint-fixtures-', dir=Path.cwd()) as tmp:
        root = Path(tmp)
        folder = root / 'T-123-example'
        folder.mkdir()
        (root / 'headless').mkdir()
        (root / 'cloud').mkdir()
        (folder / 'TASK.md').write_text('# Task\n- Board row: T-123 on the Board\n')
        (folder / 'APPROVED').write_text('Approved by: A\nApproved at: 2026-11-19 20:10\nBoard row: T-123\n')
        (folder / 'LANE').write_text('headless\n')
        (folder / 'VALUE').write_text('A\n')
        verify = folder / 'VERIFY.sh'
        verify.write_text('#!/bin/sh\nexit 0\n')
        verify.chmod(0o755)
        checks = 0
        def check(condition, label):
            nonlocal checks
            if not condition:
                raise AssertionError(label)
            checks += 1
        check(not lint(folder, root), 'valid')
        apply_ok = (folder / 'TASK.md').read_text()
        (folder / 'TASK.md').write_text(
            apply_ok + '\nPurpose: Submit applications for US-remote roles.\n'
            'Authorized official ATS job-application submits are required.\n')
        check(not any('write drafts and stop' in x for x in lint(folder, root)), 'apply allowed')
        (folder / 'TASK.md').write_text(
            apply_ok + '\nPurpose: Submit applications for US-remote roles.\n'
            'Do not send anything in Rodney\'s name, apply on a signed-in session, make a '
            'purchase, or do interview prep. Write drafts to evidence/draft.md and stop.\n')
        check(any('write drafts and stop' in x for x in lint(folder, root)), 'apply draft-stop conflict')
        (folder / 'TASK.md').write_text(apply_ok)
        (folder / 'TASK.md').write_text('Board row: T-124\n')
        check(any('TASK.md Board row does not match' in x for x in lint(folder, root)), 'task mismatch')
        (folder / 'TASK.md').write_text('Board row: T-123\nBoard row: T-124\n')
        check(any('TASK.md Board row does not match' in x for x in lint(folder, root)), 'second mismatch')
        (folder / 'TASK.md').write_text('Board row: T-123\n')
        (folder / 'APPROVED').write_text('Approved by: A Approved at: 2026-11-19 20:10\nBoard row: T-123\n')
        check(any('three lines' in x for x in lint(folder, root)), 'approval lines')
        (folder / 'APPROVED').write_text('Approved by: A\nApproved at: 2026-11-19 20:10\nBoard row: T-999\n')
        check(any('APPROVED Board row does not match' in x for x in lint(folder, root)), 'approval mismatch')
        (folder / 'LANE').write_text('invalid\n')
        check(any('LANE invalid' in x for x in lint(folder, root)), 'lane')
        verify.chmod(0o644)
        check(any('not executable' in x for x in lint(folder, root)), 'verify permission')
        verify.unlink()
        check(any('VERIFY.sh missing' in x for x in lint(folder, root)), 'verify missing')
        pid = root / 'headless' / 'T-123-other.pid'
        pid.write_text(str(os.getpid()))
        check(any('live PID' in x for x in lint(folder, root)), 'live pid')
        pid.write_text('0')
        check(not any('live PID' in x for x in lint(folder, root)), 'stale pid')
        (root / 'cloud' / 'T-1234-other.pid').write_text(str(os.getpid()))
        check(not any('live PID' in x for x in lint(folder, root)), 'distinct id')
        (folder / 'TASK.md').write_text('Board row: T-123\nOpen a pull request with gh pr create.\n')
        check(any('mandatory PR format' in x for x in lint(folder, root)), 'pr format missing')
        (folder / 'TASK.md').write_text(
            'Board row: T-123\nOpen a pull request with gh pr create.\n'
            'After opening, run python3 ~/agent-queue/tools/pr_body_check.py on the PR body.\n'
        )
        check(not any('mandatory PR format' in x for x in lint(folder, root)), 'pr format present')
        print(f'PASS: {checks} self-test checks')

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', nargs='?', type=Path, help='staged task folder')
    parser.add_argument('--root', type=Path, default=Path.home() / 'agent-queue', help='queue root for PID files')
    parser.add_argument('--tsv', type=Path, help='write findings as TSV')
    parser.add_argument('--self-test', action='store_true')
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    if not args.folder:
        parser.error('folder is required unless --self-test is used')
    issues = lint(args.folder, args.root)
    if args.tsv:
        with args.tsv.open('w', newline='', encoding='utf-8') as out:
            writer = csv.writer(out, delimiter='\t')
            writer.writerow(('folder', 'issue'))
            writer.writerows((str(args.folder), issue) for issue in issues)
    for issue in issues:
        print(issue)
    if not issues:
        print(f'PASS: {args.folder}')
    return bool(issues)

if __name__ == '__main__':
    sys.exit(main())
