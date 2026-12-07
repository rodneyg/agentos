#!/usr/bin/env python3
"""10 GiB free-space floor plus a growth-based target buffer for the Mini dispatcher.

When free space drops below MIN_FREE_GIB, new launches are deferred, a DISK_LOW
flag is written, an alert is logged, and a macOS notification is shown at most
once per 30 minutes. When space recovers, the flag is cleared and a recovery
line is logged. Running jobs are left alone.

Target buffer = MIN_FREE_GIB + max(TARGET_MIN_EXTRA_GIB, GROWTH_MULTIPLIER *
worst observed overnight growth). Overnight growth is measured from sampled
df history (and backfilled cleanup/event logs), ignoring APFS purgeable jumps.
decide_cap is scaled down as free space falls from the target toward the floor.
The hard stop at the floor stays in dispatch ensure_disk_headroom.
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
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
HOME = Path.home()
QUEUE = Path(os.environ.get("AGENT_QUEUE", str(HOME / "agent-queue")))
MIN_FREE_GIB = 10.0
LAUNCH_DEFER_GIB = 10.5  # defer new launches above the hard floor; mark_low only below MIN_FREE_GIB
# Target buffer sits above the floor so we do not keep operating just above it.
TARGET_MIN_EXTRA_GIB = 8.0
GROWTH_MULTIPLIER = 2.0
# Rodney t1397u (Nov 25 2026): 10 GiB is the emergency floor only; operate at >= 50 GiB free.
OPERATING_MIN_GIB = 50.0
# A free-space drop of this size in under APFS_JUMP_MINUTES is treated as an
# APFS purgeable/snapshot swing, not agent-data growth.
APFS_JUMP_GIB = 8.0
APFS_JUMP_MINUTES = 30
SAMPLE_SECONDS = 10 * 60
FLAG = QUEUE / "DISK_LOW"
ALERT_LOG = QUEUE / "disk-alert.log"
NOTIFY_STATE = QUEUE / "dispatch" / "disk-notify.state"
NOTIFY_SECONDS = 30 * 60
SIM_ENV = "DISK_GUARD_SIMULATE_FREE_GIB"
HISTORY = QUEUE / "state" / "disk-free.tsv"
GROWTH_STATE = QUEUE / "state" / "disk-growth.json"
HISTORY_HEADER = "time_et\tavail_gib\tused_gib\ttotal_gib\tcap_factor\ttarget_gib\tnote\n"
# Fallback used only when history cannot be computed yet. Seeded from filtered
# overnight peak-to-trough on Nov 22-24 (typical recent nights ~12-20 GiB).
FALLBACK_WORST_OVERNIGHT_GIB = 20.0


def now_et() -> dt.datetime:
    return dt.datetime.now(ET)


def stamp() -> str:
    return now_et().strftime("%Y-%m-%d %H:%M:%S %Z")


def free_gib(simulate: float | None = None) -> float:
    if simulate is not None:
        return float(simulate)
    env = os.environ.get(SIM_ENV, "").strip()
    if env:
        return float(env)
    return shutil.disk_usage(HOME).free / (1024 ** 3)


def usage_tuple() -> tuple[float, float, float]:
    """Return (avail_gib, used_gib, total_gib) for HOME's volume."""
    env = os.environ.get(SIM_ENV, "").strip()
    if env:
        avail = float(env)
        return avail, 0.0, 0.0
    usage = shutil.disk_usage(HOME)
    scale = 1024 ** 3
    return usage.free / scale, usage.used / scale, usage.total / scale


def append_alert(line: str) -> None:
    ALERT_LOG.parent.mkdir(parents=True, exist_ok=True)
    with ALERT_LOG.open("a", encoding="utf-8") as fh:
        fh.write(line.rstrip() + "\n")


def last_notify() -> float:
    try:
        return float(NOTIFY_STATE.read_text().strip())
    except (OSError, ValueError):
        return 0.0


def record_notify() -> None:
    NOTIFY_STATE.parent.mkdir(parents=True, exist_ok=True)
    NOTIFY_STATE.write_text(f"{time.time():.0f}\n")


def notify(free: float) -> bool:
    if time.time() - last_notify() < NOTIFY_SECONDS:
        return False
    message = f"DISK LOW: {free:.1f} GiB free, new launches paused"
    try:
        subprocess.run(
            [
                "osascript",
                "-e",
                f'display notification "{message}" with title "Agent Queue disk"',
            ],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        record_notify()
        return True
    except OSError:
        return False


def write_flag(free: float) -> None:
    FLAG.write_text(
        f"since={stamp()}\nfree_gib={free:.2f}\nthreshold_gib={MIN_FREE_GIB:.1f}\n"
    )


def mark_low(free: float, do_notify: bool = True) -> str:
    existed = FLAG.exists()
    write_flag(free)
    line = f"{stamp()}  DISK LOW: {free:.2f} GiB free, new launches paused"
    if not existed:
        append_alert(line)
    notified = notify(free) if do_notify else False
    if existed and notified:
        append_alert(line + "  (re-notified)")
    return line


def mark_recovered(free: float) -> str | None:
    if not FLAG.exists():
        return None
    try:
        FLAG.unlink()
    except OSError:
        pass
    line = f"{stamp()}  DISK RECOVERED: {free:.2f} GiB free, new launches resumed"
    append_alert(line)
    return line


def sync(free: float | None = None, do_notify: bool = True) -> tuple[bool, float, str | None]:
    """Apply the floor to the current (or simulated) free space.

    Returns (is_low, free_gib, log_line_or_none).
    """
    value = free_gib(free)
    if value < MIN_FREE_GIB:
        return True, value, mark_low(value, do_notify=do_notify)
    return False, value, mark_recovered(value)


def is_low() -> bool:
    return FLAG.exists() or free_gib() < MIN_FREE_GIB


def below_launch_defer(free: float | None = None) -> bool:
    return free_gib(free) < LAUNCH_DEFER_GIB


def target_buffer_gib(worst_overnight: float | None = None) -> float:
    """max(50 GiB operating reserve, floor plus max(8 GiB, 2x worst observed overnight growth))."""
    if worst_overnight is None:
        state = load_growth_state()
        worst_overnight = float(state.get("worst_overnight_gib") or FALLBACK_WORST_OVERNIGHT_GIB)
    extra = max(TARGET_MIN_EXTRA_GIB, GROWTH_MULTIPLIER * max(0.0, float(worst_overnight)))
    return max(OPERATING_MIN_GIB, MIN_FREE_GIB + extra)


def cap_factor(free: float | None = None, target: float | None = None) -> float:
    """1.0 at or above the target buffer, 0.0 at or below the hard floor, linear between."""
    value = free_gib(free) if free is None else float(free)
    if target is None:
        target = target_buffer_gib()
    if value >= target:
        return 1.0
    if value <= MIN_FREE_GIB:
        return 0.0
    span = target - MIN_FREE_GIB
    if span <= 0:
        return 1.0 if value >= MIN_FREE_GIB else 0.0
    return max(0.0, min(1.0, (value - MIN_FREE_GIB) / span))


def apply_disk_throttle(
    headless_cap: int,
    browser_cap: int | None = None,
    free: float | None = None,
) -> tuple[int, int | None, dict]:
    """Scale caps as free space approaches the target. Zero only at or below the floor."""
    value = free_gib(free) if free is None else float(free)
    if free is None:
        guard_tick()  # MO-16: early warning and early prune before the floor
    target = target_buffer_gib()
    factor = cap_factor(value, target=target)
    meta = {
        "free_gib": value,
        "target_gib": target,
        "factor": factor,
        "throttled": factor < 1.0,
        "bp_throttled": False,
        "floor_gib": MIN_FREE_GIB,
    }
    if factor >= 1.0:
        return int(headless_cap), browser_cap, meta
    if factor <= 0.0 or value < MIN_FREE_GIB:
        new_browser = 0 if browser_cap is not None else None
        meta["bp_throttled"] = browser_cap not in (None, 0)
        return 0, new_browser, meta
    new_headless = max(1, int(headless_cap * factor))
    new_browser = browser_cap
    if browser_cap is not None:
        if browser_cap <= 0:
            new_browser = 0
        else:
            new_browser = max(1, int(browser_cap * factor))
            meta["bp_throttled"] = new_browser < browser_cap
    return new_headless, new_browser, meta


# ---------------------------------------------------------------------------
# MO-16 (Nov 28 2026 disk-full incident): the floor only throttled launches. Nothing warned before cap 0 and
# nothing pruned early, so the disk went from 9.7 GiB to 0.1 GiB in 35 minutes and the Mini hit a watchdog panic.
# Early warning: below warn_gib write DISK_WARN and an events.log line (once per transition).
# Early prune: below prune_below_gib run the existing regenerable-only disk_cleanup (caches, finished-job build
# output, queue scratch past retention, rotated logs), rate-limited, with a dry-run preview logged first.
# Retention lives in state/disk-retention.json so it can be tuned without code changes.
# ---------------------------------------------------------------------------
WARN_FLAG = QUEUE / "DISK_WARN"
EVENTS = QUEUE / "events.log"
RETENTION_PATH = QUEUE / "state" / "disk-retention.json"
PRUNE_STATE = QUEUE / "state" / "disk-guard-prune.stamp"
RETENTION_DEFAULTS = {
    "warn_gib": 25.0,
    "warn_clear_gib": 28.0,
    "prune_below_gib": 25.0,
    "prune_min_gap_sec": 600,
    "scratch_age_hours": 48,
    "log_rotate_mb": 8,
}


def retention() -> dict:
    cfg = dict(RETENTION_DEFAULTS)
    try:
        data = json.loads(RETENTION_PATH.read_text())
        if isinstance(data, dict):
            for key, default in RETENTION_DEFAULTS.items():
                if key in data:
                    cfg[key] = type(default)(data[key])
    except (OSError, ValueError, TypeError):
        pass
    return cfg


def _event(kind: str, detail: str) -> None:
    try:
        with EVENTS.open("a", encoding="utf-8") as fh:
            fh.write(f"{now_et().strftime('%Y-%m-%d %H:%M:%S')} ET\twatchdog\t{kind}\t{detail}\n")
    except OSError:
        pass


def check_warn(free: float | None = None, cfg: dict | None = None) -> str:
    """Return 'warn', 'cleared' or 'ok'. Writes DISK_WARN and logs disk-warn once per transition."""
    cfg = cfg or retention()
    value = free_gib(free) if free is None else float(free)
    if value < cfg["warn_gib"]:
        existed = WARN_FLAG.exists()
        WARN_FLAG.write_text(f"since={stamp()}\nfree_gib={value:.2f}\nwarn_gib={cfg['warn_gib']:.1f}\nfloor_gib={MIN_FREE_GIB:.1f}\n")
        if not existed:
            _event("disk-warn", f"free_gib={value:.2f} below warn {cfg['warn_gib']:.1f} GiB (floor {MIN_FREE_GIB:.1f}); early prune armed")
            append_alert(f"{stamp()}  DISK WARN: {value:.2f} GiB free (warn {cfg['warn_gib']:.1f}, floor {MIN_FREE_GIB:.1f})")
        return "warn"
    if WARN_FLAG.exists() and value >= cfg["warn_clear_gib"]:
        try:
            WARN_FLAG.rename(QUEUE / "DISK_WARN.cleared")
        except OSError:
            pass
        _event("disk-warn-cleared", f"free_gib={value:.2f} at or above {cfg['warn_clear_gib']:.1f} GiB")
        return "cleared"
    return "ok"


def maybe_prune(free: float | None = None, cfg: dict | None = None, dry_run: bool = False, runner=None) -> dict:
    """Below prune_below_gib, run the regenerable-only cleanup (dry-run preview first). Rate-limited."""
    cfg = cfg or retention()
    value = free_gib(free) if free is None else float(free)
    if value >= cfg["prune_below_gib"]:
        return {"ran": False, "reason": "above-threshold"}
    try:
        last = float(PRUNE_STATE.read_text().strip())
    except (OSError, ValueError):
        last = 0.0
    if time.time() - last < cfg["prune_min_gap_sec"]:
        return {"ran": False, "reason": "rate-limited"}
    if runner is None:
        import disk_cleanup as _dc
        runner = _dc.run
    PRUNE_STATE.parent.mkdir(parents=True, exist_ok=True)
    PRUNE_STATE.write_text(f"{time.time():.0f}\n")
    runner(dry_run=True)  # writes the dry-run preview log (tools/disk-cleanup.dry-run.log)
    if not dry_run:
        runner(dry_run=False)
    after = free_gib() if free is None else value
    _event("disk-early-prune", f"before_gib={value:.2f} after_gib={after:.2f} dry_run={dry_run}")
    return {"ran": True, "before": value, "after": after}


def guard_tick(free: float | None = None) -> dict:
    """One call per dispatch pass / launchd sample: early warning plus early prune. Never raises."""
    out = {}
    try:
        cfg = retention()
        out["warn"] = check_warn(free, cfg)
        if out["warn"] == "warn":
            out["prune"] = maybe_prune(free, cfg)
    except Exception as error:  # noqa: BLE001
        out["error"] = f"{type(error).__name__}: {error}"
    return out


def _parse_ts(text: str) -> dt.datetime | None:
    raw = text.strip()
    if len(raw) >= 19:
        try:
            return dt.datetime.strptime(raw[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    return None


def load_history() -> list[tuple[dt.datetime, float]]:
    rows: list[tuple[dt.datetime, float]] = []
    if not HISTORY.is_file():
        return rows
    try:
        lines = HISTORY.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return rows
    for line in lines[1:] if lines and lines[0].startswith("time_et") else lines:
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        when = _parse_ts(parts[0])
        try:
            avail = float(parts[1])
        except ValueError:
            continue
        if when is not None:
            rows.append((when, avail))
    return rows


def append_history_row(
    when: dt.datetime | None,
    avail: float,
    used: float = 0.0,
    total: float = 0.0,
    factor: float | None = None,
    target: float | None = None,
    note: str = "sample",
) -> None:
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    if not HISTORY.is_file() or HISTORY.stat().st_size == 0:
        HISTORY.write_text(HISTORY_HEADER, encoding="utf-8")
    when = when or now_et()
    ts = when.strftime("%Y-%m-%d %H:%M:%S ET")
    if target is None:
        target = target_buffer_gib()
    if factor is None:
        factor = cap_factor(avail, target=target)
    with HISTORY.open("a", encoding="utf-8") as fh:
        fh.write(
            f"{ts}\t{avail:.2f}\t{used:.2f}\t{total:.2f}\t{factor:.3f}\t{target:.2f}\t{note}\n"
        )


def last_sample_age_seconds() -> float:
    rows = load_history()
    if not rows:
        return 1e9
    last = rows[-1][0]
    if last.tzinfo is None:
        last = last.replace(tzinfo=ET)
    return (now_et() - last.astimezone(ET)).total_seconds()


def sample_df(force: bool = False, note: str = "sample") -> dict | None:
    """Append a df sample at most every SAMPLE_SECONDS unless force=True."""
    if not force and last_sample_age_seconds() < SAMPLE_SECONDS:
        return None
    avail, used, total = usage_tuple()
    target = target_buffer_gib()
    factor = cap_factor(avail, target=target)
    append_history_row(now_et(), avail, used, total, factor, target, note)
    return {
        "avail_gib": avail,
        "used_gib": used,
        "total_gib": total,
        "cap_factor": factor,
        "target_gib": target,
    }


def _is_apfs_jump(hours: float, drop: float) -> bool:
    return hours > 0 and hours <= (APFS_JUMP_MINUTES / 60.0) and drop >= APFS_JUMP_GIB


def overnight_key(when: dt.datetime) -> str | None:
    """Night starting date (the 20:00 date) or None if outside 20:00-08:00."""
    hour = when.hour
    if hour >= 20:
        return when.date().isoformat()
    if hour < 8:
        return (when.date() - dt.timedelta(days=1)).isoformat()
    return None


def filtered_growth(samples: list[tuple[dt.datetime, float]]) -> tuple[float, float]:
    """Return (summed_filtered_consumption, filtered_peak_to_trough)."""
    if len(samples) < 2:
        return 0.0, 0.0
    ordered = sorted(samples, key=lambda row: row[0])
    consumed = 0.0
    peak = ordered[0][1]
    max_drop = 0.0
    for (t0, v0), (t1, v1) in zip(ordered, ordered[1:]):
        hours = max((t1 - t0).total_seconds() / 3600.0, 0.0)
        drop = v0 - v1
        if drop > 0 and _is_apfs_jump(hours, drop):
            # Restart the peak; APFS purgeable swings are not comparable.
            peak = v1
            continue
        if drop > 0:
            consumed += drop
        if v1 > peak:
            peak = v1
        max_drop = max(max_drop, peak - v1)
    return consumed, max_drop


def compute_growth(samples: list[tuple[dt.datetime, float]] | None = None) -> dict:
    """Compute hourly and overnight growth from history samples."""
    rows = samples if samples is not None else load_history()
    nights: dict[str, list[tuple[dt.datetime, float]]] = {}
    for when, avail in rows:
        key = overnight_key(when)
        if key:
            nights.setdefault(key, []).append((when, avail))

    night_rows = []
    worst_peak = 0.0
    worst_sum = 0.0
    worst_night = ""
    for key in sorted(nights):
        summed, peak = filtered_growth(nights[key])
        night_rows.append({"night": key, "summed_gib": round(summed, 2), "peak_to_trough_gib": round(peak, 2)})
        if peak > worst_peak:
            worst_peak = peak
            worst_night = key
        worst_sum = max(worst_sum, summed)

    rates: list[float] = []
    ordered = sorted(rows, key=lambda row: row[0])
    for (t0, v0), (t1, v1) in zip(ordered, ordered[1:] if ordered else []):
        hours = (t1 - t0).total_seconds() / 3600.0
        drop = v0 - v1
        if hours < 5 / 60.0 or drop <= 0.05 or _is_apfs_jump(hours, drop):
            continue
        rates.append(drop / hours)
    rates.sort()

    def pct(values: list[float], p: float) -> float:
        if not values:
            return 0.0
        idx = min(len(values) - 1, max(0, int(round((len(values) - 1) * p))))
        return values[idx]

    worst_overnight = worst_peak if worst_peak > 0 else FALLBACK_WORST_OVERNIGHT_GIB
    target = target_buffer_gib(worst_overnight)
    state = {
        "computed_at": stamp(),
        "samples": len(rows),
        "worst_overnight_gib": round(worst_overnight, 2),
        "worst_overnight_night": worst_night,
        "worst_overnight_summed_gib": round(worst_sum, 2),
        "median_gib_per_hour": round(pct(rates, 0.5), 3),
        "p90_gib_per_hour": round(pct(rates, 0.9), 3),
        "mean_gib_per_hour": round(sum(rates) / len(rates), 3) if rates else 0.0,
        "nights": night_rows,
        "target_gib": round(target, 2),
        "floor_gib": MIN_FREE_GIB,
        "formula": "target = floor + max(8, 2 * worst_filtered_overnight_peak_to_trough)",
    }
    return state


def save_growth_state(state: dict) -> None:
    GROWTH_STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = GROWTH_STATE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.replace(GROWTH_STATE)


def load_growth_state() -> dict:
    if not GROWTH_STATE.is_file():
        return {}
    try:
        return json.loads(GROWTH_STATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def backfill_history_from_logs(queue: Path | None = None) -> int:
    """Seed disk-free.tsv from cleanup and events logs when history is thin."""
    root = queue or QUEUE
    existing = {(row[0].strftime("%Y-%m-%d %H:%M:%S"), round(row[1], 2)) for row in load_history()}
    added = 0
    cleanup = root / "tools" / "disk-cleanup.log"
    header = re.compile(
        r"^(20\d\d-\d\d-\d\d \d\d:\d\d:\d\d) \S+\s+mode=(\S+)\s+freed_gib=([0-9.]+)\s+"
        r"before_free_gib=([0-9.]+)\s+after_free_gib=([0-9.]+)"
    )
    if cleanup.is_file():
        try:
            text = cleanup.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        for line in text.splitlines():
            match = header.match(line)
            if not match:
                continue
            when = _parse_ts(match.group(1))
            if when is None:
                continue
            before = float(match.group(4))
            after = float(match.group(5))
            key_b = (when.strftime("%Y-%m-%d %H:%M:%S"), round(before, 2))
            if key_b not in existing:
                append_history_row(when, before, note="cleanup-before")
                existing.add(key_b)
                added += 1
            when_after = when + dt.timedelta(seconds=5)
            key_a = (when_after.strftime("%Y-%m-%d %H:%M:%S"), round(after, 2))
            if key_a not in existing:
                append_history_row(when_after, after, note="cleanup-after")
                existing.add(key_a)
                added += 1
    events = root / "events.log"
    ev_ts = re.compile(r"^(20\d\d-\d\d-\d\d \d\d:\d\d:\d\d)")
    ev_val = re.compile(r"free_gib=([0-9.]+)")
    ev_val2 = re.compile(r"\bfree ([0-9.]+) GiB")
    if events.is_file():
        try:
            with events.open(encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if "free_gib=" not in line and " GiB" not in line:
                        continue
                    match_ts = ev_ts.match(line)
                    if not match_ts:
                        continue
                    when = _parse_ts(match_ts.group(1))
                    if when is None:
                        continue
                    match_val = ev_val.search(line) or ev_val2.search(line)
                    if not match_val:
                        continue
                    try:
                        avail = float(match_val.group(1))
                    except ValueError:
                        continue
                    key = (when.strftime("%Y-%m-%d %H:%M:%S"), round(avail, 2))
                    if key in existing:
                        continue
                    append_history_row(when, avail, note="events")
                    existing.add(key)
                    added += 1
        except OSError:
            pass
    return added


def refresh_growth(queue: Path | None = None) -> dict:
    backfill_history_from_logs(queue)
    state = compute_growth()
    if state["samples"] == 0:
        state["worst_overnight_gib"] = FALLBACK_WORST_OVERNIGHT_GIB
        state["target_gib"] = target_buffer_gib(FALLBACK_WORST_OVERNIGHT_GIB)
    save_growth_state(state)
    return state


def main() -> int:
    parser = argparse.ArgumentParser(description="Check or simulate the 10 GiB disk floor")
    parser.add_argument("--simulate-free-gib", type=float, default=None)
    parser.add_argument("--no-notify", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--sample", action="store_true", help="Append a df sample if 10 minutes have passed")
    parser.add_argument("--force-sample", action="store_true")
    parser.add_argument("--backfill", action="store_true", help="Seed history from cleanup and events logs")
    parser.add_argument("--refresh-growth", action="store_true")
    args = parser.parse_args()
    if args.backfill:
        added = backfill_history_from_logs()
        print(f"backfilled={added} history={HISTORY}")
    if args.sample or args.force_sample:
        if args.simulate_free_gib is None:
            print(f"guard_tick={guard_tick()}")
        row = sample_df(force=args.force_sample)
        if row:
            print(
                f"sampled avail_gib={row['avail_gib']:.2f} used_gib={row['used_gib']:.2f} "
                f"target_gib={row['target_gib']:.2f} cap_factor={row['cap_factor']:.3f}"
            )
        else:
            print("sample skipped (too soon)")
    if args.refresh_growth or args.backfill:
        state = refresh_growth()
        print(
            f"worst_overnight_gib={state['worst_overnight_gib']:.2f} "
            f"target_gib={state['target_gib']:.2f} median_gib_per_hour={state['median_gib_per_hour']:.3f}"
        )
        return 0
    if args.status and args.simulate_free_gib is None:
        value = free_gib()
        target = target_buffer_gib()
        factor = cap_factor(value, target=target)
        print(
            f"free_gib={value:.2f} threshold={MIN_FREE_GIB:.1f} target={target:.2f} "
            f"cap_factor={factor:.3f} flag={FLAG.exists()} "
            f"low={value < MIN_FREE_GIB or FLAG.exists()}"
        )
        return 0
    if args.sample or args.force_sample:
        return 0
    low, value, line = sync(args.simulate_free_gib, do_notify=not args.no_notify)
    print(f"free_gib={value:.2f} threshold={MIN_FREE_GIB:.1f} low={low} flag={FLAG.exists()}")
    if line:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
