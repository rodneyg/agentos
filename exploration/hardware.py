"""Fail-closed Mini yield check with injectable metrics.

The default APFS probe reads diskutil info plist fields without changing volume
state. Supply an APFS available-for-important-usage probe on machines where the
OS exposes purgeable capacity separately. Missing or unreadable values pause.
"""
from __future__ import annotations
import plistlib
import re
import subprocess

class HardwareProbeError(RuntimeError):
    pass


def apfs_usable_bytes() -> int:
    """Read root APFS capacity through diskutil, without modifying the volume."""
    raw = subprocess.run(["diskutil", "info", "-plist", "/"], check=True, capture_output=True).stdout
    info = plistlib.loads(raw)
    for key in ("APFSContainerFree", "FreeSpace", "ContainerFreeSpace"):
        value = info.get(key)
        if isinstance(value, (int, float)):
            return int(value)
    raise HardwareProbeError("diskutil did not report usable APFS bytes")


# Dec 9 2026 (Rodney via Chief of Staff): exploration runs only while load1 < 10 AND swap free >= 1024 MB.
LOAD_MAX_EXCLUSIVE = 10.0
SWAP_FREE_MIN_MB = 1024.0


def swap_free_mb() -> float:
    """Free swap in MB from sysctl vm.swapusage. Raises when unreadable (callers fail closed)."""
    out = subprocess.run(["/usr/sbin/sysctl", "-n", "vm.swapusage"], check=True, capture_output=True, text=True).stdout
    m = re.search(r"free\s*=\s*([0-9.]+)([MG])", out)
    if not m:
        raise HardwareProbeError("sysctl did not report free swap")
    v = float(m.group(1))
    return v * 1024.0 if m.group(2) == "G" else v


def should_pause(probe) -> tuple[bool, str]:
    """Probe returns load_1m, memory_pressure, and apfs_usable_bytes."""
    try:
        m = probe()
        load = float(m["load_1m"])
        pressure = str(m["memory_pressure"]).strip().lower()
        disk = int(m["apfs_usable_bytes"])
        if load >= LOAD_MAX_EXCLUSIVE:
            return True, "one-minute load is not under 10"
        if "swap_free_mb" not in m:
            raise HardwareProbeError("probe did not report swap_free_mb")
        if float(m["swap_free_mb"]) < SWAP_FREE_MIN_MB:
            return True, "free swap is below 1024 MB"
        if pressure != "normal":
            return True, "memory pressure is not normal"
        if disk < 42 * 1024**3:
            return True, "usable APFS space is below 42 GiB"
        return False, "hardware headroom is available"
    except Exception as exc:
        return True, "hardware metrics unavailable: %s" % type(exc).__name__
