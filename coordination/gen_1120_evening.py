#!/usr/bin/env python3
"""Stage evening coverage tasks to close the Nov 20 2.7h wall-clock gap (Rodney 10:53 AM ET)."""
from __future__ import annotations
import json, os, re, shutil, sys
from pathlib import Path

Q = Path.home() / "agent-queue"
R = Q / "ready"
CLOUD_T = next(R.glob("T-1378-*"))
APPROVER = (
    "Approved by: Example Owner (voice call Nov 20 10:53 AM ET: close the 2.7-hour gap "
    "to the 12-hour verified-hours goal; fill evening idle windows with longer verifiable "
    "tasks, raise the expected success rate, and stage the work now without waiting)"
)
APPROVED_AT = "Approved at: 2026-11-20 11:00"
BOARD_SHEET = "EXAMPLE_DOC_ID_08"
PRFMT = (
    "Every PR body you create or edit must use the mandatory 5-part PR format (Screenshots, "
    "Recordings, What changed, Before / After, Alignment) and pass "
    "`gh pr view <n> -R <repo> --json body -q .body | python3 ~/agent-queue/tools/pr_body_check.py`. "
)
NOMERGE = (
    "Never run `gh pr merge` (merging belongs to the scheduled merge tasks T-907..T-914 at "
    "9:05 PM ET). Never use --auto. "
)
DISK = (
    " Disk: the Mini is under a 10 GiB free-space launch floor and another worker is pruning "
    "old PR-media captures. Do not record videos, do not capture large screenshots, and do not "
    "store raw media. In the Screenshots and Recordings sections write 'N/A - tests or docs only' "
    "unless a tiny existing image already lives in the repo. Do not run Playwright video or trace "
    "capture. Do not download large fixtures."
)
CLOUD_EXTRA = (
    " Use an existing clone if present or a fresh clone under this folder, branch from current "
    "main (`t-{slug}`), keep the diff small, add or update tests, run lint, typecheck, tests and "
    "the web (or package) build, then push the branch and open ONE PR with `gh pr create`. "
    + PRFMT + NOMERGE + DISK +
    " Do not touch .github/workflows release/tag files or rollback scripts. If already fixed on "
    "main, write pr.tsv status already-done with the commit as evidence. Output pr.tsv "
    "(pr_url, status, evidence)."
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

def launch_body(repo, details):
    return (
        f"ScreenHawk launch prep in {repo}, without DNS changes and without submitting to the "
        f"Chrome Web Store. {details} Keep the diff small and add tests or a tiny check script "
        f"when that is the natural way to verify the work. Skip if an already-open or live task "
        f"owns this exact area (record already-done with evidence)."
    )

# tuple: slug, title, lane, not_before, playbook, repo, model, effort, area, estimate, body
TASKS = [
# Pause-end starts
("safedose-issue-368-scheduler-slice",
 "SafeDose #368: first-slice protocol start-day scheduler",
 "cloud", "2026-11-20 14:05", "pr-refresh.md", "rodneyg/SafeDose", "gpt-6.2-sol", "medium", "SafeDose", 45,
 issue_body("rodneyg/SafeDose", 368,
            "Optional Protocol Scheduler + Dose Translator (Intelligent Start-Day Logic)",
            "add a small start-day helper (or equivalent) that, given a protocol and a start date, returns the first dose day plus a short test. Do not build the full scheduler UI.")),
("safedose-issue-331-dosing-presets-slice",
 "SafeDose #331: first-slice user-defined dosing presets",
 "cloud", "2026-11-20 15:05", "pr-refresh.md", "rodneyg/SafeDose", "gpt-6.2-sol", "medium", "SafeDose", 45,
 issue_body("rodneyg/SafeDose", 331, "Dosing Presets (User-Defined Templates)",
            "add a small save/load data model for a user-defined dosing preset (name, dose fields already in the app) plus tests. Do not invent medical defaults or prices.")),

# 17:09-17:15
("safedose-issue-274-upgrade-email-slice",
 "SafeDose #274: first-slice upgrade-flow email capture (store only)",
 "cloud", "2026-11-20 17:09", "pr-refresh.md", "rodneyg/SafeDose", "gpt-6.2-sol", "medium", "SafeDose", 45,
 issue_body("rodneyg/SafeDose", 274,
            "Capture Emails in Upgrade Flow for Follow-Up Monetization",
            "add an optional email field on the existing upgrade or paywall flow that stores the address in the existing local or backend store, plus a test. Do not send any email. Do not invent prices or medical claims.")),
("vouch-tests-popup-ui",
 "Vouch: unit tests for the extension popup UI",
 "cloud", "2026-11-20 17:09", "pr-refresh.md", "rodneyg/vouch", "gpt-6.2-sol", "medium", "Vouch", 45,
 tests_body("rodneyg/vouch", "the extension popup UI",
            "Cover render states (signed out, signed in, error) and primary button actions with the repo's existing UI or unit test setup. Do not overlap handle-validation, embed-snippet, content-script-messages, or options-page test tasks already in ready/.")),

# 17:58-18:15
("vouch-tests-service-worker-routing",
 "Vouch: tests for background service worker message routing",
 "cloud", "2026-11-20 17:58", "pr-refresh.md", "rodneyg/vouch", "gpt-6.2-sol", "medium", "Vouch", 45,
 tests_body("rodneyg/vouch", "background service worker message routing",
            "Add tests for the service worker or background script message switch: known message types resolve, unknown types are ignored safely, and handlers do not throw.")),
("screenhawk-tests-keyboard-shortcuts",
 "ScreenHawk: unit tests for keyboard shortcuts",
 "cloud", "2026-11-20 17:58", "pr-refresh.md", "rodneyg/ScreenHawk", "gpt-6.2-sol", "medium", "ScreenHawk", 45,
 tests_body("rodneyg/ScreenHawk", "keyboard shortcuts",
            "Test shortcut registration and the mapped command handlers with the existing test runner. Do not open Chrome Web Store or change DNS. Do not overlap the overlay-button test task already in ready/.")),

# 18:39-18:45
("screenhawk-tests-settings-persistence",
 "ScreenHawk: tests for settings persistence",
 "cloud", "2026-11-20 18:39", "pr-refresh.md", "rodneyg/ScreenHawk", "gpt-6.2-sol", "medium", "ScreenHawk", 45,
 tests_body("rodneyg/ScreenHawk", "settings persistence",
            "Cover save, reload, defaulting, and invalid-value fallback for user settings (storage local or the repo's existing store).")),
("safedose-tests-protocol-list-render",
 "SafeDose: tests for protocol list rendering",
 "cloud", "2026-11-20 18:39", "pr-refresh.md", "rodneyg/SafeDose", "gpt-6.2-sol", "medium", "SafeDose", 45,
 tests_body("rodneyg/SafeDose", "protocol list rendering",
            "Add render or unit tests for the protocol list: empty state, a short list, and a selected item. Do not overlap auth-hook, subscription-hook, timezone-dose-logs, protocol-translator, or scan-persistence test tasks already in ready/.")),

# 19:20-19:45
("screenhawk-unpacked-install-readme",
 "ScreenHawk: unpacked-install README and verify steps",
 "cloud", "2026-11-20 19:20", "pr-refresh.md", "rodneyg/ScreenHawk", "gpt-6.2-sol", "medium", "ScreenHawk", 45,
 launch_body("rodneyg/ScreenHawk",
             "Add or improve a README section that explains loading the extension unpacked in Chrome, including required files, a short verify checklist, and troubleshooting. Do not submit to the Chrome Web Store and do not change DNS.")),
("vouch-tests-storage-migrations",
 "Vouch: tests for storage schema migrations",
 "cloud", "2026-11-20 19:32", "pr-refresh.md", "rodneyg/vouch", "gpt-6.2-sol", "medium", "Vouch", 45,
 tests_body("rodneyg/vouch", "storage schema migrations",
            "If the extension has a stored schema or versioned local data, add tests that migrate a fixture from an older shape to the current one and leave current data unchanged. If there is no migrator, add a narrow helper plus tests rather than a large rewrite.")),

# 20:20-21:05 (largest gap)
("screenhawk-tests-permission-errors",
 "ScreenHawk: tests for permission-denied and error states",
 "cloud", "2026-11-20 20:20", "pr-refresh.md", "rodneyg/ScreenHawk", "gpt-6.2-sol", "medium", "ScreenHawk", 45,
 tests_body("rodneyg/ScreenHawk", "permission-denied and error states",
            "Add tests for missing host permission, a failed capture or API hook, and a user-visible error path. Mock the failing APIs; do not drive a real browser capture.")),
("safedose-tests-manual-entry-validation",
 "SafeDose: tests for manual dose entry validation",
 "cloud", "2026-11-20 20:32", "pr-refresh.md", "rodneyg/SafeDose", "gpt-6.2-sol", "medium", "SafeDose", 45,
 tests_body("rodneyg/SafeDose", "manual dose entry validation",
            "Cover empty, non-numeric, out-of-range, and valid manual entries using existing validators or form helpers. Do not overlap open PRs that already add scanner or web dose-entry tests (check open PRs first).")),
("vouch-tests-commands-shortcuts",
 "Vouch: tests for extension commands and shortcuts",
 "cloud", "2026-11-20 20:44", "pr-refresh.md", "rodneyg/vouch", "gpt-6.2-sol", "medium", "Vouch", 45,
 tests_body("rodneyg/vouch", "extension commands and keyboard shortcuts",
            "Test command names declared in the manifest and the handlers they should invoke. Skip if the extension has no commands key, and in that case add a small documented no-op test of manifest command parsing plus evidence.")),
("screenhawk-manifest-permissions-audit",
 "ScreenHawk: manifest permissions audit plus tests",
 "cloud", "2026-11-20 20:56", "pr-refresh.md", "rodneyg/ScreenHawk", "gpt-6.2-sol", "medium", "ScreenHawk", 45,
 launch_body("rodneyg/ScreenHawk",
             "Audit manifest permissions and host_permissions. Document why each is needed. Add a test or check script that fails if a permission is added without being listed in that doc. Do not remove a permission unless it is clearly unused and tests still pass. Do not submit to the Chrome Web Store.")),

# 21:37-21:45
("screenhawk-tests-message-passing",
 "ScreenHawk: tests for content-to-background message passing",
 "cloud", "2026-11-20 21:37", "pr-refresh.md", "rodneyg/ScreenHawk", "gpt-6.2-sol", "medium", "ScreenHawk", 45,
 tests_body("rodneyg/ScreenHawk", "content-to-background message passing",
            "Test that known messages are accepted, unknown messages are ignored, and replies have a stable shape. Mock chrome.runtime or the repo's existing shim.")),
("screenhawk-docs-privacy-and-listing-draft",
 "ScreenHawk: privacy policy and store listing drafts in docs",
 "cloud", "2026-11-20 21:37", "pr-refresh.md", "rodneyg/ScreenHawk", "gpt-6.2-sol", "medium", "ScreenHawk", 45,
 launch_body("rodneyg/ScreenHawk",
             "Add docs drafts for a privacy policy and a Chrome Web Store listing (name, short and long description, category). Mark them clearly as drafts. Do not submit anything to the Chrome Web Store, do not change DNS, and do not invent legal claims.")),

# 22:02-22:15
("screenhawk-tests-prompt-construction",
 "ScreenHawk: unit tests for prompt construction",
 "cloud", "2026-11-20 22:02", "pr-refresh.md", "rodneyg/ScreenHawk", "gpt-6.2-sol", "medium", "ScreenHawk", 45,
 tests_body("rodneyg/ScreenHawk", "prompt construction",
            "Test how the extension builds model prompts from page or user context. Use fixtures; do not call a live model API and do not require an API key.")),
("safedose-tests-dose-history-dates",
 "SafeDose: tests for dose history date formatting",
 "cloud", "2026-11-20 22:02", "pr-refresh.md", "rodneyg/SafeDose", "gpt-6.2-sol", "medium", "SafeDose", 45,
 tests_body("rodneyg/SafeDose", "dose history date formatting",
            "Cover timezone-safe display of dose history dates (same day, previous day, ISO parse, invalid input). Do not overlap the timezone-dose-logs test task already in ready/.")),

# 22:36-22:45
("screenhawk-tests-form-selector-heuristics",
 "ScreenHawk: tests for form field selector heuristics",
 "cloud", "2026-11-20 22:36", "pr-refresh.md", "rodneyg/ScreenHawk", "gpt-6.2-sol", "medium", "ScreenHawk", 45,
 tests_body("rodneyg/ScreenHawk", "form field selector heuristics",
            "If form-fill helpers exist, test how fields are chosen (label, name, type, fallback). Use HTML fixtures, not a live site. Do not overlap the issue #6 form-fill slice already in ready/; tests only.")),
("vouch-tests-identity-display",
 "Vouch: tests for verified identity display formatting",
 "cloud", "2026-11-20 22:36", "pr-refresh.md", "rodneyg/vouch", "gpt-6.2-sol", "medium", "Vouch", 45,
 tests_body("rodneyg/vouch", "verified identity display formatting",
            "Test how a verified name or handle is formatted for the badge or profile UI, including missing and overly long values.")),

# 23:05-23:16
("screenhawk-package-zip-and-icons",
 "ScreenHawk: package zip script and icon completeness check",
 "cloud", "2026-11-20 23:05", "pr-refresh.md", "rodneyg/ScreenHawk", "gpt-6.2-sol", "medium", "ScreenHawk", 45,
 launch_body("rodneyg/ScreenHawk",
             "Add a small script or npm job that builds an unpacked zip for manual install and a check that required icon sizes exist. Run the check in tests or CI-friendly form. Do not upload the zip, do not submit to the Chrome Web Store, and do not generate large raster assets.")),
("safedose-tests-reminder-scheduler",
 "SafeDose: tests for reminder or notification scheduling helpers",
 "cloud", "2026-11-20 23:05", "pr-refresh.md", "rodneyg/SafeDose", "gpt-6.2-sol", "medium", "SafeDose", 45,
 tests_body("rodneyg/SafeDose", "reminder or notification scheduling helpers",
            "If a reminder or notification helper exists, test schedule, cancel, and next-fire time with frozen clocks. If none exists, add the smallest pure helper used by an existing screen plus tests, not a new notification system.")),

# 23:21-23:36
("vouch-tests-badge-render",
 "Vouch: tests for badge rendering",
 "cloud", "2026-11-20 23:21", "pr-refresh.md", "rodneyg/vouch", "gpt-6.2-sol", "medium", "Vouch", 45,
 tests_body("rodneyg/vouch", "badge rendering",
            "Test badge or toolbar badge states (clear, vouched, error) with the existing UI or unit test setup. Do not overlap identity-display if you would otherwise repeat the same assertions.")),
("screenhawk-tests-onboarding-first-run",
 "ScreenHawk: tests for first-run onboarding",
 "cloud", "2026-11-20 23:21", "pr-refresh.md", "rodneyg/ScreenHawk", "gpt-6.2-sol", "medium", "ScreenHawk", 45,
 tests_body("rodneyg/ScreenHawk", "first-run onboarding",
            "Test that a first-run or onboarding flag shows the expected state once and stays dismissed after acknowledge. If no onboarding exists, add a tiny first-run flag helper plus tests, not a new marketing page.")),

# 23:41-midnight
("safedose-tests-offline-sync-queue",
 "SafeDose: tests for offline queue or sync helpers",
 "cloud", "2026-11-20 23:41", "pr-refresh.md", "rodneyg/SafeDose", "gpt-6.2-sol", "medium", "SafeDose", 45,
 tests_body("rodneyg/SafeDose", "offline queue or sync helpers",
            "If an offline or retry queue exists, test enqueue, flush, and failed-item retry with mocks. If none exists, add a tiny in-memory queue helper used by an existing save path plus tests, not a new networking layer.")),
("screenhawk-tests-icon-badge-state",
 "ScreenHawk: tests for icon or toolbar badge state",
 "cloud", "2026-11-20 23:41", "pr-refresh.md", "rodneyg/ScreenHawk", "gpt-6.2-sol", "medium", "ScreenHawk", 45,
 tests_body("rodneyg/ScreenHawk", "icon or toolbar badge state",
            "Test idle, active, and error badge or icon states if the extension sets them. If it does not, test a small state helper that maps those statuses to a label, plus evidence.")),
("vouch-tests-host-permissions",
 "Vouch: tests for host permission helpers",
 "cloud", "2026-11-20 23:50", "pr-refresh.md", "rodneyg/vouch", "gpt-6.2-sol", "medium", "Vouch", 45,
 tests_body("rodneyg/vouch", "host permission helpers",
            "Test helpers that check or request host permissions, including the denied path, with mocks. If no helper exists, add a narrow wrapper plus tests. Do not change live host_permissions unless a test proves one is unused.")),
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
    sys.path.insert(0, str(Q / "tools"))
    import stage_lint
    import task_ids

    planned = []
    for row in TASKS:
        slug = row[0]
        if taken_slug(slug):
            print("skip existing slug", slug)
            continue
        planned.append(row)
    ids = task_ids.allocate_task_ids(len(planned))
    print("allocating", [f"T-{n}" for n in ids])

    verify = (CLOUD_T / "VERIFY.sh").read_text()
    made = []
    board = []
    lint_fail = 0
    for n, row in zip(ids, planned):
        slug, title, lane, nb, pb, repo, model, effort, area, estimate, body = row
        tid = f"T-{n}"
        name = f"{tid}-{slug}"
        if already_exists(tid):
            print("exists, skip", tid)
            continue
        tmp = Q / "coordination" / name
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        board_line = f"Board row: {tid} on the Agent Task Board (Sheet {BOARD_SHEET}, tab Tasks)."
        extra = CLOUD_EXTRA.replace("{slug}", slug)
        goal = (
            f"\n\nGoal: {area}. Part of Rodney's 12-hour coverage plan for Nov 20, closing the "
            f"evening idle gap (staggered start {nb} ET so longer cloud work stays running "
            f"outside the Company-08 1:20-2:05 PM and Company-03 2:20-3:05 PM ET pauses).\n"
        )
        (tmp / "TASK.md").write_text(
            f"# {tid} {title}\n\n{board_line}\n\n{body}{extra}{goal}\n"
            + rules_from(CLOUD_T, "T-1378", tid)
        )
        (tmp / "APPROVED").write_text(f"{APPROVER}\n{APPROVED_AT}\nBoard row: {tid}\n")
        (tmp / "LANE").write_text(lane + "\n")
        (tmp / "MODEL").write_text(model + "\n")
        (tmp / "EFFORT").write_text(effort + "\n")
        (tmp / "ESTIMATE_MIN").write_text(str(estimate) + "\n")
        (tmp / "PLAYBOOK").write_text(pb + "\n")
        (tmp / "NOT_BEFORE").write_text(nb + "\n")
        (tmp / "REPO").write_text(repo + "\n")
        v = re.sub(r"T-1378\b", tid, verify)
        (tmp / "VERIFY.sh").write_text(v)
        os.chmod(tmp / "VERIFY.sh", 0o755)
        (tmp / "evidence").mkdir()
        dest = R / name
        issues = stage_lint.lint(tmp, Q)
        if issues:
            print("LINT FAIL before move", name, issues)
            made.append((tmp, dest, issues, tid, title, lane, model, area, nb))
            lint_fail += 1
            continue
        os.rename(tmp, dest)
        issues = stage_lint.lint(dest, Q)
        print("ready:", dest.name, "lint:", issues or "PASS")
        if issues:
            lint_fail += 1
        made.append((dest, dest, issues, tid, title, lane, model, area, nb))
        board.append([
            tid, "", title, f"See TASK.md in ready/{name}", area, "Ready",
            f"Codex {lane} ({model})", "2026-11-20 11:00 ET", "", "",
        ])

    stamp = "20261120-1100"
    tsv_path = Q / "next-queue" / f"pending-board-rows-{stamp}.tsv"
    json_path = Q / "next-queue" / f"pending-board-rows-{stamp}.json"
    header = ["ID","Linear ID","Title","Description / acceptance criteria","Product/Area","Status","Agent","Sent to agent","Done at","Turnaround"]
    lines = ["\t".join(header)]
    for row in board:
        lines.append("\t".join(row))
    tsv_path.write_text("\n".join(lines) + "\n")
    json_path.write_text(json.dumps(board, indent=2) + "\n")
    print("created_or_staged", len(made), "lint_fail", lint_fail, "board_rows", len(board))
    print("board", tsv_path)
    return 1 if lint_fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
