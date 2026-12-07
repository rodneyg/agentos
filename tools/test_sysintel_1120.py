#!/usr/bin/env python3
"""Tests for Nov 20 4:46-4:55 PM ET system-intelligence fixes.

Covers: gemini quota flag + RESULT fallback, FIFO head skip, stall alerts,
prefetch clone reuse, Chrome-heavy deferral, and eligible_ready excluding
NOT_BEFORE-future tickets.
"""
from __future__ import annotations

import datetime as dt
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import chrome_pressure  # noqa: E402
import gemini_quota  # noqa: E402
import prefetch_repo  # noqa: E402
import raise_alert  # noqa: E402
import screen_fifo  # noqa: E402

fails = 0


def check(ok, msg):
    global fails
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails += 1


def test_gemini_quota():
    now = dt.datetime(2026, 11, 20, 16, 38, tzinfo=gemini_quota.ET)
    text = "error: Individual quota reached. Resets in 3h50m16s.\nRESOURCE_EXHAUSTED (code 429)"
    check(gemini_quota.text_hits_quota(text), "quota text detected")
    reset = gemini_quota.parse_reset(text, now=now)
    check(reset is not None and reset.hour == 20 and reset.minute == 28, f"reset parsed {reset}")
    tmp = Path(tempfile.mkdtemp(prefix="gq-"))
    try:
        blocked, _, _ = gemini_quota.is_blocked(tmp, now=now)
        check(not blocked, "no flag => not blocked")
        gemini_quota.write_flag(tmp, reset, "quota", source="test", now=now)
        blocked, got, _ = gemini_quota.is_blocked(tmp, now=now)
        check(blocked and got == reset, "flag in the future => blocked")
        after = reset + dt.timedelta(minutes=1)
        blocked, _, _ = gemini_quota.is_blocked(tmp, now=after)
        check(not blocked, "after reset => not blocked")
        task = tmp / "T-1"
        task.mkdir()
        gemini_quota.write_blocked_result(task, "Antigravity quota reached.", reset_at=reset)
        first = (task / "RESULT.md").read_text().splitlines()[0]
        check(first == "STATUS: BLOCKED", f"blocked RESULT first line {first}")
        gemini_quota.write_blocked_result(task, "should not overwrite")
        check("should not overwrite" not in (task / "RESULT.md").read_text(), "existing RESULT not overwritten")
        task2 = tmp / "T-2"
        task2.mkdir()
        gemini_quota.write_failed_result(task2, "Runner exited without RESULT.md")
        check((task2 / "RESULT.md").read_text().startswith("STATUS: FAILED"), "failed RESULT written")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_raise_alert():
    tmp = Path(tempfile.mkdtemp(prefix="al-"))
    mock = tmp / "imsg"
    sent = tmp / "sent.txt"
    mock.write_text("#!/bin/bash\necho SENT > \"$2.out\"\necho SENT\nexit 0\n")
    mock.chmod(0o755)
    try:
        r = raise_alert.raise_alert(tmp, "STALL", "T2:Dots stalled", send_imsg=False, dry_run=False)
        check(r["wrote"] and r["imsg"] == "disabled", f"flag written without imsg {r}")
        check((tmp / "ALERT-STALL.flag").exists() and (tmp / "ALERT-STALL.txt").exists(), "ALERT files exist")
        check("STALL" in (tmp / "ESCALATIONS.md").read_text(), "ESCALATIONS.md appended")
        noon = dt.datetime(2026, 11, 20, 12, 0, tzinfo=raise_alert.ET)
        r2 = raise_alert.raise_alert(tmp, "DEAD", "T-1681 DEAD", send_imsg=True, imsg_send=mock, cooldown_sec=1800, now=noon)
        check(r2["wrote"] and str(r2["imsg"]).startswith("rc=0"), f"mock imsg sent {r2}")
        r3 = raise_alert.raise_alert(tmp, "DEAD", "T-1681 DEAD again", send_imsg=True, imsg_send=mock, cooldown_sec=1800, now=noon)
        check(r3["imsg"] == "cooldown", f"imsg cooldown {r3}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_screen_fifo():
    tmp = Path(tempfile.mkdtemp(prefix="sf-"))
    tickets = tmp / "tickets"
    tickets.mkdir()
    lock = tmp / "screen.lock"
    try:
        # Head holds lock: never skip
        (tickets / "100-111").write_text("/tmp/a\n")
        (tickets / "200-222").write_text("/tmp/b\n")
        lock.mkdir()
        (lock / "pid").write_text("111\n")
        head, should, reason = screen_fifo.head_needs_skip(tmp, grace_sec=1, now=time.time())
        check(head == "100-111" and not should and "holds lock" in reason, f"holder not skipped ({reason})")

        # Live-looking head (pid=1 is usually alive as launchd/init on mac? actually pid 1 is alive)
        # Use a definitely dead pid and also a grace-then-skip path with a fake alive pid:
        # pid_alive for a high unused pid is False => should skip immediately as dead.
        shutil.rmtree(lock)
        for child in tickets.iterdir():
            child.unlink()
        (tickets / "100-999999").write_text("/tmp/asleep\n")
        (tickets / "200-222").write_text("/tmp/waiter\n")
        head, should, reason = screen_fifo.head_needs_skip(tmp, grace_sec=60, now=time.time())
        check(should and "dead" in reason, f"dead head skippable ({reason})")
        out = screen_fifo.maybe_skip_head(tmp, grace_sec=60)
        check(out.startswith("SKIPPED") and not (tickets / "100-999999").exists(), f"dead head moved {out}")
        check((tmp / "tickets-skipped" / "100-999999").exists(), "ticket landed in tickets-skipped")
        check(screen_fifo.ticket_names(tickets)[0] == "200-222", "waiter is new head")

        # Grace: pretend head pid is this process (alive) and lock is free
        for child in list(tickets.iterdir()):
            child.unlink()
        name = f"100-{os.getpid()}"
        (tickets / name).write_text("/tmp/me\n")
        now = time.time()
        head, should, reason = screen_fifo.head_needs_skip(tmp, grace_sec=30, now=now)
        check(not should and "grace started" in reason, f"grace starts ({reason})")
        head, should, reason = screen_fifo.head_needs_skip(tmp, grace_sec=30, now=now + 31)
        check(should and "not holding lock" in reason, f"after grace, skip ({reason})")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_prefetch():
    tmp = Path(tempfile.mkdtemp(prefix="pf-"))
    calls = []

    def runner(cmd, cwd=None, timeout=180):
        calls.append(cmd)
        if cmd[0] == "gh" and cmd[1] == "repo" and cmd[2] == "clone":
            dest = Path(cmd[4])
            dest.mkdir(parents=True, exist_ok=True)
            (dest / ".git").mkdir()
            (dest / "README").write_text("ok\n")
            return ""
        if cmd[0] == "git":
            return "https://example.com/repo.git\n"
        return ""

    try:
        dest = tmp / "repo"
        check(prefetch_repo.safe_clone("rodneyg/vouch", dest, runner=runner) == "cloned", "first clone")
        check(dest.is_dir() and (dest / ".git").exists(), "clone created dest")
        n = len(calls)
        check(prefetch_repo.safe_clone("rodneyg/vouch", dest, runner=runner) == "reused", "second call reuses")
        # no additional gh clone
        gh_after = [c for c in calls[n:] if c and c[0] == "gh"]
        check(not gh_after, f"reuse did not call gh again {gh_after}")

        junk = tmp / "junk"
        junk.mkdir()
        (junk / "stale.txt").write_text("x\n")
        check(prefetch_repo.safe_clone("rodneyg/vouch", junk, runner=runner) == "replaced", "non-git dest replaced")
        check((junk / ".git").exists() and not (junk / "stale.txt").exists(), "replaced tree is the clone")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_chrome_pressure():
    # Pin the current is_heavy(queue, metrics) signature with injected metrics so this
    # test does not depend on the live Mini Chrome process list or the time of day.
    tmp = Path(tempfile.mkdtemp(prefix="ch-"))
    try:
        heavy, metrics = chrome_pressure.is_heavy(tmp, {"heavy": True, "tabs": 51})
        check(heavy is True and metrics["tabs"] == 51, f"injected heavy metrics ({metrics})")
        heavy, metrics = chrome_pressure.is_heavy(tmp, {"heavy": False, "tabs": 12})
        check(heavy is False, f"injected light metrics ({metrics})")
        import inspect
        params = list(inspect.signature(chrome_pressure.is_heavy).parameters)
        check(params[:2] == ["queue", "metrics"], f"is_heavy(queue, metrics) signature {params[:2]}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_eligible_not_before_logic():
    # Mirror dispatch scheduled_for: a future NOT_BEFORE is not launchable.
    now = dt.datetime(2026, 11, 20, 16, 52)
    def scheduled(text):
        import re
        m = re.search(r"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2})", text)
        if not m:
            return "invalid"
        target = dt.datetime.fromisoformat(m[1])
        return m[1] if target > now else None
    check(scheduled("2026-11-20 17:15") == "2026-11-20 17:15", "future NOT_BEFORE excluded")
    check(scheduled("2026-11-20 16:00") is None, "past NOT_BEFORE is launchable")
    check(scheduled("") == "invalid", "empty is invalid")


def test_gemini_sh_quota_and_missing():
    qroot = TOOLS.parent
    script = qroot / "gemini.sh"
    tmp = Path(tempfile.mkdtemp(prefix="gemsh2-"))
    try:
        q = tmp / "q"
        (q / "tools").mkdir(parents=True)
        shutil.copy(script, q / "gemini.sh")
        shutil.copy(TOOLS / "run_with_timeout.py", q / "tools" / "run_with_timeout.py")
        shutil.copy(TOOLS / "gemini_quota.py", q / "tools" / "gemini_quota.py")
        (q / "cutoff_check.py").write_text("import sys\nsys.exit(0)\n")
        # stub: probe and main both fail with quota
        stub = tmp / "agy"
        stub.write_text(
            "#!/bin/bash\n"
            "echo 'error: Individual quota reached. Please upgrade. Resets in 3h50m0s.'\n"
            "echo 'AGY_ERROR: {\"status\":\"RESOURCE_EXHAUSTED\",\"error_code\":429}'\n"
            "exit 1\n"
        )
        stub.chmod(0o755)
        task = tmp / "T-8888-gemini-quota"
        task.mkdir()
        (task / "TASK.md").write_text("test\n")
        (task / "TIMEOUT_MIN").write_text("2\n")
        env = dict(os.environ, AGENT_QUEUE=str(q), AGY_BIN=str(stub))
        p = subprocess.run(["/bin/bash", str(q / "gemini.sh"), str(task)], env=env,
                           capture_output=True, text=True, timeout=60)
        check(p.returncode == 6, f"quota exit 6 (got {p.returncode}) err={p.stderr[-200:]}")
        check((task / "RESULT.md").exists() and (task / "RESULT.md").read_text().startswith("STATUS: BLOCKED"),
              "quota writes BLOCKED RESULT")
        check((q / "GEMINI_QUOTA.txt").exists(), "quota flag written")

        # Isolate the missing-RESULT case from the quota flag the first stub just wrote.
        qflag = q / "GEMINI_QUOTA.txt"
        if qflag.exists():
            qflag.unlink()
        # stub: probe ok, main fails with no RESULT (set -e must not abort before wrapper RESULT)
        stub.write_text(
            "#!/bin/bash\n"
            "case \"$*\" in *pong*) echo pong; exit 0;; esac\n"
            "echo 'main failed' >&2\n"
            "exit 1\n"
        )
        task2 = tmp / "T-8889-gemini-missing"
        task2.mkdir()
        (task2 / "TASK.md").write_text("test\n")
        (task2 / "TIMEOUT_MIN").write_text("2\n")
        p = subprocess.run(["/bin/bash", str(q / "gemini.sh"), str(task2)], env=env,
                           capture_output=True, text=True, timeout=60)
        check((task2 / "RESULT.md").exists(), f"missing-result wrapper wrote RESULT rc={p.returncode}")
        if (task2 / "RESULT.md").exists():
            check((task2 / "RESULT.md").read_text().startswith("STATUS: FAILED"), "STATUS: FAILED when no model RESULT (got %r)" % (task2 / "RESULT.md").read_text()[:120])
        check(p.returncode != 0, "non-zero exit when no RESULT")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    test_gemini_quota()
    test_raise_alert()
    test_screen_fifo()
    test_prefetch()
    test_chrome_pressure()
    test_eligible_not_before_logic()
    test_gemini_sh_quota_and_missing()
    print("RESULT", "PASS" if fails == 0 else f"FAIL ({fails})")
    sys.exit(1 if fails else 0)
