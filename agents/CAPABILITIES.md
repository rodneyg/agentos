# Agent capability map

Shared infrastructure workflow: all agents can make changes on a private `rodneyg/agent-os` branch, open a pull request, and verify passing CI. Live hot fixes go through `safe_change.sh` and must be back-ported by pull request. Green-CI PRs may be squash-merged after checks; never use `--auto`.

Generated 2026-11-24 21:17 ET. Scores come from Mini execution history (dispatch/attempts.tsv, dispatch/task_states.tsv, Claude onboarding trials, and CAPABILITIES.tsv). An entry is STALE when last_tried is older than 30 days, has no date, or predates a known agent/version update. A stale failure is never a hard no, and the dispatcher must not exclude that agent from the skill. Retest those entries with a small cheap task.

Skills: coding PRs, research, browser web flows, email/Gmail, Sheets/Drive, Linear, LinkedIn, iMessage, writing, ops scripts.

## Claude

Limits: Max 5x plan; 90% weekly ceiling on the Mini lane; no usage credits; Gmail reads use Mini tools/gmail_read.py / econ_fetch_google.mjs (no claude.ai Gmail OAuth needed); Linear is not used (Task Board is source of truth); ordinary green-CI PRs may be squash-merged except Phantom Audio Lab. Agent version: 2.1.331 (Claude Code).

| Skill | Status | Score | Success | Fail | Blocked | Verify pass rate | Median min | Last tried | Last result |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| coding PRs | current | 20 | 2 | 8 | 0 | 20% | 0.2 | 2026-11-24 21:16 | fail |
| research | current | 100 | 1 | 0 | 0 | 100% |  | 2026-11-24 12:32 | success |
| browser web flows | untried |  | 0 | 0 | 0 |  |  | never |  |
| email/Gmail | untried |  | 0 | 0 | 0 |  |  | never |  |
| Sheets/Drive | current | 100 | 1 | 0 | 0 | 100% |  | 2026-11-24 12:35 | success |
| Linear | current | 0 | 0 | 0 | 1 | 0% |  | 2026-11-24 12:33 | blocked |
| LinkedIn | untried |  | 0 | 0 | 0 |  |  | never |  |
| iMessage | untried |  | 0 | 0 | 0 |  |  | never |  |
| writing | untried |  | 0 | 0 | 0 |  |  | never |  |
| ops scripts | current | 80 | 4 | 1 | 0 | 80% | 1.59 | 2026-11-24 21:16 | fail |

Top strengths: ops scripts.
Weak spots or blockers: coding PRs (current, fail), Linear (current, blocked), ops scripts (current, fail).
Known blockers (trimmed): run ended MISSING

## Codex

Limits: Daily Codex budget; cloud and headless lanes; Auto-review may block some shell commands. Agent version: version not recorded.

| Skill | Status | Score | Success | Fail | Blocked | Verify pass rate | Median min | Last tried | Last result |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| coding PRs | current | 74 | 1219 | 96 | 341 | 70% | 3.0 | 2026-11-24 21:07 | fail |
| research | current | 85 | 481 | 81 | 3 | 64% | 1.35 | 2026-11-24 21:13 | deferred |
| browser web flows | current | 52 | 177 | 10 | 150 | 47% | 3.38 | 2026-11-24 21:10 | deferred |
| email/Gmail | current | 76 | 16 | 1 | 4 | 76% | 2.82 | 2026-11-24 20:48 | success |
| Sheets/Drive | current | 91 | 39 | 4 | 0 | 87% | 3.22 | 2026-11-24 20:54 | success |
| Linear | current | 100 | 1 | 0 | 0 | 100% | 1.27 | 2026-11-24 16:35 | success |
| LinkedIn | current | 67 | 2 | 0 | 1 | 67% | 2.25 | 2026-11-20 22:47 | blocked |
| iMessage | STALE |  | 0 | 0 | 0 |  |  | never | fail |
| writing | current | 73 | 105 | 22 | 17 | 68% | 3.58 | 2026-11-24 21:14 | success |
| ops scripts | current | 75 | 1060 | 61 | 294 | 71% | 2.8 | 2026-11-24 21:14 | deferred |

Top strengths: coding PRs, research, email/Gmail, Sheets/Drive, writing, ops scripts.
Weak spots or blockers: coding PRs (current, fail), LinkedIn (current, blocked), iMessage (STALE, fail).
Known blockers (trimmed): verify failed after RUN_OK; backfill; verify script bug: cloud_run.py wrote fix.tsv, VERIFY.sh requires pr.tsv (silent test -f exit in 0.02 s); work itself delivered; attempt 2 verify-only: pr.tsv rebuilt from the delivered PR after fixing the cloud_run.py output contract; verify script bug: cloud_run.py wrote fix.tsv, VERIFY.sh requires pr.tsv; work delivered; verify script bug: VERIFY.sh accepted only an OPEN PR; PR #503 was merged by rodneyg at 8:55 AM ET, right before verify ran; attempt 2 verify-only: VERIFY.sh now accepts OPEN or MERGED; work failed: Codex Cloud returned an empty diff and cloud_run.py reported SUCCESS anyway (now FAILED); verify correctly failed; run ended FAILED; run ended MISSING; PR evidence not collected for this task; states unverified; blocked results are never

## Gemini

Limits: Google AI Pro; hard cap 3 staggered jobs; GEMINI_QUOTA.txt gates the lane (out until Nov 28 2026 as of Nov 24). Agent version: version not recorded.

| Skill | Status | Score | Success | Fail | Blocked | Verify pass rate | Median min | Last tried | Last result |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| coding PRs | current | 71 | 149 | 48 | 12 | 71% | 0.97 | 2026-11-23 21:18 | success |
| research | current | 74 | 89 | 12 | 20 | 67% | 2.1 | 2026-11-24 19:37 | deferred |
| browser web flows | current | 100 | 1 | 0 | 0 | 100% | 0.42 | 2026-11-22 07:40 | success |
| email/Gmail | untried |  | 0 | 0 | 0 |  |  | never |  |
| Sheets/Drive | untried |  | 0 | 0 | 0 |  |  | never |  |
| Linear | untried |  | 0 | 0 | 0 |  |  | never |  |
| LinkedIn | untried |  | 0 | 0 | 0 |  |  | never |  |
| iMessage | untried |  | 0 | 0 | 0 |  |  | never |  |
| writing | current | 71 | 5 | 0 | 2 | 71% | 0.77 | 2026-11-23 21:19 | success |
| ops scripts | current | 72 | 159 | 38 | 23 | 72% | 1.1 | 2026-11-24 20:40 | success |

Top strengths: coding PRs, research, writing, ops scripts.
Weak spots or blockers: none recorded.
Known blockers (trimmed): run ended MISSING; run ended FAILED; verify failed after RUN_OK; t1075u Nov 20 9:23 PM ET retry: T-2454 analysis VERIFY PASS; T-2455 research VERIFY PASS; T-2452 SafeDose tests draft PR #574 VERIFY PASS; T-2453 Vouch tests draft PR #131 VERIFY PASS; quota detector fixed (narrative 429s are not a live hit); cap 3, stagger 3 min, preflight required; earlier GP-1/GP-3 first-pass reviews also passed

## Instinct

Limits: iMessage handoff; LinkedIn and recruiter replies; not a Mini CLI lane. Agent version: version not recorded.

| Skill | Status | Score | Success | Fail | Blocked | Verify pass rate | Median min | Last tried | Last result |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| coding PRs | untried |  | 0 | 0 | 0 |  |  | never |  |
| research | STALE |  | 0 | 0 | 0 |  |  | never | success |
| browser web flows | current | 89 | 40 | 2 | 3 | 26% | 2.84 | 2026-11-24 21:11 | deferred |
| email/Gmail | untried |  | 0 | 0 | 0 |  |  | never |  |
| Sheets/Drive | untried |  | 0 | 0 | 0 |  |  | never |  |
| Linear | STALE |  | 0 | 0 | 0 |  |  | never | success |
| LinkedIn | untried |  | 0 | 0 | 0 |  |  | never |  |
| iMessage | untried |  | 0 | 0 | 0 |  |  | never |  |
| writing | STALE |  | 0 | 0 | 0 |  |  | never | success |
| ops scripts | current | 50 | 4 | 0 | 4 | 50% | 1.75 | 2026-11-23 21:21 | success |

Top strengths: browser web flows.
Weak spots or blockers: none recorded.
Known blockers (trimmed): cloud browser cannot install extensions; final join submit publishes; 5 min; verify failed after RUN_OK; run ended MISSING; SUCCESS with nothing done: Agent busy; blocked results are never PASS; 7 min; Railway skipped (new question); waited 4h on a Google SMS code; roles skipped; Lever verification on both routes; Lever application verification; Drafts must stay unsent; backfill; Browser resume uploads can fail; cannot place phone calls; some roles need a degree, a new account, or a missing answer; Nov16: street-address forms (MartianCraft), 0-byte resume file on Utility upload, EQUS captcha expired twice; Nov 16 PM: browser file uploads fail on Utility, Tapcart, Ladder, Ucardia; Python suite needs unlocked OS credential store; no Mac demo access; 24 min; 26-27 min; Ashby upload/spam for I

## Dots

Limits: iMessage handoff; outreach batches; FormerCo/PartnerCo are no-go. Agent version: version not recorded.

| Skill | Status | Score | Success | Fail | Blocked | Verify pass rate | Median min | Last tried | Last result |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| coding PRs | untried |  | 0 | 0 | 0 |  |  | never |  |
| research | STALE |  | 0 | 0 | 0 |  |  | never | success |
| browser web flows | current | 100 | 109 | 0 | 0 | 51% | 3.04 | 2026-11-24 21:15 | success |
| email/Gmail | untried |  | 0 | 0 | 0 |  |  | never |  |
| Sheets/Drive | STALE |  | 0 | 0 | 0 |  |  | never | success |
| Linear | STALE |  | 0 | 0 | 0 |  |  | never | success |
| LinkedIn | untried |  | 0 | 0 | 0 |  |  | never |  |
| iMessage | untried |  | 0 | 0 | 0 |  |  | never |  |
| writing | current | 100 | 1 | 0 | 0 | 100% | 1.78 | 2026-11-20 01:18 | success |
| ops scripts | current | 0 | 0 | 0 | 2 | 0% | 9.76 | 2026-11-20 05:40 | blocked |

Top strengths: browser web flows.
Weak spots or blockers: ops scripts (current, blocked).
Known blockers (trimmed): Not for applying, contacting people, accounts, or posts; D4 reply incomplete (truncated long message); SAF-311 tight filter ($200k+, 7 days) found only 1 of 10; Nov16 SAF-331..335 acked 5:21 PM, no results by 5:50 deadline or 6:33 PM; nudged narrower; rates hidden on Arc; 1 min; 3/4 roles failed filters; none; -; backfill; 2 min; Google sign-in alert paused Dice

## Muse

Limits: Computer-use / email probe lane; not a standing Mini dispatcher lane. Agent version: version not recorded.

| Skill | Status | Score | Success | Fail | Blocked | Verify pass rate | Median min | Last tried | Last result |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| coding PRs | untried |  | 0 | 0 | 0 |  |  | never |  |
| research | untried |  | 0 | 0 | 0 |  |  | never |  |
| browser web flows | untried |  | 0 | 0 | 0 |  |  | never |  |
| email/Gmail | untried |  | 0 | 0 | 0 |  |  | never |  |
| Sheets/Drive | untried |  | 0 | 0 | 0 |  |  | never |  |
| Linear | untried |  | 0 | 0 | 0 |  |  | never |  |
| LinkedIn | untried |  | 0 | 0 | 0 |  |  | never |  |
| iMessage | untried |  | 0 | 0 | 0 |  |  | never |  |
| writing | STALE |  | 0 | 0 | 0 |  |  | never | success |
| ops scripts | untried |  | 0 | 0 | 0 |  |  | never |  |

Top strengths: not enough current successes yet.
Weak spots or blockers: none recorded.
Known blockers (trimmed): no Linear, writing only; Writing only; never sign-ins; can invent facts not in the brief; Nov16 batch: added unsupported claims in 4 of 7 (sign-in vs unlock, ownership scope, recruiter-outreach assumption)

