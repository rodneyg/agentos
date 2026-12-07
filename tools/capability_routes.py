#!/usr/bin/env python3
"""Capability routes read from the canonical registry docs/CAPABILITIES.md (Rodney t1550u, t1554u, Nov 26 2026).

The registry's CURATED routes block holds lines `- route | <regex> | <agent> | <how to request> | <provenance>`.
needs_rodney_guard.py and blocker_check.py call match(): work a named agent can do is routed to that agent,
never posed to Rodney as an ask or a blocker. Zero AI. CLI: capability_routes.py "text" -> JSON match or null.

t1791u / t1793u: when the agent browser is blocked by a sign-in or passkey wall on
authorized work, match() routes to Rodney's regular Chrome on the Mac Mini instead
of treating the wall as human-only. Money, binding signatures, and unapproved sends
stay with Rodney.
"""
from __future__ import annotations
import json, os, re, sys
from pathlib import Path

def _reg() -> Path:
    return Path(os.environ.get("AQ_ROOT", Path.home() / "agent-queue")) / "docs" / "CAPABILITIES.md"

_CACHE: dict = {}

def routes(path: Path | None = None) -> list[dict]:
    p = Path(path) if path else _reg()
    try:
        st = p.stat(); key = (str(p), st.st_mtime_ns)
    except OSError:
        return []
    if key in _CACHE:
        return _CACHE[key]
    text = p.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"<!-- CURATED:routes START -->\n(.*?)<!-- CURATED:routes END -->", text, re.S)
    out = []
    for line in (m.group(1) if m else "").splitlines():
        f = [x.strip() for x in line.strip().split(" | ")]
        if len(f) == 5 and f[0] == "- route":
            try:
                out.append({"rx": re.compile(f[1], re.I), "pattern": f[1], "agent": f[2], "how": f[3], "provenance": f[4]})
            except re.error:
                continue
    _CACHE.clear(); _CACHE[key] = out
    return out

# Steps that stay with Rodney even when an agent owns the capability: money, signatures, security checks.
HUMAN_ONLY = re.compile(r"\b(buy\w*|bought|purchas\w*|pay\w*|renew\w*|order card|invoice\w*|signature|e-?sign\w*|docusign|captcha|2fa|two.factor|"
                        r"verification code|passkey|one.time code)\b", re.I)


# Of HUMAN_ONLY, only these are access obstacles that a demonstrated working path can make unnecessary
# (t1774u, BTO YouTube: Codex/agent-parallel reached Studio with no passkey after Instinct hit one).
MONEY_OR_SIGNATURE = re.compile(r"\b(buy\w*|bought|purchas\w*|pay\w*|renew\w*|order card|invoice\w*|signature|e-?sign\w*|docusign)\b", re.I)

# t1791u: unapproved outbound send still stays with Rodney even when a browser fallback exists.
UNAPPROVED_SEND = re.compile(
    r"\b(click send|press send|send this (?:email|message|imessage|i-message|dm)|unapproved send)\b",
    re.I,
)

AGENT_BROWSER_RE = re.compile(
    r"\b(agent[- ](?:parallel|browser)|agent profile|cdp(?:\s+127\.0\.0\.1:)?\s*9460)\b",
    re.I,
)
AUTH_WALL_RE = re.compile(
    r"\b("
    r"sign[- ]?in|signin|log[- ]?in|passkey|verify it'?s you|verify it is you"
    r"|confirmidentifier|accounts\.google|password prompt|not[_ ]signed[_ ]in"
    r"|session (?:expired|blocked)|auth(?:entication)? (?:wall|block|prompt)"
    r"|google['’s]? sign-in"
    r")\b",
    re.I,
)
REGULAR_CHROME_TRIED_RE = re.compile(
    r"\b("
    r"regular_chrome_tried\s*[:=]\s*(?:yes|true|1)"
    r"|regular(?: mini)? chrome (?:was |has been )?(?:tried|used|opened|attempted|checked)"
    r"|(?:tried|used|attempted|opened|checked) (?:it (?:in|via|with) |via |with |in )?(?:rodney'?s )?regular(?: everyday)?(?: mini)? chrome"
    r"|everyday chrome (?:was |has been )?(?:tried|used|attempted|opened|checked)"
    r")\b",
    re.I,
)

# How screen-lane jobs should describe the regular-Chrome fallback (also asserted in tests).
REGULAR_CHROME_FALLBACK_PROMPT = (
    "Browser work uses the isolated agent profile first (task-local Playwright, or the "
    "agent-parallel profile). If that profile is blocked by a sign-in or passkey wall on "
    "authorized work, automatically fall back to Rodney's regular Chrome already running "
    "on the Mac Mini (owner rule t1789u/t1791u/t1793u) and finish the work there. Still "
    "never click unapproved pay, spend, binding signature, or send; never steal focus when "
    "desktop_guard says Rodney is active."
)

HOW_REGULAR_CHROME = (
    "Use Rodney's regular Chrome already running on the Mac Mini, where the passkey or "
    "Google session is already approved. Do not escalate. Never click unapproved pay, "
    "spend, binding signature, or send."
)


def agent_browser_auth_block(text: str) -> bool:
    """True when the isolated agent browser (or agent-parallel / CDP 9460) hit a sign-in or passkey wall."""
    t = text or ""
    if not AGENT_BROWSER_RE.search(t):
        return False
    if not AUTH_WALL_RE.search(t):
        return False
    # Require the two signals to be about the same situation (both present is enough;
    # a generic 'login' in a different paragraph still counts as untried fallback needed).
    return True


def regular_chrome_tried(text: str) -> bool:
    return bool(REGULAR_CHROME_TRIED_RE.search(text or ""))


def regular_chrome_untried(text: str) -> bool:
    """Agent-browser auth/session block with no recorded regular-Chrome attempt."""
    return agent_browser_auth_block(text or "") and not regular_chrome_tried(text or "")


def _fallback_forbidden(text: str) -> bool:
    """Do not auto-route money, binding signatures, or unapproved sends to a browser click."""
    t = text or ""
    return bool(MONEY_OR_SIGNATURE.search(t) or UNAPPROVED_SEND.search(t))


def regular_chrome_fallback(text: str, path: Path | None = None) -> dict | None:
    """Route authorized work to regular Mini Chrome when the agent browser is blocked and that path is untried."""
    t = text or ""
    if not regular_chrome_untried(t):
        return None
    if _fallback_forbidden(t):
        return None
    return {
        "pattern": "regular_chrome_fallback",
        "agent": "Codex screen lane / regular Mini Chrome",
        "how": HOW_REGULAR_CHROME,
        "provenance": "Rodney t1789u, t1791u, t1793u, Dec 1 2026",
    }


def proven_route(text: str, path: Path | None = None) -> dict | None:
    """Behavior 3 (t1774u): before choosing an agent or declaring an access blocker, prefer the agent/lane a
    recorded lesson proved works for this situation (state/postmortems.jsonl lessons). Never for money or
    signatures."""
    if MONEY_OR_SIGNATURE.search(text or ""):
        return None
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import postmortem
        q = Path(path).parent.parent if path else None
        hit = postmortem.proven_path(text, action="route", queue=q) or postmortem.proven_path(text, action="blocker", queue=q)
    except Exception:
        return None
    if not hit:
        return None
    return {"pattern": "lesson:" + str(hit.get("id")), "agent": hit.get("prefer_agent") or "Codex",
            "how": postmortem.lesson_hint(hit), "provenance": f"lesson {hit.get('id')} (t1774u)", "lesson": hit.get("id")}


def match(text: str, path: Path | None = None) -> dict | None:
    lesson_route = proven_route(text, path)
    if lesson_route:
        return lesson_route
    # t1791u: a recorded regular-Chrome fallback beats the HUMAN_ONLY passkey/sign-in short-circuit.
    fallback = regular_chrome_fallback(text, path)
    if fallback:
        return fallback
    if HUMAN_ONLY.search(text or ""):
        return None
    for r in routes(path):
        if r["rx"].search(text or ""):
            return {k: v for k, v in r.items() if k != "rx"}
    return None

if __name__ == "__main__":
    print(json.dumps(match(" ".join(sys.argv[1:]))))
