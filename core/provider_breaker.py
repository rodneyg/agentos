"""Provider outage breaker driven by real runner log lines.

This is separate from the outcome breaker: user task failures do not imply an outage.
State is stored per provider under <state_dir>/provider-breaker/.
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
FAST_FAIL_SEC = 180

# Match line-shaped runner errors only. Narrative mentions in RESULT.json are ignored.
_ERROR = re.compile(
    r"^(?:ERROR|Error|error): (?:unexpected status (?:5\d\d|429)|stream error|.*error sending request|"
    r".*[Cc]onnection (?:refused|reset)|.*(?:timed out|timeout) (?:connecting|waiting for)|"
    r".*network is unreachable|.*Could not resolve host|.*upstream unavailable).*$",
    re.M,
)
_DOWN = re.compile(r"AGY_ERROR|Antigravity CLI \(agy\) is not installed|^ERROR: Antigravity", re.M)
_QUOTA = re.compile(r"^ERROR: You[’']ve hit your usage limit\b", re.M)
# Claude Code CLI prints API failures as "API Error: <status or reason>" at the start of a line.
_CLAUDE_ERROR = re.compile(
    r"^API Error: (?:5\d\d\b|429\b|Request timed out|Connection error|.*overloaded_error).*$", re.M)
_CLAUDE_QUOTA = re.compile(
    r"^(?:Claude AI usage limit reached\b|(?:5-hour|weekly|session|Opus) limit reached\b|"
    r"You[’']ve hit your (?:usage )?limit\b)", re.M)


def classify(log_path: Path, provider: str, returncode: int, run_seconds: float | None = None) -> str | None:
    """Classify a failed run from its own runner log as outage/quota, else None."""
    if returncode == 0 or not provider:
        return None
    try:
        with Path(log_path).open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 6000))
            text = f.read().decode(errors="replace")
    except OSError:
        return None
    provider = provider.lower()
    if provider in ("codex", "openai") and _QUOTA.search(text):
        return "quota"
    if provider == "claude" and _CLAUDE_QUOTA.search(text):
        return "quota"
    if ((provider in ("agy", "gemini") and _DOWN.search(text))
            or (provider == "claude" and _CLAUDE_ERROR.search(text)) or _ERROR.search(text)):
        if run_seconds is None or run_seconds <= FAST_FAIL_SEC:
            return "outage"
    return None


class ProviderBreaker:
    def __init__(self, state_dir: Path, fails_to_open: int = FAILS_TO_OPEN,
                 window_sec: int = WINDOW_SEC, base_cooldown: int = BASE_COOLDOWN_SEC,
                 max_cooldown: int = MAX_COOLDOWN_SEC):
        self.dir = Path(state_dir) / "provider-breaker"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.fails_to_open, self.window = fails_to_open, window_sec
        self.base, self.maximum = base_cooldown, max_cooldown

    def _path(self, provider: str) -> Path:
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", provider or ""):
            raise ValueError("invalid provider")
        return self.dir / (provider.lower() + ".json")

    def state(self, provider: str) -> dict:
        value = util.read_json(self._path(provider), default={})
        return value if isinstance(value, dict) else {}

    def allow(self, provider: str, now: dt.datetime | None = None) -> tuple[bool, str]:
        now = now or util.now()
        path = self._path(provider)
        with util.locked(path):
            s = self.state(provider)
            state = s.get("state", "closed")
            if state == "closed":
                return True, "closed"
            if state == "open" and now < util.parse_iso(s["retry_after"]):
                return False, "open until " + s["retry_after"]
            if state == "open":
                s.update(state="half_open", probe_started=util.iso(now))
                util.write_json(path, s)
                return True, "half_open probe"
            return False, "half_open probe already running"

    def record_failure(self, provider: str, kind: str = "outage", now: dt.datetime | None = None) -> dict:
        now = now or util.now()
        path = self._path(provider)
        with util.locked(path):
            s = self.state(provider)
            failures = [t for t in s.get("failures", []) if (now - util.parse_iso(t)).total_seconds() <= self.window]
            failures.append(util.iso(now))
            s["failures"] = failures
            if kind == "quota" or s.get("state") == "half_open" or len(failures) >= self.fails_to_open:
                trips = int(s.get("trips", 0)) + 1
                cooldown = min(self.base * (2 ** max(0, trips - 1)), self.maximum)
                s.update(state="open", trips=trips,
                         retry_after=util.iso(now + dt.timedelta(seconds=cooldown)), reason=kind)
            else:
                s.setdefault("state", "closed")
            s["updated"] = util.iso(now)
            util.write_json(path, s)
            return s

    def record_success(self, provider: str, now: dt.datetime | None = None) -> dict:
        now = now or util.now()
        path = self._path(provider)
        with util.locked(path):
            s = {"state": "closed", "failures": [], "trips": 0, "updated": util.iso(now)}
            util.write_json(path, s)
            return s
