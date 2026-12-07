#!/usr/bin/env python3
"""Event-driven sync of the live Mini install into the private repo rodneyg/agent-os.

Live (~/agent-queue) is the source of truth. This tool exports only code that changed
since the last sync, runs every file through the private scrub rules
(config/private.sanitize.json, see tools/agent_os_drift_check.py), proves the result
is clean (rule check, regex scan, gitleaks when installed), then commits on a branch
auto/sync-YYYYMMDD-HHMM, pushes it and opens or updates ONE pull request.
It never force-pushes and never pushes to main. Tests, docs and config are not exported (they
carry private fixtures), so repo-side tests are kept in step by hand. Merging is left to the PR
sweep or a human. Any scan hit blocks the commit and writes a values-free alert for Chief of Staff.

Triggers: launchd com.exampleowner.agentqueue.agent-os-sync (WatchPaths, 10 minute
throttle plus this tool's own debounce, daily StartInterval) via WatchdogRunner.
"""
from __future__ import annotations
import argparse, datetime as dt, fcntl, json, os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path

HOME = Path.home()
QUEUE = Path(os.environ.get('AQ_ROOT', HOME / 'agent-queue')).resolve()
REPO = Path(os.environ.get('AGENT_OS_REPO', HOME / 'agent-os')).resolve()
STATE = QUEUE / 'state' / 'agent-os-sync'
EVENTS_LOG = QUEUE / 'events.log'
HELD = STATE / 'held.json'
GH_REPO = 'rodneyg/agent-os'
sys.path.insert(0, str(QUEUE / 'tools'))
import agent_os_drift_check as drift  # noqa: E402
import pr_body_check  # noqa: E402

# Explicit mapping: only these live locations are ever considered (repo-relative paths are identical).
SCAN_DIRS = ['agents', 'constraints', 'coordination', 'dispatch', 'objectives', 'tools', '.github']
CODE_EXT = {'.py', '.sh', '.mjs', '.js', '.c', '.h', '.yml', '.yaml', '.toml'}
# Never exported: runtime state, tests (carry private fixtures; sanitized separately), the
# repo-owned test runner, docs/playbooks/templates, config, backups, anything personal.
EXCLUDE_PARTS = {'state', 'ready', 'completed', 'failed', 'held', 'parked', 'canceled', 'reports', 'logs',
                 'caches', '.staging', 'inbox', 'profiles', 'models', 'node_modules', 'tmp', 'tickets',
                 'evidence', 'shared-memory', 'contacts', 'drafts', 'application_answers', '__pycache__',
                 'claimed', 'lane-locks', 'tests', 'config', 'docs', 'playbooks', 'templates', 'handoffs'}
PUBLIC_EMAILS = set()
NOREPLY = re.compile(r'(?i)@users\.noreply\.github\.com$|@example\.(com|org)$|^noreply@')
SECRET_PATTERNS = [
    ('private key', re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----', re.I)),
    ('credential assignment', re.compile(r'(?i)\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret)\s*[:=]\s*["\']?[A-Za-z0-9_\-./+=]{16,}')),
    ('token literal', re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b')),
    ('phone number', re.compile(r'(?<![\w.])(?:\+?1[ .-]?)?\(?[2-9]\d{2}\)?[ .-]\d{3}[ .-]\d{4}(?![\w.])')),
    ('email address', re.compile(r'(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b')),
    ('home path', re.compile(r'/Users/(?!Shared\b|x\b|u\b|someone\b|example|agentuser\b)[A-Za-z0-9][A-Za-z0-9._-]*')),
]
PROBE_PHONE = re.compile(r'555')


def now_et():
    return dt.datetime.now().astimezone()


def log(event, detail=''):
    """One tab separated line in the shared events.log, same shape the watchdog writes."""
    line = '%s\tagent-os-sync\t%s\t%s\n' % (now_et().strftime('%Y-%m-%d %H:%M:%S ET'), event, str(detail).replace('\n', ' ')[:400])
    with EVENTS_LOG.open('a') as f:
        fcntl.flock(f, fcntl.LOCK_EX); f.write(line); f.flush(); fcntl.flock(f, fcntl.LOCK_UN)
    print(line.rstrip())


def excluded(path: Path) -> bool:
    return any(part in EXCLUDE_PARTS or '.bak' in part for part in path.parts) or path.name.endswith(
        ('.sqlite', '.db', '.log', '.tsv', '.csv', '.pyc', '.new', '~')) or path.name.startswith(('.DS_Store', 'bak-'))


def scrub(text: str) -> str:
    text = re.sub(r'(?i)(\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret)\s*[:=]\s*["\']?)[A-Za-z0-9_\-./+=]{16,}', r'\1REDACTED_TEMPLATE_VALUE', text)
    return re.sub(r'(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{12,}', r'\1REDACTED_TEMPLATE_VALUE', text)


def scan(root: Path):
    """Return (relative path, label) for every blocked pattern. Values are never returned."""
    hits = []
    for p in sorted(root.rglob('*')):
        if not p.is_file() or '.git' in p.relative_to(root).parts:
            continue
        try:
            data = p.read_text(errors='replace')
        except OSError:
            continue
        rel = str(p.relative_to(root))
        for label, rx in SECRET_PATTERNS:
            for m in rx.finditer(data):
                value = m.group(0)
                if label == 'email address' and (NOREPLY.search(value) or value.lower() in PUBLIC_EMAILS):
                    continue
                if label == 'phone number' and PROBE_PHONE.search(value):
                    continue
                hits.append((rel, label)); break
    return hits


def candidates(since: float, always=()):
    """Live code files changed after `since` that the repo should carry."""
    seen = []
    for p in sorted(QUEUE.iterdir()):
        if p.is_file() and p.suffix in CODE_EXT and not excluded(Path(p.name)):
            seen.append(p)
    for d in SCAN_DIRS:
        base = QUEUE / d
        if base.is_dir():
            for p in sorted(base.rglob('*')):
                if p.is_file() and p.suffix in CODE_EXT and not excluded(p.relative_to(QUEUE)):
                    seen.append(p)
    launch = QUEUE / 'launch'
    if launch.is_dir():
        seen.extend(sorted(p for p in launch.glob('*.plist') if p.is_file()))
    out = []
    for p in seen:
        if p.stat().st_mtime > since or str(p.relative_to(QUEUE)) in always:
            out.append(p)
    return out


def repo_rel(rel: Path, rules) -> Path:
    """Live launch/NAME.plist is exported as launchd/NAME.plist.template (owner label scrubbed)."""
    if rel.parts and rel.parts[0] == 'launch' and rel.suffix == '.plist':
        return Path('launchd') / (drift.export_sanitize(rel.name, rules) + '.template')
    return rel


def run(cmd, cwd=REPO, check=True, **kw):
    return subprocess.run(cmd, cwd=str(cwd), text=True, capture_output=True, check=check, **kw)


def noreply_identity():
    cache = STATE / 'noreply'
    if cache.exists():
        return cache.read_text().strip()
    uid = run(['gh', 'api', 'user', '--jq', '.id'], cwd=QUEUE).stdout.strip()
    login = run(['gh', 'api', 'user', '--jq', '.login'], cwd=QUEUE).stdout.strip()
    ident = '%s+%s@users.noreply.github.com|%s' % (uid, login, login)
    STATE.mkdir(parents=True, exist_ok=True); cache.write_text(ident)
    return ident


def pr_body(rel_files, scan_note, diff_text=""):
    listing = '\n'.join('- ' + r for r in rel_files[:40]) + ('\n- ... and %d more' % (len(rel_files) - 40) if len(rel_files) > 40 else '')
    notes = pr_body_check._notes_from_diff(diff_text, limit=10)
    if notes:
        behavior = '\n'.join('- ' + n for n in notes)
        before_after = (
            "Before: the repository copy of these files did not include the live Mini behavior listed below. "
            "After: the scrubbed live versions are on this branch, including:\n" + behavior
        )
        what_extra = "Behavior notes from the diff:\n" + behavior + "\n\n"
    else:
        names = ', '.join(rel_files[:8]) + (' and others' if len(rel_files) > 8 else '')
        before_after = (
            "Before: rodneyg/agent-os did not yet contain the current live Mini revisions of %s. "
            "After: those scrubbed live revisions are on this branch, so reviewers can see the concrete code that changed."
            % names
        )
        what_extra = ""
    return (
        '## Screenshots\nNot applicable: infrastructure code sync, no UI change.\n\n'
        '## Recordings\nNot applicable: infrastructure code sync, no UI change.\n\n'
        '## What changed\nLive Mini updates to %d file(s), exported through the private scrub rules. '
        'This is not a generic catch-all: each path below is a file whose live copy changed.\n%s'
        'Files:\n%s\n\n'
        '## Before / After\n%s\n\n'
        '## Alignment\nGenerated by tools/agent_os_sync.py (event driven, one rolling PR, never force pushed, never pushed to main). %s Risk: code only, tests and docs are not touched by the sync. Rollback: revert this PR.\n'
        % (len(rel_files), what_extra, listing, before_after, scan_note))


def pr_title_for_branch(changed, inc_diff):
    """(title, files, diff) for the whole rolling branch vs origin/main, biggest changes first."""
    try:
        stat = run(['git', 'diff', '--numstat', 'origin/main...HEAD']).stdout
        rows = []
        for line in stat.splitlines():
            parts = line.split('\t')
            if len(parts) == 3:
                n = sum(int(x) for x in parts[:2] if x.isdigit())
                rows.append((n, parts[2]))
        files = [f for _, f in sorted(rows, key=lambda r: -r[0]) if 'docs/generated/' not in f] or [f for _, f in rows]
        diff = run(['git', 'diff', 'origin/main...HEAD']).stdout
        if len(files) > 3:
            names = [Path(f).stem for f in files[:3]]
            title = 'Export %d live Mini files: %s and %d more' % (len(files), ', '.join(names), len(files) - 3)
            if len(title) <= 90 and not pr_body_check.title_problems(title):
                return title, files, diff
        if files:
            return pr_body_check.specific_pr_title(files, ''), files, diff
    except Exception:  # noqa: BLE001 - fall back to the increment
        pass
    return pr_body_check.specific_pr_title(changed, inc_diff), changed, inc_diff


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--check-only', action='store_true', help='export to a temp dir and scan; no git writes')
    ap.add_argument('--debounce-seconds', type=int, default=600)
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--no-pr', action='store_true')
    ap.add_argument('--since', type=float)
    args = ap.parse_args()
    STATE.mkdir(parents=True, exist_ok=True)
    lockdir = STATE / 'lock'
    try:
        lockdir.mkdir()
    except FileExistsError:
        try:
            pid = int((lockdir / 'pid').read_text())
            os.kill(pid, 0)
            log('skip', 'already running pid %d' % pid); return 0
        except (OSError, ValueError):
            pass
    (lockdir / 'pid').write_text(str(os.getpid()))
    try:
        return sync(args)
    finally:
        shutil.rmtree(lockdir, ignore_errors=True)


def sync(args):
    last = STATE / 'last_run'
    if not args.force and last.exists() and time.time() - last.stat().st_mtime < args.debounce_seconds:
        log('debounced', 'last run %ds ago' % (time.time() - last.stat().st_mtime)); return 0
    t0 = time.time()
    through = STATE / 'synced_through'
    since = args.since if args.since is not None else (float(through.read_text()) if through.exists() else 0.0)
    log('sync-start', 'since=%s' % dt.datetime.fromtimestamp(since).astimezone().strftime('%Y-%m-%d %H:%M:%S ET'))
    rules = drift.load_rules(QUEUE, REPO)
    if not rules:
        log('blocked', 'no private scrub rules found (config/private.sanitize.json); refusing to export'); return 3
    out_dir = Path(tempfile.mkdtemp(prefix='agent-os-sync.', dir=str(STATE)))
    try:
        changed = []
        modes = {}
        try:
            previously_held = json.loads(HELD.read_text())
        except (OSError, ValueError):
            previously_held = []
        for src in candidates(since, previously_held):
            rel = repo_rel(src.relative_to(QUEUE), rules)
            try:
                raw = src.read_text()
            except (UnicodeDecodeError, OSError):
                continue
            text = scrub(drift.export_sanitize(raw, rules))
            if drift.export_sanitize(text, rules) != text:
                log('blocked', 'scrub not idempotent for %s' % rel); return 2
            dest_repo = REPO / rel
            if dest_repo.exists() and dest_repo.read_text(errors='replace') == text:
                continue
            (out_dir / rel).parent.mkdir(parents=True, exist_ok=True)
            (out_dir / rel).write_text(text); changed.append(str(rel)); modes[str(rel)] = src.stat().st_mode & 0o755 | 0o600
        if not changed:
            log('sync-no-diff', 'nothing to export'); last.touch(); through.write_text('%f' % t0); return 0
        hits = scan(out_dir)
        gl = shutil.which('gitleaks')
        held = sorted({h[0] for h in hits})
        if gl:
            # gitleaks has no per-file API we trust here, so scan each exported file on its own.
            for rel in changed:
                if rel in held:
                    continue
                one = Path(tempfile.mkdtemp(prefix='gl.', dir=str(STATE)))
                try:
                    (one / Path(rel).name).write_text((out_dir / rel).read_text())
                    r = subprocess.run([gl, 'dir', str(one), '--no-banner', '--redact'], capture_output=True)
                    if r.returncode != 0:
                        r = subprocess.run([gl, 'detect', '--no-git', '--source', str(one), '--no-banner', '--redact'], capture_output=True)
                    if r.returncode != 0:
                        held.append(rel)
                finally:
                    shutil.rmtree(one, ignore_errors=True)
        if held:
            # A file with any hit is never exported. It is remembered and re-checked on every run;
            # the rest of the sync continues. Values are never logged.
            labels = sorted({h[1] for h in hits})
            dest = QUEUE / 'inbox' / 'chief-of-staff' / 'agent-os-sync-secret-alert.txt'
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open('a') as f:
                f.write('%s held back from export: %s (labels: %s); values withheld\n' % (
                    now_et().isoformat(timespec='seconds'), ', '.join(sorted(held))[:600], ','.join(labels) or 'gitleaks'))
            log('held-back-secret-scan', 'files=%s labels=%s' % (','.join(sorted(held))[:300], ','.join(labels) or 'gitleaks'))
            changed = [c for c in changed if c not in held]
            for rel in held:
                try:
                    (out_dir / rel).unlink()
                except OSError:
                    pass
            HELD.write_text(json.dumps(sorted(set(held) | set(previously_held))))
            if not changed:
                last.touch(); through.write_text('%f' % t0); return 0
        else:
            HELD.write_text('[]')
        log('secret-scan-pass', '%d files, regex+rules%s' % (len(changed), '+gitleaks' if gl else ''))
        if args.check_only:
            print('CHANGED: ' + ' '.join(changed)); return 0
        ident = noreply_identity(); email, login = ident.split('|')
        git = ['git', '-c', 'user.name=' + login, '-c', 'user.email=' + email]
        if run(['git', 'status', '--porcelain'], check=True).stdout.strip():
            log('blocked', 'agent-os checkout is dirty; not touching it'); return 3
        run(['git', 'fetch', '-q', 'origin'])
        prs = json.loads(run(['gh', 'pr', 'list', '--repo', GH_REPO, '--state', 'open', '--limit', '30', '--json', 'number,headRefName,url'], cwd=QUEUE).stdout or '[]')
        existing = [p for p in prs if p['headRefName'].startswith('auto/sync-')]
        if existing:
            branch = existing[0]['headRefName']
            run(['git', 'checkout', '-q', '-B', branch, 'origin/' + branch])
            # Keep the rolling PR mergeable: bring main in with a normal merge (never a force push).
            mg = run(git + ['merge', '--no-edit', '-q', 'origin/main'], check=False)
            if mg.returncode != 0:
                run(['git', 'merge', '--abort'], check=False)
                log('main-merge-conflict', 'rolling branch %s conflicts with main; continuing, a human must resolve' % branch)
                alert = QUEUE / 'inbox' / 'chief-of-staff' / 'agent-os-sync-merge-conflict.txt'
                alert.parent.mkdir(parents=True, exist_ok=True)
                with alert.open('a') as f:
                    f.write('%s %s conflicts with main in rodneyg/agent-os; resolve in a worktree\n' % (now_et().isoformat(timespec='seconds'), branch))
        else:
            branch = 'auto/sync-' + now_et().strftime('%Y%m%d-%H%M')
            run(['git', 'checkout', '-q', 'main']); run(['git', 'merge', '-q', '--ff-only', 'origin/main'])
            run(['git', 'checkout', '-q', '-b', branch])
        for rel in changed:
            d = REPO / rel; d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(out_dir / rel, d)
            os.chmod(d, modes[rel])
        gd = REPO / 'tools' / 'gen_docs.py'
        if gd.exists():
            run([sys.executable, str(gd), '--no-live'], env=dict(os.environ, AQ_ROOT=str(REPO)), check=False)
        run(['git', 'add', '-A'])
        if not run(['git', 'status', '--porcelain']).stdout.strip():
            log('sync-no-diff', 'repo already matches after scrub'); last.touch(); through.write_text('%f' % t0)
            run(['git', 'checkout', '-q', 'main']); return 0
        cached = run(['git', 'diff', '--cached'])
        title = pr_body_check.specific_pr_title(changed, cached.stdout)
        msg = title + '\n\nChanged:\n%s\n' % ('\n'.join('- ' + c for c in changed[:30]))
        run(git + ['commit', '-q', '-m', msg])
        sha = run(['git', 'rev-parse', 'HEAD']).stdout.strip()
        run(['git', 'push', '-q', '-u', 'origin', branch])
        log('sync-pushed', 'branch=%s sha=%s files=%d' % (branch, sha, len(changed)))
        if not args.no_pr:
            # The PR is one rolling branch, so title and describe the WHOLE branch versus main,
            # not only this run's increment (Dec 1: PR 48 was titled after its last 6 of 75 files).
            title, full_files, full_diff = pr_title_for_branch(changed, cached.stdout)
            body = pr_body(full_files, 'Scan: private rules idempotent, regex scanner clean%s.' % (', gitleaks clean' if gl else ''), full_diff)
            bf = out_dir / 'PR_BODY.md'; bf.write_text(body)
            chk = subprocess.run([sys.executable, str(QUEUE / 'tools' / 'pr_body_check.py'), '--title', title, str(bf)], capture_output=True, text=True)
            if chk.returncode != 0:
                log('blocked', 'pr body failed pr_body_check: ' + chk.stdout.strip()[:200]); run(['git', 'checkout', '-q', 'main']); return 4
            # PR standard v1 (rules/PR_STANDARD_RULE.md, Dec 4 2026): conventional title, six-section body, no-readme label.
            import pr_standard as _ps
            std_title = ('chore(sync): ' + title[:1].lower() + title[1:]).replace('\u2014', ',').replace('\u2013', '-').rstrip('. ')[:118]
            stamp = now_et().strftime('%Y-%m-%d %H:%M ET')
            n_files = len(full_files)
            std_body = (
                '## Purpose\n\nExport the live Mini changes to rodneyg/agent-os through the private scrub rules.\n\n'
                "## Alignment\n\nKeeps the reviewed repo copy of AgentOS current, as Rodney's standing rules require.\n\n"
                '## Problem\n\nThe repo copy of %d file(s) lagged the live Mini versions.\n\n'
                '## Before\n\nThe repo did not yet contain these live revisions.\n\n'
                '## Now\n\nThe scrubbed live revisions are on this branch, listed below.\n\n'
                '## Reasoning\n\nReasoning as of %s. One rolling scrubbed export is safer and easier to review than ad hoc copies, and it never pushes to main.\n\n'
                'Proof: scan clean (private rules idempotent, regex scanner%s); file list below.\n'
                'README: not needed, automated export of live Mini files\n\n'
                '## Files\n\n%s\n\n## Details\n\n%s\n'
                % (n_files, stamp, ', gitleaks' if gl else '', '\n'.join('- ' + r for r in full_files[:40]), re.sub(r'(?m)^## ', '### ', body)))
            _errs = _ps.check_title(std_title) + _ps.check_body(std_body, full_files)
            if _errs:
                log('pr-standard-warn', '; '.join(_errs)[:300])
            bf.write_text(std_body); title = std_title
            run(['gh', 'label', 'create', 'no-readme', '--repo', GH_REPO, '--color', 'ededed', '--description', 'PR standard: README entry not needed (reason in body)', '--force'], cwd=QUEUE, check=False)
            if existing:
                run(['gh', 'pr', 'edit', str(existing[0]['number']), '--repo', GH_REPO, '--title', title, '--body-file', str(bf), '--add-label', 'no-readme'], cwd=QUEUE)
                url = existing[0]['url']
            else:
                url = run(['gh', 'pr', 'create', '--repo', GH_REPO, '--base', 'main', '--head', branch, '--title',
                           title, '--body-file', str(bf), '--label', 'no-readme'], cwd=QUEUE).stdout.strip().splitlines()[-1]
            log('sync-pr', 'url=%s branch=%s sha=%s' % (url, branch, sha))
        run(['git', 'checkout', '-q', 'main'])
        last.touch(); through.write_text('%f' % t0)
        return 0
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)


if __name__ == '__main__':
    raise SystemExit(main())
