#!/usr/bin/env python3
"""Permanent Mini headless capacity guard.

Standing rule (Rodney, voice, Nov 20, 2026, 10:32 AM ET): the headless
side must never sit under capacity. When headless-eligible ready work
drops below max(8, 2 * free slots), automatically rebalance cloud-waiting
tasks onto the Mini headless lane (documented Mini headless fallback),
promote next-queue items, or generate new headless-suitable work.

Hooked from dispatch_pass.py right after promote_next_queue. Never
launches jobs, never raises caps, never starts screen jobs, and never
removes PAUSED or MEETING_PAUSE flags.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import stat
import stat as stat_mod
import subprocess
import sys
import time
from pathlib import Path

ET = dt.timezone(dt.timedelta(hours=-5))  # display helper; real stamps use local astimezone
MIN_ELIGIBLE = 8
GENERATE_COOLDOWN_SEC = 30 * 60
EMPTY_PILE_COOLDOWN_SEC = 5 * 60  # Nov 20 4:15 PM ET: with 0 eligible and free slots, the 30 min cooldown left live=8/20 action=none
GENERATE_CAP = 12
BOARD = "1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90"
APPROVED_BY = (
    "Example Owner (voice, Nov 20, 2026, 10:32 AM ET: standing rule that the "
    "headless side must never sit under capacity; auto-move, promote, or generate "
    "headless-suitable work)"
)
RESERVED_SAFEDOSE_PRS = {474, 477, 478, 481, 483, 484, 485, 486, 487, 489, 493}
# Standing rule (Nov 26 2026): green-CI PRs merge without review in every repo,
# including Safe and SafeAPI. These sets no longer block generating fix-failing-checks
# tickets. Spending and security changes still need Rodney's approval. Never use
# gh pr merge --auto.
NO_AUTO_MERGE_REPOS = set()
NO_AUTO_MERGE_PRODUCTS = set()
ACTIVE_INTERVIEW = {
    "company-11", "company-08", "company-08 health", "company-01", "company-02", "company-03", "company-07", "company-04",
}
REPOS = (
    ("rodneyg/vouch", "Vouch", "vouch"),
    ("rodneyg/SafeDose", "SafeDose", "safedose"),
    ("rodneyg/Safe", "Safe", "safe"),
    ("rodneyg/SafeAPI", "SafeAPI", "safeapi"),
    # Nov 20 2026 12:47 PM ET idle incident: the generator only scanned two repos.
    ("rodneyg/ScreenHawk", "ScreenHawk", "screenhawk"),
    ("rodneyg/Phantom", "Phantom", "phantom"),
    ("rodneyg/TempleToss", "TempleToss", "templetoss"),
)
# Idle safeguard (Rodney t961u, Nov 20 2026 12:42 PM ET: "don't let that happen again").
IDLE_FLOOR = 8                 # live headless jobs below this count as idle
IDLE_PASSES = 2                # consecutive low passes before forced refill + alert
IDLE_ALERT_REPEAT_SEC = 30 * 60
FALLBACK_MIN_GAP_SEC = 20 * 60  # fallback never re-runs a source whose last ticket is newer than this
IDLE_LOW_MIN_SECONDS = 300     # low must also last this long (2 passes at 180s is only ~3 min)
GEMINI_CAP_DEFAULT = 3         # Rodney Nov 20 5:54 PM ET: hard cap 3, never a burst of twelve
GEMINI_TARGET = 3              # keep up to this many gemini-lane tickets live or eligible
HOME_ROOT = Path.home()        # tests override
_QUEUE_ROOT = Path.home() / "agent-queue"
CLONE_REPOS = True             # tests turn this off
TOOLS_DIR = Path(__file__).resolve().parent
RODNEY_SELF = "+15555550103"  # rodney-self, idle alerts only (approved 4:16 PM ET, number corrected 4:21 PM ET Nov 20 2026)
IMSG_SEND = TOOLS_DIR / "imsg_send.sh"  # tests replace this with a mock script
# NOT_BEFORE on these folders is a real time dependency (waves, EOD, merges, post-interview,
# experiment readouts). Everything else was staggered only for pacing and may be pulled forward.
TIME_BOUND = re.compile(
    r"apply-fresh-wave|pr-sweep|board-reconcile|eod|merge|investor|reply|thankyou|thank-you|"
    r"final-|hours-today|after-midnight|overnight|exp-|company-08|interview|launch-day|ph-launch|"
    r"followup|follow-up|readout|daily-",
    re.I,
)
SKIP_ISSUE = re.compile(
    r"jsdoc|documentation|roadmap|comprehensive product|SAFE_DOSE_REPORT|"
    r"personalized dosage recommendation|compliance planning",
    re.I,
)
ID_RE = re.compile(r"^(T-\d+)(?:-|$)")
ISSUE_RE = re.compile(r"(?:issue[#\s-]*|#)(\d{2,4})\b", re.I)
PR_RE = re.compile(r"(?:pr[#\s-]*|#)(\d{1,4})\b", re.I)
SLUG_RE = re.compile(r"[^a-z0-9]+")


def _gemini_blocked(queue) -> bool:
    try:
        sys.path.insert(0, str(Path(queue) / "tools"))
        import gemini_quota  # noqa: WPS433
        return bool(gemini_quota.is_blocked(Path(queue))[0])
    except Exception:  # noqa: BLE001
        return False


def _codex_budget_spent(queue) -> bool:
    try:
        sys.path.insert(0, str(Path(queue) / "tools"))
        import codex_quota  # noqa: WPS433
        # t1169u: "spent" now means the quota-aware allocator holds non-economic tier C (the daily count is only a
        # fallback when real quota is unknown).
        return not codex_quota.budget_allows(Path(queue), 2, economic=False)[0]
    except Exception:  # noqa: BLE001
        return False


def _real_pace_ok(queue) -> bool:
    try:
        sys.path.insert(0, str(Path(queue) / "tools"))
        import codex_quota  # noqa: WPS433
        # t1169u: economic work may launch when the allocator opens economic tier B (real weekly quota under the
        # economic ceiling), not only under the old even-pace line.
        return bool(codex_quota.budget_allows(Path(queue), 1, economic=True)[0])
    except Exception:  # noqa: BLE001
        return False


def _economic_spec(spec: dict) -> bool:
    """Spec dispatch_pass would launch past the self-budget: economic and not maintenance tier D."""
    if spec.get("economic"):
        return True
    try:
        sys.path.insert(0, str(Path(_QUEUE_ROOT or Path.home() / "agent-queue") / "tools"))
        import value_tier  # noqa: WPS433
        slug = str(spec.get("slug") or "")
        return value_tier.is_economic(slug) and value_tier.name_tier(slug) != "D"
    except Exception:  # noqa: BLE001
        return False


def codex_held(queue) -> bool:
    try:
        sys.path.insert(0, str(Path(queue) / "tools"))
        import codex_quota  # noqa: WPS433
        allowed, _ = codex_quota.launch_allowance(Path(queue))
        return allowed == 0
    except Exception:  # noqa: BLE001
        return False


def runnable_now(name: str, dp, queue, held=None, entry=None) -> bool:
    """COS-44: the 7:00-9:30 PM retest counted 85.7 idle minutes 'with eligible work' that was all Codex-held headless
    tickets the dispatcher refuses. While Codex is held only the Codex-free runners (handoff, outreach) can launch, so only
    those count as eligible supply."""
    if dp.HANDOFF_RE.match(name) or dp.OUTREACH_RE.match(name):
        return True
    held = codex_held(queue) if held is None else held
    if held:
        return False
    if entry is not None:
        # Nov 29 2026: template-capped tickets are not launchable, so they must not count as
        # eligible supply. Otherwise the guard sees eligible=7, leaves the gap, and dispatch
        # cannot fill free headless slots (T-...44849 sat template-capped while live=5/8).
        try:
            import value_dispatch as _vd  # noqa: WPS433
            blocked, _why = _vd.template_blocked(Path(queue), entry)
            if blocked:
                return False
        except Exception:  # noqa: BLE001
            pass
        # t1166u: also honor the daily Codex budget gate, so 'eligible=136' is not reported while dispatch_pass
        # refuses every one of them with dispatch-codex-budget-skip.
        try:
            import capacity_guardian as _cg  # noqa: WPS433
            return not _cg._budget_refused(Path(queue), Path(entry))
        except Exception:  # noqa: BLE001
            return True
    return True


def now_et() -> dt.datetime:
    return dt.datetime.now().astimezone()


def stamp_et(when: dt.datetime | None = None) -> str:
    when = when or now_et()
    return when.strftime("%Y-%m-%d %H:%M ET")


def stamp_approved(when: dt.datetime | None = None) -> str:
    when = when or now_et()
    return when.strftime("%Y-%m-%d %H:%M")


def firstline(path: Path) -> str:
    try:
        return path.read_text(errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return ""


def append_log(path: Path, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.write(line.rstrip() + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def write_text(path: Path, text: str, executable: bool = False) -> None:
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    if executable:
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def paused(queue: Path) -> bool:
    return (queue / "PAUSED").exists() or (queue / "MEETING_PAUSE").exists()


def threshold(free_slots: int) -> int:
    return max(MIN_ELIGIBLE, 2 * max(0, free_slots))


def normalize(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (text or "").casefold()))


def slugify(text: str, limit: int = 48) -> str:
    slug = SLUG_RE.sub("-", (text or "").casefold()).strip("-")
    return slug[:limit].strip("-") or "task"


def _import_dispatch(queue: Path, dispatch_mod=None):
    """Return the dispatch_pass module for this queue, without reloading a live pass."""
    if dispatch_mod is not None:
        return dispatch_mod
    queue = queue.resolve()
    existing = sys.modules.get("dispatch_pass")
    if (
        existing is not None
        and hasattr(existing, "decide_cap")
        and Path(getattr(existing, "QUEUE", "/__none__")).resolve() == queue
    ):
        return existing
    saved = sys.argv[:]
    path = queue / "dispatch_pass.py"
    try:
        # dispatch_pass binds QUEUE from sys.argv[1] at import time.
        sys.argv = [str(path), str(queue)]
        import importlib.util
        spec = importlib.util.spec_from_file_location("_dispatch_pass_for_guard", path)
        if spec is None or spec.loader is None:
            return existing
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.argv = saved


def _live_from_pids(queue: Path, lane: str) -> int:
    root = queue / {"cloud": "cloud", "gemini": "gemini", "claude": "claude"}.get(lane, "headless")
    count = 0
    if not root.is_dir():
        return 0
    for path in root.glob("*.pid"):
        pid = firstline(path)
        if not pid.isdecimal() or int(pid) <= 1:
            continue
        try:
            os.kill(int(pid), 0)
            count += 1
        except PermissionError:
            count += 1
        except OSError:
            continue
    return count


def snapshot(queue: Path, cap=None, live=None, cloud_cap=None, cloud_live=None, dispatch_mod=None) -> dict:
    queue = queue.resolve()
    dp = None
    try:
        dp = _import_dispatch(queue, dispatch_mod)
    except Exception:
        dp = None

    cap_state = None
    if cap is None:
        if dp is not None:
            cap_fn = getattr(dp, "effective_headless_cap", None) or getattr(dp, "decide_cap")
            cap, cap_metrics = cap_fn()
            cap_state = (cap_metrics or {}).get("state")
        else:
            cap_file = queue / "dispatch" / "capacity.state"
            cap = None
            if cap_file.is_file():
                state_map = {}
                for line in cap_file.read_text(errors="replace").splitlines():
                    if "=" in line:
                        key, value = line.split("=", 1)
                        state_map[key.strip()] = value.strip()
                try:
                    cap = int(state_map.get("HEADLESS_CAP", ""))
                    cap_state = state_map.get("HEADLESS_STATE")
                except ValueError:
                    cap = None
            if cap is None:
                cap = 16
    if cloud_cap is None:
        if dp is not None:
            cloud_cap = dp.cloud_configured_cap()
        else:
            try:
                raw = (queue / "CLOUD_CAP").read_text().splitlines()[0]
                digits = "".join(ch for ch in raw if ch.isdigit())
                cloud_cap = int(digits) if digits else 6
            except (OSError, IndexError, ValueError):
                cloud_cap = 6
    if live is None:
        if dp is not None:
            ledger = dp.rows(dp.LEDGER)
            live = dp.live_count(ledger, lane="headless")
        else:
            live = _live_from_pids(queue, "headless")
    if cloud_live is None:
        if dp is not None:
            ledger = dp.rows(dp.LEDGER)
            cloud_live = dp.live_count(ledger, lane="cloud")
        else:
            cloud_live = _live_from_pids(queue, "cloud")

    ready = queue / "ready"
    claimed = queue / "dispatch" / "claimed"
    headless_eligible = []
    gemini_eligible = []
    cloud_waiting = []
    now = dt.datetime.now()
    for entry in sorted(ready.iterdir() if ready.is_dir() else []):
        if not entry.is_dir() or (entry / "RESULT.md").is_file():
            continue
        match = ID_RE.match(entry.name)
        task_id = match.group(1) if match else None
        if not task_id:
            continue
        if (claimed / task_id).exists():
            continue
        lane = firstline(entry / "LANE").lower() or "headless"
        if lane in {"screen", "browser-parallel"}:
            continue
        if dp is not None:
            if dp.scheduled_for(entry) not in (None,):
                # scheduled_for returns a timestamp string or "invalid" when not yet due
                sched = dp.scheduled_for(entry)
                if sched is not None:
                    continue
            try:
                sys.path.insert(0, str(queue / "tools"))
                import stage_lint  # noqa: WPS433
                if stage_lint.lint(entry, queue):
                    continue
            except Exception:
                pass
            if lane == "cloud":
                approved = dp.approval_time(entry, task_id, dp.CLOUD_LANES)
                if approved is not None:
                    mtime = (entry / "APPROVED").stat().st_mtime_ns if (entry / "APPROVED").exists() else 0
                    cloud_waiting.append((approved, mtime, task_id, entry))
            elif lane == "headless":
                if dp.approval_time(entry, task_id, dp.HEADLESS_LANES) is not None and runnable_now(entry.name, dp, queue, entry=entry):
                    headless_eligible.append(entry)
            elif lane == "gemini":
                if dp.approval_time(entry, task_id, dp.HEADLESS_LANES) is not None and not _gemini_blocked(queue):
                    gemini_eligible.append(entry)
        else:
            nb = firstline(entry / "NOT_BEFORE")
            if nb:
                try:
                    if dt.datetime.strptime(nb, "%Y-%m-%d %H:%M") > now:
                        continue
                except ValueError:
                    continue
            if not (entry / "APPROVED").is_file() or not (entry / "VERIFY.sh").is_file():
                continue
            if lane == "cloud":
                mtime = (entry / "APPROVED").stat().st_mtime_ns
                cloud_waiting.append((now, mtime, task_id, entry))
            elif lane == "headless":
                headless_eligible.append(entry)
            elif lane == "gemini" and not (entry / "HOLD").exists():
                gemini_eligible.append(entry)

    cloud_waiting.sort()
    gemini_live = _live_from_pids(queue, "gemini")
    try:
        gem_raw = "".join(ch for ch in (queue / "GEMINI_CAP").read_text().splitlines()[0] if ch.isdigit())
        gemini_cap = int(gem_raw) if gem_raw else GEMINI_CAP_DEFAULT
    except (OSError, IndexError, ValueError):
        gemini_cap = GEMINI_CAP_DEFAULT
    free = max(0, int(cap) - int(live))
    thresh = threshold(free)
    eligible = len(headless_eligible)
    chrome = {}
    try:
        import chrome_reaper
        chrome = chrome_reaper.snapshot_metrics(queue) or {}
    except Exception:
        chrome = {}
    return {
        "cap": int(cap),
        "state": cap_state or "",
        "live": int(live),
        "free": free,
        "eligible": eligible,
        "threshold": thresh,
        "gap": eligible < thresh,
        "deficit": max(0, thresh - eligible),
        "gemini_live": int(gemini_live),
        "gemini_cap": int(gemini_cap),
        "gemini_eligible": len(gemini_eligible),
        "live_total": int(live) + int(gemini_live),
        "cloud_cap": int(cloud_cap),
        "cloud_live": int(cloud_live),
        "cloud_at_cap": int(cloud_live) >= int(cloud_cap),
        "cloud_waiting": cloud_waiting,
        "headless_eligible": headless_eligible,
        "paused": paused(queue),
        "chrome_tabs": chrome.get("tabs"),
        "chrome_rss_mb": chrome.get("rss_mb"),
        "chrome_heavy": bool(chrome.get("heavy")),
        "chrome_renderers": chrome.get("renderers"),
    }


def format_status(snap: dict, action: str = "none", when: dt.datetime | None = None) -> str:
    chrome = ""
    if snap.get("chrome_tabs") is not None or snap.get("chrome_rss_mb") is not None:
        chrome = (
            f" chrome_tabs={snap.get('chrome_tabs')} chrome_rss_mb={snap.get('chrome_rss_mb')} "
            f"chrome_heavy={int(bool(snap.get('chrome_heavy')))}"
        )
    return (
        f"{stamp_et(when)} cap={snap['cap']} state={snap.get('state') or 'na'} live={snap['live']} free={snap['free']} "
        f"eligible={snap['eligible']} threshold={snap['threshold']} "
        f"gap={'yes' if snap['gap'] else 'no'} action={action}{chrome}"
    )


def last_log_line(queue: Path) -> str:
    path = queue / "headless-guard.log"
    try:
        lines = [line.strip() for line in path.read_text(errors="replace").splitlines() if line.strip()]
        return lines[-1] if lines else ""
    except OSError:
        return ""


def status_line(queue: Path, dispatch_mod=None) -> str:
    snap = snapshot(queue, dispatch_mod=dispatch_mod)
    current = (
        f"cap={snap['cap']} state={snap.get('state') or 'na'} live={snap['live']} free={snap['free']} "
        f"eligible={snap['eligible']} threshold={snap['threshold']} "
        f"gap={'yes' if snap['gap'] else 'no'}"
    )
    last = last_log_line(queue)
    if last:
        return f"{current} | last: {last}"
    return current


def _append_checkpoint(folder: Path, line: str, dry_run: bool) -> None:
    if dry_run:
        return
    path = folder / "CHECKPOINT.md"
    existing = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    if existing and not existing.endswith("\n"):
        existing += "\n"
    path.write_text(existing + line.rstrip() + "\n", encoding="utf-8")


def rebalance(queue: Path, snap: dict, log, dry_run: bool) -> list[str]:
    """Flip oldest waiting LANE=cloud tasks to headless when cloud is at cap and a gap exists."""
    flipped = []
    if not snap["gap"] or not snap["cloud_at_cap"] or not snap["cloud_waiting"]:
        return flipped
    take = snap["deficit"]
    note_time = now_et().strftime("%Y-%m-%d %H:%M:%S %Z")
    note = (
        f"{note_time} lane cloud->headless (Mini headless fallback: cloud cap "
        f"{snap['cloud_cap']} full, headless-eligible ready {snap['eligible']} below "
        f"threshold {snap['threshold']}) by headless_guard.py"
    )
    for _approved, _mtime, task_id, entry in snap["cloud_waiting"][:take]:
        if dry_run:
            log(task_id, "headless-guard-rebalance-dry", entry.name)
            flipped.append(task_id)
            continue
        try:
            write_text(entry / "LANE", "headless\n")
            _append_checkpoint(entry, note, dry_run=False)
            log(task_id, "headless-guard-rebalance", f"{entry.name}: cloud->headless")
            flipped.append(task_id)
        except OSError as error:
            log(task_id, "headless-guard-rebalance-error", f"{entry.name}: {error}")
    return flipped


# t1444u (Nov 26 2026 12:52 PM ET): holiday_queue_stager / stage_holiday_extra write NB_HARD "holiday-day:YYYY-MM-DD"
# only to spread non-outreach holiday work across Thu-Sun. That is pacing, not a real time bound: on Thanksgiving
# 58 such tickets waited for Fri-Sun while 17 of 20 headless slots sat idle. They may now fill free slots like any
# staggered ticket. Still never pulled: Instinct/Dots day-plan handoffs, Gemini, Monday prep, readiness and
# verify-the-day tickets, and anything TIME_BOUND. Outreach is not in these catalogs (blackout enforced at send).
HOLIDAY_DATE_BOUND = re.compile(
    r"handoff-|gemini|monday|mon-|weekly-review|verify-holiday-outputs|verify-queue|verify-prs|precheck|readiness|"
    r"outreach|send-|linkedin|email",
    re.I,
)


def holiday_pacing_only(entry: Path) -> bool:
    try:
        hard = (entry / "NB_HARD").read_text(errors="replace").strip()
    except OSError:
        return False
    return hard.startswith("holiday-day:") and not HOLIDAY_DATE_BOUND.search(entry.name)


def pull_forward(queue: Path, snap: dict, log, dry_run: bool, force: bool = False) -> list[str]:
    """Pull staggered (pacing-only) NOT_BEFORE tasks forward so free headless slots fill.

    Root cause of the Nov 20 2026 12:00-12:43 PM ET idle stretch: 86 of 120 ready folders
    were approved headless/cloud work held only by staggered NOT_BEFORE pacing, so dispatch
    and this guard both saw eligible=0 while 19 of 20 slots sat free. Fills at most the
    free-slot deficit (or IDLE_FLOOR when forced), earliest NOT_BEFORE first, never a
    time-bound folder (TIME_BOUND regex or an NB_HARD file). The original value is kept in
    NOT_BEFORE.bak-pullfwd-HHMM.
    """
    pulled = []
    if snap.get("paused"):
        return pulled
    want = max(0, snap["free"] - snap["eligible"])
    if force:
        want = max(want, IDLE_FLOOR - snap["live"] - snap["eligible"])
    if want <= 0:
        return pulled
    ready = queue / "ready"
    claimed = queue / "dispatch" / "claimed"
    now = dt.datetime.now()
    waiting = []
    # A ready ticket may name evidence produced by a separate ready task. Do not
    # pull it ahead of either that evidence or an upstream ticket's schedule.
    ready_entries = [p for p in ready.iterdir() if p.is_dir()] if ready.is_dir() else []
    def dependencies_ready(entry: Path) -> bool:
        try:
            task_text = (entry / "TASK.md").read_text(encoding="utf-8", errors="replace")
        except OSError:
            task_text = ""
        for line in task_text.splitlines():
            refs = re.findall(r"(?:~/agent-queue/|/Users/[^\s`'\"]+/agent-queue/)([^\s`'\"]+)", line)
            refs += re.findall(r"(?<![\w./-])((?:muse-out|evidence)/[A-Za-z0-9_./-]+)", line)
            lower = line.lower()
            if any(word in lower for word in ("input", "read ", "from ", "fact source", "source file", "load ")):
                for ref in refs:
                    # A glob is satisfied by any matching file; a directory reference
                    # is satisfied only when it contains an input artifact.
                    clean = ref.rstrip("*")
                    target = queue / clean
                    local_target = entry / clean
                    if "*" in ref:
                        parent = (queue / ref.split("*", 1)[0]).parent
                        local_parent = (entry / ref.split("*", 1)[0]).parent
                        if any(parent.glob(Path(ref).name)) or any(local_parent.glob(Path(ref).name)):
                            continue
                        return False
                    if not target.exists() and not local_target.exists():
                        return False
                    if target.is_dir() and not any(target.iterdir()):
                        return False
                continue
            if any(word in lower for word in ("save to", "write ", "output", "copy into", "create the folder")):
                continue
            for ref in refs:
                target = queue / ref
                if not target.exists() and not (entry / ref).exists():
                    return False
        for upstream in ready_entries:
            if upstream == entry or (upstream / "RESULT.md").is_file():
                continue
            if upstream.name not in task_text:
                continue
            try:
                upstream_nb = dt.datetime.strptime(firstline(upstream / "NOT_BEFORE"), "%Y-%m-%d %H:%M")
            except ValueError:
                continue
            if upstream_nb > dt.datetime.now():
                return False
        return True
    for entry in sorted(ready.iterdir() if ready.is_dir() else []):
        if not entry.is_dir() or (entry / "RESULT.md").is_file():
            continue
        match = ID_RE.match(entry.name)
        if not match or (claimed / match.group(1)).exists():
            continue
        lane = firstline(entry / "LANE").lower() or "headless"
        if lane not in {"headless", "cloud"}:
            continue
        if TIME_BOUND.search(entry.name):
            continue
        if (entry / "NB_HARD").exists() and not holiday_pacing_only(entry):
            continue
        nb = firstline(entry / "NOT_BEFORE")
        try:
            when = dt.datetime.strptime(nb, "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        if when <= now:
            continue
        if not ((entry / "APPROVED").is_file() and ((entry / "VERIFY.sh").is_file() or (entry / "VERIFY_TASK.md").is_file())):
            continue
        if not dependencies_ready(entry):
            continue
        try:
            sys.path.insert(0, str(queue / "tools"))
            import stage_lint  # noqa: WPS433
            if stage_lint.lint(entry, queue):
                continue
        except Exception:
            pass
        waiting.append((when, match.group(1), entry, lane))
    # Rodney charter Nov 20 1:09 PM ET: pull higher value tiers forward first (A > B > C > D).
    try:
        import value_tier  # noqa: WPS433
        waiting.sort(key=lambda w: (value_tier.rank(w[2]), w[0], w[1]))
    except Exception:
        waiting.sort(key=lambda w: (w[0], w[1]))
    stamp = now.strftime("%H%M")
    nowtxt = now.strftime("%Y-%m-%d %H:%M")
    # Cloud-lane tasks only fill free cloud slots (pending cloud waiters count against them), so a
    # cloud pull never masquerades as headless refill and never drains the cloud stagger.
    cloud_free = max(0, int(snap["cloud_cap"]) - int(snap["cloud_live"]) - len(snap.get("cloud_waiting") or []))
    chosen = []
    head_left = want
    for item in waiting:
        if item[3] == "cloud":
            if cloud_free > 0:
                chosen.append(item)
                cloud_free -= 1
        elif head_left > 0:
            chosen.append(item)
            head_left -= 1
    for when, task_id, entry, _lane in chosen:
        if dry_run:
            log(task_id, "headless-guard-pullforward-dry", f"{entry.name}: {when:%H:%M} -> now")
            pulled.append(task_id)
            continue
        try:
            backup = entry / f"NOT_BEFORE.bak-pullfwd-{stamp}"
            if not backup.exists():
                backup.write_text((entry / "NOT_BEFORE").read_text())
            write_text(entry / "NOT_BEFORE", nowtxt + "\n")
            _append_checkpoint(entry, f"{stamp_et()} NOT_BEFORE pulled forward from {when:%Y-%m-%d %H:%M} to {nowtxt} by headless_guard.py (free headless slots)", dry_run=False)
            log(task_id, "headless-guard-pullforward", f"{entry.name}: {when:%H:%M} -> {nowtxt[-5:]}")
            pulled.append(task_id)
        except OSError as error:
            log(task_id, "headless-guard-pullforward-error", f"{entry.name}: {error}")
    return pulled


def _idle_state_path(queue: Path) -> Path:
    return queue / "dispatch" / "idle-state.json"


ALERT_KINDS = ("IDLE", "GUARD-SELFTEST")



def send_idle_imessage(queue: Path, live: int, cap: int, minutes: int, log, now=None) -> bool:
    """Text Rodney's own number one short idle alert. No other recipients or message types.

    Uses tools/imsg_send.sh (allowlisted as rodney-self, idle alerts only). Tests replace
    IMSG_SEND with a mock script so osascript is never called from the self-test.
    """
    # Health sweep consolidation (Rodney, Dec 4 2026): an idle Mini is routine, not severe. The ALERT-IDLE flag is
    # still written and lands in the daily digest from tools/health_sweep.py; no iMessage. Tests replace IMSG_SEND
    # with a mock, so they still exercise the send. Undo: AQ_ROUTINE_IMSG=1.
    if os.environ.get("AQ_ROUTINE_IMSG") != "1" and str(IMSG_SEND).endswith("/tools/imsg_send.sh"):
        log("watchdog", "IDLE-ALERT-imsg", "routine: digest only (health_sweep owns notification)")
        return False
    try:
        import raise_alert as _ra
        if _ra.overnight_quiet(now=now, kind="IDLE"):
            log("watchdog", "IDLE-ALERT-imsg", "overnight-quiet (flag written, no iMessage)")
            try:
                append_log(queue / "alerts.log", f"{stamp_et()}\tIDLE-IMSG\tovernight-quiet")
            except Exception:
                pass
            return False
    except Exception as error:  # noqa: BLE001
        log("watchdog", "IDLE-ALERT-imsg-quiet-error", f"{type(error).__name__}: {error}")
    msg = f"Mini idle alert: {live} of {cap} jobs running for {minutes} min. Chief of Staff is on it.\n"
    folder = queue / "msgs-idle-alert"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "idle.txt"
    path.write_text(msg, encoding="utf-8")
    script = Path(IMSG_SEND)
    try:
        proc = subprocess.run(
            [str(script), RODNEY_SELF, str(path)],
            capture_output=True, text=True, timeout=100,
        )
        detail = ((proc.stdout or "") + " " + (proc.stderr or "")).strip()[:200]
        log("watchdog", "IDLE-ALERT-imsg", f"rc={proc.returncode} {detail}")
        append_log(queue / "alerts.log", f"{stamp_et()}\tIDLE-IMSG\trc={proc.returncode}\t{detail}")
        return proc.returncode == 0
    except Exception as error:  # noqa: BLE001
        log("watchdog", "IDLE-ALERT-imsg-error", f"{type(error).__name__}: {error}")
        return False


def raise_alert(queue: Path, kind: str, reason: str, log, dry_run: bool = False) -> None:
    """Make an alert reach Rodney and the Chief of Staff, never only a log.

    Writes ALERT-<kind>.txt and ALERT-<kind>.flag in the queue root. The Chief of Staff
    reply-watch / monitor brief (tools/build_monitor_brief.py prints every ALERT-*.flag at the
    top of its output) reads the flag and texts Rodney. Also appends ESCALATIONS.md and alerts.log.
    """
    try:
        import needs_rodney_guard
        gated = needs_rodney_guard.gate_alert(kind, reason, queue=queue)
        if not gated.allowed:
            if not dry_run:
                needs_rodney_guard.append_ask(
                    reason, context=f"ALERT {kind}", task="ALERT", agent="headless_guard",
                    queue=queue, stage=True,
                )
                log("watchdog", f"ALERT-{kind}-gated", f"{gated.reason}: {gated.default}")
            return
    except Exception as error:
        log("watchdog", f"ALERT-{kind}-gate-error", f"{type(error).__name__}: {error}")
    when = stamp_et()
    text = (f"{when} ALERT {kind}\n{reason}\n"
            f"Chief of Staff: text Rodney now (one message), then fix the cause. The flag clears itself "
            f"when the guard sees recovery; do not delete it by hand.\n")
    if dry_run:
        return
    try:
        (queue / f"ALERT-{kind}.txt").write_text(text, encoding="utf-8")
        (queue / f"ALERT-{kind}.flag").write_text(f"{time.time():.0f}\t{when}\t{reason}\n", encoding="utf-8")
        append_log(queue / "alerts.log", f"{when}\t{kind}\t{reason}")
        with (queue / "ESCALATIONS.md").open("a", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            fh.write(f"{when} | watchdog | ALERT-{kind} | {reason} | ALERT-{kind}.flag written for Chief of Staff and Rodney\n")
    except OSError as error:
        log("watchdog", f"ALERT-{kind}-write-error", str(error))


def clear_alert(queue: Path, kind: str, log, dry_run: bool = False) -> None:
    flag = queue / f"ALERT-{kind}.flag"
    if not flag.exists() or dry_run:
        return
    try:
        flag.rename(queue / f"ALERT-{kind}.flag.cleared")
        log("watchdog", f"ALERT-{kind}-cleared", "recovered")
        append_log(queue / "alerts.log", f"{stamp_et()}\t{kind}\tcleared")
    except OSError:
        pass


def other_lane_live(queue: Path) -> dict:
    """Live Claude-lane and cloud-lane jobs (pid files with a running process). Nov 24 2026: the IDLE alert counted only
    headless + gemini, so when the quota pacer correctly moved work to Claude (and the 2-job strained Claude cap was
    full) the guard still alerted IDLE 14 times after the idle_cause.py fix."""
    out = {}
    for lane in ("claude", "cloud"):
        n = 0
        for pid_file in (Path(queue) / lane).glob("*.pid"):
            try:
                pid = int(pid_file.read_text().split()[0])
                os.kill(pid, 0)
                n += 1
            except PermissionError:
                n += 1
            except (OSError, ValueError, IndexError):
                continue
        out[lane] = n
    # t1265u: the Claude subscription window runner (projects/claude-onboarding/window-*/pids/*.pid) was invisible
    # here, so IDLE-ALERT said "claude 0" while it was completing jobs. Count live window workers too (by pid, once).
    seen = set()
    for pid_file in sorted((Path(queue) / "projects" / "claude-onboarding").glob("window-*/pids/*.pid"))[-40:]:
        try:
            pid = int(pid_file.read_text().split()[0])
            if pid in seen:
                continue
            os.kill(pid, 0)
            seen.add(pid)
        except PermissionError:
            seen.add(pid)
        except (OSError, ValueError, IndexError):
            continue
    out["claude"] = out.get("claude", 0) + len(seen)
    out["claude_window"] = len(seen)
    return out


def idle_check(queue: Path, snap: dict, action: str, log, dry_run: bool, now=None) -> dict:
    """Track consecutive low-live passes and raise a loud alert (file + flag) when refill fails.

    Live counts headless plus gemini-lane jobs. Paused is not idle. At cap is not idle. The alert no
    longer requires eligible==0: ready tickets that never launch (stuck dispatcher) are idle too.
    """
    path = _idle_state_path(queue)
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        state = {}
    other = snap.get("other_live")
    if other is None:
        other = other_lane_live(queue)
    live_total = int(snap.get("live_total", snap["live"])) + int(other.get("claude", 0)) + int(other.get("cloud", 0))
    free_slots = int(snap.get("free", 1))
    # A strained host (capacity guardian state) is working at its real limit: not idle (Nov 24 2026).
    low = (live_total < IDLE_FLOOR) and not snap.get("paused") and free_slots > 0 and snap.get("state") != "strained"
    if now is not None and hasattr(now, "timestamp"):
        now_ts = now.timestamp()
    elif isinstance(now, (int, float)):
        now_ts = float(now)
    else:
        now_ts = time.time()
    if low:
        state["low_passes"] = int(state.get("low_passes", 0)) + 1
        state.setdefault("low_since", now_ts)
        if not state.get("low_since"):
            state["low_since"] = now_ts
    else:
        state["low_passes"] = 0
        state["low_since"] = 0
    state["last_live"] = live_total
    state["last_eligible"] = snap["eligible"]
    state["checked"] = stamp_et()
    alert = False
    reason = ""
    if snap["gap"] and action.startswith("none") and not snap.get("paused") and snap["free"] > 0:
        log("watchdog", "headless-guard-gap-unfilled",
            f"gap=yes action=none live={snap['live']} eligible={snap['eligible']} threshold={snap['threshold']}")
    low_for = now_ts - float(state.get("low_since") or now_ts)
    if low and state["low_passes"] >= IDLE_PASSES and low_for >= IDLE_LOW_MIN_SECONDS:
        alert = True
        reason = (f"live={live_total} (headless {snap['live']} + gemini {snap.get('gemini_live', 0)} + claude {other.get('claude', 0)} "
                  f"+ cloud {other.get('cloud', 0)}) < floor {IDLE_FLOOR} "
                  f"for {state['low_passes']} passes ({int(low_for // 60)} min); eligible headless={snap['eligible']} "
                  f"gemini={snap.get('gemini_eligible', 0)}; cap={snap['cap']} state={snap.get('state') or 'na'}; "
                  f"last action={action}")
    if alert and not dry_run:
        log("watchdog", "IDLE-ALERT", reason)
        last = float(state.get("last_alert_epoch", 0) or 0)
        if now_ts - last >= IDLE_ALERT_REPEAT_SEC:
            state["last_alert_epoch"] = now_ts
            raise_alert(queue, "IDLE", reason, log, dry_run)
            send_idle_imessage(
                queue,
                live_total,
                int(snap.get("cap") or 16),
                max(1, int(low_for // 60)),
                log,
                now=now,
            )
    if not low and not dry_run and (queue / "ALERT-IDLE.flag").exists():
        clear_alert(queue, "IDLE", log, dry_run)
    if not dry_run:
        try:
            path.write_text(json.dumps(state) + "\n")
        except OSError:
            pass
    state["alert"] = alert
    return state


def promote(queue: Path, log, dry_run: bool) -> dict:
    nxt = queue / "next-queue"
    has_staged = nxt.is_dir() and any(
        d.is_dir() and d.name.startswith("T-") and d.name != "dropped" for d in nxt.iterdir()
    )
    if not has_staged:
        return {"promoted": 0, "folders": []}
    if dry_run:
        folders = [
            d.name for d in sorted(nxt.iterdir())
            if d.is_dir() and d.name.startswith("T-") and d.name != "dropped"
        ]
        log("watchdog", "headless-guard-promote-dry", f"would promote {len(folders)}: {', '.join(folders[:8])}")
        return {"promoted": len(folders), "folders": folders, "dry": True}
    sys.path.insert(0, str(queue / "tools"))
    import promote_next_queue  # noqa: WPS433
    return promote_next_queue.promote(queue, log=log, run_review=True)


USED_INDEX_REL = "state/used-index-cache.json"


def _used_from_dir(path: Path) -> dict:
    """Extract titles/slugs/keys/ids from one task folder. Pure; no cache."""
    titles: set[str] = set()
    slugs: set[str] = set()
    keys: set[str] = set()
    ids: set[str] = set()
    name = path.name
    match = ID_RE.match(name)
    if match:
        ids.add(match.group(1))
    if not name.startswith("T-") and not name.startswith("OS-"):
        return {"titles": titles, "slugs": slugs, "keys": keys, "ids": ids}
    slugs.add(name)
    lowered = name.casefold()
    keys.add(normalize(name))
    if "opportunity-sweep" in lowered:
        keys.add("opportunity-sweep")
    if path.is_dir():
        task_md = ""
        extra_text = ""
        try:
            task_md = (path / "TASK.md").read_text(encoding="utf-8", errors="replace")[:4000]
        except OSError:
            pass
        for extra in ("CHECKPOINT.md", "pr.tsv", "RESULT.md"):
            try:
                extra_text += "\n" + (path / extra).read_text(encoding="utf-8", errors="replace")[:4000]
            except OSError:
                pass
        task = task_md + extra_text
        first = task_md.splitlines()[0] if task_md else name
        for raw in (first, name):
            norm = normalize(raw)
            if len(norm) >= 12:
                titles.add(norm)
        blob = (name + "\n" + task).casefold()
        product = "vouch" if "vouch" in blob else "safedose" if "safedose" in lowered or "safedose" in blob else "screenhawk" if "screenhawk" in blob else ""
        haystack = name + " " + task
        for num in ISSUE_RE.findall(haystack):
            if product:
                keys.add(f"issue:{product}:{int(num)}")
        for num in PR_RE.findall(haystack):
            if product:
                keys.add(f"pr:{product}:{int(num)}")
        for token in (
            "jobs-sheet-reply-rate",
            "sent-ledger-dedupe",
            "vouch-automated-test-regression",
            "safedose-automated-test-regression",
            "screenhawk-automated-test-regression",
            "opportunity-sweep",
            "headless-public-scout",
        ):
            if token in lowered or token in task.casefold():
                keys.add(token)
    return {"titles": titles, "slugs": slugs, "keys": keys, "ids": ids}


def _merge_used(index: dict, part: dict) -> None:
    index["titles"].update(part.get("titles") or [])
    index["slugs"].update(part.get("slugs") or [])
    index["keys"].update(part.get("keys") or [])
    index["ids"].update(part.get("ids") or [])


def _load_used_cache(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, json.JSONDecodeError):
        return {}


def _save_used_cache(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, separators=(",", ":")) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def _used_index(queue: Path, home: Path | None = None) -> dict:
    """Collect titles, slugs, issue/PR keys, and folder names already in use.

    Leftover T-* dirs under home are served from an mtime-keyed cache so a
    normal guard tick does not re-read thousands of TASK.md/RESULT.md files.
    Queue roots are always rescanned (they are small and change often).
    """
    home = Path(home) if home is not None else Path.home()
    titles: set[str] = set()
    slugs: set[str] = set()
    keys: set[str] = set()
    ids: set[str] = set()
    out = {"titles": titles, "slugs": slugs, "keys": keys, "ids": ids}
    queue_roots = [
        queue / "ready",
        queue / "next-queue",
        queue / "next-queue" / "dropped",
        queue / "parked",
        queue / "held",
        queue / "superseded",
        queue / "completed",
    ]
    for root in queue_roots:
        if not root.is_dir():
            continue
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for path in entries:
            _merge_used(out, _used_from_dir(path))
    cache_path = Path(queue) / USED_INDEX_REL
    cache = _load_used_cache(cache_path)
    seen: set[str] = set()
    dirty = False
    if home.is_dir():
        try:
            entries = list(home.iterdir())
        except OSError:
            entries = []
        for path in entries:
            name = path.name
            match = ID_RE.match(name)
            if match:
                ids.add(match.group(1))
            if not name.startswith("T-") and not name.startswith("OS-"):
                continue
            key = str(path)
            seen.add(key)
            try:
                mtime = path.stat().st_mtime
            except OSError:
                _merge_used(out, _used_from_dir(path))
                continue
            prev = cache.get(key)
            if isinstance(prev, dict) and prev.get("mtime") == mtime and "slugs" in prev:
                _merge_used(out, prev)
                continue
            part = _used_from_dir(path)
            cache[key] = {
                "mtime": mtime,
                "titles": sorted(part["titles"]),
                "slugs": sorted(part["slugs"]),
                "keys": sorted(part["keys"]),
                "ids": sorted(part["ids"]),
            }
            _merge_used(out, part)
            dirty = True
    for stale in [k for k in cache if k not in seen]:
        cache.pop(stale, None)
        dirty = True
    if dirty:
        _save_used_cache(cache_path, cache)
    dropped = queue / "next-queue" / "DROPPED.md"
    if dropped.is_file():
        try:
            text = dropped.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        for line in text.splitlines():
            norm = normalize(line)
            if len(norm) >= 12:
                titles.add(norm)
                keys.add(norm)
            match = ID_RE.search(line)
            if match:
                ids.add(match.group(1))
            low = line.casefold()
            product = "vouch" if "vouch" in low else "safedose" if "safedose" in low else ""
            for num in ISSUE_RE.findall(line):
                if product:
                    keys.add(f"issue:{product}:{int(num)}")
            for num in PR_RE.findall(line):
                if product:
                    keys.add(f"pr:{product}:{int(num)}")
    # Dec 4 2026 (Mini Ops, load 65): this scan read about 170k staging files (staging-1204-cloudfill alone has 142k) on
    # every guard and dispatch pass, 64 s of each pass and a filesystem storm. Each first-level entry of a staging*
    # dir is now a cached unit keyed by a cheap signature (max directory mtime, file count, dir count). A unit is
    # rescanned only when that signature changes; unchanged units give the identical ids and titles.
    def _scan_text(text, uids, utitles):
        for match in re.finditer(r"\bT-\d+\b", text):
            uids.add(match.group(0))
        for line in text.splitlines()[:400]:
            norm = normalize(line)
            if len(norm) >= 20:
                utitles.add(norm)

    def _unit_sig(path):
        try:
            st = path.stat()
        except OSError:
            return None
        if not stat_mod.S_ISDIR(st.st_mode):
            return f"f{st.st_mtime_ns}:{st.st_size}"
        mx, nf, nd = st.st_mtime_ns, 0, 1
        stack = [str(path)]
        while stack:
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for e in it:
                        if e.is_dir(follow_symlinks=False):
                            nd += 1
                            try:
                                mx = max(mx, e.stat(follow_symlinks=False).st_mtime_ns)
                            except OSError:
                                pass
                            stack.append(e.path)
                        else:
                            nf += 1
            except OSError:
                continue
        return f"d{mx}:{nf}:{nd}"

    def _unit_scan(path):
        uids: set[str] = set()
        utitles: set[str] = set()
        files = [path] if path.is_file() else [f for f in path.glob("**/*") if f.is_file()]
        for f in files:
            try:
                _scan_text(f.read_text(encoding="utf-8", errors="replace"), uids, utitles)
            except OSError:
                continue
        return sorted(uids), sorted(utitles)

    _scache = Path(queue) / "state" / "used-index-staging.json"
    _units = _load_used_cache(_scache)
    if "units" not in _units or not isinstance(_units.get("units"), dict):
        _units = {"units": {}}
    _cu = _units["units"]
    _seen_units = set()
    _udirty = False
    for sd in sorted(queue.glob("staging*")):
        if not sd.is_dir():
            continue
        try:
            kids = list(sd.iterdir())
        except OSError:
            continue
        for kid in kids:
            k = str(kid)
            _seen_units.add(k)
            sig = _unit_sig(kid)
            if sig is None:
                continue
            prev = _cu.get(k)
            if isinstance(prev, dict) and prev.get("sig") == sig:
                ids.update(prev.get("ids", []))
                titles.update(prev.get("titles", []))
                continue
            uids, utitles = _unit_scan(kid)
            _cu[k] = {"sig": sig, "ids": uids, "titles": utitles}
            ids.update(uids)
            titles.update(utitles)
            _udirty = True
    for k in [k for k in _cu if k not in _seen_units]:
        _cu.pop(k, None)
        _udirty = True
    if _udirty:
        _save_used_cache(_scache, _units)
    for path in list((queue / "next-queue").glob("pending-board-rows-*")):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        _scan_text(text, ids, titles)
    return out
    _sids: set[str] = set()
    _stitles: set[str] = set()
    for path, _mt, _sz in _paths:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for match in re.finditer(r"\bT-\d+\b", text):
            _sids.add(match.group(0))
        for line in text.splitlines()[:400]:
            norm = normalize(line)
            if len(norm) >= 20:
                _stitles.add(norm)
    ids.update(_sids)
    titles.update(_stitles)
    _save_used_cache(_scache, {"sig": _sig, "ids": sorted(_sids), "titles": sorted(_stitles)})
    return out

def _taken(index: dict, slug: str, title: str, extra_keys: list[str] | None = None) -> bool:
    if slug in index["slugs"]:
        return True
    for existing in index["slugs"]:
        if existing == slug or existing.endswith("-" + slug) or f"-{slug}-" in existing:
            return True
    norm = normalize(title)
    if norm and norm in index["titles"]:
        return True
    # Only treat a title as a duplicate when a long existing title is clearly
    # the same work (one contains the other). Never use short fragments.
    if norm and len(norm) >= 40:
        for existing in index["titles"]:
            if len(existing) >= 40 and (norm == existing or norm in existing or existing in norm):
                return True
    for key in extra_keys or []:
        if not key or len(str(key)) < 8:
            continue
        if key in index["keys"] or key in index["slugs"] or key in index["titles"]:
            return True
    return False


def _generate_state_path(queue: Path) -> Path:
    return queue / "dispatch" / "headless-guard-generate.state"


def _cooldown_ok(queue: Path, now: dt.datetime, cooldown_sec: int | None = None) -> tuple[bool, str]:
    cooldown = GENERATE_COOLDOWN_SEC if cooldown_sec is None else cooldown_sec
    path = _generate_state_path(queue)
    if not path.is_file():
        return True, ""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        return True, f"state unreadable: {error}"
    stamp = ""
    for line in raw.splitlines():
        if line.startswith("LAST_GENERATE="):
            stamp = line.split("=", 1)[1].strip()
    if not stamp:
        return True, ""
    try:
        last = dt.datetime.fromisoformat(stamp)
        if last.tzinfo is None:
            last = last.replace(tzinfo=now.tzinfo)
    except ValueError:
        return True, "state timestamp invalid"
    elapsed = (now - last).total_seconds()
    if elapsed < cooldown:
        remaining = int((cooldown - elapsed) / 60)
        return False, f"cooldown {remaining}m left"
    return True, ""


def _write_generate_state(queue: Path, task_ids: list[str], dry_run: bool) -> None:
    if dry_run:
        return
    path = _generate_state_path(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = f"LAST_GENERATE={now_et().isoformat(timespec='seconds')}\nTASKS={','.join(task_ids)}\n"
    tmp = path.with_name(".headless-guard-generate.state.tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(path)


def _gh_json(args: list[str], timeout: int = 45):
    env = dict(os.environ)
    # Never log or print token values; inherit the Mini's existing gh auth.
    try:
        proc = subprocess.run(
            ["gh", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def _issue_candidates(index: dict) -> list[dict]:
    out = []
    for repo, area, product in REPOS:
        issues = _gh_json([
            "issue", "list", "-R", repo, "--state", "open", "--limit", "30",
            "--json", "number,title",
        ])
        # Nov 20 2026 idle fix: an issue that already has an open PR (closing reference, or
        # "#N"/"issue N" in the PR title/body) or a queue folder named <product>-issue-<N> is
        # covered. Generating it again is busy work.
        covered: set[int] = set()
        for pr in _gh_json(["pr", "list", "-R", repo, "--state", "open", "--limit", "60",
                            "--json", "number,title,body,closingIssuesReferences"]) or []:
            for ref in pr.get("closingIssuesReferences") or []:
                try:
                    covered.add(int(ref.get("number")))
                except (TypeError, ValueError):
                    pass
            text = f"{pr.get('title') or ''} {(pr.get('body') or '')[:3000]}"
            for m in re.finditer(r"(?:#|issue[\s-]*)(\d{1,4})\b", text, re.I):
                covered.add(int(m.group(1)))
        for item in issues:
            number = int(item.get("number") or 0)
            title = (item.get("title") or "").strip()
            if not number or not title:
                continue
            if SKIP_ISSUE.search(title):
                continue
            if number in covered:
                continue
            tag = f"{product}-issue-{number}"
            if any((f"-{tag}-" in name.casefold()) or name.casefold().endswith(f"-{tag}") for name in index["slugs"]):
                continue
            key = f"issue:{product}:{number}"
            slug = f"{product}-issue-{number}-{slugify(title, 28)}"
            task_title = f"{area}: fix or implement GitHub issue #{number} ({title})"
            if _taken(index, slug, task_title, [key, f"{product}-issue-{number}"]):
                continue
            out.append({
                "slug": slug,
                "title": task_title,
                "area": area,
                "repo": repo,
                "product": product,
                "kind": "pr",
                "estimate": 30,
                "model": "gpt-6.2-sol",
                "keys": [key],
                "body": (
                    f"Repo {repo}. In a fresh clone under this folder, implement or confirm GitHub issue "
                    f"#{number}: {title}. Keep the diff small, add or update tests, run the repo lint, "
                    f"typecheck, tests and web build (and extension or native build only if this change "
                    f"touches those packages). If the issue is already fixed on main, write pr.tsv status "
                    f"already-done with the commit as evidence and do not open a PR. Otherwise push a "
                    f"branch and open ONE PR with gh pr create using the mandatory PR format "
                    f"(Screenshots, Recordings, What changed, Before / After, Alignment, plus Changelog "
                    f"and Testing when those sections apply); then run "
                    f"`python3 ~/agent-queue/tools/pr_body_check.py` on the PR body. Never use "
                    f"`gh pr merge` or --auto. Do not merge, rebase, close or edit unrelated open PRs"
                    f"{' (including reserved SafeDose PRs #474 #477 #478 #481 #483 #484 #485 #486 #487 #489 #493)' if product == 'safedose' else ''}. "
                    f"No payments, no sends in Rodney's name, no interview prep."
                ),
            })
        prs = _gh_json([
            "pr", "list", "-R", repo, "--state", "open", "--limit", "30",
            "--json", "number,title,statusCheckRollup",
        ])
        for item in prs:
            number = int(item.get("number") or 0)
            title = (item.get("title") or "").strip()
            if not number or not title:
                continue
            if product == "safedose" and number in RESERVED_SAFEDOSE_PRS:
                continue
            if product.lower() in NO_AUTO_MERGE_PRODUCTS or repo.lower() in NO_AUTO_MERGE_REPOS:
                continue
            rollup = item.get("statusCheckRollup") or []
            fails = []
            for check in rollup:
                if not isinstance(check, dict):
                    continue
                conclusion = (check.get("conclusion") or check.get("state") or "").upper()
                if conclusion in {"FAILURE", "FAILED", "ERROR"}:
                    fails.append(check.get("name") or check.get("context") or "check")
            if not fails:
                continue
            try:  # Dec 5 2026 (t2360u): PR fix tickets paused with pr_sweep (config/pr_sweep_gate.json)
                import pr_sweep as _prs
                if not _prs._gate_cfg(Path.home() / "agent-queue").get("fix_staging_enabled"):
                    continue
            except Exception:  # noqa: BLE001
                pass
            key = f"pr:{product}:{number}"
            slug = f"{product}-pr{number}-fix-checks"
            task_title = f"{area}: fix failing checks on PR #{number} ({title})"
            if _taken(index, slug, task_title, [key, f"{product}-pr{number}", f"{product}-pr-{number}-fix"]):
                continue
            fail_list = ", ".join(fails[:8])
            out.append({
                "slug": slug,
                "title": task_title,
                "area": area,
                "repo": repo,
                "product": product,
                "kind": "pr",
                "estimate": 25,
                "model": "gpt-6.2-sol",
                "keys": [key],
                "body": (
                    f"Repo {repo}. PR #{number} currently has failing checks: {fail_list}. "
                    f"In a fresh clone under this folder, check out the PR branch, reproduce the "
                    f"failures, fix them with a small diff and tests, push, and leave the PR open. "
                    f"If you need to edit the PR body, keep the mandatory PR format (Screenshots, "
                    f"Recordings, What changed, Before / After, Alignment, plus Changelog and Testing "
                    f"when those sections apply) and run "
                    f"`python3 ~/agent-queue/tools/pr_body_check.py` on the PR body. Never use "
                    f"`gh pr merge` or --auto. Do not merge, rebase, close or edit unrelated open PRs"
                    f"{' (including reserved SafeDose PRs #474 #477 #478 #481 #483 #484 #485 #486 #487 #489 #493)' if product == 'safedose' else ''}. "
                    f"If checks are already green, write pr.tsv status already-done with the check URLs. "
                    f"No payments, no sends in Rodney's name."
                ),
            })
    return out


def _apply_candidates(index: dict) -> list[dict]:
    sources = [
        (
            "apply-src-yc-workatastartup",
            "Apply: source YC Work at a Startup for US-remote mobile/AI/full-stack roles and submit every clean live role",
            "YC Work at a Startup (workatastartup.com) public role pages",
        ),
        (
            "apply-src-weworkremotely-remoteok",
            "Apply: source We Work Remotely and Remote OK for US-remote mobile/AI/full-stack roles and submit every clean live role",
            "We Work Remotely and Remote OK public listings",
        ),
        (
            "apply-src-security-privacy-careers",
            "Apply: source career pages of US-remote security and privacy companies for mobile/AI/full-stack roles and submit every clean live role",
            "Public career pages and ATS boards of security and privacy companies (not any excluded company)",
        ),
        (
            "apply-src-data-analytics-bi-careers",
            "Apply: source career pages of US-remote data, analytics, and BI companies for mobile/AI/full-stack roles and submit every clean live role",
            "Public career pages and ATS boards of data, analytics, and BI companies (not any excluded company)",
        ),
        (
            "apply-src-healthtech-exclude-active",
            "Apply: source public ATS boards of US-remote health-tech companies excluding all active-interview companies and submit every clean live role",
            "Public ATS boards of health-tech companies. Exclude Company-08, Company-08 Health, Company-01, Company-02, Company-03, Company-04, and every company in playbooks/apply-exclusions.txt plus Rodney's past employers in candidate/base.txt",
        ),
        (
            "apply-src-funding-news-seed-series-c",
            "Apply: source startups that raised Seed to Series C in the last 30 days from funding news, check their careers pages, and apply to clean Senior+ US-remote roles",
            "Funding news from the last 30 days (TechCrunch, Crunchbase News, StrictlyVC, VentureBeat, YC launches) for Seed to Series C startups, then visit each startup's own careers page directly and apply through its official route. Skip roles requiring degree, intro video, home address, or phone number; enforce $170K+ floor, US remote, Senior+.",
        ),
    ]
    out = []
    for slug, title, source in sources:
        if _taken(index, slug, title, [slug, normalize(title)]):
            continue
        excluded = "Company-08, Company-08 Health, Company-01, Company-02, Company-03, Company-04"
        body = (
            f"Source: {source}.\n"
            f"Dedupe before applying: the Jobs Sheet / newest ~/agent-queue/verify/jobs-all*.csv, "
            f"~/T-*/apply.tsv rows marked applied, Gmail receipts since Nov 1, and any screen-apply "
            f"backlog file under ~/agent-queue/handoffs/. Run "
            f"`python3 ~/agent-queue/tools/apply_guard.py \"<company>\" \"<role>\"` before every "
            f"submit (2-per-company cap and exclusion list). Hard exclusions: {excluded}, plus every "
            f"row in ~/agent-queue/playbooks/apply-exclusions.txt, plus every past employer in "
            f"~/agent-queue/candidate/base.txt and resume-verified-1116.pdf. Never contact anyone "
            f"at a past employer.\n"
            f"Headless first: submit with the installed ~/playwright-flows runners when a preflight "
            f"shows no captcha and every required field is covered. A role that needs real Chrome "
            f"(captcha, file picker the runner cannot handle, login) is NOT skipped: append it "
            f"(company, role, url, category, reason, tailored_pdf) to "
            f"~/agent-queue/handoffs/screen-apply-backlog-1120.tsv under flock and record status "
            f"skipped with reason `routed to screen backlog`.\n"
            f"For every submitted role, copy the verified resume and tailor a copy using "
            f"~/agent-queue/playbooks/resume-tailoring.md, lint with resume_lint.py, and upload the "
            f"linted PDF. Use only true facts. FormerCo, Staff Software Engineer, Nov 2025 - Present (per LinkedIn). "
            f"Never mention any business entity.\n"
            f"One outcome: applications from this source only. No interview prep, no purchases, no "
            f"sends in Rodney's name other than the application itself through the official form. "
            f"Write apply.tsv (company, role, url, status, reason, evidence, recorded_at_et) with "
            f"at least 10 rows of applied or skipped (skipped must have a reason). Zero clean roles "
            f"after screening every candidate is SUCCESS with reasons, not BLOCKED."
        )
        out.append({
            "slug": slug,
            "title": title,
            "area": "Jobs",
            "kind": "apply",
            "estimate": 30,
            "model": "gpt-6.1-terra",
            "playbook": "job-sourcing.md",
            "keys": [slug],
            "body": body,
        })
    return out


def _analysis_candidates(index: dict, ignore_recur: bool = False, only_gemini: bool = False,
                         min_gap: int | None = None, rotate: bool = False) -> list[dict]:
    specs = [
        {
            "slug": "vouch-automated-test-regression-sweep",
            "title": "Vouch: run the repo test, lint, typecheck, and web (and extension if present) suites on current main and file a failing-test report or a small fix PR",
            "area": "Vouch",
            "repo": "rodneyg/vouch",
            "kind": "pr",
            "estimate": 25,
            "model": "gpt-6.2-sol",
            "keys": ["vouch-automated-test-regression"],
            "body": (
                "Repo rodneyg/vouch. In a fresh clone under this folder, check out current main and "
                "run the repo lint, typecheck, unit/integration tests, and web build (and extension "
                "build if present). Write evidence/report.tsv (suite, command, result, log, status). "
                "If everything passes, that is SUCCESS with the report. If something fails, make a "
                "small fix, add or update a test, push a branch, and open ONE PR with gh pr create "
                "using the mandatory PR format (Screenshots, Recordings, What changed, Before / After, "
                "Alignment, plus Changelog and Testing when those sections apply); then run "
                "`python3 ~/agent-queue/tools/pr_body_check.py` on the PR body. Never merge. No "
                "payments, no sends."
            ),
        },
        {
            "slug": "safedose-automated-test-regression-sweep",
            "title": "SafeDose: run the repo test, lint, typecheck, and web suites on current main and file a failing-test report or a small fix PR",
            "area": "SafeDose",
            "repo": "rodneyg/SafeDose",
            "kind": "pr",
            "estimate": 25,
            "model": "gpt-6.2-sol",
            "keys": ["safedose-automated-test-regression"],
            "body": (
                "Repo rodneyg/SafeDose. In a fresh clone under this folder, check out current main "
                "and run the repo lint, typecheck, unit/integration tests, and web build. Do not "
                "merge, rebase, close or edit reserved PRs #474 #477 #478 #481 #483 #484 #485 #486 "
                "#487 #489 #493 or release/tag workflow files. Write evidence/report.tsv (suite, "
                "command, result, log, status). If everything passes, that is SUCCESS with the report. "
                "If something fails that is not already covered by a reserved PR, make a small fix, "
                "add or update a test, push a branch, and open ONE PR with gh pr create using the "
                "mandatory PR format (Screenshots, Recordings, What changed, Before / After, Alignment, "
                "plus Changelog and Testing when those sections apply); then run "
                "`python3 ~/agent-queue/tools/pr_body_check.py` on the PR body. Never merge. No payments, no sends."
            ),
        },
        {
            "slug": "screenhawk-automated-test-regression-sweep",
            "title": "ScreenHawk: run the repo test and build suites on the current tree and file a failing-test report or a small fix PR",
            "area": "ScreenHawk",
            "repo": "",
            "kind": "system",
            "estimate": 25,
            "model": "gpt-6.2-sol",
            "keys": ["screenhawk-automated-test-regression"],
            "body": (
                "Find the current ScreenHawk tree (likely ~/product-verify-1120/repos/ScreenHawk or "
                "a worktree under a recent T-13xx ScreenHawk task). Work in a fresh copy or worktree "
                "under this folder, not in another task's live tree. Run the package tests and build. "
                "Write evidence/report.tsv (suite, command, result, log, status). If everything passes, "
                "that is SUCCESS with the report. If something fails and the repo is on GitHub with "
                "push access, open ONE small fix PR with the mandatory PR format and "
                "`python3 ~/agent-queue/tools/pr_body_check.py`. Never merge. Never open Rodney's "
                "everyday Chrome. No payments, no sends, no interview prep."
            ),
        },
        {
            "slug": "jobs-sheet-reply-rate-analysis",
            "title": "Jobs Sheet: compute application-to-reply rates by source, week, and status from the newest export and write a dated TSV report",
            "area": "Jobs",
            "kind": "system",
            "estimate": 20,
            "model": "gpt-6.2-sol",
            "keys": ["jobs-sheet-reply-rate"],
            "body": (
                "Read the newest Jobs export (tools/apply_guard.py jobs_export() or "
                "~/agent-queue/verify/jobs-all*.csv) plus ~/T-*/apply.tsv and Gmail receipt indexes "
                "if present. Compute application-to-reply and application-to-interview rates by "
                "source, week, and status since Nov 1. Write evidence/report.tsv and a short RESULT.md "
                "with the counts. Do not edit the live Jobs Sheet except by staging rows in "
                "pending-jobs-update.tsv if a clearly wrong duplicate status needs a later monitor "
                "apply. No sends, no applications, no interview prep, no purchases."
            ),
        },
        {
            "slug": "sent-ledger-dedupe-audit",
            "title": "Sent ledger: find duplicate or near-duplicate send-ledger and send-queue rows and write a dedupe report without sending anything",
            "area": "System",
            "kind": "system",
            "estimate": 20,
            "model": "gpt-6.2-sol",
            "keys": ["sent-ledger-dedupe"],
            "body": (
                "Audit ~/agent-queue/sent-ledger.tsv and ~/agent-queue/send-queue.tsv for duplicate "
                "or near-duplicate rows (same normalized recipient and subject, or same body hash). "
                "Write evidence/report.tsv (row ids, reason, recommended action) and do not send, "
                "edit, or delete live ledger rows. If a safe cleanup is obvious, stage a patch file "
                "under this folder for a later review. Never call send_queue.py in a send mode. No "
                "purchases, no interview prep, no messages in Rodney's name."
            ),
        },
        {
            "slug": "headless-public-scout-1120",
            "title": "Headless public scouting sweep: collect new Vouch, SafeDose, and ScreenHawk distribution or fix opportunities from public sources into a TSV, no sends",
            "area": "Launch",
            "kind": "system",
            "estimate": 25,
            "model": "gpt-6.2-sol",
            "keys": ["opportunity-sweep", "headless-public-scout"],
            "body": (
                "Headless-only scouting. Do not run ~/agent-queue/tools/launch_opportunity_sweep.sh "
                "(that script starts a screen job). Use the checklist in "
                "~/agent-queue/playbooks/opportunity-sweep.md and ~/agent-queue/templates/opportunity-sweep "
                "as a source list, but gather data with curl, gh, public APIs, or a throwaway "
                "Playwright profile only. Cover public sources for Vouch, SafeDose, and ScreenHawk "
                "(GitHub issues/PRs, public changelogs, HN/GitHub search as allowed). Write "
                "evidence/opportunities.tsv (source, item, url, why it matters, suggested next headless "
                "task, already_covered). Do not post, comment, email, or send anything in Rodney's "
                "name. No purchases, no interview prep, no filler write-up beyond the TSV and RESULT.md."
            ),
        },
    ]
    # Nov 20 2026 3:30 PM ET: standing sources that never run dry. Each recurs on its own
    # interval (recur_hours) so the generator always has real, verifiable headless work.
    repos = [("vouch", "Vouch", "rodneyg/vouch"), ("safedose", "SafeDose", "rodneyg/SafeDose"),
             ("templetoss", "TempleToss", "rodneyg/TempleToss"), ("screenhawk", "ScreenHawk", "rodneyg/ScreenHawk"),
             ("phantom", "Phantom", "rodneyg/Phantom")]
    try:  # Nov 20 2026 6:56 PM ET: every product in products.tsv joins the recurring loop
        import products_registry
        have = {r[2].lower() for r in repos}
        for rrepo, rarea, rprod in products_registry.repo_tuples():
            if rrepo.lower() not in have:
                have.add(rrepo.lower())
                repos.append((rprod, rarea, rrepo))
        specs.extend(products_registry.standing_specs())
    except Exception as exc:  # never let the registry break dispatch
        pass
    specs.append({
        "slug": "prod-smoke-all-products",
        "title": "Production smoke: run tools/prod_smoke.sh against live SafeDose, Vouch, ScreenHawk, TempleToss and Phantom URLs and fix or report each failure",
        "area": "System", "repo": "", "kind": "system", "estimate": 15, "model": "gpt-6.2-sol",
        "recur_hours": 6, "keys": ["prod-smoke-all-products"],
        "body": (
            "Run `bash ~/agent-queue/tools/prod_smoke.sh > evidence/report.tsv`. For every FAIL row, re-run "
            "that check with curl to confirm it is real, find the cause, and if the fix is small open ONE PR "
            "in the rodneyg/* repo (mandatory PR format, pr_body_check.py, never merge). If only Rodney can "
            "fix it (account or DNS), add a row only through python3 ~/agent-queue/tools/needs_rodney_guard.py append, with the exact setting (the guard will reject asks that do not need him). "
            "Report counts in RESULT.md. No deploys, no sends."
        ),
    })
    for key, area, repo in repos:
        specs.append({
            "slug": f"{key}-open-pr-ci-triage",
            "title": f"{area}: triage open PRs, find any with failing checks or conflicts, and fix the ones that are small",
            "area": area, "repo": repo, "kind": "pr", "estimate": 25, "model": "gpt-6.2-sol",
            "recur_hours": 24, "keys": [f"{key}-open-pr-ci-triage"],  # Dec 4 2026 triage: 8h recurrence produced 46 empty-evidence FAILs in 24h
            "body": (
                f"Run `gh pr list -R {repo} --state open --json number,title,mergeable,statusCheckRollup,headRefName` "
                "and write evidence/report.tsv (pr, state, failing_checks, conflict yes/no, action). For each PR "
                "that is failing or conflicting and whose fix is small, check out the branch in a fresh clone, "
                "fix it (rebase on main, remove task artifacts, fix the test), run the repo tests, and push to the "
                "same branch. Skip reserved SafeDose PRs #474 #477 #478 #481 #483 #484 #485 #486 #487 #489 #493 "
                "and anything another running task already names (check ~/T-*/TASK.md for the PR number first). "
                "evidence/report.tsv must always hold a header plus at least one data row; when no PR is failing or open write the row "
                "`none<TAB>no failing or conflicting PRs<TAB>open_count=<N from gh pr list><TAB>checked_at=<ET time>` (an empty or header-only report fails the proof gate). "
                "If nothing is failing, that is SUCCESS with the report. Never merge or close a PR. Every PR you "
                "touch needs the mandatory 5-part body and must pass `python3 ~/agent-queue/tools/pr_body_check.py`."
            ),
        })
        specs.append({
            "slug": f"{key}-changelog-and-docs-drift",
            "title": f"{area}: compare merged PRs since the last changelog entry with the changelog and README, and open one PR for the missing entries",
            "area": area, "repo": repo, "kind": "pr", "estimate": 20, "model": "gpt-6.2-sol",
            "recur_hours": 24, "keys": [f"{key}-changelog-and-docs-drift"],
            "body": (
                f"In a fresh clone of {repo}, list PRs merged since the newest changelog entry (gh pr list --state merged). "
                "Write evidence/report.tsv (pr, in_changelog yes/no, user_visible yes/no). Add changelog lines for "
                "user-visible merged PRs that are missing, and fix any README claim that no longer matches main. "
                "Use ~/agent-queue/playbooks/automatic-changelogs.md. If nothing is missing, SUCCESS with the report. "
                "Open at most ONE PR with the mandatory 5-part body. Never merge."
            ),
        })
    # Nov 20 2026 3:15 PM ET idle fix: these are RECURRING sources. The old check
    # (_taken on slug/title/keys across all history) retired each one forever after
    # its first run, so by mid-afternoon the generator had zero candidates and the
    # Mini sat at live=0 with IDLE-ALERT. Now each source recurs once its last run
    # (any folder with the base slug) is older than RECUR_HOURS.
    out = []
    stamp = now_et().strftime("%m%d-%H%M")
    specs.extend(_gemini_specs())
    running = _running_bases() if ignore_recur else set()
    ranked = []
    for spec in specs:
        is_gem = spec.get("lane") == "gemini"
        if is_gem != only_gemini:
            continue
        base = _base_slug(spec["slug"])
        # Standing-source dedupe (Nov 20 5:59 PM ET) always applies, including
        # ignore_recur / min_gap=0 fallback. Those paths used to restage the same
        # ScreenHawk and Gemini jobs every few minutes.
        if any(base in name for name in running):
            continue
        if rotate:
            # Nov 21 2026 4:15 PM ET idle fix: every source ran in the morning burst and sat inside its
            # 8-24h window, so all tiers returned 0 and the lane idled at live=0 all afternoon. Tier 3
            # (a genuinely different rotating-focus job) only needs TIER3_MIN_GAP_HOURS since the last run;
            # open/running and same-SHA dedupe still apply, so no minutes-apart churn.
            spec = dict(spec, tier3_gap_hours=TIER3_MIN_GAP_HOURS)
        why = standing_should_skip(spec)
        if why:
            continue
        spec = dict(spec)
        spec["slug"] = f"{base}-{stamp}"
        if rotate:
            # Tier 3 (last resort, 3:59 PM ET): parameterize so the same source is a genuinely different job each time.
            n = _prior_runs(base)
            focus = ROTATING_FOCI[n % len(ROTATING_FOCI)]
            spec["body"] = spec["body"].rstrip() + f"\n\nRotating focus for this run (run #{n + 1}): {focus} Record the focus you used in RESULT.md."
            spec["title"] = spec["title"] + f" [focus {n % len(ROTATING_FOCI) + 1}]"
        ranked.append((_last_run_mtime(base) if ignore_recur else 0.0, spec))
    if ignore_recur:
        ranked.sort(key=lambda pair: pair[0])  # oldest-run first
    out = [spec for _, spec in ranked]
    return out



def _base_slug(slug: str) -> str:
    s = slug or ""
    s = re.sub(r"-\d{4}-\d{4}$", "", s)
    s = re.sub(r"-\d{4}$", "", s)
    return s


def _iter_standing_folders(base_slug: str):
    """Folders whose name is T-<id>-<base> or T-<id>-<base>-<stamp>."""
    queue = _QUEUE_ROOT
    roots = [HOME_ROOT, queue / "ready", queue / "next-queue",
             queue / "parked", queue / "held", queue / "completed"]
    seen: set[str] = set()
    for root in roots:
        if root is None:
            continue
        try:
            for pat in (f"T-*-{base_slug}", f"T-*-{base_slug}-*"):
                for path in root.glob(pat):
                    key = str(path)
                    if key in seen or not path.is_dir():
                        continue
                    # Require the base to start at a hyphen after the id, not a prefix of another base.
                    rest = path.name.split("-", 2)[-1] if path.name.count("-") >= 2 else path.name
                    rest_base = _base_slug(rest)
                    if rest_base != base_slug and not rest.startswith(base_slug + "-"):
                        continue
                    if rest_base != base_slug and rest != base_slug:
                        # T-1-foo-bar should not match base foo
                        if not (rest == base_slug or rest.startswith(base_slug + "-")):
                            continue
                    seen.add(key)
                    yield path
        except OSError:
            continue


def _ticket_sha(folder: Path) -> str | None:
    for name in ("COVERED_SHA", "REPO_SHA", "SHA"):
        path = folder / name
        if not path.is_file():
            continue
        try:
            raw = path.read_text(encoding="utf-8", errors="replace").strip().split()[0]
        except OSError:
            continue
        if re.fullmatch(r"[0-9a-f]{7,40}", raw, re.I):
            return raw.lower()
    return None


def _latest_standing(base_slug: str) -> Path | None:
    newest_path = None
    newest = 0.0
    for path in _iter_standing_folders(base_slug):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime >= newest:
            newest = mtime
            newest_path = path
    return newest_path


def _ticket_result_status(path: Path) -> str:
    """Uppercase STATUS word from RESULT.md, or empty if missing/unreadable."""
    try:
        first = (path / "RESULT.md").read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return ""
    m = re.match(r"^STATUS:\s*(\w+)", first, re.I)
    return (m.group(1) if m else first).upper()


def _attempt_pending(path: Path) -> bool:
    """True when this ticket still has a planned or in-progress attempt."""
    try:
        stage = (path / "STAGE").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        stage = ""
    if stage.startswith("READY_ATTEMPT") or stage in {"RUNNING", "CLAIMED", "LAUNCHED"}:
        return True
    aj = path / "attempts.json"
    if not aj.is_file():
        return False
    try:
        data = json.loads(aj.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError, TypeError):
        return False
    state = str(data.get("state") or "")
    if state.startswith("READY_ATTEMPT") or state in {"RUNNING", "CLAIMED"}:
        return True
    try:
        nxt = int(data.get("next_attempt") or 0)
        mx = int(data.get("max_attempts") or 3)
    except (TypeError, ValueError):
        return False
    return bool(nxt and 0 < nxt <= mx and state.upper() not in {"DONE", "EXHAUSTED", "SUCCESS", "HOLD", "FAILED_EXHAUSTED"})


def _standing_open(base_slug: str) -> bool:
    """True if a ticket for this standing source is already queued, retrying, or running.

    Dec 4 2026: a failed attempt often leaves RESULT.md on a $HOME (or ready/)
    folder while the next attempt is still planned. Skipping any folder that
    had RESULT.md treated those as finished, so the gemini tier-3 fallback
    re-seeded the same goals (safedose/phantom/templetoss gap maps and PR
    reviews) every TIER3_MIN_GAP_HOURS. A ticket in ready/, next-queue,
    parked/ or held/ is always open. A home ticket is open if a next attempt
    is planned, or if it has no successful RESULT and is recent (8h).
    """
    queue = _QUEUE_ROOT
    queued = {queue / "ready", queue / "next-queue", queue / "parked", queue / "held"}
    now = time.time()
    # Live pids in any lane.
    for lane in ("headless", "gemini", "cloud", "claude"):
        root = queue / lane
        if not root.is_dir():
            continue
        try:
            for pidf in list(root.glob(f"T-*-{base_slug}.pid")) + list(root.glob(f"T-*-{base_slug}-*.pid")):
                try:
                    pid = int(pidf.read_text().strip())
                    os.kill(pid, 0)
                    return True
                except (OSError, ValueError):
                    continue
        except OSError:
            continue
    for path in _iter_standing_folders(base_slug):
        try:
            parent = path.parent
        except OSError:
            continue
        if parent in queued:
            return True
        if parent != HOME_ROOT:
            continue
        if _attempt_pending(path):
            return True
        status = _ticket_result_status(path)
        if status == "SUCCESS":
            continue
        try:
            age = now - path.stat().st_mtime
        except OSError:
            continue
        if age <= 8 * 3600:
            return True
    return False


def standing_should_skip(spec: dict, current_sha: str | None = None) -> str:
    """Skip a standing source that is already open, inside its repeat interval, or covered at the same SHA.

    Rodney Nov 20 2026 5:59 PM ET: the generator was minting duplicate ScreenHawk
    (and other) standing jobs every few minutes. Dedup is by repo + job type, for
    every lane, not only gemini. A new ticket is allowed only when the last one
    has left the queue and either the repeat interval has passed or main SHA changed.
    """
    base = _base_slug(spec.get("slug", ""))
    if not base:
        return ""
    hours = int(spec.get("recur_hours", RECUR_HOURS) or RECUR_HOURS)
    if spec.get("tier3_gap_hours"):
        # Tier 3 (empty lane, rotating focus) uses a short gap instead of the 8-24h repeat window.
        hours = min(hours, int(spec["tier3_gap_hours"]))
    if _standing_open(base):
        return f"standing source {base} already open or running"
    latest = _latest_standing(base)
    last_sha = _ticket_sha(latest) if latest is not None else None
    cur = (current_sha or spec.get("sha") or "").lower() or None
    if last_sha and cur and last_sha == cur:
        return f"standing source {base} already covered SHA {cur[:8]}"
    if _recent_run(base, hours):
        if last_sha and cur and last_sha != cur:
            return ""
        return f"standing source {base} ran within {hours}h"
    return ""

RECUR_HOURS = 12
TIER3_MIN_GAP_HOURS = 2  # Nov 21 2026: tier-3 rotating-focus restage gap (lane-empty fallback only)


def _last_run_mtime(base_slug: str) -> float:
    """Newest mtime of any ticket folder carrying this base slug (0 if never run)."""
    queue = _QUEUE_ROOT
    # next-queue/dropped is excluded: a ticket that failed lint or prefetch never ran, so it must not block its source.
    roots = [HOME_ROOT, queue / "ready", queue / "next-queue",
             queue / "parked", queue / "held", queue / "completed"]
    newest = 0.0
    for root in roots:
        try:
            for path in root.glob(f"T-*-{base_slug}*"):
                try:
                    newest = max(newest, path.stat().st_mtime)
                except OSError:
                    continue
        except OSError:
            continue
    return newest


def _recent_run(base_slug: str, hours: int = RECUR_HOURS) -> bool:
    return _last_run_mtime(base_slug) >= time.time() - hours * 3600


ROTATING_FOCI = (
    "start with the least recently modified source files and the code paths nobody has touched in months.",
    "concentrate on error handling, empty states and failure paths.",
    "concentrate on input validation and anything that handles user or network input.",
    "concentrate on accessibility and mobile behavior (labels, focus order, touch targets, small screens).",
    "check every claim in the README, docs and changelog against what the code actually does.",
    "check dependencies and scripts: outdated or vulnerable packages (report only, install nothing new), dead scripts, broken npm commands.",
    "look for flaky or slow tests and for tests that assert nothing meaningful.",
    "look at performance and bundle size: the heaviest imports, repeated work, large assets.",
)


def _prior_runs(base_slug: str) -> int:
    queue = _QUEUE_ROOT
    n = 0
    for root in (HOME_ROOT, queue / "ready", queue / "completed", queue / "parked", queue / "held"):
        try:
            n += sum(1 for _ in root.glob(f"T-*-{base_slug}*"))
        except OSError:
            pass
    return n


def _running_bases() -> set[str]:
    """Names of tickets with a live pid file (headless or gemini), to avoid concurrent duplicates."""
    names: set[str] = set()
    for sub in ("headless", "gemini", "claude"):
        root = _QUEUE_ROOT / sub
        try:
            for path in root.glob("*.pid"):
                pid = firstline(path)
                if pid.isdecimal() and int(pid) > 1:
                    try:
                        os.kill(int(pid), 0)
                        names.add(path.stem)
                    except PermissionError:
                        names.add(path.stem)
                    except OSError:
                        pass
        except OSError:
            continue
    return names


def _rules(tid: str) -> str:
    return (
        f"## Rules\n"
        f"- Board row: {tid} on the Agent Task Board (Sheet {BOARD}, tab Tasks). Use only this ID. "
        f"Stage Board updates in pending-board-update.tsv (header `task_id\tsheet\ttab\trow_or_key\t"
        f"field\tvalue\trecorded_at_et`, sheet=board, one field per line: Status In progress at start, "
        f"then Status, Done at (ET), Result). Jobs Sheet edits go to pending-jobs-update.tsv the same "
        f"way (sheet=jobs). Staging is the normal path and is NEVER a reason for BLOCKED.\n"
        f"- Read ~/agent-queue/TASK_RULES.md (especially \"Completion correctness\" and \"Never send "
        f"an email twice\") and ~/agent-queue/LESSONS.md first. Keep CHECKPOINT.md current with ET "
        f"times. Steps must be safe to retry: check CHECKPOINT.md and the live state before any submit "
        f"or send so nothing happens twice.\n"
        f"- Lane: headless (no real mouse or keyboard, never open Google Chrome.app or Rodney's "
        f"profile). Public pages via curl, public APIs, or a throwaway Playwright profile "
        f"(~/agent-queue/tools/bp_browser.mjs withIsolatedBrowser). Gmail via the Codex Gmail plugin tools (codex_apps gmail.*, for example gmail.search_email_ids; they are loaded in headless runs, look them up with tool search). MetaMCP has NO Gmail tools, never route Gmail through it. A send, draft in Rodney's name, or reply still needs this TASK.md to authorize it.\n"
        f"- Isolation: work in this task folder and a mktemp dir under it. Allowed shared writes: "
        f"~/agent-queue/apply-locks/, new ~/agent-queue/resumes/<company>-<role-slug>/ folders, "
        f"~/playwright-flows/runs/, locked appends to queue TSVs/logs (send-queue.tsv and "
        f"sent-ledger.tsv only through send_queue.py; needs-rodney.tsv only through tools/needs_rodney_guard.py), and any NEW file "
        f"this TASK.md names.\n"
        f"- Writing: plain, short, no em dashes or en dashes, no buzzwords. Never print secrets. No "
        f"payments or purchases (record the price and add a purchase-decision row only through "
        f"python3 ~/agent-queue/tools/needs_rodney_guard.py append). No git pushes, PRs or deploys "
        f"unless this TASK.md says so. No interview prep, no "
        f"write-ups beyond the outputs named here. No sends in Rodney's name unless this TASK.md is "
        f"an application form submit through the official ATS.\n"
        f"- Needs Rodney gate: before asking Rodney or writing needs-rodney.tsv, a Board Blocker / "
        f"needs Rodney field, or an Open Items row for him, run python3 ~/agent-queue/tools/"
        f"needs_rodney_guard.py classify. Allowed asks go only through needs_rodney_guard.py append. "
        f"If rejected, take the default. A RESULT or report meant for him must include a shareable "
        f"https link (Google Doc, Sheet, PR, or live URL), not only a local file path; publish first "
        f"and log the link on the Board and the Distribution Log. See TASK_RULES.md and "
        f"tools/NEEDS_RODNEY_GATE.md.\n"
        f"- A blocker is a hypothesis: verify it, try at least five materially different approaches "
        f"(including another agent), log each in ATTEMPTS.md, then move on. A passkey, 2FA, or CAPTCHA "
        f"is escalated immediately. See TASK_RULES.md Collective agent capability (capability map, "
        f"chaining, monthly retest of stale scores). Zero clean items after screening every candidate "
        f"is SUCCESS with reasons, not BLOCKED.\n"
        f"- Finish: RESULT.md first line exactly `STATUS: SUCCESS`, `STATUS: BLOCKED` or "
        f"`STATUS: FAILED`, then counts, `## ATTEMPTS`, evidence paths, and a section headed exactly "
        f"`## How we verified` naming at least two independent checks. Append one Run log line to the "
        f"matching playbook if one was used. Do not end your turn before RESULT.md exists.\n"
    )


def _verify_script(kind: str) -> str:
    sys.path.insert(0, str(TOOLS_DIR))
    import seed_next_queue as seed  # noqa: WPS433
    if kind == "apply":
        return seed.verify_apply()
    if kind == "pr":
        return seed.verify_pr()
    return seed.verify_system()


def _stage_task(queue: Path, spec: dict, number: int, log, dry_run: bool) -> Path | None:
    tid = f"T-{number}"
    slug = spec["slug"]
    folder = queue / "next-queue" / f"{tid}-{slug}"
    if folder.exists():
        log(tid, "headless-guard-generate-skip", f"folder exists: {folder.name}")
        return None
    if dry_run:
        log(tid, "headless-guard-generate-dry", f"{folder.name}: {spec['title']}")
        return folder
    folder.mkdir(parents=True)
    (folder / "evidence").mkdir(exist_ok=True)
    approved_at = stamp_approved()
    title = spec["title"]
    lane = spec.get("lane", "headless")
    body = spec["body"].rstrip() + "\n\n" + (_gemini_rules(tid) if lane == "gemini" else _rules(tid))
    try:  # 1125-2118: PR tickets must carry the mandatory PR format line or stage_lint refuses them forever
        import pr_body_check as _pbc
        body = _pbc.ensure_format_line(body)
    except Exception:  # noqa: BLE001
        pass
    write_text(
        folder / "TASK.md",
        f"# {tid} {title}\n\nBoard row: {tid} on the Agent Task Board (Sheet {BOARD}, tab Tasks).\n\n{body}",
    )
    write_text(
        folder / "APPROVED",
        f"Approved by: {APPROVED_BY}\nApproved at: {approved_at}\nBoard row: {tid}\n",
    )
    try:  # grok_budget provenance (t1098u): Mini generator vs Grok-staged
        import grok_budget as _gbp
        _gbp.stamp_provenance(folder, 'headless_guard.py')
    except Exception:  # noqa: BLE001
        pass
    write_text(folder / "LANE", lane + "\n")
    write_text(folder / "ESTIMATE_MIN", str(spec.get("estimate", 25)) + "\n")
    if lane == "gemini":
        write_text(folder / "TIMEOUT_MIN", str(spec.get("timeout", 30)) + "\n")
    else:
        write_text(folder / "EFFORT", "medium\n")
        write_text(folder / "MODEL", spec.get("model", "gpt-6.2-sol") + "\n")
    if spec.get("playbook"):
        write_text(folder / "PLAYBOOK", spec["playbook"] + "\n")
    if spec.get("repo") and lane != "gemini":  # macOS is case-insensitive: a REPO file collides with the ./repo clone
        write_text(folder / "REPO", spec["repo"] + "\n")
    if spec.get("value"):
        write_text(folder / "VALUE", str(spec["value"]).strip()[:1].upper() + "\n")
    try:  # MO-16: every generated ticket carries VALUE A-D so stage_lint never drops it
        import value_tier as _vt
        _vt.ensure_value_file(folder, spec)
    except Exception:  # noqa: BLE001
        write_text(folder / "VALUE", "C\n") if not (folder / "VALUE").is_file() else None
    if spec.get("score") is not None:
        write_text(folder / "SCORE", f"{spec['score']}\n")
    _verify = spec["verify"] if spec.get("verify") else _verify_script(spec.get("kind", "system"))
    write_text(folder / "VERIFY.sh", _verify, executable=True)
    write_text(folder / "VERIFY.sh.sealed", _verify)
    if lane == "gemini" and spec.get("prefetch") and CLONE_REPOS:
        # MO-16: lint BEFORE the repo prefetch. On Nov 28 about 3,900 lint-failed tickets each kept a ~69 MB
        # prefetched clone in next-queue/dropped (42 GB), which filled the disk. A ticket that fails lint
        # must never cost a clone.
        try:
            sys.path.insert(0, str(queue / "tools"))
            import stage_lint as _sl_pre
            _pre = [i for i in _sl_pre.lint(folder, queue) if "CHECKPOINT" not in i]
        except Exception:  # noqa: BLE001
            _pre = []
        if _pre:
            log(tid, "headless-guard-generate-lint", f"{folder.name}: {'; '.join(_pre)} (before prefetch; no clone made)")
            dest = queue / "next-queue" / "dropped" / folder.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                folder.rename(dest)
            except OSError:
                pass
            return None
        try:
            spec["prefetch"](folder, spec)
        except Exception as error:  # noqa: BLE001
            log(tid, "headless-guard-generate-prefetch-failed", f"{folder.name}: {type(error).__name__}: {error}")
            dest = queue / "next-queue" / "dropped" / folder.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                folder.rename(dest)
            except OSError:
                pass
            return None
    write_text(
        folder / "CHECKPOINT.md",
        f"{stamp_et()} staged by headless_guard.py to fill a headless-eligible ready gap\n",
    )
    sys.path.insert(0, str(queue / "tools"))
    import stage_lint  # noqa: WPS433
    issues = stage_lint.lint(folder, queue)
    if issues:
        log(tid, "headless-guard-generate-lint", f"{folder.name}: {'; '.join(issues)}")
        dest = queue / "next-queue" / "dropped" / folder.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            folder.rename(dest)
        except OSError:
            pass
        return None
    log(tid, "headless-guard-generated", folder.name)
    return folder


def _write_board_rows(queue: Path, rows: list[dict], dry_run: bool) -> Path | None:
    if not rows or dry_run:
        return None
    nxt = queue / "next-queue"
    nxt.mkdir(parents=True, exist_ok=True)
    stamp = now_et().strftime("%Y%m%d-%H%M")
    tsv_path = nxt / f"pending-board-rows-{stamp}-headless-guard.tsv"
    json_path = nxt / f"pending-board-rows-{stamp}-headless-guard.json"
    header = [
        "ID", "Linear ID", "Title", "Description / acceptance criteria",
        "Product/Area", "Status", "Agent", "Sent to agent", "Done at", "Turnaround",
    ]
    sent = stamp_et()
    records = []
    for row in rows:
        records.append([
            row["id"],
            "",
            row["title"],
            f"See TASK.md in ready/{row['folder']}",
            row.get("area", "System"),
            "Ready",
            f"Codex headless ({row.get('model', 'gpt-6.2-sol')})",
            sent,
            "",
            "",
        ])
    with tsv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow(header)
        writer.writerows(records)
    json_path.write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")
    return tsv_path


def _alloc(count: int) -> list[int]:
    sys.path.insert(0, str(TOOLS_DIR))
    from task_ids import allocate_task_ids  # noqa: WPS433
    return allocate_task_ids(count)


def _stage_specs(queue: Path, candidates: list[dict], want: int, log, dry_run: bool, record_state: bool = True) -> list[str]:
    if want <= 0 or not candidates:
        return []
    try:  # Nov 26 2026 review: drop discovery specs whose pathway backlog exceeds 2 business days of execution
        import supply_gate as _sg
        kept = []
        for spec in candidates:
            _closed, _why = _sg.closed_for(queue, spec.get("slug") or spec.get("title") or "")
            if _closed:
                if not dry_run:
                    _sg.log_skip(queue, "headless-guard", spec.get("slug", ""), _why)
                continue
            kept.append(spec)
        candidates = kept
        if not candidates:
            return []
    except Exception:  # noqa: BLE001
        pass
    numbers = _alloc(min(GENERATE_CAP, len(candidates)))
    staged = []
    board_rows = []
    used_extra: set[str] = set()
    ni = 0
    for spec in candidates:
        if len(staged) >= want:
            break
        if any(k in used_extra for k in spec.get("keys", [])):
            continue
        if ni >= len(numbers):
            break
        number = numbers[ni]
        ni += 1
        folder = _stage_task(queue, spec, number, log, dry_run)
        if folder is None:
            continue
        tid = f"T-{number}"
        staged.append(tid)
        board_rows.append({
            "id": tid,
            "title": spec["title"],
            "folder": folder.name,
            "area": spec.get("area", "System"),
            "model": spec.get("model", "gpt-6.2-sol"),
        })
        used_extra.update(spec.get("keys", []))
    if staged:
        _write_board_rows(queue, board_rows, dry_run)
        if record_state:  # gemini staging must not start the headless generate cooldown
            _write_generate_state(queue, staged, dry_run)
    return staged



def _decline_verify(output_rel: str = "evidence/report.tsv", min_rows: int = 2) -> str:
    return (
        "#!/bin/bash\nset -euo pipefail\ncd \"$(dirname \"$0\")\"\n"
        "test -f RESULT.md\n"
        "head -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$'\n"
        "grep -Fxq '## How we verified' RESULT.md\n"
        "if ! head -1 RESULT.md | grep -q '^STATUS: SUCCESS$'; then echo \"NOT-COMPLETED\"; exit 1; fi\n"
        f"test -s {output_rel}\n"
        f"test $(wc -l < {output_rel}) -ge {min_rows}\n"
        "python3 - <<'VPY'\nfrom pathlib import Path\n"
        "for p in ('RESULT.md', " + repr(output_rel) + " ):\n"
        "    t = Path(p).read_text(errors='ignore')\n"
        "    assert '\\u2014' not in t and '\\u2013' not in t, p + ' contains dash'\n"
        "VPY\necho PASS\n"
    )


def _supply_decline_candidates(queue: Path, index: dict, snap: dict, want: int = 6, now: dt.datetime | None = None, home: Path | None = None) -> list[dict]:
    """Tier-4 supply-decline fallback: generate productive economic alternative work before Codex workers go idle."""
    now = now or now_et()
    day = now.strftime("%m%d")
    stamp = now.strftime("%m%d-%H%M")
    open_names = []
    roots = [queue / "ready", queue / "next-queue"]
    live_q = (Path.home() / "agent-queue").resolve()
    if home is not None:
        roots.append(Path(home))
    elif queue.resolve() == live_q:
        roots.append(Path.home())
    now_ts = now.timestamp()
    for p in roots:
        if not p.is_dir():
            continue
        is_home = (home is not None and p.resolve() == Path(home).resolve()) or (home is None and p.resolve() == Path.home().resolve())
        for d in p.iterdir():
            if not d.is_dir():
                continue
            if (d / "RESULT.md").is_file() or (d / "HOLD").exists() or (d / "CANCELLED.md").exists():
                continue
            if is_home:
                try:
                    if now_ts - d.stat().st_mtime > 8 * 3600:
                        continue
                except OSError:
                    continue
            open_names.append(d.name)
    templates = [
        {
            "base": "econ-decline-funding-news-careers",
            "decline_kind": "funding-news-careers",
            "title": "Supply-decline fallback: funding-news Seed-Series C (last 30d) to careers-page US-remote Senior+ sourcing",
            "area": "Jobs",
            "model": "gpt-6.2-sol",
            "kind": "system",
            "category": "analysis",
            "estimate": 25,
            "verify_rel": "evidence/roles.tsv",
            "body": (
                "Goal: scan public funding news from the last 30 days (TechCrunch, Crunchbase News, StrictlyVC, VentureBeat, YC launches) "
                "for startups that raised Seed to Series C, visit each startup's own careers page directly, and write evidence/roles.tsv "
                "(header: company, title, location, url, funding_round, funding_date, pay_floor, degree_required, notes). "
                "Criteria: no degree required, $170K+ floor when listed, US remote, Senior or above, no intro video, no required home address. "
                "Never include Company-01, Company-02, Company-03, Company-04, Company-05, Company-06, Company-07, Company-08, Company-09 Studios, Company-11, FormerCo, PartnerCo, Person-01, Person-02. "
                "Do NOT submit applications from here; discovery and careers-page verification only."
            ),
        },
        {
            "base": "econ-decline-qualified-lead-discovery",
            "decline_kind": "qualified-lead-discovery",
            "title": "Supply-decline fallback: discover and qualify 10 fresh consulting buyer leads",
            "area": "Income",
            "model": "gpt-6.2-sol",
            "kind": "system",
            "category": "analysis",
            "estimate": 25,
            "verify_rel": "evidence/leads.tsv",
            "body": (
                "Goal: discover and qualify 10 fresh consulting/product buyer leads from public sources "
                "(GitHub sponsors/issues, HN Ask/Who's Hiring, Product Hunt launches, public engineering blogs). "
                "Output evidence/leads.tsv (header: company, url, buyer_need, fit_score, public_email, evidence_url). "
                "Verify every URL and public email directly; never guess or invent emails. "
                "Exclude FormerCo, PartnerCo, Person-01, Person-02, Company-01, Company-02, Company-03, Company-04, Company-05, Company-06, Company-07, Company-08, Company-11. "
                "Do NOT send outreach, do NOT post publicly, do NOT spend money."
            ),
        },
        {
            "base": "econ-decline-qualifying-job-discovery",
            "decline_kind": "qualifying-job-discovery",
            "title": "Supply-decline fallback: discover fresh US-remote Senior+ roles ($170K+, no degree/address/phone/video)",
            "area": "Jobs",
            "model": "gpt-6.2-sol",
            "kind": "system",
            "category": "analysis",
            "estimate": 25,
            "verify_rel": "evidence/roles.tsv",
            "body": (
                "Goal: probe fresh public ATS boards (Greenhouse, Lever, Workable, Rippling, Teamtailor) and write evidence/roles.tsv "
                "(header: company, title, location, url, pay_floor, degree_required, notes). "
                "Criteria: no degree required, $170K+ floor, US remote, Senior or above, no intro video, no required home address. "
                "Never include Company-01, Company-02, Company-03, Company-04, Company-05, Company-06, Company-07, Company-08, Company-11, FormerCo, PartnerCo, Person-01, Person-02. "
                "Do NOT submit applications from here; discovery and qualification only."
            ),
        },
        {
            "base": "econ-decline-conversion-analysis",
            "decline_kind": "conversion-analysis",
            "title": "Supply-decline fallback: analyze job apply blockers and outreach conversion bottlenecks",
            "area": "Income",
            "model": "gpt-6.2-sol",
            "kind": "system",
            "category": "analysis",
            "estimate": 20,
            "verify_rel": "evidence/conversion.tsv",
            "body": (
                "Goal: inspect ~/agent-queue/handoffs/form-blockers.tsv, ~/agent-queue/sent-ledger.tsv, ~/agent-queue/state/offered_slots.tsv, "
                "and recent ~/T-*/apply.tsv results to identify top conversion bottlenecks and skip causes. "
                "Write evidence/conversion.tsv (header: funnel, bottleneck, count, root_cause, recommended_fix) with concrete, verified counts. "
                "Do NOT send messages, do NOT post, do NOT touch everyday Chrome."
            ),
        },
        {
            "base": "econ-decline-product-verify-vouch",
            "decline_kind": "product-improve-verify",
            "title": "Supply-decline fallback: Vouch product verification, test hardening, and UX polish PR",
            "area": "Vouch",
            "model": "gpt-6.2-sol",
            "kind": "pr",
            "category": "code",
            "estimate": 25,
            "verify_rel": "evidence/report.tsv",
            "body": (
                "Goal: clone rodneyg/vouch, run full build and test suite, inspect for failing checks, UX friction, or missing regression tests, "
                "and open one small focused PR (mandatory 5-part PR format, never merge) plus write evidence/report.tsv (header: check, status, detail). "
                "Do NOT promote publicly, do NOT spend money."
            ),
        },
        {
            "base": "econ-decline-product-verify-safedose",
            "decline_kind": "product-improve-verify",
            "title": "Supply-decline fallback: SafeDose product verification and test coverage PR (no promotion)",
            "area": "SafeDose",
            "model": "gpt-6.2-sol",
            "kind": "pr",
            "category": "code",
            "estimate": 25,
            "verify_rel": "evidence/report.tsv",
            "body": (
                "Goal: clone rodneyg/SafeDose, run its test and build checks, fix one real bug or missing test with a small PR "
                "(mandatory 5-part PR format, never merge), and write evidence/report.tsv (header: check, status, detail). "
                "Strictly internal product/test work only: NEVER promote SafeDose publicly."
            ),
        },
        {
            "base": "econ-decline-product-verify-phantom",
            "decline_kind": "product-improve-verify",
            "title": "Supply-decline fallback: Phantom product verification and test coverage PR (no merge, no promo)",
            "area": "Phantom",
            "model": "gpt-6.2-sol",
            "kind": "pr",
            "category": "code",
            "estimate": 25,
            "verify_rel": "evidence/report.tsv",
            "body": (
                "Goal: clone rodneyg/Phantom, run build/tests, fix one real bug or missing test with a small PR "
                "(mandatory 5-part PR format, NEVER merge Phantom Audio Lab PRs), and write evidence/report.tsv (header: check, status, detail). "
                "Strictly internal product/test work only: NEVER promote Phantom publicly."
            ),
        },
        {
            "base": "econ-decline-independent-verification",
            "decline_kind": "independent-verification",
            "title": "Supply-decline fallback: independently verify 5 recently completed Mini tasks",
            "area": "System",
            "model": "gpt-6.2-sol",
            "kind": "system",
            "category": "analysis",
            "estimate": 20,
            "verify_rel": "evidence/audit.tsv",
            "body": (
                "Goal: inspect the 5 most recent ~/T-* completed task folders with RESULT.md STATUS: SUCCESS, re-run VERIFY.sh and independently "
                "check artifact non-emptiness and zero em/en dashes, and write evidence/audit.tsv (header: task, claimed_status, verified_status, issue). "
                "Read-only outside this folder; do NOT send or post."
            ),
        },
        {
            "base": "econ-decline-acquisition-prep",
            "decline_kind": "customer-acquisition-prep",
            "title": "Supply-decline fallback: customer acquisition prep for Vouch and ScreenHawk (drafts/audits only)",
            "area": "Distribution",
            "model": "gpt-6.2-sol",
            "kind": "system",
            "category": "analysis",
            "estimate": 25,
            "verify_rel": "evidence/prep.tsv",
            "body": (
                "Goal: audit live landing copy, CTA links, pricing clarity, and directory submission readiness for Vouch and ScreenHawk "
                "(never promote SafeDose or Phantom), and write evidence/prep.tsv (header: product, asset, status, gap, draft_fix). "
                "Drafts and audits only: do NOT post publicly, do NOT submit forms, do NOT send emails."
            ),
        },
        {
            "base": "econ-decline-market-research",
            "decline_kind": "research",
            "title": "Supply-decline fallback: competitive pricing and channel research for product/consulting offers",
            "area": "Income",
            "model": "gpt-6.2-sol",
            "kind": "system",
            "category": "analysis",
            "estimate": 25,
            "verify_rel": "evidence/research.tsv",
            "body": (
                "Goal: research 8 direct competitors or distribution channels across Vouch, ScreenHawk, and mobile/AI consulting offers, "
                "documenting verified pricing tiers, positioning gaps, and concrete next moves in evidence/research.tsv "
                "(header: offer, competitor_or_channel, url, pricing_or_signal, actionable_gap). Read-only; no posts, no sends, no purchases."
            ),
        },
    ]
    # PM-098: drop themes whose recent rounds verified almost nothing (job-discovery verified zeros, Nov 25).
    try:
        import decline_yield_gate as _dyg
        _zero = _dyg.zero_yield_keys(queue, ["job-discovery"] + [t["decline_kind"] for t in templates])
        if _zero:
            templates = [t for t in templates if not _dyg.gated(t["decline_kind"], _zero)] or templates
    except Exception:  # noqa: BLE001
        pass
    # Rotate start offset using prior decline generations in index so repeated cycles span all 7 categories
    seen_count = sum(1 for k in index.get("by_slug", {}) if "econ-decline-" in k)
    start = seen_count % len(templates)
    ordered = templates[start:] + templates[:start]
    out = []
    for idx, t in enumerate(ordered):
        base = t["base"]
        if any(base in n for n in open_names):
            continue
        round_n = sum(1 for k in index.get("by_slug", {}) if k.startswith(base)) + 1
        slug = f"{base}-{stamp}-{round_n:02d}"
        out.append({
            "slug": slug,
            "title": f"{t['title']} (cycle {day}-r{round_n:02d})",
            "area": t["area"],
            "lane": "headless",
            "model": t["model"],
            "kind": t["kind"],
            "category": t["category"],
            "estimate": t["estimate"],
            "timeout": 45,
            "economic": True,
            "decline_kind": t["decline_kind"],
            "recur_hours": 0,
            "keys": [f"decline:{slug}"],
            "verify": _decline_verify(t["verify_rel"], 2),
            "body": t["body"] + f"\nCycle tag: {stamp}-r{round_n:02d}. Use a fresh slice/focus distinct from earlier cycles.\n",
        })
        if len(out) >= max(want, 1):
            break
    return out

GENERATE_SOURCE_TTL_SEC = 10 * 60
GENERATE_SOURCE_REL = "state/generate-source-cache.json"


def _jsonable(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return str(value)


def _generate_source_cache_get(queue: Path, key: str, now: float | None = None):
    """Return cached generate-source payload if it is still within TTL."""
    path = Path(queue) / GENERATE_SOURCE_REL
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    rec = data.get(key)
    if not isinstance(rec, dict) or "payload" not in rec:
        return None
    ts = time.time() if now is None else now
    try:
        if ts - float(rec.get("epoch") or 0) >= GENERATE_SOURCE_TTL_SEC:
            return None
    except (TypeError, ValueError):
        return None
    return rec.get("payload")


def _generate_source_cache_put(queue: Path, key: str, payload, now: float | None = None) -> None:
    path = Path(queue) / GENERATE_SOURCE_REL
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError, json.JSONDecodeError):
        data = {}
    data[key] = {"epoch": time.time() if now is None else now, "payload": _jsonable(payload)}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, separators=(",", ":")) + "\n", encoding="utf-8")
        tmp.replace(path)
    except (OSError, TypeError, ValueError):
        pass



def _spec_slug(spec: dict) -> str:
    return str(spec.get("slug") or spec.get("title") or "")


def _drop_capped_templates(queue: Path, candidates: list[dict]) -> tuple[list[dict], int]:
    """Drop template specs when value_dispatch would refuse to launch another template."""
    try:
        import value_dispatch as _vd
    except Exception:
        return candidates, 0
    # Probe with a synthetic template name so we do not depend on a real path.
    blocked, _why = _vd.template_blocked(queue, "econ-decline-probe")
    if not blocked:
        return candidates, 0
    kept, dropped = [], 0
    for cand in candidates:
        try:
            if _vd.classify(_spec_slug(cand)) == "template":
                dropped += 1
                continue
        except Exception:
            pass
        kept.append(cand)
    return kept, dropped


def generate(queue: Path, snap: dict, log, dry_run: bool, force: bool = False) -> list[str]:
    """Stage new work. Never-empty guarantee (Nov 20 2026 3:45 PM ET): when every standing source is
    inside its repeat interval, fall back to the same sources ignoring intervals, oldest run first, so
    action=none can only happen when paused or at cap. Gemini-lane (Antigravity) tickets are staged
    independently of the headless cap and count toward the floor."""
    global _QUEUE_ROOT
    _QUEUE_ROOT = queue
    if codex_held(queue) and not os.environ.get("HG_GENERATE_WHEN_HELD"):
        # COS-44: every generated spec runs on headless.sh (Codex). While Codex is held they cannot launch, so staging
        # them is scheduling work that cannot execute. Codex-free supply comes from apply_stager/outreach_stager.
        log("-", "headless-guard-generate-codex-held-skip", "codex held; codex-free stagers own supply")
        return []
    econ_only = False
    if not os.environ.get("HG_GENERATE_WHEN_HELD") and _codex_budget_spent(queue):
        # R6 (Nov 23 2026): with the guard no longer counting budget-refused tickets as eligible, generating
        # more non-tier-A Codex specs after the daily budget is spent would only stage work dispatch refuses.
        # t1166u: dispatch still launches economic work on real flat-rate quota while under the even-pace line,
        # so generate economic specs only in that case (the guard sat at live=1, refill-empty, at 19:4x ET).
        if not _real_pace_ok(queue):
            log("-", "headless-guard-generate-codex-budget-skip", "codex daily budget spent; codex-free stagers own supply")
            return []
        econ_only = True
        log("-", "headless-guard-generate-economic-only", "codex self-budget spent; real quota under pace, economic specs only")
    staged_all: list[str] = []
    index = _used_index(queue)

    # Gemini lane first: light on RAM, preferred filler while load is high.
    # Hard cap 3 and quota/dedupe gates (Rodney Nov 20 2026 5:54 PM ET).
    gem_have = int(snap.get("gemini_live", 0)) + int(snap.get("gemini_eligible", 0))
    gem_want = max(0, min(int(snap.get("gemini_cap", GEMINI_CAP_DEFAULT)), GEMINI_TARGET, 3) - gem_have)
    try:
        import gemini_quota as _gq
        g_blocked, _, g_why = _gq.is_blocked(queue)
        if g_blocked:
            gem_want = 0
            log("watchdog", "headless-guard-gemini-quota", g_why)
        else:
            gem_want = min(gem_want, _gq.read_cap(queue), 3)
    except Exception as error:
        log("watchdog", "headless-guard-gemini-quota-error", f"{type(error).__name__}: {error}")
        _gq = None
    if gem_want > 0:
        gem = _analysis_candidates(index, only_gemini=True)
        if len(gem) < gem_want:
            seen = {re.sub(r"-\d{4}-\d{4}$", "", c["slug"]) for c in gem}
            extra = [c for c in _analysis_candidates(index, ignore_recur=True, only_gemini=True)
                     if re.sub(r"-\d{4}-\d{4}$", "", c["slug"]) not in seen]
            gem.extend(extra)
            if extra:
                log("watchdog", "headless-guard-generate-fallback", f"gemini: {len(extra)} sources re-run ignoring intervals")
        if len(gem) < gem_want:
            seen = {re.sub(r"-\d{4}-\d{4}$", "", c["slug"]) for c in gem}
            extra = [c for c in _analysis_candidates(index, ignore_recur=True, only_gemini=True, min_gap=0, rotate=True)
                     if re.sub(r"-\d{4}-\d{4}$", "", c["slug"]) not in seen]
            gem.extend(extra)
            if extra:
                log("watchdog", "headless-guard-generate-fallback", f"gemini tier3: {len(extra)} rotating-focus jobs")
        if _gq is not None:
            kept = []
            for cand in gem:
                dup, why = _gq.is_duplicate(queue, spec=cand, include_next=True, home=HOME_ROOT)
                if dup:
                    log("watchdog", "headless-guard-gemini-duplicate", f"{cand.get('slug')}: {why}")
                    continue
                kept.append(cand)
            gem = kept
        # Seed-time open-ticket guard (Dec 4 2026): never stage a gemini goal that
        # already has a queued, retrying or running ticket. Leave existing tickets
        # in place; dispatch drops any older duplicates that are already queued.
        open_kept = []
        for cand in gem:
            base = _base_slug(cand.get("slug", ""))
            if base and _standing_open(base):
                log("watchdog", "headless-guard-gemini-open-skip",
                    f"{cand.get('slug')}: standing source {base} already has an open ticket")
                continue
            open_kept.append(cand)
        gem = open_kept
        staged_all += _stage_specs(queue, gem, gem_want, log, dry_run, record_state=False)

    if not snap["gap"] and not force:
        return staged_all
    # Empty pile (Nov 20 2026 4:15 PM ET): live=8/20, eligible=0, threshold 24 and action=none for 30 minutes
    # because only live < IDLE_FLOOR bypassed the cooldown. With nothing eligible and free slots, use a short cooldown.
    # Thin pile (Nov 29 2026 3:41-4:40 PM ET): eligible=7 < threshold 8 with free=3, state=strained, action=none.
    # Strained suppresses the idle force bypass, so the 30 minute cooldown left the gap unfilled whenever
    # eligible was > 0 but still below threshold. Same short cooldown as empty-pile whenever there is a gap
    # and free slots. action=none should only happen when paused, at cap, or inside the short cooldown.
    empty_pile = int(snap.get("eligible", 0)) == 0 and int(snap.get("free", 0)) > 0 and not snap.get("paused")
    thin_pile = bool(snap.get("gap")) and int(snap.get("free", 0)) > 0 and not snap.get("paused")
    short_cd = empty_pile or thin_pile
    ok, reason = _cooldown_ok(queue, now_et(), EMPTY_PILE_COOLDOWN_SEC if short_cd else None)
    if empty_pile and ok and reason == "":
        log("watchdog", "headless-guard-generate-empty-pile", f"eligible=0 free={snap.get('free')}: short {EMPTY_PILE_COOLDOWN_SEC // 60}m cooldown")
    elif thin_pile and ok and reason == "" and not empty_pile:
        log("watchdog", "headless-guard-generate-thin-pile",
            f"gap eligible={snap.get('eligible')} threshold={snap.get('threshold')} free={snap.get('free')}: short {EMPTY_PILE_COOLDOWN_SEC // 60}m cooldown")
    if not ok and not force:
        log("watchdog", "headless-guard-generate-skip", reason)
        return staged_all
    if not ok and force:
        log("watchdog", "headless-guard-generate-cooldown-bypassed", f"idle forced refill; {reason}")
    candidates: list[dict] = []
    try:
        cached_issues = _generate_source_cache_get(queue, "issues")
        if isinstance(cached_issues, list):
            candidates.extend(cached_issues)
            log("watchdog", "headless-guard-generate-gh-cache", f"{len(cached_issues)} cached issue candidates")
        else:
            fresh_issues = _issue_candidates(index)
            _generate_source_cache_put(queue, "issues", fresh_issues)
            candidates.extend(fresh_issues)
    except Exception as error:
        log("watchdog", "headless-guard-generate-gh-error", f"{type(error).__name__}: {error}")
    # Do not generate headless apply-src batches (LESSONS Nov 20 10:55 AM ET).
    log("watchdog", "headless-guard-generate-skip-apply",
        "skipping apply-src generation: headless ATS apply is structurally blocked "
        "(captcha, login, or file picker); see LESSONS.md Nov 20 2026 10:55 AM ET")
    # Discovery stage (Nov 20 2026 4:36 PM ET): mine real signals before recycling standing sources.
    # Skipped during HG_SELFTEST so the guard self-test keeps a closed standing-source set.
    if os.environ.get("HG_SELFTEST") == "1" or os.environ.get("DISCOVER_DISABLE") == "1":
        pass
    else:
        try:
            cached_disc = _generate_source_cache_get(queue, "discover")
            if isinstance(cached_disc, list):
                candidates.extend(cached_disc)
                log("watchdog", "discover-cache", f"{len(cached_disc)} cached discover candidates")
            else:
                import discover as _discover
                discovered, dreport = _discover.run_for_guard(queue, index, snap, log, dry_run)
                _generate_source_cache_put(queue, "discover", discovered or [])
                if discovered:
                    candidates.extend(discovered)
                    log("watchdog", "discover-candidates",
                        f"{len(discovered)} scored candidates; top={dreport.top_summary()}")
                else:
                    log("watchdog", "discover-empty", dreport.why)
        except Exception as error:  # noqa: BLE001
            log("watchdog", "discover-error", f"{type(error).__name__}: {error}")
    candidates.extend(_analysis_candidates(index))

    # Nov 21 2026 9:58 PM ET: drop duplicates BEFORE the fallback count checks. Discovery returned 6
    # candidates (want <= 6), so the ignore_recur and tier-3 fallbacks never ran, then all 6 failed the
    # 12h standing dedupe below and the guard logged "no candidates" with free slots for hours.
    def _not_dup(cands):
        out = []
        for cand in cands:
            why = standing_should_skip(cand)
            if why:
                log("watchdog", "headless-guard-standing-duplicate", f"{cand.get('slug')}: {why}")
                continue
            out.append(cand)
        return out
    candidates = _not_dup(candidates)

    want = min(GENERATE_CAP, max(snap["deficit"], 0))
    if empty_pile:
        want = min(want, max(int(snap.get("free", 0)), 0))  # empty-pile refill fills free slots, no more
    if force:
        want = max(want, IDLE_FLOOR - int(snap.get("live_total", snap["live"])) - snap["eligible"] - int(snap.get("gemini_eligible", 0)))
        want = min(GENERATE_CAP, max(want, 0))
    if len(candidates) < max(want, 1):
        have = {re.sub(r"-\d{4}-\d{4}$", "", c["slug"]) for c in candidates}
        extra = _not_dup([c for c in _analysis_candidates(index, ignore_recur=True)
                          if re.sub(r"-\d{4}-\d{4}$", "", c["slug"]) not in have])
        if extra:
            candidates.extend(extra)
            log("watchdog", "headless-guard-generate-fallback", f"{len(extra)} standing sources re-run ignoring intervals, oldest first")
    if len(candidates) < max(want, 1):
        have = {re.sub(r"-\d{4}-\d{4}$", "", c["slug"]) for c in candidates}
        extra = _not_dup([c for c in _analysis_candidates(index, ignore_recur=True, min_gap=0, rotate=True)
                          if re.sub(r"-\d{4}-\d{4}$", "", c["slug"]) not in have])
        if extra:
            candidates.extend(extra)
            log("watchdog", "headless-guard-generate-fallback", f"tier3: {len(extra)} rotating-focus jobs (ignoring cooldown and min gap)")
    if len(candidates) < max(want, 1) and (os.environ.get("HG_SELFTEST") != "1" or os.environ.get("HG_ALLOW_SUPPLY_DECLINE") == "1"):
        have = {re.sub(r"-\d{4}-\d{4}$", "", c["slug"]) for c in candidates}
        before_n = len(candidates)
        extra = [c for c in _supply_decline_candidates(queue, index, snap, want=max(want - before_n, 4))
                   if re.sub(r"-\d{4}-\d{4}$", "", c["slug"]) not in have]
        if extra:
            candidates.extend(extra)
            kinds = ",".join(sorted({c.get("decline_kind", c.get("category", "alt")) for c in extra}))
            log("watchdog", "headless-guard-supply-decline-fallback",
                f"before={before_n} after={len(candidates)} added={len(extra)} types={kinds}")
    # Final safety net (candidates were already filtered by _not_dup above).
    candidates = [c for c in candidates if not standing_should_skip(c)]
    if econ_only:
        candidates = [c for c in candidates if _economic_spec(c)]
    # Nov 29 2026: when the 15% template mix cap is already binding, staging more
    # econ-decline-*/pipeline-ahead-* tickets inflates the ready pile with work dispatch
    # will refuse (T-...44849). Prefer launchable product/execute/qualify specs instead.
    pre_n = len(candidates)
    candidates, dropped_templates = _drop_capped_templates(queue, candidates)
    if dropped_templates:
        log("watchdog", "headless-guard-generate-skip-templates",
            f"template mix cap binding; dropped {dropped_templates} of {pre_n} template specs, {len(candidates)} launchable remain")
    if want <= 0 or not candidates:
        if not candidates:
            log("watchdog", "headless-guard-generate-skip", "no candidates even after standing-source fallback")
        return staged_all
    staged_all += _stage_specs(queue, candidates, want, log, dry_run)
    return staged_all


# ---------------------------------------------------------------------------
# Gemini / Antigravity lane standing sources (Rodney, Nov 20 2026 3:38 PM ET)
# ---------------------------------------------------------------------------
_GEMINI_REPOS = (
    ("vouch", "Vouch", "rodneyg/vouch"),
    ("safedose", "SafeDose", "rodneyg/SafeDose"),
    ("templetoss", "TempleToss", "rodneyg/TempleToss"),
    ("screenhawk", "ScreenHawk", "rodneyg/ScreenHawk"),
    ("phantom", "Phantom", "rodneyg/Phantom"),
)


def _run_cmd(args: list[str], cwd: Path | None = None, timeout: int = 120) -> str:
    out = subprocess.run(args, cwd=str(cwd) if cwd else None, capture_output=True, text=True, timeout=timeout)
    if out.returncode != 0:
        raise RuntimeError(f"{' '.join(args[:3])} failed: {(out.stderr or out.stdout).strip()[:200]}")
    return out.stdout


def _pf_clone(folder: Path, spec: dict) -> None:
    repo = spec["repo"]
    # Nov 20 4:53 PM ET: reuse or replace dest if it already exists (18 RUN_FAILED from clone collisions).
    from prefetch_repo import CloneError, safe_clone
    try:
        safe_clone(repo, folder / "repo")
    except CloneError as error:
        raise RuntimeError(f"gh repo clone failed: {error}") from error


def _pf_pr_review(folder: Path, spec: dict) -> None:
    _pf_clone(folder, spec)
    repo = spec["repo"]
    raw = _run_cmd(["gh", "pr", "list", "-R", repo, "--state", "open", "--limit", "8",
                    "--json", "number,title,headRefName,additions,deletions,mergeable,updatedAt"])
    prs = json.loads(raw or "[]")
    source = "open"
    if not prs:
        raw = _run_cmd(["gh", "pr", "list", "-R", repo, "--state", "merged", "--limit", "5",
                        "--json", "number,title,headRefName,additions,deletions,mergedAt"])
        prs = json.loads(raw or "[]")
        source = "merged"
    (folder / "prs.json").write_text(json.dumps({"state": source, "prs": prs}, indent=1), encoding="utf-8")
    for pr in prs[:6]:
        try:
            diff = _run_cmd(["gh", "pr", "diff", str(pr["number"]), "-R", repo], timeout=60)
        except Exception:  # noqa: BLE001
            continue
        (folder / f"pr-{pr['number']}.diff").write_text(diff[:200000], encoding="utf-8")
    if not any(folder.glob("pr-*.diff")):
        raise RuntimeError("no PR diffs available to review")


def _pf_events(folder: Path, spec: dict) -> None:
    q = _QUEUE_ROOT
    lines = []
    try:
        with (q / "events.log").open(errors="replace") as fh:
            lines = [ln for ln in fh.readlines()[-12000:] if "STALLED" not in ln and "speed-sync" not in ln]
    except OSError:
        pass
    (folder / "events-tail.log").write_text("".join(lines[-5000:]), encoding="utf-8")
    try:
        tail = (q / "headless-guard.log").read_text(errors="replace").splitlines()[-300:]
        (folder / "headless-guard-tail.log").write_text("\n".join(tail) + "\n", encoding="utf-8")
    except OSError:
        pass
    if not lines:
        raise RuntimeError("events.log empty or unreadable")


def _pf_opps(folder: Path, spec: dict) -> None:
    rows = []
    header = None
    for path in sorted(HOME_ROOT.glob("T-*/evidence/opportunities.tsv")):
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        except OSError:
            continue
        if not text:
            continue
        if header is None:
            header = text[0]
        rows.extend(f"{path.parent.parent.name}\t{ln}" for ln in text[1:])
    if not rows:
        raise RuntimeError("no opportunities.tsv evidence yet")
    (folder / "opportunities-all.tsv").write_text(f"task\t{header}\n" + "\n".join(rows[:1500]) + "\n", encoding="utf-8")


def _gemini_verify(outputs: list[tuple[str, int]], headings: list[str] | None = None) -> str:
    checks = []
    for name, min_rows in outputs:
        checks.append(
            f"p = Path({name!r}); assert p.is_file(), 'missing ' + {name!r}\n"
            f"n = len([l for l in p.read_text(errors='ignore').splitlines() if l.strip()]) - (1 if {name!r}.endswith('.tsv') else 0)\n"
            f"assert n >= {min_rows}, ({name!r}, 'rows', n, 'need', {min_rows})\n"
            f"tx = p.read_text(errors='ignore'); assert '\\u2014' not in tx and '\\u2013' not in tx, {name!r} + ' has a dash'\n"
        )
    for h in headings or []:
        checks.append(f"assert {h!r} in Path('GAPS.md').read_text(errors='ignore'), 'missing heading {h}'\n")
    body = "".join(checks)
    return ("#!/bin/bash\nset -euo pipefail\ncd \"$(dirname \"$0\")\"\n"
            "test -f RESULT.md\n"
            "head -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$'\n"
            "grep -Fxq '## How we verified' RESULT.md\n"
            "if ! head -1 RESULT.md | grep -q '^STATUS: SUCCESS$'; then echo \"NOT-COMPLETED $(head -1 RESULT.md | cut -d' ' -f2 | tr A-Z a-z)-reported\"; exit 1; fi\n"
            "python3 - <<'VPY'\nfrom pathlib import Path\n"
            "t = Path('RESULT.md').read_text(errors='ignore')\nassert '\\u2014' not in t and '\\u2013' not in t, 'dash in RESULT.md'\n"
            + body + "VPY\necho PASS\n")


def _gemini_rules(tid: str) -> str:
    return (
        f"## Rules\n"
        f"- Board row: {tid} on the Agent Task Board (Sheet {BOARD}, tab Tasks). Use only this ID.\n"
        f"- Gemini/Antigravity headless job: analysis and drafting only. Everything you need is already in this task folder "
        f"(inputs, ./repo clone). Read ./repo and the input files; do not modify ./repo, do not push, do not open or comment on PRs, "
        f"no sends, no applications, no purchases, no signed-in sessions, no secrets.\n"
        f"- Write only inside this task folder. Plain short writing, no em dashes or en dashes.\n"
        f"- Keep CHECKPOINT.md current with one timestamped ET line per step.\n"
        f"- Finish: RESULT.md first line exactly `STATUS: SUCCESS`, `STATUS: BLOCKED` or `STATUS: FAILED`, then counts, evidence file paths, "
        f"and a section headed exactly `## How we verified` naming at least two independent checks. Do not end before RESULT.md exists.\n"
    )


def _gemini_specs() -> list[dict]:
    specs: list[dict] = []
    for key, area, repo in _GEMINI_REPOS:
        specs.append({
            "slug": f"{key}-gemini-pr-review",
            "title": f"{area}: Antigravity first-pass review of open PRs (risk, bugs, missing tests) into a TSV",
            "area": area, "repo": repo, "lane": "gemini", "kind": "gemini", "estimate": 20, "timeout": 30,
            "recur_hours": 6, "keys": [f"{key}-gemini-pr-review"],
            "prefetch": _pf_pr_review,
            "verify": _gemini_verify([("reviews.tsv", 1)]),
            "body": (
                f"Goal: a first-pass code review of {repo} pull requests so Codex jobs can fix the real problems.\n"
                "Inputs already in this folder: ./repo (shallow clone of main), prs.json (the PR list; state is 'open' or, if none are open, the last merged PRs), "
                "and pr-<number>.diff for up to 6 PRs. Review each diff against ./repo.\n"
                "Output reviews.tsv, tab-separated, header `pr\trisk\tsummary\tfindings\tmissing_tests\tsuggested_fix`. One row per reviewed PR. "
                "risk is low, medium or high. findings must cite repo-relative file paths and lines from the diff; write 'none found' only if you read the whole diff. "
                "Do not guess about code you did not read."
            ),
        })
        specs.append({
            "slug": f"{key}-gemini-test-gap-map",
            "title": f"{area}: Antigravity test-gap map (source files vs tests, highest-value gaps)",
            "area": area, "repo": repo, "lane": "gemini", "kind": "gemini", "estimate": 20, "timeout": 30,
            "recur_hours": 12, "keys": [f"{key}-gemini-test-gap-map"],
            "prefetch": _pf_clone,
            "verify": _gemini_verify([("coverage-map.tsv", 3), ("GAPS.md", 5)],
                                     ["## Summary", "## Well covered areas", "## Highest value gaps", "## Recommended next test tasks"]),
            "body": (
                f"Goal: map automated tests against source files in {repo} and name the densest untested areas for later Codex test-writing tasks.\n"
                "Read ./repo only. Output coverage-map.tsv (header `source_path\ttest_path\ttest_count\tnotes`, one row per important application source file, "
                "not node_modules, build output or lockfiles) and GAPS.md with headings `## Summary`, `## Well covered areas`, `## Highest value gaps`, "
                "`## Recommended next test tasks`. Cite repo-relative paths. Do not invent tests."
            ),
        })
    specs.append({
        "slug": "gemini-events-failure-patterns",
        "title": "Antigravity analysis of events.log: repeated failures, stuck tickets and their likely code causes",
        "area": "System", "repo": "", "lane": "gemini", "kind": "gemini", "estimate": 20, "timeout": 30,
        "recur_hours": 6, "keys": ["gemini-events-failure-patterns"],
        "prefetch": _pf_events,
        "verify": _gemini_verify([("patterns.tsv", 3)]),
        "body": (
            "Goal: find failure patterns in the Mini queue logs so each one can become a code fix plus a test (a rule in text alone is not a fix).\n"
            "Inputs in this folder: events-tail.log (recent events.log, STALLED noise removed) and headless-guard-tail.log. "
            "Output patterns.tsv, header `pattern\tcount\texample_line\tfirst_seen_et\tlast_seen_et\tsuspected_cause\tproposed_code_fix\tproposed_test`. "
            "Rank by count and impact. Count lines yourself from the files; do not estimate. Include dispatch-waiting, dispatch-lint-failed, dispatch-error, "
            "verification failures, duplicate-refused and IDLE-ALERT lines when present."
        ),
    })
    specs.append({
        "slug": "gemini-research-synthesis-opportunities",
        "title": "Antigravity synthesis of every opportunities.tsv found so far into a ranked top 10 with next tasks",
        "area": "Revenue", "repo": "", "lane": "gemini", "kind": "gemini", "estimate": 20, "timeout": 30,
        "recur_hours": 12, "keys": ["gemini-research-synthesis-opportunities"],
        "prefetch": _pf_opps,
        "verify": _gemini_verify([("synthesis.tsv", 3)]),
        "body": (
            "Goal: turn scattered scouting output into a ranked shortlist. Input: opportunities-all.tsv (every task's evidence/opportunities.tsv, first column is the task). "
            "Dedupe by URL or item, drop anything older than 7 days when a date column exists, and exclude Company-08, Company-01, Company-02, Company-03 and Company-04. "
            "Output synthesis.tsv, header `rank\titem\turl\tsource_task\tpay_or_fit\twhy_it_matters\tsuggested_next_task\tagent_to_run_it`, top 10 rows (fewer if fewer qualify, with the reason in RESULT.md)."
        ),
    })
    return specs


def selftest_daily(queue: Path, log) -> None:
    """Run tools/test_headless_guard.py once per ET day; alert Rodney and the Chief of Staff on failure."""
    if os.environ.get("HG_SELFTEST") == "1":
        return
    state_path = queue / "dispatch" / "guard-selftest.json"
    today = now_et().strftime("%Y-%m-%d")
    try:
        state = json.loads(state_path.read_text())
    except (OSError, ValueError):
        state = {}
    if state.get("date") == today and state.get("result") == "PASS":
        return
    # 1125-2105: a FAIL at 00:00 stayed up all day although a rerun passed (flaky fixture timing). Retry hourly.
    if state.get("date") == today and state.get("result") == "FAIL" and time.time() - float(state.get("epoch") or 0) < 3600:
        return
    test = TOOLS_DIR / "test_headless_guard.py"
    if not test.is_file():
        raise_alert(queue, "GUARD-SELFTEST", "tools/test_headless_guard.py is missing", log)
        return
    env = dict(os.environ, HG_SELFTEST="1")
    try:
        proc = subprocess.run([sys.executable, str(test)], capture_output=True, text=True, timeout=240, env=env)
        ok = proc.returncode == 0
        tail = (proc.stdout + proc.stderr).strip().splitlines()[-6:]
    except Exception as error:  # noqa: BLE001
        ok, tail = False, [f"{type(error).__name__}: {error}"]
    state = {"date": today, "result": "PASS" if ok else "FAIL", "at": stamp_et(), "epoch": time.time(), "tail": tail}
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(state) + "\n")
    except OSError:
        pass
    if ok:
        log("watchdog", "headless-guard-selftest", "PASS")
        clear_alert(queue, "GUARD-SELFTEST", log)
    else:
        log("watchdog", "headless-guard-selftest", "FAIL " + " | ".join(tail)[:300])
        raise_alert(queue, "GUARD-SELFTEST", "headless_guard self-test FAILED: " + " | ".join(tail)[:400], log)


def run(queue: Path, log=None, dry_run: bool = False, cap=None, live=None,
        cloud_cap=None, cloud_live=None, dispatch_mod=None) -> dict:
    """One guard pass. Never launches jobs and never removes pause flags."""

    def _log(task, event, detail):
        if log:
            log(task, event, detail)
        else:
            print(f"{task}\t{event}\t{detail}", flush=True)

    queue = Path(queue).resolve()
    # After a Mini disconnect or reboot, drop stale feed/supply locks so refill resumes once.
    if not dry_run:
        try:
            import reconnect_recovery as _rr
            _rr.recover(queue, log=_log)
        except Exception as error:  # noqa: BLE001
            _log("watchdog", "reconnect-recovery-error", f"{type(error).__name__}: {error}")
    # Refuse to touch pause flags even if a caller asks somehow.
    pause_present = paused(queue)
    # Nov 20 4:58 PM ET: reap leaked automation browsers / over-cap agent tabs
    # every 5 minutes (chrome_reaper rate-limits itself). Never launches jobs.
    if not dry_run:
        try:
            import chrome_reaper
            chrome_result = chrome_reaper.run(queue, dry_run=False, force=False)
            if chrome_result.get("reaped") and (chrome_result.get("killed") or chrome_result.get("closed")):
                _log(
                    "watchdog",
                    "chrome-reaper",
                    chrome_reaper.format_report(chrome_result),
                )
        except Exception as error:
            _log("watchdog", "chrome-reaper-error", f"{type(error).__name__}: {error}")
    snap = snapshot(
        queue, cap=cap, live=live, cloud_cap=cloud_cap, cloud_live=cloud_live,
        dispatch_mod=dispatch_mod,
    )
    actions = []
    # Idle safeguard: pull pacing-only NOT_BEFORE work forward before anything else. Forced to
    # at least IDLE_FLOOR live+eligible once live stayed under the floor for IDLE_PASSES passes.
    try:
        prior = json.loads(_idle_state_path(queue).read_text()).get("low_passes", 0)
    except (OSError, ValueError):
        prior = 0
    force = snap.get("live_total", snap["live"]) < IDLE_FLOOR and int(prior) + 1 >= IDLE_PASSES and not pause_present
    pulled = pull_forward(queue, snap, _log, dry_run, force=force) if (snap["gap"] or force) else []
    if pulled:
        actions.append("pullforward:" + ",".join(pulled))
        snap = snapshot(
            queue, cap=snap["cap"], live=snap["live"], cloud_cap=snap["cloud_cap"],
            cloud_live=snap["cloud_live"], dispatch_mod=dispatch_mod,
        )
    flipped = rebalance(queue, snap, _log, dry_run)
    if flipped:
        actions.append("rebalance:" + ",".join(flipped))
        # Recount eligible after flips so later steps see the new pile.
        snap = snapshot(
            queue, cap=snap["cap"], live=snap["live"], cloud_cap=snap["cloud_cap"],
            cloud_live=snap["cloud_live"], dispatch_mod=dispatch_mod,
        )

    promo = promote(queue, _log, dry_run)
    if promo.get("promoted"):
        names = promo.get("folders") or []
        ids = []
        for name in names:
            match = ID_RE.match(name)
            if match:
                ids.append(match.group(1))
        actions.append("promote:" + (",".join(ids) if ids else str(promo["promoted"])))
        if not dry_run:
            snap = snapshot(
                queue, cap=snap["cap"], live=snap["live"], cloud_cap=snap["cloud_cap"],
                cloud_live=snap["cloud_live"], dispatch_mod=dispatch_mod,
            )

    generated = generate(queue, snap, _log, dry_run, force=force)
    if generated:
        actions.append("generate:" + ",".join(generated))
        if not dry_run:
            # Promote freshly staged next-queue items in the same pass.
            promo2 = promote(queue, _log, dry_run=False)
            if promo2.get("promoted"):
                ids = []
                for name in promo2.get("folders") or []:
                    match = ID_RE.match(name)
                    if match:
                        ids.append(match.group(1))
                actions.append("promote:" + (",".join(ids) if ids else str(promo2["promoted"])))
            snap = snapshot(
                queue, cap=snap["cap"], live=snap["live"], cloud_cap=snap["cloud_cap"],
                cloud_live=snap["cloud_live"], dispatch_mod=dispatch_mod,
            )

    # Overnight top-up (Rodney Nov 20 2026 5:44-5:45 PM ET): after the last
    # daytime batch (~9:30 PM ET), fill to 8-9 hours of unattended work with
    # APPROVED set and no approval gate. Idempotent per date.
    if os.environ.get("HG_SELFTEST") != "1":
        try:
            import overnight_topup as _otu
            otu = _otu.maybe_run(queue, log=_log, dry_run=dry_run)
            overnight = otu.get("staged") or []
            if overnight:
                actions.append("overnight:" + ",".join(overnight))
                if not dry_run:
                    promo3 = promote(queue, _log, dry_run=False)
                    if promo3.get("promoted"):
                        ids = []
                        for name in promo3.get("folders") or []:
                            match = ID_RE.match(name)
                            if match:
                                ids.append(match.group(1))
                        actions.append("promote:" + (",".join(ids) if ids else str(promo3["promoted"])))
                    snap = snapshot(
                        queue, cap=snap["cap"], live=snap["live"], cloud_cap=snap["cloud_cap"],
                        cloud_live=snap["cloud_live"], dispatch_mod=dispatch_mod,
                    )
        except Exception as error:  # noqa: BLE001
            _log("watchdog", "overnight-topup-error", f"{type(error).__name__}: {error}")

    if pause_present and (queue / "PAUSED").exists() is False and (queue / "MEETING_PAUSE").exists() is False:
        # Should never happen: we never remove these flags. Log if something else did mid-pass.
        _log("watchdog", "headless-guard-pause-changed", "pause flags changed during pass; not restored here")

    # Enforce the Needs Rodney gate on any new illegal asks.
    try:
        import needs_rodney_guard
        gate_result = needs_rodney_guard.guard_pass(queue, stage=not dry_run, dry_run=dry_run)
        rejected = (gate_result.get("tsv") or {}).get("rejected_count") or len((gate_result.get("tsv") or {}).get("rejected") or [])
        if rejected:
            actions.append(f"needs-rodney-gate:{rejected}")
            _log("watchdog", "needs-rodney-gate", f"rejected={rejected}")
    except Exception as error:
        _log("watchdog", "needs-rodney-gate-error", f"{type(error).__name__}: {error}")

    action = ";".join(actions) if actions else "none"
    if pause_present and action == "none":
        action = "none (paused, no gap fill needed)"
    elif pause_present:
        action = action + ";paused-no-launch"
    line = format_status(snap, action) + f" gemini_live={snap.get('gemini_live', 0)} gemini_eligible={snap.get('gemini_eligible', 0)} live_total={snap.get('live_total', snap['live'])}"
    if not dry_run:
        selftest_daily(queue, _log)
    idle = idle_check(queue, snap, action, _log, dry_run)
    if idle.get("alert"):
        line += " IDLE-ALERT"
    if not dry_run:
        append_log(queue / "headless-guard.log", line)
        try:
            if econ_supply_tick(queue):
                _log("watchdog", "econ-supply-check", "started econ_supply.py (progress vs plan, strategy rotation)")
            if claude_feed_tick(queue):
                _log("watchdog", "claude-feed-check", "started claude_feed.py (economic Claude tickets through 06:00 ET)")
            if handoff_reconcile_tick(queue):
                _log("watchdog", "handoff-reconcile-check", "started handoff_reconcile.py (Dots/Instinct batches vs ATS mail)")
            if calendar_tick(queue):
                _log("watchdog", "calendar-refresh", "started calendar_refresh.py (Mini reads Google Calendar into state/calendar-busy.json)")
            if scheduling_tick(queue):
                _log("watchdog", "scheduling-check", "started offered_slots.py check (offers vs calendar, promises, replies)")
            if pr_ci_tick(queue):
                _log("watchdog", "pr-ci-recheck", "started verify_gate.py recheck-prs (PR_OPEN_UNVERIFIED vs head-SHA CI)")
        except Exception as exc:  # noqa: BLE001
            _log("watchdog", "econ-supply-error", f"{type(exc).__name__}: {exc}"[:200])
        try:
            if board_row_flush_tick(queue):
                _log("watchdog", "board-row-flush", "flushed pending-board-rows onto the Task Board")
        except Exception as exc:  # noqa: BLE001
            _log("watchdog", "board-row-flush-error", f"{type(exc).__name__}: {exc}"[:200])
        try:  # t1169u: classify a low pass (empty queue / artificial limit / auth / unavailable / quota-paced) and act
            _starved = int(snap.get("eligible", 0)) == 0 and int(snap.get("live_total", snap["live"])) < 0.75 * int(snap.get("cap") or 20)
            if idle_cause_tick(queue, low=bool(idle.get("low_passes")) or (_starved and int(snap.get("free", 0)) > 0)):
                _log("watchdog", "idle-cause-check", "started idle_cause.py --act (classify cause, take alternate path)")
        except Exception as exc:  # noqa: BLE001
            _log("watchdog", "idle-cause-error", f"{type(exc).__name__}: {exc}"[:200])
    _log("watchdog", "headless-guard-status", line)
    result = {
        "status": line,
        "cap": snap["cap"],
        "live": snap["live"],
        "free": snap["free"],
        "eligible": snap["eligible"],
        "threshold": snap["threshold"],
        "gap": snap["gap"],
        "flipped": flipped,
        "promoted": promo.get("folders") if 'promo' in locals() else [],
        "generated": generated,
        "action": action,
        "gemini_live": snap.get("gemini_live", 0),
        "paused": pause_present,
        "dry_run": dry_run,
    }
    return result


def idle_cause_tick(queue: Path, low: bool, now: float | None = None, popen=None) -> bool:
    """t1169u (Nov 24 2026): while live is under the floor, every 10 min run idle_cause.py --act in the background. It
    names the cause (EMPTY_QUEUE, ARTIFICIAL_LIMIT, AUTH_FAILURE, AGENT_UNAVAILABLE, QUOTA_PACED) and takes the
    alternate legitimate path (lift a self-imposed count, hold blocked-lane tickets, stage Codex-free and economic
    supply) instead of only reporting IDLE."""
    import subprocess as _sp
    import time as _time
    if not low:
        return False
    now = _time.time() if now is None else now
    stamp = Path(queue) / "state" / "idle-cause.last-start"
    try:
        if now - stamp.stat().st_mtime < 10 * 60:
            return False
    except OSError:
        pass
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text(str(now))
    script = Path(__file__).resolve().parent / "idle_cause.py"
    cmd = ["/bin/sh", "-c", f'/usr/bin/python3 "{script}" --queue "{queue}" --act >> "{queue}/idle-cause.log" 2>&1']
    (popen or _sp.Popen)(cmd, stdin=_sp.DEVNULL, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, start_new_session=True)
    return True



def board_row_flush_tick(queue: Path, now: float | None = None, popen=None) -> bool:
    """t1236u: every 30 min flush next-queue/pending-board-rows-*.tsv onto the Task Board.

    Dedupes by T-ID, skips IDs already cached as on the board, enqueues an append,
    and leaves a log line. The outbox flush (already on launchd) writes and can
    read back. Never blocks the guard.
    """
    import json as _json
    import subprocess as _sp
    import time as _time
    now = _time.time() if now is None else now
    stamp = Path(queue) / "state" / "board-row-flush.last-start"
    try:
        if now - stamp.stat().st_mtime < 30 * 60:
            return False
    except OSError:
        pass
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text(str(now))
    script = Path(__file__).resolve().parent / "board_row_flush.py"
    cmd = ["/bin/sh", "-c", f'/usr/bin/python3 "{script}" --queue "{queue}" >> "{queue}/board-row-flush.log" 2>&1']
    (popen or _sp.Popen)(cmd, stdin=_sp.DEVNULL, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, start_new_session=True)
    return True


def calendar_tick(queue: Path, now: float | None = None, popen=None) -> bool:
    """t1285u: the Mini refreshes state/calendar-busy.json itself every 50 min (tools/calendar_refresh.py, read-only
    Google Calendar web in the isolated agent-parallel profile). No dependency on a Grok routine; the refresh
    raises ALERT CALENDAR-STALE when the snapshot is over 2 h old. Background, zero model calls, never sends."""
    import json as _json
    import subprocess as _sp
    import time as _time
    now = _time.time() if now is None else now
    state = Path(queue) / "state" / "calendar-refresh-last.json"
    try:
        last = float(_json.loads(state.read_text()).get("last_run", 0))
    except (OSError, ValueError, TypeError):
        last = 0.0
    script = Path(__file__).resolve().parent / "calendar_refresh.py"
    if now - last < 50 * 60 or not script.is_file():
        return False
    cmd = ["/bin/sh", "-c", f'/usr/bin/python3 "{script}" --queue "{queue}" >> "{queue}/logs/calendar-refresh.out" 2>&1']
    (Path(queue) / "logs").mkdir(parents=True, exist_ok=True)
    (popen or _sp.Popen)(cmd, stdin=_sp.DEVNULL, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, start_new_session=True)
    try:
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(_json.dumps({"last_run": now}) + "\n")
    except OSError:
        pass
    return True


def scheduling_tick(queue: Path, now: float | None = None, popen=None) -> bool:
    """t1268u: every 10 min recheck open offered meeting slots against the calendar snapshot, open promises and
    replies on offered threads (tools/offered_slots.py check). Background, zero model calls, never sends."""
    import json as _json
    import subprocess as _sp
    import time as _time
    now = _time.time() if now is None else now
    state = Path(queue) / "state" / "scheduling-last.json"
    try:
        last = float(_json.loads(state.read_text()).get("last_check", 0))
    except (OSError, ValueError, TypeError):
        last = 0.0
    script = Path(__file__).resolve().parent / "offered_slots.py"
    if now - last < 10 * 60 or not script.is_file():
        return False
    cmd = ["/bin/sh", "-c", f'/usr/bin/python3 "{script}" --queue "{queue}" check >> "{queue}/logs/scheduling-check.log" 2>&1']
    (Path(queue) / "logs").mkdir(parents=True, exist_ok=True)
    (popen or _sp.Popen)(cmd, stdin=_sp.DEVNULL, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, start_new_session=True)
    try:
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(_json.dumps({"last_check": now}) + "\n")
    except OSError:
        pass
    return True


def pr_ci_tick(queue: Path, now: float | None = None, popen=None) -> bool:
    """t1265 (T-15162/T-15164): every 15 min re-verify PR tickets parked at PR_OPEN_UNVERIFIED against CI on
    the PR head SHA (verify_gate.py recheck-prs). Read-only gh calls, background, never relaunches a worker."""
    import json as _json
    import subprocess as _sp
    import time as _time
    now = _time.time() if now is None else now
    state = Path(queue) / "state" / "pr-ci-recheck-last.json"
    try:
        last = float(_json.loads(state.read_text()).get("last_check", 0))
    except (OSError, ValueError, TypeError):
        last = 0.0
    script = Path(__file__).resolve().parent / "verify_gate.py"
    if now - last < 15 * 60 or not script.is_file():
        return False
    cmd = ["/bin/sh", "-c", f'/usr/bin/python3 "{script}" recheck-prs >> "{queue}/logs/pr-ci-recheck.log" 2>&1']
    (Path(queue) / "logs").mkdir(parents=True, exist_ok=True)
    (popen or _sp.Popen)(cmd, stdin=_sp.DEVNULL, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, start_new_session=True)
    try:
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(_json.dumps({"last_check": now}) + "\n")
    except OSError:
        pass
    return True


def claude_feed_tick(queue: Path, now: float | None = None, popen=None) -> bool:
    """Every 30 min (10 min while a daytime Claude window is live, t1287u) start claude_feed.py."""
    import json as _json
    import subprocess as _sp
    import time as _time
    now = _time.time() if now is None else now
    state = Path(queue) / "state" / "claude-feed-last.json"
    lock = Path(queue) / "state" / "claude-feed.running"
    try:
        last = float(_json.loads(state.read_text()).get("last_check", 0))
    except (OSError, ValueError, TypeError):
        last = 0.0
    interval = 30 * 60
    win_name, last_win = "", ""
    try:
        last_win = str(_json.loads(state.read_text()).get("window", ""))
    except (OSError, ValueError, TypeError):
        pass
    try:  # t1287u: refill every 10 min while a daytime Claude window is live, so it refills before it drains
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import claude_feed as _cf
        _w = _cf.live_window(Path(queue), dt.datetime.fromtimestamp(now, _cf.ET))
        if _w is not None:
            interval = 10 * 60
            win_name = _w.name
    except Exception:  # noqa: BLE001
        pass
    # t1287u rehearsal: a window opened on an empty pool (drained 06:00 to 08:50). A newly live window refills on
    # the next guard minute instead of waiting out the interval.
    if now - last < interval and not (win_name and win_name != last_win):
        return False
    try:
        import reconnect_recovery as _rr
        if lock.exists() and not _rr.lock_is_stale(lock, now=now):
            return False
        if lock.exists():
            lock.unlink()
    except OSError:
        pass
    try:
        import reconnect_recovery as _rr
        _rr.write_running_lock(lock, now=now)
    except Exception:
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(str(now))
    script = Path(__file__).resolve().parent / "claude_feed.py"
    if not script.is_file():
        try:
            lock.unlink()
        except OSError:
            pass
        return False
    cmd = ["/bin/sh", "-c", f'/usr/bin/python3 "{script}" --queue "{queue}" >> "{queue}/claude-feed.log" 2>&1; rm -f "{lock}"']
    (popen or _sp.Popen)(cmd, stdin=_sp.DEVNULL, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, start_new_session=True)
    try:
        state.write_text(_json.dumps({"last_check": now, "window": win_name}) + "\n")
    except OSError:
        pass
    return True


def econ_supply_tick(queue: Path, now: float | None = None, popen=None) -> bool:
    """t1167u (Nov 23 2026): every 30 min start econ_supply.py in the background (feeds can take ~3 min, the guard
    runs every minute and must not block). It compares verified economic progress with plan and rotates to the next
    untried discovery strategy when executable economic work is under the floor. Zero model calls."""
    import json as _json
    import subprocess as _sp
    import time as _time
    now = _time.time() if now is None else now
    state = Path(queue) / "state" / "econ-supply-state.json"
    lock = Path(queue) / "state" / "econ-supply.running"
    try:
        last = float(_json.loads(state.read_text()).get("last_check", 0))
    except (OSError, ValueError, TypeError):
        last = 0.0
    if now - last < 30 * 60:
        return False
    try:
        import reconnect_recovery as _rr
        if lock.exists() and not _rr.lock_is_stale(lock, now=now):
            return False
        if lock.exists():
            lock.unlink()
    except OSError:
        pass
    try:
        import reconnect_recovery as _rr
        _rr.write_running_lock(lock, now=now)
    except Exception:
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(str(now))
    script = Path(__file__).resolve().parent / "econ_supply.py"
    cmd = ["/bin/sh", "-c", f'/usr/bin/python3 "{script}" --queue "{queue}" >> "{queue}/econ-supply.log" 2>&1; rm -f "{lock}"']
    (popen or _sp.Popen)(cmd, stdin=_sp.DEVNULL, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, start_new_session=True)
    return True


def handoff_reconcile_tick(queue: Path, now: float | None = None, popen=None) -> bool:
    """Nov 26 2026 review: every 30 min reconcile Dots/Instinct apply batches against ATS confirmation mail in the
    background (Gmail read-only, about 15 s). Pauses an agent's apply batches under 20% confirmed. Zero model calls."""
    import subprocess as _sp
    import time as _time
    now = _time.time() if now is None else now
    stamp = Path(queue) / "state" / "handoff-reconcile.last"
    try:
        last = float(stamp.read_text().strip() or 0)
    except (OSError, ValueError):
        last = 0.0
    if now - last < 30 * 60:
        return False
    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(f"{now:.0f}\n")
    except OSError:
        return False
    script = Path(__file__).resolve().parent / "handoff_reconcile.py"
    if not script.is_file():
        return False
    cmd = ["/bin/sh", "-c", f'/usr/bin/python3 "{script}" --queue "{queue}" >> "{queue}/handoff-reconcile.log" 2>&1']
    (popen or _sp.Popen)(cmd, stdin=_sp.DEVNULL, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, start_new_session=True)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("queue", nargs="?", default=str(Path.home() / "agent-queue"))
    parser.add_argument("--queue", dest="queue_opt", help="Queue root (overrides positional)")
    parser.add_argument("--dry-run", action="store_true", help="Print actions; write nothing")
    parser.add_argument("--status", action="store_true", help="Print current snapshot and last log line")
    args = parser.parse_args()
    queue = Path(args.queue_opt or args.queue).expanduser().resolve()
    if args.status:
        print(status_line(queue))
        return 0
    result = run(queue, dry_run=args.dry_run)
    print(result["status"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
