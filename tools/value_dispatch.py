#!/usr/bin/env python3
"""Value-ranked Codex dispatch (Nov 26 2026 overnight review, execution-coupled supply).

Root cause: on Nov 25 to 26, templated discovery rounds (econ-decline-*, pipeline-ahead-*, *-slice-*, handoff
alt batches) were about 79% of verified tasks and 81% of Codex hours, Codex weekly use went from 1% to 78%, and
execute work (applications, sends, replies) stayed near zero. value_tier ranked by A/B/C/D tier, and templates
were tier B, so they sorted level with real execution.

Rule (value mix, not quota percent): dispatch order is execute > qualify > product > other > template. A template
launches only when no higher-value ticket is eligible in the same pass (it sorts last). Templates are capped at
template_cap_share (15%) of Codex launches in the last window_min (180) minutes. The weekly Codex used-percent
never blocks or holds a launch (Rodney: don't throttle Codex on its quota %; Nov 25: go hard on Codex after the
upgrade). Execute means an external action that produces a confirmation (application submitted, message sent,
invoice), not an analysis ticket whose name happens to contain "reply" or "triage".
Live-interest tickets (value_tier A) always rank as execute.

The 15% template mix cap is one reversible switch: config/value_dispatch.json {"template_cap_enabled": false}
or env VALUE_DISPATCH_TEMPLATE_CAP=0.
Launch log: state/value-dispatch-launches.tsv (time, key, class, folder).
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

CLASSES = ("execute", "qualify", "product", "other", "template")
CLASS_RANK = {"execute": 0, "qualify": 1, "product": 2, "other": 2, "template": 3}
DEFAULTS = {"template_cap_enabled": True, "template_cap_share": 0.15, "window_min": 180}
LOG_REL = "state/value-dispatch-launches.tsv"

_TEMPLATE = re.compile(r"^(econ-decline-|pipeline-ahead-|handoff-(dots|instinct)-alt)|-slice-")
# Execute = an external action that produces a confirmation (application submitted, message sent, invoice).
# Do not match bare "reply" or "triage": jobs-sheet-reply-rate-analysis is analysis, open-pr-ci-triage is product.
_EXECUTE = re.compile(
    r"^(handoff-(dots|instinct)-(holiday-)?apply|econ-apply(?!-prep)|apply-(?!prep)|ada-outreach-send|econ-advance|"
    r"proposal|rfp-resp|outreach-send|send-)|"
    r"(^|-)(recruiter-reply|lead-reply|thank-?you|follow-?up|nudge|interview|recruiter|investor|"
    r"submit|checkout|invoice)(-|$)"
)
_QUALIFY = re.compile(r"(^|-)(qualif\w*|jobs-vet|vet|apply-prep|verify-email|econ-buyer|screen-roles|"
                      r"expand-roles|role-triage|jobs-triage|qualify-triage)(-|$)|apply-prep|qualify")
_PRODUCT = re.compile(r"^(fix-pr|github-|followup-pr|topup-review|product-|launch-|content-|vouch|screenhawk|safedose|"
                      r"phantom|seenclearly|templetoss|followon-)|live-verify")


def _slug(entry) -> str:
    name = Path(str(entry)).name.lower()
    name = re.sub(r"^(t-\d+[a-z]?(\.a\d+)?|os-\d+-\d+)-", "", name)
    return re.sub(r"^topup-", "", name)


def classify(entry) -> str:
    s = _slug(entry)
    if _TEMPLATE.search(s):
        return "template"
    if _QUALIFY.search(s):
        return "qualify"
    if _EXECUTE.search(s):
        return "execute"
    if _PRODUCT.search(s):
        return "product"
    return "other"


def rank(entry, tier_rank=None) -> int:
    cls = classify(entry)
    try:
        if tier_rank is not None and int(tier_rank) == 0 and cls != "template":
            return 0  # value_tier A (live interest) always first
    except (TypeError, ValueError):
        pass
    return CLASS_RANK[cls]


def load_config(queue) -> dict:
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads((Path(queue) / "config" / "value_dispatch.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    if os.environ.get("VALUE_DISPATCH_TEMPLATE_CAP") == "0":
        cfg["template_cap_enabled"] = False
    return cfg


def weekly_used_pct(queue, now=None):
    """Real weekly Codex window used %, from state/codex-rate-limits.json. None when unknown or rolled over."""
    now = time.time() if now is None else float(now)
    try:
        rl = json.loads((Path(queue) / "state" / "codex-rate-limits.json").read_text(encoding="utf-8"))
        prim = rl.get("primary") or {}
        if int(prim.get("window_minutes") or 0) < 1440:
            return None
        resets = float(prim.get("resets_at") or 0)
        if resets and resets < now:
            return None  # window rolled over since the reading
        return float(prim.get("used_percent"))
    except (OSError, ValueError, TypeError):
        return None


def _rows(queue, since: float):
    out = []
    try:
        lines = (Path(queue) / LOG_REL).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for line in lines[-5000:]:
        p = line.split("\t")
        if len(p) < 3:
            continue
        try:
            t = float(p[0])
        except ValueError:
            continue
        if t >= since:
            out.append((t, p[1], p[2]))
    return out


def template_share(queue, now=None, window_min=None) -> dict:
    now = time.time() if now is None else float(now)
    cfg = load_config(queue)
    win = float(window_min or cfg["window_min"])
    rows = _rows(queue, now - win * 60)
    t = sum(1 for r in rows if r[2] == "template")
    return {"total": len(rows), "template": t, "share": (t / len(rows)) if rows else 0.0, "window_min": win}


def template_blocked(queue, entry, now=None) -> tuple:
    """(blocked, why) for a Codex launch. Only templates are ever blocked."""
    try:
        if classify(entry) != "template":
            return False, ""
        cfg = load_config(queue)
        if not cfg.get("template_cap_enabled"):
            return False, ""
        # Value-mix share cap only. weekly_used_pct is never a block or hold (Rodney: don't throttle on quota %).
        sh = template_share(queue, now, cfg["window_min"])
        cap = float(cfg["template_cap_share"])
        others = sh["total"] - sh["template"]
        # Cap only while higher-value work is also launching. An empty window, or a window of only
        # templates, must not idle Codex (dispatch already sorts templates last).
        if others > 0 and (sh["template"] + 1) > cap * (sh["total"] + 1):
            return True, (f"template mix cap: templates {sh['template']}/{sh['total']} Codex launches in "
                          f"{sh['window_min']:.0f} min, cap {cap:.0%}; execute/qualify/product go first")
    except Exception:  # noqa: BLE001  never block on an error
        return False, ""
    return False, ""


def record_launch(queue, key, entry, now=None) -> None:
    now = time.time() if now is None else float(now)
    try:
        path = Path(queue) / LOG_REL
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{now:.0f}\t{key}\t{classify(entry)}\t{Path(str(entry)).name}\t{stamp}\n")
    except OSError:
        pass


if __name__ == "__main__":
    import sys
    q = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / "agent-queue"
    print(json.dumps({"weekly_used_pct": weekly_used_pct(q), "share_180": template_share(q),
                      "share_30": template_share(q, window_min=30), "config": load_config(q)}, indent=1))
