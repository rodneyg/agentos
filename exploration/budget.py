"""Hard resource limits for isolated exploration work."""
from __future__ import annotations
import fcntl
import json
from pathlib import Path
from .isolation import assert_write_path
from .hardware import should_pause

class BudgetError(RuntimeError):
    pass

MAX_EXPLORATION_SLOTS = 1
MIN_CORE_SLOTS = 2
MAX_QUOTA_FRACTION = 0.20


def live_probe() -> dict:
    import os
    from .hardware import apfs_usable_bytes, swap_free_mb
    import subprocess
    lvl = subprocess.run(["/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"], capture_output=True, text=True).stdout.strip()
    return {"load_1m": os.getloadavg()[0], "memory_pressure": "normal" if lvl in ("", "1") else "warn",
            "apfs_usable_bytes": apfs_usable_bytes(), "swap_free_mb": swap_free_mb()}


def reserve_slot(lock_dir: Path, *, active_core_slots: int, total_slots: int = 3,
                 requested_slots: int = 1, quota_fraction: float = 0.20,
                 grok_chat_turns: int = 0, probe=None) -> Path:
    """Acquire the one exploration slot. The returned fd-owning context is lock file path."""
    if requested_slots != 1 or active_core_slots < MIN_CORE_SLOTS or total_slots != 3:
        raise BudgetError("exploration must use one slot while at least two of three remain for core")
    if quota_fraction > MAX_QUOTA_FRACTION or quota_fraction < 0:
        raise BudgetError("exploration quota exceeds its 20 percent slice")
    if grok_chat_turns != 0:
        raise BudgetError("live Grok chat turns are prohibited")
    # Dec 9 2026: the slot is only granted while the Mini has headroom (load1 < 10 and swap free >= 1024 MB).
    # probe=None uses the live Mini probe. Missing or unreadable metrics refuse the slot (fail closed).
    paused, why = should_pause(probe if probe is not None else live_probe)
    if paused:
        raise BudgetError("exploration paused by hardware gate: " + why)
    lock_dir = Path(lock_dir)
    lock_dir.mkdir(parents=True, exist_ok=True)
    path = assert_write_path(lock_dir / "slot.lock", lock_dir)
    f = open(path, "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        f.close()
        raise BudgetError("an exploration slot is already active") from exc
    f.seek(0)
    f.truncate()
    f.write(json.dumps({"slots": 1, "core_reserved": 2, "quota_fraction": quota_fraction, "grok_chat_turns": 0}))
    f.flush()
    return _Slot(path, f)

class _Slot:
    def __init__(self, path, handle): self.path, self.handle = path, handle
    def __enter__(self): return self
    def __exit__(self, *_):
        fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        self.handle.close()
