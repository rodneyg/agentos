"""Outreach footer: opt-out line plus the business address in config/business_address.txt.
Dec 4 2026 (Rodney): the working business address is Example Business, 123 Example Street, Example City, MI 00000
(supersedes the Nov 23 Example City street address and its street-only rule). Home address and phone stay blocked by privacy_guard."""
import os
from pathlib import Path

Q = Path(os.environ.get("AQ_ROOT") or Path(__file__).resolve().parent.parent)
OPT_OUT = 'Reply "no thanks" and I won\'t follow up.'


def address_lines(queue=None) -> list[str]:
    p = Path(queue or Q) / "config" / "business_address.txt"
    try:
        return [l.strip() for l in p.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    except OSError:
        return []


def close(queue=None) -> str:
    """The exact close every outreach email ends with."""
    lines = address_lines(queue)
    return OPT_OUT + ("\n\n" + "\n".join(lines) if lines else "")
