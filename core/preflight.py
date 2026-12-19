"""Checks that run before a ticket is launched.

Every job is checked for the binaries it declares, for API credit balance when the
provider exposes one, and for RAM and swap headroom. A missing balance source is not
a failure: the provider did not expose a number to check.
"""
from __future__ import annotations

import os
import re
import shutil

from .lanes import ram_available_mb, swap_free_mb, swap_total_mb

# A job that asks for this much RAM, or is flagged high_ram, may preempt lower lanes.
HIGH_RAM_MB = 2048
RAM_FLOOR_MB = 64


def _lane(ticket: dict, lanes_cfg: dict) -> dict:
    return (lanes_cfg or {}).get(ticket.get("lane") or "") or {}


def declared_tools(ticket: dict, lanes_cfg: dict) -> list[str]:
    meta = ticket.get("meta") or {}
    lane = _lane(ticket, lanes_cfg)
    tools = []
    for src in (lane.get("tools") or [], meta.get("tools") or []):
        for name in src:
            if name and name not in tools:
                tools.append(name)
    return tools


def check_binaries(tools: list[str]) -> list[str]:
    """Reasons for tools that are missing or present but not executable."""
    reasons = []
    path_dirs = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    for tool in tools:
        if os.path.isabs(tool):
            candidate = tool if os.path.exists(tool) else None
        else:
            candidate = shutil.which(tool)
            if candidate is None:
                for directory in path_dirs:
                    found = os.path.join(directory, tool)
                    if os.path.isfile(found):
                        candidate = found
                        break
        if candidate is None:
            reasons.append("binary missing: %s" % tool)
        elif not os.access(candidate, os.X_OK):
            reasons.append("binary not executable: %s" % tool)
    return reasons


def credit_env(provider: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]", "_", provider).upper()
    return "AGENTOS_CREDIT_%s" % slug


def check_credits(provider: str | None, minimum, probe=None) -> list[str]:
    """Fail only when a balance is exposed and it is below the minimum.

    probe(provider) or AGENTOS_CREDIT_<PROVIDER> supplies the balance. No variable
    and no probe result means the provider did not expose credits, and the check passes.
    """
    if not provider:
        return []
    balance = None
    if probe is not None:
        balance = probe(provider)
    else:
        raw = os.environ.get(credit_env(provider))
        if raw not in (None, ""):
            try:
                balance = float(raw)
            except ValueError:
                return ["credits for %s: unreadable balance %r" % (provider, raw)]
    if balance is None:
        return []
    need = 0.0 if minimum is None else float(minimum)
    if float(balance) < need:
        return ["credits for %s: %.4g under %.4g" % (provider, float(balance), need)]
    return []


def check_memory(need_ram_mb=None, need_swap_free_mb=None) -> list[str]:
    """RAM floor (or the job's ram_mb) and swap headroom when swap exists or is requested."""
    reasons = []
    need_ram = float(need_ram_mb) if need_ram_mb is not None else float(RAM_FLOOR_MB)
    avail = ram_available_mb()
    if avail is not None and avail < need_ram:
        reasons.append("ram %.0f MB under need %.0f MB" % (avail, need_ram))
    total = swap_total_mb()
    free = swap_free_mb()
    if need_swap_free_mb is not None:
        need_swap = float(need_swap_free_mb)
        if total == 0 or free is None or free < need_swap:
            have = 0 if free is None else free
            reasons.append("swap free %.0f MB under need %.0f MB" % (have, need_swap))
    elif total not in (None, 0) and free is not None and free < RAM_FLOOR_MB:
        reasons.append("swap free %.0f MB under headroom" % free)
    return reasons


def _memory_need(ticket: dict, lanes_cfg: dict):
    meta = ticket.get("meta") or {}
    lane = _lane(ticket, lanes_cfg)
    return meta.get("ram_mb", lane.get("ram_mb")), meta.get("swap_mb", lane.get("swap_mb"))


def is_high_ram(ticket: dict, lanes_cfg: dict) -> bool:
    meta = ticket.get("meta") or {}
    lane = _lane(ticket, lanes_cfg)
    if meta.get("high_ram") or lane.get("high_ram"):
        return True
    ram, _swap = _memory_need(ticket, lanes_cfg)
    return ram is not None and float(ram) >= HIGH_RAM_MB


def memory_short(ticket: dict, lanes_cfg: dict) -> bool:
    ram, swap = _memory_need(ticket, lanes_cfg)
    if ram is None and swap is None and not is_high_ram(ticket, lanes_cfg):
        return False
    if is_high_ram(ticket, lanes_cfg) and ram is None:
        ram = HIGH_RAM_MB
    return bool(check_memory(ram, swap))


def _is_memory_reason(reason: str) -> bool:
    return reason.startswith("ram ") or reason.startswith("swap ")


def preflight(ticket: dict, lanes_cfg: dict, probe=None, skip_memory: bool = False) -> dict:
    """Return ok, reasons, and whether every reason is a memory headroom miss."""
    meta = ticket.get("meta") or {}
    lane = _lane(ticket, lanes_cfg)
    provider = meta.get("provider") or lane.get("provider")
    minimum = meta.get("min_credits", lane.get("min_credits"))
    binaries = check_binaries(declared_tools(ticket, lanes_cfg))
    credits = check_credits(provider, minimum, probe=probe)
    ram, swap = _memory_need(ticket, lanes_cfg)
    memory = [] if skip_memory else check_memory(ram, swap)
    reasons = binaries + credits + memory
    return {
        "ok": not reasons,
        "reasons": reasons,
        "memory_only": bool(memory) and not binaries and not credits,
    }
