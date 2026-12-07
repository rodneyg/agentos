"""Slot: ChatGPT desktop app or chatgpt.com in the Mini's Chrome (GUI route to models that only the app offers).

Not implemented on purpose (Dec 4 2026): it would drive the screen, so it must take the screen lane and respect the
meeting guard (MEETING_SCREEN_HOLD), and the Codex CLI route already reaches the most capable model the ChatGPT
account offers to programs. Kept as a typed slot so adding it later is a config change plus this one file.
"""
from __future__ import annotations

from typing import Tuple

from .base import Provider


class ChatGPTWebProvider(Provider):
    TYPE = "chatgpt_web"
    GUI = True

    def available(self) -> Tuple[bool, str]:
        return False, "chatgpt_web slot not implemented (GUI route; would need screen lane and meeting guard)"
