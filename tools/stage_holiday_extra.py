#!/usr/bin/env python3
"""Stage additional non-outreach holiday tasks for Thu Nov 26 - Sun Nov 29, 2026.

Covers:
- Product PRs + independent verification across SafeDose, Vouch, Phantom, ScreenHawk
- Job pipeline research + staged-but-unsent applications held for Mon Nov 30 09:00 ET
- Lead research + Monday copy drafts (deduped, excluded list honored, zero sends)
- System reliability checks (regression tests, disk hygiene, dedup audit, Monday precheck)
- Beat The Odds prep (Patreon bonus posts strictly from that week's recording only)
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import re
import sys
from collections import Counter
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

EXCL_TEXT = (
    "Company-01, Company-02, Company-03, Company-04, Company-05, Company-06, Company-07, Company-08, Company-09 Studios, Company-10, "
    "Company-11, FormerCo, PartnerCo, Person-01, Person-02"
)
HOLIDAY_DAYS = ("2026-11-26", "2026-11-27", "2026-11-28", "2026-11-29")

EXTRA_CATALOG = {
    "2026-11-26": [
        dict(
            agent="claude", work_type="copy-rewrite", area="Outreach",
            slug="holiday-26-claude-copy-gate-rewrite-batch1",
            title="Thanksgiving Copy Gate: rewrite held outreach items 1-9 with named decision makers & sourced facts",
            model="claude", lane="headless", kind="economic", category="analysis", estimate=25,
            not_before="2026-11-26 12:00",
            purpose="Run python3 ~/agent-queue/tools/copy_gate.py audit to inspect held outreach items 1-9 in send-queue.tsv / send-queue-holds.tsv / send-queue-bodies/. Research named decision makers (replacing generic support/info/partnerships addresses), source verified company facts with URLs, enforce Subject 'Topic - Name', and save passing rewritten drafts + metadata for Mon Nov 30 09:00 ET.",
            outcome="evidence/report.tsv + updated drafts passing copy_gate.py check (score >= 70); zero sends.",
            extra="Blackout rule: NEVER send emails during Thu-Sun. Exclude " + EXCL_TEXT + ".",
        ),
        dict(
            agent="codex", work_type="product-improvements", area="ScreenHawk",
            slug="holiday-26-codex-product-screenhawk-pr",
            title="Thanksgiving Product: ScreenHawk recording & export reliability PR + independent verification",
            model="gpt-6.2-sol", lane="headless", kind="pr", category="code", estimate=25,
            not_before="2026-11-26 09:00",
            purpose="Run tests in rodneyg/ScreenHawk, fix one concrete reliability or edge-case bug, open a focused PR with 5-part format, and independently verify the fix.",
            outcome="PR URL + evidence/report.tsv + evidence/test.log with independent verification output.",
            extra="No public posts, no spends. Keep PR small and focused.",
        ),
        dict(
            agent="claude", work_type="product-improvements", area="SafeDose",
            slug="holiday-26-claude-product-safedose-verify",
            title="Thanksgiving Product: SafeDose calculation edge-case PR + independent test verification (no promo)",
            model="claude", lane="headless", kind="pr", category="code", estimate=25,
            not_before="2026-11-26 09:30",
            purpose="Audit SafeDose calculation/dosing edge cases in rodneyg/SafeDose, add missing test coverage + fix in one focused PR, and run independent test verification.",
            outcome="PR URL (5-part format, never merge) + evidence/report.tsv + evidence/test.log.",
            extra="Internal code/tests only. NEVER promote SafeDose publicly.",
        ),
        dict(
            agent="claude", work_type="qualifying-applications", area="Jobs",
            slug="holiday-26-claude-jobs-pipeline-stage-mon",
            title="Thanksgiving Jobs Pipeline: Seed-Series C funding research & staged applications held for Mon Nov 30 9 AM ET",
            model="claude", lane="headless", kind="economic", category="analysis", estimate=30,
            not_before="2026-11-26 10:00",
            purpose="Source Seed to Series C funding news (honoring funnels/discovery-seen.tsv and dispatch/discovery-sources.json dedup), verify US-remote Senior+ $170K+ roles (no degree, no intro video, no required street address/phone), and stage unsent application packets + founder notes for Mon Nov 30 09:00 ET.",
            outcome="evidence/report.tsv + evidence/staged-monday.tsv with staged-but-unsent packets held for Mon Nov 30 09:00 ET; zero sends.",
            extra="No interview prep. Zero sends or outreach. Exclude " + EXCL_TEXT + ".",
        ),
        dict(
            agent="claude", work_type="lead-discovery", area="Income",
            slug="holiday-26-claude-leads-copy-monday",
            title="Thanksgiving Lead Research & Copy: qualify 10 fractional/AI buyers & draft Mon Nov 30 9 AM ET outreach",
            model="claude", lane="headless", kind="economic", category="analysis", estimate=30,
            not_before="2026-11-26 10:30",
            purpose="Discover 10 new B2B consulting buyers (deduped against sent-ledger.tsv and funnels/discovery-seen.tsv) and write personalized Monday Nov 30 09:00 ET copy drafts following style/rodney-voice.md.",
            outcome="evidence/report.tsv + evidence/monday-copy-drafts.tsv held for Mon Nov 30 09:00 ET; zero sends.",
            extra="Zero sends during blackout. Exclude " + EXCL_TEXT + ".",
        ),
        dict(
            agent="codex", work_type="system-reliability", area="System",
            slug="holiday-26-codex-system-reliability",
            title="Thanksgiving System Reliability: regression suite audit, open postmortem check, and launchd health",
            model="gpt-6.2-sol", lane="headless", kind="system", category="analysis", estimate=25,
            not_before="2026-11-26 11:00",
            purpose="Run safe read-only checks on tests/regressions/, state/postmortems.jsonl open items, and launchd agent status without mutating running locks or PAUSED.",
            outcome="evidence/report.tsv + evidence/test.log summarizing pass/fail counts and any concrete reliability gaps.",
            extra="Read-only on live dispatcher state; zero external sends.",
        ),
        dict(
            agent="claude", work_type="bto-prep", area="BeatTheOdds",
            slug="holiday-26-claude-bto-recording-check",
            title="Thanksgiving Beat The Odds Prep: verify this week's recording & transcript for Patreon bonus prep",
            model="claude", lane="headless", kind="economic", category="analysis", estimate=20,
            not_before="2026-11-26 11:30",
            purpose="Check Beat The Odds recordings/transcripts from this week only (playbooks/bto-chapters/, ~/bto-*, YouTube/Patreon library read-only) and validate chapter/transcript readiness with tools/bto_chapters.py.",
            outcome="evidence/report.tsv recording exact source episode/transcript found from this week (or cleanly noting none exists yet without inventing timestamps).",
            extra="Patreon bonus prep ONLY from this week's recording. Never invent timestamps, never publish, never promote SafeDose or Phantom.",
        ),
    ],
    "2026-11-27": [
        dict(
            agent="claude", work_type="copy-rewrite", area="Outreach",
            slug="holiday-27-claude-copy-gate-rewrite-batch2",
            title="Black Friday Copy Gate: rewrite held outreach items 10-18 with named decision makers & sourced facts",
            model="claude", lane="headless", kind="economic", category="analysis", estimate=25,
            not_before="2026-11-27 12:00",
            purpose="Run python3 ~/agent-queue/tools/copy_gate.py audit for held outreach items 10-18. Replace generic/no-fact drafts with named decision makers (sourced title URL), verified facts, concrete offers, and 'Topic - Name' subjects, held for Mon Nov 30 09:00 ET.",
            outcome="evidence/report.tsv + updated drafts passing copy_gate.py check (score >= 70); zero sends.",
            extra="Blackout rule: NEVER send emails during Thu-Sun. Exclude " + EXCL_TEXT + ".",
        ),
        dict(
            agent="codex", work_type="product-improvements", area="Vouch",
            slug="holiday-27-codex-product-vouch-pr",
            title="Black Friday Product: Vouch conversion/reliability fix PR + independent verification",
            model="gpt-6.2-sol", lane="headless", kind="pr", category="code", estimate=25,
            not_before="2026-11-27 09:00",
            purpose="Identify one high-impact UX, API, or test gap in rodneyg/vouch, open a focused PR (5-part format), and run independent automated verification.",
            outcome="PR URL + evidence/report.tsv + evidence/test.log.",
            extra="No standalone posts, no spends. SafeDose/Phantom never promoted.",
        ),
        dict(
            agent="claude", work_type="product-improvements", area="Phantom",
            slug="holiday-27-claude-product-phantom-pr",
            title="Black Friday Product: Phantom audio processing/test PR + independent verification (never merge, no promo)",
            model="claude", lane="headless", kind="pr", category="code", estimate=25,
            not_before="2026-11-27 09:30",
            purpose="Inspect rodneyg/Phantom test suite and error handling, fix one concrete bug or test gap in a focused PR, and run independent verification.",
            outcome="PR URL (5-part format, NEVER merge Phantom Audio Lab PRs) + evidence/report.tsv + evidence/test.log.",
            extra="NEVER merge Phantom Audio Lab PRs. NEVER promote Phantom publicly.",
        ),
        dict(
            agent="codex", work_type="qualifying-applications", area="Jobs",
            slug="holiday-27-codex-jobs-stage-mon-batch",
            title="Black Friday Jobs Pipeline: ATS probe & staged-but-unsent applications held for Mon Nov 30 9 AM ET",
            model="gpt-6.2-sol", lane="headless", kind="economic", category="analysis", estimate=25,
            not_before="2026-11-27 10:00",
            purpose="Probe Greenhouse/Lever/Ashby boards (honoring funnels/discovery-seen.tsv and Jobs sheet dedup) for US-remote Senior+ $170K+ roles without degree/video/address/phone requirements; stage unsent application + note packets for Mon Nov 30 09:00 ET.",
            outcome="evidence/report.tsv + evidence/staged-monday.tsv; zero sends.",
            extra="No interview prep. Zero sends. Exclude " + EXCL_TEXT + ".",
        ),
        dict(
            agent="codex", work_type="lead-discovery", area="Income",
            slug="holiday-27-codex-leads-copy-monday",
            title="Black Friday Lead Research & Copy: qualify 10 funding/HN leads & draft Mon Nov 30 9 AM ET outreach",
            model="gpt-6.2-sol", lane="headless", kind="economic", category="analysis", estimate=25,
            not_before="2026-11-27 10:30",
            purpose="Find 10 verified engineering/AI buyers from recent Seed-Series C or HN/GitHub sources (deduped against sent-ledger.tsv and funnels/discovery-seen.tsv) and write tailored Mon Nov 30 09:00 ET copy drafts.",
            outcome="evidence/report.tsv + evidence/monday-copy-drafts.tsv; zero sends.",
            extra="Zero sends during blackout. Exclude " + EXCL_TEXT + ".",
        ),
        dict(
            agent="codex", work_type="system-reliability", area="System",
            slug="holiday-27-codex-system-disk-hygiene",
            title="Black Friday System Reliability: disk growth audit & safe cache cleanup dry-run",
            model="gpt-6.2-sol", lane="headless", kind="system", category="analysis", estimate=20,
            not_before="2026-11-27 11:00",
            purpose="Measure disk free GiB and largest regenerable dirs under ~/ and ~/agent-queue, run tools/disk_cleanup.py --dry-run, and verify buffer headroom above 15 GiB.",
            outcome="evidence/report.tsv with top space consumers and safe cleanup recommendations.",
            extra="Never delete browser profiles, LastPass, Messages, or active task folders.",
        ),
        dict(
            agent="claude", work_type="bto-prep", area="BeatTheOdds",
            slug="holiday-27-claude-bto-patreon-bonus-draft",
            title="Black Friday Beat The Odds Prep: draft Patreon bonus post strictly from this week's recording",
            model="claude", lane="headless", kind="economic", category="analysis", estimate=25,
            not_before="2026-11-27 11:30",
            purpose="Using ONLY this week's Beat The Odds recording/transcript verified in Thu prep (follow playbooks/patreon-post.md), draft one Patreon bonus post in Rodney's voice with zero invented details.",
            outcome="evidence/report.tsv + evidence/patreon-bonus-draft.md (dash-free); zero publishes.",
            extra="Patreon bonus post ONLY from that week's recording. If no recording from this week exists, document BLOCKED/no-recording cleanly without fabricating. Zero publishes.",
        ),
    ],
    "2026-11-28": [
        dict(
            agent="claude", work_type="copy-rewrite", area="Outreach",
            slug="holiday-28-claude-copy-gate-rewrite-batch3",
            title="Saturday Copy Gate: rewrite held outreach items 19-27 with named decision makers & sourced facts",
            model="claude", lane="headless", kind="economic", category="analysis", estimate=25,
            not_before="2026-11-28 12:00",
            purpose="Run python3 ~/agent-queue/tools/copy_gate.py audit for held outreach items 19-27. Find named decision makers, verify company facts and URLs, eliminate filler, enforce 'Topic - Name' subjects, and test each rewritten item with copy_gate.py check for Mon Nov 30 09:00 ET.",
            outcome="evidence/report.tsv + updated drafts passing copy_gate.py check (score >= 70); zero sends.",
            extra="Blackout rule: NEVER send emails during Thu-Sun. Exclude " + EXCL_TEXT + ".",
        ),
        dict(
            agent="codex", work_type="product-improvements", area="ScreenHawk",
            slug="holiday-28-codex-product-screenhawk-verify",
            title="Saturday Product: ScreenHawk test & workflow reliability PR + independent verification",
            model="gpt-6.2-sol", lane="headless", kind="pr", category="code", estimate=25,
            not_before="2026-11-28 09:00",
            purpose="Fix one concrete edge case or flaky test in rodneyg/ScreenHawk, open a small focused PR (5-part format), and run independent verification.",
            outcome="PR URL + evidence/report.tsv + evidence/test.log.",
            extra="No public promotion or spending.",
        ),
        dict(
            agent="claude", work_type="product-improvements", area="SafeDose",
            slug="holiday-28-claude-product-safedose-pr",
            title="Saturday Product: SafeDose accessibility/regression fix PR + independent verification (no promo)",
            model="claude", lane="headless", kind="pr", category="code", estimate=25,
            not_before="2026-11-28 09:30",
            purpose="Verify rodneyg/SafeDose tests/accessibility checks, open one small PR (5-part format, never merge) fixing a real gap, and capture independent verification output.",
            outcome="PR URL + evidence/report.tsv + evidence/test.log.",
            extra="NEVER promote SafeDose publicly.",
        ),
        dict(
            agent="claude", work_type="qualifying-applications", area="Jobs",
            slug="holiday-28-claude-jobs-pipeline-stage-mon",
            title="Saturday Jobs Pipeline: expand Seed-Series C sourcing & stage Mon Nov 30 9 AM ET applications",
            model="claude", lane="headless", kind="economic", category="analysis", estimate=30,
            not_before="2026-11-28 10:00",
            purpose="Find fresh US-remote Senior+ $170K+ roles from Seed-Series C funding news and public ATS feeds (deduped against funnels/discovery-seen.tsv), and stage unsent packets for Mon Nov 30 09:00 ET.",
            outcome="evidence/report.tsv + evidence/staged-monday.tsv; zero sends.",
            extra="No interview prep. No degree/intro-video/address/phone roles. Exclude " + EXCL_TEXT + ".",
        ),
        dict(
            agent="claude", work_type="lead-discovery", area="Income",
            slug="holiday-28-claude-leads-copy-monday",
            title="Saturday Lead Research & Copy: qualify 10 product/AI leads & validate Mon Nov 30 9 AM ET copy",
            model="claude", lane="headless", kind="economic", category="analysis", estimate=30,
            not_before="2026-11-28 10:30",
            purpose="Qualify 10 fresh buyers (deduped against sent-ledger.tsv and funnels/discovery-seen.tsv), draft Monday Nov 30 09:00 ET outreach copy, and test copy against lint/send-guard rules without sending.",
            outcome="evidence/report.tsv + evidence/monday-copy-drafts.tsv; zero sends.",
            extra="Zero sends during blackout. Exclude " + EXCL_TEXT + ".",
        ),
        dict(
            agent="codex", work_type="system-reliability", area="System",
            slug="holiday-28-codex-system-dedup-audit",
            title="Saturday System Reliability: reservation, dedup ledger, and queue hygiene audit",
            model="gpt-6.2-sol", lane="headless", kind="system", category="analysis", estimate=25,
            not_before="2026-11-28 11:00",
            purpose="Audit dispatch/task-ids-reserved.tsv, funnels/discovery-seen.tsv, sent-ledger.tsv, and next-queue/ lint results for collisions or stale locks.",
            outcome="evidence/report.tsv detailing any collisions, stale locks, or lint issues found.",
            extra="Read-only audit; zero external sends.",
        ),
        dict(
            agent="codex", work_type="bto-prep", area="BeatTheOdds",
            slug="holiday-28-codex-bto-factcheck-chapters",
            title="Saturday Beat The Odds Prep: fact-check Patreon bonus draft & chapter timestamps against recording",
            model="gpt-6.2-sol", lane="headless", kind="economic", category="analysis", estimate=20,
            not_before="2026-11-28 11:30",
            purpose="Fact-check the Friday Patreon bonus post draft against this week's Beat The Odds recording transcript and run tools/bto_chapters.py + unittest test_bto_chapters.",
            outcome="evidence/report.tsv + evidence/test.log verifying factual accuracy and dash-free formatting; zero publishes.",
            extra="Only from that week's recording. Never invent times, never publish.",
        ),
    ],
    "2026-11-29": [
        dict(
            agent="claude", work_type="copy-rewrite", area="Outreach",
            slug="holiday-29-claude-copy-gate-rewrite-batch4",
            title="Sunday Copy Gate: rewrite held outreach items 28-33 & final Monday copy_gate audit",
            model="claude", lane="headless", kind="economic", category="analysis", estimate=25,
            not_before="2026-11-29 12:00",
            purpose="Rewrite remaining held outreach items 28-33 with named decision makers, sourced facts, and specific offers, then run python3 ~/agent-queue/tools/copy_gate.py audit across all Monday-held items to confirm readiness for Mon Nov 30 09:00 ET.",
            outcome="evidence/report.tsv + updated drafts passing copy_gate.py check (score >= 70); zero sends.",
            extra="Blackout rule: NEVER send emails during Thu-Sun. Exclude " + EXCL_TEXT + ".",
        ),
        dict(
            agent="codex", work_type="product-improvements", area="Vouch",
            slug="holiday-29-codex-product-vouch-verify",
            title="Sunday Product: Vouch live preview & regression PR + independent verification",
            model="gpt-6.2-sol", lane="headless", kind="pr", category="code", estimate=25,
            not_before="2026-11-29 09:00",
            purpose="Run Vouch tests and preview checks, fix one real issue in rodneyg/vouch in a focused PR (5-part format), and record independent verification.",
            outcome="PR URL + evidence/report.tsv + evidence/test.log.",
            extra="No standalone posts, no spends.",
        ),
        dict(
            agent="claude", work_type="product-improvements", area="Phantom",
            slug="holiday-29-claude-product-phantom-verify",
            title="Sunday Product: Phantom test coverage & build audit PR (never merge, no promo)",
            model="claude", lane="headless", kind="pr", category="code", estimate=25,
            not_before="2026-11-29 09:30",
            purpose="Run Phantom tests/build checks, add one targeted test/bugfix PR in rodneyg/Phantom (5-part format), and independently verify.",
            outcome="PR URL (NEVER merge Phantom Audio Lab PRs) + evidence/report.tsv + evidence/test.log.",
            extra="NEVER merge Phantom Audio Lab PRs. NEVER promote Phantom publicly.",
        ),
        dict(
            agent="codex", work_type="qualifying-applications", area="Jobs",
            slug="holiday-29-codex-jobs-mon-ready-audit",
            title="Sunday Jobs Pipeline: audit staged-but-unsent Mon Nov 30 9 AM ET application packets",
            model="gpt-6.2-sol", lane="headless", kind="economic", category="analysis", estimate=25,
            not_before="2026-11-29 10:00",
            purpose="Audit all Thu-Sat staged-but-unsent application packets for Monday Nov 30 09:00 ET: confirm US remote=Remote, $170K+ floor, no degree/video/address/phone traps, zero exclusions, and zero duplicates against Jobs sheet.",
            outcome="evidence/report.tsv with clean Monday 9 AM ET launch roster; zero sends.",
            extra="No interview prep. Zero sends. Exclude " + EXCL_TEXT + ".",
        ),
        dict(
            agent="claude", work_type="lead-discovery", area="Income",
            slug="holiday-29-claude-leads-monday-surge-v2",
            title="Sunday Lead Research & Copy: final 10 qualified buyers & Mon Nov 30 9 AM ET outreach pack",
            model="claude", lane="headless", kind="economic", category="analysis", estimate=30,
            not_before="2026-11-29 10:30",
            purpose="Qualify 10 fresh buyers (replacing T-17281 slot, deduped against sent-ledger.tsv and funnels/discovery-seen.tsv) and prepare verified Monday Nov 30 09:00 ET copy drafts.",
            outcome="evidence/report.tsv + evidence/monday-copy-drafts.tsv held for Mon Nov 30 09:00 ET; zero sends.",
            extra="Zero sends during blackout. Exclude " + EXCL_TEXT + ".",
        ),
        dict(
            agent="codex", work_type="system-reliability", area="System",
            slug="holiday-29-codex-system-monday-precheck",
            title="Sunday System Reliability: pre-Monday send-gate, board flush, and regression check",
            model="gpt-6.2-sol", lane="headless", kind="system", category="analysis", estimate=25,
            not_before="2026-11-29 11:00",
            purpose="Verify tools/holidays.py contact_gate for Mon Nov 30 09:00 ET, run tools/board_row_flush.py --dry-run, and run core regression tests without modifying live state.",
            outcome="evidence/report.tsv + evidence/test.log confirming Monday readiness.",
            extra="Zero sends, zero live mutations.",
        ),
        dict(
            agent="claude", work_type="bto-prep", area="BeatTheOdds",
            slug="holiday-29-claude-bto-monday-pack",
            title="Sunday Beat The Odds Prep: finalize verified Patreon bonus post packet from this week's recording",
            model="claude", lane="headless", kind="economic", category="analysis", estimate=20,
            not_before="2026-11-29 11:30",
            purpose="Compile the fact-checked Patreon bonus post draft (strictly from this week's recording) with playbooks/patreon-post.md verification checklist for Monday review.",
            outcome="evidence/report.tsv + evidence/patreon-bonus-packet.md; zero publishes.",
            extra="Patreon bonus post ONLY from that week's recording. Zero publishes, no SafeDose or Phantom promotion.",
        ),
    ],
}


def _existing_slugs(queue: Path) -> set[str]:
    slugs = set()
    roots = [queue / "ready", queue / "next-queue", queue / "completed", Path.home()]
    for r in roots:
        if not r.is_dir():
            continue
        for d in r.iterdir():
            if d.is_dir() and d.name.startswith("T-"):
                slugs.add(re.sub(r"^T-\d+[a-z]?-", "", d.name))
    return slugs


def _verify_script() -> str:
    return (
        "#!/bin/bash\nset -euo pipefail\ncd \"$(dirname \"$0\")\"\n"
        "test -f RESULT.md\n"
        "head -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$'\n"
        "grep -Fxq '## How we verified' RESULT.md\n"
        "if ! head -1 RESULT.md | grep -q '^STATUS: SUCCESS$'; then echo \"NOT-COMPLETED\"; exit 1; fi\n"
        "test -s evidence/report.tsv\n"
        "test $(wc -l < evidence/report.tsv) -ge 2\n"
        "python3 - <<'VPY'\nfrom pathlib import Path\n"
        "for p in ('RESULT.md', 'evidence/report.tsv'):\n"
        "    t = Path(p).read_text(errors='ignore')\n"
        "    assert '\\u2014' not in t and '\\u2013' not in t, p + ' contains dash'\n"
        "VPY\n"
        "python3 ~/agent-queue/tools/check_task_evidence.py \"$PWD\"\n"
        "echo PASS\n"
    )


def stage_extra(queue: Path, dry_run: bool = False) -> dict:
    import stage_lint
    from task_ids import allocate_task_ids

    queue = Path(queue)
    ready = queue / "ready"
    ready.mkdir(parents=True, exist_ok=True)
    existing = _existing_slugs(queue)

    to_stage = []
    skipped = []
    for day in HOLIDAY_DAYS:
        for item in EXTRA_CATALOG.get(day, []):
            if item["slug"] in existing:
                skipped.append({"day": day, "slug": item["slug"]})
                continue
            to_stage.append((day, item))

    if to_stage and not dry_run:
        tids = allocate_task_ids(len(to_stage))
    else:
        tids = list(range(99500, 99500 + len(to_stage)))

    now_str = dt.datetime.now(ET).strftime("%Y-%m-%d %H:%M")
    staged = []
    board_rows = []
    for num, (day, item) in zip(tids, to_stage):
        tid = f"T-{num}"
        folder_name = f"{tid}-{item['slug']}"
        folder = ready / folder_name
        task_md = (
            f"# {tid}: {item['title']}\n\n"
            f"Purpose: {item['purpose']}\n"
            f"Outcome: {item['outcome']}\n"
            f"Work type: {item['work_type']}\n"
            f"Holiday day: {day} (non-outreach work only; cold outreach resumes Mon Nov 30 09:00 ET)\n"
            f"Source: stage_holiday_extra.py ({day})\n"
            f"{item['extra']}\n\n"
            "## Rules\n"
            f"- Board row: {tid}\n"
            "- No cold outreach, no standalone posts, no spending, no everyday Chrome, no interview prep, no PII/address/phone disclosure.\n"
            "- Never promote SafeDose or Phantom. Never merge Phantom Audio Lab PRs.\n"
            f"- Never contact or apply to: {EXCL_TEXT}.\n"
            "- Honor existing reservations and dedup (check funnels/discovery-seen.tsv, sent-ledger.tsv, dispatch/discovery-sources.json).\n"
            + ("- After opening a PR, use the 5-part PR format and run python3 ~/agent-queue/tools/pr_body_check.py on the PR body.\n" if item["kind"] == "pr" else "")
            + "- Finish with RESULT.md starting with STATUS: SUCCESS|BLOCKED|FAILED and section `## How we verified`. No em or en dashes.\n"
        )
        assert "\u2013" not in task_md and "\u2014" not in task_md, f"dash in {tid}"
        if not dry_run:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "TASK.md").write_text(task_md, encoding="utf-8")
            (folder / "LANE").write_text(item["lane"] + "\n", encoding="utf-8")
            (folder / "MODEL").write_text(item["model"] + "\n", encoding="utf-8")
            (folder / "KIND").write_text(item["kind"] + "\n", encoding="utf-8")
            (folder / "CATEGORY").write_text(item["category"] + "\n", encoding="utf-8")
            (folder / "AREA").write_text(item["area"] + "\n", encoding="utf-8")
            (folder / "VALUE").write_text("A\n" if item["work_type"] in ("product-improvements", "qualifying-applications", "lead-discovery") else "B\n", encoding="utf-8")
            (folder / "ESTIMATE_MIN").write_text(str(item["estimate"]) + "\n", encoding="utf-8")
            (folder / "APPROVED").write_text(
                f"Approved by: Example Owner (Thanksgiving holiday non-outreach queue)\n"
                f"Approved at: {now_str}\n"
                f"Board row: {tid}\n",
                encoding="utf-8",
            )
            (folder / "NOT_BEFORE").write_text(item["not_before"] + "\n", encoding="utf-8")
            (folder / "NB_HARD").write_text(f"holiday-day:{day}\n", encoding="utf-8")
            (folder / "HOLIDAY_DAY").write_text(day + "\n", encoding="utf-8")
            (folder / "WORK_TYPE").write_text(item["work_type"] + "\n", encoding="utf-8")
            (folder / "AGENT_TARGET").write_text(item["agent"] + "\n", encoding="utf-8")
            (folder / "evidence").mkdir(exist_ok=True)
            vpath = folder / "VERIFY.sh"
            vpath.write_text(_verify_script(), encoding="utf-8")
            vpath.chmod(0o755)
            lint_errs = stage_lint.lint(folder, queue)
            if lint_errs:
                raise RuntimeError(f"stage_lint failed for {folder_name}: {lint_errs}")
        agent_label = "Claude (Mini)" if item["agent"] == "claude" else "Codex headless (gpt-6.2-sol)"
        board_rows.append([
            tid, "", item["title"], f"See TASK.md in ready/{folder_name}",
            item["area"], "Ready", agent_label, f"{now_str} ET", "", ""
        ])
        staged.append({"id": tid, "day": day, "work_type": item["work_type"], "area": item["area"], "agent": item["agent"], "estimate": item["estimate"], "folder": folder_name})

    board_tsv = None
    if board_rows and not dry_run:
        stamp = dt.datetime.now(ET).strftime("%Y%m%d-%H%M")
        board_tsv = queue / "next-queue" / f"pending-board-rows-{stamp}-holiday-extra.tsv"
        with board_tsv.open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, delimiter="\t", lineterminator="\n")
            w.writerow(["ID", "Linear ID", "Title", "Description / acceptance criteria", "Product/Area", "Status", "Agent", "Sent to agent", "Done at", "Turnaround"])
            w.writerows(board_rows)

    return {
        "dry_run": dry_run,
        "staged_count": len(staged),
        "skipped_count": len(skipped),
        "board_tsv": str(board_tsv) if board_tsv else None,
        "staged": staged,
        "skipped": skipped,
    }


def summarize_ready(queue: Path) -> dict:
    ready = Path(queue) / "ready"
    by_day = {d: Counter() for d in HOLIDAY_DAYS}
    by_cat = Counter()
    total = 0
    total_min = 0
    for p in sorted(ready.iterdir()):
        if not p.is_dir():
            continue
        hd = (p / "HOLIDAY_DAY").read_text().strip() if (p / "HOLIDAY_DAY").is_file() else ""
        if hd not in by_day:
            continue
        wt = (p / "WORK_TYPE").read_text().strip() if (p / "WORK_TYPE").is_file() else "unknown"
        est = int((p / "ESTIMATE_MIN").read_text().strip()) if (p / "ESTIMATE_MIN").is_file() else 25
        by_day[hd][wt] += 1
        by_cat[wt] += 1
        total += 1
        total_min += est
    return {
        "total_holiday_ready": total,
        "total_est_min": total_min,
        "by_day_total": {d: sum(c.values()) for d, c in by_day.items()},
        "by_day_category": {d: dict(sorted(c.items())) for d, c in by_day.items()},
        "by_category_total": dict(sorted(by_cat.items())),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--summary-only", action="store_true")
    args = ap.parse_args(argv)
    q = Path(args.queue)
    if args.summary_only:
        print(json.dumps(summarize_ready(q), indent=2))
        return 0
    res = stage_extra(q, dry_run=args.dry_run)
    res["ready_summary"] = summarize_ready(q)
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
