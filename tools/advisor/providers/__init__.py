"""Backend registry. Add a backend: write a Provider subclass, register its TYPE here, add a config entry."""
from __future__ import annotations

from .base import CallResult, Provider, ProviderError  # noqa: F401
from .chatgpt_web import ChatGPTWebProvider
from .claude_cli import ClaudeCLIProvider
from .codex_cli import CodexCLIProvider
from .http_api import AnthropicAPIProvider, OpenAIAPIProvider

REGISTRY = {c.TYPE: c for c in (CodexCLIProvider, ClaudeCLIProvider, OpenAIAPIProvider, AnthropicAPIProvider,
                                ChatGPTWebProvider)}


def build(cfg):
    cls = REGISTRY.get(cfg.get("type"))
    if not cls:
        raise ValueError(f"unknown backend type {cfg.get('type')!r}")
    return cls(cfg)
