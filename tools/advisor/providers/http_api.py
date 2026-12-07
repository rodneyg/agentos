"""Direct API backends (OpenAI Responses, Anthropic Messages). Slots for when a key is configured.

Keys are read from the environment variable named in config (key_env); they are never logged or written.
Disabled by default on the Mini because no API key is configured there (Dec 4 2026) and API use would be new spend.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Dict, List, Optional, Tuple

from .base import CallResult, Provider, ProviderError


class _HTTP(Provider):
    def _key(self) -> Optional[str]:
        return os.environ.get(self.cfg.get("key_env", "")) or None

    def available(self) -> Tuple[bool, str]:
        return (True, "ok") if self._key() else (False, f"no key in ${self.cfg.get('key_env', '?')}")

    def _post(self, url: str, headers: Dict, body: Dict, timeout: int) -> Dict:
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            kind = "rate_limit" if e.code == 429 else ("unavailable" if e.code in (401, 403) else "error")
            raise ProviderError(kind, f"HTTP {e.code}") from e
        except (urllib.error.URLError, TimeoutError) as e:
            raise ProviderError("timeout", str(e)[:200]) from e


class OpenAIAPIProvider(_HTTP):
    TYPE = "openai_api"

    def call(self, messages: List[Dict], timeout: Optional[int] = None) -> CallResult:
        key = self._key()
        if not key:
            raise ProviderError("unavailable", "no key")
        t0 = time.time()
        d = self._post(self.cfg.get("endpoint", "https://api.openai.com/v1/responses"),
                       {"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                       {"model": self.model, "input": [{"role": m["role"], "content": m["content"]} for m in messages]},
                       int(timeout or self.timeout_s))
        text = d.get("output_text") or "".join(
            c.get("text", "") for o in d.get("output", []) for c in (o.get("content") or []) if isinstance(c, dict))
        if not text.strip():
            raise ProviderError("error", "empty reply")
        return CallResult(text=text.strip(), model=d.get("model", self.model), latency_s=time.time() - t0)


class AnthropicAPIProvider(_HTTP):
    TYPE = "anthropic_api"

    def call(self, messages: List[Dict], timeout: Optional[int] = None) -> CallResult:
        key = self._key()
        if not key:
            raise ProviderError("unavailable", "no key")
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        conv = [m for m in messages if m["role"] != "system"]
        t0 = time.time()
        d = self._post(self.cfg.get("endpoint", "https://api.anthropic.com/v1/messages"),
                       {"x-api-key": key, "anthropic-version": "2023-06-01", "Content-Type": "application/json"},
                       {"model": self.model, "max_tokens": int(self.cfg.get("max_output_tokens", 8000)),
                        "system": system, "messages": conv}, int(timeout or self.timeout_s))
        text = "".join(c.get("text", "") for c in d.get("content", []))
        if not text.strip():
            raise ProviderError("error", "empty reply")
        return CallResult(text=text.strip(), model=d.get("model", self.model), latency_s=time.time() - t0)
