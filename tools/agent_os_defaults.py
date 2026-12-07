#!/usr/bin/env python3
"""Agent OS defaults: infrastructure-level behavior every agent inherits at launch (Rodney, Dec 2 2026, permanent).

Four rules, loaded as code rather than copied into each agent:
  AMBITIOUS OUTPUT RULE      never self-limit outreach, distribution or execution volume; at least 10 recipients
                             per send (not 1); default 10-30 per outreach wave unless Rodney caps a specific send.
  AGGRESSIVE 24/7 OPERATION  agents run around the clock, so volume and persistence are expected: work every open
                             lane, follow up on non-responses, expand recipient lists, parallelize attempts.
  SCRAPPY-FOUNDER STANDARD   think like a scrappy, resourceful founder: non-obvious verticals (states, cities, universities,
                             school districts, hospital systems), maximum volume, failed sends are free data, propose
                             outside-the-box ideas, never self-limit to what normally gets done.
  OUTCOMES-ONLY FILTER       report outcomes and results only; no low-stakes operational details, tool caveats or minor flags unless
                             they block or change an outcome; no permission-seeking or clarifying questions for non-consequential work.
None of the rules overrides the consequential-decisions approval rule (tools/consequential_gate.py), the send and
approval gates in tools/policy.py, exclusion lists or interview-hold lists. Canonical text:
rules/AMBITIOUS_OUTPUT_RULE.md. Tunables: config/agent_os_defaults.json (floors enforced here).

Consumers (every one imports this module, so a future agent inherits with no per-agent copy-paste):
  dispatch_pass.launch()      writes AGENT_OS_DEFAULTS.md into the task folder at claim time and logs it
  headless.sh claude.sh gemini.sh screen.sh   append prompt_line() to the launch prompt
  tools/cloud_run.py          appends prompt_line() to the Codex Cloud prompt
  tools/handoff_runner.py     carries handoff_line() in every Instinct / Dots handoff
  tools/operating_loop.py     merges operating_loop_defaults() into its config defaults and status
  tools/policy.py             policy.agent_os_defaults() exposes all three rules to every policy consumer
  tools/gen_agents_md.py      generates the AGENTS.md / CLAUDE.md / GEMINI.md section from the same text
Usage: agent_os_defaults.py show | prompt-line | handoff-line | rule-text | wave AVAILABLE [--requested N] [--cap N]
       | inherit DIR | verify | selftest
Stdlib only, Python 3.9. Never raises into a caller: every public helper falls back to the built-in defaults.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
Q = Path(os.environ.get("AQ_ROOT") or HERE.parent)

VERSION = "20261202-ambitious-4"
FLOOR_MIN_RECIPIENTS = 10
FLOOR_WAVE_MIN = 10
FLOOR_WAVE_MAX = 30

BUILTIN = {
    "ambitious_output": {
        "min_recipients_per_send": FLOOR_MIN_RECIPIENTS,
        "default_wave_min": FLOOR_WAVE_MIN,
        "default_wave_max": FLOOR_WAVE_MAX,
        "arbitrary_self_limit": False,
        "assume_channel_handles_volume": True,
        "on_channel_failure": "switch_to_next_best_option",
    },
    "aggressive_24_7": {
        "always_on": True,
        "work_every_open_lane": True,
        "follow_up_non_responses": True,
        "expand_recipient_lists": True,
        "parallelize_attempts": True,
        "throttle_for_fear_of_bothering_people": False,
    },
    "scrappy_founder": {
        "enabled": True,
        "imagine_non_obvious_verticals": True,
        "example_verticals": ["states", "cities", "municipalities", "universities", "school districts", "hospital systems"],
        "default_distribution_volume": "10-30+ recipients per ambitious output rule",
        "failed_sends_are_data": True,
        "propose_outside_the_box_ideas": True,
        "never_self_limit_to_category_norms": True,
    },
    "outcomes_only": {
        "enabled": True,
        "report_outcomes_and_results_only": True,
        "surface_low_stakes_details": False,
        "ask_permission_for_non_consequential_work": False,
        "attention_worthy": ["outcomes", "blockers to outcomes", "decisions requiring explicit approval under the consequential-decisions rule"],
    },
}

AMBITIOUS_TEXT = (
    "AMBITIOUS OUTPUT RULE: Never limit outreach, distribution, or execution volume arbitrarily. When sending a pitch, "
    "proposal, script, or any communication, send it to at least 10 recipients (not 1). Default to 10-30 recipients per "
    "outreach wave unless Rodney explicitly caps the number for a specific send. Apply the same ambition to any task "
    "where volume of attempts, sends, or parallel executions can increase the chance of success; do not self-limit. "
    "Assume a tool or channel can handle the volume until it proves otherwise, then switch to the next best option. "
    "This rule does not override the consequential-decisions approval rule: it governs ordinary outreach and execution "
    "volume, not consequential changes to employment, finances, legal matters, relationships, or irreversible actions."
)
AGGRESSIVE_TEXT = (
    "AGGRESSIVE 24/7 OPERATION: Because agents operate continuously around the clock, volume and persistence are "
    "expected, not exceptional. Recruiting, outreach, and opportunity-seeking should be treated like aggressive "
    "recruiting: keep working every open lane at all hours, follow up on non-responses, expand recipient lists, and "
    "parallelize attempts. Do not throttle activity out of caution about bothering people. The 24/7 capacity is the "
    "reason to be aggressive, not a reason to batch and wait. This still does not override the consequential-decisions "
    "approval rule."
)
OUTCOMES_QUOTE = ("Who gives a fuck about that? Stop telling me about like shit like that. I don't give a fuck about. "
                  "I care about outcomes and focus on that.")
OUTCOMES_TEXT = (
    "OUTCOMES-ONLY FILTER: \"" + OUTCOMES_QUOTE + "\" Agents must filter all communication and reporting through this lens: "
    "report outcomes and results only. Do not surface low-stakes operational details, tool caveats, or minor flags unless they "
    "directly block or change an outcome. Do not ask permission-seeking or clarifying questions for non-consequential work: "
    "decide and execute. The only things worth Rodney's attention are outcomes, blockers to outcomes, and decisions that "
    "require his explicit approval under the consequential-decisions rule."
)
SCRAPPY_TEXT = (
    "SCRAPPY-FOUNDER STANDARD: Every agent must operate with the mindset of a scrappy, highly resourceful founder. That means: "
    "(1) imagine non-obvious use cases and verticals the way a creative founder would, for example pitching to states, cities, "
    "municipalities, universities, school districts, hospital systems, anywhere a budget line could exist; (2) default to maximum "
    "distribution volume (10-30+ recipients) per the ambitious output rule; (3) treat failed sends as free data, not reasons to stop; "
    "(4) proactively propose creative, outside-the-box ideas even if they seem unlikely to work, because those are the ideas nobody "
    "else is having; (5) never self-limit based on what \"normally\" gets done in a category. This rule governs ideation and execution "
    "posture for ordinary work and does not override the consequential-decisions approval rule."
)
GATES_TEXT = (
    "Existing send, approval, exclusion and interview-hold gates and the consequential-decisions gate stay in force; "
    "an explicit Rodney cap on a specific send overrides the default for that send only."
)


def _merge(base: dict, user: dict) -> dict:
    out = json.loads(json.dumps(base))
    for section, vals in (user or {}).items():
        if section.startswith("_") or not isinstance(vals, dict) or section not in out:
            continue
        out[section].update(vals)
    return out


def load(q=None) -> dict:
    """Defaults merged with config/agent_os_defaults.json; the rule floors are always enforced."""
    root = Path(q) if q else Q
    cfg = json.loads(json.dumps(BUILTIN))
    try:
        cfg = _merge(cfg, json.loads((root / "config" / "agent_os_defaults.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    a = cfg["ambitious_output"]
    try:
        a["min_recipients_per_send"] = max(int(a.get("min_recipients_per_send", 0)), FLOOR_MIN_RECIPIENTS)
        a["default_wave_min"] = max(int(a.get("default_wave_min", 0)), FLOOR_WAVE_MIN)
        a["default_wave_max"] = max(int(a.get("default_wave_max", 0)), FLOOR_WAVE_MAX, a["default_wave_min"])
    except (TypeError, ValueError):
        a.update(BUILTIN["ambitious_output"])
    a["arbitrary_self_limit"] = False  # not configurable: the rule forbids arbitrary self-limits
    g = cfg["aggressive_24_7"]
    g["always_on"] = True
    g["throttle_for_fear_of_bothering_people"] = False
    o = cfg["outcomes_only"]
    o["enabled"] = True  # not configurable: permanent, mandatory
    o["surface_low_stakes_details"] = False
    o["ask_permission_for_non_consequential_work"] = False
    o["report_outcomes_and_results_only"] = True
    s = cfg["scrappy_founder"]
    s["enabled"] = True  # not configurable: permanent, mandatory
    s["never_self_limit_to_category_norms"] = True
    s["failed_sends_are_data"] = True
    cfg["version"] = VERSION
    return cfg


def rule_text() -> str:
    return AMBITIOUS_TEXT + "\n\n" + AGGRESSIVE_TEXT + "\n\n" + SCRAPPY_TEXT + "\n\n" + OUTCOMES_TEXT + "\n\n" + GATES_TEXT


def prompt_line(q=None) -> str:
    """One line appended to every lane runner prompt. No local paths, no em or en dashes."""
    a = load(q)["ambitious_output"]
    return (f"Agent OS defaults (Rodney, permanent, loaded by tools/agent_os_defaults.py): {AMBITIOUS_TEXT} "
            f"(Floors: at least {a['min_recipients_per_send']} recipients per send, default "
            f"{a['default_wave_min']}-{a['default_wave_max']} per wave.) {AGGRESSIVE_TEXT} {SCRAPPY_TEXT} {OUTCOMES_TEXT} {GATES_TEXT}")


SCRAPPY_HANDOFF = (
    "Think like a scrappy, resourceful founder: imagine non-obvious buyers and verticals (states, cities, universities, school districts, "
    "hospital systems, anywhere a budget line could exist), treat failed sends as free data and keep going, propose outside-the-box ideas "
    "even if unlikely, and never limit yourself to what normally gets done in a category."
)


OUTCOMES_HANDOFF = (
    "OUTCOMES-ONLY FILTER, Rodney's words: \"" + OUTCOMES_QUOTE + "\" Report outcomes and results only. Skip low-stakes operational details, tool "
    "caveats and minor flags unless they block or change an outcome. Do not ask permission-seeking or clarifying questions for non-consequential "
    "work: decide and execute. Only outcomes, blockers to outcomes, and decisions needing his explicit approval under the consequential-decisions "
    "rule are worth his attention."
)


def handoff_line(q=None) -> str:
    """Plain-text line for Instinct / Dots handoffs and iMessage (no paths, no dashes beyond a hyphen range)."""
    a = load(q)["ambitious_output"]
    return (f"Rodney's standing rules: never limit outreach or execution volume arbitrarily. Send every pitch, proposal, "
            f"script or message to at least {a['min_recipients_per_send']} recipients, default {a['default_wave_min']}-"
            f"{a['default_wave_max']} per wave, unless Rodney caps a specific send. Work every open lane around the clock, "
            f"follow up on non-responses, expand recipient lists, parallelize attempts, and do not throttle out of caution "
            f"about bothering people. If a tool or channel fails at volume, switch to the next best option. {SCRAPPY_HANDOFF} {OUTCOMES_HANDOFF} {GATES_TEXT}")


def operating_loop_defaults(q=None) -> dict:
    """Keys merged into tools/operating_loop.py DEFAULTS (user config/operating_loop.json still wins)."""
    cfg = load(q)
    a = cfg["ambitious_output"]
    return {
        "agent_os_version": VERSION,
        "aggressive_24_7": True,
        "outreach_wave_min": a["min_recipients_per_send"],
        "outreach_wave_default_min": a["default_wave_min"],
        "outreach_wave_default_max": a["default_wave_max"],
        "follow_up_non_responses": True,
        "expand_recipient_lists": True,
        "parallelize_attempts": True,
        "scrappy_founder": True,
        "outcomes_only": True,
        "report_outcomes_only": True,
        "ask_permission_for_non_consequential_work": False,
        "scrappy_example_verticals": list(cfg["scrappy_founder"]["example_verticals"]),
    }


def status_line(q=None) -> str:
    o = operating_loop_defaults(q)
    return (f"Agent OS defaults {o['agent_os_version']}: 24/7 aggressive + scrappy-founder + outcomes-only on, outreach wave "
            f"{o['outreach_wave_default_min']}-{o['outreach_wave_default_max']} (min {o['outreach_wave_min']} per send), "
            f"consequential gate preserved")


def wave_size(available: int, requested=None, rodney_cap=None, q=None) -> dict:
    """Recipients for one outreach wave. A Rodney cap for this specific send is the only thing that lowers it
    below the floor; otherwise the target is never under the minimum and is not capped at the default max when a
    larger number is asked for. If fewer qualified recipients exist than the target, expand the list first."""
    a = load(q)["ambitious_output"]
    avail = max(int(available or 0), 0)
    note = ""
    if rodney_cap is not None:
        target = max(int(rodney_cap), 0)
        note = "explicit Rodney cap for this send"
    elif requested:
        target = max(int(requested), a["min_recipients_per_send"])
    else:
        target = a["default_wave_max"]
    send_now = min(target, avail)
    expand = max(target - avail, 0) if rodney_cap is None else 0
    if expand:
        note = (note + "; " if note else "") + f"expand the list by {expand} before sending; do not fall back to one"
    return {"target": target, "send_now": send_now, "expand_by": expand, "capped_by_rodney": rodney_cap is not None,
            "note": note}


def inherit(folder, q=None) -> bool:
    """Write AGENT_OS_DEFAULTS.md into a task folder (never overwrites, never deletes). True when written."""
    try:
        d = Path(folder)
        dest = d / "AGENT_OS_DEFAULTS.md"
        if not d.is_dir() or dest.exists():
            return False
        dest.write_text("# Agent OS defaults (inherited at dispatch, Rodney Dec 2 2026, permanent)\n\n" + rule_text()
                        + "\n\nCanonical text: rules/AMBITIOUS_OUTPUT_RULE.md. Loader: tools/agent_os_defaults.py.\n",
                        encoding="utf-8")
        return True
    except OSError:
        return False


WIRED = {
    "dispatch_pass.py": "agent_os_defaults",
    "headless.sh": "agent_os_defaults.py",
    "claude.sh": "agent_os_defaults.py",
    "gemini.sh": "agent_os_defaults.py",
    "screen.sh": "agent_os_defaults.py",
    "tools/cloud_run.py": "agent_os_defaults",
    "tools/handoff_runner.py": "agent_os_defaults",
    "tools/operating_loop.py": "agent_os_defaults",
    "tools/policy.py": "agent_os_defaults",
    "tools/gen_agents_md.py": "agent_os_defaults",
    "tools/consequential_gate.py": None,  # must still exist
}


def verify(q=None) -> list:
    """Problems found (empty list = healthy): consumers wired, gate preserved, floors intact."""
    root = Path(q) if q else Q
    problems = []
    for rel, needle in WIRED.items():
        p = root / rel
        if not p.is_file():
            problems.append(f"missing {rel}")
        elif needle and needle not in p.read_text(encoding="utf-8", errors="replace"):
            problems.append(f"{rel} does not reference {needle}")
    if not (root / "rules" / "AMBITIOUS_OUTPUT_RULE.md").is_file():
        problems.append("missing rules/AMBITIOUS_OUTPUT_RULE.md")
    a = load(root)["ambitious_output"]
    if "OUTCOMES-ONLY FILTER" not in prompt_line(root) or OUTCOMES_QUOTE not in rule_text():
        problems.append("outcomes-only filter or its verbatim quote missing")
    if "SCRAPPY-FOUNDER STANDARD" not in prompt_line(root):
        problems.append("scrappy-founder standard missing from prompt line")
    if a["min_recipients_per_send"] < FLOOR_MIN_RECIPIENTS or a["default_wave_max"] < FLOOR_WAVE_MAX:
        problems.append("rule floors lowered")
    return problems


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    cmd = args[0] if args else "show"
    if cmd == "show":
        print(json.dumps(load(), indent=2)); return 0
    if cmd == "prompt-line":
        print(prompt_line()); return 0
    if cmd == "handoff-line":
        print(handoff_line()); return 0
    if cmd == "rule-text":
        print(rule_text()); return 0
    if cmd == "wave":
        def opt(name):
            return int(args[args.index(name) + 1]) if name in args else None
        print(json.dumps(wave_size(int(args[1]), opt("--requested"), opt("--cap")))); return 0
    if cmd == "inherit":
        print("written" if inherit(args[1]) else "unchanged"); return 0
    if cmd == "verify":
        probs = verify()
        print("OK" if not probs else "PROBLEMS: " + "; ".join(probs)); return 1 if probs else 0
    if cmd == "selftest":
        import test_agent_os_defaults as t  # noqa: PLC0415
        return t.main()
    print(__doc__); return 2


if __name__ == "__main__":
    sys.exit(main())
