"""Fail-closed Mini yield check with injectable metrics.

The default APFS probe reads diskutil info plist fields without changing volume
state. Supply an APFS available-for-important-usage probe on machines where the
OS exposes purgeable capacity separately. Missing or unreadable values pause.
"""
from __future__ import annotations
import plistlib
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


def should_pause(probe) -> tuple[bool, str]:
    """Probe returns load_1m, memory_pressure, and apfs_usable_bytes."""
    try:
        m = probe()
        load = float(m["load_1m"])
        pressure = str(m["memory_pressure"]).strip().lower()
        disk = int(m["apfs_usable_bytes"])
        if load > 10:
            return True, "one-minute load exceeds 10"
        if pressure != "normal":
            return True, "memory pressure is not normal"
        if disk < 42 * 1024**3:
            return True, "usable APFS space is below 42 GiB"
        return False, "hardware headroom is available"
    except Exception as exc:
        return True, "hardware metrics unavailable: %s" % type(exc).__name__
