"""Provider outage breaker driven by explicit runner log errors.

This complements the outcome breaker: it shares an outage across lanes that use
the same provider, while ordinary task failures remain lane-local.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from . import util

FAILS_TO_OPEN = 3
WINDOW_SEC = 10 * 60
BASE_COOLDOWN_SEC = 5 * 60
MAX_COOLDOWN_SEC = 60 * 60

# Anchoring prevents reports, quoted lessons, and user content from tripping it.
OUTAGE_LINE = re.compile(
    r"^(?:ERROR|Error|error): (?:unexpected status (?:5\d\d|429)\b|"
    r"stream error\b|.*error sending request\b|.*[Cc]onnection (?:refused|reset)\b|"
    r".*(?:timed out|timeout) (?:connecting|waiting for)\b|.*network is unreachable\b|"
    r".*Could not resolve host\b|.*upstream unavailable\b).*$",
    re.M,
)
PROVIDER_MARKER = re.compile(
    r"^(?:AGY_ERROR\b|Antigravity CLI \(agy\) is not installed\b|"
    r"ERROR: Antigravity\b|ERROR: You[\u2019']ve hit your usage limit\b).*$",
    re.M,
)


def classify_log(text: str, outcome: str = "failed") -> str | None:
    """Return ``outage`` only for explicit provider errors in a failed run."""
    if str(outcome).lower() in ("success", "verified", "done"):
        return None
    text = text or ""
    if PROVIDER_MARKER.search(text) or OUTAGE_LINE.search(text):
        return "outage"
    return None


class ProviderBreaker:
    def __init__(self, state_dir: Path, fails_to_open: int = FAILS_TO_OPEN,
                 base_cooldown: int = BASE_COOLDOWN_SEC,
                 max_cooldown: int = MAX_COOLDOWN_SEC):
        self.dir = Path(state_dir) / "provider-breaker"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.fails_to_open = fails_to_open
        self.base = base_cooldown
        self.max = max_cooldown

    def _path(self, provider: str) -> Path:
        safe = re.sub(r"[^a-zA-Z0-9_.-]", "_", str(provider))
        if not safe or safe in (".", ".."):
            raise ValueError("invalid provider")
        return self.dir / (safe + ".json")

    def state(self, provider: str) -> dict:
        s = util.read_json(self._path(provider), default={})
        if not isinstance(s, dict):
            s = {}
        s.setdefault("state", "closed")
        s.setdefault("failures", [])
        s.setdefault("trips", 0)
        return s

    def allow(self, provider: str, now: dt.datetime | None = None) -> tuple[bool, str]:
        if (self.dir / "DISABLED").exists():
            return True, "provider breaker disabled"
        now = now or util.now()
        path = self._path(provider)
        with util.locked(path):
            state = self.state(provider)
            if state["state"] == "closed":
                return True, "closed"
            if state["state"] == "open":
                if now < util.parse_iso(state["retry_after"]):
                    return False, "open until %s" % state["retry_after"]
                state["state"] = "half_open"
                state["probe_started"] = util.iso(now)
                self._save(provider, state)
                return True, "half_open probe"
            return False, "half_open probe already running"

    def record_failure(self, provider: str, kind: str, now: dt.datetime | None = None) -> dict:
        now = now or util.now()
        path = self._path(provider)
        with util.locked(path):
            state = self.state(provider)
            failures = state.get("failures")
            if not isinstance(failures, list):
                failures = []
            failures = [x for x in failures if isinstance(x, str)]
            cutoff = now - dt.timedelta(seconds=WINDOW_SEC)
            recent = []
            for item in failures:
                try:
                    if util.parse_iso(item) >= cutoff:
                        recent.append(item)
                except (TypeError, ValueError):
                    continue
            failures = recent
            failures.append(util.iso(now))
            state["failures"] = failures
            should_open = state["state"] == "half_open" or len(failures) >= self.fails_to_open
            if should_open:
                try:
                    trips = int(state.get("trips", 0)) + 1
                except (TypeError, ValueError):
                    trips = 1
                cooldown = min(self.base * (2 ** (trips - 1)), self.max)
                state.update(state="open", trips=trips,
                             retry_after=util.iso(now + dt.timedelta(seconds=cooldown)),
                             last_failure={"kind": kind, "at": util.iso(now)})
                state.pop("probe_started", None)
            state["updated"] = util.iso(now)
            self._save(provider, state)
            return state

    def record_success(self, provider: str, now: dt.datetime | None = None) -> dict:
        now = now or util.now()
        path = self._path(provider)
        with util.locked(path):
            prior = self.state(provider)
            state = {"state": "closed", "failures": [], "trips": 0,
                     "last_success": util.iso(now), "updated": util.iso(now)}
            self._save(provider, state)
            return {**prior, **state}

    def _save(self, provider: str, state: dict) -> None:
        util.write_json(self._path(provider), state)
