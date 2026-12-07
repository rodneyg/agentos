#!/usr/bin/env python3
"""Alert Rodney and Chief of Staff if Spotlight CPU stays above 100% for 10 minutes.

Samples mds_stores, mds, and mdworker processes. State lives in
dispatch/spotlight-cpu.state. Uses tools/raise_alert.py (kind SPOTLIGHT)
so the monitor brief and iMessage path are the same as other system
alerts. Tests inject CPU samples and never call ps or iMessage.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import time
from pathlib import Path

THRESHOLD = 100.0
HOLD_SECONDS = 10 * 60
STATE_NAME = Path("dispatch") / "spotlight-cpu.state"


def _queue(queue: Path | str | None = None) -> Path:
    if queue is not None:
        return Path(queue)
    return Path(os.environ.get("AGENT_QUEUE", str(Path.home() / "agent-queue")))


def sample_cpu(runner=None) -> float:
    """Return combined %CPU for Spotlight metadata processes."""
    if runner is not None:
        return float(runner())
    try:
        out = subprocess.check_output(
            ["ps", "-axo", "pcpu,ucomm"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except (subprocess.CalledProcessError, OSError):
        return 0.0
    total = 0.0
    for line in out.splitlines()[1:]:
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        cpu_s, comm = parts
        name = comm.strip()
        if name in {"mds", "mds_stores"} or name.startswith("mdworker") or name.startswith("mdbulkimport"):
            try:
                total += float(cpu_s)
            except ValueError:
                continue
    return total


def _read_state(path: Path) -> dict:
    data = {}
    if not path.is_file():
        return data
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                key, val = line.split("=", 1)
                data[key.strip()] = val.strip()
    except OSError:
        return {}
    return data


def _write_state(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(f"{key}={data[key]}\n" for key in data)
    path.write_text(body, encoding="utf-8")


def check(
    queue: Path | str,
    now: float | None = None,
    cpu: float | None = None,
    raise_fn=None,
    clear_fn=None,
    hold_seconds: int = HOLD_SECONDS,
    threshold: float = THRESHOLD,
) -> dict:
    queue = Path(queue)
    ts = time.time() if now is None else float(now)
    try:
        import sendwindow_quiet as _sw
        if _sw.in_quiet_window(ts):
            value = sample_cpu() if cpu is None else float(cpu)
            return {
                "cpu": value,
                "alerted": False,
                "cleared": False,
                "high": False,
                "skipped": "sendwindow quiet 5:45-7:30 ET",
            }
    except Exception:
        pass
    value = sample_cpu() if cpu is None else float(cpu)
    state_path = queue / STATE_NAME
    state = _read_state(state_path)
    result = {"cpu": value, "alerted": False, "cleared": False, "high": value > threshold}
    if value <= threshold:
        if state.get("first_high"):
            result["cleared"] = True
            if clear_fn is not None:
                clear_fn(queue)
            else:
                try:
                    from raise_alert import clear_alert
                    clear_alert(queue, "SPOTLIGHT")
                except Exception:
                    flag = queue / "ALERT-SPOTLIGHT.flag"
                    if flag.exists():
                        flag.rename(queue / "ALERT-SPOTLIGHT.flag.cleared")
        _write_state(state_path, {"last_cpu": f"{value:.1f}", "last_check": f"{ts:.0f}"})
        return result

    first = state.get("first_high")
    if not first:
        first = f"{ts:.0f}"
    try:
        first_ts = float(first)
    except ValueError:
        first_ts = ts
        first = f"{ts:.0f}"
    elapsed = ts - first_ts
    new_state = {
        "first_high": first,
        "last_cpu": f"{value:.1f}",
        "last_check": f"{ts:.0f}",
    }
    if elapsed >= hold_seconds:
        reason = (
            f"Spotlight mds CPU {value:.0f}% for 10+ min. "
            "Agent work roots should have .metadata_never_index; never_index.py applies them."
        )
        result["alerted"] = True
        result["reason"] = reason
        new_state["alerted_at"] = f"{ts:.0f}"
        if raise_fn is not None:
            raise_fn(queue, reason)
        else:
            try:
                from raise_alert import raise_alert
                raise_alert(queue, "SPOTLIGHT", reason)
            except Exception as error:
                result["error"] = str(error)
    _write_state(state_path, new_state)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Watch Spotlight CPU and raise a 10-minute alert")
    parser.add_argument("--queue", default="")
    parser.add_argument("--simulate-cpu", type=float, default=None)
    parser.add_argument("--now", type=float, default=None)
    parser.add_argument("--hold-seconds", type=int, default=HOLD_SECONDS)
    parser.add_argument("--no-alert", action="store_true")
    args = parser.parse_args(argv)
    queue = Path(args.queue) if args.queue else _queue()
    raise_fn = (lambda q, r: None) if args.no_alert else None
    clear_fn = (lambda q: None) if args.no_alert else None
    result = check(
        queue,
        now=args.now,
        cpu=args.simulate_cpu,
        raise_fn=raise_fn,
        clear_fn=clear_fn,
        hold_seconds=args.hold_seconds,
    )
    print(
        f"cpu={result['cpu']:.1f} high={result['high']} "
        f"alerted={result['alerted']} cleared={result['cleared']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
