"""Skip generator and top-up tickets for cancelled distribution work.

TempleToss Product Hunt launch was cancelled by Rodney on Nov 20, 2026
("Rodney: no PH launch"). Kit, gallery, scheduling, and submission tickets
must not be re-seeded. Mobile touch controls and other TempleToss
engineering stay allowed, even when a task mentions the old Dec 8 date.
"""

from __future__ import annotations

import re
from pathlib import Path

EXCLUSIONS_REL = Path("playbooks") / "distribution-exclusions.txt"

# Always-on rules so a missing file cannot re-seed a cancelled launch.
HARDCODED: list[dict] = [
    {
        "product": "TempleToss",
        "product_re": r"temple[\s-]?toss",
        "pattern": (
            r"product hunt.{0,40}(kit|gallery|launch|submission)"
            r"|ph-dec8|templetoss-ph-"
            r"|scheduled dec 8 launch"
            r"|ph launch kit|ph gallery"
        ),
        "keep": (
            r"touch control|issue 1|playwright|end-to-end"
            r"|mobile pr review|storage startup|leaderboard name"
            r"|asset failure|control cancellation|malformed storage"
        ),
        "reason": "Rodney: no PH launch",
    },
]


def _compile(pattern: str, flags: int = re.I):
    return re.compile(pattern, flags) if pattern else None


def load_file_rules(queue: Path | None) -> list[dict]:
    """Load extra rules from playbooks/distribution-exclusions.txt.

    Format: product<TAB>pattern<TAB>reason[TAB>keep-pattern]
    Blank lines and # comments are ignored.
    """
    if queue is None:
        return []
    path = Path(queue) / EXCLUSIONS_REL
    if not path.is_file():
        return []
    rules: list[dict] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) < 3:
            continue
        product, pattern, reason = parts[0], parts[1], parts[2]
        keep = parts[3] if len(parts) > 3 else ""
        if not product or not pattern or not reason:
            continue
        product_re = re.escape(product).replace(r"\ ", r"[\s-]?")
        rules.append(
            {
                "product": product,
                "product_re": product_re,
                "pattern": pattern,
                "keep": keep,
                "reason": reason,
            }
        )
    return rules


def _keys_text(keys) -> str:
    if not keys:
        return ""
    if isinstance(keys, str):
        return keys
    return " ".join(str(k) for k in keys if k)


def _product_mentioned(rule: dict, blob: str, area: str) -> bool:
    product_re = _compile(rule["product_re"])
    if not product_re:
        return False
    return bool(product_re.search(blob) or product_re.search(area or ""))


def reason_for(
    title: str = "",
    purpose: str = "",
    slug: str = "",
    keys=None,
    area: str = "",
    category: str = "",
    queue: Path | None = None,
) -> str:
    """Return the exclusion reason if this ticket must not be staged, else ''."""
    del purpose  # purpose often only mentions a cancelled date as context
    keys_text = _keys_text(keys)
    match_blob = " ".join(p for p in (title, slug, keys_text, area, category) if p)
    for rule in HARDCODED + load_file_rules(queue):
        if not _product_mentioned(rule, match_blob, area):
            continue
        pattern = _compile(rule["pattern"])
        if not pattern or not pattern.search(match_blob):
            continue
        keep = _compile(rule.get("keep") or "")
        launchy_title = re.search(
            r"\b(kit|gallery|schedule\b.{0,40}launch)\b",
            title or "",
            re.I,
        )
        launchy_key = pattern.search((keys_text + " " + (slug or "")).strip())
        if keep and keep.search(title or "") and not launchy_title and not launchy_key:
            continue
        return rule["reason"]
    return ""
