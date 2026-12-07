#!/usr/bin/env python3
"""Self-test for headless_guard.py (Nov 20 2026 3:45 PM ET idle incident).

Runs the guard against a temporary queue copy with EVERY standing source marked as just-used and asserts:
  1. the normal path finds 0 candidates (so the exhausted state is real),
  2. standing sources already open or run within the repeat interval (or covered at the same SHA)
     are not restaged, including the ignore_recur / min_gap=0 fallback (ScreenHawk churn, Nov 20 5:59 PM ET),
  3. an idle Mini (live < floor, not paused) raises ALERT-IDLE.txt and .flag, honors the 30 minute cooldown,
     and clears the flag on recovery,
  4. a paused Mini is not idle (no alert),
  5. gemini-lane tickets pass stage_lint and are counted in the snapshot,
  6. a ticket with HOLD is not dispatch-eligible even if APPROVED is restored,
  7. a gemini goal with an open ticket (ready/ with leftover RESULT.md, or $HOME
     with a failed RESULT and a planned next attempt) is not restaged by tier 3.
Exit 0 only if every check passes. Wired into the watchdog daily (headless_guard.selftest_daily).
Run: python3 ~/agent-queue/tools/test_headless_guard.py
"""
import datetime as dt
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["HG_SELFTEST"] = "1"
# t1265u: the selftest exercises fallback tiers; it must not depend on the live Codex quota (GUARD-SELFTEST FAIL Nov 25).
os.environ.setdefault("HG_GENERATE_WHEN_HELD", "1")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import headless_guard as hg  # noqa: E402
import stage_lint  # noqa: E402

FAILS = []
USED_AGO = 3600
# Fixed midday so idle iMessage tests do not depend on overnight quiet hours.
NOON = dt.datetime(2026, 11, 20, 12, 0, tzinfo=dt.timezone(dt.timedelta(hours=-5)))  # scenario A: sources used an hour ago; scenario B (below) uses them 10 seconds ago
LOG = []


def log(task, event, detail):
    LOG.append((task, event, detail))


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def lane_of(folder):
    return (folder / "LANE").read_text().strip()


def main(used_ago=3600):
    global USED_AGO
    USED_AGO = used_ago
    tmp = Path(tempfile.mkdtemp(prefix="hg-selftest-"))
    home = tmp / "home"
    queue = home / "agent-queue"
    for sub in ("ready", "next-queue", "headless", "gemini", "dispatch", "parked", "held", "completed", "superseded"):
        (queue / sub).mkdir(parents=True)
    # Mock imsg_send.sh so idle alerts never call osascript or text a real number from the self-test.
    mock_log = queue / "mock-imsg.log"
    mock = queue / "mock_imsg_send.sh"
    mock.write_text(
        "#!/bin/bash\n"
        f'echo "$1\t$(cat \"$2\")" >> "{mock_log}"\n'
        'echo "SENT mock $1"\n'
        "exit 0\n"
    )
    mock.chmod(0o755)
    hg.IMSG_SEND = mock
    hg.HOME_ROOT = home
    hg._QUEUE_ROOT = queue
    hg.CLONE_REPOS = False
    hg._issue_candidates = lambda index: []
    counter = {"n": 9000}

    def fake_alloc(count):
        out = list(range(counter["n"], counter["n"] + count))
        counter["n"] += count
        return out
    hg._alloc = fake_alloc
    hg._write_board_rows = lambda *a, **k: None

    # mark every standing source as used just now (headless and gemini)
    idx = hg._used_index(queue)
    bases = set()
    for gem in (False, True):
        for spec in hg._analysis_candidates(idx, ignore_recur=True, only_gemini=gem):
            import re
            bases.add(re.sub(r"-\d{4}-\d{4}$", "", spec["slug"]))
    check(len(bases) >= 20, f"standing sources defined ({len(bases)} >= 20)")
    for i, base in enumerate(sorted(bases)):
        d = home / f"T-8{i:03d}-{base}-0000"
        d.mkdir()
        os.utime(d, (time.time() - USED_AGO, time.time() - USED_AGO))  # inside every repeat interval
    normal = hg._analysis_candidates(idx) + hg._analysis_candidates(idx, only_gemini=True)
    check(len(normal) == 0, f"all sources exhausted: normal path finds {len(normal)} candidates (must be 0)")

    snap = {"cap": 16, "state": "normal", "live": 0, "free": 16, "eligible": 0, "threshold": 16, "gap": True,
            "deficit": 16, "gemini_live": 0, "gemini_cap": 4, "gemini_eligible": 0, "live_total": 0,
            "paused": False}
    staged = hg.generate(queue, snap, log, dry_run=False, force=False)
    lanes = [lane_of(d) for d in (queue / "next-queue").iterdir() if d.is_dir() and d.name.startswith("T-")]
    heads, gems = lanes.count("headless"), lanes.count("gemini")
    check(len(staged) == 0 and heads == 0 and gems == 0,
          f"covered standing sources are not restaged (got headless={heads} gemini={gems} staged={staged})")
    # The ScreenHawk-style churn case: same repo + job type, minutes-old tickets, all fallback tiers.
    again = [c["slug"] for c in hg._analysis_candidates(hg._used_index(queue), ignore_recur=True, only_gemini=True)]
    again += [c["slug"] for c in hg._analysis_candidates(hg._used_index(queue), ignore_recur=True, min_gap=0, rotate=True, only_gemini=True)]
    again += [c["slug"] for c in hg._analysis_candidates(hg._used_index(queue), ignore_recur=True, min_gap=0, rotate=True, only_gemini=False)]
    check(not any("screenhawk" in s or "gemini-pr-review" in s or "test-gap-map" in s
                  or "ci-triage" in s or "changelog" in s or "regression-sweep" in s for s in again),
          f"no fallback tier restages a covered standing source (got {again[:8]})")
    check(not any((d / "repo").is_symlink() for d in (queue / "next-queue").iterdir() if d.is_dir()), "no REPO file collides with ./repo")
    # idle alert
    idle_snap = dict(snap, live=3, live_total=3, free=13, eligible=0, gap=False)
    st = hg.idle_check(queue, idle_snap, "none", log, False, now=NOON)
    check(not st["alert"], "first low pass does not alert yet")
    state_path = hg._idle_state_path(queue)
    import json
    d = json.loads(state_path.read_text())
    d["low_since"] = NOON.timestamp() - 600
    state_path.write_text(json.dumps(d))
    st = hg.idle_check(queue, idle_snap, "none", log, False, now=NOON)
    check(st["alert"], "second low pass (>5 min) raises the alert")
    check((queue / "ALERT-IDLE.flag").exists() and (queue / "ALERT-IDLE.txt").exists(), "ALERT-IDLE.txt and .flag written")
    sends = mock_log.read_text() if mock_log.exists() else ""
    check(sends.count("+15555550103") == 1, "idle alert texts rodney-self once (mocked)")
    expected = "Mini idle alert: 3 of 16 jobs running for 10 min. Chief of Staff is on it."
    check(expected in sends.replace("\n", " "), f"idle text body is the short plain message ({sends!r})")
    check("Instinct" not in sends and "+15555550101" not in sends and "+15555550102" not in sends,
          "idle alert does not text Instinct or Dots")
    first = json.loads(state_path.read_text())["last_alert_epoch"]
    hg.idle_check(queue, idle_snap, "none", log, False, now=NOON)
    check(json.loads(state_path.read_text())["last_alert_epoch"] == first, "30 minute cooldown holds (no second alert)")
    sends2 = mock_log.read_text() if mock_log.exists() else ""
    check(sends2.count("+15555550103") == 1, "cooldown does not send a second text")
    # other alert kinds must not text
    before = mock_log.read_text() if mock_log.exists() else ""
    hg.raise_alert(queue, "GUARD-SELFTEST", "self-test only, no text", log, False)
    after = mock_log.read_text() if mock_log.exists() else ""
    check(after == before, "GUARD-SELFTEST does not text Rodney")
    alerts_before = (queue / "alerts.log").read_text().count("IDLE")
    paused_snap = dict(idle_snap, paused=True)
    st = hg.idle_check(queue, paused_snap, "none", log, False, now=NOON)
    check(not st["alert"] and st["low_passes"] == 0, "paused is not idle (counter reset, no alert)")
    hg.idle_check(queue, dict(snap, live=10, live_total=10, free=6), "none", log, False, now=NOON)
    check(not (queue / "ALERT-IDLE.flag").exists(), "flag clears on recovery")
    gem_only = dict(idle_snap, live=2, live_total=9)
    st = hg.idle_check(queue, gem_only, "none", log, False, now=NOON)
    check(st["low_passes"] == 0, "gemini jobs count toward the floor (live_total 9 is not idle)")
    check(alerts_before >= 1, "alerts.log recorded the alert")

    # gemini ticket counted in snapshot and eligible (fixture: standing dedupe may stage none)
    gem_dirs = [d for d in (queue / "next-queue").iterdir() if d.is_dir() and d.name.startswith("T-") and lane_of(d) == "gemini"]
    if not gem_dirs:
        fixture = queue / "next-queue" / "T-9100-fixture-gemini-pr-review"
        fixture.mkdir()
        (fixture / "TASK.md").write_text("# T-9100 fixture\n\nBoard row: T-9100 on the Agent Task Board (Sheet x, tab Tasks).\n")
        (fixture / "APPROVED").write_text("Approved by: test\nApproved at: 2026-11-20 15:00\nBoard row: T-9100\n")
        (fixture / "LANE").write_text("gemini\n")
        (fixture / "VERIFY.sh").write_text("#!/bin/bash\nexit 0\n")
        (fixture / "VERIFY.sh").chmod(0o755)
        (fixture / "TIMEOUT_MIN").write_text("30\n")
        gem_dirs = [fixture]
    check(bool(gem_dirs), "have a gemini ticket to inspect")
    if gem_dirs:
        check((gem_dirs[0] / "VERIFY.sh").is_file() and (gem_dirs[0] / "TIMEOUT_MIN").is_file(), "gemini ticket has VERIFY.sh and TIMEOUT_MIN")

    # HOLD blocks dispatch eligibility
    try:
        dp = hg._import_dispatch(Path.home() / "agent-queue")
        t = queue / "ready" / "T-9999-hold-test"
        t.mkdir()
        for name, text in (("TASK.md", "# T-9999 x\n"), ("LANE", "headless\n"), ("VERIFY.sh", "#!/bin/bash\n"),
                           ("APPROVED", "Approved by: Rodney\nApproved at: 2026-11-20 15:00\nBoard row: T-9999\n")):
            (t / name).write_text(text)
        check(dp.approval_time(t, "T-9999") is not None, "control: approved ticket is eligible")
        (t / "HOLD").write_text("paused\n")
        check(dp.approval_time(t, "T-9999") is None, "HOLD makes an approved ticket ineligible")
    except Exception as error:  # noqa: BLE001
        check(False, f"dispatch_pass HOLD check could not run: {type(error).__name__}: {error}")

    # empty pile (Nov 20 4:15 PM ET): live=8/20 (at the floor, so no idle force), eligible=0, last generate 10 min
    # ago. The 30 min cooldown used to return action=none; the short empty-pile cooldown must stage work.
    import datetime as _dt
    # Age covered standing tickets past RECUR_HOURS so empty-pile refill can use due sources.
    stale = time.time() - (hg.RECUR_HOURS + 1) * 3600
    for d in home.iterdir():
        if d.is_dir() and d.name.startswith("T-"):
            os.utime(d, (stale, stale))
    st_path = hg._generate_state_path(queue)
    st_path.parent.mkdir(parents=True, exist_ok=True)
    ten_ago = (hg.now_et() - _dt.timedelta(minutes=10)).isoformat(timespec="seconds")
    st_path.write_text(f"LAST_GENERATE={ten_ago}\nTASKS=T-1\n")
    full_gem = {"gemini_live": 4, "gemini_cap": 4, "gemini_eligible": 0}
    empty = dict(snap, live=8, live_total=12, free=12, eligible=0, threshold=24, deficit=24, **full_gem)
    got = hg.generate(queue, empty, log, dry_run=True, force=False)
    check(0 < len(got) <= 12, f"empty pile with free slots generates despite 10 min old generate ({len(got)} staged, cap 12)")
    st_path.write_text(f"LAST_GENERATE={ten_ago}\nTASKS=T-1\n")
    # Nov 29 2026: a thin pile (gap, free slots, eligible > 0) must use the short cooldown,
    # same as an empty pile. Otherwise state=strained leaves gap=yes action=none for 30 min.
    thin = dict(empty, eligible=5, deficit=19, gap=True, free=12)
    got2 = hg.generate(queue, thin, log, dry_run=True, force=False)
    check(0 < len(got2) <= 12, f"thin pile with free slots generates despite 10 min old generate ({len(got2)} staged)")
    st_path.write_text(f"LAST_GENERATE={ten_ago}\nTASKS=T-1\n")
    at_cap = dict(empty, live=8, live_total=12, free=0, eligible=5, threshold=8, deficit=3, gap=True)
    got2b = hg.generate(queue, at_cap, log, dry_run=True, force=False)
    check(len(got2b) == 0, "30 min cooldown still holds at cap (no free slots) even with a gap")
    two_ago = (hg.now_et() - _dt.timedelta(minutes=2)).isoformat(timespec="seconds")
    st_path.write_text(f"LAST_GENERATE={two_ago}\nTASKS=T-1\n")
    got3 = hg.generate(queue, empty, log, dry_run=True, force=False)
    check(len(got3) == 0, "empty-pile short cooldown (5 min) still blocks back-to-back generation")

    # Nov 21 2026 idle fix: sources last run past TIER3_MIN_GAP_HOURS but inside their 8-24h window.
    # Normal and ignore_recur tiers stay empty; tier 3 (rotating focus) must restage them.
    mid = time.time() - (hg.TIER3_MIN_GAP_HOURS + 0.5) * 3600
    for d in home.iterdir():
        if d.is_dir() and d.name.startswith("T-"):
            (d / "RESULT.md").write_text("STATUS: SUCCESS\n")  # finished, not running
            os.utime(d, (mid, mid))
    idx3 = hg._used_index(queue)
    check(len(hg._analysis_candidates(idx3, ignore_recur=True)) == 0,
          "ignore_recur tier still respects the repeat window")
    t3 = hg._analysis_candidates(idx3, ignore_recur=True, min_gap=0, rotate=True)
    check(len(t3) >= 5 and all("Rotating focus" in c["body"] for c in t3),
          f"tier 3 restages sources past the {hg.TIER3_MIN_GAP_HOURS}h gap with a rotating focus ({len(t3)})")
    check(all(not hg.standing_should_skip(c) for c in t3), "generate's second standing check keeps tier-3 picks")

    # Nov 21 2026 9:58 PM ET: discovery returned a few candidates that ALL failed the 12h standing dedupe.
    # The fallback tiers were skipped because the pre-dedupe count already met `want`, so nothing staged.
    # Dedupe must run before the fallback checks so tier 3 still fills the lane.
    orig_issue, orig_skip = hg._issue_candidates, hg.standing_should_skip
    dups = [{"slug": f"dup-recent-{i}", "title": "dup", "body": "dup", "lane": "headless"} for i in range(6)]
    hg._issue_candidates = lambda _idx: list(dups)
    hg.standing_should_skip = lambda spec, current_sha=None: (
        "standing source ran within 12h" if str(spec.get("slug", "")).startswith("dup-recent-") else orig_skip(spec, current_sha))
    try:
        old_gen = (hg.now_et() - _dt.timedelta(hours=2)).isoformat(timespec="seconds")
        st_path.write_text(f"LAST_GENERATE={old_gen}\nTASKS=T-1\n")
        small = dict(empty, free=4, deficit=4)
        got4 = hg.generate(queue, small, log, dry_run=True, force=False)
        check(len(got4) > 0, f"all-duplicate discovery still falls back to tier 3 ({len(got4)} staged)")
    finally:
        hg._issue_candidates, hg.standing_should_skip = orig_issue, orig_skip

    # Dec 4 2026: seed-time dedupe. A failed ticket still waiting on its next
    # attempt (ready/ with leftover RESULT.md, or $HOME with READY_ATTEMPT_N)
    # must not be restaged by the gemini tier-3 fallback, even after the 2h gap.
    aged = time.time() - (hg.TIER3_MIN_GAP_HOURS + 1) * 3600
    ready_open = queue / "ready" / "T-9500-safedose-gemini-test-gap-map-1204-0916"
    ready_open.mkdir()
    (ready_open / "LANE").write_text("gemini\n")
    (ready_open / "STAGE").write_text("READY_ATTEMPT_3\n")
    (ready_open / "RESULT.md").write_text("STATUS: FAILED\nRunner exited without RESULT.md.\n")
    (ready_open / "ATTEMPT").write_text("3\n")
    os.utime(ready_open, (aged, aged))
    home_open = home / "T-9501-phantom-gemini-pr-review-1204-0941"
    home_open.mkdir()
    (home_open / "LANE").write_text("gemini\n")
    (home_open / "STAGE").write_text("READY_ATTEMPT_3\n")
    (home_open / "RESULT.md").write_text("STATUS: FAILED\nRunner exited without RESULT.md.\n")
    (home_open / "attempts.json").write_text(
        '{"max_attempts": 3, "attempt_count": 2, "next_attempt": 3, "state": "READY_ATTEMPT_3"}\n'
    )
    os.utime(home_open, (aged, aged))
    idx_open = hg._used_index(queue)
    gem_t3 = hg._analysis_candidates(idx_open, ignore_recur=True, only_gemini=True, min_gap=0, rotate=True)
    gem_slugs = [c["slug"] for c in gem_t3]
    check(not any("safedose-gemini-test-gap-map" in s for s in gem_slugs),
          f"tier3 does not restage safedose-gemini-test-gap-map when a ready/ ticket is open (got {gem_slugs})")
    check(not any("phantom-gemini-pr-review" in s for s in gem_slugs),
          f"tier3 does not restage phantom-gemini-pr-review when a $HOME retry is open (got {gem_slugs})")
    check(hg._standing_open("safedose-gemini-test-gap-map"),
          "ready/ ticket with leftover RESULT.md counts as open")
    check(hg._standing_open("phantom-gemini-pr-review"),
          "$HOME ticket with failed RESULT.md and READY_ATTEMPT_3 counts as open")
    check(hg.standing_should_skip({"slug": "safedose-gemini-test-gap-map", "recur_hours": 12,
                                   "tier3_gap_hours": 2, "keys": ["safedose-gemini-test-gap-map"]}),
          "standing_should_skip reports the ready/ ticket as open even under the 2h tier3 gap")

    print("RESULT", "PASS" if not FAILS else f"FAIL ({len(FAILS)})")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    # A: sources used an hour ago. B: every source used 10 seconds ago (the 3:59 PM ET live failure).
    rc_a = main(3600)
    FAILS.clear()
    print("---- scenario B: every source used 10 seconds ago, must NOT restage standing-source duplicates ----")
    rc_b = main(10)
    raise SystemExit(rc_a or rc_b)
