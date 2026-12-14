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
LOG_WINDOW_SEC = 10 * 60
LOG_FAILS_TO_OPEN = 3
LOG_BASE_COOLDOWN_SEC = 5 * 60
LOG_MAX_COOLDOWN_SEC = 60 * 60
LOG_FAST_FAIL_SEC = 180

LANE_PROVIDER = {"default": "codex", "headless": "codex", "screen": "codex",
                 "browser-parallel": "codex", "gemini": "agy"}
CODEX_QUOTA = re.compile(r"^ERROR: You[’']ve hit your usage limit\b.*$", re.M)
CODEX_RESET = re.compile(r"try again at ([A-Z][a-z]{2}) (\d{1,2})(?:st|nd|rd|th)?, (\d{4}) (\d{1,2}):(\d{2}) ?([AP]M)", re.I)
OUTAGE = re.compile(
    r"^(?:ERROR|Error|error): (?:unexpected status (?:5\d\d|429)|stream error|.*error sending request|"
    r".*[Cc]onnection (?:refused|reset)|.*(?:timed out|timeout) (?:connecting|waiting for)|.*network is unreachable|"
    r".*Could not resolve host|.*upstream unavailable).*$", re.M)
AGY_DOWN = re.compile(r"AGY_ERROR|Antigravity CLI \(agy\) is not installed|^ERROR: Antigravity", re.M)
MONTHS = {m: i for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}


def provider_for_lane(lane: str) -> str | None:
    return LANE_PROVIDER.get((lane or "default").strip().lower())


def parse_codex_reset(text: str, now: dt.datetime | None = None) -> dt.datetime | None:
    match = CODEX_RESET.search(text or "")
    if not match:
        return None
    mon, day, year, hour, minute, ampm = match.groups()
    mon, ampm = mon.title(), ampm.upper()
    hour = int(hour) % 12 + (12 if ampm == "PM" else 0)
    try:
        reset = dt.datetime(int(year), MONTHS[mon], int(day), hour, int(minute),
                            tzinfo=(now or util.now()).tzinfo)
    except (KeyError, ValueError):
        return None
    now = now or util.now()
    return reset if reset > now else None


def classify_log_text(lane: str, status: str, log_text: str,
                      run_seconds: float | None = None) -> tuple[str, str, dt.datetime | None] | None:
    """Classify real runner error lines for the provider outage breaker."""
    provider = provider_for_lane(lane)
    if not provider or str(status).upper() == "SUCCESS":
        return None
    text = log_text or ""
    if provider == "codex":
        if CODEX_QUOTA.search(text):
            return provider, "quota", parse_codex_reset(text)
        if OUTAGE.search(text) and (run_seconds is None or run_seconds <= LOG_FAST_FAIL_SEC):
            return provider, "outage", None
    elif AGY_DOWN.search(text) or (OUTAGE.search(text) and
                                   (run_seconds is None or run_seconds <= LOG_FAST_FAIL_SEC)):
        return provider, "outage", None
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

    def record_log_failure(self, lane: str, kind: str, reset_after: dt.datetime | None = None,
                           now: dt.datetime | None = None) -> dict:
        """Record a classified provider log failure using bounded outage backoff."""
        now = now or util.now()
        with util.locked(self._p(lane)):
            s = self.state(lane)
            failures = [x for x in s.get("log_failures", [])
                        if (now - util.parse_iso(x)).total_seconds() <= LOG_WINDOW_SEC]
            failures.append(util.iso(now))
            s["log_failures"] = failures
            s["last_log_failure"] = {"at": util.iso(now), "kind": kind}
            opened = kind == "quota" or s["state"] == "half_open" or len(failures) >= LOG_FAILS_TO_OPEN
            if opened:
                trips = int(s.get("log_trips", 0)) + 1
                cooldown = min(LOG_BASE_COOLDOWN_SEC * (2 ** (trips - 1)), LOG_MAX_COOLDOWN_SEC)
                retry_after = reset_after if kind == "quota" and reset_after else now + dt.timedelta(seconds=cooldown)
                s.update(state="open", retry_after=util.iso(retry_after), log_trips=trips,
                         log_reason="provider %s %s" % (provider_for_lane(lane), kind))
                s.pop("probe_started", None)
            s["updated"] = util.iso(now)
            self._save(lane, s)
            return s

    def replay_log(self, lane: str, status: str, log_text: str,
                   run_seconds: float | None = None, now: dt.datetime | None = None) -> dict | None:
        """Classify a captured runner log and update the provider lane state when relevant."""
        match = classify_log_text(lane, status, log_text, run_seconds)
        if not match:
            return None
        provider, kind, _ = match
        reset_after = parse_codex_reset(log_text, now) if kind == "quota" else None
        return self.record_log_failure(provider, kind, reset_after, now)
