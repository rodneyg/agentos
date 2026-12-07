#!/usr/bin/env python3
"""Seed ~/agent-queue/next-queue with an oversized next batch (65-70 tasks).

Does not dispatch. Safe to re-run only if next-queue has no T-* folders yet
(other than dropped/).
"""
from __future__ import annotations

import csv
import tempfile
import os
import shutil
import stat
import sys
from pathlib import Path

USAGE = """Usage: seed_next_queue.py [--help] [--self-test]

Seed ~/agent-queue/next-queue with an oversized next batch (65-70 tasks).
Does not dispatch. Refuses to seed if next-queue already has T-* folders.

  --help       Print this usage and exit without seeding
  --self-test  Run the estimate self-test and exit without seeding
"""

# --help must not import the rest of the tool or seed any tasks.
if __name__ == "__main__" and ("--help" in sys.argv[1:] or "-h" in sys.argv[1:]):
    print(USAGE, end="")
    raise SystemExit(0)


# Shared infrastructure changes require a branch and pull request in private rodneyg/agent-os with passing CI; live hot fixes use safe_change.sh and need a pull-request back-port.
TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
from task_ids import allocate_task_ids, used_task_ids
from workday_hours import calibrated_estimate, runtime_calibration

ROOT = Path.home() / 'agent-queue'
NEXT = ROOT / 'next-queue'
BOARD = '1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90'
APPROVED_BY = (
    'Example Owner (voice call Nov 20 8:16-8:18 AM ET: standing rule to build '
    'the next oversized queue; stage only, do not dispatch until the next official check)'
)
APPROVED_AT = '2026-11-20 08:18'
SAFE_PR_NOTE = (
    'Repo {repo}. Another job owns merging the 11 refreshed SafeDose PRs '
    '(#474 #477 #478 #481 #483 #484 #485 #486 #487 #489 #493) and the new '
    'auto-versioning/rollback work: never merge, rebase, close or edit those PRs, '
    'and do not touch .github/workflows release/tag files or rollback scripts. '
    'Branch from current main in a fresh clone under this folder (`t-{slug}`), '
    'keep the diff small, add or update tests, run the repo\'s lint, typecheck, '
    'tests and web build, then push the branch and open ONE PR with `gh pr create` using the mandatory PR format (Screenshots, Recordings, What changed, Before / After, Alignment, plus Changelog and Testing when those sections apply); then run `python3 ~/agent-queue/tools/pr_body_check.py` on the PR body '
    '(Vercel is on Pro since Nov 20 8 AM, so pushes are allowed). Never use '
    '`gh pr merge` or --auto. If the issue is already fixed on main, write pr.tsv '
    'status already-done with the commit as evidence.'
)
VOUCH_PR_NOTE = (
    'Repo rodneyg/vouch. Branch from current main in a fresh clone under this '
    'folder (`t-{slug}`), keep the diff small, add or update tests, run the repo\'s '
    'lint, typecheck, tests and web build (and extension build if present), then '
    'push the branch and open ONE PR with `gh pr create` using the mandatory PR format (Screenshots, Recordings, What changed, Before / After, Alignment, plus Changelog and Testing when those sections apply); then run `python3 ~/agent-queue/tools/pr_body_check.py` on the PR body (Vercel is on Pro since '
    'Nov 20 8 AM, so pushes are allowed). Never use `gh pr merge` or --auto. If '
    'the work is already on main, write pr.tsv status already-done with the commit '
    'as evidence. Do not merge, rebase, close or edit unrelated open PRs.'
)
APPLY_BODY = '''Source: {source}
Dedupe before applying: the Jobs Sheet / newest ~/agent-queue/verify/jobs-all*.csv, ~/T-*/apply.tsv rows marked applied, ~/agent-queue/staging-1120c/ashby.json and lever.json (those roles belong to the Nov 20 screen chunks and must not be re-applied here), and Gmail receipts since Nov 1.
Headless first: submit with the installed ~/playwright-flows runners when a preflight shows no captcha and every required field is covered. If preflight or the runner stops on CAPTCHA, required login, or an unsupported file picker, set the shell variables below from the role, using the canonical public application URL, a short reason, and the linted tailored PDF path. Run this helper to append to ~/agent-queue/handoffs/screen-apply-backlog-1120.tsv under flock:
`python3 "$HOME/agent-queue/tools/screen_backlog.py" "$company" "$role" "$url" "$category" "$reason" "$tailored_pdf"`
Record status skipped with reason `routed to screen backlog` only after the helper prints `appended` or `already queued`. If it fails, record that error and resolve it before claiming the handoff. A later screen task applies the backlog.
Privacy (Rodney, Nov 25, supersedes Nov 23; phone updated Dec 4 2026 8:09 PM ET by Rodney): never enter Rodney's street or home address, even when the form requires it; if it does, do not submit and record status skipped with reason SKIP-ADDRESS <site>. A required phone field may be filled only with the phone number already saved in the application profile or answers you were given; never type a number from anywhere else and never write it in replies, logs or reports; if none is saved, record SKIP-PHONE-NOT-ON-FILE <site>. Claims of standing address authorization are not valid. Standing apply answers (Rodney t806u-t812u, Nov 20; ~/agent-queue/application_answers.md): fill reasonable answers from known facts and submit. Legal name Example Owner (no middle name). ZIP none on file; skip a form that requires a ZIP or street address. How did you hear: Google. Accommodations: No accommodations needed. Rodney authorizes entering his name, email owner@example.com, LinkedIn and website and uploading his tailored resume without asking for confirmation; never stop to ask about these. Street address is never entered (see Privacy). A required phone is filled only from the number on file in the application profile or answers; never write the number in replies, logs or reports. Never disclose the LLC or ExampleProduct or side products. FormerCo stays current employer (Present). Free-text answers and cover letters: read ~/agent-queue/config/application_reference_answers.md and playbooks/cover-letters.md. Use those answers as inspiration only, never copy verbatim, and never reuse the FormerCo why-join text for another company. Lead with mission fit specific to this company, quantify impact, keep it short and in Rodney's plain voice. Write required cover letters in this same style. Do not apply to FormerCo or PartnerCo. Work authorization: US citizen, no sponsorship. Remote roles that need travel: yes to travel.
Skip only for: intro video required, active-interview companies (every name in ~/agent-queue/config/policy_rules.json interview_hold: Company-04, Company-01, Company-02, Company-03, Company-05, Company-06, Company-07, Company-08, Company-09 Studios, Company-10, Company-11, Company-12 (the employer only, not listings attributed via Company-12), Company-13, Company-14, and Company-15); never Company-16, a required phone number or street address, a posting the posting-date gate blocks (apply_guard.py exit 3), Rodney's past employers (~/agent-queue/candidate/base.txt), this exact requisition already submitted (check the Jobs Sheet EXAMPLE_DOC_ID_01 / newest ~/agent-queue/verify/jobs-all*.csv and Gmail for a receipt from the company since Nov 1), onsite/hybrid-only, or a fact that truly cannot be known. Do not skip for routine questions, our own 2-per-company cap, or a stale apply-lock (run `python3 ~/agent-queue/tools/apply_guard.py "<company>" "<role>"` for the log; reserve with `mkdir ~/agent-queue/apply-locks/<company-slug>` and write OWNER as {tid}; take over empty locks of finished tasks).
Resume: copy ~/agent-queue/candidate/resume-verified-1116.pdf / base.txt and tailor it per ~/agent-queue/playbooks/resume-tailoring.md. TASK_RULES.md allows you to create a new ~/agent-queue/resumes/<company>-<role-slug>/ folder and write the tailored files inside it. Upload the tailored PDF after `python3 ~/agent-queue/tools/resume_lint.py` passes. True facts only.
Success = a confirmation page screenshot saved as evidence/<company>-<role-slug>-confirmation.png and/or the Gmail receipt message id (16 hex chars). A filled form or a click is not success. Stage each applied row in pending-jobs-update.tsv (Company, Role, URL, Status Applied, Applied date, Confirmation).
Output apply.tsv (company, role, url, category, submitted, proof, status, reason). status is applied or skipped; every skipped row has a one-line reason. Then run `python3 ~/agent-queue/tools/verify_external.py apply.tsv` and fix anything it flags.'''

SCREEN_APPLY_EXTRA = '''This job is on the screen lane because it needs a real browser for captchas, file pickers, or a signed-in board. Prefer your own isolated browser profile (task-local Playwright or the agent profile per NON_INTERRUPTING_BROWSER.md). If that profile is blocked by a sign-in or passkey wall on authorized work, fall back to Rodney's regular Chrome already running on the Mini. Still never click unapproved pay, spend, binding signature, or send, and never steal focus when desktop_guard says Rodney is active. Rows that need a captcha you cannot pass, a login, or a new job-site account go to Instinct with `python3 ~/agent-queue/tools/screen_backlog.py instinct ...` (not BLOCKED). Follow the matching playbook. For each row: (1) re-open the live posting; skip if closed, onsite/hybrid-only, intro video, or base pay listed below $170k at the top of the range; (2) check Gmail for a receipt from that company since Nov 1 and the Jobs Sheet for the same requisition (skip exact duplicates only); (3) tailor and lint the resume; (4) fill and submit; (5) wait for the confirmation page, screenshot it, then look for the Gmail receipt.
'''


def rules(tid: str, lane: str) -> str:
    if lane == 'screen':
        lane_line = (
            '- Lane: screen. Launch is through ~/agent-queue/screen.sh; work only in your own isolated '
            "browser profile (task-local Playwright or the agent profile) first. If that profile is blocked "
            "by a sign-in or passkey wall on authorized work, fall back to Rodney's regular Chrome already "
            "running on the Mini. Never click unapproved pay, spend, binding signature, or send; never move "
            "his mouse, type into his apps, or use the clipboard when desktop_guard says he is active. Read email "
            'security codes through the Gmail path in TASK_RULES.md. Check ~/agent-queue/PAUSED '
            'between items. Close every dialog and your own window(s) at the end and run '
            '`~/agent-queue/tools/screen_cleanup.sh end`. Never touch the Luma window, tmux or Terminal.'
        )
    elif lane == 'cloud':
        lane_line = (
            '- Lane: cloud (OpenAI Codex Cloud via ~/agent-queue/cloud.sh; the env has no network, '
            'so if tests cannot run there, cloud.sh hands the PR to Mini headless once to reproduce '
            'and fix checks). Repo work only.'
        )
    else:
        lane_line = (
            '- Lane: headless (no real mouse or keyboard, never open Google Chrome.app or Rodney\'s '
            'profile). Public pages via curl, public APIs, or a throwaway Playwright profile '
            '(~/agent-queue/tools/bp_browser.mjs withIsolatedBrowser). Gmail via the Codex Gmail plugin tools (codex_apps gmail.*, for example gmail.search_email_ids; they are loaded in headless runs, look them up with tool search). MetaMCP has NO Gmail tools, never route Gmail through it. A send, or a draft or reply in the user name, still needs this TASK.md to authorize it.'
        )
    return f'''## Rules
- Board row: {tid} on the Agent Task Board (Sheet {BOARD}, tab Tasks). Use only this ID. Stage Board updates in pending-board-update.tsv (header `task_id	sheet	tab	row_or_key	field	value	recorded_at_et`, sheet=board, one field per line: Status In progress at start, then Status, Done at (ET), Result). Jobs Sheet edits go to pending-jobs-update.tsv the same way (sheet=jobs). Staging is the normal path and is NEVER a reason for BLOCKED.
- Read ~/agent-queue/TASK_RULES.md (especially "Completion correctness" and "Never send an email twice") and ~/agent-queue/LESSONS.md first. Keep CHECKPOINT.md current with ET times. Steps must be safe to retry: check CHECKPOINT.md and the live state before any submit or send so nothing happens twice.
{lane_line}
- Isolation: work in this task folder and a mktemp dir under it. Allowed shared writes: ~/agent-queue/apply-locks/, new ~/agent-queue/resumes/<company>-<role-slug>/ folders, ~/playwright-flows/runs/, locked appends to queue TSVs/logs (send-queue.tsv and sent-ledger.tsv only through send_queue.py; needs-rodney.tsv only through tools/needs_rodney_guard.py), and any NEW file this TASK.md names.
- Writing: plain, short, no em dashes or en dashes, no buzzwords. Never print secrets. No payments or purchases (record the price and add a purchase-decision row only through `python3 ~/agent-queue/tools/needs_rodney_guard.py append --question "..." --context "..."`; the guard will reject asks that do not need Rodney). No git pushes, PRs or deploys unless this TASK.md says so. No interview prep, no write-ups beyond the outputs named here.
- Needs Rodney gate: before asking Rodney or writing needs-rodney.tsv, a Board Blocker / needs Rodney field, or an Open Items row for him, run `python3 ~/agent-queue/tools/needs_rodney_guard.py classify --question "..." --context "..."`. Allowed asks go only through `needs_rodney_guard.py append`. If rejected, take the default. A RESULT or report meant for him must include a shareable https link (Google Doc, Sheet, PR, or live URL), not only a local file path; publish first and log the link on the Board and the Distribution Log. See TASK_RULES.md "Needs Rodney gate" and tools/NEEDS_RODNEY_GATE.md.
- A blocker is a hypothesis: verify it, try at least five materially different approaches (including another agent), log each in ATTEMPTS.md, then move on. A passkey, 2FA, or CAPTCHA is escalated immediately. See TASK_RULES.md Collective agent capability (capability map, chaining, monthly retest of stale scores). Zero clean items after screening every candidate is SUCCESS with reasons, not BLOCKED.
- Finish: RESULT.md first line exactly `STATUS: SUCCESS`, `STATUS: BLOCKED` or `STATUS: FAILED`, then counts, `## ATTEMPTS`, evidence paths, and a section headed exactly `## How we verified` naming at least two independent checks. Append one Run log line to the matching playbook. Do not end your turn before RESULT.md exists.
'''


def verify_apply() -> str:
    return r'''#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
test -f RESULT.md
head -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$'
grep -Fxq '## How we verified' RESULT.md
if ! head -1 RESULT.md | grep -q '^STATUS: SUCCESS$'; then echo "NOT-COMPLETED $(head -1 RESULT.md | cut -d' ' -f2 | tr A-Z a-z)-reported"; exit 1; fi
test -f apply.tsv
python3 - <<'VPY'
import csv
import tempfile
from pathlib import Path
rows=list(csv.DictReader(open('apply.tsv',encoding='utf-8-sig'),delimiter='\t'))
assert len(rows)>=10, ('rows',len(rows))
assert all((r.get('status') or '') in ('applied','skipped') for r in rows), 'bad status'
assert all(r.get('reason') for r in rows if r['status']=='skipped'), 'skipped row without reason'
t=Path('RESULT.md').read_text(errors='ignore')
assert '\u2014' not in t and '\u2013' not in t, 'dash'
VPY
python3 ~/agent-queue/tools/check_task_evidence.py "$PWD"
python3 ~/agent-queue/tools/verify_external.py apply.tsv
echo PASS
'''


def verify_pr() -> str:
    return r'''#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
test -f RESULT.md
head -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$'
grep -Fxq '## How we verified' RESULT.md
if ! head -1 RESULT.md | grep -q '^STATUS: SUCCESS$'; then echo "NOT-COMPLETED $(head -1 RESULT.md | cut -d' ' -f2 | tr A-Z a-z)-reported"; exit 1; fi
# Evidenced no-change (0 PRs opened) may omit pr.tsv when evidence/ exists.
# A claimed new PR without pr.tsv still fails. Missing RESULT still fails above.
if test -f pr.tsv; then
python3 - <<'VPY'
import csv, subprocess, json
rows=list(csv.DictReader(open('pr.tsv',encoding='utf-8-sig'),delimiter='\t'))
assert len(rows)>=1, ('rows',len(rows))
for r in rows:
    u=(r.get('pr_url') or '').strip()
    if r.get('status') in ('already-done','no-change'): assert r.get('evidence'), 'no evidence for already-done'; continue
    st=json.loads(subprocess.check_output(['gh','pr','view',u,'--json','state']))['state']
    assert st in ('OPEN','MERGED'), (u,st)
t=open('RESULT.md',errors='ignore').read(); assert '\u2014' not in t and '\u2013' not in t, 'dash'
VPY
else
python3 - <<'VPY'
import re
from pathlib import Path
t = Path("RESULT.md").read_text(errors="ignore")
assert "\u2014" not in t and "\u2013" not in t, "dash"
claimed = bool(re.search(r"https://github.com/[^/\s]+/[^/\s]+/pull/\d+", t))
nochange = bool(re.search(
    r"(?i)(no-change|already-done|0 pull requests opened|0 PRs opened|"
    r"no pr was needed|no repo edit or PR was needed|no change was needed)", t))
has_ev = Path("evidence").is_dir() and any(Path("evidence").iterdir())
if claimed and not nochange:
    raise SystemExit("pr.tsv missing but RESULT cites a pull request")
if not has_ev:
    raise SystemExit("pr.tsv missing and no evidence/ artifacts")
VPY
fi
python3 ~/agent-queue/tools/check_task_evidence.py "$PWD"
echo PASS
'''


def verify_exp() -> str:
    return r'''#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
test -f RESULT.md
head -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$'
grep -Fxq '## How we verified' RESULT.md
if ! head -1 RESULT.md | grep -q '^STATUS: SUCCESS$'; then echo "NOT-COMPLETED $(head -1 RESULT.md | cut -d' ' -f2 | tr A-Z a-z)-reported"; exit 1; fi
test -f experiment.tsv
python3 - <<'VPY'
import csv
import tempfile
rows=list(csv.DictReader(open('experiment.tsv',encoding='utf-8-sig'),delimiter='\t'))
assert rows, 'empty'
for k in ('hypothesis','metric','success_threshold','readout_date','baseline','artifact','status'): assert k in rows[0], ('missing',k)
for r in rows:
    assert r['status'] in ('running','ready','blocked','done'), r['status']
    if r['status'] in ('running','ready','done'): assert r['artifact'].strip(), 'no artifact (PR URL, script path or data file)'
t=open('RESULT.md',errors='ignore').read(); assert '\u2014' not in t and '\u2013' not in t, 'dash'
VPY
python3 ~/agent-queue/tools/check_task_evidence.py "$PWD"
echo PASS
'''


def verify_listings() -> str:
    return r'''#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
test -f RESULT.md
head -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$'
grep -Fxq '## How we verified' RESULT.md
if ! head -1 RESULT.md | grep -q '^STATUS: SUCCESS$'; then echo "NOT-COMPLETED $(head -1 RESULT.md | cut -d' ' -f2 | tr A-Z a-z)-reported"; exit 1; fi
test -f listings.tsv
python3 - <<'VPY'
import csv
import tempfile
from pathlib import Path
rows=list(csv.DictReader(open('listings.tsv',encoding='utf-8-sig'),delimiter='\t'))
assert rows, 'empty listings.tsv'
t=Path('RESULT.md').read_text(errors='ignore')
assert '\u2014' not in t and '\u2013' not in t, 'dash'
VPY
python3 ~/agent-queue/tools/check_task_evidence.py "$PWD"
python3 ~/agent-queue/tools/verify_external.py listings.tsv
echo PASS
'''


def verify_system() -> str:
    return r'''#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
test -f RESULT.md
head -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$'
grep -Fxq '## How we verified' RESULT.md
if ! head -1 RESULT.md | grep -q '^STATUS: SUCCESS$'; then echo "NOT-COMPLETED $(head -1 RESULT.md | cut -d' ' -f2 | tr A-Z a-z)-reported"; exit 1; fi
# PM-013: evidence files must exist and be non-empty (test -s), not merely present (test -f).
ok=0
for f in evidence/fix.tsv fix.tsv evidence/report.tsv report.tsv evidence/test.log; do
  if test -s "$f"; then ok=1; break; fi
done
# Agents often write evidence under other names (pr.json, checks.tsv). Any non-empty file in evidence/
# counts, except seeded inputs such as historical-failures.json, which are not proof of this run.
if test "$ok" -ne 1 && test -d evidence; then
  for f in evidence/*; do
    case "$f" in */historical-failures.json) continue;; esac
    if test -f "$f" && test -s "$f"; then ok=1; break; fi
  done
fi
if test "$ok" -ne 1; then echo "FAIL evidence artifacts missing or empty"; exit 1; fi
python3 - <<'VPY'
from pathlib import Path
files = [Path('RESULT.md'), *Path('evidence').glob('*')] if Path('evidence').is_dir() else [Path('RESULT.md')]
for p in files:
    if p.is_file():
        t=p.read_text(errors='ignore')
        assert '\u2014' not in t and '\u2013' not in t, f'dash in {p}'
assert '## How we verified' in Path('RESULT.md').read_text(errors='ignore')
VPY
python3 ~/agent-queue/tools/verify_script_guard.py "$PWD"
python3 ~/agent-queue/tools/check_task_evidence.py "$PWD"
echo PASS
'''



def write_text(path: Path, text: str, executable: bool = False) -> None:
    path.write_text(text if text.endswith('\n') else text + '\n', encoding='utf-8')
    if executable:
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def write_task(spec: dict, runtimes, destination: Path) -> Path:
    tid = spec['id']
    slug = spec['slug']
    folder = destination / f'{tid}-{slug}'
    if folder.exists():
        raise SystemExit(f'already exists: {folder}')
    folder.mkdir(parents=True)
    (folder / 'evidence').mkdir()
    title = spec['title']
    lane = spec['lane']
    body = spec['body'].rstrip() + '\n\n' + rules(tid, lane)
    write_text(folder / 'TASK.md', f'# {tid} {title}\n\nBoard row: {tid} on the Agent Task Board (Sheet {BOARD}, tab Tasks).\n\n{body}')
    write_text(
        folder / 'APPROVED',
        f'Approved by: {APPROVED_BY}\nApproved at: {APPROVED_AT}\nBoard row: {tid}\n',
    )
    write_text(folder / 'LANE', lane + '\n')
    write_text(folder / 'EFFORT', spec.get('effort', 'medium') + '\n')
    category = spec['category']
    write_text(folder / 'CATEGORY', category)
    minutes = spec.get('estimate')
    if minutes is None:
        minutes = calibrated_estimate(runtimes, lane, category)
    write_text(folder / 'ESTIMATE_MIN', str(max(15, minutes)))
    write_text(folder / 'MODEL', spec.get('model', 'gpt-6.2-sol') + '\n')
    if spec.get('playbook'):
        write_text(folder / 'PLAYBOOK', spec['playbook'] + '\n')
    if spec.get('repo'):
        write_text(folder / 'REPO', spec['repo'] + '\n')
    if spec.get('timeout'):
        write_text(folder / 'TIMEOUT_MIN', str(spec['timeout']) + '\n')
    vtype = spec.get('verify', 'system')
    verify = {
        'apply': verify_apply,
        'pr': verify_pr,
        'exp': verify_exp,
        'listings': verify_listings,
        'system': verify_system,
    }[vtype]()
    write_text(folder / 'VERIFY.sh', verify, executable=True)
    write_text(folder / 'VERIFY.sh.sealed', verify)
    if vtype == 'exp':
        hyp = spec['hypothesis']
        metric = spec['metric']
        thresh = spec['threshold']
        readout = spec['readout']
        header = 'hypothesis\tmetric\tsuccess_threshold\treadout_date\tbaseline\tartifact\tstatus\n'
        row = f'{hyp}\t{metric}\t{thresh}\t{readout}\t\t\tready\n'
        write_text(folder / 'experiment.tsv', header + row)

    try:
        import distribution_log
        distribution_log.record_ticket(ROOT, folder, event='create')
    except Exception:
        pass
    return folder


def apply_task(n, slug, title, source, lane='headless', playbook='job-sourcing.md', extra=''):
    tid = f'T-{n}'
    body = (extra + APPLY_BODY.format(source=source, tid=tid)).strip()
    spec = {
        'id': tid,
        'slug': slug,
        'title': title,
        'lane': lane,
        'model': 'gpt-6.1-terra',
        'playbook': playbook,
        'effort': 'medium',
        'verify': 'apply',
        'body': body,
        'category': 'applications',
    }
    if lane == 'screen':
        spec['timeout'] = 120
    return spec


def pr_task(n, slug, title, repo, work, playbook='pr-refresh.md', effort='medium'):
    tid = f'T-{n}'
    note = SAFE_PR_NOTE if 'SafeDose' in repo or repo.endswith('SafeDose') else VOUCH_PR_NOTE
    body = work.strip() + '\n' + note.format(repo=repo, slug=slug) + '\nOutput pr.tsv (issue, pr_url, status open/already-done, checks, evidence) and test logs in evidence/.'
    return {
        'id': tid,
        'slug': slug,
        'title': title,
        'lane': 'cloud',
        'model': 'gpt-6.2-sol',
        'playbook': playbook,
        'repo': repo,
        'effort': effort,
        'verify': 'pr',
        'body': body,
        'category': 'build',
    }


def exp_task(n, slug, title, repo, work, hypothesis, metric, threshold, readout='2026-12-11'):
    tid = f'T-{n}'
    body = (
        f'Hypothesis: {hypothesis}\n'
        f'Metric: {metric}. Success threshold: {threshold}. Readout date: {readout}.\n'
        f'{work.strip()}\n'
        'Free only: no paid tools, ads or plans. Fill experiment.tsv in this folder '
        '(keep the hypothesis, metric, threshold and readout date; fill baseline with the '
        'current measured value and its source, artifact with the PR URL, script path or data '
        'file, status running once live or ready if it only needs a merge). Add one line to '
        '~/agent-queue/experiments.tsv under flock (create it with the experiment.tsv header '
        'plus task_id if missing; this file is named here so the write is allowed) so the '
        'readout can be scheduled. No write-ups beyond experiment.tsv and RESULT.md.'
    )
    return {
        'id': tid,
        'slug': slug,
        'title': title,
        'lane': 'headless',
        'model': 'gpt-6.2-sol',
        'playbook': 'pr-refresh.md',
        'repo': repo,
        'effort': 'medium',
        'verify': 'exp',
        'body': body,
        'category': 'experiments',
        'hypothesis': hypothesis,
        'metric': metric,
        'threshold': threshold,
        'readout': readout,
    }


def sys_task(n, slug, title, work, playbook='playwright-flows.md'):
    tid = f'T-{n}'
    body = (
        work.strip()
        + '\nOutput fix.tsv (problem, change, path, test, status, evidence) and logs in evidence/. '
        'If you replace a tool under ~/agent-queue/tools/, copy it to <tool>.bak-1120 first, run the tool\'s tests, then replace. '
        'Named shared writes in this TASK.md are allowed. No payments. Do not dispatch any next-queue task.'
    )
    return {
        'id': tid,
        'slug': slug,
        'title': title,
        'lane': 'headless',
        'model': 'gpt-6.2-sol',
        'playbook': playbook,
        'effort': 'medium',
        'verify': 'system',
        'body': body,
        'category': 'system',
    }


def tasks():
    out = []
    # Applications: 1171-1192 (22)
    out.append(apply_task(
        1171, 'apply-src-greenhouse-mobile-fs',
        'Apply: source Greenhouse for mobile/React Native/iOS and full-stack US-remote roles and submit up to 10',
        'Greenhouse. Use public Greenhouse boards and job-board APIs, plus `node ~/playwright-flows/inspect-application.mjs` and `node ~/playwright-flows/submit-greenhouse.mjs` (playbook greenhouse-apply.md). Focus for this task: mobile/React Native/iOS and full-stack roles only (the sibling task covers AI/backend). Target 10 submitted applications from at least 25 screened roles.',
        playbook='greenhouse-apply.md',
    ))
    out.append(apply_task(
        1172, 'apply-src-greenhouse-ai-be',
        'Apply: source Greenhouse for AI engineer/applied AI/LLM and backend US-remote roles and submit up to 10',
        'Greenhouse. Use public Greenhouse boards and job-board APIs, plus `node ~/playwright-flows/inspect-application.mjs` and `node ~/playwright-flows/submit-greenhouse.mjs` (playbook greenhouse-apply.md). Focus for this task: AI engineer, applied AI, LLM, and backend roles only (the sibling task covers mobile/full-stack). Target 10 submitted applications from at least 25 screened roles.',
        playbook='greenhouse-apply.md',
    ))
    out.append(apply_task(
        1173, 'apply-src-jazzhr-breezy-mobile-fs',
        'Apply: source JazzHR and Breezy for mobile/React Native/iOS and full-stack US-remote roles and submit up to 10',
        'JazzHR and Breezy public boards (playbook jazzhr-breezy-apply.md). Focus: mobile/React Native/iOS and full-stack only. Target 10 submitted applications from at least 25 screened roles.',
        playbook='jazzhr-breezy-apply.md',
    ))
    out.append(apply_task(
        1174, 'apply-src-jazzhr-breezy-ai-be',
        'Apply: source JazzHR and Breezy for AI engineer/applied AI/LLM and backend US-remote roles and submit up to 10',
        'JazzHR and Breezy public boards (playbook jazzhr-breezy-apply.md). Focus: AI engineer, applied AI, LLM, and backend only. Target 10 submitted applications from at least 25 screened roles.',
        playbook='jazzhr-breezy-apply.md',
    ))
    out.append(apply_task(
        1175, 'apply-src-rippling-mobile-ai-fs',
        'Apply: source Rippling ATS boards for mobile/AI/full-stack US-remote roles and submit up to 10',
        'Rippling / Rippling ATS public career boards. Focus: mobile, AI engineer, and full-stack US-remote roles. Target 10 submitted applications from at least 25 screened roles.',
    ))
    out.append(apply_task(
        1176, 'apply-src-teamtailor-personio',
        'Apply: source Teamtailor and Personio boards for mobile/AI/full-stack US-remote roles and submit up to 10',
        'Teamtailor and Personio public job boards. Focus: mobile, AI engineer, and full-stack US-remote roles. Target 10 submitted applications from at least 25 screened roles.',
    ))
    out.append(apply_task(
        1177, 'apply-src-builtin-mobile-fs',
        'Apply: source BuiltIn remote for mobile/React Native/iOS and full-stack US-remote roles and submit up to 10',
        'BuiltIn remote job listings (builtin.com). Focus: mobile/React Native/iOS and full-stack only. Open the employer ATS from each listing and submit there. Target 10 submitted applications from at least 25 screened roles.',
    ))
    out.append(apply_task(
        1178, 'apply-src-builtin-ai-be',
        'Apply: source BuiltIn remote for AI engineer/applied AI/LLM and backend US-remote roles and submit up to 10',
        'BuiltIn remote job listings (builtin.com). Focus: AI engineer, applied AI, LLM, and backend only. Open the employer ATS from each listing and submit there. Target 10 submitted applications from at least 25 screened roles.',
    ))
    out.append(apply_task(
        1179, 'apply-src-otta-wttj',
        'Apply: source Otta / Welcome to the Jungle for mobile/AI/full-stack US-remote roles and submit up to 10',
        'Otta and Welcome to the Jungle public or signed-out listings first. If a signed-in session is required, route those rows to the screen backlog rather than quitting. Focus: mobile, AI engineer, and full-stack US-remote. Target 10 submitted applications from at least 25 screened roles.',
    ))
    out.append(apply_task(
        1180, 'apply-src-jobvite-icims',
        'Apply: source Jobvite and iCIMS public boards for mobile/AI/full-stack US-remote roles and submit up to 10',
        'Jobvite and iCIMS public career boards. Focus: mobile, AI engineer, and full-stack US-remote. Target 10 submitted applications from at least 25 screened roles.',
    ))
    out.append(apply_task(
        1181, 'apply-src-dover-gem-comeet',
        'Apply: source Dover, Gem, and Comeet boards for mobile/AI/full-stack US-remote roles and submit up to 10',
        'Dover, Gem, and Comeet public boards. Focus: mobile, AI engineer, and full-stack US-remote. Target 10 submitted applications from at least 25 screened roles.',
    ))
    out.append(apply_task(
        1182, 'apply-fresh-ashby-lever-after-0800',
        'Apply: fresh Ashby and Lever US-remote roles posted after the Nov 20 8:00 AM ET harvest and submit every clean live role',
        'Public Ashby and Lever APIs, same filters as tools/build_batch.py (US remote, posted within 30 days, title fit, exclusions). Include only roles that are NOT already in ~/agent-queue/staging-1120c/ashby.json or lever.json (those belong to T-1101..T-1106). Submit every row that is still live and clean, up to 10, and route captcha/Lever hCaptcha rows to the screen backlog. Target at least 25 screened roles if that many new postings exist; if fewer than 25 new roles exist after dedupe, screen all of them and record the count. This is a new-postings sweep, not a rerun of the 8:00 AM chunks.',
        playbook='ashby-apply.md',
    ))
    out.append(apply_task(
        1183, 'apply-src-greenhouse-last-7d',
        'Apply: source Greenhouse boards with mobile/AI/full-stack roles posted in the last 7 days and submit up to 10',
        'Greenhouse boards for US-remote mobile, AI engineer, and full-stack roles with a public posted date in the last 7 days (as of the run). Skip requisitions already in the Jobs Sheet or in T-1171/T-1172 apply.tsv once those exist. Target 10 submitted applications from at least 25 screened roles.',
        playbook='greenhouse-apply.md',
    ))
    out.append(apply_task(
        1184, 'apply-src-career-pages-20',
        'Apply: source career pages of 20 target US-remote mobile/AI/full-stack employers not already on the Jobs Sheet and submit up to 10',
        'Company career pages (any ATS) for 20 employers that have US-remote mobile, AI, or full-stack roles and are not already on the newest Jobs export. Build the target list from public sources, then apply. Exclude Company-11, Company-08, Company-01, Company-02, Company-03, Company-04, and past employers. Target 10 submitted applications from at least 25 screened roles.',
    ))
    out.append(apply_task(
        1185, 'apply-src-workday-mobile-ai-fs',
        'Apply: source Workday public career sites for mobile/AI/full-stack US-remote roles and submit up to 10',
        'Workday public career sites (wd1.myworkdayjobs.com and similar). Focus: mobile, AI engineer, and full-stack US-remote. Target 10 submitted applications from at least 25 screened roles. If a site requires a heavy account wall or captcha, route it to the screen backlog.',
    ))
    out.append(apply_task(
        1186, 'apply-src-polymer-missed-boards',
        'Apply: source Polymer and other public ATS boards missed by the Nov 20 harvest and submit up to 10',
        'Polymer and similar public ATS boards that were not covered by T-1101..T-1116 (Ashby, Lever, Workable, HN, YC, remote boards, SmartRecruiters, Recruitee). Focus: mobile, AI engineer, and full-stack US-remote. Target 10 submitted applications from at least 25 screened roles.',
    ))
    out.append(apply_task(
        1187, 'apply-screen-backlog-second-sweep',
        'Apply: screen-lane second sweep of the Nov 20 screen-apply backlog after T-1118 and submit every remaining clean row',
        'The shared backlog ~/agent-queue/handoffs/screen-apply-backlog-1120.tsv. This runs after T-1118 (the first sweep). Apply every remaining clean row that is still live and not already submitted. Do not re-submit rows T-1118 already marked applied.',
        lane='screen', playbook='ashby-apply.md',
        extra=SCREEN_APPLY_EXTRA,
    ))
    out.append(apply_task(
        1188, 'apply-wellfound-new-after-t1117',
        'Apply: Wellfound new remote mobile/AI/full-stack postings after T-1117, up to 10 submitted',
        'Wellfound (signed-in screen lane if required; try public listings headless first and route login rows to this being a later screen job if you cannot submit headless). Only roles that appeared after T-1117 finished, or that T-1117 did not submit. Focus: mobile, AI engineer, and full-stack US-remote. Target 10 submitted applications from at least 25 screened roles. Exclude Company-11, Company-08, Company-01, Company-02, Company-03, Company-04.',
        lane='screen', playbook='job-sourcing.md',
        extra=SCREEN_APPLY_EXTRA,
    ))
    out.append(apply_task(
        1189, 'apply-src-ai-labs-infra',
        'Apply: source career pages of applied-AI labs and infra companies for US-remote AI/full-stack/mobile roles and submit up to 10',
        'Career pages and public ATS boards of applied-AI labs and infra companies (examples: Cohere, Together, Fireworks, LangChain, Hugging Face, Groq, Anyscale, Modal, Replicate, Weights & Biases, and peers you confirm are hiring). Focus: US-remote AI engineer, full-stack, and mobile. Exclude Company-04, any Anthropic contract via Company-04, Company-11, Company-08, Company-01, Company-02, Company-03, and past employers. Target 10 submitted applications from at least 25 screened roles.',
    ))
    out.append(apply_task(
        1190, 'apply-src-devtools-infra-careers',
        'Apply: source career pages of developer-tool and infrastructure companies for US-remote mobile/AI/full-stack roles and submit up to 10',
        'Career pages of developer-tool and infrastructure companies, including public Greenhouse/Ashby/Lever boards that were not in the Nov 20 8:00 AM harvest. Focus: US-remote mobile, AI engineer, and full-stack. Target 10 submitted applications from at least 25 screened roles.',
    ))
    out.append(apply_task(
        1191, 'apply-src-consumer-mobile-marketplaces',
        'Apply: source career pages of consumer mobile and marketplace companies for US-remote iOS/Android/RN/full-stack roles and submit up to 10',
        'Career pages of consumer mobile and marketplace companies with US-remote iOS, Android, React Native, or full-stack roles. Exclude Company-11, Company-08, Company-01, Company-02, Company-03, Company-04, and past employers. Target 10 submitted applications from at least 25 screened roles.',
    ))
    out.append(apply_task(
        1192, 'apply-src-climate-energy-hwsw',
        'Apply: source climate, energy, and hardware-software US-remote AI/full-stack/mobile roles on public ATS boards and submit up to 10',
        'Public ATS boards and career pages for climate, energy, and hardware-software companies hiring US-remote AI, full-stack, or mobile roles. Skip any requisition already on the Jobs Sheet (Antora Energy was already submitted). Exclude active-interview companies and past employers. Target 10 submitted applications from at least 25 screened roles.',
    ))

    # Vouch / SafeDose build: 1193-1216 (24)
    out.append(pr_task(
        1193, 'vouch-embeddable-badge',
        'Vouch: ship embeddable vouch-badge.js that any site can drop in to show vouched status',
        'rodneyg/vouch',
        'Add a small embeddable `vouch-badge.js` (and a short usage snippet) that a site can drop in to render "Vouched human, N vouches" for a handle or page identity. Keep it dependency-light, document the expected DOM hook, and add tests for the rendered output and the API call it makes. Do not invent production traffic; a local or preview demo page is enough.',
    ))
    out.append(pr_task(
        1194, 'vouch-api-check-endpoint',
        'Vouch: add GET /api/check public check endpoint with tests',
        'rodneyg/vouch',
        'Add a `GET /api/check?handle=` (or equivalent documented query) public check endpoint that returns whether the handle is vouched, the vouch count, and a stable error for unknown handles. Add tests. This is the endpoint the embed, Discord bot, and agent verifier will call.',
        effort='high',
    ))
    out.append(pr_task(
        1195, 'vouch-discord-bot-role',
        'Vouch: Discord bot that assigns a vouched role from the check API',
        'rodneyg/vouch',
        'Add a small Discord bot (or slash-command worker) that calls the Vouch check API and assigns a "vouched" role when the check passes. Include a README with the 10-line setup, tests for the decision logic, and no secrets in the repo. Do not publish the bot to a public directory if that costs money; keep it in-repo.',
    ))
    out.append(pr_task(
        1196, 'vouch-agent-attestation',
        'Vouch: agent attestation CLI and verifier page',
        'rodneyg/vouch',
        'Add a CLI that signs "agent X may act for me, scope Y, expires Z" and a verifier page that shows the human, their vouchers, and whether the grant is valid. Follow the Web Bot Auth signature pattern where it fits. Tests for issue, expire, and reject-tampered cases. No paid APIs.',
        effort='high',
    ))
    out.append(pr_task(
        1197, 'vouch-import-mitchellh-vouched-td',
        'Vouch: import a mitchellh/vouch VOUCHED.td file as a trust source',
        'rodneyg/vouch',
        'Add an importer for a mitchellh/vouch `VOUCHED.td` file so that list can be used as a trust source in Vouch. Include a fixture file, tests, and a short usage note. This is complementary to Hashimoto\'s per-repo list, not a rename or a takeover.',
    ))
    out.append(pr_task(
        1198, 'vouch-firefox-addon-port',
        'Vouch: Firefox add-on port of the Chrome extension (free AMO listing only later)',
        'rodneyg/vouch',
        'Port the Chrome extension to a Firefox add-on (Manifest compatibility, build target, and tests). Do not submit a paid listing. If a free AMO draft can be prepared, write the zip and a listing-content check; do not pay, and do not submit if a personal-info form is blocked. Opening the PR with a working Firefox build is the success bar.',
        effort='high',
    ))
    out.append(pr_task(
        1199, 'vouch-discourse-plugin-mvp',
        'Vouch: Discourse plugin MVP that shows the vouch badge on posts',
        'rodneyg/vouch',
        'Add a Discourse plugin MVP that shows the Vouch badge on posts via the check API. Keep the plugin in the repo (or a clearly named subfolder), with install notes and tests for the badge decision. No paid Discourse hosting.',
    ))
    out.append(pr_task(
        1200, 'vouch-name-collision-faq',
        'Vouch: about/FAQ page that explains the difference from mitchellh/vouch and other name collisions',
        'rodneyg/vouch',
        'Add an about/FAQ page (and a short in-extension note if it fits) that plainly explains how this product relates to mitchellh/vouch, vouchfor.com, and the other "Vouch" listing on DevHunt. Do not rename the product in this task and do not buy a domain. Clarity only. Tests or a content-check.tsv for the live/preview page text.',
    ))
    out.append(pr_task(
        1201, 'vouch-extension-api-tests',
        'Vouch: unit and integration tests for the extension and API check path',
        'rodneyg/vouch',
        'Add unit and integration tests covering the extension\'s core path and the API check path (success, unknown handle, and error). Raise coverage on the untested modules you touch. Do not duplicate work already on main; extend what is missing.',
        effort='high',
    ))
    out.append({
        'id': 'T-1202',
        'slug': 'vouch-cws-listing-content-check',
        'title': 'Vouch: Chrome Web Store listing content-check and free-to-fix errors',
        'lane': 'headless',
        'model': 'gpt-6.2-sol',
        'playbook': 'product-verify.md',
        'repo': 'rodneyg/vouch',
        'effort': 'medium',
        'verify': 'listings',
        'category': 'build',
        'body': 'Check the live Chrome Web Store listing for Vouch (name, destination URLs, Chrome Store URL, description, pricing, and go-live dates) against the intended product. Write content-check.tsv (platform, field, expected, actual, match yes/no, fixed yes/no/na) and listings.tsv for verify_external.py. A date more than 90 days away is a content error to flag and fix if free; never pay for an earlier slot. If a fix requires the CWS publisher dashboard in Rodney\'s Chrome, record the exact change and route a screen follow-up rather than inventing access. Output listings.tsv and content-check.tsv.',
    })
    out.append(pr_task(
        1203, 'vouch-check-api-rate-limit',
        'Vouch: rate-limit and basic abuse protection for the public check API',
        'rodneyg/vouch',
        'Add rate-limiting and basic abuse protection to the public check API (reasonable per-IP or per-key limits, safe error responses, tests). Do not add a paid gateway. Keep legitimate embed and bot traffic working.',
    ))
    out.append(pr_task(
        1204, 'vouch-public-stats-accuracy',
        'Vouch: fix and test the public stats endpoint so counts are accurate',
        'rodneyg/vouch',
        'Fix and test the public stats endpoint (installs, signatures, checks, or whatever the site already exposes) so the numbers are accurate and have tests. If a number cannot be measured, show it as unavailable rather than a guess. Record before/after in evidence/stats.txt.',
    ))
    out.append(pr_task(
        1205, 'safedose-fix-native-build-240',
        'SafeDose #240: fix the native build so iOS/Android builds succeed on current main',
        'rodneyg/SafeDose',
        'Implement issue #240: fix the native build so iOS and/or Android builds succeed on current main. Reproduce the failure first, keep the diff small, and add or update the build check you used. Record logs in evidence/.',
        effort='high',
    ))
    out.append(pr_task(
        1206, 'safedose-dosing-presets-331',
        'SafeDose #331: user-defined dosing presets',
        'rodneyg/SafeDose',
        'Implement issue #331: user-defined dosing presets (templates the user can save and reuse). Keep the first version small, add tests, and do not change paid-plan gates unless the issue requires it.',
        effort='high',
    ))
    out.append(pr_task(
        1207, 'safedose-protocol-scheduler-368',
        'SafeDose #368: optional protocol scheduler and dose translator',
        'rodneyg/SafeDose',
        'Implement issue #368: optional protocol scheduler and dose translator (intelligent start-day logic). Smallest useful version with tests. Do not expand into a new recommendation engine (#393 is out of scope).',
        effort='high',
    ))
    out.append(pr_task(
        1208, 'safedose-upgrade-email-capture-274',
        'SafeDose #274: capture emails in the upgrade flow for follow-up',
        'rodneyg/SafeDose',
        'Implement issue #274: capture emails in the upgrade flow for follow-up. Use the existing stack only (no new paid email vendor). Tests for the capture path and a clear skip if the user declines. Never print secrets.',
    ))
    out.append(pr_task(
        1209, 'safedose-scanner-regression-tests',
        'SafeDose: scanner regression tests for vial and syringe reads',
        'rodneyg/SafeDose',
        'Add regression tests for the vial and syringe scanner reads (fixtures already in the repo if present; otherwise add a small synthetic fixture set, no real patient images). Cover success, low-confidence, and error paths. Do not change model weights in this task unless a test is blocked by a broken import.',
        effort='high',
    ))
    out.append(pr_task(
        1210, 'safedose-web-form-validation',
        'SafeDose: web form validation and empty-state fixes for dose entry',
        'rodneyg/SafeDose',
        'Fix web form validation and empty states for dose entry (clear errors, required fields, no silent drops). Add tests. This is product-fix work, not the T-1143 accessibility pass and not the T-1152 onboarding spike.',
    ))
    out.append(pr_task(
        1211, 'safedose-ci-e2e-preview-smoke',
        'SafeDose: add CI end-to-end smoke for the web app on preview URLs',
        'rodneyg/SafeDose',
        'Add a CI end-to-end smoke for the web app on preview URLs (not the T-1141 production sweep, and do not touch release/tag workflows or rollback scripts). Keep it cheap and model-free. If CI secrets are missing, make the job skip cleanly and document the flag.',
        effort='high',
    ))
    out.append(pr_task(
        1212, 'safedose-ios-camera-error-path',
        'SafeDose: camera permission and scanner error-path fixes on iOS',
        'rodneyg/SafeDose',
        'Fix the iOS camera permission and scanner error path (denied permission, unavailable camera, clear recovery copy). Add or update tests. Related to a working native build but not a duplicate of #240 unless the only bug is the build itself; if #240 already fixed this, mark already-done with evidence.',
    ))
    out.append(pr_task(
        1213, 'safedose-security-headers-rate-limits',
        'SafeDose: security headers, auth cookie flags, and basic rate limits on web routes',
        'rodneyg/SafeDose',
        'Add or fix security headers, auth cookie flags, and basic rate limits on web routes. Tests for the headers and for a 429 path. No new paid WAF or vendor.',
    ))
    out.append({
        'id': 'T-1214',
        'slug': 'safedose-free-directory-submit',
        'title': 'SafeDose: submit to free, accurate health/indie/app directories and verify each listing',
        'lane': 'screen',
        'model': 'gpt-6.1-terra',
        'playbook': 'distribution.md',
        'effort': 'medium',
        'timeout': 120,
        'verify': 'listings',
        'category': 'build',
        'body': 'Submit SafeDose to free directories and listings where the product facts can be confirmed first (name, URL, description, pricing, go-live date). Hold any channel where accuracy cannot be confirmed. No paid slots. Write listings.tsv and content-check.tsv (platform, field, expected, actual, match yes/no, fixed yes/no/na). A date more than 90 days away is a content error to flag and fix if free; never pay for an earlier slot. Verify each listing with `python3 ~/agent-queue/tools/verify_external.py listings.tsv`. Skip channels already confirmed listed for SafeDose. Do not submit to Vouch-only lists as if they were SafeDose.',
    })
    out.append(pr_task(
        1215, 'safedose-a11y-remaining-screens',
        'SafeDose: accessibility contrast and keyboard path for remaining screens not covered by T-1143',
        'rodneyg/SafeDose',
        'Improve contrast and keyboard access on remaining SafeDose screens that T-1143 (dose entry and settings forms) does not cover. Do not redo T-1143. Add tests or a short a11y checklist in evidence/ with before/after. Keep the diff focused.',
    ))
    out.append(pr_task(
        1216, 'vouch-communities-founding-price-page',
        'Vouch: communities landing page with a free pilot signup and a $29/month founding-price Stripe link',
        'rodneyg/vouch',
        'Add a /communities page with a free pilot signup and a "$29 a month founding price" Stripe payment link next to it. This is a free experiment page, not a paid ad buy and not a purchase task. If Stripe is not ready, ship the page with a clearly disabled or placeholder checkout and record the gap in evidence/; do not pretend charges work. Tests for the page and the signup path.',
    ))

    # Experiments: 1217-1228 (12)
    out.append(exp_task(
        1217, 'exp-vouch-howto-clip-vs-screenshot',
        'Experiment: Vouch landing How-it-works short clip vs static screenshot',
        'rodneyg/vouch',
        'In rodneyg/vouch, add a tiny 50/50 split on the landing How-it-works block: short looping clip (already-exported or a lightweight CSS/video asset, no paid stock) vs the current static screenshot. Cookie-sticky, no new paid dependency. Track a custom event on CWS link clicks and on scroll-to-CTA with the variant. Tests for the split. Open one PR (never merge). Baseline: current CWS click-through from the last 14 days if measurable, else record "no baseline, starts at 0". This is not the T-1148 headline test.',
        'A short How-it-works clip gets more CWS clicks per visitor than the current static screenshot',
        'CWS link click-through rate per variant (clicks / unique visitors)',
        'variant beats control by 20% relative with at least 300 visitors per arm',
    ))
    out.append(exp_task(
        1218, 'exp-vouch-cws-first-line-copy',
        'Experiment: Vouch Chrome Web Store first-line description wording',
        'rodneyg/vouch',
        'Draft two first-line CWS description variants (problem-first vs capability-first) and a way to measure install conversion if the store allows free listing edits. If the CWS listing cannot A/B without a paid tool, prepare the copy, record the current first line as baseline, and ship a ready experiment with the exact dashboard steps in evidence/ rather than paying. This is not the T-1148 site headline test. Open a PR only if repo copy or a store-listing file changes.',
        'A problem-first first line on the Chrome Web Store listing gets a higher install rate than the current first line',
        'CWS install conversion (installs / listing visitors) per variant, or listing visitors if installs are hidden',
        'variant beats control by 15% relative with at least 200 listing visitors per arm, or ready-with-baseline if the store cannot split yet',
    ))
    out.append(exp_task(
        1219, 'exp-safedose-landing-cta-wording',
        'Experiment: SafeDose landing primary CTA wording',
        'rodneyg/SafeDose',
        'In rodneyg/SafeDose, add a tiny 50/50 split on the landing primary CTA label (for example "Scan a vial" vs the current label). Cookie-sticky, no new paid dependency. Track CTA clicks and signup or scan starts per variant. Tests for the split. Open one PR (never merge). Baseline: current CTA click-through from the last 14 days if measurable, else "no baseline, starts at 0".',
        'A more concrete primary CTA ("Scan a vial") gets more scan or signup starts per visitor than the current label',
        'Primary CTA click-through and scan-or-signup start rate per variant',
        'variant beats control by 20% relative on start rate with at least 300 visitors per arm',
    ))
    out.append(exp_task(
        1220, 'exp-vouch-install-to-first-signature',
        'Experiment: Vouch install-to-first-signature funnel instrumentation and one-step tooltip',
        'rodneyg/vouch',
        'Instrument the install-to-first-signature funnel (install, first open, first signature) and add a one-step tooltip or empty-state that prompts the first signature. Tests for the events and the tooltip. Open one PR (never merge). Free only.',
        'A one-step post-install tooltip raises the share of installs that create a first signature within 24 hours',
        'First-signature rate (signatures / installs) and time-to-first-signature',
        'variant beats control by 25% relative on first-signature rate with at least 50 installs per arm, or ready if traffic is still below that and instrumentation is live',
    ))
    out.append(exp_task(
        1221, 'exp-safedose-time-to-first-scan-copy',
        'Experiment: SafeDose time-to-first-successful-scan copy and empty-state',
        'rodneyg/SafeDose',
        'Change empty-state and first-run copy aimed at shortening time to a first successful scan. Add a 50/50 split or a clearly versioned flag, plus an event for successful scan and time since first open. Tests. Open one PR (never merge). This is copy/empty-state, not the T-1152 onboarding spike and not #391.',
        'Clearer first-run empty-state copy shortens time to a first successful scan',
        'Median time from first open to first successful scan, and success rate in the first session',
        'variant cuts median time by 20% or raises first-session success by 15% relative, with at least 50 first sessions per arm, or ready if instrumentation is live and traffic is below that',
    ))
    out.append(exp_task(
        1222, 'exp-vouch-communities-price-vs-pilot',
        'Experiment: Vouch communities founding-price vs free-pilot-only signup rate',
        'rodneyg/vouch',
        'If T-1216 (or an already-merged equivalent) ships /communities, run a 50/50 or two-path test: founding-price Stripe link visible vs free-pilot signup only. Track pilot signups and checkout clicks (not completed paid conversions as a hard gate; do not place charges yourself). Tests. Open one PR if the split is not already in T-1216. Free only; no ads.',
        'Showing a $29/month founding price next to a free pilot gets more total signups (pilot + checkout click) than free-pilot-only',
        'Pilot signups and checkout clicks per unique /communities visitor',
        'the combined action rate is at least as high as free-pilot-only, and at least 1 checkout click or 3 pilot signups in 14 days, else the page is still ready with a baseline of 0',
    ))
    out.append(exp_task(
        1223, 'exp-vouch-demo-prefilled-handle',
        'Experiment: Vouch demo check page prefilled handle vs empty form',
        'rodneyg/vouch',
        'On the public check/demo page, add a 50/50 split: prefilled example handle vs empty form. Track form completions and successful checks. Tests. Open one PR (never merge).',
        'A prefilled example handle raises completed checks on the demo page versus an empty form',
        'Check completion rate (successful or attempted checks / demo page unique visitors)',
        'variant beats control by 20% relative with at least 200 visitors per arm',
    ))
    out.append(exp_task(
        1224, 'exp-safedose-pricing-annual-default',
        'Experiment: SafeDose pricing page monthly vs annual default highlighted',
        'rodneyg/SafeDose',
        'On the SafeDose pricing page, add a 50/50 split that highlights monthly vs annual as the default. Track plan-select clicks and checkout starts. Do not change prices and do not run ads. Tests. Open one PR (never merge).',
        'Highlighting annual as the default raises checkout starts without dropping total plan-select clicks',
        'Checkout-start rate and plan-select clicks per pricing-page visitor, plus share that picked annual',
        'checkout-start rate stays within 10% of control and annual share rises at least 15 points, with at least 200 visitors per arm, or ready with baseline if traffic is lower',
    ))
    out.append(exp_task(
        1225, 'exp-vouch-embed-snippet-placement',
        'Experiment: Vouch docs embed-snippet placement above vs below the fold',
        'rodneyg/vouch',
        'On the docs or /embed page, test placing the "embed in 10 lines" snippet above the fold vs below a longer intro. Track copy and snippet-copy events (or selection + copy). Tests. Open one PR (never merge).',
        'Putting the embed snippet above the fold raises copy events versus below a long intro',
        'Snippet copy events per unique docs/embed visitor',
        'variant beats control by 25% relative with at least 200 visitors per arm',
    ))
    out.append(exp_task(
        1226, 'exp-safedose-changelog-organic-visits',
        'Experiment: SafeDose changelog or latest-improvement post vs no post, organic visit lift',
        'rodneyg/SafeDose',
        'Ship a short public changelog or "latest scan improvement" post on the existing SafeDose site (no paid promotion, no new blog vendor). Compare organic visit and CTA counts for 7 days after publish vs the 7 days before, same weekday mix if possible. Open one PR for the post (never merge unless already the publishing path). Free only.',
        'A public changelog post raises organic visits and CTA clicks versus the prior week with no post',
        'Organic visits and primary CTA clicks in the 7 days after publish vs the prior 7 days',
        'visits or CTA clicks rise at least 20% week over week, or the post is live and a baseline is recorded if traffic is too low to call',
    ))
    out.append(exp_task(
        1227, 'exp-vouch-readme-install-badge',
        'Experiment: Vouch GitHub README install badge vs text-only CTA',
        'rodneyg/vouch',
        'On the GitHub README, add a 50/50 is not possible on a single README, so ship the badge variant (Chrome Web Store / install badge plus a text CTA) and compare referrer or documented UTM click-through from GitHub vs the previous text-only period. Record the previous README SHA as baseline. Open one PR (never merge). Free only.',
        'An install badge in the README gets more CWS clicks from GitHub referrers than the previous text-only CTA',
        'CWS clicks with a GitHub referrer or README UTM per week',
        'weekly GitHub-referred CWS clicks rise at least 20% vs the baseline week, or ready with a measured baseline of 0 if none exist',
    ))
    out.append(exp_task(
        1228, 'exp-safedose-web-scan-cta-prominence',
        'Experiment: SafeDose web scan CTA prominence on mobile web',
        'rodneyg/SafeDose',
        'On mobile web, test a more prominent scan CTA (sticky or above the fold) vs the current placement. 50/50 split, cookie-sticky. Track scan starts on mobile viewports. Tests. Open one PR (never merge).',
        'A more prominent mobile-web scan CTA raises scan starts on mobile viewports',
        'Scan-start rate on mobile viewports (starts / unique mobile visitors)',
        'variant beats control by 20% relative with at least 200 mobile visitors per arm',
    ))

    # System: 1229-1237 (9)
    out.append(sys_task(
        1229, 'system-restore-metamcp-gmail',
        'System: restore MetaMCP Gmail tools so send-queue outreach can reserve and send',
        'T-1120 finished BLOCKED because the specified MetaMCP endpoint did not expose Gmail tools, so outreach could not reserve or send. Restore or fix MetaMCP Gmail tool access on this Mini (config, auth, or endpoint wiring). Prove with evidence that a read-only Gmail method works and that `python3 ~/agent-queue/tools/send_queue.py check` can still run against the sent ledger. Do not send any email in this task. Write the exact endpoint, tool names, and a redacted probe log in evidence/. This unblocks T-1119..T-1124 style outreach on a later run.',
        playbook='send-queue.md',
    ))
    out.append(sys_task(
        1230, 'system-fix-apply-isolation-resume-dirs',
        'System: fix apply TASK template and runner docs so resume folders are never an isolation blocker',
        'T-1111 finished BLOCKED after treating creation of ~/agent-queue/resumes/<company>-<role-slug>/ as an isolation violation, even though TASK_RULES.md already allows that shared write. Fix the apply task template (and any prompt preamble headless.sh or tools/build_batch.py injects) so runners are told that this path is allowed. Add or update a test or a fixture lint if one exists. Copy any replaced tool to <tool>.bak-1120 first. Do not restage T-1111 here; this is the system fix so the next apply batch does not fail the same way.',
        playbook='job-sourcing.md',
    ))
    out.append(sys_task(
        1231, 'system-fix-hatch-runner-generic-receipt',
        'System: fix Hatch/older-posting submission runner and generic-receipt reconciliation',
        'T-1110 finished BLOCKED in part because the installed submission runner rejects an older Hatch posting and a generic Hatch receipt does not identify the role. Fix the runner or preflight so an older-but-still-live posting can be submitted or is routed to the screen backlog with a clear reason, and treat a generic company receipt as ambiguous (needs role-level reconciliation) rather than as proof of this requisition. Add a test or a recorded fixture. Copy any replaced tool to <tool>.bak-1120 first. Do not submit any application in this task.',
        playbook='playwright-flows.md',
    ))
    out.append(sys_task(
        1232, 'system-refresh-jobs-sheet-export',
        'System: refresh the Jobs Sheet export used by apply preflight',
        'The newest ~/agent-queue/verify/jobs-all*.csv is stale relative to the live Jobs Sheet (EXAMPLE_DOC_ID_01). Add or fix a model-free refresh command that writes a new dated jobs-all-*.csv from the live sheet, keeps previous exports, and documents the command in a short comment at the top of the script. Run it once and leave the new export in place. Do not edit Jobs rows except through pending-jobs-update.tsv if a bug forces a staging write (it should not). Evidence: the new file path, row count, and a freshness timestamp.',
        playbook='ledger-sync.md',
    ))
    out.append(sys_task(
        1233, 'system-fix-workable-submit-confirmation',
        'System: fix the Workable submit runner so confirmation is recorded only when the final request fires',
        'T-1107 notes that a Workable submit counts only with a confirmation page or receipt, and if the final request never fires the row must be skipped as unconfirmed and sent to the screen backlog. Inspect `~/playwright-flows/submit-workable.mjs`, add a reliable confirmation check, and write unconfirmed attempts to ~/agent-queue/handoffs/screen-apply-backlog-1120.tsv with reason `workable submit unconfirmed`. Add a test or a fixture if the flow test harness allows it. Copy any replaced file to <file>.bak-1120 first. Do not submit live applications in this task.',
        playbook='playwright-flows.md',
    ))
    out.append(sys_task(
        1234, 'system-auto-append-captcha-to-backlog',
        'System: auto-append captcha/login headless apply failures to the screen-apply backlog',
        'Headless apply jobs are still finishing without a consistent screen-backlog row when they hit captcha or login. Add or fix a small helper (and wire it into the apply runners or a documented one-liner in the apply template) that appends company, role, url, category, reason, and tailored_pdf to ~/agent-queue/handoffs/screen-apply-backlog-1120.tsv under flock. Tests for the helper. Copy replaced tools to <tool>.bak-1120 first. Do not submit applications.',
        playbook='job-sourcing.md',
    ))
    out.append(sys_task(
        1235, 'system-refresh-gmail-sent-index',
        'System: refresh gmail-sent-index.tsv used by send_queue.py and document the refresh command',
        'Make sure ~/agent-queue/gmail-sent-index.tsv can be refreshed on demand (and document the exact command) so send_queue.py duplicate checks stay current. Run the refresh once, record before/after row counts and the newest sent timestamp in evidence/, and do not send any email. If MetaMCP Gmail is still down, fix what you can in the refresh script and record the Gmail-access gap rather than pretending the index is current.',
        playbook='send-queue.md',
    ))
    out.append(sys_task(
        1236, 'system-apply-guard-ambiguous-receipts',
        'System: apply_guard should mark generic company receipts as ambiguous, not already-applied',
        'A generic receipt that names a company but not the role (see T-1110 Hatch) must not be treated as proof that this requisition was already submitted. Update `~/agent-queue/tools/apply_guard.py` (copy to apply_guard.py.bak-1120 first) so that case is `ambiguous` with a reconciliation row, and extend apply_guard_test.py. Run the tests. Do not submit applications.',
        playbook='job-sourcing.md',
    ))
    out.append(sys_task(
        1237, 'system-outcomes-result-drift-report',
        'System: compare dispatch/outcomes.tsv to each task RESULT.md and flag drift',
        'Write a model-free report (and a script under ~/agent-queue/tools/ if one does not already cover this; copy replaced tools to <tool>.bak-1120 first) that compares ~/agent-queue/dispatch/outcomes.tsv to each matching task folder\'s RESULT.md. Flag missing RESULT, status drift (outcomes SUCCESS vs RESULT FAILED or the reverse), SUCCESS with no proof artifact, and launched tasks with no RESULT after a timeout. Run it once over the T-1101..T-1155 range plus any other still-open Nov 20 tasks. Output report.tsv and evidence/. Do not change historical outcomes rows.',
        playbook='ledger-sync.md',
    ))

    # Obvious dups to be dropped after review (buffer examples, not for dispatch)
    out.append(pr_task(
        1238, 'safedose-npm-audit-fix-dup',
        'SafeDose: fix high/critical npm audit findings without breaking changes',
        'rodneyg/SafeDose',
        'Run `npm audit --omit=dev` and `npm audit`. Apply only non-breaking fixes. Record before/after counts in evidence/audit.txt. This seed is a known overlap with T-1140 and is here so review can cut it.',
    ))
    out.append(exp_task(
        1239, 'exp-vouch-landing-headline-ab-dup',
        'Experiment: Vouch landing headline A/B test',
        'rodneyg/vouch',
        'In rodneyg/vouch, add a tiny 50/50 split on the landing page with two headlines, and track a custom event on every Chrome Web Store link click with the variant. This seed is a known overlap with T-1148 and is here so review can cut it.',
        'A problem-first headline ("Know who actually wrote that HN comment") gets more Chrome Web Store clicks per visitor than the current headline',
        'CWS install-button click-through rate per variant (clicks / unique visitors)',
        'variant beats control by 20% relative with at least 300 visitors per arm',
        readout='2026-12-04',
    ))
    out.append(apply_task(
        1240, 'apply-src-workable-mobile-fs-dup',
        'Apply: source Workable for mobile/React Native/iOS and full-stack US-remote roles and submit up to 10',
        'Workable. Use the public Workable job search (jobs.workable.com API / apply.workable.com/<account> boards) for US remote roles. Preflight with `node ~/playwright-flows/inspect-workable.mjs` and submit with `node ~/playwright-flows/submit-workable.mjs` (playbook job-sourcing.md). Focus for this task: mobile/React Native/iOS and full-stack roles only. Target 10 submitted applications from at least 25 screened roles. This seed is a known overlap with T-1107 and is here so review can cut it.',
    ))
    return out


README = '''# next-queue

This is the in-progress next Mini batch. It is staged here so work can start
as soon as the current batch is sent, and so an official check can review and
cut before anything is dispatched.

Do not copy these folders into ready/ or launch them with dispatch_pass.py
until an official check (user-triggered or scheduled) has reviewed the previous
batch and promoted what remains.

## Standing cycle (Nov 20, 2026, 8:16 AM ET; oversize amendment 8:18 AM ET)

1. Build this queue oversized (about 65-70 real tasks) as soon as a batch is
   sent to the Mini. Do not idle. The buffer is built in from the start,
   because about 30-40% of items are expected to be cut at review. After those
   cuts, at least 40 tasks should still remain. Do not wait to find
   replacements after cuts happen.
2. Execute the current batch (existing ready/ and dispatch flow).
3. At each official check, review the previous batch with
   `python3 ~/agent-queue/review_batch.py`
   (failed, fixed, succeeded, and which staged items look obsolete).
4. Cut items that no longer make sense:
   `python3 ~/agent-queue/drop_item.py <task_id> "<reason>" [--evidence PATH]`
   Every drop is moved to `dropped/` (never deleted) and appended to
   `DROPPED.md` with the ET timestamp, task id, title, reason, and evidence
   pointer. `review_batch.py` prints the post-cut count and warns if it drops
   below 40.
5. After promotion, immediately start building the next oversized queue here
   again.

Codified in `~/agent-queue/TASK_RULES.md`.

## Layout

- `T-<id>-<slug>/` staged task folders in the existing task format (TASK.md,
  APPROVED, LANE, VERIFY.sh, and the usual metadata). They stay here until
  promotion.
- `dropped/` tasks removed during review.
- `DROPPED.md` append-only log of those removals.
- `PREVIOUS_BATCH` the previous sent batch id range, for `review_batch.py`.
- `MANIFEST.tsv` id, category, slug, title, lane for the seeded set.

## Rules for what belongs here

Real actions only: applications (spread mobile / AI engineer / full-stack;
never Company-11, Company-08, Company-01, Company-02, Company-03, Company-04), Vouch and
SafeDose build/test/fix work, free experiments with a hypothesis and a metric,
and system fixes. No filler docs, no interview prep, no due dates, no paid
items.
'''

PREVIOUS = '''# Previous Mini batch that this next-queue was built after.
# Used by review_batch.py when --start/--end are not passed.
start=T-1101
end=T-1155
sent_at=2026-11-20 08:09 ET
source=staging-1120c
note=T-1170 already existed, so this next-queue starts at T-1171.
'''

DROPPED_HEADER = '''# Dropped next-queue items (append-only)

Every removal from next-queue is logged here. Items are moved to
next-queue/dropped/, never deleted.

'''


def main() -> int:
    existing = []
    if NEXT.is_dir():
        existing = [
            p for p in NEXT.iterdir()
            if p.is_dir() and p.name != 'dropped' and p.name.startswith('T-')
        ]
    if existing:
        raise SystemExit(
            f'refusing to seed: {len(existing)} task folders already in {NEXT}. '
            'Drop or promote them first.'
        )
    NEXT.mkdir(parents=True, exist_ok=True)
    (NEXT / 'dropped').mkdir(exist_ok=True)
    write_text(NEXT / 'README.md', README)
    if not (NEXT / 'DROPPED.md').exists():
        write_text(NEXT / 'DROPPED.md', DROPPED_HEADER)
    write_text(NEXT / 'PREVIOUS_BATCH', PREVIOUS)

    specs = tasks()
    if not (65 <= len(specs) <= 70):
        raise SystemExit(f'oversize target is 65-70, got {len(specs)} specs')
    # Assign fresh IDs from the Mini-wide allocator so hardcoded seeds cannot
    # collide with ~/T-*, ready/, launched, outcomes, Board snapshots, or pids.
    taken = used_task_ids()
    fresh = allocate_task_ids(len(specs), used=taken)
    mapping = {spec['id']: f'T-{number}' for spec, number in zip(specs, fresh)}
    for spec in specs:
        old_id = spec['id']
        spec['id'] = mapping[old_id]
        body = spec.get('body') or ''
        for prev, now in mapping.items():
            if prev != now:
                body = body.replace(prev, now)
        spec['body'] = body
    ids = [s['id'] for s in specs]
    if len(ids) != len(set(ids)):
        raise SystemExit('duplicate ids in seed list')
    print('ALLOCATED', ids[0], '..', ids[-1], f'({len(ids)} ids)')

    runtimes = runtime_calibration(ROOT)
    manifest_rows = []
    for spec in specs:
        folder = write_task(spec, runtimes, NEXT)
        manifest_rows.append((spec['id'], spec['category'], spec['slug'], spec['title'], spec['lane'], folder.name))
        print(f"WROTE {folder.name}")

    man = NEXT / 'MANIFEST.tsv'
    with man.open('w', encoding='utf-8', newline='') as fh:
        w = csv.writer(fh, delimiter='\t')
        w.writerow(('id', 'category', 'slug', 'title', 'lane', 'folder'))
        w.writerows(manifest_rows)

    counts = {}
    for row in manifest_rows:
        counts[row[1]] = counts.get(row[1], 0) + 1
    print(f'SEEDED {len(manifest_rows)} tasks in {NEXT}')
    for k in sorted(counts):
        print(f'  {k}: {counts[k]}')
    return 0


def self_test() -> None:
    with tempfile.TemporaryDirectory(prefix='seed-estimates-', dir=Path.cwd()) as temporary:
        destination = Path(temporary)
        runtimes = {('headless', 'system'): [3, 8], ('cloud', 'build'): [16, 21]}
        system = sys_task(1001, 'system-fixture', 'System fixture', 'Run a fixture.')
        build = pr_task(1002, 'vouch-fixture', 'Build fixture', 'rodneyg/vouch', 'Run a fixture.')
        screen = apply_task(1003, 'apply-fixture', 'Screen fixture', 'Fixture', lane='screen')
        for spec, expected in ((system, 15), (build, 19), (screen, 30)):
            folder = write_task(spec, runtimes, destination)
            assert (folder / 'ESTIMATE_MIN').read_text().strip() == str(expected)
            assert (folder / 'CATEGORY').read_text().strip() == spec['category']
    print('PASS: seeded estimates use the minimum, category median, and no-history default')


if __name__ == '__main__':
    if sys.argv[1:] == ['--self-test']:
        self_test()
    else:
        sys.exit(main())
