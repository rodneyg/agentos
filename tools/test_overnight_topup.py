#!/usr/bin/env python3
"""Tests for tools/overnight_topup.py (Rodney Nov 20 2026 5:44-5:48 PM ET).

Covers: under-target triggers top-up, at-target does nothing, runs once per
date, exclusions respected, no approval gate, SEEDS.md consumption, and
coverage math against sustainable overnight concurrency 8 (not HEADLESS_CAP 16).
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

os.environ["HG_SELFTEST"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent))

import overnight_topup as ot  # noqa: E402

FAILS = []
EVENING = datetime(2026, 11, 20, 21, 45)
DAYTIME = datetime(2026, 11, 20, 17, 45)


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def log(task, event, detail):
    pass


def make_queue():
    tmp = Path(tempfile.mkdtemp(prefix="overnight-topup-"))
    queue = tmp / "agent-queue"
    home = tmp / "home"
    for sub in ("ready", "next-queue", "held", "parked", "completed", "dispatch", "handoffs"):
        (queue / sub).mkdir(parents=True)
    home.mkdir(parents=True)
    return tmp, queue, home


def write_job(root: Path, name: str, minutes: int, lane: str = "headless"):
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "ESTIMATE_MIN").write_text(f"{minutes}\n", encoding="utf-8")
    (folder / "LANE").write_text(lane + "\n", encoding="utf-8")
    (folder / "TASK.md").write_text(f"# {name}\n", encoding="utf-8")
    return folder


def fake_stage(queue: Path, specs: list, want_minutes: int, start_id: int = 9000):
    staged = []
    nxt = queue / "next-queue"
    nxt.mkdir(parents=True, exist_ok=True)
    running = 0
    n = start_id
    for spec in specs:
        if running >= want_minutes:
            break
        tid = f"T-{n}"
        n += 1
        folder = nxt / f"{tid}-{spec['slug']}"
        folder.mkdir(parents=True)
        (folder / "evidence").mkdir(exist_ok=True)
        (folder / "TASK.md").write_text(
            f"# {tid} {spec['title']}\n\nBoard row: {tid}\n\n{spec.get('body','')}\n",
            encoding="utf-8",
        )
        (folder / "APPROVED").write_text(
            f"Approved by: {ot.APPROVED_BY}\nApproved at: 2026-11-20 21:45\nBoard row: {tid}\n",
            encoding="utf-8",
        )
        (folder / "LANE").write_text((spec.get("lane") or "headless") + "\n", encoding="utf-8")
        (folder / "ESTIMATE_MIN").write_text(str(int(spec.get("estimate") or 25)) + "\n", encoding="utf-8")
        (folder / "VERIFY.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        (folder / "VERIFY.sh").chmod(0o755)
        staged.append({
            "id": tid,
            "folder": folder,
            "estimate": int(spec.get("estimate") or 25),
            "slug": spec["slug"],
            "seed": spec.get("seed"),
            "title": spec["title"],
        })
        running += int(spec.get("estimate") or 25)
    return staged


def extra_job(slug, title, estimate=150, category="code", body=""):
    return ot._spec(
        slug=slug,
        title=title,
        purpose="Injected pipeline work for the test.",
        outcome="The injected item is done, with evidence.",
        verify="RESULT.md and evidence/ exist.",
        estimate=estimate,
        keys=[f"inject:{slug}"],
        source="inject",
        extra=body or "Injected candidate.",
        category=category,
    )


SEEDS_MD = """
## Seeds from Nov 20, 2026 (Rodney, 5:48 PM ET) - stage into tonight's overnight batch
1. Real bottleneck is Chrome tabs and dying jobs, not raw job count (cleanup dropped load ~12 to ~8). Ongoing work: tab hygiene (chrome_reaper caps, exit traps, renderer leak checks) and job-liveness checks (watchdog accuracy, incl. false ALERT-DEAD on held iMessage handoffs).
2. Quota exhaustion and sign-out events silently kill lanes mid-day. Build fast detection + alerting (raise_alert.py, reaches Rodney and Chief of Staff) for Gemini quota/429 limits and LinkedIn/Google/Dice/Otta/Indeed/ZipRecruiter sign-outs, with tests.
3. The 12-hour pace needs a deliberate top-up list of real work, not only the generator. Keep a maintained top-up list (next-queue/TOPUP.md) of real pipeline items ready to add when the pace check projects a shortfall.
4. Draft a reply to Person-01 at FormerCo / PartnerCo about a partnership.
"""


def alerts_box():
    calls = []

    def alert_fn(queue, kind, reason, dry_run=False):
        calls.append({"queue": queue, "kind": kind, "reason": reason, "dry_run": dry_run})
        return {"kind": kind, "wrote": True, "imsg": "mock"}

    return calls, alert_fn


def test_under_target_triggers_topup():
    _, queue, home = make_queue()
    write_job(queue / "ready", "T-100-existing", 60)
    (queue / "next-queue" / "SEEDS.md").write_text(SEEDS_MD, encoding="utf-8")
    # cap=1 needs 8h = 480 min. Have 60. Seeds are 90+90+45=225, plus extras.
    extras = [
        extra_job("safedose-412", "SafeDose issue 412 dosing answers", 120),
        extra_job("screenhawk-checklist", "ScreenHawk launch checklist", 80),
    ]
    calls, alert_fn = alerts_box()
    result = ot.maybe_run(
        queue, log=log, dry_run=False, force=True, now=EVENING, cap=1,
        home=home, discover_fn=lambda: extras, stage_fn=fake_stage,
        alert_fn=alert_fn, free=20.0,
    )
    check(result["action"] in {"topup", "shortfall"}, f"under-target action is a top-up attempt (got {result['action']})")
    check(len(result["staged"]) >= 3, f"under-target staged jobs (got {result['staged']})")
    # Seeds first
    slugs = [d["slug"] for d in result.get("staged_detail") or []]
    if not slugs:
        # fake_stage puts slug on staged items; maybe_run copies to staged_detail
        slugs = []
    check(
        result["staged_detail"][0]["slug"] == "tab-hygiene-job-liveness",
        f"first staged job is seed 1 tab hygiene (got {result.get('staged_detail')})",
    )
    check(result["have_minutes"] == 60, f"saw existing 60 min (got {result['have_minutes']})")
    check(result["coverage_hours"] > result.get("have_minutes", 0) / 60, "coverage rose after staging")
    check(result["approval_gate"] is False, "no approval gate flag")
    return queue, result, calls


def test_at_target_does_nothing():
    _, queue, home = make_queue()
    # cap=1, 8 hours = 480 minutes already staged
    write_job(queue / "ready", "T-200-full", 480)
    (queue / "next-queue" / "SEEDS.md").write_text(SEEDS_MD, encoding="utf-8")
    calls, alert_fn = alerts_box()
    result = ot.maybe_run(
        queue, log=log, dry_run=False, force=True, now=EVENING, cap=1,
        home=home, discover_fn=lambda: [extra_job("should-not-stage", "Should not stage", 90)],
        stage_fn=fake_stage, alert_fn=alert_fn, free=20.0,
    )
    check(result["action"] == "at-target", f"at-target action (got {result['action']})")
    check(result["staged"] == [], f"at-target stages nothing (got {result['staged']})")
    check(not (queue / "next-queue" / "SEEDS-consumed.tsv").exists(), "at-target does not consume seeds")
    check(not calls, "at-target does not alert")
    check((queue / "dispatch" / "overnight-topup-2026-11-20.marker").is_file(), "at-target still writes the daily marker")
    return queue, result


def test_once_per_date(queue_from_first=None):
    if queue_from_first is None:
        _, queue, home = make_queue()
        write_job(queue / "ready", "T-100-existing", 60)
        (queue / "next-queue" / "SEEDS.md").write_text(SEEDS_MD, encoding="utf-8")
        ot.maybe_run(
            queue, log=log, dry_run=False, force=True, now=EVENING, cap=1,
            home=home, discover_fn=lambda: [extra_job("one", "One more item", 400)],
            stage_fn=fake_stage, alert_fn=alerts_box()[1], free=20.0,
        )
    else:
        queue = queue_from_first
        home = queue.parent / "home"
        if not home.exists():
            home.mkdir()
    first_marker = queue / "dispatch" / "overnight-topup-2026-11-20.marker"
    check(first_marker.is_file(), "marker exists after first run")
    before = [p.name for p in (queue / "next-queue").iterdir() if p.is_dir() and p.name.startswith("T-")]
    result = ot.maybe_run(
        queue, log=log, dry_run=False, force=True, now=EVENING, cap=1,
        home=home, discover_fn=lambda: [extra_job("two", "Second run item", 400)],
        stage_fn=fake_stage, alert_fn=alerts_box()[1], free=20.0,
    )
    after = [p.name for p in (queue / "next-queue").iterdir() if p.is_dir() and p.name.startswith("T-")]
    check(result["action"] == "skip", f"second run same date skips (got {result['action']})")
    check("already ran" in result["reason"], f"skip reason mentions marker ({result['reason']})")
    check(before == after, "second run did not stage more folders")
    return result


def test_exclusions():
    _, queue, home = make_queue()
    write_job(queue / "ready", "T-100-existing", 60)
    # No seeds so only extras are considered
    blocked = [
        extra_job("person-01", "Draft a reply to Person-01", 120, category="draft",
                  body="Person-01 at FormerCo"),
        extra_job("bp", "Outreach to FormerCo about a deal", 120, category="draft"),
        extra_job("imm", "Partner with PartnerCo", 120, category="draft"),
        extra_job("send", "Send a follow-up email to a recruiter", 60, category="send"),
        extra_job("buy", "Buy the Seeed Studio cases", 60, category="purchase"),
        extra_job("prep", "Interview prep for tomorrow", 60, category="interview-prep"),
    ]
    safe = extra_job("safedose-ok", "SafeDose issue 412 dosing answers", 400, category="code")
    calls, alert_fn = alerts_box()
    result = ot.maybe_run(
        queue, log=log, dry_run=False, force=True, now=EVENING, cap=1,
        home=home, discover_fn=lambda: blocked + [safe],
        stage_fn=fake_stage, alert_fn=alert_fn, free=20.0,
    )
    slugs = {d["slug"] for d in result.get("staged_detail") or []}
    titles = " ".join(d.get("title", "") for d in result.get("staged_detail") or [])
    check("safedose-ok" in slugs, f"safe pipeline item was staged (got {slugs})")
    for bad in ("person-01", "bp", "imm", "send", "buy", "prep"):
        check(bad not in slugs, f"excluded slug {bad} was not staged")
    for word in ("Person-01", "FormerCo", "PartnerCo", "Seeed", "Interview prep", "follow-up email"):
        check(word not in titles, f"excluded text {word!r} was not staged")
    reasons = " ".join(b.get("reason", "") for b in result.get("blocked") or [])
    check("person-01" in reasons.lower() or "person-01" in reasons.lower() or "no-go" in reasons.lower()
          or any("person-01" in (b.get("slug") or "") or "person-01" in (b.get("title") or "").lower()
                 for b in result.get("blocked") or []),
          f"Person-01 landed in blocked list: {result.get('blocked')}")
    return result


def test_no_approval_gate(queue, result):
    check(result.get("approval_gate") is False, "result.approval_gate is False")
    # Since the Nov 20 promote step, staged jobs move next-queue -> ready; look in both.
    ids = {d["id"] for d in result.get("staged_detail") or []}
    staged_dirs = [
        p for root in ("next-queue", "ready") for p in (queue / root).iterdir()
        if p.is_dir() and p.name.startswith("T-") and any(p.name.startswith(i + "-") for i in ids)
    ]
    check(len(staged_dirs) >= 1, "at least one staged job was written to next-queue or promoted to ready")
    for folder in staged_dirs:
        approved = folder / "APPROVED"
        check(approved.is_file(), f"{folder.name} has APPROVED")
        if approved.is_file():
            lines = [ln for ln in approved.read_text(encoding="utf-8").splitlines() if ln.strip()]
            check(len(lines) == 3, f"{folder.name} APPROVED has 3 lines (got {lines})")
            check(lines[0].startswith("Approved by:"), f"{folder.name} Approved by line")
            check(lines[2].startswith("Board row:"), f"{folder.name} Board row line")
        check(not (folder / "HOLD").exists(), f"{folder.name} has no HOLD")
        check(not (folder / "NEEDS_APPROVAL").exists(), f"{folder.name} has no NEEDS_APPROVAL")
        check("held" not in folder.parts, f"{folder.name} is not under held/")
    held = list((queue / "held").iterdir()) if (queue / "held").exists() else []
    check(held == [], f"held/ stayed empty (got {held})")


def test_seeds_consumption():
    _, queue, home = make_queue()
    write_job(queue / "ready", "T-100-existing", 60)
    (queue / "next-queue" / "SEEDS.md").write_text(SEEDS_MD, encoding="utf-8")
    # Pre-consume nothing. Seed 4 is Person-01 and must not be staged or consumed.
    parsed = ot.parse_seeds(SEEDS_MD)
    check(len(parsed) == 4, f"parsed 4 seed items (got {len(parsed)})")
    unconsumed = ot.unconsumed_seeds(queue)
    check(len(unconsumed) == 4, f"all 4 seeds start unconsumed (got {len(unconsumed)})")
    check(unconsumed[0]["slug"] == "tab-hygiene-job-liveness", "seed 1 slug")
    check(unconsumed[1]["slug"] == "quota-signout-detection", "seed 2 slug")
    check(unconsumed[2]["slug"] == "topup-list-maintenance", "seed 3 slug")

    extras = [extra_job("pipeline-fill", "SafeDose follow-on work", 200)]
    result = ot.maybe_run(
        queue, log=log, dry_run=False, force=True, now=EVENING, cap=1,
        home=home, discover_fn=lambda: extras, stage_fn=fake_stage,
        alert_fn=alerts_box()[1], free=20.0,
    )
    consumed = set(result.get("consumed_seeds") or [])
    check("tab-hygiene-job-liveness" in consumed, "seed 1 consumed after staging")
    check("quota-signout-detection" in consumed, "seed 2 consumed after staging")
    check("topup-list-maintenance" in consumed, "seed 3 consumed after staging")
    check("person-01" not in "".join(consumed).lower() and "person-01" not in "".join(consumed).lower(),
          "blocked Person-01 seed was not consumed")
    path = queue / "next-queue" / "SEEDS-consumed.tsv"
    check(path.is_file(), "SEEDS-consumed.tsv was written")
    text = path.read_text(encoding="utf-8")
    check("tab-hygiene-job-liveness" in text and "quota-signout-detection" in text
          and "topup-list-maintenance" in text,
          "consumed TSV lists the three real seeds")
    leftover = ot.unconsumed_seeds(queue)
    leftover_slugs = {s["slug"] for s in leftover}
    check("tab-hygiene-job-liveness" not in leftover_slugs, "seed 1 no longer unconsumed")
    check(any("person-01" in s["text"].lower() or "formerco" in s["text"].lower() for s in leftover)
          or any("person-01" in s["slug"] or "formerco" in s["slug"] or "person-01" in s["text"].lower()
                 for s in leftover),
          f"blocked seed remains unconsumed for visibility (got {leftover})")

    # A later gather on a fresh maybe_run is skipped by the date marker; check gather directly.
    specs, blocked, _notes = ot.gather_candidates(queue, home, EVENING, discover_fn=lambda: [])
    seed_specs = [s for s in specs if s.get("source") == "seed"]
    check(seed_specs == [], f"consumed seeds are not offered again (got {seed_specs})")
    check(any("Person-01" in (b.get("title") or "") or "FormerCo" in (b.get("title") or "")
              or "person-01" in (b.get("slug") or "") for b in blocked),
          f"Person-01/FormerCo seed stays blocked if reconsidered (blocked={blocked})")
    return queue, result


def test_window_and_helpers():
    check(ot.in_window(EVENING) is True, "21:45 is in the evening window")
    check(ot.in_window(DAYTIME) is False, "17:45 is before the window")
    check(ot.in_window(datetime(2026, 11, 21, 1, 0)) is True, "1:00 AM is still overnight")
    check(ot.in_window(datetime(2026, 11, 21, 7, 0)) is False, "7:00 AM is the end of the window")
    check(7.9 < ot.hours_until_7am(EVENING) < 9.6, f"hours until 7 AM from 21:45 ({ot.hours_until_7am(EVENING)})")
    check(ot.target_hours(EVENING) == 9.0, f"target at 21:45 is 9h (got {ot.target_hours(EVENING)})")
    check(abs(ot.coverage_hours(480, 1) - 8.0) < 1e-9, "480 min / cap 1 = 8h")
    check(abs(ot.coverage_hours(9600, 16) - 10.0) < 1e-9, "9600 min / cap 16 = 10h")
    # Daytime without force skips
    _, queue, home = make_queue()
    result = ot.maybe_run(
        queue, log=log, dry_run=False, force=False, now=DAYTIME, cap=1,
        home=home, discover_fn=lambda: [], stage_fn=fake_stage,
        alert_fn=alerts_box()[1], free=20.0,
    )
    check(result["action"] == "skip" and "window" in result["reason"],
          f"daytime without force skips (got {result})")


def main():
    test_window_and_helpers()
    test_sustainable_concurrency_ignores_headless_cap()
    test_running_jobs_count_toward_coverage()
    test_structured_topup_fields()
    queue, result, _calls = test_under_target_triggers_topup()
    test_no_approval_gate(queue, result)
    test_at_target_does_nothing()
    test_once_per_date(queue)
    test_exclusions()
    test_seeds_consumption()

    if FAILS:
        print(f"\n{len(FAILS)} FAILED")
        for item in FAILS:
            print(" -", item)
        return 1
    print("\nALL PASSED")
    return 0



def test_sustainable_concurrency_ignores_headless_cap():
    """Coverage uses 8, never HEADLESS_CAP 16 from capacity.state."""
    check(ot.OVERNIGHT_CONCURRENCY == 8, "documented overnight concurrency is 8")
    check(abs(ot.coverage_hours(3840, 8) - 8.0) < 1e-9, "3840 min / 8 slots = 8.0h")
    check(abs(ot.coverage_hours(365, 16) - (365 / 60 / 16)) < 1e-9, "old 16-cap math is only used when passed explicitly")
    _, queue, _home = make_queue()
    (queue / "dispatch" / "capacity.state").write_text(
        "HEADLESS_CAP=16\nHEADLESS_STATE=normal\n", encoding="utf-8",
    )
    check(ot.lane_capacity(queue) == 8, "lane_capacity ignores HEADLESS_CAP=16")
    check(ot.overnight_concurrency(queue) == 8, "overnight_concurrency defaults to 8")
    (queue / "dispatch" / "overnight-concurrency").write_text("7\n", encoding="utf-8")
    check(ot.lane_capacity(queue) == 7, "dispatch/overnight-concurrency overrides the default")
    check(ot.lane_capacity(queue, cap=3) == 3, "explicit cap still wins")
    # 365 minutes of ready work looked like 0.38h at cap 16, but is 0.76h at 8
    check(abs(ot.coverage_hours(365, ot.lane_capacity(Path("/tmp"), cap=8)) - (365 / 60 / 8)) < 1e-9,
          "365 min at cap 8 is 0.76h, not 0.38h")



def test_running_jobs_count_toward_coverage():
    """A launched job that left ready/ still counts toward overnight coverage."""
    tmp, queue, home = make_queue()
    write_job(queue / "ready", "T-300-queued", 60)
    running = write_job(home, "T-301-running-work", 120)
    (queue / "headless").mkdir(parents=True, exist_ok=True)
    (queue / "headless" / "T-301-running-work.pid").write_text(str(os.getpid()) + "\n", encoding="utf-8")
    minutes, count = ot.staged_minutes(queue, EVENING, home=home)
    check(minutes == 180, f"queued plus running minutes (got {minutes})")
    check(count == 2, f"queued plus running count (got {count})")
    check(abs(ot.coverage_hours(minutes, 8) - (180 / 60 / 8)) < 1e-9, "coverage includes running work")
    # Finished running work must not count.
    (running / "RESULT.md").write_text("STATUS: SUCCESS\n", encoding="utf-8")
    minutes2, count2 = ot.staged_minutes(queue, EVENING, home=home)
    check(minutes2 == 60, f"finished running work is excluded (got {minutes2})")
    check(count2 == 1, f"only the queued job remains (got {count2})")


def test_structured_topup_fields():
    """TOPUP.md items keep purpose, outcome, VERIFY, estimate, and keys."""
    _, queue, _home = make_queue()
    md = """# Overnight top-up
## ScreenHawk
### Add ScreenHawk options storage error tests
- Estimate: 45m
- Category: code
- Repo: rodneyg/ScreenHawk
- Keys: screenhawk-options-storage, testplan:options
- Purpose: Storage read/write failures in options and popup are untested.
- Outcome: Tests fail on a broken storage path and pass on main, under npm test.
- VERIFY: evidence/ includes the test file, a failing-order or mocked failure log, and a passing npm test log.
"""
    (queue / "next-queue" / "TOPUP.md").write_text(md, encoding="utf-8")
    items = ot.fetch_topup_items(queue)
    check(len(items) == 1, "one structured TOPUP item")
    if not items:
        return
    item = items[0]
    check(item["estimate"] == 45, "estimate 45 from field")
    check("Storage read/write failures" in item["purpose"], "purpose comes from TOPUP.md")
    check("Tests fail on a broken storage path" in item["outcome"], "outcome comes from TOPUP.md")
    check("npm test log" in item["verify_line"], "VERIFY comes from TOPUP.md")
    check("Purpose: Storage read/write failures" in item["body"], "purpose is in TASK body")
    check("Outcome: Tests fail on a broken storage path" in item["body"], "outcome is in TASK body")
    check("VERIFY: evidence/" in item["body"], "VERIFY is in TASK body")
    check("screenhawk-options-storage" in item["keys"], "explicit key is kept")
    check(item["repo"] == "rodneyg/ScreenHawk", "repo field is kept")
    # exclusions still apply
    (queue / "next-queue" / "TOPUP.md").write_text(
        "### Draft a reply to Person-01 at FormerCo\n- Estimate: 30m\n- Purpose: outreach.\n- Outcome: a draft.\n- VERIFY: drafts.md exists.\n",
        encoding="utf-8",
    )
    blocked = ot.fetch_topup_items(queue)
    check(blocked == [], "no-go TOPUP items are not staged")
    # Constraint language naming excluded companies is not itself a block.
    check(
        not ot.is_blocked(
            "Discover US remote roles from public boards",
            "research",
            purpose="Exclude Company-11, Company-01, Company-02, Company-03, Company-04, Company-08, FormerCo, PartnerCo, and Person-01. LinkedIn is paused. Do not apply.",
        ),
        "exclude-list purpose is not blocked",
    )
    check(
        not ot.is_blocked(
            "Scan for other investor threads and draft only",
            "writing",
            purpose="Drafts only. Do not contact Person-02, Person-01, FormerCo, or PartnerCo.",
        ),
        "do-not-contact constraint is not blocked",
    )
    check(
        bool(ot.is_blocked("Draft a reply to Person-01", "writing", purpose="outreach")),
        "an actual Person-01 outreach title is still blocked",
    )

    # Nov 20 9:55 PM ET: shortfall alerts must say the pool was exhausted, not just "1 job staged".
    notes = ["seeds: 0 unconsumed", "already-staged a", "already-staged b", "deduped c", "blocked x: y"]
    stats = ot.pool_stats(notes, 1, 1)
    check(stats["already_staged"] == 2 and stats["deduped"] == 1 and stats["stageable"] == 1,
          "pool_stats counts already-staged and deduped candidates")
    check("2 skipped as already staged" in ot.pool_reason(stats) and "Supply" in ot.pool_reason(stats),
          "pool_reason names supply exhaustion")


if __name__ == "__main__":
    raise SystemExit(main())
