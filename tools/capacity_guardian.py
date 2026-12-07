#!/usr/bin/env python3
"""Capacity guardian for the Mac Mini agent queue.

Rodney, Nov 20, 2026, 7:39 PM ET (t1062u): use the Mini's capacity locally and
across every agent lane; wake up to nothing idle, no silent errors, and work
actually done.

This module enforces that rule on every watchdog tick:

  (a) Idle detector: any lane idle more than 10 minutes with work available,
      or a launchable-ready pile of zero, auto-refills from SEEDS.md,
      next-queue, headless_guard.generate, and overnight_topup. Real pipeline
      work only. No filler.
  (b) Failed jobs are diagnosed and retried once immediately, then parked
      with a reason if the retry cannot run or already failed.
  (c) Lane health checks (Gemini quota, Chrome tabs, Google/LinkedIn
      sign-in cache, Instinct/Dots responsiveness, disk) reroute work to
      healthy lanes instead of stalling.
  (d) Concurrency is only raised when recent load.csv measurements show
      headroom. It is never guessed, and it is never raised past the proven
      ceilings (burst 20, overnight planning 8) after the Nov 19 6:57 PM
      and Nov 20 8 AM incidents.
  (e) A 5 AM ET top-up restocks 8 hours of real work if coverage has
      drained, separate from the 9:30 PM / 10 PM overnight batch marker.
  (f) A 4:50 AM ET morning proof report is written under reports/ and
      published when a publisher is provided.

Alerts go through tools/raise_alert.py (Rodney and Chief of Staff), never
log-only. Hooked from watchdog.sh after dispatch_pass.py.

  python3 tools/capacity_guardian.py --queue Q --tick
  python3 tools/capacity_guardian.py --queue Q --dry-run
  python3 tools/capacity_guardian.py --queue Q --morning-proof
  python3 tools/capacity_guardian.py --queue Q --topup-5am
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

QUEUE_DEFAULT = Path.home() / "agent-queue"
ET = dt.timezone(dt.timedelta(hours=-5))
IDLE_SECONDS = 10 * 60
HEADLESS_FLOOR = 8
SUPPLY_DECLINE_FLOOR = HEADLESS_FLOOR
ALERT_KIND = "CAPACITY"
ALERT_REPEAT_SEC = 30 * 60
STATE_REL = "dispatch/capacity-guardian.state.json"
REPORTS_REL = "reports"
OVERNIGHT_CONCURRENCY_DEFAULT = 8
BURST_CAP_MAX = 20
STRAINED_CAP = 8
MIN_FREE_GIB = 10.0
LOAD_HEALTHY_RATIO = 0.8
LOAD_STRAIN_RATIO = 1.5
MEM_HEALTHY_PCT = 25.0
MEM_STRAIN_PCT = 15.0
STRAIN_SAMPLES = 3
RESTORE_NORMAL_SAMPLES = 3
RESTORE_BURST_SAMPLES = 6
NORMAL_CAP = 16
FIVE_AM = dt.time(4, 0)
FIVE_AM_END = dt.time(4, 20)
MORNING_PROOF = dt.time(4, 50)
MORNING_PROOF_END = dt.time(5, 5)
FIVE_AM_TARGET_H = 8.0
# Measured low-watermark (t1085u): coverage is staged work in MEASURED hours
# (ESTIMATE_MIN x actual/estimate ratio, tools/measured_throughput.py) divided by
# the sustainable overnight concurrency. Below the floor, restock from real sources.
MEASURED_FLOOR_H = 3.0
WATERMARK_COOLDOWN_SEC = 20 * 60
WATERMARK_BUDGET_SEC = 15  # cap restock+hunt so a thin pile cannot spike a tick
SAMPLE_MAX_GAP_MIN = 5.0  # one dispatcher sample covers at most 5 minutes (passes run every 60 s)
MAX_RETRIES_PER_TICK = 3
MAX_PARKS_PER_TICK = 3
MAX_REROUTES_PER_TICK = 3
BROWSER_LANES = {"screen", "browser-parallel", "browser", "instinct-handoff", "instinct", "dots"}
HEADLESS_LANES = {"headless", "gemini", "cloud", ""}
ID_FROM_DIR = re.compile(r"^(T-\d+|SAF-\d+|D-\d+|R\d+)")


def now_et(when: dt.datetime | None = None) -> dt.datetime:
    if when is None:
        return dt.datetime.now().astimezone()
    if when.tzinfo is None:
        return when.replace(tzinfo=ET)
    return when.astimezone()


def stamp_et(when: dt.datetime | None = None) -> str:
    return now_et(when).strftime("%Y-%m-%d %H:%M:%S ET")


def firstline(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return ""


def lane_of(folder: Path) -> str:
    raw = firstline(folder / "LANE").lower() if (folder / "LANE").is_file() else ""
    return raw or "headless"


def append_log(path: Path, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line.rstrip() + "\n")


def state_path(queue: Path) -> Path:
    return Path(queue) / STATE_REL


def load_state(queue: Path) -> dict:
    path = state_path(queue)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"lanes": {}, "last_alert_epoch": 0, "checked": ""}


def save_state(queue: Path, state: dict, dry_run: bool) -> None:
    if dry_run:
        return
    path = state_path(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".capacity-guardian.state.tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def default_log(task: str, event: str, detail: str) -> None:
    print(f"{task}\t{event}\t{detail}")


def _pid_alive(pid_text: str) -> bool:
    try:
        pid = int(str(pid_text).strip())
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _count_lane_pids(queue: Path, lane: str) -> int:
    folder = Path(queue) / lane
    if not folder.is_dir():
        return 0
    live = 0
    for pf in list(folder.glob("*.pid")):
        try:
            text = pf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if _pid_alive(text.splitlines()[0] if text.strip() else ""):
            live += 1
    return live


def _screen_live(queue: Path) -> int:
    lock = Path(queue) / "screen.lock"
    if not lock.is_dir():
        return 0
    pid = firstline(lock / "pid")
    return 1 if _pid_alive(pid) else 0


def _iter_task_dirs(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    out = []
    for entry in root.iterdir():
        if entry.is_dir() and ID_FROM_DIR.match(entry.name):
            out.append(entry)
    return out


def _iter_recent_home_task_dirs(home: Path, now_ts: float, max_age: float) -> list[Path]:
    """Task dirs under home whose directory mtime is within max_age.

    Scanning every historical T-* folder and reading RESULT.md on each one
    made capacity_guardian ticks last 5-10 minutes once leftover ticket
    dirs passed 10k (Nov 27 2026). Directory mtime updates when the ticket
    is written, so older finished work is skipped in a single scandir.
    """
    if not home.is_dir():
        return []
    cutoff = now_ts - max_age
    out = []
    try:
        with os.scandir(home) as it:
            for entry in it:
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    if not ID_FROM_DIR.match(entry.name):
                        continue
                    if entry.stat(follow_symlinks=False).st_mtime < cutoff:
                        continue
                except OSError:
                    continue
                out.append(Path(entry.path))
    except OSError:
        return []
    return out


CODEX_FREE_NAME_RE = re.compile(r"^T-\d+[a-z]?-(handoff-(instinct|dots|muse)|ada-outreach-send-)")


def _budget_refused(queue: Path, folder: Path) -> bool:
    """R6 (Nov 23 2026): headless (Codex) tickets the daily Codex budget gate would refuse are not eligible
    supply. The guard reported 'eligible' work all evening that dispatch_pass skipped with
    dispatch-codex-budget-skip. Same gate and tier as dispatch_pass.track_launch."""
    if lane_of(folder) == "gemini" or CODEX_FREE_NAME_RE.match(folder.name):
        return False  # dispatch_pass gates every runner except gemini.sh and the Codex-free runners
    try:
        tools = str(Path(queue) / "tools")
        if tools not in sys.path:
            sys.path.insert(0, tools)
        import codex_quota
        import value_tier
        ok, _ = codex_quota.budget_allows(Path(queue), int(value_tier.base_rank(folder)),
                                          economic=value_tier.is_economic(folder), entry=folder)
        return not ok
    except Exception:  # noqa: BLE001
        return False


def _gemini_blocked_now(queue: Path) -> bool:
    """Bool view of _gemini_blocked (defined below; returns (blocked, why))."""
    res = _gemini_blocked(queue)
    return bool(res[0] if isinstance(res, tuple) else res)


def _not_launchable_now(queue: Path, folder: Path) -> bool:
    """t1166u: eligible means the dispatcher would launch it now: no HOLD, no future NOT_BEFORE, lane provider not
    quota-blocked (Gemini out until Nov 28), and the Codex budget gate allows its tier."""
    if (folder / "HOLD").exists():
        return True
    nb = firstline(folder / "NOT_BEFORE") if (folder / "NOT_BEFORE").is_file() else ""
    if nb and nb > dt.datetime.now().strftime("%Y-%m-%d %H:%M"):
        return True
    if lane_of(folder) == "gemini":
        return _gemini_blocked_now(queue)
    return _budget_refused(queue, folder)


def _eligible_ready(queue: Path, lanes: set[str] | None = None, budget_aware: bool = True) -> list[Path]:
    ready = Path(queue) / "ready"
    found = []
    for folder in _iter_task_dirs(ready):
        if (folder / "RESULT.md").is_file():
            continue  # finished in place; never eligible supply
        lane = lane_of(folder)
        if lanes is not None and lane not in lanes:
            continue
        if not (folder / "APPROVED").exists():
            continue
        if budget_aware and _not_launchable_now(queue, folder):
            continue
        found.append(folder)
    return found


def _write_imsg_cache(queue: Path, body: str) -> None:
    try:
        path = Path(queue) / "imsg-last.tsv"
        if not body.endswith("\n"):
            body += "\n"
        path.write_text(body, encoding="utf-8")
    except OSError:
        pass


def _refresh_imsg_cache(queue: Path, now_ts: float) -> None:
    """Ask imsg-read.sh for last inbound epochs and write imsg-last.tsv.

    capacity_guardian used to treat a missing cache as unknown, which made
    Instinct look unresponsive (live=0) whenever held tickets remained, even
    after a recent reply (Nov 20 2026 9:52 PM ET alert, 10 minutes after
    Instinct's 9:42 PM DONE and before the 10:02 PM question).
    """
    helper = Path(queue) / "imsg-read.sh"
    if not helper.is_file():
        return
    since = str(max(0, int(now_ts - 14 * 86400)))
    try:
        shell = next((s for s in ("/bin/zsh", "/bin/bash", "/bin/sh") if Path(s).exists()), None)
        if shell is None:
            return
        result = subprocess.run(
            [shell, str(helper), "--last-inbound", since],
            capture_output=True, text=True, timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return
    if result.returncode != 0 or not (result.stdout or "").strip():
        return
    lines = []
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].lower() in {"instinct", "dots"}:
            try:
                float(parts[1])
            except ValueError:
                continue
            lines.append(f"{parts[0].lower()} {parts[1]}")
    if lines:
        _write_imsg_cache(queue, "\n".join(lines) + "\n")


def _imsg_cache_stale(queue: Path, now_ts: float, max_age: float = 120.0) -> bool:
    cache = Path(queue) / "imsg-last.tsv"
    if not cache.is_file():
        return True
    try:
        return (now_ts - cache.stat().st_mtime) > max_age
    except OSError:
        return True


def _imsg_age_seconds(queue: Path, owner: str, now_ts: float) -> float | None:
    """Best-effort inbound age for Instinct/Dots. Missing cache means unknown."""
    queue = Path(queue)
    if _imsg_cache_stale(queue, now_ts):
        _refresh_imsg_cache(queue, now_ts)
    cache = queue / "imsg-last.tsv"
    for candidate in (
        queue / "dispatch" / f"imsg-last-{owner.lower()}.txt",
        queue / f"imsg-last-{owner.lower()}.txt",
        cache,
    ):
        if not candidate.is_file():
            continue
        try:
            body = candidate.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if candidate == cache:
            for line in body.splitlines():
                if owner.lower() in line.lower():
                    parts = line.split()
                    for tok in parts:
                        try:
                            val = float(tok)
                        except ValueError:
                            continue
                        if val > 1e9:
                            return max(0.0, now_ts - val)
                        if val >= 0:
                            return val
        else:
            try:
                raw = float(body.strip().split()[0])
            except (ValueError, IndexError):
                continue
            if raw > 1e9:
                return max(0.0, now_ts - raw)
            return raw
    return None




def _muse_age_seconds(queue: Path, now_ts: float) -> float | None:
    out = Path(queue) / "muse-out"
    if not out.is_dir():
        return None
    latest = 0.0
    for entry in out.iterdir():
        try:
            latest = max(latest, entry.stat().st_mtime)
        except OSError:
            continue
    if not latest:
        return None
    return max(0.0, now_ts - latest)


def _signin_cache(queue: Path) -> dict:
    """Read a cached sign-in status. Never opens a browser during a tick."""
    result = {"google": "unknown", "linkedin": "unknown", "source": ""}
    for path in (
        Path(queue) / "dispatch" / "signin-cache.json",
        Path(queue) / "profiles" / "signin-cache.json",
        Path(queue) / "dispatch" / "signin-status.txt",
    ):
        if not path.is_file():
            continue
        result["source"] = str(path.name)
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if path.suffix == ".json":
            try:
                data = json.loads(text)
            except ValueError:
                continue
            for key in ("google", "linkedin"):
                val = str(data.get(key) or data.get(key.upper()) or "").lower()
                if "signed" in val or val in {"yes", "ok", "in"}:
                    result[key] = "signed-in" if "not" not in val and "out" not in val else "signed-out"
                elif "out" in val or val in {"no", "expired"}:
                    result[key] = "signed-out"
            return result
        for line in text.splitlines():
            low = line.lower()
            for key in ("google", "linkedin"):
                if key in low:
                    if "not signed" in low or "signed out" in low:
                        result[key] = "signed-out"
                    elif "signed in" in low:
                        result[key] = "signed-in"
        return result
    return result


def _free_gib(queue: Path, simulate: float | None = None) -> float:
    if simulate is not None:
        return float(simulate)
    env = os.environ.get("DISK_GUARD_SIMULATE_FREE_GIB")
    if env:
        try:
            return float(env)
        except ValueError:
            pass
    try:
        import disk_guard
        return float(disk_guard.free_gib())
    except Exception:
        root = Path(queue) if queue else Path.home()
        return shutil.disk_usage(str(root)).free / (1024 ** 3)


def _chrome_metrics(queue: Path) -> dict:
    path = Path(queue) / "dispatch" / "chrome.state"
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return {
                "tabs": int(data.get("tabs") or 0),
                "rss_mb": float(data.get("rss_mb") or 0),
                "heavy": bool(data.get("heavy")),
                "renderers": int(data.get("renderers") or 0),
            }
        except (OSError, ValueError, TypeError):
            pass
    return {"tabs": 0, "rss_mb": 0.0, "heavy": False, "renderers": 0}


def _gemini_blocked(queue: Path) -> tuple[bool, str]:
    try:
        import gemini_quota
        blocked, _, why = gemini_quota.is_blocked(Path(queue))
        return bool(blocked), str(why or "")
    except Exception:
        quota = Path(queue) / "GEMINI_QUOTA.txt"
        if not quota.is_file():
            return False, ""
        text = quota.read_text(encoding="utf-8", errors="replace")
        match = re.search(r"RESET_ET=(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", text)
        if not match:
            return False, text.strip()[:200]
        try:
            reset = dt.datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return True, text.strip()[:200]
        if dt.datetime.now() < reset:
            return True, f"Gemini quota exhausted until {match.group(1)} ET"
        return False, ""


def _load_metrics_from_csv(queue: Path) -> list[dict]:
    path = Path(queue) / "load.csv"
    rows = []
    if not path.is_file():
        return rows
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return rows
    for line in lines[1:]:
        parts = line.split(",")
        if len(parts) < 7:
            continue
        try:
            rows.append({
                "stamp": parts[0],
                "load": float(parts[1]),
                "cores": float(parts[2]),
                "mem": float(parts[3]),
                "swap": float(parts[4]),
                "live": float(parts[5]),
                "cap": float(parts[6]),
            })
        except ValueError:
            continue
    return rows


def snapshot(queue: Path, now: dt.datetime | None = None, free: float | None = None) -> dict:
    queue = Path(queue)
    when = now_et(now)
    now_ts = when.timestamp()
    headless_live = _count_lane_pids(queue, "headless")
    gemini_live = _count_lane_pids(queue, "gemini")
    cloud_live = _count_lane_pids(queue, "cloud")
    screen_live = _screen_live(queue)
    headless_ready = _eligible_ready(queue, {"headless", "gemini", "cloud", ""})
    gemini_ready = [f for f in _eligible_ready(queue, {"gemini"})]
    cloud_ready = [f for f in _eligible_ready(queue, {"cloud"})]
    screen_ready = [f for f in _eligible_ready(queue, {"screen", "browser-parallel", "browser"})]
    ready_all = _iter_task_dirs(queue / "ready")
    launchable = _eligible_ready(queue)
    instinct_age = _imsg_age_seconds(queue, "instinct", now_ts)
    dots_age = _imsg_age_seconds(queue, "dots", now_ts)
    muse_age = _muse_age_seconds(queue, now_ts)
    chrome = _chrome_metrics(queue)
    gem_blocked, gem_why = _gemini_blocked(queue)
    signin = _signin_cache(queue)
    disk = _free_gib(queue, simulate=free)
    paused = (queue / "PAUSED").exists() or (queue / "MEETING_PAUSE").exists()
    instinct_pending = [
        f for f in ready_all
        if lane_of(f) in {"instinct", "instinct-handoff"} or "instinct" in f.name.lower()
    ]
    dots_pending = [
        f for f in list(ready_all) + _iter_task_dirs(queue / "held")
        if "dots" in lane_of(f) or "dots" in f.name.lower()
    ]
    held = _iter_task_dirs(queue / "held")
    # t1151u: held/ tickets wait on Rodney (LinkedIn replies, Fiverr publish, OAuth). Counting them as
    # "16 waiting" made Instinct look silent with work for 3 h when it simply had nothing executable.
    dots_pending = [f for f in dots_pending if f.parent.name != "held"]
    muse_pending = [
        f for f in ready_all
        if "muse" in lane_of(f) or "muse" in f.name.lower()
    ]

    # t1909u (Dec 2 2026): "dots unresponsive with 11 waiting" counted 11 Nov 28-29 dots-apply handoffs that sit in
    # ready/ with HOLD (MAX_ATTEMPTS reached, each RESULT "no eligible roles"), and the muse count included held/
    # (the same class t1151u fixed for dots). Waiting work is approved, not on HOLD and not finished.
    def _waiting(f):
        return (f / "APPROVED").exists() and not (f / "HOLD").exists() and not (f / "RESULT.md").exists()

    instinct_pending = [f for f in instinct_pending if _waiting(f)]
    dots_pending = [f for f in dots_pending if _waiting(f)]
    muse_pending = [f for f in muse_pending if _waiting(f)]
    lanes = {
        "headless": {
            "live": headless_live + gemini_live,
            "eligible": len([f for f in headless_ready if lane_of(f) in {"headless", ""}]),
            "floor": HEADLESS_FLOOR,
        },
        "gemini": {"live": gemini_live, "eligible": len(gemini_ready), "floor": 1},
        "cloud": {"live": cloud_live, "eligible": len(cloud_ready), "floor": 1},
        "screen": {"live": screen_live, "eligible": len(screen_ready), "floor": 1},
        "instinct": {
            "live": 0 if (instinct_age is None or instinct_age >= IDLE_SECONDS) else 1,
            "eligible": len(instinct_pending),
            "floor": 1,
            "age_seconds": instinct_age,
        },
        "dots": {
            "live": 0 if (dots_age is None or dots_age >= IDLE_SECONDS) else 1,
            "eligible": len(dots_pending),
            "floor": 1,
            "age_seconds": dots_age,
        },
        "muse": {
            "live": 0 if (muse_age is None or muse_age >= IDLE_SECONDS) else 1,
            "eligible": len(muse_pending),
            "floor": 1,
            "age_seconds": muse_age,
        },
    }
    return {
        "when": stamp_et(when),
        "when_dt": when,
        "paused": paused,
        "free_gib": round(disk, 2),
        "disk_ok": disk >= MIN_FREE_GIB,
        "chrome": chrome,
        "gemini_blocked": gem_blocked,
        "gemini_why": gem_why,
        "signin": signin,
        "ready_total": len(ready_all),
        "launchable": len(launchable),
        "lanes": lanes,
        "folders": {
            "headless_ready": headless_ready,
            "gemini_ready": gemini_ready,
            "cloud_ready": cloud_ready,
            "screen_ready": screen_ready,
            "instinct_pending": instinct_pending,
            "dots_pending": dots_pending,
        },
    }


def _lane_is_idle(name: str, info: dict, paused: bool) -> tuple[bool, str]:
    if paused:
        return False, "paused"
    live = int(info.get("live") or 0)
    eligible = int(info.get("eligible") or 0)
    floor = int(info.get("floor") or 1)
    if name in {"instinct", "dots", "muse"}:
        if eligible <= 0:
            return False, "no work waiting"
        if live <= 0:
            age = info.get("age_seconds")
            why = f"{name} unresponsive or silent"
            if age is not None:
                why += f" for {int(age)}s"
            why += f" with {eligible} waiting"
            return True, why
        return False, "responsive"
    if name == "gemini":
        if live <= 0 and eligible > 0:
            return True, f"gemini live=0 with {eligible} tickets still on the lane"
        return False, "no leftover gemini tickets" if eligible == 0 else "gemini live"
    if name == "screen":
        if live <= 0 and eligible > 0:
            return True, f"screen idle with {eligible} eligible tickets"
        return False, "screen busy" if live else "no screen work"
    if name == "cloud":
        if live <= 0 and eligible > 0:
            return True, f"cloud idle with {eligible} eligible tickets"
        return False, "cloud busy" if live else "no cloud work"
    if live < floor:
        if eligible > 0:
            return True, f"headless live={live} < floor {floor} with {eligible} eligible"
        return True, f"headless live={live} < floor {floor} and no eligible ready work"
    return False, "at or above floor"


def supply_decline_check(queue: Path, snap: dict, now: dt.datetime | None = None) -> dict:
    """Detect declining supply BEFORE workers hit idle so refill fires preemptively."""
    when = now_et(now or snap.get("when_dt"))
    if snap.get("paused"):
        return {"declining": False, "reasons": ["paused"]}
    reasons = []
    hl = (snap.get("lanes") or {}).get("headless") or {}
    h_cap = int(hl.get("cap") or 0)
    h_live = int(hl.get("live") or 0)
    h_elig = int(hl.get("eligible") or 0)
    if h_cap > h_live and h_elig < SUPPLY_DECLINE_FLOOR:
        reasons.append(f"headless eligible={h_elig} < floor {SUPPLY_DECLINE_FLOOR} (free={h_cap - h_live})")
    try:
        import claude_feed
        if claude_feed.feed_open(queue, when):
            c_min, _ = claude_feed.ready_minutes(queue)
            if c_min < claude_feed.FLOOR_MIN:
                reasons.append(f"claude ready_econ_min={c_min} < floor {claude_feed.FLOOR_MIN}")
    except Exception:
        pass
    return {"declining": bool(reasons), "reasons": reasons}


def idle_detect(queue: Path, snap: dict, state: dict | None = None,
                now: dt.datetime | None = None, idle_seconds: int = IDLE_SECONDS) -> dict:
    """Return which lanes have been idle longer than idle_seconds, plus empty-ready."""
    when = now_et(now or snap.get("when_dt"))
    now_ts = when.timestamp()
    state = state if state is not None else load_state(queue)
    lanes_state = state.setdefault("lanes", {})
    idle_now = []
    idle_long = []
    reasons = {}
    paused = bool(snap.get("paused"))
    for name, info in snap.get("lanes", {}).items():
        is_idle, why = _lane_is_idle(name, info, paused)
        row = lanes_state.setdefault(name, {})
        row["last_live"] = int(info.get("live") or 0)
        row["last_eligible"] = int(info.get("eligible") or 0)
        row["last_why"] = why
        if is_idle:
            idle_now.append(name)
            reasons[name] = why
            if not row.get("idle_since"):
                row["idle_since"] = now_ts
            held = now_ts - float(row["idle_since"])
            row["idle_for"] = held
            if held >= idle_seconds:
                idle_long.append(name)
        else:
            row["idle_since"] = 0
            row["idle_for"] = 0
    empty_ready = (int(snap.get("launchable") or 0) == 0 and not paused)
    if empty_ready:
        reasons["ready"] = "launchable ready pile is empty"
    # Refill is for an empty ready pile or a below-floor headless lane.
    # Screen, Gemini leftovers, or iMessage backlogs must not trigger a
    # headless refill (or a CAPACITY text) while headless is already at floor.
    headless_long = "headless" in idle_long
    need_refill = (bool(empty_ready or headless_long) and not paused)
    return {
        "idle_now": idle_now,
        "idle_long": idle_long,
        "empty_ready": empty_ready,
        "reasons": reasons,
        "need_refill": need_refill,
        "state": state,
    }


def _raise(queue: Path, kind: str, reason: str, log, dry_run: bool, alert_fn=None) -> dict:
    if log:
        log("watchdog", f"{kind.lower()}-alert", reason)
    if alert_fn is not None:
        return alert_fn(queue, kind, reason, dry_run=dry_run) or {"kind": kind, "wrote": True}
    if dry_run:
        return {"kind": kind, "wrote": True, "imsg": "dry-run"}
    import raise_alert
    return raise_alert.raise_alert(queue, kind, reason, send_imsg=True, dry_run=False)


CHANNEL_SEED_RE = re.compile(r"(?i)\b(dots|instinct|imessage|messages app|chatgpt app|signed-in browser)\b")
SEEDS_NEEDING_INSTINCT_REL = "dispatch/seeds-needing-instinct.tsv"


def split_channel_seeds(queue: Path, seeds: list, dry_run: bool, now=None) -> list:
    """Seeds whose work is delivery through Dots, Instinct or Messages cannot run on the headless
    lane (Nov 21 2026: seed 6 was staged headless 11 times and came back BLOCKED 11 times because
    headless excludes Messages and the ChatGPT app). Record them for the Instinct lane instead and
    return only the seeds that headless can actually do."""
    runnable = []
    for seed in seeds:
        if not CHANNEL_SEED_RE.search(str(seed.get("text") or "")):
            runnable.append(seed)
            continue
        if dry_run:
            continue
        import overnight_topup
        path = Path(queue) / SEEDS_NEEDING_INSTINCT_REL
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = (now or dt.datetime.now()).strftime("%Y-%m-%d %H:%M ET")
        line = f"{stamp}\t{seed.get('slug')}\tneeds-instinct-or-dots-lane\t{str(seed.get('text') or '')[:300]}\n"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line)
        overnight_topup.mark_seed_consumed(queue, seed, "NEEDS-INSTINCT", now or dt.datetime.now(), dry_run=False)
    return runnable


def auto_refill(queue: Path, snap: dict, log, dry_run: bool, hooks: dict | None = None) -> dict:
    """Refill from standing real sources only. hooks let tests inject sources."""
    queue = Path(queue)
    hooks = hooks or {}
    actions = []
    staged = []
    notes = []
    if snap.get("paused"):
        return {"action": "skipped-paused", "staged": [], "notes": ["paused"]}
    promote = hooks.get("promote")
    if promote is None:
        def promote(q, lg):
            try:
                import promote_next_queue
                return promote_next_queue.promote(q, log=lg) or {}
            except Exception as error:
                if lg:
                    lg("watchdog", "capacity-promote-error", f"{type(error).__name__}: {error}")
                return {}
    try:  # resolve holds that standing rules decide; stage real blockers as tickets (rate limited)
        import hold_resolver
        _hs = hold_resolver.load_state(queue)
        if not dry_run and (not _hs.get("last_epoch") or time.time() - float(_hs.get("last_epoch") or 0) > 600):
            _hr = hold_resolver.run(queue, log=log)
            _hs = hold_resolver.load_state(queue)
            _hs["last_epoch"] = time.time()
            hold_resolver.save_state(queue, _hs)
            if _hr.get("cancelled"):
                actions.append(f"holds-cancelled:{len(_hr['cancelled'])}")
    except Exception as error:
        if log:
            log("watchdog", "hold-resolver-error", f"{type(error).__name__}: {error}")
    promo = promote(queue, log) if (not dry_run or hooks.get("promote") is not None) else {}
    if dry_run and hooks.get("promote") is None:
        n = len(_iter_task_dirs(queue / "next-queue"))
        if n:
            actions.append(f"would-promote:{n}")
            notes.append(f"dry-run would promote {n} next-queue tickets")
    if promo.get("promoted"):
        actions.append(f"promote:{promo['promoted']}")
        staged.extend(promo.get("folders") or [])

    generate = hooks.get("generate")
    if generate is None:
        def generate(q, s, lg, dry):
            try:
                import headless_guard
                try:
                    result = headless_guard.run(q, log=lg, dry_run=dry, cap=s.get("cap"), force=True)
                except TypeError:
                    result = headless_guard.run(q, log=lg, dry_run=dry)
                return result or {}
            except Exception as error:
                if lg:
                    lg("watchdog", "capacity-generate-error", f"{type(error).__name__}: {error}")
                return {"error": str(error)}
    gen = generate(queue, snap, log, dry_run)
    generated = gen.get("generated") or gen.get("folders") or []
    if generated:
        names = [str(x) if not hasattr(x, "name") else x.name for x in generated[:12]]
        actions.append("generate:" + ",".join(names))
        staged.extend(generated)
    elif gen.get("action") and gen.get("action") != "none":
        actions.append(f"guard:{gen.get('action')}")
    elif gen.get("error"):
        notes.append(f"generate error: {gen['error']}")

    seeds_fn = hooks.get("seeds")
    if seeds_fn is None:
        def seeds_fn(q):
            try:
                import overnight_topup
                path = Path(q) / "next-queue" / "SEEDS.md"
                text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
                return overnight_topup.unconsumed_seeds(q, text=text) if text else []
            except Exception as error:
                if log:
                    log("watchdog", "capacity-seeds-error", f"{type(error).__name__}: {error}")
                return []
    seeds = seeds_fn(queue)
    if seeds and hooks.get("stage_seeds") is None:
        seeds = split_channel_seeds(queue, seeds, dry_run)
    if seeds:
        notes.append(f"unconsumed_seeds={len(seeds)}")
        stage_seeds = hooks.get("stage_seeds")
        if stage_seeds is not None:
            made = stage_seeds(queue, seeds, dry_run)
            staged.extend(made or [])
            if made:
                actions.append(f"seeds:{len(made)}")
        elif dry_run:
            actions.append(f"would-seed:{min(8, len(seeds))}")
        else:
            try:
                import overnight_topup
                specs = [overnight_topup._seed_spec(s) for s in seeds[:8]]
                made = overnight_topup.stage_specs(
                    queue, specs, want_minutes=sum(int(s.get('estimate') or 25) for s in specs) or 25,
                    log=log, dry_run=False,
                )
                # Nov 21 2026: without this the same seed was re-staged every minute (10 copies of
                # seed 6 in 15 minutes). Staging a seed consumes it, exactly as overnight_topup does.
                import datetime as _dt
                for item in made or []:
                    if item.get("seed"):
                        overnight_topup.mark_seed_consumed(queue, item["seed"], item["id"], _dt.datetime.now(), dry_run=False)
                staged.extend(made or [])
                if made:
                    actions.append(f"seeds:{len(made)}")
            except Exception as error:
                notes.append(f"seed stage error: {type(error).__name__}: {error}")
                if log:
                    log("watchdog", "capacity-seeds-stage-error", f"{type(error).__name__}: {error}")

    if hooks.get("claude_feed") is not None:
        cf_res = hooks["claude_feed"](queue, dry_run)
        if cf_res and cf_res.get("staged"):
            actions.append(f"claude_feed:{len(cf_res['staged'])}")
            staged.extend(cf_res["staged"])
    elif not dry_run and not hooks:
        try:
            import claude_feed
            if claude_feed.feed_open(queue, now_et()):
                c_min, _ = claude_feed.ready_minutes(queue)
                if c_min < claude_feed.FLOOR_MIN:
                    cf_res = claude_feed.check(queue, log=log)
                    if cf_res.get("staged"):
                        actions.append(f"claude_feed:{len(cf_res['staged'])}")
                        staged.extend([x.get("id") for x in cf_res["staged"] if x.get("id")])
        except Exception as error:
            if log:
                log("watchdog", "capacity-claude-feed-error", f"{type(error).__name__}: {error}")

    action = ";".join(actions) if actions else "none"
    if action == "none":
        notes.append("no standing source produced new work (not filling with dummy tickets)")
        if log:
            log("watchdog", "capacity-refill-empty", "sources produced nothing; no filler")
    else:
        if log:
            log("watchdog", "capacity-refilled", action)
    return {"action": action, "staged": staged, "notes": notes, "generated": gen, "promoted": promo}


def _is_sendish(folder: Path) -> bool:
    if (folder / "NO_RETRY").exists():
        return True
    lane = lane_of(folder)
    if lane in BROWSER_LANES or lane in {"instinct", "dots", "instinct-handoff"}:
        return True
    for name in ("TASK.md", "CATEGORY", "KIND"):
        path = folder / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")[:4000]
        if re.search(r"(?i)\b(send in rodney.s name|send this|post to (x|twitter|linkedin)|easy apply|purchase|legal signature)\b", text):
            return True
        if re.search(r"(?im)^CATEGORY:\s*(send|apply-signed-in|purchase|signature)\b", text):
            return True
    return False


def _result_status(folder: Path) -> str:
    path = folder / "RESULT.md"
    if not path.is_file():
        return firstline(folder / "STAGE") or ""
    text = path.read_text(encoding="utf-8", errors="replace")
    match = re.search(r"(?im)^STATUS:\s*(\S+)", text)
    return match.group(1).upper() if match else ""


FAILED_STATUSES = {"FAILED", "MISSING", "VERIFY_FAILED", "RUN_FAILED", "TIMEOUT", "ERROR"}
EXTERNAL_MARKERS = ("SENT", "MERGED", "SUBMITTED", "EXTERNAL_ACTION", "POSTED")
EXTERNAL_DONE_RE = re.compile(
    r"(?i)\b("
    r"sent the (email|message|imessage)|email sent|imessage sent|"
    r"pr\s*#?\d*\s+(was )?(squash-?)?merged|"
    r"squash-?merged|merged PR #|"
    r"submitted the application|application submitted|"
    r"posted to (x|twitter|linkedin)|purchase (completed|placed)|order placed"
    r")\b"
)


def _is_failure(folder: Path) -> bool:
    """True only for a real run or verify failure. SUCCESS/PASS/VERIFIED/DONE/BLOCKED are not."""
    status = _result_status(folder)
    if not status:
        return False
    return status in FAILED_STATUSES or status.startswith("VERIFY_FAILED") or status.startswith("RUN_FAILED")


def _took_external_action(folder: Path) -> bool:
    """True if this job already reached the outside world and must not be retried.

    Covers sends, signed-in applies, purchases, signatures, browser/Instinct/Dots lanes,
    explicit marker files, and RESULT.md language that the action already happened.
    """
    if _is_sendish(folder):
        return True
    for name in EXTERNAL_MARKERS:
        if (Path(folder) / name).exists():
            return True
    result = Path(folder) / "RESULT.md"
    if result.is_file():
        try:
            text = result.read_text(encoding="utf-8", errors="replace")[:8000]
        except OSError:
            text = ""
        if EXTERNAL_DONE_RE.search(text):
            return True
    return False


def _already_guardian_retried(folder: Path) -> bool:
    return (folder / "GUARDIAN_RETRY").exists() or (folder / "attempt-2").is_dir()


def diagnose_failure(folder: Path) -> str:
    parts = []
    status = _result_status(folder)
    if status:
        parts.append(f"status={status}")
    for rel in ("VERIFY.log", "verify.log", "codex.log", "attempt-1/verify.log"):
        path = folder / rel
        if not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        tail = [l for l in lines[-40:] if l.strip()]
        if tail:
            parts.append(f"{rel} tail: " + " | ".join(tail[-5:])[:500])
            break
    result = folder / "RESULT.md"
    if result.is_file():
        text = result.read_text(encoding="utf-8", errors="replace")
        err = re.search(r"(?im)^(CAUSE|REASON|ERROR):\s*(.+)$", text)
        if err:
            parts.append(f"{err.group(1)}: {err.group(2).strip()[:300]}")
    return " ; ".join(parts) or "no RESULT.md or verify log to diagnose"


def _park(queue: Path, folder: Path, reason: str, log, dry_run: bool) -> Path | None:
    parked = Path(queue) / "parked"
    dest = parked / folder.name
    if dry_run:
        if log:
            log(folder.name, "capacity-park-dry", reason)
        return dest
    parked.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        if log:
            log(folder.name, "capacity-park-skipped", f"{dest} already exists")
        return None
    (folder / "PARKED.md").write_text(
        f"{stamp_et()}\n{reason}\nDiagnosed by capacity_guardian. Not retried again automatically.\n",
        encoding="utf-8",
    )
    shutil.move(str(folder), str(dest))
    if log:
        tid = ID_FROM_DIR.match(folder.name)
        log(tid.group(1) if tid else folder.name, "capacity-parked", reason)
    return dest


def retry_failures(queue: Path, log, dry_run: bool, now: dt.datetime | None = None,
                   hooks: dict | None = None, home: Path | None = None) -> dict:
    """Retry a failed job once immediately (with diagnosis), else park it."""
    queue = Path(queue)
    home = Path(home) if home else Path.home()
    hooks = hooks or {}
    retried = []
    parked = []
    skipped = []
    failed_status = {"FAILED", "MISSING", "VERIFY_FAILED", "RUN_FAILED", "TIMEOUT", "ERROR"}
    max_age = float(hooks.get("max_age_sec", 6 * 3600))
    now_ts = now_et(now).timestamp()

    def recent_enough(folder: Path) -> bool:
        for name in ("RESULT.md", "STAGE", "VERIFY.log", "verify.log", "GUARDIAN_RETRY"):
            path = folder / name
            try:
                if path.is_file() and now_ts - path.stat().st_mtime <= max_age:
                    return True
            except OSError:
                continue
        return False

    candidates = []
    if hooks.get("folders") is not None:
        candidates = list(hooks["folders"])
    else:
        for folder in _iter_recent_home_task_dirs(home, now_ts, max_age):
            if _is_failure(folder) and recent_enough(folder):
                candidates.append(folder)
        for root in (queue / "failed", queue / "completed"):
            for folder in _iter_task_dirs(root):
                # completed/ holds successes too. Only real failures are candidates
                # (COS audit follow-up Nov 20 10:45 PM ET: a SUCCESS folder was retried and parked).
                if _is_failure(folder) and recent_enough(folder):
                    candidates.append(folder)

    retry_fn = hooks.get("retry")
    park_fn = hooks.get("park") or (lambda q, f, r: _park(q, f, r, log, dry_run))

    for folder in candidates:
        folder = Path(folder)
        if not folder.is_dir():
            continue
        if not _is_failure(folder):
            skipped.append((folder.name, "not a failure"))
            continue
        if _took_external_action(folder):
            skipped.append((folder.name, "external action; will not auto-retry"))
            continue
        diagnosis = diagnose_failure(folder)
        lane = lane_of(folder)
        quota_missing = (
            lane == "gemini" or "gemini" in folder.name.lower()
        ) and (
            "Runner exited without RESULT.md" in diagnosis
            or "run ended MISSING" in diagnosis
            or "status=MISSING" in diagnosis
            or "status=RUN_FAILED" in diagnosis
        )
        # Quota-exhausted Gemini runs exit MISSING. Do not flood headless
        # with dozens of retries in one tick; leave them for paced retry
        # after quota resets (still at most MAX_RETRIES_PER_TICK).
        try:
            import gemini_quota as _gq
            blocked, _, _ = _gq.is_blocked(queue)
        except Exception:
            blocked = (queue / "GEMINI_QUOTA.txt").exists()
            if blocked:
                raw = (queue / "GEMINI_QUOTA.txt").read_text(encoding="utf-8", errors="replace")
                import re as _re, datetime as _dt
                m = _re.search(r"RESET_ET=(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", raw)
                if m:
                    try:
                        blocked = _dt.datetime.now() < _dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
                    except ValueError:
                        blocked = True
        if quota_missing and blocked:
            skipped.append((folder.name, "gemini quota missing; wait for reset"))
            continue
        if len(retried) >= MAX_RETRIES_PER_TICK and not _already_guardian_retried(folder) and int(firstline(folder / "ATTEMPT") or "1") < 2:
            skipped.append((folder.name, "retry cap this tick"))
            continue
        if len(parked) >= MAX_PARKS_PER_TICK and (_already_guardian_retried(folder) or int(firstline(folder / "ATTEMPT") or "1") >= 2):
            skipped.append((folder.name, "park cap this tick"))
            continue
        if _already_guardian_retried(folder) or int(firstline(folder / "ATTEMPT") or "1") >= 2:
            dest = park_fn(queue, folder, f"already retried once; {diagnosis}")
            if dest:
                parked.append(folder.name)
            continue
        if dry_run and retry_fn is None:
            retried.append(folder.name)
            if log:
                log(folder.name, "capacity-retry-dry", diagnosis)
            continue
        if retry_fn is not None:
            ok = retry_fn(queue, folder, diagnosis, dry_run)
            if ok:
                if not dry_run:
                    try:
                        (folder / "GUARDIAN_RETRY").write_text(f"{stamp_et()}\n{diagnosis}\n", encoding="utf-8")
                    except OSError:
                        pass
                retried.append(folder.name)
            else:
                dest = park_fn(queue, folder, f"retry refused; {diagnosis}")
                if dest:
                    parked.append(folder.name)
            continue
        try:
            import attempts as task_attempts
            status = _result_status(folder)
            entry = {
                "attempt": int(firstline(folder / "ATTEMPT") or "1"),
                "key": folder.name,
                "stage": "VERIFY_FAILED" if "VERIFY" in status else "RUN_FAILED",
                "run_result": "RUN_FAILED",
                "verify_result": "FAIL",
                "cause": diagnosis,
            }
            (folder / "GUARDIAN_RETRY").write_text(f"{stamp_et()}\n{diagnosis}\n", encoding="utf-8")
            dest = task_attempts.requeue(queue, folder, entry)
            if dest:
                retried.append(Path(dest).name)
                if log:
                    log(folder.name, "capacity-retried", diagnosis)
            else:
                parked_at = park_fn(queue, folder, f"requeue returned none; {diagnosis}")
                if parked_at:
                    parked.append(folder.name)
        except Exception as error:
            if log:
                log(folder.name, "capacity-retry-error", f"{type(error).__name__}: {error}")
            parked_at = park_fn(queue, folder, f"retry error {type(error).__name__}: {error}; {diagnosis}")
            if parked_at:
                parked.append(folder.name)
    if retried and log:
        log("watchdog", "capacity-retries", f"{len(retried)} retried, {len(parked)} parked")
    if parked and not dry_run:
        _raise(queue, ALERT_KIND, f"Parked {len(parked)} failed jobs after retry: {', '.join(parked[:8])}", log, dry_run, hooks.get("alert_fn"))
    return {"retried": retried, "parked": parked, "skipped": skipped}


def health_checks(queue: Path, snap: dict, log, dry_run: bool, hooks: dict | None = None) -> dict:
    """Inspect lane health and reroute work toward healthy lanes."""
    queue = Path(queue)
    hooks = hooks or {}
    reroutes = []
    notes = []
    gem_blocked = bool(snap.get("gemini_blocked"))
    disk_ok = bool(snap.get("disk_ok"))
    chrome_heavy = bool((snap.get("chrome") or {}).get("heavy"))
    signin = snap.get("signin") or {}
    if gem_blocked:
        notes.append(snap.get("gemini_why") or "gemini quota blocked")
        for folder in snap.get("folders", {}).get("gemini_ready") or []:
            if (folder / "REROUTED.md").exists() or lane_of(folder) == "headless":
                continue
            if len(reroutes) >= MAX_REROUTES_PER_TICK:
                notes.append(f"gemini reroute cap {MAX_REROUTES_PER_TICK} this tick; remaining stay queued")
                break
            reroutes.append({"id": folder.name, "from": "gemini", "to": "headless", "reason": "gemini quota"})
            if dry_run:
                continue
            try:
                if not (folder / "REROUTED.md").exists():
                    (folder / "REROUTED.md").write_text(
                        f"{stamp_et()}\n{snap.get('gemini_why')}\nRerouted to headless by capacity_guardian.\n",
                        encoding="utf-8",
                    )
                (folder / "LANE").write_text("headless\n", encoding="utf-8")
                model = folder / "MODEL"
                if not model.exists() or not model.read_text(encoding="utf-8", errors="replace").strip():
                    model.write_text("gpt-6.1-terra\n", encoding="utf-8")
            except OSError as error:
                notes.append(f"reroute write error {folder.name}: {error}")
    if not disk_ok:
        notes.append(f"disk {snap.get('free_gib')} GiB is under {MIN_FREE_GIB} GiB; not launching")
    if chrome_heavy:
        notes.append("Chrome is heavy; browser-parallel and new screen jobs must wait")
    if signin.get("linkedin") == "signed-out":
        notes.append("LinkedIn signed out; signed-in LinkedIn work stays held")
    if signin.get("google") == "signed-out":
        notes.append("Google signed out; signed-in Google work stays held")

    for lane in ("instinct", "dots"):
        info = (snap.get("lanes") or {}).get(lane) or {}
        if int(info.get("eligible") or 0) <= 0:
            continue
        age = info.get("age_seconds")
        if age is not None and age < IDLE_SECONDS:
            continue
        pending = snap.get("folders", {}).get(f"{lane}_pending") or []
        for folder in pending:
            # COS-42: a handoff ticket IS the work of sending to this agent. live=0 with no open batch means
            # the agent is idle, not unresponsive; rerouting the handoff to headless (Codex) stranded it.
            if re.search(r"handoff-(instinct|dots|muse)", folder.name):
                notes.append(f"{folder.name} stays a {lane} handoff (deterministic runner)")
                continue
            if _is_sendish(folder) or lane_of(folder) in BROWSER_LANES:
                notes.append(f"{folder.name} stays on {lane} (browser or signed-in work)")
                continue
            if len(reroutes) >= MAX_REROUTES_PER_TICK:
                notes.append(f"{lane} reroute cap {MAX_REROUTES_PER_TICK} this tick")
                break
            reroutes.append({"id": folder.name, "from": lane, "to": "headless", "reason": f"{lane} unresponsive"})
            if dry_run:
                continue
            try:
                (folder / "REROUTED.md").write_text(
                    f"{stamp_et()}\n{lane} unresponsive; rerouted to headless.\n",
                    encoding="utf-8",
                )
                (folder / "LANE").write_text("headless\n", encoding="utf-8")
                dest = queue / "ready" / folder.name
                if folder.parent.name != "ready" and not dest.exists():
                    shutil.move(str(folder), str(dest))
            except OSError as error:
                notes.append(f"reroute error {folder.name}: {error}")

    if reroutes and log:
        log("watchdog", "capacity-rerouted", f"{len(reroutes)} tickets: " + ", ".join(r["id"] for r in reroutes[:8]))
    return {
        "gemini_blocked": gem_blocked,
        "disk_ok": disk_ok,
        "chrome_heavy": chrome_heavy,
        "signin": signin,
        "instinct_responsive": ((snap.get("lanes") or {}).get("instinct") or {}).get("live", 0) > 0,
        "dots_responsive": ((snap.get("lanes") or {}).get("dots") or {}).get("live", 0) > 0,
        "reroutes": reroutes,
        "notes": notes,
    }


def _sample_strained(row: dict, cores: float) -> bool:
    """True when a single sample shows real resource pressure.

    Load alone is not enough: Spotlight mds and similar background spikes
    routinely pushed 1-minute load above 18 on 12 cores while mem_free stayed
    around 70-80% and live jobs were below the cap. Those are false strain
    signals. Memory pressure or a high load together with high live occupancy
    still counts.
    """
    mem = float(row.get("mem") or 0)
    load = float(row.get("load") or 0)
    live = float(row.get("live") or 0)
    if mem < MEM_STRAIN_PCT:
        return True
    load_high = load > LOAD_STRAIN_RATIO * cores
    if not load_high:
        return False
    # High load is strain only if memory is also tight or most of the cap is busy.
    cap = float(row.get("cap") or NORMAL_CAP) or NORMAL_CAP
    mem_tight = mem < MEM_HEALTHY_PCT
    busy = live >= max(STRAINED_CAP, 0.75 * cap)
    return bool(mem_tight or busy)


def _current_applied_cap(queue: Path, rows: list[dict]) -> int:
    dest = Path(queue) / "dispatch" / "measured-cap.txt"
    if dest.is_file():
        try:
            text = dest.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"HEADLESS_CAP=(\d+)", text)
            if m:
                return int(m.group(1))
        except OSError:
            pass
    if rows:
        try:
            return int(float(rows[-1].get("cap") or NORMAL_CAP))
        except (TypeError, ValueError):
            pass
    return NORMAL_CAP


def measured_concurrency(queue: Path, snap: dict | None = None, rows: list[dict] | None = None) -> dict:
    """Recommend caps from recent measurements. Never guess an unsafe raise.

    Hysteresis: drop to 8 only after STRAIN_SAMPLES consecutive strained
    samples; restore to 16 after RESTORE_NORMAL_SAMPLES consecutive clear
    samples; restore to 20 only when the existing healthy window holds.
    A single spike never flips the cap.
    """
    rows = rows if rows is not None else _load_metrics_from_csv(queue)
    recent = rows[-20:] if rows else []
    overnight_path = Path(queue) / "dispatch" / "overnight-concurrency"
    current_overnight = OVERNIGHT_CONCURRENCY_DEFAULT
    if overnight_path.is_file():
        try:
            current_overnight = float(re.search(r"\d+(?:\.\d+)?", overnight_path.read_text()).group())
        except (OSError, AttributeError, ValueError):
            pass
    if not recent:
        return {
            "headless_cap": STRAINED_CAP,
            "overnight": current_overnight,
            "raised": False,
            "reason": "no load.csv measurements; keep strained cap and overnight 8",
        }
    avg_load = sum(r["load"] for r in recent) / len(recent)
    avg_mem = sum(r["mem"] for r in recent) / len(recent)
    avg_live = sum(r["live"] for r in recent) / len(recent)
    cores = recent[-1]["cores"] or 12
    swap_delta = recent[-1]["swap"] - recent[0]["swap"]
    last = recent[-1]
    current = _current_applied_cap(queue, rows)
    flags = [_sample_strained(r, cores) for r in recent]
    need = min(STRAIN_SAMPLES, len(flags))
    sustained_strain = need > 0 and all(flags[-need:])
    clear_n = min(RESTORE_NORMAL_SAMPLES, len(flags))
    sustained_clear = clear_n > 0 and not any(flags[-clear_n:])
    healthy = (
        last["mem"] > MEM_HEALTHY_PCT
        and last["load"] < LOAD_HEALTHY_RATIO * cores
        and swap_delta < 128
        and all(r["load"] < LOAD_HEALTHY_RATIO * cores for r in recent[-6:])
        and sustained_clear
    )
    extras = {
        "avg_load": round(avg_load, 2),
        "avg_live": round(avg_live, 2),
        "avg_mem": round(avg_mem, 1),
        "current_cap": current,
        "sustained_strain": sustained_strain,
        "sustained_clear": sustained_clear,
    }
    # Drop only on sustained strain. If already at 8, stay until clearance.
    if sustained_strain or (current <= STRAINED_CAP and not sustained_clear):
        cap = STRAINED_CAP
        why = (
            f"measured strain: load={last['load']:.2f} cores={cores:.0f} "
            f"mem={last['mem']:.1f}% swap_delta={swap_delta:.0f}MB live={last['live']:.0f}; "
            f"keep cap {STRAINED_CAP}, overnight {OVERNIGHT_CONCURRENCY_DEFAULT}"
            if sustained_strain or current <= STRAINED_CAP
            else ""
        )
        if current > STRAINED_CAP and not sustained_strain:
            cap = current if current in (NORMAL_CAP, BURST_CAP_MAX, STRAINED_CAP) else NORMAL_CAP
            why = (
                f"transient load={last['load']:.2f} mem={last['mem']:.1f}% live={last['live']:.0f} "
                f"did not meet {STRAIN_SAMPLES} strained samples; hold cap {cap}"
            )
        return {
            "headless_cap": cap,
            "overnight": min(current_overnight, OVERNIGHT_CONCURRENCY_DEFAULT),
            "raised": False,
            "reason": why,
            **extras,
        }
    if healthy and len(recent) >= min(RESTORE_BURST_SAMPLES, 6):
        return {
            "headless_cap": BURST_CAP_MAX,
            "overnight": OVERNIGHT_CONCURRENCY_DEFAULT,
            "raised": current < BURST_CAP_MAX,
            "reason": (
                f"measured healthy: load={last['load']:.2f} mem={last['mem']:.1f}% "
                f"swap_delta={swap_delta:.0f}MB; burst cap may be {BURST_CAP_MAX}, "
                f"overnight planning stays {OVERNIGHT_CONCURRENCY_DEFAULT} "
                f"(raising overnight concurrency needs a full healthy night of evidence)"
            ),
            **extras,
        }
    # Restore 16 after sustained clearance, or hold 16 if already there / unknown.
    cap = NORMAL_CAP
    if current == BURST_CAP_MAX and not sustained_strain:
        cap = BURST_CAP_MAX
    return {
        "headless_cap": cap,
        "overnight": OVERNIGHT_CONCURRENCY_DEFAULT,
        "raised": cap > current,
        "reason": (
            f"measured normal: load={last['load']:.2f} mem={last['mem']:.1f}% "
            f"swap_delta={swap_delta:.0f}MB; burst {cap}, overnight {OVERNIGHT_CONCURRENCY_DEFAULT}"
        ),
        **extras,
    }


def apply_measured_concurrency(queue: Path, rec: dict, dry_run: bool, log=None) -> dict:
    """Write the recommendation. Never silently bump overnight-concurrency."""
    queue = Path(queue)
    dest = queue / "dispatch" / "measured-cap.txt"
    body = (
        f"UPDATED={stamp_et()}\n"
        f"HEADLESS_CAP={rec.get('headless_cap')}\n"
        f"OVERNIGHT={rec.get('overnight')}\n"
        f"RAISED={int(bool(rec.get('raised')))}\n"
        f"REASON={rec.get('reason')}\n"
    )
    if not dry_run:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(body, encoding="utf-8")
    if log:
        log("watchdog", "capacity-measured-cap", rec.get("reason") or "")
    return rec


def in_5am_window(when: dt.datetime) -> bool:
    t = now_et(when).time()
    return FIVE_AM <= t <= FIVE_AM_END


def five_am_marker(queue: Path, when: dt.datetime) -> Path:
    day = now_et(when).strftime("%Y-%m-%d")
    return Path(queue) / "dispatch" / f"overnight-topup-5am-{day}.marker"


def measured_watermark(queue: Path, log, dry_run: bool, now: dt.datetime | None = None,
                       hooks: dict | None = None, cap: float | None = None) -> dict:
    """Restock when measured staged coverage falls below MEASURED_FLOOR_H.

    Never runs while PAUSED, MEETING_PAUSE or CUTOFF is set and never clears them.
    Cooldown keeps a thin supply from re-running the sources every minute.
    Shortfall alerts stay quiet here (the 9:30 PM and 4:00 AM runs own the alert).
    """
    queue = Path(queue)
    hooks = hooks or {}
    when = now_et(now)
    out = {"action": "skip", "reason": "", "coverage_hours": None, "staged": []}
    if any((queue / f).exists() for f in ("PAUSED", "MEETING_PAUSE", "CUTOFF")):
        out["reason"] = "paused"
        return out
    import overnight_topup as ot
    cap_v = ot.lane_capacity(queue, cap)
    have_min, have_n = ot.staged_minutes(queue, when, home=hooks.get("home"))
    cov = ot.coverage_hours(have_min, cap_v)
    out["coverage_hours"] = round(cov, 3)
    out["have_min"] = have_min
    if cov >= MEASURED_FLOOR_H:
        out["action"] = "ok"
        out["reason"] = f"measured coverage {cov:.2f}h >= floor {MEASURED_FLOOR_H:g}h"
        return out
    state = load_state(queue)
    last = float(state.get("last_watermark_epoch") or 0)
    cooldown = hooks.get("watermark_cooldown", WATERMARK_COOLDOWN_SEC)
    if last and when.timestamp() - last < cooldown and not dry_run:
        out["reason"] = f"cooldown ({int((when.timestamp() - last) // 60)} min since last restock)"
        return out
    quiet = hooks.get("watermark_alert_fn") or (lambda q, kind, reason, dry_run=False: {"kind": kind, "wrote": False})
    run = hooks.get("watermark_topup")
    if run is None:
        def run(q, lg, dry, when_dt):
            return ot.maybe_run(
                q, log=lg, dry_run=dry, force=True, now=when_dt, cap=cap,
                write_marker_flag=False, ignore_marker=True,
                target_override=MEASURED_FLOOR_H * 2, alert_fn=quiet,
            )
    budget = float(hooks.get("watermark_budget", WATERMARK_BUDGET_SEC))
    started = time.monotonic()
    try:
        ran = run(queue, log, dry_run, when)
    except Exception as error:  # noqa: BLE001
        out["action"] = "error"
        out["reason"] = f"{type(error).__name__}: {error}"
        if log:
            log("watchdog", "capacity-watermark-error", out["reason"])
        # Still stamp the epoch so a failed/slow restock does not retry every tick.
        out["epoch"] = when.timestamp()
        return out
    elapsed = time.monotonic() - started
    out["action"] = "restock"
    out["staged"] = list(ran.get("staged") or [])
    out["after_hours"] = ran.get("coverage_hours")
    out["topup_sec"] = round(elapsed, 3)
    out["reason"] = (
        f"measured coverage {cov:.2f}h < floor {MEASURED_FLOOR_H:g}h; "
        f"topup={ran.get('action')} staged={len(out['staged'])} after={ran.get('coverage_hours')}h"
    )
    # Stamp epoch before hunt so a long tick still starts the 20-minute cooldown.
    out["epoch"] = when.timestamp()
    remaining = budget - elapsed
    if remaining <= 0:
        out["hunted"] = []
        out["reason"] += f"; hunt skipped (budget {budget:g}s, topup {elapsed:.1f}s)"
    else:
        try:
            if hooks.get("hunt"):
                hunted = hooks["hunt"](queue, log, dry_run, when)
            else:
                import pipeline_ahead
                hunted = pipeline_ahead.hunt_short_streams(queue, log=log, dry_run=dry_run, now=when,
                                                            home=hooks.get("home"))
            out["hunted"] = list((hunted or {}).get("hunted") or [])
        except Exception as error:  # noqa: BLE001
            out["hunted"] = []
            if log:
                log("watchdog", "capacity-watermark-hunt-error", f"{type(error).__name__}: {error}")
        out["watermark_sec"] = round(time.monotonic() - started, 3)
    if log:
        log("watchdog", "capacity-watermark", out["reason"] + f" hunts={','.join(out.get('hunted') or []) or 'none'}")
    return out



def _default_supply_self_correct(queue, dry_run, log):
    """Compare overnight-forecast.json and force econ_supply when Mini supply is under the floor."""
    import econ_supply as es
    return es.compare_and_correct(queue, dry_run=dry_run, log=log)


def maybe_5am_topup(queue: Path, log, dry_run: bool, now: dt.datetime | None = None,
                    force: bool = False, hooks: dict | None = None,
                    cap: float | None = None) -> dict:
    """If coverage has drained, restock 8 hours of real work at 4:00 AM ET."""
    queue = Path(queue)
    when = now_et(now)
    hooks = hooks or {}
    result = {
        "action": "skip",
        "reason": "",
        "staged": [],
        "coverage_hours": 0.0,
        "target_hours": FIVE_AM_TARGET_H,
    }
    if not force and not in_5am_window(when):
        result["reason"] = f"outside 4:00-4:20 ET restock window (now {stamp_et(when)})"
        return result
    marker = five_am_marker(queue, when)
    if marker.is_file() and not force and not dry_run:
        result["reason"] = f"already ran 4:00 AM restock for {when.strftime('%Y-%m-%d')}"
        return result
    topup = hooks.get("topup")
    if topup is None:
        def topup(q, lg, dry, when_dt, target):
            import overnight_topup
            return overnight_topup.maybe_run(
                q, log=lg, dry_run=dry, force=True, now=when_dt,
                cap=cap, write_marker_flag=False, target_override=target,
            )
    try:
        ran = topup(queue, log, dry_run, when, FIVE_AM_TARGET_H)
    except TypeError:
        import overnight_topup
        ran = overnight_topup.maybe_run(
            queue, log=log, dry_run=dry_run, force=True, now=when, cap=cap, write_marker_flag=False,
        )
        ran = dict(ran)
        ran["notes"] = list(ran.get("notes") or []) + ["target_override missing; used force maybe_run"]
    except Exception as error:
        result["action"] = "error"
        result["reason"] = f"{type(error).__name__}: {error}"
        if log:
            log("watchdog", "capacity-5am-error", result["reason"])
        if not dry_run:
            _raise(queue, ALERT_KIND, f"4:00 AM restock failed: {result['reason']}", log, dry_run, hooks.get("alert_fn"))
        return result
    for k in ("action", "reason", "staged", "coverage_hours", "target_hours", "alerted", "have_minutes", "needed_minutes"):
        if k in ran:
            result[k] = ran.get(k)
    result["raw"] = {k: v for k, v in ran.items() if k != "raw"}
    if not dry_run:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({
            "when": stamp_et(when),
            "action": result.get("action"),
            "coverage_hours": result.get("coverage_hours"),
            "reason": result.get("reason"),
        }, indent=2) + "\n", encoding="utf-8")
    if log:
        log("watchdog", "capacity-5am", f"action={result.get('action')} coverage={result.get('coverage_hours')} {result.get('reason')}")
    cov = float(result.get("coverage_hours") or 0)
    if cov < FIVE_AM_TARGET_H and result.get("action") not in {"skip"}:
        reason = (
            f"4:00 AM restock coverage {cov:.2f}h is under the {FIVE_AM_TARGET_H:.0f}h target "
            f"(action={result.get('action')})"
        )
        _raise(queue, "OVERNIGHT", reason, log, dry_run, hooks.get("alert_fn"))
        result["alerted"] = True
    supply_fn = hooks.get("supply_self_correct", _default_supply_self_correct)
    if supply_fn:
        try:
            result["supply_self_correct"] = supply_fn(queue, dry_run, log)
        except Exception as error:  # noqa: BLE001
            result["supply_self_correct_error"] = f"{type(error).__name__}: {error}"[:200]
            if log:
                log("watchdog", "capacity-5am-supply-error", result["supply_self_correct_error"])
    return result


def _parse_events(queue: Path, start: dt.datetime, end: dt.datetime) -> list[tuple]:
    path = Path(queue) / "events.log"
    rows = []
    if not path.is_file():
        return rows
    start_n = start.replace(tzinfo=None)
    end_n = end.replace(tzinfo=None)
    # events.log is append-only and chronological. Read from the end in
    # chunks and stop once timestamps fall before the window so a 70+ MB
    # log is not scanned from the first line on every morning-proof tick.
    try:
        chunks: list[bytes] = []
        with path.open("rb") as fh:
            fh.seek(0, 2)
            pos = fh.tell()
            block = 1_000_000
            reached_before = False
            while pos > 0 and not reached_before:
                start_pos = max(0, pos - block)
                fh.seek(start_pos)
                data = fh.read(pos - start_pos)
                chunks.append(data)
                if start_pos == 0:
                    break
                # Check the first complete line of this chunk.
                nl = data.find(b"\n")
                sample = data[nl + 1:] if nl >= 0 else data
                line0 = sample.split(b"\n", 1)[0].decode("utf-8", "replace")
                match = re.match(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", line0)
                if match:
                    try:
                        ts0 = dt.datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S")
                        if ts0 < start_n:
                            reached_before = True
                    except ValueError:
                        pass
                pos = start_pos
        raw = b"".join(reversed(chunks)).decode("utf-8", "replace")
    except OSError:
        return rows
    for line in raw.splitlines():
        match = re.match(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", line)
        if not match:
            continue
        try:
            ts = dt.datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if ts < start_n or ts > end_n:
            continue
        parts = line.rstrip("\n").split("\t")
        kind = parts[2] if len(parts) > 2 else ""
        ticket = parts[1] if len(parts) > 1 else ""
        rest = parts[3] if len(parts) > 3 else ""
        rows.append((ts, ticket, kind, rest))
    return rows


def overnight_watch_logs(queue: Path, window_start: dt.datetime | None = None,
                         window_end: dt.datetime | None = None) -> list[dict]:
    """Read night logs written by the overnight autonomy watch.

    The 11:45 PM watch writes state/overnight_monDD-DD.log when no prior night
    log exists (example: state/overnight_nov20-21.log). Also accept
    state/overnight-*.log and state/overnight.log so a later rename still
    reaches the 5 AM proof. Only logs that match the proof window are included.
    """
    queue = Path(queue)
    months = {
        1: "jan", 2: "feb", 3: "mar", 4: "apr", 5: "may", 6: "jun",
        7: "jul", 8: "aug", 9: "sep", 10: "oct", 11: "nov", 12: "dec",
    }
    tokens: set[str] = set()
    if window_start is not None:
        start = window_start.replace(tzinfo=None)
        end = (window_end or window_start).replace(tzinfo=None)
        cur = start.date()
        last = end.date()
        while cur <= last:
            tokens.add(f"{months[cur.month]}{cur.day:02d}")
            tokens.add(cur.strftime("%Y-%m-%d"))
            tokens.add(cur.strftime("%Y%m%d"))
            cur = cur + dt.timedelta(days=1)
    found: list[dict] = []
    seen: set[str] = set()
    # Canonical night logs live under state/. Do not scan the queue root:
    # overnight-topup.stdout.log and similar tool logs are not watch notes.
    patterns = ("overnight_*.log", "overnight.log")
    for root in (queue / "state",):
        if not root.is_dir():
            continue
        paths: list[Path] = []
        for pat in patterns:
            paths.extend(root.glob(pat))
        for path in sorted(set(paths), key=lambda p: p.name):
            if not path.is_file():
                continue
            key = str(path)
            try:
                key = str(path.resolve())
            except OSError:
                pass
            if key in seen:
                continue
            seen.add(key)
            try:
                text = path.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            if not text:
                continue
            name = path.name.lower()
            head = text[:800].lower()
            in_window = True
            if tokens:
                name_hit = any(tok in name for tok in tokens)
                text_hit = any(tok in head for tok in tokens)
                # Dated filenames (overnight_nov19-20.log) must match this
                # night's tokens. Do not use mtime: a leftover log copied later
                # would otherwise leak into tonight's proof (nov19-20 contains
                # no "nov20" token, but its write time can fall in the window).
                dated = re.search(
                    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\d{2}"
                    r"|\d{4}-\d{2}-\d{2}|\d{8}",
                    name,
                )
                if dated:
                    in_window = name_hit or text_hit
                else:
                    in_window = name_hit or text_hit
                    if not in_window:
                        try:
                            mtime = dt.datetime.fromtimestamp(path.stat().st_mtime)
                            start = window_start.replace(tzinfo=None)
                            end = (window_end or window_start).replace(tzinfo=None)
                            if start - dt.timedelta(hours=2) <= mtime <= end + dt.timedelta(hours=2):
                                in_window = True
                        except OSError:
                            pass
            if not in_window:
                continue
            found.append({"name": path.name, "text": text[:8000]})
    return found


def build_morning_proof(queue: Path, now: dt.datetime | None = None,
                        window_start: dt.datetime | None = None,
                        window_end: dt.datetime | None = None,
                        docs_fn=None) -> dict:
    when = now_et(now)
    local = when.replace(tzinfo=None)
    if window_end is None:
        window_end = local
    if window_start is None:
        window_start = dt.datetime.combine(local.date() - dt.timedelta(days=1), dt.time(22, 0))
    events = _parse_events(queue, window_start, window_end)
    launched = sum(1 for e in events if e[2] == "dispatch-launched")
    verified = sum(
        1 for e in events
        if e[2] == "dispatch-verified" and "verdict=PASS" in e[3] and "status=SUCCESS" in e[3]
    )
    failed = [e for e in events if e[2] == "attempt-recorded" and any(s in e[3] for s in ("RUN_FAILED", "VERIFY_FAILED", "MISSING"))]
    parked_ev = [e for e in events if "parked" in e[2] or e[2] == "capacity-parked"]
    idle_alerts = [e for e in events if e[2] in {"IDLE-ALERT", "capacity-alert"}]
    samples = []
    for ts, ticket, kind, rest in events:
        if kind != "dispatch-capacity":
            continue
        m_live = re.search(r"\blive=(\d+)", rest)
        m_cap = re.search(r"\bcap=(\d+)", rest)
        if m_live and m_cap:
            samples.append((ts, int(m_live.group(1)), int(m_cap.group(1))))
    busy_min = 0.0
    idle_min = 0.0
    below_floor_min = 0.0
    span_min = 0.0
    unsampled_min = 0.0
    # COS audit Nov 20 2026: a sample stands for at most SAMPLE_MAX_GAP_MIN minutes. When the
    # dispatcher was dead, deferred (low disk, cutoff) or paused, no dispatch-capacity line was
    # written and the old math stretched the previous sample over the whole gap, so a dead
    # dispatcher could read as a busy night. Unsampled time now counts as idle.
    # The window edges count too: no sample at all from window start is idle time.
    edges = []
    if samples:
        edges.append((window_start.replace(tzinfo=None), samples[0][0]))
        edges.append((samples[-1][0], min(window_end.replace(tzinfo=None), local)))
    for lo, hi in edges:
        gap = max(0.0, (hi - lo).total_seconds() / 60.0)
        if gap > SAMPLE_MAX_GAP_MIN:
            extra = gap - SAMPLE_MAX_GAP_MIN
            unsampled_min += extra
            span_min += extra
            idle_min += extra
            below_floor_min += extra
    if len(samples) >= 2:
        for a, b in zip(samples, samples[1:]):
            dt_min = (b[0] - a[0]).total_seconds() / 60.0
            counted = min(dt_min, SAMPLE_MAX_GAP_MIN)
            gap_min = dt_min - counted
            span_min += dt_min
            live, cap = a[1], a[2] or 1
            if live <= 2:
                idle_min += counted
            if live < HEADLESS_FLOOR:
                below_floor_min += counted
            busy_min += counted * min(1.0, live / max(HEADLESS_FLOOR, 1))
            if gap_min > 0:
                unsampled_min += gap_min
                idle_min += gap_min
                below_floor_min += gap_min
    elif not samples:
        whole = max(0.0, (min(window_end.replace(tzinfo=None), local) - window_start.replace(tzinfo=None)).total_seconds() / 60.0)
        unsampled_min = span_min = idle_min = below_floor_min = whole
    hung_killed = [e for e in events if e[2] == "hung-killed"]
    busy_pct = (100.0 * (span_min - idle_min) / span_min) if span_min else 0.0
    floor_pct = (100.0 * (span_min - below_floor_min) / span_min) if span_min else 0.0
    lanes = {
        "headless": {
            "busy_pct": round(floor_pct, 1),
            "done": verified,
            "failed": len(failed),
            "idle_min": round(below_floor_min, 1),
            "why": "",
        },
        "cloud": {
            "busy_pct": None,
            "done": sum(1 for e in events if e[2] == "cloud-submitted"),
            "failed": 0,
            "idle_min": None,
            "why": "",
        },
        "gemini": {
            "busy_pct": None,
            "done": sum(1 for e in events if "gemini" in e[2] and "launched" in e[2]),
            "failed": sum(1 for e in events if "gemini-quota" in e[2]),
            "idle_min": None,
            "why": "",
        },
        "screen": {
            "busy_pct": None,
            "done": sum(1 for e in events if "screen" in e[2].lower() and "launch" in e[2].lower()),
            "failed": 0,
            "idle_min": None,
            "why": "",
        },
        "instinct": {
            "busy_pct": None,
            "done": 0,
            "failed": sum(1 for e in events if e[2] == "STALLED" and "Instinct" in e[3]),
            "idle_min": None,
            "why": "",
        },
        "dots": {
            "busy_pct": None,
            "done": 0,
            "failed": sum(1 for e in events if e[2] == "STALLED" and "Dots" in e[3]),
            "idle_min": None,
            "why": "",
        },
        "muse": {"busy_pct": None, "done": 0, "failed": 0, "idle_min": None, "why": ""},
    }
    if below_floor_min > 30:
        lanes["headless"]["why"] = f"{below_floor_min:.0f} minutes below the live floor of {HEADLESS_FLOOR}"
    failures = [
        {"when": ts.strftime("%Y-%m-%d %H:%M ET"), "ticket": ticket, "detail": rest[:240]}
        for ts, ticket, kind, rest in failed[:40]
    ]
    idle_rows = [
        {"when": ts.strftime("%Y-%m-%d %H:%M ET"), "kind": kind, "detail": rest[:240]}
        for ts, ticket, kind, rest in idle_alerts[:20]
    ]
    if docs_fn is not None:
        docs = docs_fn(queue, when)
    else:
        try:
            import docs_freshness
            docs = docs_freshness.check_all(queue, now=when)
        except Exception as exc:
            docs = {
                "generated": stamp_et(when),
                "checkpoint": "",
                "rows": [{"key": "docs_freshness", "status": "ERROR", "detail": f"{type(exc).__name__}: {exc}", "link": ""}],
                "stale": True,
                "ok": False,
                "pass_count": 0,
                "stale_count": 0,
                "error_count": 1,
            }
    return {
        "docs": docs,
        "generated": stamp_et(when),
        "window_start": window_start.strftime("%Y-%m-%d %H:%M ET"),
        "window_end": window_end.strftime("%Y-%m-%d %H:%M ET"),
        "launched": launched,
        "verified": verified,
        "failed_count": len(failed),
        "parked_count": len(parked_ev),
        "busy_pct_live_gt_2": round(busy_pct, 1),
        "busy_pct_at_floor": round(floor_pct, 1),
        "idle_min_live_le_2": round(idle_min, 1),
        "below_floor_min": round(below_floor_min, 1),
        "span_min": round(span_min, 1),
        "unsampled_min": round(unsampled_min, 1),
        "low_utilization": bool(span_min >= 60 and idle_min >= 0.5 * span_min),
        "hung_killed_count": len(hung_killed),
        "hung_killed": [
            {"when": ts.strftime("%Y-%m-%d %H:%M ET"), "service": ticket, "detail": rest[:200]}
            for ts, ticket, kind, rest in hung_killed[:20]
        ],
        "lanes": lanes,
        "failures": failures,
        "idle": idle_rows,
        "overnight_logs": overnight_watch_logs(queue, window_start, window_end),
        "delivery": _delivery_section(queue, window_start, window_end),
        "verification": _verification_section(queue, window_start, window_end),
    }


def _verification_section(queue: Path, window_start: dt.datetime, window_end: dt.datetime):
    """Seven-state verification counts plus the no-Grok recount (t1140u). None on any error."""
    try:
        import verify_gate
        return verify_gate.window_report(queue, window_start, window_end)
    except Exception:
        return None


def _delivery_section(queue: Path, window_start: dt.datetime, window_end: dt.datetime):
    """Five-state delivery counts for tasks finished in the window (t1101u). Offline:
    reads verifier-written DELIVERY.json only. Returns None on any error so the
    morning proof still publishes."""
    try:
        import delivery_outcomes
        out = delivery_outcomes.delivery_for_window(queue, window_start.timestamp(), window_end.timestamp())
        return out if out.get("reported") else None
    except Exception:
        return None


def format_morning_proof(report: dict) -> str:
    lines = [
        "Mac Mini morning proof report",
        f"Generated: {report.get('generated')}",
        f"Window: {report.get('window_start')} to {report.get('window_end')} (America/Detroit)",
        "",
        "Headless utilization",
        f"- Launched: {report.get('launched')}",
        f"- Dispatcher PASS (SUCCESS and gate PASS; see verification integrity below for what is proven): {report.get('verified')}",
        f"- Failed attempts: {report.get('failed_count')}",
        f"- Parked: {report.get('parked_count')}",
        f"- Busy (live > 2): {report.get('busy_pct_live_gt_2')}%",
        f"- At or above floor of 8: {report.get('busy_pct_at_floor')}%",
        f"- Minutes with live <= 2: {report.get('idle_min_live_le_2')}",
        f"- Minutes below floor: {report.get('below_floor_min')}",
        f"- Minutes with no dispatcher sample (counted idle): {report.get('unsampled_min')}",
        f"- Low utilization night (live <= 2 for half the window or more): {'YES' if report.get('low_utilization') else 'no'}",
        f"- Services hung-killed by the run limit: {report.get('hung_killed_count', 0)}",
        "",
        "Per lane",
    ]
    for name, info in (report.get("lanes") or {}).items():
        lines.append(
            f"- {name}: done={info.get('done')} failed={info.get('failed')} "
            f"busy_pct={info.get('busy_pct')} idle_min={info.get('idle_min')} {info.get('why') or ''}".rstrip()
        )
    lines += ["", "Failures"]
    if not report.get("failures"):
        lines.append("- none recorded in this window")
    for row in report.get("failures") or []:
        lines.append(f"- {row['when']} {row['ticket']}: {row['detail']}")
    if report.get("hung_killed"):
        lines += ["", "Hung-killed services"]
        for row in report.get("hung_killed") or []:
            lines.append(f"- {row['when']} {row['service']}: {row['detail']}")
    lines += ["", "Idle alerts"]
    if not report.get("idle"):
        lines.append("- none")
    for row in report.get("idle") or []:
        lines.append(f"- {row['when']} {row['kind']}: {row['detail']}")
    lines += ["", "Overnight watch log"]
    logs = report.get("overnight_logs") or []
    if not logs:
        lines.append("- none found under state/overnight*.log for this window")
    for row in logs:
        lines.append(f"- {row.get('name')}:")
        body = (row.get("text") or "").strip() or "(empty)"
        for ln in body.splitlines():
            lines.append(f"  {ln}")
    try:
        from delivery_outcomes import format_morning_section
        if report.get("delivery") is not None:
            lines += format_morning_section(report.get("delivery") or {})
    except Exception:
        if report.get("delivery") is not None:
            lines += ["", "Delivery outcomes", "- four-state section unavailable"]
    try:
        import verify_gate
        if report.get("verification"):
            lines += verify_gate.format_window_report(report["verification"])
    except Exception:
        pass
    lines += ["", "Docs"]
    docs = report.get("docs") or {}
    if not docs.get("rows"):
        lines.append("- none")
    else:
        lines.append(f"- checkpoint {docs.get('checkpoint')} stale={docs.get('stale')}")
        for row in docs.get("rows") or []:
            lines.append(
                f"- {row.get('status')} {row.get('key') or row.get('name')}: {row.get('detail')} {row.get('link') or ''}".rstrip()
            )
    lines.append("")
    return "\n".join(lines) + "\n"


def write_morning_proof(queue: Path, report: dict, dry_run: bool, publish_fn=None, log=None) -> dict:
    queue = Path(queue)
    day = (report.get("window_end") or stamp_et())[:10]
    reports = queue / REPORTS_REL
    md_path = reports / f"morning-proof-{day}.md"
    tsv_path = reports / f"morning-proof-{day}.tsv"
    text = format_morning_proof(report)
    tsv_lines = ["section\tkey\tvalue"]
    for key in (
        "generated", "window_start", "window_end", "launched", "verified", "failed_count",
        "parked_count", "busy_pct_live_gt_2", "busy_pct_at_floor", "idle_min_live_le_2", "below_floor_min",
    ):
        tsv_lines.append(f"summary\t{key}\t{report.get(key)}")
    for name, info in (report.get("lanes") or {}).items():
        for k, v in info.items():
            tsv_lines.append(f"lane-{name}\t{k}\t{v}")
    for row in report.get("failures") or []:
        tsv_lines.append(f"failure\t{row.get('ticket')}\t{row.get('when')} {row.get('detail')}")
    for row in (report.get("docs") or {}).get("rows") or []:
        tsv_lines.append(
            f"docs\t{row.get('key') or row.get('name')}\t{row.get('status')} {row.get('detail')}"
        )
    result = {"md": str(md_path), "tsv": str(tsv_path), "published": "", "text": text}
    if not dry_run:
        reports.mkdir(parents=True, exist_ok=True)
        md_path.write_text(text, encoding="utf-8")
        tsv_path.write_text("\n".join(tsv_lines) + "\n", encoding="utf-8")
    if not dry_run:
        try:
            import docs_freshness
            if report.get("docs"):
                updated = docs_freshness.write_proof_sheet(report["docs"])
                if updated:
                    result["docs_sheet"] = updated
        except Exception as exc:
            result["docs_sheet_error"] = str(exc)
    if publish_fn is not None:
        result["published"] = publish_fn(queue, report, md_path, tsv_path, dry_run) or ""
    if log:
        log("watchdog", "capacity-morning-proof", f"wrote {md_path.name} published={result['published'] or 'local-only'}")
    return result


def in_morning_window(when: dt.datetime) -> bool:
    t = now_et(when).time()
    return MORNING_PROOF <= t <= MORNING_PROOF_END


def morning_proof_marker(queue: Path, when: dt.datetime) -> Path:
    day = now_et(when).strftime("%Y-%m-%d")
    return Path(queue) / "dispatch" / f"morning-proof-{day}.marker"


def maybe_morning_proof(queue: Path, log, dry_run: bool, now: dt.datetime | None = None,
                        force: bool = False, publish_fn=None, alert_fn=None) -> dict:
    when = now_et(now)
    if not force and not in_morning_window(when):
        return {"action": "skip", "reason": f"outside 4:50-5:05 ET window (now {stamp_et(when)})"}
    marker = morning_proof_marker(queue, when)
    if marker.is_file() and not force and not dry_run:
        return {"action": "skip", "reason": f"already wrote morning proof for {when.strftime('%Y-%m-%d')}"}
    report = build_morning_proof(queue, now=when)
    written = write_morning_proof(queue, report, dry_run, publish_fn=publish_fn, log=log)
    idle = report.get("below_floor_min") or 0
    sheet_url = ""
    sheet_file = Path(queue) / "dispatch" / "morning-proof.sheet"
    try:
        for line in sheet_file.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("http"):
                sheet_url = line.strip()
                break
    except OSError:
        sheet_url = ""
    published = written.get("published") or sheet_url or written.get("md")
    written["published"] = written.get("published") or sheet_url
    reason = (
        f"Morning proof {report.get('window_start')} to {report.get('window_end')}: "
        f"verified {report.get('verified')}, failed {report.get('failed_count')}, "
        f"below-floor {idle:.0f} min, busy-at-floor {report.get('busy_pct_at_floor')}%. "
        f"Report: {published}"
    )
    if not dry_run:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({
            "when": stamp_et(when),
            "md": written.get("md"),
            "published": written.get("published"),
        }, indent=2) + "\n")
    _raise(queue, "MORNING-PROOF", reason, log, dry_run, alert_fn)
    return {"action": "wrote", "report": report, "written": written, "reason": reason}



UTIL_INTERVAL_SEC = 5 * 60
UTIL_FIELDS = (
    "when", "load", "mem_free_pct", "swap_mb", "disk_gib", "cap",
    "live_headless", "live_gemini", "live_cloud", "live_screen",
    "ready", "coverage_h", "jobs_inflight_min", "jobs_staged_min",
    "revenue_inflight_min", "revenue_staged_min",
    "distribution_inflight_min", "distribution_staged_min",
    "product_inflight_min", "product_staged_min",
    "opportunity_inflight_min", "opportunity_staged_min",
)


def utilization_path(queue: Path) -> Path:
    return Path(queue) / "dispatch" / "utilization.csv"


def maybe_util_log(queue: Path, snap: dict, now: dt.datetime, dry_run: bool = False,
                   home: Path | None = None) -> bool:
    """Append one utilization row at most every 5 minutes."""
    path = utilization_path(queue)
    when = now_et(now)
    if path.is_file() and not dry_run:
        try:
            if when.timestamp() - path.stat().st_mtime < UTIL_INTERVAL_SEC:
                return False
        except OSError:
            pass
    depths = {}
    try:
        import pipeline_ahead
        for stream in pipeline_ahead.STREAMS:
            d = pipeline_ahead.workstream_depth(queue, stream, home=home)
            depths[f"{stream}_inflight_min"] = d["inflight_min"]
            depths[f"{stream}_staged_min"] = d["staged_min"]
    except Exception:
        pass
    cov = ""
    try:
        import overnight_topup as ot
        cap_v = float(snap.get("cap") or ot.overnight_concurrency(queue))
        have_min, _ = ot.staged_minutes(queue, when, home=home or Path.home())
        cov = f"{ot.coverage_hours(have_min, cap_v):.2f}"
    except Exception:
        cov = ""
    lanes = snap.get("lanes") or {}
    def live(name):
        info = lanes.get(name) or {}
        return info.get("live", snap.get(name, "") if name in snap else "")
    row = {
        "when": stamp_et(when),
        "load": snap.get("load", ""),
        "mem_free_pct": snap.get("mem_free", snap.get("mem_free_pct", "")),
        "swap_mb": snap.get("swap_mb", ""),
        "disk_gib": snap.get("free_gib", snap.get("disk_gib", "")),
        "cap": snap.get("cap", ""),
        "live_headless": live("headless") if lanes else snap.get("live", ""),
        "live_gemini": live("gemini") if lanes else snap.get("gemini_live", ""),
        "live_cloud": live("cloud") if lanes else snap.get("cloud_live", ""),
        "live_screen": live("screen") if lanes else snap.get("screen_live", ""),
        "ready": snap.get("ready", snap.get("eligible", "")),
        "coverage_h": cov,
    }
    row.update(depths)
    if dry_run:
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    new_file = not path.is_file()
    with path.open("a", encoding="utf-8") as fh:
        if new_file:
            fh.write(",".join(UTIL_FIELDS) + "\n")
        fh.write(",".join(str(row.get(k, "")) for k in UTIL_FIELDS) + "\n")
    return True


DISK_RELIEF_GIB = 20.0
DISK_RELIEF_MIN_GAP_SEC = 180


def relieve_disk(queue: Path, free_gib: float, log, dry_run: bool, runner=None, now_epoch: float | None = None) -> bool:
    """Nov 21 2026 9:11 AM ET: free space hit 7.85 GiB (floor 10) and launches were deferred, because
    disk_cleanup only ran every 20 minutes while ten workers each grew ~1.4 GiB of node_modules.
    Below DISK_RELIEF_GIB, run the same cleanup now (finished tasks only, at most every 3 minutes)."""
    if dry_run or free_gib is None or free_gib >= DISK_RELIEF_GIB:
        return False
    state = load_state(queue)
    now_epoch = now_epoch if now_epoch is not None else time.time()
    if now_epoch - float(state.get("last_disk_relief_epoch") or 0) < DISK_RELIEF_MIN_GAP_SEC:
        return False
    state["last_disk_relief_epoch"] = now_epoch
    save_state(queue, state, False)
    try:
        if runner is None:
            subprocess.Popen([sys.executable, str(Path(__file__).resolve().parent / "disk_cleanup.py")],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        else:
            runner()
        log("watchdog", "disk-relief", f"free {free_gib:.1f} GiB below {DISK_RELIEF_GIB:g}; ran disk_cleanup")
        return True
    except Exception as error:
        log("watchdog", "disk-relief-error", f"{type(error).__name__}: {error}")
        return False



def _phase_elapsed(phases: dict) -> float:
    return float(sum(phases.values())) if phases else 0.0


def _run_phase(queue: Path, log, phases: dict, name: str, fn):
    """Run one tick phase, log its duration immediately so a hung-kill still leaves a trail."""
    t0 = time.perf_counter()
    try:
        return fn()
    finally:
        dur = round(time.perf_counter() - t0, 3)
        phases[name] = dur
        if log:
            try:
                log("watchdog", "capacity-phase", f"{name}={dur:.3f}s total={_phase_elapsed(phases):.3f}s")
            except Exception:
                pass
        try:
            path = Path(queue) / "state" / "guardian-phases.tsv"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(f"{stamp_et()}\t{name}\t{dur:.3f}\n")
        except OSError:
            pass


def tick(queue: Path, log=None, dry_run: bool = False, now: dt.datetime | None = None,
         hooks: dict | None = None, free: float | None = None) -> dict:
    queue = Path(queue)
    log = log or default_log
    hooks = hooks or {}
    when = now_et(now)
    phases: dict = {}
    try:
        import reconnect_recovery as _rr
        _boot = hooks.get("boot")
        if callable(_boot):
            _boot = _boot()
        _rr.recover(queue, now=when.timestamp(), boot=_boot, log=log, dry_run=dry_run)
    except Exception as error:  # noqa: BLE001
        log("watchdog", "reconnect-recovery-error", f"{type(error).__name__}: {error}")
    snap = _run_phase(queue, log, phases, "snapshot",
                     lambda: hooks["snapshot"](queue) if "snapshot" in hooks else snapshot(queue, now=when, free=free))
    try:
        maybe_util_log(queue, snap, when, dry_run=dry_run)
    except Exception as error:
        log("watchdog", "util-log-error", f"{type(error).__name__}: {error}")
    try:
        _free = snap.get("free_gib", snap.get("disk_free_gib"))
        relieve_disk(queue, _free, log, dry_run, runner=hooks.get("disk_cleanup"))
    except Exception as error:
        log("watchdog", "disk-relief-error", f"{type(error).__name__}: {error}")
    # t1444u (Nov 26 2026): hold recovery runs every cycle (rate limited to 10 min), not only when a refill fires.
    # It classifies every hold, recovers the artificial ones and refreshes the held-work metric.
    def _hold():
        if not dry_run and hooks.get("hold_resolver", "snapshot" not in hooks) and not os.environ.get("AQ_NO_HOLD_TRACK"):
            try:
                import hold_resolver
                _hs = hold_resolver.load_state(queue)
                if time.time() - float(_hs.get("last_epoch") or 0) > 600:
                    hold_resolver.run(queue, log=log)
                    _hs = hold_resolver.load_state(queue)
                    _hs["last_epoch"] = time.time()
                    hold_resolver.save_state(queue, _hs)
            except Exception as error:  # noqa: BLE001
                log("watchdog", "hold-resolver-error", f"{type(error).__name__}: {error}")
    _run_phase(queue, log, phases, "hold_resolver", _hold)
    state = load_state(queue)
    idle = _run_phase(queue, log, phases, "idle_detect",
                      lambda: idle_detect(queue, snap, state=state, now=when, idle_seconds=hooks.get("idle_seconds", IDLE_SECONDS)))
    health = _run_phase(queue, log, phases, "health_checks",
                        lambda: health_checks(queue, snap, log, dry_run, hooks=hooks))
    rec = _run_phase(queue, log, phases, "measured_concurrency",
                     lambda: measured_concurrency(queue, snap))
    apply_measured_concurrency(queue, rec, dry_run, log)
    def _retries():
        if "retry_failures" in hooks:
            return hooks["retry_failures"](queue, log, dry_run)
        return retry_failures(queue, log, dry_run, now=when, hooks=hooks, home=hooks.get("home"))
    retries = _run_phase(queue, log, phases, "retry_failures", _retries)
    decline = supply_decline_check(queue, snap, now=when)
    refill = {"action": "none", "staged": [], "notes": []}
    if idle["need_refill"]:
        refill = auto_refill(queue, snap, log, dry_run, hooks=hooks)
        last = float(state.get("last_alert_epoch") or 0)
        if when.timestamp() - last >= hooks.get("alert_repeat", ALERT_REPEAT_SEC) or dry_run:
            parts = []
            if idle["empty_ready"]:
                parts.append("launchable ready pile was empty")
            for name in idle["idle_long"]:
                parts.append(f"{name}: {idle['reasons'].get(name)}")
            if not parts:
                parts.append("ready empty or idle trigger")
            reason = (
                f"Capacity idle at {stamp_et(when)}: {'; '.join(parts)}. "
                f"Refill action={refill.get('action')}. disk_ok={snap.get('disk_ok')} "
                f"free_gib={snap.get('free_gib')}."
            )
            _raise(queue, ALERT_KIND, reason, log, dry_run, hooks.get("alert_fn"))
            state["last_alert_epoch"] = when.timestamp()
    else:
        if decline["declining"] and hooks.get("supply_decline_refill", True) and not hooks.get("no_supply_decline"):
            refill = auto_refill(queue, snap, log, dry_run, hooks=hooks)
            if log:
                log("watchdog", "supply-decline-refill", f"reasons={'; '.join(decline['reasons'])} action={refill.get('action')}")
        if (queue / f"ALERT-{ALERT_KIND}.flag").exists() and not dry_run:
            try:
                import raise_alert
                raise_alert.clear_alert(queue, ALERT_KIND)
            except Exception:
                flag = queue / f"ALERT-{ALERT_KIND}.flag"
                try:
                    flag.rename(queue / f"ALERT-{ALERT_KIND}.flag.cleared")
                except OSError:
                    pass
    top5 = {"action": "skip"}
    proof = {"action": "skip"}
    watermark = {"action": "skip"}
    cloud = {"action": "skip"}
    applies = {"action": "skip"}
    if hooks.get("run_windows", True):
        try:
            watermark = _run_phase(queue, log, phases, "watermark",
                                   lambda: measured_watermark(queue, log, dry_run, now=when, hooks=hooks))
        except Exception as error:  # noqa: BLE001
            watermark = {"action": "error", "reason": f"{type(error).__name__}: {error}"}
            log("watchdog", "capacity-watermark-error", watermark["reason"])
        cloud = {"action": "skip"}
        try:
            def _cloud():
                if hooks.get("cloud_fill"):
                    return hooks["cloud_fill"](queue, log, dry_run, when)
                import cloud_fill
                return cloud_fill.maybe_fill(queue, log=log, dry_run=dry_run, now=when)
            cloud = _run_phase(queue, log, phases, "cloud_fill", _cloud)
        except Exception as error:  # noqa: BLE001
            cloud = {"action": "error", "reason": f"{type(error).__name__}: {error}"}
            log("watchdog", "cloud-fill-error", cloud["reason"])
        applies = {"action": "skip"}
        try:
            def _applies():
                if hooks.get("apply_stager"):
                    return hooks["apply_stager"](queue, log, dry_run, when)
                import apply_stager
                return apply_stager.maybe_stage(queue, log=log, dry_run=dry_run, now=when)
            applies = _run_phase(queue, log, phases, "apply_stager", _applies)
        except Exception as error:  # noqa: BLE001
            applies = {"action": "error", "reason": f"{type(error).__name__}: {error}"}
            log("watchdog", "apply-stager-error", applies["reason"])
        if watermark.get("epoch") and not dry_run:
            idle["state"]["last_watermark_epoch"] = watermark["epoch"]
        pr_res = {"action": "skip"}
        try:
            def _pr():
                # If earlier phases already used most of the 600s hung-kill
                # budget, skip this pass; maybe_sweep also self-budgets.
                if _phase_elapsed(phases) > 90 and not hooks.get("pr_sweep"):
                    return {"action": "skip", "reason": "tick-budget"}
                if hooks.get("pr_sweep"):
                    return hooks["pr_sweep"](queue, log, dry_run, when)
                if "snapshot" not in hooks:
                    import pr_sweep
                    return pr_sweep.maybe_sweep(queue, log=log, dry_run=dry_run, now=when)
                return {"action": "skip"}
            pr_res = _run_phase(queue, log, phases, "pr_sweep", _pr)
        except Exception as error:  # noqa: BLE001
            pr_res = {"action": "error", "reason": f"{type(error).__name__}: {error}"}
            log("watchdog", "pr-sweep-error", pr_res["reason"])
        if hooks.get("force_5am") or in_5am_window(when):
            top5 = maybe_5am_topup(queue, log, dry_run, now=when, force=bool(hooks.get("force_5am")), hooks=hooks)
        if hooks.get("force_proof") or in_morning_window(when):
            proof = maybe_morning_proof(
                queue, log, dry_run, now=when, force=bool(hooks.get("force_proof")),
                publish_fn=hooks.get("publish_fn"), alert_fn=hooks.get("alert_fn"),
            )
    state["checked"] = stamp_et(when)
    state["last_need_refill"] = idle["need_refill"]
    save_state(queue, idle["state"], dry_run)
    phase_txt = " ".join(f"{k}={v:.3f}s" for k, v in phases.items())
    summary = (
        f"{stamp_et(when)} refill={refill.get('action')} idle_long={','.join(idle['idle_long']) or 'none'} "
        f"empty_ready={int(idle['empty_ready'])} retried={len(retries.get('retried') or [])} "
        f"parked={len(retries.get('parked') or [])} reroutes={len(health.get('reroutes') or [])} "
        f"cap={rec.get('headless_cap')} 5am={top5.get('action')} proof={proof.get('action')} "
        f"watermark={watermark.get('action')} cov_h={watermark.get('coverage_hours')} cloud_fill={cloud.get('action')} apply_stager={applies.get('action')} "
        f"phases={phase_txt} tick={_phase_elapsed(phases):.3f}s"
    )
    if log:
        log("watchdog", "capacity-tick", summary)
    if not dry_run:
        try:
            import codex_quota
            p_ok, p_msg = codex_quota.probe_if_due(queue, now=when)
            if p_ok and log:
                log("watchdog", "codex-probe-cleared", p_msg)
        except Exception as error:  # noqa: BLE001
            if log:
                log("watchdog", "codex-probe-error", f"{type(error).__name__}: {error}")
        try:
            import postmortem
            hook = postmortem.observe_from_tick(queue, now=when, dry_run=dry_run)
            if log and hook.get("error"):
                log("watchdog", "postmortem-hook-error", hook["error"])
        except Exception as error:
            if log:
                log("watchdog", "postmortem-hook-error", f"{type(error).__name__}: {error}")
        # Slack retention is best-effort and time-boxed so a slow API cannot stall the tick.
        try:
            import slack_retention
            sl = slack_retention.maybe_sweep(queue, dry_run=dry_run, budget_sec=slack_retention.TICK_BUDGET_SEC)
            if log and sl.get("action") not in {"ok", "cooldown", "skipped-no-token", "dry-run", "locked"}:
                log("watchdog", "slack-retention", sl.get("action") or sl.get("error") or "error")
        except Exception as error:
            if log:
                log("watchdog", "slack-retention-error", f"{type(error).__name__}: {error}")
    return {
        "snap": {k: v for k, v in snap.items() if k not in {"folders", "when_dt"}},
        "idle": {k: v for k, v in idle.items() if k != "state"},
        "health": health,
        "measured": rec,
        "retries": retries,
        "refill": refill,
        "topup_5am": top5,
        "watermark": watermark,
        "morning_proof": proof,
        "pr_sweep": locals().get("pr_res", {"action": "skip"}),
        "phases": phases,
        "summary": summary,
        "dry_run": dry_run,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Mac Mini capacity guardian")
    ap.add_argument("--queue", default=str(QUEUE_DEFAULT))
    ap.add_argument("--tick", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--morning-proof", action="store_true")
    ap.add_argument("--topup-5am", action="store_true")
    ap.add_argument("--now", default="")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--capacity", action="store_true", help="t1287u strict executable-capacity view per agent")
    args = ap.parse_args(argv)
    queue = Path(args.queue)
    when = None
    if args.now:
        try:
            import overnight_topup
            when = overnight_topup.parse_now(args.now)
        except Exception:
            when = dt.datetime.strptime(args.now, "%Y-%m-%d %H:%M")

    echo = os.environ.get("AQ_GUARDIAN_NO_ECHO") != "1"  # watchdog relays stdout; it sets this so events log once

    def log(task, event, detail):
        line = f"{stamp_et(when)}\t{task}\t{event}\t{detail}"
        if echo or args.dry_run:
            print(f"{task}\t{event}\t{detail}")
        if not args.dry_run:
            try:
                append_log(queue / "events.log", line)
            except OSError:
                pass

    if args.capacity:
        import capacity_view
        print(capacity_view.render(capacity_view.view(queue, now=when)))
        return 0
    if args.morning_proof:
        result = maybe_morning_proof(queue, log, args.dry_run, now=when, force=True)
        print(result.get("reason") or result.get("action"))
        return 0
    if args.topup_5am:
        result = maybe_5am_topup(queue, log, args.dry_run, now=when, force=True)
        print(f"action={result.get('action')} coverage={result.get('coverage_hours')} {result.get('reason')}")
        return 0 if result.get("action") != "error" else 1
    result = tick(queue, log=log, dry_run=args.dry_run, now=when)
    print(result["summary"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
