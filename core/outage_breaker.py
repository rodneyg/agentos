"""Provider outage breaker driven by real runner log lines.

This complements the outcome breaker: it opens only on recognizable provider or
transport failures, so task failures and log prose do not count as outages.
"""
from __future__ import annotations

import re
from pathlib import Path

from .breaker import Breaker

_OUTAGE = re.compile(
    r"^(?:ERROR|Error|error): (?:unexpected status (?:5\d\d|429)|stream error|.*error sending request|"
    r".*connection (?:refused|reset)|.*(?:timed out|timeout) (?:connecting|waiting for)|"
    r".*network is unreachable|.*could not resolve host|.*upstream unavailable).*$",
    re.MULTILINE | re.IGNORECASE,
)
_QUOTA = re.compile(r"^ERROR: You[\u2019']ve hit your usage limit\b", re.MULTILINE | re.IGNORECASE)
_PROVIDER_DOWN = re.compile(r"AGY_ERROR|Antigravity CLI \(agy\) is not installed|^ERROR: Antigravity", re.MULTILINE)


def classify_log(text: str, returncode: int | None = None) -> str | None:
    """Classify runner output as quota/outage, ignoring narrative references."""
    text = text or ""
    if _QUOTA.search(text):
        return "quota"
    if _OUTAGE.search(text) or _PROVIDER_DOWN.search(text):
        return "outage"
    return None


class ProviderOutageBreaker:
    """Provider-keyed breaker state, separate from per-lane outcome state."""

    def __init__(self, state_dir: Path):
        self.breaker = Breaker(Path(state_dir) / "provider-outages")

    def allow(self, provider: str):
        return self.breaker.allow(provider)

    def record_log(self, provider: str, text: str, returncode: int | None = None):
        kind = classify_log(text, returncode)
        if kind:
            return self.breaker.record(provider, "failed")
        return None

    def record_verified(self, provider: str):
        return self.breaker.record(provider, "verified")
