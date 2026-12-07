#!/usr/bin/env python3
"""COS-284 master test: the Dec 4 2026 systems Rodney described are in the shared rules, generated into every agent's
instructions, enforced where a hook exists, and verified by running the real tools. Exit 0 only if everything passes."""
import re, subprocess, sys
from pathlib import Path
T = Path(__file__).resolve().parent
Q = T.parent
sys.path.insert(0, str(T))
bad = []
def check(n, ok, x=""):
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else " " + str(x)))
    if not ok: bad.append(n)

rules = (Q / "TASK_RULES.md").read_text(encoding="utf-8")
heads = [l[3:] for l in rules.splitlines() if l.startswith("## ")]
SECTIONS = {
    "Physical mail goes through PostGrid": "PHYSICAL_MAIL_RULE.md",
    "Voice input, side conversations and hit/miss logging": "VOICE_AND_SIDE_TALK_RULE.md",
    "Delegation, handoffs, sign-in routing and options": "ROUTING_AND_HANDOFF_RULE.md",
    "Free note taker and the unified booking link": "NOTETAKER_AND_BOOKING_RULE.md",
    "Google Drive filing map, formats and privacy": "DRIVE_FILING_RULE.md",
}
agents = (Path.home() / ".codex" / "AGENTS.md").read_text(encoding="utf-8")
for h, f in SECTIONS.items():
    check(f"TASK_RULES section + canonical file + generated pointer: {h}",
          any(x.startswith(h) for x in heads) and (Q / "rules" / f).is_file() and f'"{h}"' in agents, h)
for f in list(SECTIONS.values()) + ["PRE_MEETING_PROTOCOL.md"]:
    t = (Q / "rules" / f).read_text(encoding="utf-8")
    check(f"no em or en dash in rules/{f}", not re.search("[\u2013\u2014]", t))
sched = (Q / "rules" / "SCHEDULING_JUDGMENT_RULE.md").read_text(encoding="utf-8")
for must in ("judgment", "end of a day when he is already out", "hard stop", "Never ask Rodney", "double-book", "right before you book", "tools/scheduling.py", "pick_slot", "assert_no_conflict"):
    check(f"scheduling rule text mentions: {must}", must.lower() in sched.lower(), must)
sched_sec = rules[rules.index("## Scheduling judgment"):]
check("TASK_RULES scheduling section names the hard stop and the code", "hard stop" in sched_sec[:1500] and "tools/scheduling.py" in sched_sec[:1500])
check("scheduling rule is in the generated pointers for every agent file", all("Scheduling judgment" in (Q / n).read_text() for n in ("AGENTS.md", "CLAUDE.md", "GEMINI.md")))
for onb in ("start-people.md", "start-agent.md"):
    t = (Q / "docs" / "onboarding" / onb).read_text(encoding="utf-8") if (Q / "docs" / "onboarding" / onb).exists() else ""
    check(f"onboarding source {onb} carries the scheduling judgment rule", "Scheduling judgment" in t and "hard stop" in t.lower(), onb)
check("tool-selection item (Claude first) is in the routing rule", "Claude first" in (Q / "rules" / "ROUTING_AND_HANDOFF_RULE.md").read_text())
check("pre-meeting section carries the COS-284 verification bullet", "tools/meeting_status.sh" in rules)
check("generated AGENTS.md, CLAUDE.md, GEMINI.md identical", all((Q / n).read_text() == agents for n in ("AGENTS.md", "CLAUDE.md", "GEMINI.md")))
for must in ("calendly.com/rg2official", "PostGrid", "Person-40", "daily-hiringcafe-sweep-remote-170k", "easiest", "Easiest"):
    check(f"rules text mentions {must}", must in rules or any(must in (Q / "rules" / f).read_text() for f in SECTIONS.values()), must)

import capability_routes, needs_rodney_guard as g
for text, agent in [("Rodney needs to print and mail the hardship letter to Perpay", "send_letter"), ("send Rodney the Maps link for the walk", "Instinct"),
                    ("Need Rodney to type the LastPass master password for the Arclab Google password step", "Codex"), ("hand off the account setup to Instinct", "Instinct")]:
    r = capability_routes.match(text)
    check(f"route: {text[:50]}", bool(r) and agent in r["agent"] + r["how"], r)
    d = g.classify(text, "", Q)
    check(f"needs_rodney_guard rejects as ask: {text[:50]}", (not d.allowed) and d.reason in ("capability_route", "proven_path") and "Route to" in d.default, (d.allowed, d.reason))  # a lesson learned tonight can win first; both route
check("unrelated ask is not routed", capability_routes.match("Fix the failing unit test in Vouch") is None)
check("card entry for PostGrid stays with Rodney", capability_routes.match("Rodney must pay for the PostGrid letter with his card") is None)

for cmd, name in [([sys.executable, str(T / "test_send_letter.py")], "send_letter"), ([sys.executable, str(T / "test_name_check.py")], "name_check"),
                  ([sys.executable, str(T / "test_cos284_helpers.py")], "notetaker + hitmiss"), ([sys.executable, str(T / "test_desktop_guard.py")], "desktop_guard (dictation not a call)"),
                  ([sys.executable, str(T / "test_drive_file_for.py")], "drive filing map + lookup tool"),
                  (["/bin/bash", str(T / "test_meeting_pause_cos284.sh")], "meeting pause"), ([sys.executable, str(T / "gen_agents_md.py"), "--check"], "generated instructions up to date"),
                  ([sys.executable, str(T / "test_scheduling.py")], "scheduling (conflict refused, end of day while out, late event caught)"),
                  ([sys.executable, str(T / "test_offboard_check.py")], "offboard_check (read only, register, legacy folders flagged)")]:
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    check(f"subtest {name}", p.returncode == 0, (p.stdout + p.stderr)[-300:])
print("cos284 systems test", "FAIL: " + "; ".join(bad) if bad else "PASS")
sys.exit(1 if bad else 0)
