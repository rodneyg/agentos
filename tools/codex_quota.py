#!/usr/bin/env python3
"""Codex usage-limit circuit breaker (COS audit, Nov 20 2026).

Incident (LESSONS Nov 20 1:09-1:25 PM ET): at 1:16 PM every `codex exec` job exited in about
4 s with "You've hit your usage limit ... try again at Nov 25th, 2026 12:37 PM". Nothing
stopped dispatch, so the screen FIFO burned 5 approved jobs and the attempt lifecycle requeued
the failures into the same wall. Gemini had a quota flag (GEMINI_QUOTA.txt); Codex, the main
worker, had none.

This module mirrors gemini_quota.py:
  record_from_dir(queue, task_dir)  scan a finished job's codex logs; on a real usage-limit
                                    error write CODEX_QUOTA.txt with RESET_ET.
  is_blocked(queue)                 (blocked, reset_at, reason) while RESET_ET is in the future.
CLI:
  codex_quota.py --queue Q --check-dir DIR   exit 3 if DIR's logs show the limit (records the
                                             flag), else 0. headless.sh uses it to skip the
                                             continuation pass instead of burning a second run.
  codex_quota.py --queue Q --status          print the flag state.
Only a real error line counts: a narrative mention (a lesson quoted in a log) does not.
"""
import argparse
import datetime as dt
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/Detroit")
except Exception:  # pragma: no cover
    ET = None

FLAG = "CODEX_QUOTA.txt"
CODEX_BIN = os.environ.get("CODEX_BIN") or "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
PROBE_RECHECK_SEC = int(os.environ.get("CODEX_QUOTA_PROBE_RECHECK_SEC", "3600"))
WRITTEN_RE = re.compile(r"^WRITTEN_ET=(.+)$", re.M)
# Real Codex CLI error shape: the message starts the line (optionally after "ERROR:" or a
# bracketed timestamp). A quote of the message inside prose does not start a line.
USAGE_RE = re.compile(
    r"(?im)^\s*(?:\[[^\]\n]{0,40}\]\s*|\d{4}-\d{2}-\d{2}[T ][0-9:.]+Z?\s+)?(?:ERROR:?\s*|error:\s*)?"
    r"You(?:'|\u2019)ve hit your usage limit"
)
TRY_AGAIN_RE = re.compile(
    r"try again at\s+([A-Z][a-z]{2,8})\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\s+(\d{1,2}):(\d{2})\s*([AP]M)",
    re.I,
)
RESET_RE = re.compile(r"^RESET_ET=(.+)$", re.M)
LOGS = ("codex.log", "codex-continue.log", "screen-run.log", "RESULT.md")


def now_et(now=None):
    if now is None:
        return dt.datetime.now(tz=ET) if ET else dt.datetime.now()
    if ET and now.tzinfo is None:
        return now.replace(tzinfo=ET)
    return now


# t1285u: a provider 429 from the Codex CLI is the other real back-off signal. Only an error line counts
# ("ERROR: ... 429 Too Many Requests", "stream error: unexpected status 429"), never prose that mentions 429.
HTTP429_RE = re.compile(
    r"(?im)^\s*(?:\[[^\]\n]{0,40}\]\s*|\d{4}-\d{2}-\d{2}[T ][0-9:.]+Z?\s+)?(?:ERROR:?|error:|stream error:)[^\n]{0,120}\b429\b"
)


def hits_limit(text):
    return bool(text and (USAGE_RE.search(text) or HTTP429_RE.search(text)))


def parse_reset(text, now=None):
    m = TRY_AGAIN_RE.search(text or "")
    if not m:
        return None
    mon, day, year, hh, mm, ampm = m.groups()
    try:
        month = dt.datetime.strptime(mon[:3].title(), "%b").month
        hour = int(hh) % 12 + (12 if ampm.upper() == "PM" else 0)
        when = dt.datetime(int(year), month, int(day), hour, int(mm))
    except ValueError:
        return None
    return now_et(when)


def flag_path(queue):
    return Path(queue) / FLAG


def write_flag(queue, reset_at, reason, source="", now=None, stated=None, confirms=0):
    reset_at = now_et(reset_at)
    body = (f"RESET_ET={reset_at.strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"REASON={reason}\nSOURCE={source}\nWRITTEN_ET={now_et(now).strftime('%Y-%m-%d %H:%M:%S')}\n")
    if stated is not None:
        body += f"STATED_ET={now_et(stated).strftime('%Y-%m-%d %H:%M:%S')}\nCONFIRMS={int(confirms)}\n"
    path = flag_path(queue)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(path)
    return path


def read_reset(queue):
    try:
        text = flag_path(queue).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = RESET_RE.search(text)
    if not m:
        return None
    try:
        return now_et(dt.datetime.strptime(m.group(1).strip(), "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return None


STATED_RE = re.compile(r"^STATED_ET=(.+)$", re.M)
CONFIRMS_RE = re.compile(r"^CONFIRMS=(\d+)$", re.M)
REASON_STATED_RE = re.compile(r"try again (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) ET")
# COS-42 (Nov 22 2026): the 30-minute cap below protects against ONE misleading "try again" date
# (Nov 20). But on Nov 22 the same "Nov 28 09:05" date came back on every probe (12:42, 13:14, 13:46,
# 14:18, 14:51, 15:27 ET) and each probe still burned a task. A stated reset seen on two separate
# hits is trusted: Codex stays paused until that time and no probe launches before it.
TRUST_AFTER_CONFIRMS = int(os.environ.get("CODEX_QUOTA_TRUST_AFTER", "2"))


def stated_info(queue):
    """(stated_reset or None, confirms) recorded in the flag (also parsed from REASON for old flags)."""
    try:
        text = flag_path(queue).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, 0
    stated = None
    m = STATED_RE.search(text)
    try:
        if m:
            stated = now_et(dt.datetime.strptime(m.group(1).strip(), "%Y-%m-%d %H:%M:%S"))
        else:
            m2 = REASON_STATED_RE.search(text)
            if m2:
                stated = now_et(dt.datetime.strptime(m2.group(1), "%Y-%m-%d %H:%M"))
    except ValueError:
        stated = None
    c = CONFIRMS_RE.search(text)
    confirms = int(c.group(1)) if c else (1 if stated else 0)
    return stated, confirms


def written_at(queue):
    """Return when CODEX_QUOTA.txt was written (ET), or None if absent."""
    path = flag_path(queue)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = WRITTEN_RE.search(text)
    if m:
        try:
            return now_et(dt.datetime.strptime(m.group(1).strip(), "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            pass
    try:
        return dt.datetime.fromtimestamp(path.stat().st_mtime, tz=ET) if ET else dt.datetime.fromtimestamp(path.stat().st_mtime)
    except OSError:
        return None


def reconcile_from_sessions(queue, now=None, sessions_dir=None):
    """Auto-clear CODEX_QUOTA.txt when a newer Codex session log reports non-exhausted quota.

    Handles plan upgrades or early provider resets without waiting until an old STATED_ET.
    """
    path = flag_path(queue)
    if not path.exists():
        return False, ""
    w = written_at(queue)
    if w is None:
        return False, ""
    rl = real_rate_limits(sessions_dir=sessions_dir, now=now_et(now).timestamp() if now is not None else None)
    if not rl:
        return False, ""
    if rl.get("rate_limit_reached_type") or rl.get("spend_control_reached"):
        return False, ""
    prim = rl.get("primary") or {}
    try:
        seen = float(rl.get("_seen_mtime"))
        used = float(prim.get("used_percent"))
        resets = float(prim.get("resets_at"))
    except (TypeError, ValueError):
        return False, ""
    now_ts = now_et(now).timestamp()
    if seen <= w.timestamp() + 1.0:
        return False, ""
    if used >= 100.0 or resets <= now_ts:
        return False, ""
    plan = rl.get("plan_type") or "unknown"
    reason = f"session-probe-ok plan={plan} used={used:.1f}%"
    clear(queue, now=now, reason=reason, no_ramp=(used < 50.0))
    return True, reason


def is_blocked(queue, now=None, sessions_dir=None):
    if flag_path(queue).exists():
        reconcile_from_sessions(queue, now=now, sessions_dir=sessions_dir)
    reset_at = read_reset(queue)
    if reset_at is None:
        return False, None, ""
    if now_et(now) >= reset_at:
        return False, reset_at, ""
    return True, reset_at, f"codex usage limit until {reset_at.strftime('%Y-%m-%d %H:%M ET')}"


# Nov 22 2026 (COS-30): after each 30-minute pause the dispatcher relaunched every held Codex task
# at once (10 to 12 per wave at 13:14, 13:46, 14:18, 14:51 ET), so each wave burned a whole batch of
# attempts into the same limit. The pause cap above assumed "one task per window". Now, once the
# pause ends, the flag stays and only ONE probe launch is allowed. The probe's clean finish clears
# the flag; a probe that hits the limit rewrites it (a fresh pause). A probe with no finish after
# PROBE_TIMEOUT_MIN allows a new probe.
PROBE_RE = re.compile(r"^PROBE=(\S+)\t(.+)$", re.M)
PROBE_TIMEOUT_MIN = int(os.environ.get("CODEX_QUOTA_PROBE_TIMEOUT_MIN", "25"))


def probe_info(queue):
    """(key, started_at) of the probe recorded in the flag, or (None, None)."""
    try:
        text = flag_path(queue).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, None
    m = None
    for m in PROBE_RE.finditer(text):
        pass
    if not m:
        return None, None
    try:
        started = now_et(dt.datetime.strptime(m.group(2).strip(), "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        started = None
    return m.group(1), started


def launch_allowance(queue, now=None, sessions_dir=None):
    """(allowed, why). allowed None = no limit; 0 = hold every Codex launch; 1 = one probe only."""
    if flag_path(queue).exists():
        reconcile_from_sessions(queue, now=now, sessions_dir=sessions_dir)
    now = now_et(now)
    reset_at = read_reset(queue)
    if reset_at is None:
        return None, ""
    if now < reset_at:
        return 0, f"codex usage limit until {reset_at.strftime('%Y-%m-%d %H:%M ET')}"
    key, started = probe_info(queue)
    if key and started and (now - started).total_seconds() < PROBE_TIMEOUT_MIN * 60:
        return 0, f"codex probe {key} in flight since {started.strftime('%H:%M ET')}"
    return 1, "codex pause ended; one probe launch allowed"


def mark_probe(queue, key, now=None):
    path = flag_path(queue)
    if not path.exists():
        return False
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"PROBE={key}\t{now_et(now).strftime('%Y-%m-%d %H:%M:%S')}\n")
    return True


def clear(queue, now=None, reason=None, no_ramp=False):
    """Retire the flag (kept as CODEX_QUOTA.txt.cleared for the record)."""
    path = flag_path(queue)
    if not path.exists():
        return False
    stamp = now_et(now).strftime('%Y-%m-%d %H:%M:%S')
    lines = [f"CLEARED_ET={stamp}\n"]
    if reason:
        lines.append(f"CLEAR_REASON={reason}\n")
    if no_ramp:
        lines.append("NO_RAMP=1\n")
    with open(path, "a", encoding="utf-8") as fh:
        fh.writelines(lines)
    path.replace(path.with_name(path.name + ".cleared"))
    retire_alert(queue)
    try:
        (Path(queue) / "state" / "HEADLESS_HELD").unlink()
    except OSError:
        pass
    return True


def probe_cli(queue, now=None, run_fn=None, timeout=45, sessions_dir=None, codex_bin=None):
    """Run a minimal read-only `codex exec` probe; auto-clear CODEX_QUOTA.txt when it succeeds."""
    cmd = [
        codex_bin or CODEX_BIN,
        "exec",
        "--disable", "computer_use",
        "--disable", "in_app_local_automation",
        "--skip-git-repo-check",
        "-s", "read-only",
        "-c", 'approval_policy="never"',
        "Reply with just the single word OK",
    ]
    if run_fn is not None:
        res = run_fn(cmd)
        if isinstance(res, tuple):
            rc, out, err = res
        else:
            rc = getattr(res, "returncode", 1)
            out = getattr(res, "stdout", "") or ""
            err = getattr(res, "stderr", "") or ""
    else:
        if not Path(cmd[0]).is_file():
            return False, f"codex binary missing: {cmd[0]}"
        tmp_dir = tempfile.mkdtemp(prefix="codex-probe-")
        try:
            proc = subprocess.run(
                cmd,
                cwd=tmp_dir,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            rc, out, err = proc.returncode, proc.stdout or "", proc.stderr or ""
        except subprocess.TimeoutExpired:
            return False, f"codex probe timed out after {timeout}s"
        except OSError as exc:
            return False, f"codex probe failed: {exc}"
        finally:
            try:
                Path(tmp_dir).rmdir()
            except OSError:
                pass
    combined = f"{out}\n{err}".strip()
    if hits_limit(combined):
        return False, "codex probe still hit usage limit"
    if rc == 0:
        clear(queue, now=now, reason="codex-exec-probe-ok", no_ramp=True)
        return True, "codex probe succeeded; lockout cleared"
    # Even if stdout didn't match, check if session log updated cleanly
    cleared, why = reconcile_from_sessions(queue, now=now, sessions_dir=sessions_dir)
    if cleared:
        return True, why
    return False, f"codex probe did not succeed (rc={rc})"


def probe_if_due(queue, now=None, interval_sec=PROBE_RECHECK_SEC, run_fn=None, timeout=45, sessions_dir=None, codex_bin=None):
    """During a multi-hour lockout, periodically probe `codex exec` so upgrades/resets auto-clear."""
    blocked, _, _ = is_blocked(queue, now=now, sessions_dir=sessions_dir)
    if not blocked:
        return False, "not blocked"
    if run_fn is None and os.environ.get("AQ_TEST_NO_IMSG") == "1":
        return False, "probe skipped in test sandbox"
    now_ts = now_et(now).timestamp()
    stamp_file = Path(queue) / "state" / "codex-probe-check.ts"
    try:
        last_ts = float(stamp_file.read_text(encoding="utf-8").strip())
        if now_ts - last_ts < interval_sec:
            return False, "probe not due"
    except (OSError, ValueError):
        pass
    try:
        stamp_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = stamp_file.with_name(stamp_file.name + ".tmp")
        tmp.write_text(f"{now_ts:.3f}\n", encoding="utf-8")
        tmp.replace(stamp_file)
    except OSError:
        pass
    return probe_cli(queue, now=now, run_fn=run_fn, timeout=timeout, sessions_dir=sessions_dir, codex_bin=codex_bin)


def retire_alert(queue):
    """Nov 23 2026: the CODEX-DOWN alert flag outlived the quota flag (reset at 05:48, probe PASS 05:54) and the monitor brief kept
    saying Codex was exhausted until Nov 28. Clearing the quota flag must clear the alert too."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import raise_alert
        raise_alert.clear_alert(Path(queue), "CODEX-DOWN")
    except Exception:  # noqa: BLE001
        pass


def reconcile_alert(queue, now=None):
    """Called by the monitor brief: a CODEX-DOWN alert with no live quota hold is stale and is retired."""
    flag = Path(queue) / "ALERT-CODEX-DOWN.flag"
    if flag.exists() and not is_blocked(queue, now=now)[0]:
        retire_alert(queue)
        return True
    return False


def probe_finished_clean(queue, key, now=None):
    """Called when a Codex task finishes without a usage-limit hit. Clears the flag if it was the probe."""
    pkey, _ = probe_info(queue)
    if pkey and pkey == key:
        return clear(queue, now=now)
    return False


def _tail(path, limit=20000):
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - limit))
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return ""


MAX_LOG_AGE_SEC = 2 * 3600
# Nov 20 2026 13:17 ET: one Codex limit said "try again Nov 25 12:37 PM" yet launches kept working
# afterwards (per model or per account). A breaker that trusted that date would have stopped every
# Codex lane for 5 days. So a hit pauses for at most MAX_PAUSE_MIN; if the limit is real, the next
# run after the pause trips it again (one task per window instead of dozens).
MAX_PAUSE_MIN = int(os.environ.get("CODEX_QUOTA_MAX_PAUSE_MIN", "30"))


def record_from_dir(queue, task_dir, now=None):
    """Return (hit, pause_until). Writes the flag on a fresh, real usage-limit error."""
    task_dir = Path(task_dir)
    now = now_et(now)
    for name in LOGS:
        path = task_dir / name
        try:
            if now.timestamp() - path.stat().st_mtime > MAX_LOG_AGE_SEC:
                continue  # an old log from an earlier attempt or day is not evidence of a live limit
        except OSError:
            continue
        text = _tail(path)
        if hits_limit(text):
            stated = parse_reset(text, now=now)
            pause_until = now + dt.timedelta(minutes=MAX_PAUSE_MIN)
            # A "try again at <already past>" time must not replace the fresh pause
            # with an expired flag (the probe would look un-rearmed).
            if stated is not None and stated > now and stated < pause_until:
                pause_until = stated
            prev_stated, prev_confirms = stated_info(queue)
            confirms = 0
            if stated is not None:
                same = prev_stated is not None and abs((prev_stated - stated).total_seconds()) <= 3600
                confirms = (prev_confirms + 1) if same else 1
                if confirms >= TRUST_AFTER_CONFIRMS and stated > pause_until:
                    pause_until = stated  # confirmed reset: no more probes into a known limit
            current = read_reset(queue)
            if current is None or current < pause_until:
                reason = "Codex usage limit reached" + (
                    f"; Codex says try again {stated.strftime('%Y-%m-%d %H:%M ET')}" if stated else "")
                write_flag(queue, pause_until, reason, source=str(path), now=now, stated=stated, confirms=confirms)
                # One system alert per fresh incident (fault tests Nov 20 2026). The 30-minute
                # pause (COS) stays the hold; this only notifies.
                if current is None or current <= now:
                    try:
                        sys.path.insert(0, str(Path(__file__).resolve().parent))
                        import raise_alert
                        raise_alert.raise_alert(Path(queue), "CODEX-DOWN", reason + ". Codex launches are paused briefly and will probe again.", send_imsg=True)
                    except Exception:
                        pass
            return True, pause_until
    return False, None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--check-dir")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--probe-if-due", action="store_true")
    ap.add_argument("--clear", action="store_true")
    args = ap.parse_args(argv)
    if args.check_dir:
        hit, reset_at = record_from_dir(args.queue, args.check_dir)
        if hit:
            print(f"codex usage limit; reset {reset_at}")
            return 3
        return 0
    if args.clear:
        cleared = clear(args.queue, reason="manual-cli-clear", no_ramp=True)
        print("cleared" if cleared else "no flag to clear")
        return 0
    if args.probe:
        ok, msg = probe_cli(args.queue)
        print(msg)
        return 0 if ok else 3
    if args.probe_if_due:
        ok, msg = probe_if_due(args.queue)
        print(msg)
        return 0
    blocked, reset_at, why = is_blocked(args.queue)
    print(why or f"not blocked (last reset {reset_at})")
    return 0


if __name__ == "__main__":
    sys.exit(main())


# t1151u: daily Codex budget and priority gate. After the Nov 23 reset the dispatcher launched
# 10 at once and the top-up generator staged ~60 maintenance tickets; routine work must not eat
# the reset. Budget defaults to 40 Codex launches per ET day (override: state/CODEX_DAILY_BUDGET).
# Value rank (0=A live interest, 1=B conversion, 2=C discovery, 3=D maintenance):
#   used <  60% of budget: any tier; 60-100%: A and B only; >= 100%: A only.
BUDGET_LOG_REL = "dispatch/codex-launches.tsv"
BUDGET_DEFAULT = 40


def daily_budget(queue) -> int:
    try:
        return max(1, int((Path(queue) / "state" / "CODEX_DAILY_BUDGET").read_text().strip()))
    except (OSError, ValueError):
        return BUDGET_DEFAULT


def launches_today(queue, now=None) -> int:
    import datetime as _dt
    day = _dt.datetime.fromtimestamp(now if now is not None else time.time()).strftime("%Y-%m-%d")
    try:
        lines = (Path(queue) / BUDGET_LOG_REL).read_text().splitlines()
    except OSError:
        return 0
    return sum(1 for l in lines if l.startswith(day))


def usage_by_tier(queue, now=None) -> dict:
    """t1166u: real Codex launches today split by the tier recorded at launch (A/B/C/D; '?' for old float rows)."""
    import datetime as _dt
    day = _dt.datetime.fromtimestamp(now if now is not None else time.time()).strftime("%Y-%m-%d")
    out = {"total": 0, "A": 0, "B": 0, "C": 0, "D": 0, "?": 0, "budget": daily_budget(queue)}
    try:
        lines = (Path(queue) / BUDGET_LOG_REL).read_text().splitlines()
    except OSError:
        return out
    for line in lines:
        if not line.startswith(day):
            continue
        out["total"] += 1
        parts = line.split("\t")
        try:
            r = float(parts[2])
            t = "ABCD"[int(r)] if float(r).is_integer() and 0 <= r <= 3 else "?"
        except (IndexError, ValueError):
            t = "?"
        out[t] += 1
    return out


def record_launch(queue, key, rank, now=None, economic=None) -> None:
    """t1169u: a 4th column records the allocation class (econ/non) so the per-class hourly rate is exact."""
    import datetime as _dt
    stamp = _dt.datetime.fromtimestamp(now if now is not None else time.time()).strftime("%Y-%m-%d %H:%M:%S")
    p = Path(queue) / BUDGET_LOG_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    extra = "" if economic is None else ("\tecon" if economic else "\tnon")
    with p.open("a") as fh:
        fh.write(f"{stamp}\t{key}\t{rank}{extra}\n")


# t1166u (Nov 23 2026, Rodney: "Codex is available"; self-imposed caps must not delay authorized work, never
# overspend or launch into a known quota failure). The plan is a flat-rate ChatGPT subscription (codex login
# status: "Logged in using ChatGPT", rate_limits.plan_type prolite, no credits, no per-use charge). The real
# limit is the provider's weekly window. Economic tickets may run past the self-imposed daily budget while the
# real weekly usage stays under an even pace line; maintenance and other non-economic work stays throttled.
PACE_SLACK_PCT = 10.0      # may run up to 10 points ahead of an even spread across the window
PACE_CEILING_PCT = 85.0    # never spend the last 15% of the week on past-budget launches
SESSIONS_DIR = Path.home() / ".codex" / "sessions"


RATE_CACHE = Path(__file__).resolve().parent.parent / "state" / "codex-rate-limits.json"
RATE_CACHE_MAX_AGE_SEC = 6 * 3600
RATE_SCAN_FILES = 40


def real_rate_limits(sessions_dir=None, now=None):
    """Latest provider rate_limits block from Codex session logs (no credentials read). None if unknown.
    t1169u: at 08:58 ET a burst of fresh sessions (none had logged rate_limits yet) filled the 8 newest files, the window
    read as unknown and the fallback count held 1 ticket. Now scans RATE_SCAN_FILES files and, for the live default
    directory only, falls back to the last good reading cached in state/codex-rate-limits.json (max 6 h old)."""
    import json as _json
    env_dir = os.environ.get("CODEX_SESSIONS_DIR")
    use_cache = not sessions_dir and not env_dir
    root = Path(sessions_dir) if sessions_dir else Path(env_dir or SESSIONS_DIR)
    try:
        files = sorted(root.glob("*/*/*/*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)[:RATE_SCAN_FILES]
    except OSError:
        files = []
    for f in files:
        try:
            lines = f.read_text(errors="replace").splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            if '"rate_limits"' not in line:
                continue
            try:
                obj = _json.loads(line)
            except ValueError:
                continue
            stack = [obj]
            while stack:
                cur = stack.pop()
                if isinstance(cur, dict):
                    rl = cur.get("rate_limits")
                    if isinstance(rl, dict) and isinstance(rl.get("primary"), dict):
                        out = dict(rl, _seen_mtime=f.stat().st_mtime)
                        if use_cache:
                            try:
                                RATE_CACHE.parent.mkdir(parents=True, exist_ok=True)
                                tmp = RATE_CACHE.with_name(RATE_CACHE.name + ".tmp")
                                tmp.write_text(_json.dumps(out))
                                tmp.replace(RATE_CACHE)
                            except OSError:
                                pass
                        return out
                    stack.extend(cur.values())
                elif isinstance(cur, list):
                    stack.extend(cur)
    if use_cache:
        try:
            cached = _json.loads(RATE_CACHE.read_text())
            if time.time() - float(cached.get("_seen_mtime", 0)) <= RATE_CACHE_MAX_AGE_SEC:
                return cached
        except (OSError, ValueError, TypeError):
            pass
    return None


def real_pace_ok(now=None, limits=None, sessions_dir=None):
    """(ok, why): True only with a known flat-rate weekly window, no limit reached, and usage under the pace line."""
    now = time.time() if now is None else now
    rl = limits if limits is not None else real_rate_limits(sessions_dir)
    if not rl:
        return False, "real quota unknown"
    if rl.get("rate_limit_reached_type") or rl.get("spend_control_reached"):
        return False, "provider limit reached"
    prim = rl.get("primary") or {}
    try:
        used = float(prim.get("used_percent"))
        window = float(prim.get("window_minutes")) * 60
        resets = float(prim.get("resets_at"))
    except (TypeError, ValueError):
        return False, "real quota unknown"
    if resets <= now:
        return False, "weekly window rolled over since last reading"
    elapsed_pct = max(0.0, min(100.0, (now - (resets - window)) / window * 100))
    line = min(PACE_CEILING_PCT, elapsed_pct + PACE_SLACK_PCT)
    ok = used < line
    return ok, f"real weekly {used:.0f}% used vs pace line {line:.0f}% ({elapsed_pct:.0f}% of window elapsed)"


# t1167u follow-up (Nov 23 2026 23:10 ET): "don't let artificial budgets or routing prevent high-value work, but
# preserve enough capacity for recovery." Economic tier A/B tickets get a separate allowance of the pace line plus
# ECON_EXTRA_PCT, hard-capped at ECON_RESERVE_CAP_PCT total weekly use (recovery reserve) and below the 85% ceiling.
# Maintenance and non-economic work keep the plain pace line. At most ECON_SCOUT_MAX econ scouts run at once on the
# extra allowance.
ECON_EXTRA_PCT = 5.0
ECON_RESERVE_CAP_PCT = 35.0
ECON_SCOUT_MAX = 4  # t1169u: was 2 under the old pace allowance; econ-B now has a real-quota ceiling
ECON_SCOUT_RE = re.compile(r"econ-scout|econ-buyer")


def econ_pace_ok(now=None, limits=None, sessions_dir=None):
    """(ok, why) for economic tier A/B tickets: pace line + ECON_EXTRA_PCT, below 35% and 85%."""
    now = time.time() if now is None else now
    rl = limits if limits is not None else real_rate_limits(sessions_dir)
    if not rl:
        return False, "real quota unknown"
    if rl.get("rate_limit_reached_type") or rl.get("spend_control_reached"):
        return False, "provider limit reached"
    prim = rl.get("primary") or {}
    try:
        used = float(prim.get("used_percent"))
        window = float(prim.get("window_minutes")) * 60
        resets = float(prim.get("resets_at"))
    except (TypeError, ValueError):
        return False, "real quota unknown"
    if resets <= now:
        return False, "weekly window rolled over since last reading"
    elapsed_pct = max(0.0, min(100.0, (now - (resets - window)) / window * 100))
    line = min(ECON_RESERVE_CAP_PCT, PACE_CEILING_PCT - 0.01, elapsed_pct + PACE_SLACK_PCT + ECON_EXTRA_PCT)
    return used < line, f"economic allowance: real weekly {used:.0f}% used vs econ line {line:.0f}% (reserve cap {ECON_RESERVE_CAP_PCT:.0f}%)"


def running_econ_scouts(queue, home=None):
    """Live econ scout runs (pid alive, no RESULT.md)."""
    import os
    n = 0
    home = Path(home) if home else Path.home()
    for lane in ("headless", "cloud"):
        try:
            pids = list((Path(queue) / lane).glob("T-*.pid"))
        except OSError:
            continue
        for pidf in pids:
            name = pidf.name[:-4]
            if not ECON_SCOUT_RE.search(name) or (home / name / "RESULT.md").exists():
                continue
            try:
                os.kill(int(pidf.read_text().split()[0]), 0)
            except (OSError, ValueError, IndexError):
                continue
            n += 1
    return n


# t1169u (Nov 24 2026 8:54 AM ET, Rodney: "Replace rigid throttling with quota-aware, value-based allocation that
# preserves a sensible recovery reserve without leaving capable workers idle for hours."). Incident: Monday 7 PM to
# midnight spent 9% -> 26% of the weekly window (about 250 launches, 7%/h peak), then the cumulative even-pace line
# (elapsed + 10) and the 40/day count held almost everything from 00:15 to 08:55 ET: 9 to 13 launches an hour, headless
# 0 to 4 of 20 live, ~70k dispatch-codex-budget-skip lines. The "44/40" then "133/40" counts were real launches (all
# tiers plus .aN retries), allowed past the count by the economic/real-quota exceptions; the gate message mislabeled
# every one of them as "tier-A over budget".
#
# t1285u (Rodney, Nov 25 2026 9:33 AM: "don't worry about codex quota, it has weird calculations"): production
# does NOT throttle on the weekly percentage, a launch rate, a recovery ceiling or the daily launch count. Codex runs
# at the dispatcher's normal concurrency and backs off only on a real provider error: the "You've hit your usage
# limit" message or an HTTP 429 error line (hits_limit -> record_from_dir -> write_flag -> is_blocked), or the
# provider itself reporting the limit reached. The weekly reading is shown as information only.
# Everything below (fair rate, class multipliers, ceilings, NONECON_GAP, the daily count in state/CODEX_DAILY_BUDGET)
# is the legacy t1169u/t1265u pacer. It runs only when CODEX_QUOTA_PCT_THROTTLE=1, which the replay tests set.
# No credits are ever bought.
ALLOC_CEILING_PCT = float(os.environ.get("CODEX_ALLOC_CEILING_PCT", "88"))   # recovery reserve: last 12% of the week
HARD_RESERVE_PCT = float(os.environ.get("CODEX_HARD_RESERVE_PCT", "4"))      # tier A stops with 4% left
# Economic tier A/B may burst whenever real quota exists, but never past a moving ceiling that still leaves
# MIN_RATE_PCT_H for every remaining hour of the week (about 4 launches an hour), so a burst can never starve tonight.
MIN_RATE_PCT_H = float(os.environ.get("CODEX_MIN_RATE_PCT_H", "0.25"))
DEFAULT_COST_PCT = 0.065
# Rate shares of the fair rate (remaining quota to the ceiling / remaining hours) for the rate-limited classes.
CLASS_MULT = {"econ-B": 3.0, "econ-C": 2.0, "B": 1.0, "C": 0.5, "D": 0.3}
CLASS_FLOOR_PER_H = {"econ-B": 1, "econ-C": 2, "B": 1, "C": 1, "D": 0}
# Non-economic work runs on its rate share (a tighter pace) and stops NONECON_GAP points below the economic ceiling, so
# maintenance can never take the headroom economic work needs. 09:17 ET: an elapsed+slack line left 70+ maintenance
# tickets and free workers idle until about 10 PM after the Monday burst; the rate share alone is the tighter pace.
NONECON_GAP = {"B": 6.0, "C": 8.0, "D": 10.0}


def alloc_class(rank, economic):
    rank = int(rank) if rank is not None else 2
    if rank <= 0:
        return "A"
    if economic and rank <= 2:
        return "econ-B" if rank == 1 else "econ-C"
    return {1: "B", 2: "C"}.get(rank, "D")


_LAUNCH_ROWS_CACHE = {}


def _launch_rows(queue):
    # Dec 4 2026 (Mini Ops, load 42): capacity_guardian calls this about 100 times per tick (once per ready ticket via
    # budget_allows), re-parsing the whole budget log with strptime each time (975k strptime calls, 9 s of a 15 s
    # snapshot). Cache the parsed rows by file mtime and size: identical output, parsed once per log change.
    path = Path(queue) / BUDGET_LOG_REL
    try:
        st = path.stat()
        sig = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return []
    hit = _LAUNCH_ROWS_CACHE.get(sig)
    if hit is not None:
        return list(hit)
    rows = _launch_rows_uncached(queue)
    _LAUNCH_ROWS_CACHE.clear()
    _LAUNCH_ROWS_CACHE[sig] = tuple(rows)
    return rows


def _launch_rows_uncached(queue):
    try:
        lines = (Path(queue) / BUDGET_LOG_REL).read_text().splitlines()
    except OSError:
        return []
    out = []
    for l in lines:
        parts = l.split("\t")
        if len(parts) < 2:
            continue
        try:
            ts = dt.datetime.strptime(parts[0], "%Y-%m-%d %H:%M:%S").timestamp()
        except ValueError:
            continue
        try:
            r = int(float(parts[2])) if len(parts) > 2 else 2
        except ValueError:
            r = 2
        econ = None if len(parts) < 4 else (parts[3].strip() == "econ")
        out.append((ts, parts[1], r, econ))
    return out


def _row_class(queue, key, rank, cache, econ=None):
    """Class of a logged launch: the recorded econ column, else recomputed from the task folder name."""
    if econ is not None:
        return alloc_class(rank, econ)
    if rank <= 0:
        return "A"
    if rank >= 3:
        return "D"
    base = key.split(".")[0]
    if base not in cache:
        econ = False
        try:
            import value_tier as _vt
            hits = list(Path.home().glob(base + "-*"))[:1] or list((Path(queue) / "ready").glob(base + "-*"))[:1]
            econ = bool(hits and _vt.is_economic(hits[0]))
        except Exception:  # noqa: BLE001
            econ = False
        cache[base] = econ
    return alloc_class(rank, cache[base])


def quota_state(queue, now=None, limits=None, sessions_dir=None, rows=None):
    """Real weekly quota snapshot for allocation and reports. None when the provider window is unknown."""
    now = time.time() if now is None else float(now)
    rl = limits if limits is not None else real_rate_limits(sessions_dir)
    if not rl or not isinstance(rl.get("primary"), dict):
        return None
    prim = rl["primary"]
    try:
        used = float(prim.get("used_percent"))
        window = float(prim.get("window_minutes")) * 60
        resets = float(prim.get("resets_at"))
    except (TypeError, ValueError):
        return None
    rolled = resets <= now
    if rolled:  # the window reset since the last reading: a fresh window
        while resets <= now:
            resets += window
        used = 0.0
    start = resets - window
    rows = _launch_rows(queue) if rows is None else rows
    since_start = [r for r in rows if r[0] >= start]
    seen = float(rl.get("_seen_mtime") or now)
    in_flight_n = 0 if rolled else sum(1 for r in rows if r[0] > seen)
    cost = DEFAULT_COST_PCT
    if used >= 3 and len(since_start) >= 40:
        cost = max(0.02, min(0.5, used / len(since_start)))
    eff_used = used + in_flight_n * cost
    hours_left = max(0.25, (resets - now) / 3600)
    fair = max(0.0, (ALLOC_CEILING_PCT - eff_used) / hours_left)
    return {"used": used, "eff_used": eff_used, "in_flight": in_flight_n, "cost": cost, "resets": resets,
            "hours_left": hours_left, "elapsed_pct": max(0.0, min(100.0, (now - start) / window * 100)),
            "fair_pct_h": fair, "reached": bool(rl.get("rate_limit_reached_type") or rl.get("spend_control_reached")),
            "launches_window": len(since_start), "rolled": rolled}


def _pct_throttle() -> bool:
    """Legacy percentage pacing (t1169u/t1265u), off by default since t1285u. Kept behind a flag for replay tests."""
    return os.environ.get("CODEX_QUOTA_PCT_THROTTLE") == "1"


def allocate(queue, rank, economic=False, now=None, limits=None, sessions_dir=None, rows=None, qs=None):
    """(allowed, why, info) from the real weekly quota. info None when real quota is unknown."""
    now = time.time() if now is None else float(now)
    qs = qs if qs is not None else quota_state(queue, now, limits, sessions_dir, rows=rows)
    cls = alloc_class(rank, economic)
    if qs is None:
        return None, "real quota unknown", None
    if not _pct_throttle():
        blocked, _reset, why_b = is_blocked(queue, dt.datetime.fromtimestamp(now))
        if blocked:
            return False, why_b, qs
    if qs["reached"]:
        return False, "provider weekly limit reached", qs
    if not _pct_throttle():
        # t1285u (Rodney, Nov 25 9:33 AM ET): the weekly percentage is unreliable (read 40% after reading higher the
        # day before). Never hold Codex on it. Normal dispatcher concurrency applies; back off only on a real
        # provider error (429 / "You've hit your usage limit", recorded by record_from_dir -> is_blocked).
        return True, (f"alloc {cls}: open (weekly reading {qs['used']:.0f}% is informational only; "
                      f"backs off only on a provider usage-limit or 429)"), qs
    econ_ceiling = min(ALLOC_CEILING_PCT, ALLOC_CEILING_PCT - MIN_RATE_PCT_H * qs["hours_left"] + 0.0)
    head = (f"weekly {qs['used']:.0f}% used"
            f"{' +' + format(qs['in_flight'] * qs['cost'], '.1f') + '% in flight' if qs['in_flight'] else ''}, "
            f"{qs['hours_left']:.0f} h to reset")
    if cls == "A":
        ok = qs["eff_used"] < 100 - HARD_RESERVE_PCT
        return ok, f"alloc A: {head}; tier A runs until {HARD_RESERVE_PCT:.0f}% is left", qs
    # t1265u: the moving burst ceiling is not a provider quota. Once ahead
    # of it, run useful work on a measured rate instead of waiting hours.
    # The hard recovery reserve still applies to every non-emergency class.
    if qs["eff_used"] >= ALLOC_CEILING_PCT:
        return False, f"alloc {cls}: {head}; recovery reserve", qs
    if cls == "econ-B" and qs["eff_used"] < econ_ceiling:
        return True, f"alloc econ-B: {head} below burst ceiling {econ_ceiling:.0f}%", qs
    if cls in NONECON_GAP and qs["eff_used"] >= ALLOC_CEILING_PCT - NONECON_GAP[cls]:
        return False, f"alloc {cls}: {head}; headroom reserved for economic work", qs
    rows = _launch_rows(queue) if rows is None else rows
    cache = {}
    recent = sum(1 for row in rows if now - 3600 <= row[0] <= now
                 and _row_class(queue, row[1], row[2], cache, row[3] if len(row) > 3 else None) == cls)
    # Ahead of the old burst line, bound aggregate spend across classes.
    # Otherwise independently floored class rates can spend the reserve early.
    total_recent = sum(1 for row in rows if now - 3600 <= row[0] <= now)
    total_allowed = max(1.0, qs["fair_pct_h"] / qs["cost"])
    if qs["eff_used"] >= econ_ceiling and total_recent >= total_allowed:
        return False, (f"alloc {cls}: real quota remains; rate-paced {total_recent} launches/h vs "
                       f"{total_allowed:.1f}/h, not a provider limit ({head})"), qs
    allowed_h = max(CLASS_FLOOR_PER_H[cls], qs["fair_pct_h"] * CLASS_MULT[cls] / qs["cost"])
    ok = recent < allowed_h
    return ok, (f"alloc {cls}: {recent} launches in last 60 min vs {allowed_h:.0f}/h ({head}, fair "
                f"{qs['fair_pct_h']:.2f}%/h, {qs['cost']:.3f}%/launch)"), qs


def budget_allows(queue, rank, now=None, economic=False, pace=None, entry=None, econ_pace=None, scouts_running=None,
                  limits=None):
    """(allowed, why). rank is value_tier rank: lower is more valuable. economic: value_tier.is_economic(entry).
    Real-quota allocation (t1169u) when the provider window is known; the daily count only when it is unknown.
    pace/econ_pace are accepted for old callers and ignored when real quota is known."""
    rank = int(rank) if rank is not None else 2
    ok, why, info = allocate(queue, rank, economic=economic, now=now, limits=limits)
    if info is not None:
        return ok, why
    if not _pct_throttle():
        blocked, _reset, why_b = is_blocked(queue, now=dt.datetime.fromtimestamp(now) if now is not None else None)
        if blocked:
            return False, why_b
        return True, "real quota reading unknown; no count throttle (t1285u), backs off only on a provider usage-limit or 429"
    # Fallback: real quota unknown. Conservative daily count; tier A always, economic A/B up to the count.
    budget = daily_budget(queue)
    used = launches_today(queue, now)
    if rank <= 0:
        return True, f"real quota unknown; tier A allowed ({used} launches today, fallback count {budget})"
    if used < budget and (economic or used < int(budget * 0.6) or rank <= 1):
        return True, f"real quota unknown; fallback count {used}/{budget}"
    return False, f"real quota unknown; fallback count {used}/{budget} spent (tiers past A held)"


def allocation_status(queue, now=None):
    """One line for the monitor brief: real quota and which classes can launch now."""
    now = time.time() if now is None else float(now)
    qs = quota_state(queue, now)
    u = usage_by_tier(queue, now)
    if qs is None:
        return f"Codex allocation: real quota unknown, fallback daily count {u['total']}/{u['budget']}"
    rows = _launch_rows(queue)
    opens = []
    for cls, (rank, econ) in (("A", (0, False)), ("econ-B", (1, True)), ("econ-C", (2, True)),
                              ("B", (1, False)), ("C", (2, False)), ("D", (3, False))):
        ok, _, _ = allocate(queue, rank, econ, now=now, rows=rows, qs=qs)
        opens.append(f"{cls} {'open' if ok else 'held'}")
    reset = dt.datetime.fromtimestamp(qs["resets"]).strftime("%a %b %d %H:%M ET")
    if not _pct_throttle():
        return (f"Codex allocation: no percentage throttle (t1285u); weekly reading {qs['used']:.0f}% (informational, resets {reset}); "
                f"launches today {u['total']}; backs off only on a provider usage-limit or 429; " + ", ".join(opens))
    return (f"Codex allocation: weekly {qs['used']:.0f}% used ({qs['elapsed_pct']:.0f}% of window elapsed, resets {reset}), "
            f"fair {qs['fair_pct_h']:.2f}%/h to the {ALLOC_CEILING_PCT:.0f}% recovery ceiling, ~{qs['cost']:.3f}% per launch; "
            f"launch attempts today {u['total']} (A {u['A']}, B {u['B']}, C {u['C']}, D {u['D']}, retries included); "
            + ", ".join(opens))
