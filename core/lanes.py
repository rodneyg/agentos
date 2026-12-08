"""Lane caps and the resource hold.

A lane is a named group of tickets with a cap on how many run at once (for example one Claude
job, three Codex jobs). On top of lane caps there is a global total cap and a hold that refuses
new launches while the machine is swapping or under memory pressure.
"""
from __future__ import annotations

import os
import platform
import re
import subprocess


def swap_used_mb() -> float | None:
    """Swap in use, in MB. macOS via sysctl, Linux via /proc/meminfo. None if unknown."""
    override = os.environ.get("AGENTOS_FAKE_SWAP_MB")
    if override is not None:
        return float(override)
    try:
        if platform.system() == "Darwin":
            out = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True, timeout=5).stdout
            m = re.search(r"used = ([\d.]+)([MG])", out)
            if m:
                v = float(m.group(1))
                return v * 1024 if m.group(2) == "G" else v
        else:
            info = {}
            with open("/proc/meminfo") as f:
                for line in f:
                    k, v = line.split(":", 1)
                    info[k] = int(v.strip().split()[0])
            return (info.get("SwapTotal", 0) - info.get("SwapFree", 0)) / 1024.0
    except Exception:
        return None
    return None


def memory_pressure_critical() -> bool:
    if os.environ.get("AGENTOS_FAKE_PRESSURE") == "critical":
        return True
    if platform.system() != "Darwin":
        return False
    try:
        out = subprocess.run(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"],
                             capture_output=True, text=True, timeout=5).stdout.strip()
        return out in ("4",)  # 1 normal, 2 warn, 4 critical
    except Exception:
        return False


def resource_hold(cfg_hold: dict) -> str | None:
    """Return a reason string when new launches must wait, else None."""
    max_swap = cfg_hold.get("max_swap_mb")
    if max_swap is not None:
        used = swap_used_mb()
        if used is not None and used > float(max_swap):
            return "swap %.0f MB over cap %s MB" % (used, max_swap)
    if memory_pressure_critical():
        return "memory pressure critical"
    return None


def open_lanes(lanes_cfg: dict, running: list[dict], max_total: int | None) -> set[str]:
    """Lanes that still have a free slot. Lanes not in config get cap 1."""
    if max_total is not None and len(running) >= int(max_total):
        return set()
    counts: dict[str, int] = {}
    for t in running:
        counts[t["lane"]] = counts.get(t["lane"], 0) + 1
    names = set(lanes_cfg) | {"default"}
    out = set()
    for name in names:
        cap = int((lanes_cfg.get(name) or {}).get("cap", 1))
        if counts.get(name, 0) < cap:
            out.add(name)
    return out
