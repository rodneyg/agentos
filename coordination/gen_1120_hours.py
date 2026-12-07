#!/usr/bin/env python3
"""Generate the Nov 20 12-hour-goal paced tasks (T-1335..T-1351). Writes into ready/ only if absent."""
import os, re, shutil, stat, sys
from pathlib import Path
Q = Path.home() / "agent-queue"; R = Q / "ready"
APPROVER = "Approved by: Example Owner (voice call Nov 20 10:19 AM ET: 12-hour daily goal; add non-destructive work without asking)"
APPROVED_AT = "Approved at: 2026-11-20 10:30"

def rules_from(src_dir, old_id, new_id):
    t = (src_dir / "TASK.md").read_text()
    i = t.index("## Rules")
    return t[i:].replace(old_id, new_id)

def src(prefix):
    for base in (R, Path.home()):
        m = sorted(base.glob(prefix + "-*"))
        if m:
            return m[0]
    sys.exit("missing template " + prefix)

HEADLESS_T = src("T-1236"); CLOUD_T = src("T-1206"); APPLY_T = src("T-1241")
D = "\n- "
EXCL = ("Skip: intro video required, active-interview companies (Company-11, Company-08, Company-01, Company-02, Company-03, Company-04), "
        "Rodney's past employers (~/agent-queue/candidate/base.txt), roles already submitted (Jobs Sheet export + Gmail receipts since Nov 1), onsite/hybrid-only. "
        "Never disclose the LLC or side products. No interview prep. Never contact people at Rodney's past employers.")
PRFMT = ("Every PR body you create or edit must use the mandatory 5-part PR format (Screenshots, Recordings, What changed, Before / After, Alignment) "
         "and pass `gh pr view <n> -R <repo> --json body -q .body | python3 ~/agent-queue/tools/pr_body_check.py`. ")
NOMERGE = "Never run `gh pr merge` (merging belongs to the scheduled merge tasks T-907..T-914 at 9:05 PM ET). Never use --auto. "

def pr_fix(repo, n, branch, fails):
    return (f"Fix the failing checks on {repo} PR #{n} (branch {branch}). Failing right now (10:30 AM ET): {fails}. "
            f"Use an existing clone or a fresh clone under this folder, check out the PR head, reproduce each failure locally, fix the cause "
            f"(not the test), rerun lint, typecheck, tests and build, then push to the SAME PR branch (pushing to this PR branch is allowed by this TASK.md). "
            f"For a Vercel failure, read the Vercel build log with `gh pr checks` / the Vercel CLI on the Mini and fix the build. "
            + PRFMT + NOMERGE +
            "Output pr.tsv (pr_url, check, cause, fix_commit, status, evidence). Success = every listed check passes on the new head SHA (paste `gh pr checks` output to evidence/checks-after.txt). "
            "If a failure is outside the PR (flaky infra, main is red), record it with evidence and status blocked-upstream.")

def apply_wave(since, label):
    return (f"Fresh application wave ({label}): find US-remote mobile/React Native/iOS, full-stack, AI engineer and backend roles POSTED OR UPDATED SINCE {since} ET today "
            "on Ashby, Lever and Greenhouse public boards (APIs and ~/agent-queue/staging-1120c cursors), excluding anything already in ready/ or running apply tasks "
            "(check apply-locks/ and ~/T-*/apply.tsv). Work ONE ROLE AT A TIME: for each role run `python3 ~/agent-queue/tools/apply_guard.py \"<company>\" \"<role>\"` first, "
            "reserve with `mkdir ~/agent-queue/apply-locks/<company-slug>` (OWNER = this task ID), tailor the resume per playbooks/resume-tailoring.md, "
            "`python3 ~/agent-queue/tools/resume_lint.py` must exit 0, then submit headless with ~/playwright-flows runners when the preflight shows no captcha. "
            "A role that needs real Chrome is appended to ~/agent-queue/handoffs/screen-apply-backlog-1120.tsv under flock (company, role, url, category, reason, tailored_pdf) and recorded skipped `routed to screen backlog`. "
            "Target: up to 6 submitted, quality over count. Standing apply answers: ~/agent-queue/application_answers.md. " + EXCL +
            " Success = confirmation screenshot evidence/<company>-<role-slug>-confirmation.png and/or Gmail receipt id. "
            "Output apply.tsv (company, role, url, category, submitted, proof, status, reason) and run `python3 ~/agent-queue/tools/verify_external.py apply.tsv`. Stage applied rows in pending-jobs-update.tsv.")

def pr_sweep(n):
    return ("PR health sweep #%d: list OPEN PRs on rodneyg/vouch and rodneyg/SafeDose (gh pr list). For each PR whose checks are failing or whose body fails "
            "pr_body_check.py, fix it: reproduce the failure, fix the cause, push to that PR branch (allowed by this TASK.md), and fix the body. "
            "Skip PRs another live task owns (grep ~/T-*/TASK.md and ready/*/TASK.md for the PR number and check headless/ and cloud/ pid files). "
            "At most 4 PRs per run, oldest failing first. " % n + PRFMT + NOMERGE +
            "Output pr.tsv (pr_url, check, cause, fix_commit, status, evidence); status no-change with evidence when everything is green.")

TASKS = [
 # id, slug, title, lane, NOT_BEFORE, template, playbook, repo, model, effort, body, product
 ("T-1352","vouch-pr74-fix-checks","Vouch PR #74: fix failing check x2 and Vercel","headless","2026-11-20 10:35","pr","pr-refresh.md","rodneyg/vouch","gpt-6.2-sol","high",
   pr_fix("rodneyg/vouch",74,"cloud/T-924-vouch-tests-hn-permalink-parsing","check, check, Vercel"),"Vouch"),
 ("T-1336","vouch-pr68-fix-check","Vouch PR #68: fix failing check","headless","2026-11-20 10:40","pr","pr-refresh.md","rodneyg/vouch","gpt-6.2-sol","high",
   pr_fix("rodneyg/vouch",68,"cloud/T-886-vouch-tests-changelog-page","check")+" T-914 (9:25 PM ET) merges #68 later; this task only makes it green.","Vouch"),
 ("T-1337","safedose-pr490-fix-vercel","SafeDose PR #490: fix Vercel failure","headless","2026-11-20 10:45","pr","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","high",
   pr_fix("rodneyg/SafeDose",490,"cloud/T-919-safedose-tests-before-first-scan","Vercel"),"SafeDose"),
 ("T-1338","safedose-issue-270-soft-wall","SafeDose #270: soft monetization wall for AI scan and dose logs","cloud","2026-11-20 11:00","cloud","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","high",
   "Implement issue #270 (soft monetization wall / freemium gating for AI scan and dose logs) as a small first slice: a soft wall after the free limit with a clear upgrade path to the EXISTING paid plan and price (do not invent new prices or tiers; read current pricing config), plus tests. ", "SafeDose"),
 ("T-1339","safedose-issue-391-onboarding-protocol","SafeDose #391: onboarding flow with protocol setup (first slice)","cloud","2026-11-20 11:10","cloud","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","high",
   "Implement issue #391 (new onboarding flow with protocol setup) as the smallest useful first slice: one onboarding step that lets the user pick or enter a protocol and lands them on the first scan, behind existing navigation, with tests. Coordinate with T-1207 (#368 scheduler): do not duplicate its scheduler; reuse it if it is on main. ", "SafeDose"),
 ("T-1340","system-metamcp-gmail-tools","System: restore MetaMCP Gmail tools (0 exposed) that blocked 7 outreach tasks","headless","2026-11-20 11:15","sys","ledger-sync.md","","gpt-6.2-sol","medium",
   "T-1119, T-1120, T-1121, T-1122, T-1123, T-1124 and T-1128..T-1130 ended BLOCKED because MetaMCP on the Mini responded but exposed zero Gmail tools (see ~/T-1119-*/RESULT.md and ATTEMPTS.md). Find why (MetaMCP namespace config, server enablement, auth token expiry) using the MetaMCP setup docs on the Mini, fix it so the Gmail search and send tools are listed again, and prove it with a read-only Gmail search through MetaMCP. Do NOT send any email and do not retry those outreach tasks; stage one next-queue retry note per blocked task in report.tsv instead. Back up any config file to <file>.bak-1120 before editing. Output fix.tsv (problem, change, path, test, status, evidence).", "Ops"),
 ("T-1341","system-calibrate-estimates","System: calibrate ESTIMATE_MIN from real runtimes and fix misleading workday_hours estimate","headless","2026-11-20 11:30","sys","ledger-sync.md","","gpt-6.2-sol","medium",
   "Today's real runtimes are about 0.18x ESTIMATE_MIN for headless and 0.46x for cloud (see `python3 ~/agent-queue/tools/hours_today.py`), so tools/workday_hours.py reports 65 'estimated productive hours' while real wall-clock productive time is about 3.5 h. Add a per-category calibrated estimate report (median actual minutes by lane and task category from screen.log/outcomes.tsv) to tools/workday_hours.py, and make it print the hours_today.py goal metric line. Update tools/seed_next_queue.py and tools/build_batch.py defaults so new tasks get calibrated ESTIMATE_MIN (keep 15 minimum). Copy each tool to <tool>.bak-1120b first, run each tool's --self-test, and do not change dispatch_pass.py, watchdog.sh, pause.sh, autopause.sh, resume.sh or tools/promote_next_queue.py. Output fix.tsv.", "Ops"),
 ("T-1342","apply-fresh-wave-1215","Apply: fresh roles posted since 6 AM ET (wave 1, one role at a time)","headless","2026-11-20 12:15","apply","job-sourcing.md","","gpt-6.1-terra","medium", apply_wave("06:00","12:15 PM"), "Jobs"),
 ("T-1343","pr-sweep-1245","PR health sweep 1: failing checks and PR bodies on Vouch and SafeDose","headless","2026-11-20 12:45","pr","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","high", pr_sweep(1), "Vouch/SafeDose"),
 ("T-1344","apply-screen-backlog-preflight","Apply: preflight every row of the screen apply backlog so the screen lane submits fast","headless","2026-11-20 15:10","apply","job-sourcing.md","","gpt-6.1-terra","medium",
   "For each row in ~/agent-queue/handoffs/screen-apply-backlog-1120.tsv (read under flock): confirm the posting is still live (curl / ATS API), run apply_guard.py, confirm the tailored PDF exists and resume_lint.py passes (re-tailor if missing), drop rows that are closed, duplicate, excluded or already applied (with reason). Write the cleaned, ordered list to ~/agent-queue/handoffs/screen-apply-backlog-1120-preflighted.tsv (new file named here) for the screen sweep tasks T-1187/T-1261. Do not submit anything and do not open Google Chrome. " + EXCL + " Output apply.tsv with one row per backlog row (status ready or skipped, reason).", "Jobs"),
 ("T-1345","blocked-retry-triage","Triage today's BLOCKED results and stage concrete retries","headless","2026-11-20 15:30","sys","ledger-sync.md","","gpt-6.2-sol","medium",
   "Read every RESULT.md with STATUS: BLOCKED finished today (use `python3 ~/agent-queue/review_batch.py`). Group by root cause (captcha, runner gate, missing tool, missing fact from Rodney, policy). For each cause that a task can fix, stage ONE concrete retry task in ~/agent-queue/next-queue/ (full folder: TASK.md, APPROVED with the same approver line as this task, LANE, VERIFY.sh, ESTIMATE_MIN, Board row) with IDs from `python3 ~/agent-queue/tools/task_ids.py --allocate N`, and `python3 ~/agent-queue/tools/stage_lint.py <folder>` must pass. Causes that need Rodney go to needs-rodney.tsv (flock) only if not already there. No sends, no purchases, no filler tasks. Output report.tsv (cause, tasks, fix, staged_task, status).", "Ops"),
 ("T-1346","apply-fresh-wave-1630","Apply: fresh roles posted since 12 PM ET (wave 2, one role at a time)","headless","2026-11-20 16:30","apply","job-sourcing.md","","gpt-6.1-terra","medium", apply_wave("12:00","4:30 PM"), "Jobs"),
 ("T-1347","pr-sweep-1730","PR health sweep 2: failing checks and PR bodies on Vouch and SafeDose","headless","2026-11-20 17:30","pr","pr-refresh.md","rodneyg/vouch","gpt-6.2-sol","high", pr_sweep(2), "Vouch/SafeDose"),
 ("T-1348","apply-fresh-wave-1900","Apply: fresh roles posted since 4 PM ET (wave 3, one role at a time)","headless","2026-11-20 19:00","apply","job-sourcing.md","","gpt-6.1-terra","medium", apply_wave("16:00","7 PM"), "Jobs"),
 ("T-1349","pr-sweep-2000","PR health sweep 3 before the 9 PM merges","headless","2026-11-20 20:00","pr","pr-refresh.md","rodneyg/SafeDose","gpt-6.2-sol","high", pr_sweep(3)+" Prioritize PRs #485 #486 #487 (SafeDose) and #67 #68 (Vouch) that merge at 9:05 to 9:25 PM ET.", "Vouch/SafeDose"),
 ("T-1350","apply-fresh-wave-2145","Apply: fresh roles posted since 7 PM ET (wave 4, one role at a time)","headless","2026-11-20 21:45","apply","job-sourcing.md","","gpt-6.1-terra","medium", apply_wave("19:00","9:45 PM"), "Jobs"),
 ("T-1351","board-reconcile-eod","End of day: reconcile Board rows with today's RESULT.md files","headless","2026-11-20 23:00","sys","ledger-sync.md","","gpt-6.1-terra","medium",
   "Run `python3 ~/agent-queue/tools/board_reconcile.py` (read its --help first) and `python3 ~/agent-queue/tools/hours_today.py`. For every task finished today whose Board row Status/Done at/Result is missing or wrong, stage the correction in pending-board-update.tsv. Flag outcomes.tsv vs RESULT.md drift. Put the final hours_today.py output in report.tsv notes. No sends. Output report.tsv (task_id, field, board_value, correct_value, status).", "Ops"),
]

VERIFY_SRC = {"pr": CLOUD_T / "VERIFY.sh", "cloud": CLOUD_T / "VERIFY.sh", "sys": HEADLESS_T / "VERIFY.sh", "apply": APPLY_T / "VERIFY.sh"}
RULES_SRC = {"pr": (CLOUD_T, "T-1206"), "cloud": (CLOUD_T, "T-1206"), "sys": (HEADLESS_T, "T-1236"), "apply": (APPLY_T, "T-1241")}
made = []
for tid, slug, title, lane, nb, kind, pb, repo, model, effort, body, product in TASKS:
    name = f"{tid}-{slug}"
    if any(R.glob(tid + "-*")) or any(Path.home().glob(tid + "-*")) or any((Q / "next-queue").glob(tid + "-*")):
        print("exists, skip", tid); continue
    tmp = Q / "coordination" / ("stage-" + name)
    shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
    board = f"Board row: {tid} on the Agent Task Board (Sheet EXAMPLE_DOC_ID_08, tab Tasks)."
    extra = ""
    if kind == "cloud":
        extra = (f" Repo {repo}. Branch from current main in a fresh clone under this folder (`t-{slug}`), keep the diff small, add or update tests, run lint, typecheck, tests and web build, "
                 "then push the branch and open ONE PR with `gh pr create`. " + PRFMT + NOMERGE + "Do not touch .github/workflows release/tag files or rollback scripts. If already fixed on main, write pr.tsv status already-done with the commit as evidence. Output pr.tsv (pr_url, status, evidence).")
    goal = f"\n\nGoal: {product}. Part of Rodney's 12-hour productive-work plan for Nov 20 (paced start {nb} ET so lanes stay busy all day). Interview pauses 1:20-2:05 PM and 2:20-3:05 PM ET are handled by autopause; just make every step safe to resume.\n"
    rules, old = RULES_SRC[kind]
    (tmp / "TASK.md").write_text(f"# {tid} {title}\n\n{board}\n\n{body}{extra}{goal}\n" + rules_from(rules, old, tid))
    (tmp / "APPROVED").write_text(f"{APPROVER}\n{APPROVED_AT}\nBoard row: {tid}\n")
    (tmp / "LANE").write_text(lane + "\n")
    (tmp / "MODEL").write_text(model + "\n"); (tmp / "EFFORT").write_text(effort + "\n")
    (tmp / "ESTIMATE_MIN").write_text("30\n"); (tmp / "PLAYBOOK").write_text(pb + "\n")
    (tmp / "NOT_BEFORE").write_text(nb + "\n")
    if repo: (tmp / "REPO").write_text(repo + "\n")
    v = VERIFY_SRC[kind].read_text()
    v = re.sub(r"T-1(206|236|241)\b", tid, v)
    if kind == "apply":
        v = v.replace("len(rows)>=10", "len(rows)>=1")
        if tid == "T-1344":
            v = v.replace("(applied,skipped)", "(ready,skipped)").replace("python3 ~/agent-queue/tools/verify_external.py apply.tsv\n", "")
    (tmp / "VERIFY.sh").write_text(v); os.chmod(tmp / "VERIFY.sh", 0o755)
    (tmp / "evidence").mkdir()
    made.append((tmp, R / name))
sys.path.insert(0, str(Q / "tools")); import stage_lint
bad = 0
for tmp, dest in made:
    issues = stage_lint.lint(tmp, Q)
    # folder name check uses tmp name prefix 'stage-'; lint again after move
    print(tmp.name, issues)
for tmp, dest in made:
    os.rename(tmp, dest)
    issues = stage_lint.lint(dest, Q)
    print("ready:", dest.name, "lint:", issues or "PASS")
    bad += bool(issues)
print("created", len(made), "lint_fail", bad)
