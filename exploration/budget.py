"""Hard resource limits for isolated exploration work."""
from __future__ import annotations
import fcntl
import json
from pathlib import Path
from .isolation import assert_write_path

class BudgetError(RuntimeError):
    pass

MAX_EXPLORATION_SLOTS = 1
MIN_CORE_SLOTS = 2
MAX_QUOTA_FRACTION = 0.20


def reserve_slot(lock_dir: Path, *, active_core_slots: int, total_slots: int = 3,
                 requested_slots: int = 1, quota_fraction: float = 0.20,
                 grok_chat_turns: int = 0) -> Path:
    """Acquire the one exploration slot. The returned fd-owning context is lock file path."""
    if requested_slots != 1 or active_core_slots < MIN_CORE_SLOTS or total_slots != 3:
        raise BudgetError("exploration must use one slot while at least two of three remain for core")
    if quota_fraction > MAX_QUOTA_FRACTION or quota_fraction < 0:
        raise BudgetError("exploration quota exceeds its 20 percent slice")
    if grok_chat_turns != 0:
        raise BudgetError("live Grok chat turns are prohibited")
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
