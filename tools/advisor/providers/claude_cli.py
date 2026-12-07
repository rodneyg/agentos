"""Claude backend through the Claude Code CLI (claude -p) on Rodney's existing Claude subscription."""
from __future__ import annotations

import json
import time
from typing import Dict, List, Optional, Tuple

from .base import CallResult, Provider, ProviderError

NO_TOOLS = ("You are acting as an external advisor in a text-only conversation. Do not use tools, do not read or "
            "write files. Answer only from the conversation below.\n\n")


class ClaudeCLIProvider(Provider):
    TYPE = "claude_cli"

    def _bin(self):
        return self.which(self.cfg.get("binary", "claude"))

    def available(self) -> Tuple[bool, str]:
        return (True, "ok") if self._bin() else (False, "claude binary not found")

    def call(self, messages: List[Dict], timeout: Optional[int] = None) -> CallResult:
        b = self._bin()
        if not b:
            raise ProviderError("unavailable", "claude binary not found")
        timeout = int(timeout or self.timeout_s)
        cmd = [b, "-p", "--model", self.model or "opus", "--output-format", "json"]
        if self.cfg.get("disallow_tools", True):
            cmd += ["--disallowedTools", "Bash,Edit,Write,WebFetch,WebSearch,NotebookEdit"]
        t0 = time.time()
        r = self.run_cli(cmd, NO_TOOLS + self.render(messages), timeout)
        blob = (r.stdout or "") + "\n" + (r.stderr or "")
        try:
            d = json.loads(r.stdout)
        except Exception:  # noqa: BLE001
            raise self.classify_failure(blob, r.returncode)
        if d.get("is_error") or r.returncode != 0 or not (d.get("result") or "").strip():
            raise self.classify_failure(str(d.get("result") or blob), r.returncode or 1)
        models = list((d.get("modelUsage") or {}).keys())
        main = max(models, key=lambda k: (d["modelUsage"][k] or {}).get("outputTokens", 0)) if models else self.model
        return CallResult(text=d["result"].strip(), model=main, latency_s=time.time() - t0,
                          raw_meta={"models_seen": models, "cost_usd_list": d.get("total_cost_usd")})
