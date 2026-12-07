"""Resolve the Codex model and reasoning effort for a queue ticket (t1446u).

Rodney, Nov 26 2026: "with codex, use the cheaper model. it doesn't need high
intelligence for most task. that should be a rule."

Default is gpt-6-luna at low reasoning effort, the cheaper model this CLI
(codex-cli 0.171.0-alpha.13) lists as "Fast and affordable model for easier
tasks." Opt into the stronger model (gpt-6.2-astra, medium effort) only for
genuinely hard coding work such as complex debugging or architecture, with a
ticket field `model_tier: high` in TASK.md or a one-line MODEL_TIER file
containing `high`.

An explicit MODEL file is honored when it is on the allowlist and is not the
former implicit default (gpt-6.2-sol). Same for EFFORT: an explicit high or
xhigh is honored; a bare medium on a cheap-tier ticket is treated as the old
generator default and lowered to low.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
import re

DEFAULT_MODEL = "gpt-6-luna"
DEFAULT_EFFORT = "low"
HIGH_MODEL = "gpt-6.2-astra"
HIGH_EFFORT = "medium"
LEGACY_DEFAULT_MODEL = "gpt-6.2-sol"
LEGACY_DEFAULT_EFFORT = "medium"

ALLOWED_MODELS = (
    "gpt-6-luna",
    "gpt-6.1-terra",
    "gpt-6.2-sol",
    "gpt-6.2-astra",
)
ALLOWED_EFFORTS = ("low", "medium", "high", "xhigh")
HIGH_TIERS = frozenset({"high", "astra", "strong"})
# MODEL values that are an intentional pick, not the old implicit default.
EXPLICIT_NONDEFAULT_MODELS = frozenset({"gpt-6.1-terra", "gpt-6.2-astra"})

MODEL_TIER_RE = re.compile(r"(?im)^[ \t]*model_tier[ \t]*:[ \t]*(\w+)[ \t]*$")


def _first_line(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in text.splitlines():
        s = line.strip()
        if s:
            return s
    return ""


def model_tier(task_dir) -> str:
    """Return the raw tier token: high, default, or another declared value."""
    directory = Path(task_dir)
    raw = _first_line(directory / "MODEL_TIER").lower()
    if raw:
        return raw
    try:
        text = (directory / "TASK.md").read_text(encoding="utf-8")
    except OSError:
        return "default"
    match = MODEL_TIER_RE.search(text)
    return match.group(1).lower() if match else "default"


def _is_high(tier: str) -> bool:
    return tier in HIGH_TIERS


def resolve(task_dir) -> dict:
    """Return model, effort, tier, and why they were chosen for this ticket."""
    directory = Path(task_dir)
    tier = model_tier(directory)
    high = _is_high(tier)
    model_raw = _first_line(directory / "MODEL")
    effort_raw = _first_line(directory / "EFFORT")

    if high:
        model = HIGH_MODEL
        source = "model_tier"
    elif model_raw in EXPLICIT_NONDEFAULT_MODELS:
        model = model_raw
        source = "MODEL"
        if model_raw == HIGH_MODEL:
            high = True
    elif model_raw == DEFAULT_MODEL:
        model = DEFAULT_MODEL
        source = "MODEL"
    else:
        # Missing, invalid, or the former implicit default gpt-6.2-sol.
        model = DEFAULT_MODEL
        source = "default"

    if effort_raw in ("high", "xhigh"):
        effort = effort_raw
        effort_source = "EFFORT"
    elif high or model == HIGH_MODEL:
        effort = effort_raw if effort_raw in ALLOWED_EFFORTS else HIGH_EFFORT
        effort_source = "EFFORT" if effort_raw in ALLOWED_EFFORTS else "default"
    elif effort_raw == "low":
        effort = "low"
        effort_source = "EFFORT"
    else:
        # Missing, invalid, or the former generator default (medium).
        effort = DEFAULT_EFFORT
        effort_source = "default"

    return {
        "model": model,
        "effort": effort,
        "tier": "high" if (high or model == HIGH_MODEL) else "default",
        "source": source,
        "effort_source": effort_source,
    }


def argv_flags(task_dir) -> list[str]:
    got = resolve(task_dir)
    return ["-m", got["model"], "-c", f'model_reasoning_effort="{got["effort"]}"']


def print_shell(task_dir) -> str:
    """Safe KEY=value lines for `eval` in the runners. Values are allowlisted."""
    got = resolve(task_dir)
    model = got["model"] if got["model"] in ALLOWED_MODELS else DEFAULT_MODEL
    effort = got["effort"] if got["effort"] in ALLOWED_EFFORTS else DEFAULT_EFFORT
    return f"ROUTE_MODEL={model}\nROUTE_EFFORT={effort}\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Resolve Codex model/effort for a queue ticket")
    parser.add_argument("--dir", required=True, help="Task folder")
    parser.add_argument("--print-shell", action="store_true", help="Print ROUTE_MODEL/ROUTE_EFFORT for eval")
    parser.add_argument("--print-flags", action="store_true", help="Print argv flags, one per line")
    parser.add_argument("--json", action="store_true", help="Print the resolve() dict as JSON")
    args = parser.parse_args(argv)
    if args.json:
        json.dump(resolve(args.dir), sys.stdout)
        sys.stdout.write("\n")
        return 0
    if args.print_flags:
        sys.stdout.write("\n".join(argv_flags(args.dir)) + "\n")
        return 0
    sys.stdout.write(print_shell(args.dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
