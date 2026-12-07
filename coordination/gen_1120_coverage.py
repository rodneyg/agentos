#!/usr/bin/env python3
"""Stage overlapping coverage tasks for Nov 20 strict wall-clock hours (Rodney 10:36 AM ET)."""
from __future__ import annotations
import json, os, re, shutil, sys
from pathlib import Path

Q = Path.home() / "agent-queue"
R = Q / "ready"
SYS_T = next(R.glob("T-1340-*"))
CLOUD_T = next(R.glob("T-1206-*"))
APPLY_T = next(R.glob("T-1342-*"))
APPROVER = (
    "Approved by: Example Owner (voice call Nov 20 10:36 AM ET: raise today strict "
    "wall-clock successful hours; add overlapping coverage work without asking)"
)
APPROVED_AT = "Approved at: 2026-11-20 10:50"
BOARD_SHEET = "EXAMPLE_DOC_ID_08"
EXCL = (
    "Skip: intro video required, active-interview companies (Company-11, Company-08, Company-01, Company-02, "
    "Company-03, Company-04), Rodney's past employers (~/agent-queue/candidate/base.txt), roles "
    "already submitted (Jobs Sheet export + Gmail receipts since Nov 1), onsite/hybrid-only. "
    "Never disclose the LLC or side products. No interview prep. Never contact people at "
    "Rodney's past employers. No purchases. No new sends except existing standing rules."
)
PRFMT = (
    "Every PR body you create or edit must use the mandatory 5-part PR format (Screenshots, "
    "Recordings, What changed, Before / After, Alignment) and pass "
    "`gh pr view <n> -R <repo> --json body -q .body | python3 ~/agent-queue/tools/pr_body_check.py`. "
)
NOMERGE = (
    "Never run `gh pr merge` (merging belongs to the scheduled merge tasks T-907..T-914 at "
    "9:05 PM ET). Never use --auto. "
)
CLOUD_EXTRA = (
    " Use an existing clone if present or a fresh clone under this folder, branch from current "
    "main (`t-{slug}`), keep the diff small, add or update tests, run lint, typecheck, tests and "
    "the web (or package) build, then push the branch and open ONE PR with `gh pr create`. "
    + PRFMT + NOMERGE +
    "Do not touch .github/workflows release/tag files or rollback scripts. If already fixed on "
    "main, write pr.tsv status already-done with the commit as evidence. Output pr.tsv "
    "(pr_url, status, evidence)."
)
APPLY_COMMON = (
    "Work ONE ROLE AT A TIME: for each role run `python3 ~/agent-queue/tools/apply_guard.py "
    "\"<company>\" \"<role>\"` first, reserve with `mkdir ~/agent-queue/apply-locks/<company-slug>` "
    "(OWNER = this task ID), tailor the resume per playbooks/resume-tailoring.md, "
    "`python3 ~/agent-queue/tools/resume_lint.py` must exit 0, then submit headless with "
    "~/playwright-flows runners when the preflight shows no captcha. A role that needs real "
    "Chrome is appended to ~/agent-queue/handoffs/screen-apply-backlog-1120.tsv under flock "
    "(company, role, url, category, reason, tailored_pdf) and recorded skipped `routed to screen "
    "backlog`. Target: up to 6 submitted, quality over count. Standing apply answers: "
    "~/agent-queue/application_answers.md. " + EXCL +
    " Success = confirmation screenshot evidence/<company>-<role-slug>-confirmation.png and/or "
    "Gmail receipt id. Output apply.tsv (company, role, url, category, submitted, proof, status, "
    "reason) and run `python3 ~/agent-queue/tools/verify_external.py apply.tsv`. Stage applied "
    "rows in pending-jobs-update.tsv. Exclude anything already in ready/ or running apply tasks "
    "(check apply-locks/ and ~/T-*/apply.tsv and this morning's T-1353..T-1355 source tasks)."
)

def issue_body(repo, number, title, slice_):
    return (
        f"Implement GitHub issue #{number} in {repo} ({title}) as the smallest useful first slice: "
        f"{slice_} Read the issue and current main before coding. Reuse existing components; do not "
        f"duplicate work already in ready/ or live tasks (grep ready/*/TASK.md and ~/T-*/TASK.md "
        f"plus headless/ and cloud/ pid files). Do not invent prices or medical claims. "
        f"Issue: https://github.com/{repo}/issues/{number}."
    )

def tests_body(repo, area, details):
    return (
        f"Add or extend unit tests in {repo} for {area}. {details} Use an existing test runner in "
        f"the repo. Do not change production behavior unless a test exposes a real bug; if you fix "
        f"a bug keep the diff small and document it. Skip if an already-open or live task owns this "
        f"exact area (record already-done with evidence). "
        f"Do not use the reserved slugs/tasks for a full-repo regression sweep."
    )

def report_body(details, outfile="report.tsv"):
    return (
        f"{details} Read-only except for files you create under this task folder (and "
        f"{outfile} / evidence/). Do not edit watchdog.sh, dispatch_pass.py, headless.sh, cloud.sh, "
        f"screen.sh, TASK_RULES.md, meeting_guard.sh, MEETINGS.tsv, pause.sh, autopause.sh or "
        f"resume.sh. Do not send messages, do not purchase anything, do not print secrets. "
        f"Output {outfile} with a clear header row and evidence files. Success is a complete, "
        f"sourced report even if the finding is 'nothing found'."
    )

def apply_wave(since, label):
    return (
        f"Fresh application wave ({label}): find US-remote mobile/React Native/iOS, full-stack, "
        f"AI engineer and backend roles POSTED OR UPDATED SINCE {since} ET today on Ashby, Lever "
        f"and Greenhouse public boards (APIs and ~/agent-queue/staging-1120c cursors), excluding "
        f"sources already claimed by a live or ready apply-src task. " + APPLY_COMMON
    )

# kind: sys | cloud | apply
# Each tuple: slug, title, lane, not_before, kind, playbook, repo, model, effort, area, body
TASKS = [
# Midday thin coverage (keep 2-3 lanes busy until Company-08 pause)
("safedose-issue-372-ping-endpoint","SafeDose #372: add a simple /ping JSON 200 endpoint","cloud","2026-11-20 11:22","cloud","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","high","SafeDose",
 issue_body("rodneyg/SafeDose",372,"Add a simple /ping endpoint that returns a 200 response with a JSON message",
            "add `/ping` (or the repo's existing API style equivalent) that returns HTTP 200 and a small JSON body, plus a test. This is for deployment verification.")),
("open-items-older-48h-resurface","Resurface Open Items older than 48 hours from Board and outcomes","headless","2026-11-20 11:26","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("Build a dated inventory of open items older than 48 hours (ET) from the Agent Task Board export if present, pending-board-update.tsv, outcomes.tsv, needs-rodney.tsv, and ready/ folders with no RESULT.md whose NOT_BEFORE or mtime is older than 48h. Flag anything that should be on the Open Items tab. Do not change Board rows except by staging pending-board-update.tsv corrections.")),
("safedose-issue-386-jsdoc-subscription","SafeDose #386: JSDoc on the subscription hook","cloud","2026-11-20 11:34","cloud","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","medium","SafeDose",
 issue_body("rodneyg/SafeDose",386,"Add JSDoc documentation to subscription hook","add complete JSDoc to the subscription hook only, with a tiny test or typecheck if one already exists for that file.")),
("queue-disk-usage-report","Report Mini queue disk usage and safe prune candidates","headless","2026-11-20 11:38","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("The Data volume had about 3.9 GiB free at 10:42 AM ET. Measure current free space and usage by top folders under ~/agent-queue (ready, completed, tickets, msgs-*, staging-*, home ~/T-* leftovers). Recommend safe prunes (old completed logs, stale staging) but DO NOT delete anything. Write sizes in report.tsv (path, size_mib, recommend, reason).")),
("safedose-issue-382-jsdoc-scan-hook","SafeDose #382: JSDoc on the scan hook","cloud","2026-11-20 11:44","cloud","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","medium","SafeDose",
 issue_body("rodneyg/SafeDose",382,"Add JSDoc documentation to scan hook","add complete JSDoc to the scan hook only, plus a typecheck or existing test run.")),
("opportunities-seen-quality-report","Audit opportunities-seen.tsv for dupes and gaps","headless","2026-11-20 11:48","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("Audit ~/agent-queue/opportunities-seen.tsv (and today's OS- sweep folder if present) for duplicate keys, missing fields, and items not copied to needs-rodney.tsv. Do not send outreach. Write report.tsv (key, issue, action).")),
("safedose-issue-380-jsdoc-useauth","SafeDose #380: JSDoc on useAuth","cloud","2026-11-20 11:54","cloud","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","medium","SafeDose",
 issue_body("rodneyg/SafeDose",380,"Add JSDoc to useAuth hook for better documentation","add complete JSDoc to useAuth only.")),
("apply-locks-stale-audit","Audit stale apply-locks and name the owners","headless","2026-11-20 11:58","sys","ledger-sync.md","","gpt-6.1-terra","medium","Jobs",
 report_body("List ~/agent-queue/apply-locks/*, check OWNER files and whether the owning task is still live (pid) or has RESULT.md. Flag locks older than 3 hours with no live owner. Do not remove locks. Write report.tsv (lock, owner, age_h, live, recommendation).")),
("safedose-issue-378-jsdoc-hooks-micro","SafeDose #378: micro JSDoc pass on hooks","cloud","2026-11-20 12:04","cloud","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","medium","SafeDose",
 issue_body("rodneyg/SafeDose",378,"Micro: Enhance hook documentation with JSDoc","add missing JSDoc on hooks not already covered by issues #386, #382 and #380 (skip those files if sister tasks already landed). Keep the diff documentation-only.")),
("screen-backlog-age-report","Age and quality report for the screen apply backlog","headless","2026-11-20 12:08","sys","ledger-sync.md","","gpt-6.1-terra","medium","Jobs",
 report_body("Read ~/agent-queue/handoffs/screen-apply-backlog-1120.tsv (and any preflighted sibling) under flock and report row counts, ages, missing PDFs, duplicate companies, and excluded-company slips. Do not submit and do not edit the backlog (T-1344 will preflight it at 3:10 PM). Write report.tsv.")),
("safedose-issue-384-docs-report","SafeDose #384: write docs/SAFE_DOSE_REPORT.md first slice","cloud","2026-11-20 12:20","cloud","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","medium","SafeDose",
 issue_body("rodneyg/SafeDose",384,"Produce docs/SAFE_DOSE_REPORT.md (CV pipeline, guardrails, boundaries, revenue)",
            "write a first-slice docs/SAFE_DOSE_REPORT.md sourced only from the current repo (pipeline, guardrails, boundaries, existing prices). Do not invent revenue numbers or medical claims. Open one docs PR.")),
("events-log-ineligible-patterns","Summarize today's dispatch-ineligible and lint-failed events","headless","2026-11-20 12:25","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("Parse ~/agent-queue/events.log for 2026-11-20 dispatch-ineligible, dispatch-lint-failed, dispatch-refill-needed and watchdog skip lines. Group by reason and task. Write report.tsv (reason, count, example_tasks, first_et, last_et).")),
("screenhawk-issue-8-glass-button","ScreenHawk #8: first slice of a see-through glass button","cloud","2026-11-20 12:35","cloud","pr-refresh.md","rodneyg/ScreenHawk","gpt-6.2-sol","high","ScreenHawk",
 issue_body("rodneyg/ScreenHawk",8,"Make the button more like glass that you can see through, right now it's too distracting",
            "reduce visual weight of the main overlay button (higher transparency / glass style) without breaking click targets, and add or update a style/component test.")),
("needs-rodney-aging-report","Age and dedupe needs-rodney.tsv","headless","2026-11-20 12:40","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("Audit ~/agent-queue/needs-rodney.tsv: age, duplicates, already-sent items, and anything for excluded companies (Company-11, Company-08, Company-01, Company-02, Company-03, Company-04) that should not be waiting. Do not send. Write report.tsv.")),
("screenhawk-issue-6-form-fill-slice","ScreenHawk #6: smallest GPT form-fill hook slice","cloud","2026-11-20 12:50","cloud","pr-refresh.md","rodneyg/ScreenHawk","gpt-6.2-sol","high","ScreenHawk",
 issue_body("rodneyg/ScreenHawk",6,"I want the ability to easily ask GPT to fill in a form",
            "add the smallest hook or menu action that can pass the current form context to the existing model path (or a clearly stubbed path with tests) without sending secrets or auto-submitting a form.")),
("jobs-sheet-source-mix-today","Jobs Sheet: today's source mix and counts (not reply rates)","headless","2026-11-20 12:55","sys","ledger-sync.md","","gpt-6.1-terra","medium","Jobs",
 report_body("From the newest Jobs Sheet export on the Mini, count today's (Nov 20 ET) rows by source and status only. Do not compute a reply-rate analysis (that slug is reserved). Write report.tsv (source, status, count).")),
("screenhawk-issue-4-history-slice","ScreenHawk #4: first slice of interaction history storage","cloud","2026-11-20 13:00","cloud","pr-refresh.md","rodneyg/ScreenHawk","gpt-6.2-sol","high","ScreenHawk",
 issue_body("rodneyg/ScreenHawk",4,"Build Interaction History Storage & Viewer",
            "add the smallest persisted history record (one event type, local storage or existing db) plus a minimal viewer list and tests. No cloud sync, no secrets in logs.")),
("hn-whoishiring-nov-extract","Extract November Who's Hiring mobile/AI/full-stack roles (list only)","headless","2026-11-20 13:05","sys","job-sourcing.md","","gpt-6.1-terra","medium","Jobs",
 report_body("Find the current November HN Who's Hiring thread (public) and extract US-remote mobile/React Native/iOS, full-stack, AI engineer and backend roles into report.tsv (company, role, url, location, notes). List only: do not apply, do not send, skip excluded companies and past employers. Dedup against Jobs Sheet export and ready apply.tsv files.")),
("safedose-tests-subscription-hook","SafeDose: unit tests for the subscription hook","cloud","2026-11-20 13:10","cloud","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","high","SafeDose",
 tests_body("rodneyg/SafeDose","the subscription hook","Cover plan state, upgrade path to the EXISTING paid plan (do not invent prices), and error/empty cases.")),
("application-answers-gap-report","Find apply failures caused by missing standing answers","headless","2026-11-20 13:15","sys","ledger-sync.md","","gpt-6.1-terra","medium","Jobs",
 report_body("Compare today's BLOCKED or skipped apply results (RESULT.md, apply.tsv under ~/T-* and ready/) against ~/agent-queue/application_answers.md. List questions or fields that blocked a submit and are not in the standing answers file. Do not edit application_answers.md; put proposed additions in report.tsv only.")),
# Between Company-08 and Company-03 (14:05-14:20)
("safedose-tests-auth-hook","SafeDose: unit tests for useAuth","cloud","2026-11-20 14:08","cloud","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","high","SafeDose",
 tests_body("rodneyg/SafeDose","useAuth","Cover signed-in, signed-out, token expiry and error paths that already exist in the hook.")),
("pause-windows-meetings-check","Read-only check that PAUSE_WINDOWS matches MEETINGS.tsv today","headless","2026-11-20 14:12","sys","ledger-sync.md","","gpt-6.1-terra","low","Ops",
 report_body("Compare ~/agent-queue/PAUSE_WINDOWS, MEETINGS.tsv and today's calendar-derived pause windows (Company-08 1:20-2:05, Company-03 2:20-3:05 ET, including the guard's start-10 / end+5). Report mismatches only. Do not edit those files.")),
# Evening aggressive coverage
("safedose-issue-370-roadmap-slice","SafeDose #370: first-slice product roadmap doc from open issues","cloud","2026-11-20 15:06","cloud","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","medium","SafeDose",
 issue_body("rodneyg/SafeDose",370,"Comprehensive Product Roadmap, Feature Evaluation, and Compliance Planning",
            "write a concise docs/ROADMAP.md first slice sourced from currently open GitHub issues and existing docs. No invented timelines, legal claims, or prices.")),
("safedose-issue-393-rec-engine-slice","SafeDose #393: smallest recommendation-engine interface slice","cloud","2026-11-20 15:18","cloud","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","high","SafeDose",
 issue_body("rodneyg/SafeDose",393,"Implement AI-Driven Personalized Dosage Recommendation Engine for SafeDose",
            "add a narrow, well-tested interface or stub (input: existing user protocol + dose log shape; output: a clearly non-prescriptive suggestion type) plus tests. Do not invent medical advice, doses, or prices. Keep it behind a flag if one exists.")),
("product-hunt-screenhawk-research","Product Hunt launch research for ScreenHawk (rules, category, comps)","headless","2026-11-20 15:22","sys","ledger-sync.md","","gpt-6.1-terra","medium","ScreenHawk",
 report_body("Research how to launch ScreenHawk on Product Hunt: current official rules, best-fit category, recent similar hunter products, and a one-page launch checklist. Public sources only. No account creation, no posting, no comments. Write report.tsv (topic, finding, source_url) and a short LAUNCH.md in this folder.")),
("safedose-tests-timezone-dose-logs","SafeDose: timezone and DST tests for dose logs","cloud","2026-11-20 15:26","cloud","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","high","SafeDose",
 tests_body("rodneyg/SafeDose","dose log timezone and DST handling","Add tests around date boundaries, America/Detroit offsets, and DST transitions using the existing log model.")),
("product-hunt-vouch-research","Product Hunt listing research for Vouch","headless","2026-11-20 15:33","sys","ledger-sync.md","","gpt-6.1-terra","medium","Vouch",
 report_body("Research Product Hunt for Vouch (browser extension / reputation): category fit, similar extensions already listed, and listing assets Vouch still needs. Public sources only. No posting. Write report.tsv and a short LAUNCH.md in this folder.")),
("safedose-tests-protocol-translator","SafeDose: tests for protocol start-day translator","cloud","2026-11-20 15:37","cloud","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","high","SafeDose",
 tests_body("rodneyg/SafeDose","the protocol start-day / dose translator","Coordinate with T-1207 (#368 scheduler): test the translator, do not re-implement the scheduler. If T-1207 already added tests, extend gaps only or mark already-done.")),
("product-hunt-safedose-research","Product Hunt launch research for SafeDose","headless","2026-11-20 15:41","sys","ledger-sync.md","","gpt-6.1-terra","medium","SafeDose",
 report_body("Research Product Hunt for SafeDose: category, health-product rules or restrictions, similar products, and a checklist of assets already on the site vs still needed. Public sources only. No posting. Write report.tsv and a short LAUNCH.md in this folder.")),
("vouch-tests-handle-validation","Vouch: unit tests for handle validation","cloud","2026-11-20 15:48","cloud","pr-refresh.md","rodneyg/vouch","gpt-6.2-sol","high","Vouch",
 tests_body("rodneyg/vouch","profile/handle validation","Cover valid, invalid, reserved and collision cases without hitting live network.")),
("open-pr-merge-risk-safedose","SafeDose open PR conflict and merge-risk report (no merges)","headless","2026-11-20 15:52","sys","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","medium","SafeDose",
 report_body("List open PRs on rodneyg/SafeDose (`gh pr list` / `gh pr view`). For each, record mergeable state, failing checks, body vs pr_body_check.py, and overlap with the 9:05 PM merge set (#485 #486 #487). Do not merge, push, or edit PRs. Write report.tsv (pr, title, mergeable, checks, body_ok, risk, notes).")),
("vouch-tests-embed-snippet","Vouch: unit tests for the embed snippet","cloud","2026-11-20 15:56","cloud","pr-refresh.md","rodneyg/vouch","gpt-6.2-sol","high","Vouch",
 tests_body("rodneyg/vouch","the embed snippet builder/renderer","Test snippet generation and escaping. This is not the T-1225 placement experiment.")),
("open-pr-merge-risk-vouch","Vouch open PR conflict and merge-risk report (no merges)","headless","2026-11-20 16:00","sys","pr-refresh.md","rodneyg/vouch","gpt-6.2-sol","medium","Vouch",
 report_body("List open PRs on rodneyg/vouch. For each, record mergeable state, failing checks, body vs pr_body_check.py, and overlap with the 9:25 PM merge set (#67 #68). Do not merge, push, or edit PRs. Write report.tsv (pr, title, mergeable, checks, body_ok, risk, notes).")),
("vouch-tests-content-script-messages","Vouch: tests for content-script messages","cloud","2026-11-20 16:04","cloud","pr-refresh.md","rodneyg/vouch","gpt-6.2-sol","high","Vouch",
 tests_body("rodneyg/vouch","content-script / background message passing","Cover happy path, malformed messages and unknown types, without a live browser if a unit harness exists.")),
("tools-self-test-suite","Run agent-queue tool --self-test scripts and report failures","headless","2026-11-20 16:08","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("Run `--self-test` or `-h` plus any documented self-test on tools under ~/agent-queue/tools that support it (stage_lint.py, task_ids.py, hours_today.py if applicable, apply_guard_test.py, pr_body_check.py, resume_lint.py, board_reconcile.py). Do not edit the tools except by writing a proposed patch file in this folder. Never edit dispatch_pass.py or watchdog.sh. Write report.tsv (tool, command, exit, status, notes).")),
("vouch-tests-options-page","Vouch: unit tests for the options/settings page","cloud","2026-11-20 16:18","cloud","pr-refresh.md","rodneyg/vouch","gpt-6.2-sol","high","Vouch",
 tests_body("rodneyg/vouch","the options or settings page helpers","Cover load, save, validation and default values.")),
("completed-result-status-distribution","Today's RESULT.md status distribution and duration","headless","2026-11-20 16:22","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("From today's finished tasks (outcomes.tsv, screen.log/cloud.log/bp.log, RESULT.md), count SUCCESS/BLOCKED/FAILED/MISSING and median duration by lane and playbook. Write report.tsv. Do not change results.")),
("screenhawk-tests-overlay-button","ScreenHawk: tests for the overlay button","cloud","2026-11-20 16:33","cloud","pr-refresh.md","rodneyg/ScreenHawk","gpt-6.2-sol","high","ScreenHawk",
 tests_body("rodneyg/ScreenHawk","the overlay button component","Cover render, click target, and visibility. Coordinate with the #8 glass-button task: add tests here, do not restyle if that task already will.")),
("drop-log-analysis-1120","Analyze today's queue drop log and dropped next-queue items","headless","2026-11-20 16:37","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("Read ~/agent-queue/next-queue/DROPPED.md, next-queue/dropped/ and any drop logs. Summarize why items were dropped today or recently and whether any high-value item should be restaged (propose only, do not restage). Write report.tsv.")),
("safedose-tests-scan-persistence","SafeDose: tests for scan result persistence","cloud","2026-11-20 16:53","cloud","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","high","SafeDose",
 tests_body("rodneyg/SafeDose","scan result persistence","Cover save, reload, missing record and malformed payload cases.")),
("playbook-task-rules-drift","Report drift between playbooks and TASK_RULES (read-only)","headless","2026-11-20 16:49","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("Compare standing rules in ~/agent-queue/TASK_RULES.md with playbooks under ~/agent-queue/playbooks (sends, excluded companies, PR format, merge ban). List drifted or stale playbook lines. Do not edit TASK_RULES.md or playbooks; put proposed wording in report.tsv only.")),
("queue-ready-lint-audit","Run stage_lint on remaining ready/ folders and report failures","headless","2026-11-20 16:57","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("Run `python3 ~/agent-queue/tools/stage_lint.py <folder>` on every remaining ~/agent-queue/ready/* directory. Write report.tsv (folder, issues, status). Do not mass-edit failing folders; for each failure, describe the smallest fix in the notes column.")),
("watchdog-60s-interval-verify","Verify the watchdog launchd interval is 60s and passes are healthy","headless","2026-11-20 17:04","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("Confirm `launchctl print gui/$UID/com.exampleowner.agentqueue.watchdog` shows run interval 60 seconds, that ~/Library/LaunchAgents/com.exampleowner.agentqueue.watchdog.plist StartInterval is 60, and that events.log after 10:50 AM ET shows passes about every 60s without a pile-up of 'already running' skips. Do not change the plist. Write report.tsv (check, expected, actual, status).")),
("gmail-receipt-vs-apply-coverage","Coverage of apply.tsv rows vs Gmail receipts today","headless","2026-11-20 17:19","sys","ledger-sync.md","","gpt-6.1-terra","medium","Jobs",
 report_body("Compare today's applied rows in apply.tsv files and pending-jobs-update.tsv with any local Gmail sent index or receipt files on the Mini (do not send mail). Report applied-without-receipt and receipt-without-row. Write report.tsv.")),
("screenhawk-repo-test-inventory","ScreenHawk: inventory existing tests vs missing areas (report only)","headless","2026-11-20 17:22","sys","pr-refresh.md","rodneyg/ScreenHawk","gpt-6.2-sol","medium","ScreenHawk",
 report_body("Clone or use an existing ScreenHawk checkout read-only and inventory test files vs major components (overlay, capture, history, form fill). This is a report, not a full-repo regression sweep (that slug is reserved). Write report.tsv (area, tests_found, gap). Do not open a PR unless you only add the inventory markdown in this task folder.")),
("outcomes-playbook-success-rates","Today's success rates by playbook and lane","headless","2026-11-20 17:34","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("From today's outcomes and RESULT.md files, compute success/blocked/failed counts and median minutes by playbook and lane. Write report.tsv. Do not change outcomes.")),
("headless-guard-activity-report","Report what headless_guard generated or skipped today","headless","2026-11-20 17:37","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("Read events.log and any headless_guard state file under ~/agent-queue/dispatch or tools for 2026-11-20. List generated folders, promoted items, skipped duplicates, and remaining gaps. Do not edit headless_guard.py or dispatch_pass.py. Write report.tsv.")),
("apply-fresh-wave-1752","Apply: fresh roles posted since 2 PM ET (mid-evening wave)","headless","2026-11-20 17:52","apply","job-sourcing.md","","gpt-6.1-terra","medium","Jobs",
 apply_wave("14:00","5:52 PM")),
("open-pr-body-failures","List open Vouch and SafeDose PRs whose bodies fail pr_body_check (report)","headless","2026-11-20 17:53","sys","pr-refresh.md","","gpt-6.2-sol","medium","Vouch/SafeDose",
 report_body("For every open PR on rodneyg/vouch and rodneyg/SafeDose, run the body through python3 ~/agent-queue/tools/pr_body_check.py. Report failures only, with the first failing rule. Do not edit PR bodies (the PR sweep tasks fix them). Write report.tsv (repo, pr, ok, first_error).")),
("stale-pid-clean-report","Run a dry inventory of stale pid files (no kills except the existing tool's safe path)","headless","2026-11-20 18:04","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("Read ~/agent-queue/tools/clean_stale_pids.py help/source and inventory pid files under headless/, cloud/, browser-parallel/ and screen.lock. Report stale vs live. If the tool supports a dry-run, use it. Do not kill live jobs, do not touch stripe-helper tmux or Luma Chrome. Write report.tsv.")),
("safedose-changelog-vs-prs","SafeDose changelog vs open/merged PRs today (report)","headless","2026-11-20 18:22","sys","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","medium","SafeDose",
 report_body("Compare SafeDose CHANGELOG or release notes (if present) with PRs merged or still open today. List missing changelog entries. Do not edit the changelog or merge. Write report.tsv.")),
("vouch-changelog-vs-prs","Vouch changelog vs open/merged PRs today (report)","headless","2026-11-20 18:28","sys","pr-refresh.md","rodneyg/vouch","gpt-6.2-sol","medium","Vouch",
 report_body("Compare Vouch CHANGELOG or release notes (if present) with PRs merged or still open today. List missing changelog entries. Do not edit or merge. Write report.tsv.")),
("next-queue-dropped-patterns","Summarize next-queue dropped-item patterns","headless","2026-11-20 18:34","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("Read ~/agent-queue/next-queue/README.md, DROPPED.md, MANIFEST.tsv and dropped/. Group drop reasons and list any item that still looks like high-success work for tonight (propose only). Write report.tsv.")),
("apply-fresh-wave-1852","Apply: fresh roles posted since 3 PM ET (evening wave)","headless","2026-11-20 18:52","apply","job-sourcing.md","","gpt-6.1-terra","medium","Jobs",
 apply_wave("15:00","6:52 PM")),
("flywheel-status-fw1-fw3","Status snapshot of FW-1, FW-2 and FW-3 flywheels","headless","2026-11-20 19:08","sys","ledger-sync.md","","gpt-6.1-terra","medium","Jobs",
 report_body("Read ~/agent-queue/flywheels/ and today's related apply/result files. Report whether FW-1 greenhouse, FW-2 ashby/dots and FW-3 inbound replies ran today, last output, and blockers. Do not start sends. Write report.tsv (flywheel, last_run, status, blocker, notes).")),
("board-in-progress-stale","Find Board In-progress rows with no live Mini job","headless","2026-11-20 19:32","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("If a Board export exists (monitor-*/board-*.json or board-export.tsv), list In progress rows whose task has no live pid and no fresh RESULT.md in the last 3 hours. Stage corrections only in pending-board-update.tsv. Write report.tsv.")),
("events-dispatch-refill-log","Chart today's eligible_ready vs refill-needed events","headless","2026-11-20 19:52","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("From events.log today, extract dispatch-capacity and dispatch-refill-needed lines (eligible_ready, cap, live). Write report.tsv (time, live, cap, eligible, refill) and note any stretch where eligible was 0 while slots were free.")),
("apply-fresh-wave-2008","Apply: fresh roles posted since 5 PM ET (late wave)","headless","2026-11-20 20:08","apply","job-sourcing.md","","gpt-6.1-terra","medium","Jobs",
 apply_wave("17:00","8:08 PM")),
("queue-overnight-coverage-plan","Write a short overnight coverage plan from remaining ready work","headless","2026-11-20 21:28","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("List remaining ready/ work after 9:30 PM ET (NOT_BEFORE, lane, estimate) and whether it covers 9:30 PM to midnight and after midnight tonight. Propose (do not stage) any extra tasks if coverage is thin after midnight. Include hours_today.py output. Write report.tsv and PLAN.md in this folder.")),
("vouch-open-issues-empty-check","Confirm Vouch has no open issues and list untracked follow-ups from PRs","headless","2026-11-20 21:32","sys","pr-refresh.md","rodneyg/vouch","gpt-6.2-sol","medium","Vouch",
 report_body("Confirm `gh issue list -R rodneyg/vouch --state open` is empty (or list any new ones). From recent PR titles, note follow-up work that is not already a ready/ or live task. Do not open issues unless none exist and a clearly missing test gap is evidenced; prefer report-only. Write report.tsv.")),
("hours-today-late-recompute","Recompute hours_today.py and remaining idle gaps after 9:45 PM","headless","2026-11-20 21:49","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("Run `python3 ~/agent-queue/tools/hours_today.py` and, using the same simulation method, list remaining idle gaps until midnight. Write the raw output into evidence/hours.txt and report.tsv (gap_start, gap_end, minutes). Do not edit hours_today.py unless you only add an optional --gaps flag in a sibling patch file.")),
("safedose-open-issue-status","Snapshot remaining open SafeDose issues vs ready/live tasks","headless","2026-11-20 21:57","sys","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","medium","SafeDose",
 report_body("List open rodneyg/SafeDose issues and map each to a ready/, live, or completed task if any. Flag issues with no owner. Do not implement them in this task. Write report.tsv (issue, title, owner_task, status).")),
("screenhawk-open-issue-status","Snapshot remaining open ScreenHawk issues vs ready/live tasks","headless","2026-11-20 22:23","sys","pr-refresh.md","rodneyg/ScreenHawk","gpt-6.2-sol","medium","ScreenHawk",
 report_body("List open rodneyg/ScreenHawk issues and map each to a ready/, live, or completed task if any. Flag issues with no owner. Do not implement them here. Write report.tsv (issue, title, owner_task, status).")),
("apply-fresh-wave-2231","Apply: fresh roles posted since 7:30 PM ET (late coverage wave)","headless","2026-11-20 22:31","apply","job-sourcing.md","","gpt-6.1-terra","medium","Jobs",
 apply_wave("19:30","10:31 PM")),
("ready-not-before-after-midnight","List any ready/ NOT_BEFORE after midnight and remaining tonight work","headless","2026-11-20 22:53","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("Inventory ready/ folders: those with NOT_BEFORE still in the future tonight, those already eligible, and those dated after midnight. Write report.tsv (id, lane, not_before, eligible, notes). Do not move folders.")),
("eod-hours-and-gap-fill-check","End-of-night hours check to run just after T-1351","headless","2026-11-20 23:16","sys","ledger-sync.md","","gpt-6.1-terra","medium","Ops",
 report_body("After or alongside T-1351, run hours_today.py again, record wall and machine totals vs the 12-hour goal, and list any leftover untimed or failed work. Do not start new unapproved sends. Write report.tsv and evidence/hours.txt.")),
("final-success-span-23-55","Confirm work is still underway or document the last gap before midnight","headless","2026-11-20 23:36","sys","ledger-sync.md","","gpt-6.1-terra","low","Ops",
 report_body("Check live pids, capacity.state and hours_today.py at about 11:36 PM ET. If slots are idle and high-success ready work exists, note why it is not starting (NOT_BEFORE, lint, pause, cap). Do not edit the dispatcher. Write report.tsv.")),
]

def rules_from(src_dir: Path, old_id: str, new_id: str) -> str:
    t = (src_dir / "TASK.md").read_text()
    i = t.index("## Rules")
    return t[i:].replace(old_id, new_id)

def already_exists(tid: str) -> bool:
    if any(R.glob(tid + "-*")):
        return True
    if any(Path.home().glob(tid + "-*")):
        return True
    if any((Q / "next-queue").glob(tid + "-*")):
        return True
    return False

def taken_slug(slug: str) -> bool:
    needle = slug.lower()
    for base in (R, Path.home(), Q / "next-queue"):
        try:
            entries = base.iterdir()
        except OSError:
            continue
        for d in entries:
            if needle in d.name.lower():
                return True
    return False

def main() -> int:
    # Fix T-1155 which was scheduled inside the Company-03 pause.
    t1155 = next(R.glob("T-1155-*"), None)
    if t1155 and (t1155 / "NOT_BEFORE").exists():
        cur = (t1155 / "NOT_BEFORE").read_text().strip()
        if cur == "2026-11-20 15:00":
            (t1155 / "NOT_BEFORE").write_text("2026-11-20 15:05\n")
            print("moved T-1155 NOT_BEFORE 15:00 -> 15:05 (was inside pause 14:20-15:05)")
        else:
            print("T-1155 NOT_BEFORE unchanged:", cur)
    else:
        print("T-1155 not in ready; skipped move")

    sys.path.insert(0, str(Q / "tools"))
    import stage_lint
    import task_ids

    # filter collisions
    planned = []
    for row in TASKS:
        slug = row[0]
        if taken_slug(slug):
            print("skip existing slug", slug)
            continue
        planned.append(row)
    ids = task_ids.allocate_task_ids(len(planned))
    print("allocating", [f"T-{n}" for n in ids])

    VERIFY = {
        "cloud": (CLOUD_T / "VERIFY.sh").read_text(),
        "sys": (SYS_T / "VERIFY.sh").read_text(),
        "apply": (APPLY_T / "VERIFY.sh").read_text(),
    }
    RULES = {
        "cloud": (CLOUD_T, "T-1206"),
        "sys": (SYS_T, "T-1340"),
        "apply": (APPLY_T, "T-1342"),
    }

    made = []
    board = []
    for n, row in zip(ids, planned):
        slug, title, lane, nb, kind, pb, repo, model, effort, area, body = row
        tid = f"T-{n}"
        name = f"{tid}-{slug}"
        if already_exists(tid):
            print("exists, skip", tid)
            continue
        tmp = Q / "coordination" / ("stage-" + name)
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        board_line = f"Board row: {tid} on the Agent Task Board (Sheet {BOARD_SHEET}, tab Tasks)."
        extra = ""
        if kind == "cloud":
            extra = CLOUD_EXTRA.replace("{slug}", slug)
        goal = (
            f"\n\nGoal: {area}. Part of Rodney's 12-hour coverage plan for Nov 20 (staggered "
            f"start {nb} ET so at least 2-3 likely-to-succeed tasks stay running outside the "
            f"Company-08 1:20-2:05 PM and Company-03 2:20-3:05 PM ET pauses).\n"
        )
        rules, old = RULES[kind]
        (tmp / "TASK.md").write_text(
            f"# {tid} {title}\n\n{board_line}\n\n{body}{extra}{goal}\n" + rules_from(rules, old, tid)
        )
        (tmp / "APPROVED").write_text(f"{APPROVER}\n{APPROVED_AT}\nBoard row: {tid}\n")
        (tmp / "LANE").write_text(lane + "\n")
        (tmp / "MODEL").write_text(model + "\n")
        (tmp / "EFFORT").write_text(effort + "\n")
        (tmp / "ESTIMATE_MIN").write_text("30\n")
        if pb:
            (tmp / "PLAYBOOK").write_text(pb + "\n")
        (tmp / "NOT_BEFORE").write_text(nb + "\n")
        if repo:
            (tmp / "REPO").write_text(repo + "\n")
        v = VERIFY[kind]
        v = re.sub(r"T-1(206|340|342)\b", tid, v)
        (tmp / "VERIFY.sh").write_text(v)
        os.chmod(tmp / "VERIFY.sh", 0o755)
        (tmp / "evidence").mkdir()
        dest = R / name
        issues = stage_lint.lint(tmp, Q)
        if issues:
            print("LINT FAIL before move", name, issues)
            made.append((tmp, dest, issues, tid, title, lane, model, area, nb))
            continue
        os.rename(tmp, dest)
        issues = stage_lint.lint(dest, Q)
        print("ready:", dest.name, "lint:", issues or "PASS")
        made.append((dest, dest, issues, tid, title, lane, model, area, nb))
        agent = (
            f"Codex {lane} ({model})"
        )
        board.append([
            tid, "", title, f"See TASK.md in ready/{name}", area, "Ready",
            agent, "2026-11-20 10:50 ET", "", "",
        ])

    stamp = "20261120-1050"
    tsv_path = Q / "next-queue" / f"pending-board-rows-{stamp}.tsv"
    json_path = Q / "next-queue" / f"pending-board-rows-{stamp}.json"
    header = ["ID","Linear ID","Title","Description / acceptance criteria","Product/Area","Status","Agent","Sent to agent","Done at","Turnaround"]
    lines = ["\t".join(header)]
    for row in board:
        lines.append("\t".join(row))
    tsv_path.write_text("\n".join(lines) + "\n")
    json_path.write_text(json.dumps(board, indent=2) + "\n")
    fail = sum(1 for m in made if m[2])
    print("created_or_staged", len(made), "lint_fail", fail, "board_rows", len(board))
    print("board", tsv_path)
    return 1 if fail else 0

if __name__ == "__main__":
    raise SystemExit(main())
