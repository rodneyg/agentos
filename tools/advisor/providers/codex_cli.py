"""ChatGPT backend through the Codex CLI signed in with Rodney's ChatGPT account ("ChatGPT dots" route).

Uses the subscription that already powers the Codex lanes: no API key, no new spend. The CLI runs read-only in an
empty scratch dir with the instruction to answer from the given context only.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .base import CallResult, Provider, ProviderError

NO_TOOLS = ("You are acting as an external advisor in a text-only conversation. Do not run shell commands, do not read "
            "or write files and do not browse. Answer only from the conversation below.\n\n")


class CodexCLIProvider(Provider):
    TYPE = "codex_cli"

    def _bin(self) -> Optional[str]:
        return self.which(self.cfg.get("binary", "codex"))

    def available(self) -> Tuple[bool, str]:
        b = self._bin()
        if not b:
            return False, "codex binary not found"
        auth = Path(os.path.expanduser(self.cfg.get("auth_file", "~/.codex/auth.json")))
        if not auth.exists():
            return False, "codex not signed in (no auth file)"
        cache = Path(os.path.expanduser(self.cfg.get("models_cache", "~/.codex/models_cache.json")))
        if cache.exists() and self.model:
            try:
                slugs = {m.get("slug") for m in json.loads(cache.read_text()).get("models", [])}
                if slugs and self.model not in slugs:
                    return False, f"model {self.model} not offered by this route"
            except Exception:  # noqa: BLE001
                pass
        return True, "ok"

    def call(self, messages: List[Dict], timeout: Optional[int] = None) -> CallResult:
        b = self._bin()
        if not b:
            raise ProviderError("unavailable", "codex binary not found")
        timeout = int(timeout or self.timeout_s)
        with tempfile.NamedTemporaryFile(prefix="advisor-codex-", suffix=".txt", delete=False) as f:
            out_path = f.name
        cmd = [b, "exec", "-m", self.model, "-c", f"model_reasoning_effort={self.cfg.get('reasoning_effort', 'high')}",
               "--skip-git-repo-check", "-s", "read-only", "--ephemeral", "-o", out_path, "-"]
        t0 = time.time()
        try:
            r = self.run_cli(cmd, NO_TOOLS + self.render(messages), timeout)
            text = Path(out_path).read_text(errors="replace").strip() if Path(out_path).exists() else ""
        finally:
            try:
                os.unlink(out_path)
            except OSError:
                pass
        blob = (r.stdout or "") + "\n" + (r.stderr or "")
        if r.returncode != 0 or not text:
            raise self.classify_failure(blob, r.returncode)
        m = re.search(r"^model:\s*(\S+)", blob, re.M)
        eff = re.search(r"^reasoning effort:\s*(\S+)", blob, re.M)
        tok = re.search(r"tokens used\s*\n\s*([\d,]+)", blob)
        return CallResult(text=text, model=(m.group(1) if m else self.model), latency_s=time.time() - t0,
                          raw_meta={"reasoning_effort": eff.group(1) if eff else "",
                                    "tokens_used": tok.group(1).replace(",", "") if tok else ""})
