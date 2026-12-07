#!/usr/bin/env python3
"""Shared timeout floors for slow signed-in account pages (T-13522).

A 35-second page wait timed out on a long orders history page. Callers should
use resolve_timeout() so short requested waits are raised to a 90s floor.
This module does not drive a browser or a desktop GUI.
"""
from __future__ import annotations

DEFAULT_OSA_SEC = 120
DEFAULT_PAGE_WAIT_SEC = 90
MIN_PAGE_WAIT_SEC = 90
MIN_OSA_SEC = 90


def resolve_timeout(seconds, kind: str = "osa") -> int:
    """Raise short caller timeouts to a floor. kind is 'osa' or 'page'."""
    try:
        requested = int(seconds) if seconds is not None else 0
    except (TypeError, ValueError):
        requested = 0
    floor = MIN_PAGE_WAIT_SEC if kind == "page" else MIN_OSA_SEC
    default = DEFAULT_PAGE_WAIT_SEC if kind == "page" else DEFAULT_OSA_SEC
    if requested <= 0:
        return default
    return max(requested, floor)
