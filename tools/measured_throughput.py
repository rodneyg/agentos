#!/usr/bin/env python3
"""Measured throughput: actual minutes per task versus ESTIMATE_MIN.

Rodney (Nov 20 2026, t1085u): size overnight supply from what the lanes
actually complete, not from estimate counts. Measured Nov 18 to 20: tasks
finish in about 15 to 30 percent of their ESTIMATE_MIN, so estimate-minute
coverage overstates real runway by 4x to 6x.

Source: dispatch/outcomes.tsv (id, start, end, status, ...). Stream comes from
pipeline_ahead.classify_folder on the task folder (home or queue). The ratio is
sum(actual) / sum(estimate) over runs in the window, per stream, with an overall
fallback, clamped to [MIN_RATIO, MAX_RATIO]. Fewer than MIN_SAMPLES runs falls
back to the overall ratio, then to 1.0 (so a fresh or empty queue keeps the
old estimate behavior and unit tests with temp queues are unaffected).

Writes dispatch/measured-throughput.json (cache, refreshed after CACHE_SEC).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

ET = dt.timezone(dt.timedelta(hours=-5))
WINDOW_DAYS = 7
MIN_SAMPLES = 8
MIN_RATIO = 0.05
MAX_RATIO = 1.5
CACHE_SEC = 600
STREAMS = ("jobs", "revenue", "distribution", "product", "opportunity")
CACHE_REL = "dispatch/measured-throughput.json"


def _folder_index(home: Path, queue: Path) -> dict[str, Path]:
    idx: dict[str, Path] = {}
    for root in (home, queue / "ready", queue / "next-queue", queue / "running"):
        if not root.is_dir():
            continue
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            m = re.match(r"((?:T|OS)-[\w]+?)(?:-|$)", entry.name)
            if m and entry.is_dir():
                idx.setdefault(m.group(1), entry)
    return idx


def _estimate(folder: Path | None) -> int | None:
    if not folder:
        return None
    try:
        return int((folder / "ESTIMATE_CALIBRATED" if (folder / "ESTIMATE_CALIBRATED").is_file() else folder / "ESTIMATE_MIN").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def _parse(ts: str) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(ts)
    except ValueError:
        return None


def compute(queue: Path, home: Path | None = None, now: dt.datetime | None = None,
            window_days: int = WINDOW_DAYS) -> dict:
    import pipeline_ahead as pa
    queue = Path(queue)
    home = Path(home) if home else Path.home()
    now = now or dt.datetime.now(tz=ET)
    cut = now - dt.timedelta(days=window_days)
    idx = _folder_index(home, queue)
    lanes_by_id: dict[str, str] = {}
    att = queue / "dispatch" / "attempts.tsv"
    if att.is_file():
        for ln in att.read_text(errors="replace").splitlines()[1:]:
            c = ln.split("\t")
            if len(c) > 3:
                lanes_by_id[c[0]] = c[3]
    acc = {s: [0.0, 0.0, 0] for s in STREAMS}  # actual, estimate, n
    lane_acc: dict[str, list] = {}
    recent: dict[str, list] = {s: [] for s in STREAMS}  # (end_ts, actual_min)
    out = queue / "dispatch" / "outcomes.tsv"
    if out.is_file():
        for ln in out.read_text(errors="replace").splitlines():
            c = ln.split("\t")
            if len(c) < 4 or not c[0].startswith("T-"):
                continue
            s, e = _parse(c[1]), _parse(c[2])
            if not s or not e or e < cut:
                continue
            if s.tzinfo is None:
                s = s.replace(tzinfo=ET)
            if e.tzinfo is None:
                e = e.replace(tzinfo=ET)
            mins = max(0.0, (e - s).total_seconds() / 60.0)
            folder = idx.get(c[0])
            est = _estimate(folder)
            stream = pa.classify_folder(folder) if folder else None
            lane = lanes_by_id.get(c[0], "headless")
            la = lane_acc.setdefault(lane, [0.0, 0])
            la[0] += mins
            la[1] += 1
            if stream in acc and est:
                acc[stream][0] += mins
                acc[stream][1] += est
                acc[stream][2] += 1
                recent[stream].append((e.timestamp(), mins))
    tot_a = sum(v[0] for v in acc.values())
    tot_e = sum(v[1] for v in acc.values())
    n_all = sum(v[2] for v in acc.values())
    overall = None
    if n_all >= MIN_SAMPLES and tot_e > 0:
        overall = min(MAX_RATIO, max(MIN_RATIO, tot_a / tot_e))
    ratios = {}
    for s, (a, e, n) in acc.items():
        if n >= MIN_SAMPLES and e > 0:
            ratios[s] = round(min(MAX_RATIO, max(MIN_RATIO, a / e)), 3)
    # Consumption: measured machine-minutes completed per hour, last 6 h.
    since = (now - dt.timedelta(hours=6)).timestamp()
    consume = {}
    for s in STREAMS:
        rows = [m for t, m in recent[s] if t >= since]
        consume[s] = {"tasks_per_h": round(len(rows) / 6.0, 2),
                      "machine_min_per_h": round(sum(rows) / 6.0, 2)}
    return {
        "when": now.strftime("%Y-%m-%d %H:%M:%S ET"),
        "window_days": window_days,
        "samples": n_all,
        "overall_ratio": round(overall, 3) if overall else None,
        "ratio_by_stream": ratios,
        "consumption_6h": consume,
        "lane_mean_min": {k: {"runs": v[1], "mean_min": round(v[0] / v[1], 2)}
                          for k, v in lane_acc.items() if v[1]},
    }


def load(queue: Path, home: Path | None = None, refresh: bool = False,
         now: dt.datetime | None = None) -> dict:
    queue = Path(queue)
    path = queue / CACHE_REL
    if not refresh:
        try:
            if time.time() - path.stat().st_mtime < CACHE_SEC:
                return json.loads(path.read_text())
        except (OSError, ValueError):
            pass
    data = compute(queue, home=home, now=now)
    # Only persist for the real queue root to keep temp-queue tests hermetic.
    try:
        if (queue / "dispatch").is_dir():
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2) + "\n")
            tmp.replace(path)
    except OSError:
        pass
    return data


def ratio_for(queue: Path, stream: str | None, home: Path | None = None) -> float:
    data = load(queue, home=home)
    r = (data.get("ratio_by_stream") or {}).get(stream or "")
    if r is None:
        r = data.get("overall_ratio")
    return float(r) if r else 1.0


def measured_minutes(queue: Path, folder: Path, home: Path | None = None) -> float:
    """Expected real minutes for a task folder: ESTIMATE_MIN times measured ratio."""
    import pipeline_ahead as pa
    est = _estimate(folder) or pa.DEFAULT_EST
    return est * ratio_for(queue, pa.classify_folder(folder), home=home)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--days", type=int, default=WINDOW_DAYS)
    args = ap.parse_args(argv)
    data = compute(Path(args.queue), window_days=args.days)
    # refresh cache too
    load(Path(args.queue), refresh=True)
    print(json.dumps(data, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
