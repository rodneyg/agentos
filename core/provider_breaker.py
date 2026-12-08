"""Provider outage breaker driven by real runner log errors.

This complements the outcome breaker: a failed ticket says what happened to work,
while a matching transport or provider error says the runner may be unavailable.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from . import util

WINDOW_SEC = 10 * 60
FAILS_TO_OPEN = 3
BASE_BACKOFF_SEC = 5 * 60
MAX_BACKOFF_SEC = 60 * 60
FAST_FAIL_SEC = 180

# Match error records, not arbitrary mentions of an outage in model output.
OUTAGE_LINE = re.compile(
    r"^(?:ERROR|Error|error):\s*(?:unexpected status (?:5\d\d|429)|"
    r"stream error|.*error sending request|.*connection (?:refused|reset)|"
    r".*(?:timed out|timeout) (?:connecting|waiting for)|.*network is unreachable|"
    r".*could not resolve host|.*upstream unavailable)\b.*$",
    re.IGNORECASE | re.MULTILINE,
)


def classify_log(text: str, run_seconds: float | None = None) -> str | None:
    """Return ``outage`` only for fast failures with a provider error log line."""
    if run_seconds is not None and run_seconds > FAST_FAIL_SEC:
        return None
    return "outage" if OUTAGE_LINE.search(text or "") else None


class ProviderBreaker:
    def __init__(self, state_dir: Path, fails_to_open: int = FAILS_TO_OPEN,
                 base_backoff: int = BASE_BACKOFF_SEC, max_backoff: int = MAX_BACKOFF_SEC):
        self.dir = Path(state_dir) / "provider-breaker"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.fails_to_open = fails_to_open
        self.base = base_backoff
        self.max = max_backoff

    def _path(self, provider: str) -> Path:
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+", provider or ""):
            raise ValueError("invalid provider name")
        return self.dir / (provider + ".json")

    def state(self, provider: str) -> dict:
        state = util.read_json(self._path(provider), default={})
        if not isinstance(state, dict) or state.get("state", "closed") not in ("closed", "open", "half_open"):
            return {}
        if not isinstance(state.get("failures", []), list):
            state["failures"] = []
        if state.get("state") in ("open", "half_open"):
            try:
                util.parse_iso(state["retry_after"])
            except (KeyError, TypeError, ValueError):
                return {}
        return state

    def allow(self, provider: str, now: dt.datetime | None = None) -> tuple[bool, str]:
        now = now or util.now()
        path = self._path(provider)
        with util.locked(path):
            state = self.state(provider)
            status = state.get("state", "closed")
            if status == "closed":
                return True, "closed"
            retry_after = util.parse_iso(state["retry_after"])
            if now < retry_after:
                return False, "open until " + state["retry_after"]
            if status == "open":
                state.update(state="half_open", probe_started=util.iso(now))
                util.write_json(path, state)
                return True, "half_open probe"
            return False, "half_open probe already running"

    def record_log(self, provider: str, text: str, run_seconds: float | None = None,
                   now: dt.datetime | None = None) -> dict | None:
        kind = classify_log(text, run_seconds)
        if kind is None:
            return None
        now = now or util.now()
        path = self._path(provider)
        stamp = now.timestamp()
        with util.locked(path):
            state = self.state(provider)
            failures = [v for v in state.get("failures", [])
                        if isinstance(v, (int, float)) and stamp - v <= WINDOW_SEC]
            failures.append(stamp)
            status = state.get("state", "closed")
            state.update(failures=failures, last_failure=util.iso(now))
            if status == "half_open" or len(failures) >= self.fails_to_open:
                trips = int(state.get("trips", 0)) + 1
                prior = int(state.get("backoff", self.base))
                backoff = min(self.max, prior if status != "half_open" else prior * 2)
                state.update(state="open", trips=trips, backoff=backoff,
                             retry_after=util.iso(now + dt.timedelta(seconds=backoff)))
                util.write_json(path, state)
            else:
                state.setdefault("state", "closed")
                state.setdefault("trips", 0)
                state.setdefault("backoff", self.base)
                util.write_json(path, state)
            return state

    def record_success(self, provider: str, now: dt.datetime | None = None) -> None:
        now = now or util.now()
        path = self._path(provider)
        with util.locked(path):
            state = self.state(provider)
            if state.get("state") == "closed" and not state.get("failures"):
                return
            util.write_json(path, {"state": "closed", "failures": [], "trips": 0,
                                   "backoff": self.base, "last_success": util.iso(now)})

    def record_neutral(self, provider: str, now: dt.datetime | None = None) -> None:
        """A non-outage probe gives the provider another cooldown without a trip."""
        now = now or util.now()
        path = self._path(provider)
        with util.locked(path):
            state = self.state(provider)
            if state.get("state") == "half_open":
                state.update(state="open", retry_after=util.iso(now + dt.timedelta(seconds=self.base)))
                util.write_json(path, state)
