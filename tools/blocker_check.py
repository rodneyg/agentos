#!/usr/bin/env python3
"""Pre-BLOCKED check (COS-42, Nov 22 2026). Zero AI.

Rodney (t1147u): the system kept marking authorized work BLOCKED because its preferred path was
unavailable (profile not signed in, agent busy, Codex quota, one tool failing). Before any authorized
task is BLOCKED, record:
  a. why_preferred_failed      b. cause: external | own-config
  c. alternatives (other authorized paths)   d. other_runner (agent/tool/session/script that can run it)
  e. permanent_fix (can the dependency be removed)
and try the alternatives first. Only GENUINE blockers stay BLOCKED: missing authorization, security
verification (CAPTCHA, 2FA, "verify it's you"), unavailable credentials, or no capable path.

API
  classify(reason) -> ("genuine" | "self-imposed", label)
  check(task_dir, reason="") -> dict with fields a-e, written to BLOCKER_CHECK.json
  gate(task_dir, reason) -> ("BLOCKED" | "DEFERRED", check)   DEFERRED = self-imposed: reroute, do not stop
CLI
  blocker_check.py TASKDIR [reason]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

GENUINE = [
    ("security-verification", r"captcha|recaptcha|hcaptcha|2fa|two.factor|verification code|security code|sign.in code|"
                              r"verify it.?s you|security check|passkey|one.time code|otp\b|identity verification"),
    ("authorization", r"needs? rodney.?s? (approval|ok|decision|signature|answer)|not authori[sz]ed|approval required|"
                      r"legal signature|requires? (his|rodney.?s) consent|purchase|payment|credit card|billing"),
    ("credentials", r"no (credentials|password|login|account) (on file|available|exists)|credentials? (missing|unavailable)|"
                    r"account (does not exist|required and none)|password (unknown|missing)"),
    ("no-capable-path", r"no capable (path|runner)|no (other|alternative) (path|runner) exists|site (is )?down for everyone|"
                        r"posting (closed|removed|expired)|404 not found"),
]
SELF_IMPOSED = [
    ("agent-busy", r"agent busy|instinct (is )?busy|dots (is )?busy|still working through|open (batch|task) T-\d+|unresponsive"),
    ("ai-quota", r"usage limit|quota|codex (is )?(down|unavailable|exhausted)|gemini (is )?(down|exhausted)|rate.?limit(ed)? by (codex|openai|gemini)"),
    ("preferred-profile", r"(isolated|agent|headless|parallel)[\w\s-]{0,30}(not signed in|signed.out|logged out|unavailable)|"
                          r"not signed in (in|to) the (isolated|agent)|profile unavailable|browser lane (busy|full)"),
    ("routing", r"lane (is )?(full|busy|capped)|cap reached|not routed|wrong lane|screen (lane )?busy|desktop busy"),
    ("tool-failure", r"timed? ?out|tool (error|failed)|exit -?\d+|crash(ed)?|transient|playwright error|cdp|connection reset"),
]
ALTERNATIVES = {
    "agent-busy": ["queue behind the open batch and ask the agent to interleave at a safe boundary",
                   "route the batch to the other agent (Dots or Instinct) when eligible",
                   "headless or browser-parallel lane for public ATS pages"],
    "ai-quota": ["deterministic script (no AI) for the same outcome",
                 "other installed and signed-in AI (Antigravity/Gemini when its quota is up)",
                 "Instinct or Dots handoff by iMessage",
                 "DEFERRED with resume-when = provider reset; never relaunch into the limit"],
    "preferred-profile": ["another existing signed-in session usable without touching Rodney's desktop",
                          "official API with existing credentials", "Instinct or Dots (their own signed-in browsers)",
                          "smallest ask: Rodney signs in once in the agent profile"],
    "routing": ["another lane with capacity", "run later at idle time (screen lane)"],
    "tool-failure": ["retry once with backoff", "alternate tool for the same step", "script fallback"],
}


def _route(reason: str):
    """Canonical registry route (docs/CAPABILITIES.md), e.g. GoDaddy DNS -> Instinct (Rodney t1554u)."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import capability_routes
        return capability_routes.match(reason or "")
    except Exception:
        return None


def classify(reason: str) -> tuple[str, str]:
    text = (reason or "").lower()
    r = _route(text)
    if r and not re.search(GENUINE[0][1], text):
        return "self-imposed", "capability-route"
    for label, rx in GENUINE:
        if re.search(rx, text):
            return "genuine", label
    for label, rx in SELF_IMPOSED:
        if re.search(rx, text):
            return "self-imposed", label
    return "genuine", "unclassified"


def _reason_from(task_dir: Path) -> str:
    for name in ("BLOCKED.md", "RESULT.md", "NEEDS-RODNEY.md"):
        p = task_dir / name
        if p.is_file():
            return p.read_text(encoding="utf-8", errors="replace")[:4000]
    return ""


def check(task_dir, reason: str = "") -> dict:
    d = Path(task_dir)
    reason = reason or _reason_from(d)
    kind, label = classify(reason)
    first = next((ln.strip() for ln in reason.splitlines() if ln.strip() and not ln.startswith("STATUS")), "")[:200]
    prior = {}
    p = d / "BLOCKER_CHECK.json"
    if p.is_file():
        try:
            prior = json.loads(p.read_text())
        except ValueError:
            prior = {}
    out = {
        "a_why_preferred_failed": prior.get("a_why_preferred_failed") or first,
        "b_cause": prior.get("b_cause") or ("external" if kind == "genuine" else "own-config"),
        "c_alternatives": prior.get("c_alternatives") or (
            [f"Route to {_route(reason)['agent']}: {_route(reason)['how']} ({_route(reason)['provenance']})"]
            if label == "capability-route" and _route(reason) else ALTERNATIVES.get(label, [])),
        "d_other_runner": prior.get("d_other_runner") or ("none needed: genuine block" if kind == "genuine"
                                                           else "see c; the dispatcher reroutes before BLOCKED"),
        "e_permanent_fix": prior.get("e_permanent_fix") or ("" if kind == "genuine" else f"remove {label} dependency"),
        "classification": kind, "label": label,
        "alternatives_tried": prior.get("alternatives_tried", []),
    }
    try:
        p.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    except OSError:
        pass
    return out



# Five distinct approaches before BLOCKED (Rodney, voice, Nov 24, 2026, 1:05 PM ET).
# Human-only genuine labels escalate immediately and do not need five tries.
HUMAN_IMMEDIATE = {"security-verification", "authorization", "credentials"}
MIN_APPROACHES = 5
_ATTEMPT_HEAD = re.compile(r"^(?:#{1,3}\s*)?(?:attempt|approach)\s*(\d+)\s*[:.-]?\s*(.*)$", re.I)
# MO-17 (Nov 29): T-...79544224 wrote five approaches as a numbered list
# ("1. Queried PR metadata...") and was scored 0/5 because only "Attempt N" heads counted.
_NUMBERED_HEAD = re.compile(r"^(\d+)[.)]\s+(.{12,})$")
_BULLET_HEAD = re.compile(r"^[-*]\s+(.{12,})$")


def _norm_approach(text: str) -> str:
    t = re.sub(r"\s+", " ", (text or "").strip().lower())
    t = re.sub(r"^attempt\s*\d+[:.)\-\s]*", "", t)
    return t[:240]


def logged_approaches(task_dir) -> list[dict]:
    """Return distinct approaches logged in ATTEMPTS.json, ATTEMPTS.md, CHECKPOINT.md, or BLOCKER_CHECK.json."""
    d = Path(task_dir)
    items = []
    js = d / "ATTEMPTS.json"
    if js.is_file():
        try:
            raw = json.loads(js.read_text(encoding="utf-8"))
        except ValueError:
            raw = []
        if isinstance(raw, dict):
            raw = raw.get("attempts") or raw.get("approaches") or []
        for row in raw or []:
            if isinstance(row, str):
                items.append({"approach": row, "result": ""})
            elif isinstance(row, dict):
                items.append({"approach": row.get("approach") or row.get("method") or row.get("route") or "",
                              "result": row.get("result") or row.get("outcome") or ""})
    for name in ("ATTEMPTS.md", "CHECKPOINT.md"):
        p = d / name
        if not p.is_file():
            continue
        body = p.read_text(encoding="utf-8", errors="replace")
        current = None
        buf = []
        numbered_fallback = []
        for line in body.splitlines():
            raw = line.strip()
            m = _ATTEMPT_HEAD.match(raw)
            if m:
                if current is not None:
                    items.append({"approach": current, "result": " ".join(buf).strip()})
                current = m.group(2).strip() or f"attempt {m.group(1)}"
                buf = []
                continue
            n = _NUMBERED_HEAD.match(raw)
            b = _BULLET_HEAD.match(raw)
            if current is None and (n or b):
                numbered_fallback.append({"approach": (n.group(2) if n else b.group(1)).strip(), "result": ""})
                continue
            if current is not None:
                buf.append(raw)
        if current is not None:
            items.append({"approach": current, "result": " ".join(buf).strip()})
        elif numbered_fallback:
            items.extend(numbered_fallback)
    chk = d / "BLOCKER_CHECK.json"
    if chk.is_file():
        try:
            prior = json.loads(chk.read_text(encoding="utf-8"))
        except ValueError:
            prior = {}
        for row in prior.get("alternatives_tried") or []:
            if isinstance(row, str):
                items.append({"approach": row, "result": ""})
            elif isinstance(row, dict):
                items.append({"approach": row.get("approach") or row.get("method") or "",
                              "result": row.get("result") or ""})
    # de-dupe by normalized approach text; keep order
    seen = set()
    distinct = []
    for it in items:
        key = _norm_approach(it.get("approach") or "")
        if not key or key in seen:
            continue
        seen.add(key)
        distinct.append(it)
    return distinct


def gate(task_dir, reason: str = "") -> tuple[str, dict]:
    c = check(task_dir, reason)
    if c["classification"] == "self-imposed":
        return "DEFERRED", c
    approaches = logged_approaches(task_dir)
    c["attempts_logged"] = len(approaches)
    c["attempts"] = approaches
    if c.get("label") in HUMAN_IMMEDIATE:
        c["blocked_gate"] = "human-only"
        return "BLOCKED", c
    if len(approaches) < MIN_APPROACHES:
        c["blocked_gate"] = "insufficient-attempts"
        c["d_other_runner"] = c.get("d_other_runner") or "try another agent or a different authorized path; log it in ATTEMPTS.md"
        return "INSUFFICIENT_ATTEMPTS", c
    c["blocked_gate"] = "five-attempts"
    return "BLOCKED", c


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    v, c = gate(sys.argv[1], " ".join(sys.argv[2:]))
    print(json.dumps({"verdict": v, **c}, indent=1))
