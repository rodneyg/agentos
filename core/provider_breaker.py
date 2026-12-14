"""Provider outage breaker driven by runner log text.

This complements the lane outcome breaker: only recognizable transport or provider
failures trip it, while ordinary task failures and narrative mentions stay neutral.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from . import util

WINDOW_SEC = 10 * 60
FAILS_TO_OPEN = 3
BASE_COOLDOWN_SEC = 5 * 60
MAX_COOLDOWN_SEC = 60 * 60
OUTAGE_LINE = re.compile(
    r"^(?:ERROR|Error|error): (?:unexpected status (?:5\d\d|429)|stream error|"
    r".*error sending request|.*connection (?:refused|reset)|.*(?:timed out|timeout) "
    r"(?:connecting|waiting for)|.*network is unreachable|.*could not resolve host|"
    r".*upstream unavailable|.*service unavailable).*$",
    re.IGNORECASE | re.MULTILINE,
)


class ProviderBreaker:
    def __init__(self, state_dir: Path, fails_to_open: int = FAILS_TO_OPEN,
                 base_cooldown: int = BASE_COOLDOWN_SEC, max_cooldown: int = MAX_COOLDOWN_SEC):
        self.dir = Path(state_dir) / "provider-breaker"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.fails_to_open = fails_to_open
        self.base = base_cooldown
        self.max = max_cooldown

    def _path(self, provider: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", provider.lower())
        return self.dir / (safe + ".json")

    def state(self, provider: str) -> dict:
        state = util.read_json(self._path(provider), default={})
        return state if isinstance(state, dict) else {}

    def allow(self, provider: str, now: dt.datetime | None = None) -> tuple[bool, str]:
        now = now or util.now()
        path = self._path(provider)
        with util.locked(path):
            state = self.state(provider)
            until = state.get("retry_after")
            if state.get("state") == "half_open":
                return False, "provider %s outage breaker probe already running" % provider
            if state.get("state") != "open" or not until:
                return True, "closed"
            retry = util.parse_iso(until)
            if now < retry:
                return False, "provider %s outage breaker open until %s" % (provider, until)
            state.update(state="half_open", probe_started=util.iso(now))
            util.write_json(path, state)
            return True, "half_open probe"

    def record_log(self, provider: str, log_path: Path, now: dt.datetime | None = None) -> dict:
        """Replay a runner log and update breaker state only for a real outage line."""
        try:
            text = Path(log_path).read_text(errors="replace")
        except OSError:
            return self.state(provider)
        matches = list(OUTAGE_LINE.finditer(text))
        now = now or util.now()
        path = self._path(provider)
        with util.locked(path):
            state = self.state(provider)
            if not matches:
                if state.get("state") == "half_open":
                    state.update(state="closed", failures=[], trips=0, updated=util.iso(now))
                    state.pop("retry_after", None)
                    state.pop("probe_started", None)
                    util.write_json(path, state)
                return state
            failures = state.get("failures", [])
            if not isinstance(failures, list):
                failures = []
            cutoff = now.timestamp() - WINDOW_SEC
            failures = [stamp for stamp in failures if isinstance(stamp, (int, float)) and stamp >= cutoff]
            failures.append(now.timestamp())
            state.update(failures=failures, updated=util.iso(now), last_error=matches[-1].group(0).strip()[:240])
            was_probe = state.get("state") == "half_open"
            if len(failures) >= self.fails_to_open or was_probe:
                trips = int(state.get("trips", 0)) + (1 if was_probe or not state.get("trips") else 0)
                cooldown = min(self.base * (2 ** max(0, trips - 1)), self.max)
                state.update(state="open", trips=trips,
                             retry_after=util.iso(now + dt.timedelta(seconds=cooldown)))
                state.pop("probe_started", None)
            else:
                state.setdefault("state", "closed")
                state.setdefault("trips", 0)
            util.write_json(path, state)
            return state
