"""Per-lane outcome circuit breaker.

closed    launches allowed. FAILS_TO_OPEN consecutive failed outcomes open it. A verified outcome
          resets the count. Blocked or empty outcomes are neutral.
open      no launches for the lane until retry_after. The cooldown doubles per re-trip, capped.
half_open after retry_after exactly one probe launch: verified closes it, failed re-opens it.
State: <state_dir>/breaker/<lane>.json. A file named DISABLED in that folder turns it off.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from . import util

FAILS_TO_OPEN = 3
BASE_COOLDOWN_SEC = 30 * 60
MAX_COOLDOWN_SEC = 6 * 3600

# Only actual provider error lines count. Prose that mentions an old outage does not.
_PROVIDER_ERRORS = (
    re.compile(r"^(?:ERROR|Error|error): (?:unexpected status (?:5\d\d|429)|stream error|.*error sending request|.*[Cc]onnection (?:refused|reset)|.*(?:timed out|timeout) (?:connecting|waiting for)|.*network is unreachable|.*Could not resolve host|.*upstream unavailable).*$", re.M),
    re.compile(r"^AGY_ERROR\b|^Antigravity CLI \(agy\) is not installed|^ERROR: Antigravity", re.M),
)


def classify_provider_log(text: str, lane: str) -> str | None:
    """Return failed for a provider outage sample, otherwise None."""
    if lane not in {"headless", "screen", "browser-parallel", "cloud", "gemini"}:
        return None
    if any(pattern.search(text or "") for pattern in _PROVIDER_ERRORS):
        return "failed"
    return None


class Breaker:
    def __init__(self, state_dir: Path, fails_to_open: int = FAILS_TO_OPEN,
                 base_cooldown: int = BASE_COOLDOWN_SEC, max_cooldown: int = MAX_COOLDOWN_SEC):
        self.dir = Path(state_dir) / "breaker"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.fails_to_open = fails_to_open
        self.base = base_cooldown
        self.max = max_cooldown

    def _p(self, lane: str) -> Path:
        return self.dir / ("%s.json" % lane)

    def state(self, lane: str) -> dict:
        s = util.read_json(self._p(lane), default={})
        if not isinstance(s, dict):
            s = {}
        s.setdefault("state", "closed")
        s.setdefault("consecutive_failures", 0)
        s.setdefault("trips", 0)
        return s

    def _save(self, lane: str, s: dict) -> None:
        util.write_json(self._p(lane), s)

    def allow(self, lane: str, now: dt.datetime | None = None) -> tuple[bool, str]:
        if (self.dir / "DISABLED").exists():
            return True, "breaker disabled"
        now = now or util.now()
        with util.locked(self._p(lane)):
            s = self.state(lane)
            if s["state"] == "closed":
                return True, "closed"
            if s["state"] == "open":
                if now < util.parse_iso(s["retry_after"]):
                    return False, "open until %s" % s["retry_after"]
                s["state"] = "half_open"
                s["probe_started"] = util.iso(now)
                self._save(lane, s)
                return True, "half_open probe"
            return False, "half_open probe already running"

    def record(self, lane: str, outcome: str, now: dt.datetime | None = None) -> dict:
        """outcome: verified | failed | neutral"""
        now = now or util.now()
        with util.locked(self._p(lane)):
            s = self.state(lane)
            if outcome == "verified":
                s.update(state="closed", consecutive_failures=0, trips=0)
                s.pop("retry_after", None)
            elif outcome == "failed":
                s["consecutive_failures"] += 1
                if s["state"] == "half_open" or s["consecutive_failures"] >= self.fails_to_open:
                    s["trips"] += 1
                    cool = min(self.base * (2 ** (s["trips"] - 1)), self.max)
                    s["state"] = "open"
                    s["retry_after"] = util.iso(now + dt.timedelta(seconds=cool))
            elif s["state"] == "half_open":
                s["state"] = "open"  # neutral probe: wait another cooldown, no extra trip
                s["retry_after"] = util.iso(now + dt.timedelta(seconds=self.base))
            s["updated"] = util.iso(now)
            self._save(lane, s)
            return s

    def record_provider_log(self, lane: str, text: str,
                            now: dt.datetime | None = None) -> dict | None:
        """Feed recognized provider outage text into the lane breaker."""
        outcome = classify_provider_log(text, lane)
        if outcome is None:
            return None
        return self.record(lane, outcome, now)
