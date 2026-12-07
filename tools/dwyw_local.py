#!/usr/bin/env python3
"""Do What You Want local-model policy (t1593u, Nov 27 2026).

Rodney: "Do what you want is supposed to run off a local model as model providers have a lot of refusals."

* The default engine for every DWYW app ticket is a local model served on this Mini over loopback only.
* A hosted model runs only when the ticket carries HOSTED_OPT_IN (written only when Rodney ticks the per-task
  hosted box in the app). There is no automatic fallback from local to hosted: a local failure stays a failure.
"""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from pathlib import Path

LOCAL_PROVIDER = "ollama"
LOCAL_MODEL = "qwen3.5:9b"            # alias of qwen3.5:9b-q4_K_M (vision projector included)
LOCAL_BASE_URL = "http://127.0.0.1:11434/v1"
LOCAL_SERVICE = "com.exampleowner.ollama-local"
HOSTED_MODEL = "gpt-6-luna"
HOSTED_OPT_IN = "HOSTED_OPT_IN"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
# Keys and overrides that could route dwyw to a hosted provider. Stripped from the local runner's env.
HOSTED_ENV = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_BASE_URL", "DWYW_PROVIDER", "DWYW_MODEL",
              "DWYW_BASE_URL", "XAI_API_KEY", "GEMINI_API_KEY")


def is_loopback(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return host in LOOPBACK_HOSTS


def local_label(model: str = LOCAL_MODEL) -> str:
    return f"{model} (local)"


def engine_for(directory) -> dict:
    """Which engine a DWYW ticket runs on. Local unless the ticket has an explicit hosted opt-in."""
    d = Path(directory)
    if (d / HOSTED_OPT_IN).is_file():
        model = HOSTED_MODEL
        try:
            m = (d / "MODEL").read_text(encoding="utf-8").strip()
            if m:
                model = m
        except OSError:
            pass
        return {"kind": "hosted", "provider": "codex", "model": model, "label": f"{model} (hosted, opted in)"}
    return {"kind": "local", "provider": LOCAL_PROVIDER, "model": LOCAL_MODEL, "base_url": LOCAL_BASE_URL,
            "label": local_label()}


def local_env(base=None) -> dict:
    env = dict(base if base is not None else os.environ)
    for k in HOSTED_ENV:
        env.pop(k, None)
    env["DWYW_REASONING_EFFORT"] = "none"
    return env


def dwyw_args(workspace, instruction, max_turns=8, model=LOCAL_MODEL, base_url=LOCAL_BASE_URL) -> list:
    if not is_loopback(base_url):
        raise ValueError(f"refusing non-loopback model URL {base_url}")
    return ["/opt/homebrew/bin/dwyw", "--provider", LOCAL_PROVIDER, "--model", model, "--base-url", base_url,
            "--workspace", str(workspace), "--max-turns", str(max_turns), instruction]


def server_up(base_url=LOCAL_BASE_URL, timeout=3) -> bool:
    root = base_url.rsplit("/v1", 1)[0]
    try:
        with urllib.request.urlopen(root + "/api/tags", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def chat_json(prompt, model=LOCAL_MODEL, base_url=LOCAL_BASE_URL, timeout=180, images=None) -> dict:
    """One local JSON-mode completion. Never calls a non-loopback URL."""
    if not is_loopback(base_url):
        raise ValueError(f"refusing non-loopback model URL {base_url}")
    content = prompt
    if images:
        content = [{"type": "text", "text": prompt}] + [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b}} for b in images]
    body = {"model": model, "reasoning_effort": "none", "temperature": 0,
            "response_format": {"type": "json_object"}, "messages": [{"role": "user", "content": content}]}
    req = urllib.request.Request(base_url.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        j = json.load(r)
    text = (j.get("choices") or [{}])[0].get("message", {}).get("content") or "{}"
    return json.loads(text)


_OCR_FOLD = str.maketrans({"i": "l", "|": "l", "1": "l", "!": "l", "0": "o"})


def ocr_norm(text: str) -> str:
    """Fold OCR confusables (I/l/1/|, O/0) and spaces. T-...512925 typed 'DWYW UI test 1127' correctly but
    Vision OCR read it as 'DWYW Ul test 1127'."""
    return " ".join(text.lower().translate(_OCR_FOLD).split())


def ocr_find(want: str, ocr_text: str) -> str:
    """The OCR line that shows `want` (confusable-tolerant), or ''."""
    w = ocr_norm(want)
    for line in ocr_text.splitlines():
        if w and w in ocr_norm(line):
            return line.strip()
    return ""
