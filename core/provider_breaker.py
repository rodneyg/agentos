"""Classify provider outages from runner logs and track provider cooldowns.

This complements :mod:`core.breaker`, which tracks lane outcomes. It deliberately
uses only captured log text and never probes a provider itself.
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

OUTAGE = re.compile(
    r"^(?:ERROR|Error|error): (?:unexpected status (?:5\d\d|429)|stream error|.*error sending request|"
    r".*[Cc]onnection (?:refused|reset)|.*(?:timed out|timeout) (?:connecting|waiting for)|"
    r".*network is unreachable|.*Could not resolve host|.*upstream unavailable).*$", re.M)
QUOTA = re.compile(r"^ERROR: You[\u2019']ve hit your usage limit\b.*$", re.M)
PROVIDER_DOWN = re.compile(r"AGY_ERROR|provider (?:is )?unavailable", re.I)


def classify_log(text: str, run_seconds: float | None = None) -> str | None:
    """Return ``quota`` or ``outage`` only for explicit runner error lines."""
    text = text or ""
    if QUOTA.search(text):
        return "quota"
    if PROVIDER_DOWN.search(text) or (OUTAGE.search(text) and
                                      (run_seconds is None or run_seconds <= FAST_FAIL_SEC)):
        return "outage"
    return None


class ProviderBreaker:
    """Persist provider outage state under ``<state_dir>/provider-breaker``."""

    def __init__(self, state_dir: Path, fails_to_open: int = FAILS_TO_OPEN,
                 base_backoff: int = BASE_BACKOFF_SEC, max_backoff: int = MAX_BACKOFF_SEC):
        self.dir = Path(state_dir) / "provider-breaker"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.fails_to_open = fails_to_open
        self.base = base_backoff
        self.maximum = max_backoff

    def _path(self, provider: str) -> Path:
        if not re.fullmatch(r"[a-z0-9_-]+", provider):
            raise ValueError("invalid provider")
        return self.dir / (provider + ".json")

    def state(self, provider: str) -> dict:
        state = util.read_json(self._path(provider), default={})
        return state if isinstance(state, dict) else {}

    def allow(self, provider: str, now: dt.datetime | None = None) -> tuple[bool, str]:
        if (self.dir / "DISABLED").exists():
            return True, "breaker disabled"
        now = now or util.now()
        path = self._path(provider)
        with util.locked(path):
            state = self.state(provider)
            phase = state.get("state", "closed")
            if phase == "closed":
                return True, "closed"
            retry = util.parse_iso(state["retry_after"])
            if phase == "open" and now >= retry:
                state.update(state="half_open", probe_started=util.iso(now))
                util.write_json(path, state)
                return True, "half_open probe"
            return False, "open until %s" % state["retry_after"]

    def record(self, provider: str, kind: str, now: dt.datetime | None = None) -> dict:
        """Record ``outage``, ``quota``, or ``verified`` and return current state."""
        if kind not in {"outage", "quota", "verified", "neutral"}:
            raise ValueError("unknown provider breaker event")
        now = now or util.now()
        path = self._path(provider)
        with util.locked(path):
            state = self.state(provider)
            state.setdefault("state", "closed")
            state.setdefault("failures", [])
            state.setdefault("backoff", self.base)
            state.setdefault("trips", 0)
            if kind == "verified":
                state.update(state="closed", failures=[], backoff=self.base, trips=0)
                state.pop("retry_after", None)
            elif kind in {"outage", "quota"}:
                stamp = now.timestamp()
                state["failures"] = [t for t in state["failures"] if stamp - t <= WINDOW_SEC] + [stamp]
                if kind == "quota" or state["state"] == "half_open" or len(state["failures"]) >= self.fails_to_open:
                    was_half_open = state["state"] == "half_open"
                    state["trips"] += 1
                    delay = min(self.maximum, state["backoff"] * (2 if was_half_open else 1))
                    state.update(state="open", backoff=delay,
                                 retry_after=util.iso(now + dt.timedelta(seconds=delay)), reason=kind)
            elif state["state"] == "half_open":
                state.update(state="open", retry_after=util.iso(now + dt.timedelta(seconds=self.base)))
            state["updated"] = util.iso(now)
            util.write_json(path, state)
            return state
