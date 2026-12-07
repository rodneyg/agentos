"""Provider interface for the Advisor Loop.

Every backend implements the same three calls so the loop never knows which vendor answered:

  available() -> (ok: bool, reason: str)    cheap local check: binary or key present, not disabled
  health(timeout) -> (ok: bool, reason: str, latency_s: float)   tiny live ping (optional per config)
  call(messages, timeout) -> CallResult      messages = [{"role": "system"|"user"|"assistant", "content": str}]

call() raises ProviderError(kind=...) with kind in unavailable | timeout | rate_limit | error so the selector
can fall through to the next ranked backend. Providers are stateless: the full transcript is passed each call,
which is what makes mid-session fallback and context handoff backend independent.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

RATE_LIMIT_RE = re.compile(r"rate[ _-]?limit|usage limit|too many requests|\b429\b|quota (?:exceeded|reached)|limit (?:reached|hit)", re.I)
AUTH_RE = re.compile(r"not logged in|login required|unauthori[sz]ed|\b401\b|invalid api key|authentication", re.I)


class ProviderError(Exception):
    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail[:300]}")
        self.kind = kind
        self.detail = detail[:300]


@dataclass
class CallResult:
    text: str
    model: str                     # model the backend reported (or the configured one when it reports none)
    latency_s: float
    raw_meta: Dict = field(default_factory=dict)


class Provider:
    """Base class. Subclasses set TYPE and implement _invoke(prompt_or_messages, timeout)."""

    TYPE = "base"
    GUI = False                    # GUI backends must respect the meeting guard (MEETING_SCREEN_HOLD)

    def __init__(self, cfg: Dict):
        self.cfg = cfg
        self.name = cfg["name"]
        self.model = cfg.get("model", "")
        self.context_limit_tokens = int(cfg.get("context_limit_tokens", 128000))
        self.timeout_s = int(cfg.get("timeout_s", 600))

    # ---- interface
    def available(self) -> Tuple[bool, str]:
        return False, "base provider"

    def health(self, timeout: int = 90) -> Tuple[bool, str, float]:
        t0 = time.time()
        try:
            r = self.call([{"role": "user", "content": "Health check. Reply with exactly: OK"}], timeout=timeout)
        except ProviderError as e:
            return False, f"{e.kind}: {e.detail}", time.time() - t0
        ok = "ok" in r.text.strip().lower()[:20]
        return ok, ("ok model=" + r.model) if ok else ("unexpected reply: " + r.text[:80]), time.time() - t0

    def call(self, messages: List[Dict], timeout: Optional[int] = None) -> CallResult:
        raise ProviderError("unavailable", "not implemented")

    # ---- helpers
    @staticmethod
    def render(messages: List[Dict]) -> str:
        """Flatten a transcript for single-prompt CLIs. Keeps roles explicit so the model sees the history."""
        parts = []
        for m in messages:
            role = m["role"].upper()
            parts.append(f"=== {role} ===\n{m['content'].strip()}\n")
        parts.append("=== ASSISTANT (your next reply) ===\n")
        return "\n".join(parts)

    @staticmethod
    def classify_failure(text: str, returncode: int) -> ProviderError:
        if RATE_LIMIT_RE.search(text or ""):
            return ProviderError("rate_limit", (text or "")[-300:])
        if AUTH_RE.search(text or ""):
            return ProviderError("unavailable", "auth: " + (text or "")[-200:])
        return ProviderError("error", f"exit {returncode}: " + (text or "")[-300:])

    @staticmethod
    def run_cli(cmd: List[str], stdin_text: str, timeout: int, env: Optional[Dict] = None) -> subprocess.CompletedProcess:
        """Run a CLI in an empty scratch dir so an agentic CLI has no repo to wander into."""
        with tempfile.TemporaryDirectory(prefix="advisor-") as tmp:
            try:
                return subprocess.run(cmd, input=stdin_text, capture_output=True, text=True, timeout=timeout,
                                      cwd=tmp, env=env or os.environ.copy())
            except subprocess.TimeoutExpired as e:
                raise ProviderError("timeout", f"no reply in {timeout}s") from e
            except FileNotFoundError as e:
                raise ProviderError("unavailable", f"binary missing: {cmd[0]}") from e

    @staticmethod
    def which(path_or_name: str) -> Optional[str]:
        if not path_or_name:
            return None
        p = Path(os.path.expanduser(path_or_name))
        if p.is_absolute():
            return str(p) if p.exists() and os.access(str(p), os.X_OK) else None
        return shutil.which(path_or_name)
