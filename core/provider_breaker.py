"""Provider outage breaker driven by runner log text, separate from outcomes."""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from . import util

WINDOW_SEC = 10 * 60
FAILS_TO_OPEN = 3
BASE_BACKOFF_SEC = 5 * 60
MAX_BACKOFF_SEC = 60 * 60
PROBE_STALE_SEC = 45 * 60
FAST_FAIL_SEC = 180

LANE_PROVIDER = {"headless": "codex", "screen": "codex", "browser-parallel": "codex",
                 "cloud": "codex", "gemini": "agy"}
CODEX_QUOTA = re.compile(r"^ERROR: You[’']ve hit your usage limit\b.*$", re.M)
OUTAGE = re.compile(
    r"^(?:ERROR|Error|error): (?:unexpected status (?:5\d\d|429)|stream error|.*error sending request|"
    r".*[Cc]onnection (?:refused|reset)|.*(?:timed out|timeout) (?:connecting|waiting for)|"
    r".*network is unreachable|.*Could not resolve host|.*upstream unavailable).*$", re.M)
AGY_DOWN = re.compile(r"AGY_ERROR|Antigravity CLI \(agy\) is not installed|^ERROR: Antigravity", re.M)


def provider_for_lane(lane: str) -> str | None:
    return LANE_PROVIDER.get((lane or "headless").strip().lower())


def classify_text(text: str, provider: str, run_seconds: float | None = None) -> str | None:
    """Classify only runner error lines. Narrative mentions are deliberately ignored."""
    text = text or ""
    if provider == "codex" and CODEX_QUOTA.search(text):
        return "quota"
    if provider == "agy" and AGY_DOWN.search(text):
        return "outage"
    if provider in ("codex", "agy") and (run_seconds is None or run_seconds <= FAST_FAIL_SEC) and OUTAGE.search(text):
        return "outage"
    return None


def classify(directory: Path, lane: str, status: str, run_seconds: float | None = None) -> str | None:
    provider = provider_for_lane(lane)
    if not provider or str(status).upper() == "SUCCESS":
        return None
    names = ("codex.log", "codex-continue.log", "runner.log") if provider == "codex" else ("gemini.log", "gemini-continue.log", "runner.log", "RESULT.md")
    chunks = []
    for name in names:
        try:
            chunks.append((Path(directory) / name).read_text(errors="replace")[-6000:])
        except OSError:
            continue
    return classify_text("\n".join(chunks), provider, run_seconds)


class ProviderBreaker:
    """Provider scoped breaker with bounded backoff and a single half-open probe."""
    def __init__(self, state_dir: Path):
        self.path = Path(state_dir) / "provider-breaker.json"

    def state(self, provider: str) -> dict:
        data = util.read_json(self.path, default={})
        st = data.get(provider, {}) if isinstance(data, dict) else {}
        return st if isinstance(st, dict) else {}

    def allow(self, provider: str, task: str = "", now: dt.datetime | None = None) -> tuple[bool, str]:
        now = now or util.now()
        with util.locked(self.path):
            data = util.read_json(self.path, default={})
            if not isinstance(data, dict): data = {}
            st = data.get(provider, {})
            if not isinstance(st, dict): st = {}
            if st.get("state", "closed") == "closed": return True, "closed"
            until = util.parse_iso(st["retry_after"])
            if st.get("state") == "open" and now < until: return False, "open until " + st["retry_after"]
            probe = st.get("probe") or {}
            if probe and (now - util.parse_iso(probe["at"])).total_seconds() < PROBE_STALE_SEC:
                return False, "half_open probe already running"
            st.update(state="half_open", probe={"at": util.iso(now), "task": task})
            data[provider] = st
            util.write_json(self.path, data)
            return True, "half_open probe"

    def record(self, provider: str, kind: str, now: dt.datetime | None = None,
               reset_at: dt.datetime | None = None) -> dict:
        now = now or util.now()
        with util.locked(self.path):
            data = util.read_json(self.path, default={})
            if not isinstance(data, dict): data = {}
            st = data.get(provider, {})
            if not isinstance(st, dict): st = {}
            recent = [x for x in st.get("failures", []) if isinstance(x, str)
                      and (now - util.parse_iso(x)).total_seconds() <= WINDOW_SEC]
            recent.append(util.iso(now))
            st["failures"] = recent
            if kind == "quota":
                until = reset_at or now + dt.timedelta(seconds=MAX_BACKOFF_SEC)
                st.update(state="open", retry_after=util.iso(until), trips=int(st.get("trips", 0)) + 1)
            elif st.get("state") == "half_open" or len(recent) >= FAILS_TO_OPEN:
                backoff = min(int(st.get("backoff", BASE_BACKOFF_SEC)) * (2 if st.get("state") == "half_open" else 1), MAX_BACKOFF_SEC)
                st.update(state="open", backoff=backoff, retry_after=util.iso(now + dt.timedelta(seconds=backoff)),
                          trips=int(st.get("trips", 0)) + 1)
            st.pop("probe", None)
            st["updated"] = util.iso(now)
            data[provider] = st
            util.write_json(self.path, data)
            return st

    def success(self, provider: str, now: dt.datetime | None = None) -> None:
        now = now or util.now()
        with util.locked(self.path):
            data = util.read_json(self.path, default={})
            if not isinstance(data, dict): data = {}
            data[provider] = {"state": "closed", "failures": [], "trips": 0, "updated": util.iso(now)}
            util.write_json(self.path, data)
