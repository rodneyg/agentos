"""Lane caps and the resource hold.

A lane is a named group of tickets with a cap on how many run at once (for example one Claude
job, three Codex jobs). On top of lane caps there is a global total cap and a hold that refuses
new launches while memory pressure is high, the load average is high, or free disk is low.
"""
from __future__ import annotations

import os
import platform
import re
import subprocess
from pathlib import Path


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


def pressure_level() -> int | None:
    """macOS memory pressure: 1 normal, 2 warn, 4 critical. None if unknown."""
    fake = os.environ.get("AGENTOS_FAKE_PRESSURE")
    if fake:
        return {"normal": 1, "warn": 2, "critical": 4}.get(fake, int(fake) if fake.isdigit() else None)
    if platform.system() != "Darwin":
        return None
    try:
        return int(subprocess.run(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"],
                                  capture_output=True, text=True, timeout=5).stdout.strip())
    except Exception:
        return None


def memory_pressure_critical() -> bool:
    return pressure_level() == 4


def load_average() -> float | None:
    fake = os.environ.get("AGENTOS_FAKE_LOAD")
    if fake is not None:
        return float(fake)
    try:
        return os.getloadavg()[0]
    except (OSError, AttributeError):
        return None


def free_disk_gb(path: str = "/") -> float | None:
    fake = os.environ.get("AGENTOS_FAKE_DISK_GB")
    if fake is not None:
        return float(fake)
    try:
        if platform.system() == "Darwin":  # includes purgeable space, same as Finder and diskutil
            out = subprocess.run(["diskutil", "info", "-plist", path], capture_output=True, timeout=10).stdout
            m = re.search(rb"<key>APFSContainerFree</key>\s*<integer>(\d+)</integer>", out)
            if m:
                return int(m.group(1)) / 1e9
        st = os.statvfs(path)
        return st.f_bavail * st.f_frsize / 1e9
    except OSError:
        return None


def _meminfo() -> dict[str, int]:
    info = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            info[k] = int(v.strip().split()[0])
    return info


def ram_available_mb() -> float | None:
    """Free RAM in MB. AGENTOS_FAKE_RAM_MB overrides the live reading."""
    fake = os.environ.get("AGENTOS_FAKE_RAM_MB")
    if fake is not None:
        return float(fake)
    try:
        if platform.system() == "Darwin":
            # sysctl exposes installed RAM, not free RAM. Unknown free RAM is not a hold.
            return None
        return _meminfo().get("MemAvailable", 0) / 1024.0
    except Exception:
        return None


def swap_total_mb() -> float | None:
    """Swap installed, in MB. Zero means the machine has no swap device."""
    fake = os.environ.get("AGENTOS_FAKE_SWAP_TOTAL_MB")
    if fake is not None:
        return float(fake)
    try:
        if platform.system() == "Darwin":
            return None
        return _meminfo().get("SwapTotal", 0) / 1024.0
    except Exception:
        return None


def swap_free_mb() -> float | None:
    """Swap still free, in MB. None if unknown."""
    fake = os.environ.get("AGENTOS_FAKE_SWAP_FREE_MB")
    if fake is not None:
        return float(fake)
    used = os.environ.get("AGENTOS_FAKE_SWAP_MB")
    total = os.environ.get("AGENTOS_FAKE_SWAP_TOTAL_MB")
    if used is not None and total is not None:
        return max(0.0, float(total) - float(used))
    try:
        if platform.system() == "Darwin":
            return None
        return _meminfo().get("SwapFree", 0) / 1024.0
    except Exception:
        return None


def hold_is_load_or_swap(reason: str | None) -> bool:
    """True when a resource hold is the load average or the swap cap, which preemption can clear."""
    if not reason:
        return False
    text = reason.lower()
    return text.startswith("load ") or text.startswith("swap ")


def lane_priority(lanes_cfg: dict, name: str) -> int:
    """Higher runs first. An explicit priority wins; a high-RAM lane otherwise outranks a normal one."""
    cfg = (lanes_cfg or {}).get(name) or {}
    if "priority" in cfg:
        return int(cfg["priority"])
    if cfg.get("high_ram"):
        return 100
    return 0


def pause_dir(state_dir) -> Path:
    return Path(state_dir) / "lane_holds"


def paused_lane_names(state_dir) -> set[str]:
    d = pause_dir(state_dir)
    if not d.exists():
        return set()
    return {p.name[:-7] for p in d.glob("*.paused") if p.name.endswith(".paused")}


def clear_lane_pauses(state_dir) -> None:
    d = pause_dir(state_dir)
    if not d.exists():
        return
    for p in d.glob("*.paused"):
        p.unlink()


def resource_hold(cfg_hold: dict) -> str | None:
    """Return a reason string when new launches must wait, else None.

    Gates, in order: live memory pressure (warn or critical), 1-minute load average, free disk.
    Swap used is only a secondary hint and is off by default, because macOS keeps swap allocated
    (standing rule, Dec 7 2026). Set "swap_is_gate": true to make swap a gate again.
    AGENTOS_IGNORE_RESOURCE_HOLD=1 skips every hold for one run.
    """
    if os.environ.get("AGENTOS_IGNORE_RESOURCE_HOLD") == "1":
        return None
    lvl = pressure_level()
    warn = int(cfg_hold.get("pressure_hold_level", 2))
    if lvl is not None and lvl >= warn:
        return "memory pressure level %d" % lvl
    max_load = cfg_hold.get("max_load")
    if max_load is not None:
        la = load_average()
        if la is not None and la >= float(max_load):
            return "load %.1f over %s" % (la, max_load)
    min_disk = cfg_hold.get("min_free_disk_gb")
    if min_disk is not None:
        fd = free_disk_gb(cfg_hold.get("disk_path", "/"))
        if fd is not None and fd < float(min_disk):
            return "free disk %.0f GB under %s GB" % (fd, min_disk)
    if cfg_hold.get("swap_is_gate") and cfg_hold.get("max_swap_mb") is not None:
        used = swap_used_mb()
        if used is not None and used > float(cfg_hold["max_swap_mb"]):
            return "swap %.0f MB over cap %s MB" % (used, cfg_hold["max_swap_mb"])
    return None


def open_lanes(lanes_cfg: dict, running: list[dict], max_total: int | None,
               paused: set[str] | None = None) -> set[str]:
    """Lanes that still have a free slot. Lanes not in config get cap 1.

    Paused lanes (preempted for a higher-priority job) are closed until the pause is cleared.
    """
    if max_total is not None and len(running) >= int(max_total):
        return set()
    counts: dict[str, int] = {}
    for t in running:
        counts[t["lane"]] = counts.get(t["lane"], 0) + 1
    names = set(lanes_cfg) | {"default"}
    held = paused or set()
    out = set()
    for name in names:
        if name in held:
            continue
        cap = int((lanes_cfg.get(name) or {}).get("cap", 1))
        if counts.get(name, 0) < cap:
            out.add(name)
    return out
