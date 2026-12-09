"""Recognize provider outages in runner logs without treating task errors as outages."""
from __future__ import annotations

import re
from pathlib import Path

from .breaker import Breaker

FAST_FAIL_SEC = 180
PROVIDERS = {
    "codex": "codex", "cloud": "codex", "headless": "codex", "screen": "codex",
    "browser-parallel": "codex", "gemini": "agy", "agy": "agy",
}
OUTAGE = re.compile(
    r"^(?:ERROR|Error|error): (?:unexpected status (?:5\d\d|429)|stream error|.*error sending request|"
    r".*[Cc]onnection (?:refused|reset)|.*(?:timed out|timeout) (?:connecting|waiting for)|"
    r".*network is unreachable|.*Could not resolve host|.*upstream unavailable).*$", re.M
)
AGY_DOWN = re.compile(r"AGY_ERROR|Antigravity CLI \(agy\) is not installed|^ERROR: Antigravity", re.M)
QUOTA = re.compile(r"^ERROR: You[\u2019']ve hit your usage limit\b.*$", re.M)


def provider_for_runner(runner: str) -> str | None:
    return PROVIDERS.get((runner or "").strip().lower())


def classify_log(text: str, runner: str, status: str, run_seconds: float | None = None) -> str | None:
    """Return the outage provider for a fast failed run, or None for quota/task failures."""
    provider = provider_for_runner(runner)
    if not provider or str(status).upper() == "SUCCESS":
        return None
    text = text or ""
    if provider == "codex" and QUOTA.search(text):
        return None
    if provider == "agy" and AGY_DOWN.search(text):
        return provider
    if OUTAGE.search(text) and (run_seconds is None or run_seconds <= FAST_FAIL_SEC):
        return provider
    return None


class ProviderOutageBreaker:
    """Use the core breaker under provider-scoped keys, separate from outcome lane keys."""

    def __init__(self, state_dir: Path, **breaker_options):
        self.breaker = Breaker(state_dir, **breaker_options)

    @staticmethod
    def key(provider: str) -> str:
        if provider not in {"codex", "agy"}:
            raise ValueError("unknown provider: %s" % provider)
        return "provider-%s" % provider

    def allow(self, provider: str, now=None):
        return self.breaker.allow(self.key(provider), now)

    def record(self, provider: str, outcome: str, now=None):
        return self.breaker.record(self.key(provider), outcome, now)


def classify_file(path: Path, runner: str, status: str, run_seconds: float | None = None) -> str | None:
    try:
        text = Path(path).read_text(errors="replace")
    except OSError:
        return None
    return classify_log(text, runner, status, run_seconds)
