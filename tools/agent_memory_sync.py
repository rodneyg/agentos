#!/usr/bin/env python3
from __future__ import annotations
"""Agent memory and capability sync (Rodney t1546u, t1550u, Nov 26 2026).

Extends the existing records; it is not a second memory system. Authoritative records stay where they are
(TASK_RULES.md, LESSONS.md / docs/LESSONS_DIGEST.md, agents/CAPABILITIES.md, needs-rodney.tsv, task folders).
This script:
  1. snapshots execution-relevant instructions and memories from every locally reachable agent source into
     state/agent-memory/<YYYYMMDD-HHMM>/ (scrubbed),
  2. merges and dedupes them into docs/AGENT_MEMORY.md (parts 2 to 4: instructions, knowledge, state),
     keeping the curated blocks (precedence, reconciliation, changelog) intact,
  3. regenerates the AUTO block of docs/CAPABILITIES.md (part 1) from Codex skills, Codex config server names,
     and Grok Bot teammate profiles, keeping the curated table intact,
  4. commits copies to a local git repo at state/agent-memory/history (local only, no remote).

Grok Bot teammates (and Chief of Staff's own memory) are only reachable from Grok Bot, so Chief of Staff writes
their extracts to state/agent-memory/inputs/; this script re-reads the newest copy and reports its age.
Instinct, Dots and Muse keep their memory in their own services; this script never messages any agent.

Scrubs keys, tokens, passwords, card numbers, DOB, street addresses, emails and non-agent phone numbers.
Usage: agent_memory_sync.py [--check] [--dry-run]
"""
import argparse, datetime as dt, hashlib, json, os, re, subprocess, sys, tempfile
from pathlib import Path

HOME = Path.home()
Q = Path(os.environ.get("AQ_ROOT", HOME / "agent-queue"))
ROOT = Q / "state" / "agent-memory"
INPUTS = ROOT / "inputs"
HIST = ROOT / "history"
CAP = Q / "docs" / "CAPABILITIES.md"
MEM = Q / "docs" / "AGENT_MEMORY.md"
CODEX = HOME / ".codex"
AGENT_PHONES = set(p.strip() for p in os.environ.get("AGENT_MEMORY_ALLOWED_PHONES", "").split(",") if p.strip())  # agent numbers, from env only
CATS = ["rules", "approvals", "exclusions", "tools", "lessons", "state"]
CAT_TITLES = {"rules": "Operating rules", "approvals": "Approvals and permissions", "exclusions": "Exclusions and disclosure limits",
              "tools": "Tools and access", "lessons": "Lessons and proven solutions", "state": "Agent-reported state"}

# ---------------------------------------------------------------- scrubbing
SECRET_RES = [
    (re.compile(r"\bsk-(?:proj-|live_|test_)?[A-Za-z0-9_-]{16,}"), "[key]"),
    (re.compile(r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{10,}"), "[key]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"), "[token]"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), "[token]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[key]"),
    (re.compile(r"\blin_(?:api|oauth)_[A-Za-z0-9]{20,}"), "[token]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), "[key]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}"), "[token]"),
    (re.compile(r"https://hooks\.slack\.com/\S+"), "[webhook]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}"), "Bearer [token]"),
    (re.compile(r"(?i)\b(password|passwd|passcode|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret)(\s*[:=]\s*)(\"[^\"]+\"|'[^']+'|\S+)"), r"\1\2[redacted]"),
    (re.compile(r"(?i)\b(dob|date of birth|birth ?date|born on)\b[^\n]{0,20}?\d{1,4}[/.-]\d{1,2}[/.-]\d{2,4}"), "[dob]"),
    (re.compile(r"\b\d{1,6}\s+(?:[NSEW]\.?\s+)?(?:[A-Z][a-z]+\s+){1,3}(?:St|Street|Ave|Avenue|Rd|Road|Ln|Lane|Dr|Drive|Blvd|Boulevard|Ct|Court|Way|Pl|Place|Ter|Terrace|Pkwy|Parkway|Cir|Circle|Hwy)\b\.?(?:,?\s*(?:Apt|Unit|Suite|#)\s*\w+)?"), "[address]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[email]"),
]
PHONE_RE = re.compile(r"(?<![\w-])(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?!\w)|(?<![\w-])\+1\d{10}(?!\d)")
CARD_RE = re.compile(r"(?<![\w-])(?:\d[ -]?){12,18}\d(?![\w-])")


def luhn(digits):
    s, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        s += d
        alt = not alt
    return s % 10 == 0


def scrub(text, stats=None):
    stats = stats if stats is not None else {}
    for rx, rep in SECRET_RES:
        text, n = rx.subn(rep, text)
        if n:
            stats[rep] = stats.get(rep, 0) + n

    def card(m):
        d = re.sub(r"\D", "", m.group(0))
        if re.search(r"20\d\d-\d\d-\d\d", m.group(0)):
            return m.group(0)
        if 13 <= len(d) <= 19 and luhn(d) and (" " in m.group(0) or "-" in m.group(0) or len(d) in (15, 16)):
            stats["[card]"] = stats.get("[card]", 0) + 1
            return "[card]"
        return m.group(0)
    text = CARD_RE.sub(card, text)

    def phone(m):
        d = re.sub(r"\D", "", m.group(0))
        d = d if len(d) == 11 else "1" + d
        if d in AGENT_PHONES:
            return m.group(0)
        stats["[phone]"] = stats.get("[phone]", 0) + 1
        return "[phone]"
    return PHONE_RE.sub(phone, text)


def leaks(text):
    """Residual secret check used by --check and after every write."""
    found = []
    for rx, rep in SECRET_RES:
        if rep in ("[address]",):
            continue
        for m in rx.finditer(text):
            if "[redacted]" in m.group(0) or m.group(0).endswith("[token]"):
                continue
            found.append(rep)
    for m in PHONE_RE.finditer(text):
        d = re.sub(r"\D", "", m.group(0)); d = d if len(d) == 11 else "1" + d
        if d not in AGENT_PHONES:
            found.append("[phone]")
    return found

# ---------------------------------------------------------------- helpers
def now_et():
    return dt.datetime.now().astimezone()


def read(p, limit=None):
    try:
        t = Path(p).read_text(encoding="utf-8", errors="replace")
        return t[:limit] if limit else t
    except OSError:
        return None


def atomic_write(p, text):
    p = Path(p); p.parent.mkdir(parents=True, exist_ok=True)
    text = re.sub("[\u2013\u2014]", "-", text)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".ams.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o644 if p.parent.name in ("docs", "canonical") else 0o600)
    os.replace(tmp, p)


def block(text, kind, name):
    m = re.search(rf"<!-- {kind}:{name} START -->\n(.*?)<!-- {kind}:{name} END -->", text or "", re.S)
    return m.group(1) if m else None


def norm(s):
    s = re.sub(r"[^a-z0-9 ]+", " ", s.lower())
    return set(w for w in s.split() if len(w) > 2)


def similar(a, b):
    A, B = norm(a), norm(b)
    if not (A and B):
        return False
    return len(A & B) / len(A | B) >= 0.72 or (min(len(A), len(B)) >= 8 and len(A & B) / min(len(A), len(B)) >= 0.6)

# ---------------------------------------------------------------- collectors
def collect(snap, stats):
    src = {}   # name -> (text, item_count, note)
    items = []  # dicts: cat, date, prov, text, agent

    def put(name, text, count, note=""):
        t = scrub(text, stats)
        atomic_write(snap / "sources" / name, t)
        src[name] = {"items": count, "bytes": len(t.encode()), "note": note,
                     "sha256": hashlib.sha256(t.encode()).hexdigest()[:16]}

    # Codex: generated AGENTS.md pointers
    a = read(CODEX / "AGENTS.md") or ""
    put("codex-AGENTS.md", a, len(re.findall(r"^- \"", a, re.M)), "generated by tools/gen_agents_md.py")

    # Codex skills
    skills = []
    for sk in sorted((CODEX / "skills").glob("*/SKILL.md")):
        t = read(sk, 20000) or ""
        name = re.search(r"^name:\s*(.+)$", t, re.M); desc = re.search(r"^description:\s*(.+)$", t, re.M)
        skills.append((name.group(1).strip() if name else sk.parent.name, desc.group(1).strip() if desc else "", str(sk).replace(str(HOME), "~")))
        put(f"codex-skill-{sk.parent.name}.md", t, 1)
        items.append({"cat": "tools", "date": dt.date.fromtimestamp(sk.stat().st_mtime).isoformat(), "agent": "Codex",
                      "prov": f"Codex skill {str(sk).replace(str(HOME), '~')}", "text": f"Codex skill `{skills[-1][0]}`: {skills[-1][1]}"})

    # Codex config: model and server names only, never values or env
    cfg = read(CODEX / "config.toml") or ""
    model = re.search(r'^model\s*=\s*"([^"]+)"', cfg, re.M); eff = re.search(r'^model_reasoning_effort\s*=\s*"([^"]+)"', cfg, re.M)
    servers = sorted(set(re.findall(r"^\[mcp_servers\.([A-Za-z0-9_-]+)\]", cfg, re.M)))
    plugins = sorted(set(re.findall(r'^\[plugins\."([^"@]+)@', cfg, re.M)))
    cfgsum = (f"# Codex config summary (names only, no values)\nmodel: {model.group(1) if model else '?'}\n"
              f"reasoning_effort: {eff.group(1) if eff else '?'}\nmcp_servers: {', '.join(servers)}\nplugins: {', '.join(plugins)}\n")
    put("codex-config-summary.md", cfgsum, len(servers) + len(plugins))

    # Queue rules index (TASK_RULES.md is authoritative; index only, no copy)
    tr = read(Q / "TASK_RULES.md") or ""
    rows = ["line\theading\tprovenance"]
    heads = []
    for i, l in enumerate(tr.splitlines(), 1):
        if l.startswith("## "):
            h = l[3:].strip(); pm = re.search(r"\(([^)]*20\d\d[^)]*)\)", h)
            heads.append((i, h, pm.group(1) if pm else ""))
            rows.append(f"{i}\t{h}\t{pm.group(1) if pm else ''}")
    put("task-rules-index.tsv", "\n".join(rows) + "\n", len(heads), "index of TASK_RULES.md headings")

    # Lessons digest and status
    ld = read(Q / "docs" / "LESSONS_DIGEST.md") or ""
    put("lessons-digest.md", ld, len(re.findall(r"^\s*[-*] ", ld, re.M)))
    ls = read(Q / "docs" / "LESSONS_STATUS.tsv") or ""
    status_counts = {}
    for l in ls.splitlines()[1:]:
        f = l.split("\t")
        if len(f) > 3:
            status_counts[f[3]] = status_counts.get(f[3], 0) + 1
    lessons_rows = [l.split("\t") for l in ls.splitlines()[1:] if l.count("\t") > 7]
    for f in lessons_rows:
        if f[3] == "proven":
            items.append({"cat": "lessons", "date": f[1][:10], "agent": "Mini queue", "prov": f"LESSONS_STATUS {f[0]}",
                          "text": re.sub(r"^\S+ \S+ ET \| ", "", f[2]) + (f" (fix: {f[5]}; test: {f[6]})" if f[5] else "")})
    put("lessons-status-summary.json", json.dumps(status_counts, indent=1), sum(status_counts.values()))

    # Execution scores (first columns only; full map in agents/CAPABILITIES.md)
    ct = read(Q / "CAPABILITIES.tsv") or ""
    sc = ["\t".join(l.split("\t")[:5]) for l in ct.splitlines()]
    put("capability-scores.tsv", "\n".join(sc) + "\n", max(len(sc) - 1, 0), "from CAPABILITIES.tsv")

    # Instinct / Dots routing doc on the Mini
    hr = read(Q / "handoffs" / "README.md") or ""
    put("instinct-dots-handoffs-README.md", hr, len(re.findall(r"^\S", hr, re.M)), "Mini-side routing notes for Instinct and Dots")

    # State: open asks for Rodney (task, agent, status only; no question text)
    nr = read(Q / "needs-rodney.tsv") or ""
    open_rows = []
    for l in nr.splitlines()[1:]:
        f = l.split("\t")
        if len(f) >= 6 and not re.match(r"(?i)(resolved|done|closed|cancel|superseded|answered|withdrawn)", f[5].strip()):
            open_rows.append((f[0], f[1], f[2], f[5][:60]))
    put("state-needs-rodney-open.tsv", "asked_at\ttask\tagent\tstatus\n" + "\n".join("\t".join(r) for r in open_rows) + "\n", len(open_rows))

    # Grok Bot teammates and Chief of Staff (extracts written by CoS)
    gb = sorted(INPUTS.glob("grokbot-*.md"))
    for p in gb:
        t = read(p) or ""
        agent = (re.match(r"# ([^(]+)\(", t) or re.match(r"# (\S+)", t))
        agent = agent.group(1).strip() if agent else p.stem
        n = 0
        for l in t.splitlines():
            m = re.match(r"- (\w+) \| ([0-9-]+) \| ([^|]+) \| (.+)$", l)
            if m and m.group(1) in CATS:
                items.append({"cat": m.group(1), "date": m.group(2), "prov": f"{agent}: {m.group(3).strip()}", "text": m.group(4).strip(), "agent": agent})
                n += 1
        age_h = (dt.datetime.now().timestamp() - p.stat().st_mtime) / 3600
        put(p.name, t, n, f"extract age {age_h:.1f} h")
    bp = read(INPUTS / "box-profiles.tsv")
    if bp:
        put("box-profiles.tsv", bp, len(bp.splitlines()) - 1, "Grok Bot teammate profiles from the box")

    unreach = (
        "# Not reachable by this sync\n"
        "- Instinct: memory lives in its own service; reachable only by iMessage, which this sync never uses. Mini-side notes: handoffs/README.md.\n"
        "- Dots (ChatGPT): memory lives in ChatGPT; reachable only by iMessage or the ChatGPT app. Mini-side notes: handoffs/README.md.\n"
        "- Muse: the Mini has only ~/Library/Application Support/Muse/ChromeBridge (no instruction or memory files).\n"
        "- Grok Bot teammates and Chief of Staff: transcripts and memory are readable only from Grok Bot; refreshed by Chief of Staff into state/agent-memory/inputs/.\n"
        "- Codex memories database (~/.codex/memories_1.sqlite) and session history: private working memory, not synced.\n")
    put("unreachable.md", unreach, 5)
    return src, items, heads, skills, servers, plugins, status_counts, open_rows

# ---------------------------------------------------------------- reconcile
def reconcile(items, supersede):
    """Dedupe near-identical items (newest wins, provenance merged) and drop superseded ones."""
    kept, dropped, merged = [], [], 0
    for it in sorted(items, key=lambda x: x["date"], reverse=True):
        hit = next((s for s in supersede if s[0].lower() in it["text"].lower() and it["date"] < s[1]), None)
        if hit:
            dropped.append((it, hit[2])); continue
        dup = next((k for k in kept if k["cat"] == it["cat"] and similar(k["text"], it["text"])), None)
        if dup:
            if it["prov"] not in dup["also"]:
                dup["also"].append(f"{it['prov']} ({it['date']})")
            merged += 1; continue
        it = dict(it, also=[]); kept.append(it)
    return kept, dropped, merged


def parse_supersede(curated):
    out = []
    for l in (curated or "").splitlines():
        m = re.match(r"- supersede \| (.+?) \| before (\d{4}-\d\d-\d\d) \| (.+)$", l.strip())
        if m:
            out.append((m.group(1).strip(), m.group(2), m.group(3).strip()))
    return out

# ---------------------------------------------------------------- render
DEFAULT_PRECEDENCE = """Precedence when sources disagree (newest explicit Rodney instruction wins):
1. Rodney's own words, newest first (chat t-ids, voice notes). Agent assumptions never beat them.
2. `TASK_RULES.md` (the authoritative rules file; `~/.codex/AGENTS.md` and the queue `AGENTS.md` are generated pointers into it).
3. This file's merged items, then each agent's own working memory.
A rule change goes into `TASK_RULES.md` (rules) or `docs/CAPABILITIES.md` (capabilities) first; this file picks it up on the next sync.
Cross-agent access to private data (messages, accounts, exports) keeps the scope of Rodney's original request: the requesting agent gets only what that request needs.
"""

DEFAULT_RECONCILE = """Reconciliation decisions (curated). A line `- supersede | <text fragment> | before YYYY-MM-DD | <reason>` drops any merged item containing the fragment that is dated before that day, on every sync.
- supersede | never change the resume | before 2026-11-19 | Rodney Nov 19 5:19 PM: tailor the resume to each posting.
- supersede | nothing goes outward without | before 2026-11-21 | Standing outreach permission (Nov 21) and public-post rule (Nov 26): public posts within community rules need no per-post OK; DMs and emails to specific people stay drafts.
- supersede | gpt-6.2-sol | before 2026-11-26 | Rodney t1446u: Codex default is gpt-6-luna at low effort; sol is remapped to luna.
- resolved: Linear. Older memory (Nov 12-16) files untracked blockers as Linear issues; Rodney Nov 20 9:17 PM: queue records and the Delegation Log do not use Linear. Linear MCP and connectors stay as tools when a task names a Linear issue.
- resolved: Blockers. Nov 15 "message Instinct before asking Rodney" plus Nov 20 Needs Rodney gate plus Nov 24 "contact Chief of Staff only when necessary" form one order: try other agents and signed-in routes, then CoS, then the gate.
- resolved: Email timing. t1428u-t1432u (6:00 to 7:30 AM window, off the quarter hour) and t1531u (next business day) combine: next business day, random-looking minute in that window; blackout until 6:00 AM ET Mon Nov 30.
- resolved: Never defer vs holiday holds. Explicit holds Rodney set win (memory note Nov 26).
- resolved: Rules duplicated in Chief of Staff memory and TASK_RULES.md stay authoritative in TASK_RULES.md; this file indexes them.
"""


def render_memory(kept, dropped, merged, heads, status_counts, open_rows, src, old, stamp, snapdir):
    prec = block(old, "CURATED", "precedence") or DEFAULT_PRECEDENCE
    reco = block(old, "CURATED", "reconcile") or DEFAULT_RECONCILE
    log = block(old, "CURATED", "changelog") or ""
    by = {c: [k for k in kept if k["cat"] == c] for c in CATS}
    L = [f"# Agent memory (canonical, parts 2 to 4)\n",
         f"Generated {stamp} by `tools/agent_memory_sync.py` from snapshot `state/agent-memory/{snapdir}/`. "
         "Part 1 (capabilities) is `docs/CAPABILITIES.md`. Do not edit outside the CURATED blocks; fix the source record and re-run the sync.\n",
         "Sources merged: Codex (`~/.codex/AGENTS.md`, skills, config names), Mini queue (`TASK_RULES.md` index, `docs/LESSONS_DIGEST.md`, "
         "`docs/LESSONS_STATUS.tsv`, `needs-rodney.tsv`, `handoffs/README.md`), Chief of Staff and Grok Bot teammate extracts "
         "(`state/agent-memory/inputs/`). Unreachable sources are listed at the end.\n",
         "## Precedence\n", "<!-- CURATED:precedence START -->\n" + prec + "<!-- CURATED:precedence END -->\n",
         "## Reconciliation\n", "<!-- CURATED:reconcile START -->\n" + reco + "<!-- CURATED:reconcile END -->\n",
         f"This run: {len(kept)} items kept, {merged} duplicates merged, {len(dropped)} superseded.\n"]
    if dropped:
        L.append("Superseded this run:\n" + "\n".join(f"- {d[0]['text'][:140]} ({d[0]['prov']}, {d[0]['date']}): {d[1]}" for d in dropped) + "\n")

    def section(c):
        out = [f"### {CAT_TITLES[c]} ({len(by[c])})\n"]
        for k in sorted(by[c], key=lambda x: x["date"], reverse=True):
            also = f" Also: {'; '.join(k['also'])}." if k["also"] else ""
            out.append(f"- {k['text']} [{k['date']}; {k['prov']}]{also}")
        return "\n".join(out) + "\n"
    L.append("## 2. Instructions\n")
    L.append(f"Authoritative rules are the {len(heads)} sections of `TASK_RULES.md` (read them there; titles and dates below are an index, not copies):\n")
    L.append("\n".join(f"- L{i}: {h}" for i, h, _ in heads) + "\n")
    for c in ("rules", "approvals", "exclusions"):
        L.append(section(c))
    L.append("## 3. Knowledge\n")
    L.append(f"Full lessons: `docs/LESSONS_DIGEST.md` first, then `LESSONS.md`. Lesson status counts: {json.dumps(status_counts)}. "
             "Post-mortems: `state/postmortems.jsonl` via `tools/postmortem.sh`. Execution scores: `agents/CAPABILITIES.md`.\n")
    for c in ("tools", "lessons"):
        L.append(section(c))
    L.append("## 4. State\n")
    L.append(f"Open asks for Rodney in `needs-rodney.tsv` (through `tools/needs_rodney_guard.py` only): {len(open_rows)}. "
             "Task state: T-* folders and `dispatch/attempts.tsv`. Goals and obligations: `TASK_RULES.md` \"Operating charter\" and the Agent Task Board.\n")
    if open_rows:
        seen = {}
        for r in open_rows:
            seen.setdefault((r[1], r[2]), [r[0], 0]); seen[(r[1], r[2])][0] = r[0]; seen[(r[1], r[2])][1] += 1
        newest = sorted(seen.items(), key=lambda kv: kv[1][0])[-10:]
        L.append(f"Distinct tasks with open asks: {len(seen)}. Newest (task, agent, open rows):\n" +
                 "\n".join(f"- {v[0]}: {k[0]} ({k[1]}), {v[1]} open" for k, v in newest) + "\n")
    L.append(section("state"))
    L.append("## Agent-specific working memory (kept with each agent, not merged)\n")
    L.append("- Codex: `~/.codex/memories_1.sqlite`, sessions (private, not synced).\n- Each Grok Bot teammate: its own memory and transcript; only execution rules are extracted.\n"
             "- Instinct, Dots, Muse: their own services. Mini notes in `handoffs/README.md`.\n")
    L.append("## Snapshot sources\n| source | items | note |\n|---|---|---|\n" + "\n".join(f"| {k} | {v['items']} | {v['note']} |" for k, v in sorted(src.items())) + "\n")
    L.append("## Changelog\n<!-- CURATED:changelog START -->\n" + log + "<!-- CURATED:changelog END -->\n")
    return "\n".join(L)


def render_cap_auto(skills, servers, plugins, profiles, stamp):
    L = [f"Auto-generated {stamp} by `tools/agent_memory_sync.py`.\n", "### Codex skills on the Mini (`~/.codex/skills`)\n",
         "| skill | when to use | path |\n|---|---|---|"]
    L += [f"| {n} | {d} | `{p}` |" for n, d, p in skills]
    L.append(f"\n### Codex tool servers and plugins (names only)\nMCP servers: {', '.join(servers) or 'none'}. Plugins: {', '.join(plugins) or 'none'}.\n")
    if profiles:
        L.append("### Grok Bot teammates (box profiles)\n| agent | role (first line) |\n|---|---|")
        for l in profiles.splitlines()[1:]:
            f = l.split("\t")
            if len(f) >= 4:
                L.append(f"| {f[1]} | {f[3][:160].strip()} |")
    L.append("\nExecution scores per agent and skill: `agents/CAPABILITIES.md` (generated by `tools/refresh_capabilities.py`).\n")
    return "\n".join(L) + "\n"

# ---------------------------------------------------------------- git history
def git(*args):
    return subprocess.run(["git", "-C", str(HIST), *args], capture_output=True, text=True)


def commit_history(snapdir, summary):
    HIST.mkdir(parents=True, exist_ok=True)
    if not (HIST / ".git").exists():
        git("init", "-q")
    for p in (CAP, MEM):
        atomic_write(HIST / "canonical" / p.name, p.read_text(encoding="utf-8"))
    git("add", "-A")
    r = git("-c", "user.name=agent-memory-sync", "-c", "user.email=agent-memory-sync@localhost", "commit", "-q", "-m", f"sync {snapdir}: {summary}")
    return "committed" if r.returncode == 0 else "no changes"

# ---------------------------------------------------------------- main

def sync_from_source(root: Path | None = None) -> int:
    """CI and repo path: regenerate docs/AGENT_MEMORY.md and AGENTS.md from curated sources."""
    root = Path(root or Path(__file__).resolve().parents[1])
    source = root / "docs/AGENT_MEMORY_SOURCE.md"
    target = root / "docs/AGENT_MEMORY.md"
    text = source.read_text(encoding="utf-8").strip()
    if not text.startswith("# Curated agent memory"):
        raise SystemExit("agent_memory_sync: missing curated memory heading")
    target.write_text(
        "<!-- Generated by tools/agent_memory_sync.py from AGENT_MEMORY_SOURCE.md. -->\n\n"
        + text + "\n",
        encoding="utf-8",
    )
    subprocess.run(
        [sys.executable, str(root / "tools/gen_agents_md.py"), "--rules", str(root / "TASK_RULES.md"), "--out", str(root / "AGENTS.md")],
        check=True,
    )
    print("updated docs/AGENT_MEMORY.md and AGENTS.md")
    return 0


def should_sync_from_source(args) -> bool:
    """Prefer the curated SOURCE.md path in a repo checkout or in CI.

    The live Mini snapshot path is used when this script lives in a non-git
    queue tree, or when --live is passed. Never the other way around: a
    checkout of agent-os must not write live snapshot files just because
    ~/agent-queue exists on the same machine.
    """
    if getattr(args, "from_source", False):
        return True
    if getattr(args, "live", False):
        return False
    root = Path(__file__).resolve().parents[1]
    source = root / "docs/AGENT_MEMORY_SOURCE.md"
    if os.environ.get("AQ_TEST_OFFLINE") == "1":
        return source.is_file()
    if (root / ".git").exists() and source.is_file():
        return True
    cap = Path(os.environ.get("AQ_ROOT", Path.home() / "agent-queue")) / "docs" / "CAPABILITIES.md"
    text = cap.read_text(encoding="utf-8") if cap.is_file() else ""
    if "<!-- CURATED:capabilities START -->" not in text:
        return source.is_file()
    return False


def check():
    bad = []
    for p in (CAP, MEM):
        t = read(p)
        if not t:
            bad.append(f"missing {p}"); continue
        lk = leaks(t)
        if lk:
            bad.append(f"{p.name}: possible secrets {sorted(set(lk))}")
        if re.search("[\u2013\u2014]", t):
            bad.append(f"{p.name}: em or en dash")
    snaps = sorted(d for d in ROOT.glob("2*") if d.is_dir())
    if not snaps:
        bad.append("no snapshot")
    else:
        for f in (snaps[-1] / "sources").glob("*"):
            lk = leaks(f.read_text(encoding="utf-8", errors="replace"))
            if lk:
                bad.append(f"{snaps[-1].name}/{f.name}: possible secrets {sorted(set(lk))}")
    print("CHECK FAIL\n" + "\n".join(bad) if bad else f"CHECK OK ({snaps[-1].name})")
    return 1 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true"); ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--from-source", action="store_true", help="Regenerate docs from AGENT_MEMORY_SOURCE.md (CI / repo checkout)")
    ap.add_argument("--live", action="store_true", help="Run the Mini snapshot/reconcile path even from a git checkout")
    a = ap.parse_args(argv)
    if a.check:
        return check()
    if should_sync_from_source(a):
        return sync_from_source()
    os.nice(10)
    t = now_et(); stamp = t.strftime("%Y-%m-%d %H:%M ET"); snapdir = t.strftime("%Y%m%d-%H%M")
    snap = ROOT / snapdir
    stats = {}
    src, items, heads, skills, servers, plugins, status_counts, open_rows = collect(snap, stats)
    old_mem = read(MEM) or ""
    kept, dropped, merged = reconcile(items, parse_supersede(block(old_mem, "CURATED", "reconcile") or DEFAULT_RECONCILE))
    prev_n = re.search(r"This run: (\d+) items kept", old_mem)
    summary = (f"{len(kept)} items kept (was {prev_n.group(1) if prev_n else 'none'}), {merged} merged, {len(dropped)} superseded, "
               f"scrubbed {sum(stats.values())} ({', '.join(f'{k} {v}' for k, v in sorted(stats.items())) or 'none'})")
    # changelog line appended to the curated block
    log = block(old_mem, "CURATED", "changelog") or ""
    log += f"- {stamp}: sync {snapdir}: {summary}.\n"
    old_mem = re.sub(r"<!-- CURATED:changelog START -->\n.*?<!-- CURATED:changelog END -->",
                     lambda m: "<!-- CURATED:changelog START -->\n" + log + "<!-- CURATED:changelog END -->", old_mem, flags=re.S) if old_mem else \
        "<!-- CURATED:changelog START -->\n" + log + "<!-- CURATED:changelog END -->"
    mem = scrub(render_memory(kept, dropped, merged, heads, status_counts, open_rows, src, old_mem, stamp, snapdir))
    cap_old = read(CAP)
    if not cap_old or block(cap_old, "CURATED", "capabilities") is None:
        print("agent_memory_sync: docs/CAPABILITIES.md missing its CURATED block; not touching it", file=sys.stderr); return 2
    auto = render_cap_auto(skills, servers, plugins, read(INPUTS / "box-profiles.tsv"), stamp)
    cap = re.sub(r"<!-- AUTO:capabilities START -->\n.*?<!-- AUTO:capabilities END -->",
                 lambda m: "<!-- AUTO:capabilities START -->\n" + auto + "<!-- AUTO:capabilities END -->", cap_old, flags=re.S)
    cap = scrub(cap)
    manifest = {"generated": stamp, "snapshot": snapdir, "sources": src, "scrubbed": stats, "kept": len(kept), "merged": merged,
                "superseded": len(dropped), "per_agent": {}}
    for k in kept:
        manifest["per_agent"][k["agent"]] = manifest["per_agent"].get(k["agent"], 0) + 1
    atomic_write(snap / "manifest.json", json.dumps(manifest, indent=1))
    atomic_write(snap / "merged-items.json", json.dumps(kept, indent=1))
    if a.dry_run:
        print(json.dumps(manifest, indent=1)); return 0
    atomic_write(MEM, mem); atomic_write(CAP, cap)
    hist = commit_history(snapdir, summary)
    rc = check()
    print(f"agent_memory_sync: snapshot {snap}; {summary}; history {hist}")
    print("per agent: " + json.dumps(manifest["per_agent"]))
    return rc


if __name__ == "__main__":
    sys.exit(main())
