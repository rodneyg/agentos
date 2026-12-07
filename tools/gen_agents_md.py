#!/usr/bin/env python3
"""Generate ~/.codex/AGENTS.md: short pointers into TASK_RULES.md, the one authoritative rules file.

Rodney, Nov 20 2026: lightweight agent-specific instructions derived from authoritative records,
no second copy of any rule. Every pointer must resolve to a real TASK_RULES.md heading, otherwise
nothing is written (a stale pointer is worse than an old file). Atomic write; the previous file is
kept once under docs/archive/. Usage: gen_agents_md.py [--check] [--rules PATH] [--out PATH]
"""
import argparse, os, re, shutil, sys, tempfile
from pathlib import Path

HOME = Path.home()
QUEUE = HOME / "agent-queue"

# Agent OS defaults (Rodney, Dec 2 2026): the ambitious-output hint is built from tools/agent_os_defaults.py so the
# generated AGENTS.md / CLAUDE.md / GEMINI.md always reflect the infrastructure defaults.
try:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import agent_os_defaults as _aod
    _a = _aod.load(QUEUE)["ambitious_output"]
    _AOS_HINT = (f"PERMANENT: never limit outreach or execution volume arbitrarily; at least {_a['min_recipients_per_send']} recipients per send, "
                 f"default {_a['default_wave_min']}-{_a['default_wave_max']} per wave unless Rodney caps a specific send; aggressive 24/7 operation "
                 "(every open lane, follow up on non-responses, expand lists, parallelize); loaded by tools/agent_os_defaults.py; never overrides the consequential gate")
    _SCRAPPY_HINT = ("PERMANENT: think like a scrappy, resourceful founder; imagine non-obvious verticals (states, cities, universities, school districts, "
                     "hospital systems), maximum distribution volume, failed sends are free data, propose outside-the-box ideas, never self-limit to category norms; "
                     "loaded by tools/agent_os_defaults.py; never overrides the consequential gate")
    _OUTCOMES_HINT = ("PERMANENT: report outcomes and results only; no low-stakes operational details, tool caveats or minor flags unless they block or change an outcome; "
                      "no permission-seeking or clarifying questions for non-consequential work, decide and execute; only outcomes, blockers and consequential approvals reach Rodney; "
                      "verbatim quote in rules/AMBITIOUS_OUTPUT_RULE.md and tools/agent_os_defaults.py")
except Exception:  # noqa: BLE001
    _SCRAPPY_HINT = "PERMANENT: scrappy-founder standard (rules/AMBITIOUS_OUTPUT_RULE.md); never overrides the consequential gate"
    _OUTCOMES_HINT = "PERMANENT: report outcomes and results only; decide and execute non-consequential work without asking (rules/AMBITIOUS_OUTPUT_RULE.md)"
    _AOS_HINT = ("PERMANENT: at least 10 recipients per send, default 10-30 per wave unless Rodney caps a specific send; aggressive 24/7 operation; "
                 "never overrides the consequential gate (rules/AMBITIOUS_OUTPUT_RULE.md)")

# (heading prefix in TASK_RULES.md, one-line hint). Order is the reading order for an agent.
POINTERS = [
    ("Operating charter", "goal order, value tiers A to D, resolve ordinary problems yourself"),
    ("Consequential decisions require Rodney's explicit approval", "PERMANENT (t1921u): employment/resume, money, legal/IP, relationships, sensitive info and irreversible changes need his explicit approval (RODNEY_APPROVAL); never override a source he designated or turn an inference into fact; present discrepancies with evidence; ordinary work continues; enforced by stage_lint via tools/consequential_gate.py"),
    ("Delegation success and failure log", "PERMANENT STANDING RULE (Dec 4 2026, no opt-out): every delegated task on every path gets a row in state/delegation_log.tsv at handoff and an outcome update on result via tools/delegation_log.py (append only, never rewrite history); a missing row is a violation; Mini file is the source of truth, mirrored to Notion, never a bot's memory; monthly tools/reliability_report.py; repeated failures auto-open a review, a security access review and a needs-rodney ask (rules/DELEGATION_LOG_RULE.md)"),
    ("Ambitious output and aggressive 24/7 operation", _AOS_HINT),
    ("Scrappy-founder standard", _SCRAPPY_HINT),
    ("Outcomes-only filter", _OUTCOMES_HINT),
    ("Context-First Deliverable Rule", "PERMANENT (t2012u): collect official assets, earlier versions, source of truth and preferences before making any deliverable; never redraw or AI-generate a logo or wordmark; Beat The Odds uses only #000000, #FFFFFF and #F40000 with the official wordmark file; render and read back before done (rules/CONTEXT_FIRST_AND_RELIABILITY_RULE.md)"),
    ("Capability & Reliability Over Short-Term Conversion", "PERMANENT (t2012u): durable capability and reliability over short-term conversion; done = merged, released and verified live; report from live sources; fix causes with code and tests instead of repeating at volume; never trade trust or brand for speed"),
    ("Rodney's email and login identity", "PERMANENT (t2014u): NEVER use @Person-54.com as Rodney's email or login; always use owner@example.com, including Apple ID and App Store Connect; if a form is prefilled with the old address, clear it and use gmail (rules/RODNEY_EMAIL_IDENTITY_RULE.md)"),
    ("No em dashes in any communication", "PERMANENT (Dec 3 2026): never use an em dash (Unicode U+2014) in any communication, draft, email, DM, social post, App Store copy or reply; they are an AI tell; use commas, periods or natural phrasing instead (rules/NO_EM_DASH_RULE.md)"),
    ("Pre-meeting protocol", "PERMANENT (t2028u/t2029u): tell Rodney how to join before every meeting (direct video link, or that it is a phone call with who is calling and the number); keep calendar sync frequent and local (every 5 minutes); automatic Mini computer-use pause only for video/computer meeting links, never for phone-only calls; a video meeting writes MEETING_SCREEN_HOLD (not PAUSED), check with tools/meeting_status.sh (rules/PRE_MEETING_PROTOCOL.md)"),
    ("Physical mail goes through PostGrid", "PERMANENT (Dec 4 2026): Rodney never prints or mails a letter; mail every physical letter with tools/send_letter (PostGrid, test mode by default, about $1.06 first class and $8 certified, always report the cost); live needs a live key, return address, card Rodney adds and --confirm-cost; routes reject print-or-mail asks to Rodney (rules/PHYSICAL_MAIL_RULE.md)"),
    ("Voice input, side conversations and hit/miss logging", "PERMANENT (Dec 4 2026): voice transcription is imperfect, match spoken names and terms to real emails and contacts first (tools/name_check.py, Ali was Person-40); do not default to silence on possible side talk, reason and say why, and a mistaken answer is the learning signal; log every hit and miss automatically (tools/hitmiss_log.py) (rules/VOICE_AND_SIDE_TALK_RULE.md)"),
    ("Delegation, handoffs, sign-in routing and options", "PERMANENT (Dec 4 2026): easiest path first; Instinct handoffs texted directly never on a card; Maps link while walking to Instinct plus his phone on a card; sign-in, 2FA or emailed-code blocks go straight to Codex on the Mini with LastPass (no sign-in card first); present only the viable option; HiringCafe sweep is routine daily-hiringcafe-sweep-remote-170k (rules/ROUTING_AND_HANDOFF_RULE.md)"),
    ("Free note taker and the unified booking link", "PERMANENT (Dec 4 2026): Chief of Staff auto-joins his video calls as the free note taker but never interviews or sensitive contexts (tools/notetaker_gate.py); one booking link https://calendly.com/rg2official (/work 10 or 30 min, longer needs approval; /personal 90 min) (rules/NOTETAKER_AND_BOOKING_RULE.md)"),
    ("Google Drive filing map, formats and privacy", "PERMANENT (Dec 4 2026): every file goes in Drive under Example Business in the folder, format and name the filing map gives; look it up with tools/drive_file_for.py \"<file kind>\"; create it in place with parentId, private by default, interview and family files never shared, never delete or trash, no em dashes; applies to Codex, Claude Code, Claude, ChatGPT, Gemini, Muse, Instinct and every agent (rules/DRIVE_FILING_RULE.md)"),
    ("Scheduling judgment", "PERMANENT (Dec 4 2026): the manager bot picks the time for personal errands (haircut, appointments) itself around his meetings and location, preferring end of day when he is already out, never asks him for a time; his live calendar is the hard stop (no overlap, re-check right before booking, stale snapshot fails closed); enforced in tools/scheduling.py (pick_slot, assert_no_conflict, commit_booking) (rules/SCHEDULING_JUDGMENT_RULE.md)"),
    ("Agent roster and tool selection", "PERMANENT (Dec 4 2026): Claude Code (claude.sh, LANE=claude) and the Claude app join Codex, Gemini, Muse, Instinct and ChatGPT (Dots); assume Claude can handle a task until it proves otherwise, then fall back to the next best tool; easiest first still wins (rules/ROUTING_AND_HANDOFF_RULE.md item 8)"),
    ("Onboarding docs stay true automatically", "PERMANENT (Dec 4 2026): when you change a rule, tool, route, service or workflow run tools/onboarding_sync.py and update the narrative in docs/onboarding/ in the same task; test_onboarding_docs.py fails on a stale doc; no secrets in docs (rules/ONBOARDING_DOCS_RULE.md)"),
    ("Access control, offboarding and secrets", "PERMANENT (Dec 4 2026): role-based access (Owner Rodney only, Operator, Contributor, Viewer, External) via groups and shared folders, secrets in LastPass shared folders by role, register in state/access_register.csv, offboarding checklist, tools/offboard_check.py read only; never change real sharing without Rodney's approval (rules/ACCESS_CONTROL_RULE.md)"),
    ("PGP keys and encryption", "PERMANENT (Dec 4 2026): private key and passphrase only in LastPass (Shared-Agent-Infra/PGP), never in a bot's memory, output or logs; use tools/pgp_tool.py only (public-key encrypt and verify; decrypt and sign with the passphrase piped from LastPass, needs --purpose and --role); PGP for outside parties, signed attestations and archived sensitive docs, not for normal SaaS or credentials (rules/PGP_RULE.md)"),
    ("Recurring audits live in one schedule", "PERMANENT (COS-287, Dec 4 2026): every recurring audit or check is an entry in config/audit_schedule.yaml, dispatched by tools/run_audits.py from the Mini (no new Grok routines); read-only; findings to audits/AUDIT_LOG.tsv; only decisions to #needs-rodney (rules/AUDIT_CADENCE_RULE.md)"),
    ("Texts go through send_text.py", "PERMANENT (COS-290, Dec 4 2026): every text goes through tools/send_text.py; iMessage from the Mini first, the 313 provider number only when that cannot deliver; a text to any real person needs Rodney's explicit approval and --approved-by; credentials only in config/sms_provider.env (chmod 600), never printed; log in state/sms_log.tsv"),
    ("Task Board stays in sync", "PERMANENT (Dec 4 2026): the Board is a view of state/taskboard/cos_tasks.tsv, docs/TASK_INDEX.tsv and state/delegation_log.tsv; write it at create, handoff and complete in the same turn (Sheets API, never delete rows, IDs only from tools/board_id.py); Done needs evidence; tools/taskboard_drift.py logs the drift percent twice daily and on every delegation_log change, two failed runs in a row alert #needs-rodney (rules/TASK_BOARD_SYNC_RULE.md)"),
    ("Needs Rodney gate", "the only asks that go to Rodney; everything else is decided and reported"),
    ("Contact Chief of Staff when necessary", "only for blockers, missing access, decisions, or results CoS asked for; sign in to Grok Bot via Google"),
    ("Ask Rodney, never hedge on intent", "no quiet 'pending' labels; narrowed by the gate above"),
    ("Mandatory pull request format", "5-part PR body, checked by tools/pr_body_check.py"),
    ("Never send an email twice", "check Sent mail before any send"),
    ("Reconnect emails", "fresh email, never inside an old thread"),
    ("Named documents", "check that day's chat drafts before a Drive title match"),
    ("Idle safeguard", "an idle Mini is never acceptable"),
    ("Screen FIFO head must be live", "never rename ticket files; reap a dead head"),
    ("Gemini quota hard rules", "cap 3, staggered, deduped, read the quota first"),
    ("Gemini CLI lane", "standing tool: when to use, how to launch, cap 3, preflight, failover to headless terra"),
    ("System-failure fixes need code and a test", "every system-failure lesson ships a fix plus a test"),
    ("Board headers and PR check polling", "real Board headers; ignore the queued dependabot.yml check; update TASKS.tsv on reroute"),
    ("Platform-wide blockers", "one external blocker (e.g. Vercel 402) gates its generator via a self-clearing flag; one Needs Rodney row"),
    ("Phone or address required on a form", "skip unless Rodney approved sharing it; log as pii-gated, not as no supply; never invent a number"),
    ("Job sourcing remote check", "US remote = ATS workplace field says Remote (Ashby isRemote alone is not); queue-fix tickets apply their tested patch"),
    ("Living docs on every 8:30 PM and 5:00 AM check", "update, read back and link every living doc; tools/docs_freshness.py"),
    ("US federal holidays", "keep working; queue person-to-person contact for the next business day"),
    ("Meeting lead time", "default 2 days out, sometimes 3, never same-day or next-day without a strong reason; skip Thanksgiving, Fri Nov 27, and weekends"),
    ("Calendar invite attendees and read-back", "never create a person-to-person meeting without verified external attendees, sendUpdates=all, and post-create read-back of the live event"),
    ("Collective agent capability", "score each agent, five approaches before BLOCKED, chain agents, retest stale scores monthly"),
    ("Bottleneck and post-mortem log", "before debugging, search state/postmortems.jsonl with tools/postmortem.sh; append or update when you find or resolve a bottleneck"),
    ("Regular Chrome fallback and recovery-loop learning (t1791u, t1795u)", "prefer the agent browser; if it is blocked by auth or passkey on authorized work, fall back to regular Chrome; record every recovery loop success and failure"),
    ("Learned decision rules (t1774u)", "before choosing an agent, escalating, retrying or declaring a blocker run tools/postmortem.sh retrieve --action <route|escalate|retry|blocker> <situation> and use the proven working path; record outcomes with working_path, failed_approach, generalized_rule, scope and exceptions"),
    ("Learning loop, yields, counterparty checks and voice", "read docs/LESSONS_DIGEST.md; fix REPEATs in code; rotate ZERO-yield sources; hold binding terms for Rodney; draft in style/rodney-voice.md"),
    ("Canonical capabilities and agent memory", "docs/CAPABILITIES.md and docs/AGENT_MEMORY.md; update the curated table and run tools/agent_memory_sync.py when a capability or rule changes"),
    ("Autonomous operating loop", "launchd loop allocates capacity by value; it skips prohibited work, never sends; stop with state/operating-loop/OFF; objective progression is disabled by OBJECTIVES_OFF"),
    ("Estimate learning", "check every estimate against actual time and record the reason for any gap"),
]

HEADER = """Before routing any job, read ~/agent-queue/TASK_RULES.md
Generated by ~/agent-queue/tools/gen_agents_md.py from ~/agent-queue/TASK_RULES.md. Do not edit by hand; edit TASK_RULES.md and regenerate.

Sources of truth (full map: ~/agent-queue/docs/SOURCE_MAP.tsv, checked by docs/SOURCES.tsv):
- Rules: TASK_RULES.md. Lessons: docs/LESSONS_DIGEST.md first (status: docs/LESSONS_STATUS.tsv), full text LESSONS.md (search index: docs/LESSONS_INDEX.tsv). Task state: the T-* task folders and dispatch/attempts.tsv (index: docs/TASK_INDEX.tsv).
- Distribution: distribution-log.tsv. Asks for Rodney: needs-rodney.tsv through tools/needs_rodney_guard.py only. Applications: Jobs Sheet plus Gmail receipts. Delegation Log: the Google Doc.
- Google Sheets and Docs are views of these records. Fix the record, then the view. Linear is not used.
- Capabilities and shared agent memory: docs/CAPABILITIES.md (what each agent and tool can do, how to request it, permissions, verification; read it before saying something can't be done or asking how to get it) and docs/AGENT_MEMORY.md (reconciled instructions, knowledge, state), regenerated by tools/agent_memory_sync.py.
- Rodney's profile, decisions and preferences: docs/shared-memory/ (read README.md first, then only the sections relevant to your task; never old chats).

Read these TASK_RULES.md sections before acting (open the file, they are the current text):
"""


def headings(text):
    return [l[3:].strip() for l in text.splitlines() if l.startswith("## ")]


def build(rules_text):
    heads = headings(rules_text)
    lines, missing = [], []
    for prefix, hint in POINTERS:
        found = next((h for h in heads if h.lower().startswith(prefix.lower())), None)
        if not found:
            missing.append(prefix)
            continue
        lines.append(f'- "{prefix}": {hint}.')
    # Sanitized repository fixtures intentionally omit private, account-specific
    # rules. Their generated pointers stay optional, but any newly added pointer
    # remains required so a real rule cannot silently disappear from TASK_RULES.
    optional = {
        "Rodney's email and login identity", "No em dashes in any communication",
        "Pre-meeting protocol", "Physical mail goes through PostGrid",
        "Voice input, side conversations and hit/miss logging",
        "Delegation, handoffs, sign-in routing and options",
        "Free note taker and the unified booking link",
        "Google Drive filing map, formats and privacy", "Scheduling judgment",
        "Agent roster and tool selection", "Onboarding docs stay true automatically",
        "Access control, offboarding and secrets", "Recurring audits live in one schedule",
        "Delegation success and failure log", "PGP keys and encryption",
        "Texts go through send_text.py", "Task Board stays in sync",
    }
    for prefix, hint in POINTERS:
        if prefix in optional and any(h.lower().startswith(prefix.lower()) for h in heads):
            lines.append(f'- "{prefix}": {hint}.')
    missing = [name for name in missing if name not in optional]
    if missing:
        raise SystemExit("gen_agents_md: TASK_RULES.md is missing sections: " + ", ".join(missing))
    out = HEADER + "\n".join(lines) + "\n"
    if re.search("[\u2013\u2014]", out):
        raise SystemExit("gen_agents_md: output contains an em or en dash")
    return out


INSTRUCTION_TARGETS = [
    QUEUE / "CLAUDE.md",
    QUEUE / "GEMINI.md",
    QUEUE / "AGENTS.md",
    HOME / ".claude" / "CLAUDE.md",
]


def write_instruction_files(body: str, primary: Path):
    """Keep Claude, Gemini, and queue AGENTS.md in sync with ~/.codex/AGENTS.md."""
    written = []
    for dest in INSTRUCTION_TARGETS:
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            old = dest.read_text(encoding="utf-8") if dest.exists() else ""
            if old == body:
                continue
            fd, tmp = tempfile.mkstemp(dir=str(dest.parent), prefix=".inst.", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(body)
            os.replace(tmp, dest)
            written.append(str(dest))
        except OSError as e:
            print(f"gen_agents_md: skip {dest}: {e}")
    return written

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rules", default=str(QUEUE / "TASK_RULES.md"))
    ap.add_argument("--out", default=str(HOME / ".codex" / "AGENTS.md"))
    ap.add_argument("--check", action="store_true", help="exit 1 if the file differs from the generated text")
    a = ap.parse_args(argv)
    new = build(Path(a.rules).read_text(encoding="utf-8"))
    out = Path(a.out)
    old = out.read_text(encoding="utf-8") if out.exists() else ""
    if a.check:
        stale = []
        if old != new:
            stale.append(str(out))
        if Path(a.out) == HOME / ".codex" / "AGENTS.md":
            for dest in INSTRUCTION_TARGETS:
                cur = dest.read_text(encoding="utf-8") if dest.exists() else ""
                if cur != new:
                    stale.append(str(dest))
        if stale:
            print("OUT OF DATE: " + ", ".join(stale))
            return 1
        print("up to date")
        return 0
    if old == new:
        extra_written = []
        if Path(a.out) == HOME / ".codex" / "AGENTS.md":
            extra_written = write_instruction_files(new, out)
        print("unchanged" + ("; synced " + ", ".join(extra_written) if extra_written else ""))
        return 0
    arch = QUEUE / "docs" / "archive"
    arch.mkdir(parents=True, exist_ok=True)
    keep = arch / (out.name + ".pre-gen")
    if old and not keep.exists():
        shutil.copy2(out, keep)
    fd, tmp = tempfile.mkstemp(dir=str(out.parent), prefix=".AGENTS.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(new)
    os.replace(tmp, out)
    print(f"wrote {out} ({len(new)} bytes, was {len(old)})")
    if Path(a.out) == HOME / ".codex" / "AGENTS.md":
        extra_written = write_instruction_files(new, out)
        for w in extra_written:
            print(f"wrote {w}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
