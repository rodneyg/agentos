"""Provider outage breaker driven by runner log text, separate from task outcomes."""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from . import util

FAILURES_TO_OPEN = 3
BASE_COOLDOWN_SEC = 30 * 60
MAX_COOLDOWN_SEC = 6 * 3600

# Match explicit provider/runtime outage lines, not arbitrary ticket failures or prose.
_ERROR_PATTERNS = (
    re.compile(r"(?:^|\b)(?:claude\s+)?api\s+error\b", re.I),
    re.compile(r"\b(?:resource_exhausted|rate[_ -]?limit(?:ed)?)\b", re.I),
    re.compile(r"\b(?:provider|runner)\s+(?:unavailable|overloaded|outage)\b", re.I),
    re.compile(r"\b(?:connection|upstream)\s+(?:reset|timeout|timed out|unavailable)\b", re.I),
    re.compile(r"\b(?:usage limit|quota exceeded|temporarily unavailable)\b", re.I),
)


def is_provider_failure(line: str) -> bool:
    """Return true only for recognizable provider/runtime outage log lines."""
    value = str(line or "").strip()
    return bool(value and any(pattern.search(value) for pattern in _ERROR_PATTERNS))


def classify_log(lines) -> list[str]:
    """Return only sample lines classified as provider failures."""
    if isinstance(lines, str):
        lines = lines.splitlines()
    return [line for line in lines if is_provider_failure(line)]


class ProviderBreaker:
    """Per-provider circuit breaker with one half-open probe after cooldown."""

    def __init__(self, state_dir: Path, failures_to_open: int = FAILURES_TO_OPEN,
                 base_cooldown: int = BASE_COOLDOWN_SEC, max_cooldown: int = MAX_COOLDOWN_SEC):
        self.dir = Path(state_dir) / "provider_breaker"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.failures_to_open = failures_to_open
        self.base = base_cooldown
        self.maximum = max_cooldown

    def _path(self, provider: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(provider)).strip("._") or "unknown"
        return self.dir / (safe + ".json")

    def state(self, provider: str) -> dict:
        value = util.read_json(self._path(provider), default={})
        if not isinstance(value, dict):
            value = {}
        value.setdefault("state", "closed")
        value.setdefault("consecutive_failures", 0)
        value.setdefault("trips", 0)
        return value

    def _save(self, provider: str, state: dict) -> None:
        util.write_json(self._path(provider), state)

    def allow(self, provider: str, now: dt.datetime | None = None) -> tuple[bool, str]:
        if (self.dir / "DISABLED").exists():
            return True, "provider breaker disabled"
        now = now or util.now()
        with util.locked(self._path(provider)):
            state = self.state(provider)
            if state["state"] == "closed":
                return True, "closed"
            if state["state"] == "open":
                if now < util.parse_iso(state["retry_after"]):
                    return False, "provider open until %s" % state["retry_after"]
                state["state"] = "half_open"
                state["probe_started"] = util.iso(now)
                self._save(provider, state)
                return True, "half_open probe"
            return False, "half_open probe already running"

    def record_log(self, provider: str, text: str, now: dt.datetime | None = None) -> dict:
        """Record a runner log; non-outage lines are neutral."""
        return self.record(provider, "failed" if classify_log(text) else "neutral", now)

    def record(self, provider: str, outcome: str, now: dt.datetime | None = None) -> dict:
        """Record failed, verified, or neutral provider evidence."""
        now = now or util.now()
        with util.locked(self._path(provider)):
            state = self.state(provider)
            if outcome == "verified":
                state.update(state="closed", consecutive_failures=0, trips=0)
                state.pop("retry_after", None)
            elif outcome == "failed":
                state["consecutive_failures"] += 1
                if state["state"] == "half_open" or state["consecutive_failures"] >= self.failures_to_open:
                    state["trips"] += 1
                    cooldown = min(self.base * (2 ** (state["trips"] - 1)), self.maximum)
                    state["state"] = "open"
                    state["retry_after"] = util.iso(now + dt.timedelta(seconds=cooldown))
            elif state["state"] == "half_open":
                state["state"] = "open"
                state["retry_after"] = util.iso(now + dt.timedelta(seconds=self.base))
            state["updated"] = util.iso(now)
            self._save(provider, state)
            return state
