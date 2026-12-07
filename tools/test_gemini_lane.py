#!/usr/bin/env python3
"""Tests for Gemini hard rules (Rodney, Nov 20 2026 5:54 PM ET) and standing-source dedupe.

1. At most 3 concurrent LANE=gemini jobs; 3 minutes between gemini.sh launches.
2. Dedupe by target (repo+PR, file, source, goal) against ready/, running, and today's finished.
3. RESOURCE_EXHAUSTED writes GEMINI_QUOTA.txt with RESET_ET and blocks the lane; no retries.
4. preflight reads GEMINI_QUOTA.txt before any new launch and does not call agy.
5. No per-job sign-in/auth probe (also covered by test_gemini_sh.py).
Standing-source generators (same repo + job type) are covered too.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ['GEMINI_LANE_TEST'] = '1'
import gemini_quota as gq  # noqa: E402

FAILS = []
ET = timezone(timedelta(hours=-5))


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def make_queue():
    tmp = Path(tempfile.mkdtemp(prefix="gemini-lane-"))
    queue = tmp / "agent-queue"
    home = tmp / "home"
    for sub in ("ready", "next-queue", "gemini", "headless", "dispatch", "completed"):
        (queue / sub).mkdir(parents=True)
    home.mkdir()
    (queue / "GEMINI_CAP").write_text("3\n")
    return tmp, queue, home


def write_ticket(root, name, title, repo="", result=None):
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "TASK.md").write_text(f"# {title}\n\nBoard row: placeholder\n", encoding="utf-8")
    (folder / "LANE").write_text("gemini\n")
    if repo:
        (folder / "REPO").write_text(repo + "\n")
    if result is not None:
        (folder / "RESULT.md").write_text(result, encoding="utf-8")
    return folder


def test_cap_and_spacing():
    _, queue, home = make_queue()
    check(gq.read_cap(queue) == 3, "GEMINI_CAP file is read as 3")
    check(gq.GEMINI_CAP_DEFAULT == 3, "default cap is 3")
    now = datetime(2026, 11, 20, 18, 0, tzinfo=ET)
    ok, why = gq.spacing_ok(queue, now=now)
    check(ok and why == "", "spacing is clear when no prior launch")
    gq.record_launch(queue, now=now)
    ok, why = gq.spacing_ok(queue, now=now + timedelta(minutes=1))
    check(not ok and "spacing" in why, f"second launch inside 3 minutes is blocked ({why})")
    ok, why = gq.spacing_ok(queue, now=now + timedelta(minutes=3))
    check(ok, f"launch allowed after 3 minutes ({why})")
    pf = gq.preflight(queue, live=3, now=now + timedelta(minutes=5))
    check(not pf["ok"] and pf["kind"] == "cap", f"4th concurrent job hits cap 3 ({pf})")
    pf = gq.preflight(queue, live=2, now=now + timedelta(minutes=5), check_spacing=True)
    check(pf["ok"], f"2 live under cap 3 is clear ({pf})")


def test_dedupe_targets():
    _, queue, home = make_queue()
    write_ticket(queue / "ready", "T-1000-screenhawk-gemini-pr-review-1120-1544",
                 "T-1000 ScreenHawk: first-pass PR review", repo="rodneyg/ScreenHawk")
    spec = {
        "slug": "screenhawk-gemini-pr-review-1120-1757",
        "title": "ScreenHawk: first-pass PR review",
        "repo": "rodneyg/ScreenHawk",
        "keys": ["screenhawk-gemini-pr-review"],
    }
    dup, why = gq.is_duplicate(queue, spec=spec, home=home)
    check(dup, f"same repo + job type in ready/ is a duplicate ({why})")
    _, queue2, home2 = make_queue()
    done = write_ticket(home2, "T-2000-screenhawk-open-pr-ci-triage-1120-1700",
                        "T-2000 ScreenHawk: open PR CI triage", repo="rodneyg/ScreenHawk",
                        result="STATUS: SUCCESS\n")
    os.utime(done / "RESULT.md", None)
    spec2 = {"slug": "screenhawk-open-pr-ci-triage-1120-1757",
             "title": "ScreenHawk: open PR CI triage", "repo": "rodneyg/ScreenHawk",
             "keys": ["screenhawk-open-pr-ci-triage"]}
    dup, why = gq.is_duplicate(queue2, spec=spec2, home=home2)
    check(dup, f"today's finished ticket of the same type is a duplicate ({why})")
    spec3 = {"slug": "vouch-open-pr-ci-triage-1120-1757",
             "title": "Vouch: open PR CI triage", "repo": "rodneyg/vouch",
             "keys": ["vouch-open-pr-ci-triage"]}
    dup, why = gq.is_duplicate(queue2, spec=spec3, home=home2)
    check(not dup, f"a different repo is not a duplicate ({why})")
    _, queue3, home3 = make_queue()
    write_ticket(queue3 / "ready", "T-3000-vouch-fix-pr-84",
                 "T-3000 Vouch: fix PR #84", repo="rodneyg/vouch")
    spec4 = {"slug": "vouch-pr-84-retry", "title": "Vouch: another look at PR #84",
             "repo": "rodneyg/vouch"}
    dup, why = gq.is_duplicate(queue3, spec=spec4, home=home3)
    check(dup, f"same repo+PR is a duplicate ({why})")


def test_quota_block_and_preflight():
    _, queue, home = make_queue()
    task = write_ticket(home, "T-4000-gemini-job", "T-4000 gemini job")
    now = datetime(2026, 11, 20, 16, 24, tzinfo=ET)
    log = task / "gemini.log"
    log.write_text(
        "RESOURCE_EXHAUSTED: Individual quota reached. error_code: 429\nResets in 5h4m\n",
        encoding="utf-8",
    )
    hit, reset_at = gq.record_from_logs(queue, task, [log], now=now)
    check(hit, "RESOURCE_EXHAUSTED is recorded as a quota hit")
    check((queue / "GEMINI_QUOTA.txt").is_file(), "GEMINI_QUOTA.txt was written")
    text = (queue / "GEMINI_QUOTA.txt").read_text()
    check("RESET_ET=" in text, f"flag has RESET_ET ({text})")
    blocked, reset, reason = gq.is_blocked(queue, now=now + timedelta(minutes=1))
    check(blocked, f"lane is blocked until reset ({reason})")
    pf = gq.preflight(queue, task_dir=task, now=now + timedelta(minutes=1))
    check(not pf["ok"] and pf["kind"] == "quota" and pf["code"] == 6,
          f"preflight refuses a launch while blocked ({pf})")
    pf2 = gq.preflight(queue, task_dir=task, now=now + timedelta(hours=1))
    check(not pf2["ok"], "still blocked an hour later, no retry")
    later = (reset_at + timedelta(minutes=1)) if reset_at else now + timedelta(hours=6)
    pf3 = gq.preflight(queue, task_dir=task, now=later)
    check(pf3["ok"], f"clear after RESET_ET ({pf3})")
    result = (task / "RESULT.md").read_text()
    check(result.startswith("STATUS: BLOCKED"), "task got a BLOCKED RESULT, not a retry")



def test_quota_detector_ignores_narrative():
    """A SUCCESS log that only discusses earlier 429s must not block the lane.

    T-2454 (Nov 20 9:07 PM ET) analyzed today's quota failures, and the old
    loose pattern treated 'RESOURCE_EXHAUSTED 429' in that write-up as a live hit.
    """
    real_error = (
        'error: Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 3h50m16s.\n'
        'AGY_ERROR: {"short_error":"RESOURCE_EXHAUSTED (code 429): Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 3h50m16s."}\n'
        '{"status":"RESOURCE_EXHAUSTED","error_code":429,"code_kind":"http","retryable":true}\n'
    )
    narrative = (
        'warning: --mode auto is not available for this account; continuing in the default mode.\n'
        '{"conversation_id":"abc","status":"SUCCESS","response":"'
        'Actual Gemini capacity: 103 finished gemini.sh runs, 23 VERIFIED, '
        '78 MISSING including 76 RESOURCE_EXHAUSTED 429 quota failures before 16:52 ET, '
        '2 BLOCKED. GEMINI_QUOTA.txt was written at 16:52 ET."}\n'
    )
    check(gq.text_hits_quota(real_error), "real Antigravity 429 error is still a hit")
    check(gq.text_hits_quota("RESOURCE_EXHAUSTED: Individual quota reached. error_code: 429"),
          "legacy test error string is still a hit")
    check(not gq.text_hits_quota(narrative),
          "a SUCCESS report that mentions earlier 429s is not a hit")

    _, queue, home = make_queue()
    task = write_ticket(home, "T-2454-analysis", "T-2454 analysis")
    now = datetime(2026, 11, 20, 21, 7, 56, tzinfo=ET)
    log = task / "gemini.log"
    log.write_text(narrative, encoding="utf-8")
    hit, reset_at = gq.record_from_logs(queue, task, [log], now=now)
    check(not hit, "narrative SUCCESS log does not record a quota hit")
    check(not (queue / "GEMINI_QUOTA.txt").exists(), "GEMINI_QUOTA.txt is not written for a narrative")
    check(not (task / "RESULT.md").exists(), "RESULT.md is left alone for a narrative")

    # A real error still writes the flag and refreshes the visible alert.
    task2 = write_ticket(home, "T-1742-real-quota", "T-1742 real quota")
    log2 = task2 / "gemini.log"
    log2.write_text(real_error, encoding="utf-8")
    hit2, reset2 = gq.record_from_logs(queue, task2, [log2], now=now)
    check(hit2, "real 429 log is recorded")
    check((queue / "GEMINI_QUOTA.txt").is_file(), "GEMINI_QUOTA.txt is written for a real error")
    alert = queue / "ALERT-GEMINI-QUOTA.txt"
    check(alert.is_file(), "ALERT-GEMINI-QUOTA.txt is refreshed on a real hit")
    if alert.is_file():
        body = alert.read_text()
        check("02:58:12 ET" in body or "exhausted until" in body.lower() or "RESOURCE_EXHAUSTED" in body,
              f"alert names the exhaustion ({body[:200]})")


def test_preflight_does_not_need_agy():
    _, queue, home = make_queue()
    pf = gq.preflight(queue)
    check(pf["ok"], f"clear preflight without agy ({pf})")
    check(gq.read_cap(Path("/nonexistent-cap-dir")) == 3, "missing GEMINI_CAP file defaults to 3")


def test_standing_skip_helper():
    os.environ["HG_SELFTEST"] = "1"
    import headless_guard as hg
    tmp = Path(tempfile.mkdtemp(prefix="standing-dedupe-"))
    home = tmp / "home"
    queue = home / "agent-queue"
    for sub in ("ready", "next-queue", "headless", "gemini", "dispatch", "parked", "held", "completed"):
        (queue / sub).mkdir(parents=True)
    home.mkdir(exist_ok=True)
    hg.HOME_ROOT = home
    hg._QUEUE_ROOT = queue
    hg.CLONE_REPOS = False
    types = (
        "screenhawk-gemini-pr-review",
        "screenhawk-gemini-test-gap-map",
        "screenhawk-open-pr-ci-triage",
        "screenhawk-changelog-and-docs-drift",
        "screenhawk-automated-test-regression-sweep",
    )
    for i, base in enumerate(types):
        d = home / f"T-207{i}-{base}-1120-1753"
        d.mkdir()
        os.utime(d, (time.time() - 180, time.time() - 180))
    for base in types:
        spec = {"slug": f"{base}-1120-1759", "title": base, "recur_hours": 12}
        why = hg.standing_should_skip(spec)
        check(bool(why), f"{base} is skipped while an open/recent ticket exists ({why})")
    covered = home / "T-2080-vouch-gemini-pr-review-1120-1500"
    covered.mkdir()
    (covered / "RESULT.md").write_text("STATUS: SUCCESS\n", encoding="utf-8")
    (covered / "COVERED_SHA").write_text("abcde1234567\n", encoding="utf-8")
    os.utime(covered, (time.time() - 20 * 3600, time.time() - 20 * 3600))
    why = hg.standing_should_skip(
        {"slug": "vouch-gemini-pr-review-1120-1800", "title": "Vouch PR review", "sha": "abcde1234567"}
    )
    check(bool(why) and "SHA" in why, f"unchanged SHA stays skipped even after the interval ({why})")
    why2 = hg.standing_should_skip(
        {"slug": "vouch-gemini-pr-review-1120-1801", "title": "Vouch PR review", "sha": "ffff9999aaaa"}
    )
    check(not why2, f"a new main SHA may run again ({why2})")


def main():
    test_cap_and_spacing()
    test_dedupe_targets()
    test_quota_block_and_preflight()
    test_quota_detector_ignores_narrative()
    test_preflight_does_not_need_agy()
    test_standing_skip_helper()
    if FAILS:
        print(f"\n{len(FAILS)} FAILED")
        for item in FAILS:
            print(" -", item)
        return 1
    print("\nALL PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
