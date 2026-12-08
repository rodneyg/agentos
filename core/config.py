"""Load agentos.json and resolve paths. Everything personal comes from the pack it names."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULTS = {
    "pack": "example",
    "state_dir": ".agentos",
    "runner": "auto",
    "lanes": {},
    "resource_hold": {"pressure_hold_level": 2, "max_load": 12, "min_free_disk_gb": 50, "max_running_total": 4},
}


@dataclass
class Config:
    root: Path
    pack: str
    state_dir: Path
    runner: str
    raw: dict = field(default_factory=dict)

    @property
    def pack_dir(self) -> Path:
        override = os.environ.get("AGENTOS_PACK_DIR")
        if override:
            return Path(override).expanduser().resolve()
        return self.root / "packs" / self.pack


def find_root(start: Path | None = None) -> Path:
    env = os.environ.get("AGENTOS_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    here = (start or Path.cwd()).resolve()
    for p in [here, *here.parents]:
        if (p / "agentos.json").exists() or (p / "core" / "__init__.py").exists():
            return p
    return Path(__file__).resolve().parent.parent


def load(root: Path | None = None) -> Config:
    root = Path(root).resolve() if root else find_root()
    raw = dict(DEFAULTS)
    cfg_path = Path(os.environ.get("AGENTOS_CONFIG", root / "agentos.json"))
    if cfg_path.exists():
        user = json.loads(cfg_path.read_text())
        if isinstance(user.get("resource_hold"), dict):
            hold = dict(DEFAULTS["resource_hold"])
            hold.update(user["resource_hold"])
            user = dict(user, resource_hold=hold)
        raw.update(user)
    pack = os.environ.get("AGENTOS_PACK", raw["pack"])
    state = Path(os.environ.get("AGENTOS_STATE_DIR", raw["state_dir"])).expanduser()
    if not state.is_absolute():
        state = root / state
    runner = os.environ.get("AGENTOS_RUNNER", raw.get("runner", "auto"))
    return Config(root=root, pack=pack, state_dir=state, runner=runner, raw=raw)
