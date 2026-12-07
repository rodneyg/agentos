#!/usr/bin/env python3
"""COS-168 (Dec 4 2026): keep the onboarding Google Docs true to the live Mac Mini system, automatically.

Each doc is rendered from (a) its narrative source docs/onboarding/<key>.md and (b) a generated
"System facts (auto-updated)" section built from live sources (rules/, TASK_RULES.md, docs/CAPABILITIES.md routes,
tools/, launchd, lanes, roster config, today's facts), plus (c) a dated changelog. A content hash per doc decides
whether anything meaningful changed; only then is the Google Doc rewritten (tools/docs_code_writer.mjs, replace
op with an html flavor so headings and bullets keep their formatting, read-back verified). Doc ids come from
config/onboarding_docs.json and stay stable across Drive moves. Nothing is posted to Slack; changes are logged to
state/onboarding-changes.jsonl and state/onboarding-sync.log. Zero AI. Never reads or prints a secret.

Usage:
  onboarding_sync.py               sync every doc whose content changed (or whose last write failed)
  onboarding_sync.py --check       exit 1 if any doc's synced section is stale (used by test_onboarding_docs.py)
  onboarding_sync.py --dry-run     render and report, write nothing
  onboarding_sync.py --no-write    update local renders and changelog only (no Google write)
  onboarding_sync.py --force       rewrite even if unchanged;  --docs a,b  limit to keys;  --status  show state
Trigger: launchd com.exampleowner.agentqueue.onboarding-sync (WatchPaths on rules/, docs/onboarding/, config and
CAPABILITIES.md, plus hourly). Rule: rules/ONBOARDING_DOCS_RULE.md.
"""
import argparse, datetime as dt, fcntl, hashlib, html, json, os, plistlib, re, subprocess, sys
from pathlib import Path
from zoneinfo import ZoneInfo

Q = Path(os.environ.get("AQ_ROOT", Path.home() / "agent-queue"))
HOME = Path.home()
ET = ZoneInfo("America/Detroit")
STATE_F = Q / "state" / "onboarding-sync.json"
LOG_F = Q / "state" / "onboarding-sync.log"
CHANGES_F = Q / "state" / "onboarding-changes.jsonl"
RENDER_D = Q / "state" / "onboarding-render"
LOCK_F = Q / "state" / "onboarding-sync.lock"
WRITER = Q / "tools" / "docs_code_writer.mjs"
FACTS_TITLE = "System facts (auto-updated)"
CAT_TITLES = {
    "today": "Today's facts", "roster_names": "Team at a glance", "roster": "Roster: teammate bots and workers",
    "tools_installed": "What is installed on the Mac Mini", "rules": "Rules in force", "routes": "Routes (who handles what)",
    "drive": "Drive layout and filing", "access": "Access roles and register", "audit": "Audit cadence",
    "lanes": "Queue lanes, loop and switches", "tools": "Key tools", "services": "Scheduled services (launchd)",
}


def now_et():
    return dt.datetime.now(ET)


def read(p, default=""):
    try:
        return Path(p).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return default


def jload(p, default=None):
    try:
        return json.loads(read(p))
    except ValueError:
        return default


def title_of(md_text):
    for line in md_text.splitlines():
        m = re.match(r"#{1,2}\s+(.*)", line)
        if m:
            return re.sub(r"\s*\(.*$", "", m.group(1)).strip()[:90]
    return ""


def headings_of(md_text, limit=14):
    out = []
    for line in md_text.splitlines():
        if line.startswith("## "):
            out.append(re.sub(r"\s*\(.*$", "", line[3:]).strip()[:80])
    return out[:limit]


def live_rule_files(q=Q):
    return sorted(p for p in (q / "rules").glob("*.md") if ".bak" not in p.name)


# ---------------------------------------------------------------- facts
def f_today(q):
    out = []
    nt = read(q / "rules" / "NOTETAKER_AND_BOOKING_RULE.md")
    m = re.search(r"https://calendly\.com/[A-Za-z0-9_./-]+", nt)
    out.append("Booking link (one link for everyone): " + (m.group(0).rstrip(".,") if m else "UNVERIFIED (rule file missing)"))
    cfg = jload(q / "config" / "onboarding_facts.json", {}) or {}
    out.append("Work address (business and return address): " + cfg.get("work_address", "not set"))
    pg_rule = (q / "rules" / "PHYSICAL_MAIL_RULE.md").is_file() and (q / "tools" / "send_letter").is_file()
    live = (q / "state" / "postgrid-live-ready.json").is_file()
    sender = (q / "config" / "postgrid-sender.json").is_file()
    out.append("Physical mail: PostGrid via tools/send_letter; mode " + ("live-ready" if live else "test only (no card on file yet)") +
               "; return address configured: " + ("yes" if sender else "no") + ("" if pg_rule else "; WARNING rule or tool missing"))
    tr = read(q / "TASK_RULES.md")
    hold = "MEETING_SCREEN_HOLD" in tr and (q / "tools" / "meeting_status.sh").is_file()
    out.append("Meeting pause: " + ("a video meeting writes MEETING_SCREEN_HOLD (check tools/meeting_status.sh); phone-only calls never pause the Mini" if hold else "UNVERIFIED"))
    out.append("Time zone for schedules: America/Detroit")
    return out


def f_roster_names(q):
    cfg = jload(q / "config" / "onboarding_facts.json", {}) or {}
    t = [x[0] for x in cfg.get("teammates", [])]
    w = [x[0] for x in cfg.get("workers", [])]
    return [f"Teammate bots ({len(t)}): " + ", ".join(t), f"Workers and tools ({len(w)}): " + ", ".join(w)]


def f_roster(q):
    cfg = jload(q / "config" / "onboarding_facts.json", {}) or {}
    out = [f"{n}: {d}" for n, d in cfg.get("teammates", [])]
    out += [f"{w[0]}: {w[2]}" for w in cfg.get("workers", [])]
    return out


def _claude_code():
    for cand in (HOME / ".local" / "bin" / "claude", Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude")):
        if cand.exists():
            ver = ""
            try:
                r = subprocess.run([str(cand), "--version"], capture_output=True, text=True, timeout=15, env={**os.environ, "PATH": f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/bin:/bin"})
                m = re.search(r"(\d+)\.(\d+)", r.stdout)
                ver = f"{m.group(1)}.{m.group(2)}.x" if m else "version unreadable"
            except (OSError, subprocess.SubprocessError):
                ver = "version unreadable"
            return str(cand).replace(str(HOME), "~"), ver
    return None, ""


def f_tools_installed(q):
    out = []
    p, ver = _claude_code()
    lane = (q / "claude.sh").is_file()
    out.append("Claude Code CLI: " + (f"installed at {p} ({ver}); run headless with ~/agent-queue/claude.sh <task-dir> (LANE=claude); never run interactive claude or claude auth login from a wrapper" if p else "NOT installed") + ("" if lane or not p else "; claude.sh missing"))
    app = Path("/Applications/Claude.app")
    if app.exists():
        v = ""
        try:
            v = plistlib.loads((app / "Contents" / "Info.plist").read_bytes()).get("CFBundleShortVersionString", "")
        except (OSError, ValueError):
            pass
        v = ".".join(v.split(".")[:2]) + ".x" if v else "version unreadable"
        out.append(f"Claude desktop app: installed at /Applications/Claude.app ({v}); GUI only, open it through a screen-lane ticket (open -a Claude); not for headless work")
    else:
        out.append("Claude desktop app: NOT installed")
    for name, path in (("Codex CLI", None), ("Gemini CLI (agy)", q / "gemini.sh"), ("ChatGPT desktop app", Path("/Applications/ChatGPT.app")), ("Muse", None)):
        if path is not None:
            out.append(f"{name}: " + ("present" if path.exists() else "not found"))
    return out


def f_rules(q):
    out = []
    files = live_rule_files(q)
    out.append(f"Rule files in ~/agent-queue/rules ({len(files)}):")
    for p in files:
        out.append(f"{p.name}: {title_of(read(p))}")
    heads = [l[3:].strip() for l in read(q / "TASK_RULES.md").splitlines() if l.startswith("## ")]
    mand = [re.sub(r"\s*\(.*$", "", h)[:80] for h in heads if re.search(r"permanent|mandatory", h, re.I)]
    out.append(f"TASK_RULES.md has {len(heads)} sections; permanent or mandatory sections ({len(mand)}):")
    out += mand
    return out


def f_routes(q):
    sys.path.insert(0, str(q / "tools"))
    out = []
    try:
        import importlib
        os.environ.setdefault("AQ_ROOT", str(q))
        cr = importlib.import_module("capability_routes")
        rs = cr.routes(q / "docs" / "CAPABILITIES.md")
        out.append(f"Capability routes ({len(rs)}) reject asks to Rodney for work an agent owns:")
        out += [f"{r['agent']}: {r['how'][:150]}" for r in rs]
    except Exception as e:  # noqa: BLE001
        out.append("routes unreadable: " + str(e)[:80])
    t = read(q / "docs" / "CAPABILITIES.md")
    m = re.search(r"<!-- CURATED:capabilities START -->\n(.*?)<!-- CURATED:capabilities END -->", t, re.S)
    caps = []
    for line in (m.group(1) if m else "").splitlines():
        if line.startswith("|") and not line.startswith("|---") and not line.startswith("| Capability"):
            caps.append(line.split("|")[1].strip()[:80])
    out.append(f"Capabilities registry ({len(caps)} rows) in docs/CAPABILITIES.md:")
    out += caps
    return out


def f_drive(q):
    cfg = jload(q / "config" / "onboarding_facts.json", {}) or {}
    reg = jload(q / "config" / "onboarding_docs.json", {}) or {}
    out = [f"Drive root: Example Business (folder id {reg.get('drive_root_id', '?')})"]
    out.append("Top-level folders: " + "; ".join(cfg.get("drive_tree", [])))
    r = q / "rules" / "DRIVE_FILING_RULE.md"
    if r.is_file():
        out.append("Filing rule: rules/DRIVE_FILING_RULE.md (" + title_of(read(r)) + "). Sections: " + "; ".join(headings_of(read(r))))
    else:
        out.append("Filing rule: rules/DRIVE_FILING_RULE.md is not written yet; this line updates when it lands")
    out.append("Onboarding docs are addressed by document id, which survives folder moves")
    return out


def f_access(q):
    cfg = jload(q / "config" / "onboarding_facts.json", {}) or {}
    out = ["Roles (person-agnostic): " + "; ".join(f"{n}: {d}" for n, d in cfg.get("roles", []))]
    reg = q / "state" / "access_register.csv"
    if reg.is_file():
        import csv
        rows = list(csv.DictReader(read(reg).splitlines()))
        by = {}
        for r in rows:
            by[r.get("role", "?")] = by.get(r.get("role", "?"), 0) + 1
        out.append(f"Access register: {len(rows)} entries (" + ", ".join(f"{k} {v}" for k, v in sorted(by.items())) + ")")
    else:
        out.append("Access register: state/access_register.csv not created yet")
    out.append("Rule: rules/ACCESS_CONTROL_RULE.md " + ("(present)" if (q / "rules" / "ACCESS_CONTROL_RULE.md").is_file() else "(missing)") +
               "; read-only check: tools/offboard_check.py " + ("(present)" if (q / "tools" / "offboard_check.py").is_file() else "(missing)"))
    return out


def f_audit(q):
    r = q / "rules" / "AUDIT_CADENCE_RULE.md"
    if r.is_file():
        t = read(r)
        out = ["Audit cadence rule: rules/AUDIT_CADENCE_RULE.md (" + title_of(t) + ")", "Audit sections: " + "; ".join(headings_of(t))]
    else:
        out = ["Audit cadence rule: rules/AUDIT_CADENCE_RULE.md is not written yet; this section updates when the file lands"]
    out.append("Systems audited: Slack, Google Drive, Notion, GitHub, Zoom, Calendly, DocuSign, Loom, Rippling, Vercel, the Mini bot tools, the Agent OS rules")
    return out


def f_lanes(q):
    src = read(q / "dispatch_pass.py")
    lanes = set()
    for line in src.splitlines():
        if re.match(r"(HEADLESS|CLOUD|SCREEN|BP)_LANES\s*=", line):
            lanes |= {m.lower() for m in re.findall(r'b"([A-Za-z-]+)(?:\\n)?"', line)}
    out = ["Lanes (LANE file in each ready/ task folder): " + (", ".join(sorted(lanes)) if lanes else "unreadable")]
    ival = ""
    try:
        pl = plistlib.loads((HOME / "Library" / "LaunchAgents" / "com.exampleowner.agentqueue.operating-loop.plist").read_bytes())
        ival = f"{int(pl.get('StartInterval', 0)) // 60} minutes"
    except (OSError, ValueError):
        ival = "unknown"
    out.append("Operating loop interval: " + ival)
    cfg = jload(q / "config" / "onboarding_facts.json", {}) or {}
    out.append("Kill switches and pauses: " + "; ".join(cfg.get("kill_switches", [])))
    return out


def f_tools(q):
    cfg = jload(q / "config" / "onboarding_facts.json", {}) or {}
    have, miss = [], []
    for k in cfg.get("key_tools", []):
        (have if (q / "tools" / k).exists() else miss).append(k)
    n = len([p for p in (q / "tools").iterdir() if p.suffix in (".py", ".sh", ".mjs") and ".bak" not in p.name])
    out = [f"Key tools present: {', '.join(have)}"]
    if miss:
        out.append("Key tools missing: " + ", ".join(miss))
    out.append(f"Tool scripts in ~/agent-queue/tools: about {n // 10 * 10}")
    return out


def f_services(q):
    d = HOME / "Library" / "LaunchAgents"
    names = sorted(p.name[len("com.exampleowner.agentqueue."):-len(".plist")] for p in d.glob("com.exampleowner.agentqueue.*.plist"))
    return [f"Active agent-queue services ({len(names)}): " + ", ".join(names)]


FACTS = {"today": f_today, "roster_names": f_roster_names, "roster": f_roster, "tools_installed": f_tools_installed, "rules": f_rules,
         "routes": f_routes, "drive": f_drive, "access": f_access, "audit": f_audit, "lanes": f_lanes, "tools": f_tools, "services": f_services}


def gather(q=Q, cats=None):
    return {c: FACTS[c](q) for c in (cats or FACTS)}


# ---------------------------------------------------------------- render
def parse_blocks(md):
    blocks = []
    for line in md.splitlines():
        if not line.strip():
            continue
        if line.startswith("# "):
            blocks.append(("h1", line[2:].strip()))
        elif line.startswith("## "):
            blocks.append(("h2", line[3:].strip()))
        elif line.startswith("### "):
            blocks.append(("h3", line[4:].strip()))
        elif line.startswith("- "):
            blocks.append(("li", line[2:].strip()))
        else:
            blocks.append(("p", line.strip()))
    return blocks


def facts_blocks(facts, profile, fp, stamp):
    b = [("h2", FACTS_TITLE),
         ("p", f"Generated from live sources on the Mac Mini ({stamp}). Do not edit this section or any text in this document by hand: the sync rewrites the whole document. Fingerprint {fp}.")]
    for c in profile:
        if c in facts:
            b.append(("h3", CAT_TITLES[c]))
            b += [("li", x) for x in facts[c]]
    return b


def to_text(blocks):
    out = []
    for k, t in blocks:
        out.append(("- " + t) if k == "li" else t)
    return "\n".join(out)


def to_html(blocks):
    out, in_ul = [], False
    for k, t in blocks:
        if k != "li" and in_ul:
            out.append("</ul>"); in_ul = False
        e = html.escape(t)
        e = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", e)
        if k == "li":
            if not in_ul:
                out.append("<ul>"); in_ul = True
            out.append(f"<li>{e}</li>")
        else:
            tag = {"h1": "h1", "h2": "h2", "h3": "h3"}.get(k, "p")
            out.append(f"<{tag}>{e}</{tag}>")
    if in_ul:
        out.append("</ul>")
    return "".join(out)


def content_hash(narrative, facts, profile):
    payload = json.dumps({"n": narrative, "f": {c: facts.get(c, []) for c in profile}}, sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def render(doc, facts, state_doc, q=Q):
    narrative = read(q / "docs" / "onboarding" / f"{doc['key']}.md")
    h = content_hash(narrative, facts, doc["profile"])
    stamp = now_et().strftime("%Y-%m-%d %H:%M ET")
    fp = h[:12]
    cl = [("h2", "Changelog")]
    entries = state_doc.get("changelog", [])[-20:]
    cl += [("li", e["text"]) for e in reversed(entries)] or [("li", "No changes recorded yet.")]
    blocks = []
    for k, t in parse_blocks(narrative):
        if t == "{{FACTS}}":
            blocks += facts_blocks(facts, doc["profile"], fp, stamp)
        elif t == "{{CHANGELOG}}":
            blocks += cl
        else:
            blocks.append((k, t))
    return h, blocks


def diff_entry(prev_snap, facts, profile, narrative_changed):
    parts = []
    for c in profile:
        a, b = set(prev_snap.get(c, [])), set(facts.get(c, []))
        add, rem = sorted(b - a), sorted(a - b)
        if add or rem:
            ex = "; ".join(x[:48] for x in (add[:2] or rem[:2]))
            parts.append(f"{CAT_TITLES[c].split(':')[0].lower()} +{len(add)} -{len(rem)} ({ex})")
    if narrative_changed:
        parts.append("narrative text updated")
    return "; ".join(parts) or "content refreshed"


# ---------------------------------------------------------------- state and io
def load_state():
    return jload(STATE_F, {}) or {}


def save_state(st):
    STATE_F.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_F.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, STATE_F)


def log(msg):
    LOG_F.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_F, "a", encoding="utf-8") as f:
        f.write(f"{now_et().strftime('%Y-%m-%d %H:%M:%S ET')} {msg}\n")


def registry(q=Q):
    return jload(q / "config" / "onboarding_docs.json", {}) or {}


def compute(q=Q):
    reg = registry(q)
    facts = gather(q)
    return reg, facts


def stale_docs(q=Q, facts=None, state=None):
    reg = registry(q)
    facts = facts if facts is not None else gather(q)
    state = state if state is not None else load_state()
    out = []
    for d in reg.get("docs", []):
        narrative = read(q / "docs" / "onboarding" / f"{d['key']}.md")
        h = content_hash(narrative, facts, d["profile"])
        s = state.get(d["key"], {})
        if not narrative:
            out.append((d["key"], "narrative source missing"))
        elif s.get("synced_hash") != h:
            out.append((d["key"], "never synced" if not s.get("synced_hash") else "synced section is stale"))
    return out


BACKOFF_S = 3 * 3600  # a failed browser write is not retried for 3 hours (the shared profile is contended), unless --force


def run_writer(ops, timeout_each=240):
    if not ops:
        return {}
    try:
        p = subprocess.run(["node", str(WRITER)], input=json.dumps({"ops": ops}), capture_output=True, text=True,
                           timeout=timeout_each * len(ops) + 120, cwd=str(Q / "tools"),
                           env={**os.environ, "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"})
    except subprocess.TimeoutExpired:
        return {o["id"]: {"ok": False, "detail": "writer timeout"} for o in ops}
    res = {}
    for line in reversed(p.stdout.splitlines()):
        try:
            for r in json.loads(line).get("results", []):
                res[r["id"]] = r
            break
        except ValueError:
            continue
    return {o["id"]: res.get(o["id"], {"ok": False, "detail": ("no result " + p.stderr[-120:]).strip()}) for o in ops}


def sync(args, q=Q):
    reg, facts = compute(q)
    st = load_state()
    only = set(args.docs.split(",")) if args.docs else None
    ops, meta = [], {}
    RENDER_D.mkdir(parents=True, exist_ok=True)
    for d in reg.get("docs", []):
        if only and d["key"] not in only:
            continue
        s = st.setdefault(d["key"], {})
        narrative = read(q / "docs" / "onboarding" / f"{d['key']}.md")
        if not narrative:
            print(f"{d['key']}: narrative source missing, skipped")
            continue
        h = content_hash(narrative, facts, d["profile"])
        changed = h != s.get("last_seen_hash")
        if changed and not args.dry_run:
            nh = hashlib.sha256(narrative.encode()).hexdigest()
            entry = ("first sync: document generated from live sources" if not s.get("last_seen_hash") else
                     diff_entry(s.get("facts_snapshot", {}), facts, d["profile"], nh != s.get("narrative_hash")))
            s.setdefault("changelog", []).append({"ts": now_et().isoformat(timespec="seconds"), "text": now_et().strftime("%Y-%m-%d") + ": " + entry})
            with open(CHANGES_F, "a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": now_et().isoformat(timespec="seconds"), "doc": d["key"], "doc_id": d["doc_id"], "summary": entry}) + "\n")
            s["narrative_hash"] = nh
            s["facts_snapshot"] = {c: facts[c] for c in d["profile"]}
            s["last_seen_hash"] = h
        if s.get("synced_hash") == h and not args.force:
            print(f"{d['key']}: up to date ({h[:12]})")
            continue
        if s.get("last_error") and s.get("last_failed_at") and not args.force and not args.dry_run:
            try:
                age = (now_et() - dt.datetime.fromisoformat(s["last_failed_at"])).total_seconds()
            except (ValueError, TypeError):
                age = 1e9
            if age < BACKOFF_S:
                print(f"{d['key']}: stale, browser write failed {int(age // 60)} min ago, backing off (use --force, or push through the Docs connector: --emit-plan {d['key']})")
                continue
        _, blocks = render(d, facts, s, q)
        text, htm = to_text(blocks), to_html(blocks)
        if re.search("[\u2013\u2014]", text):
            print(f"{d['key']}: REFUSED, render contains an em or en dash")
            log(f"{d['key']} refused: em/en dash in render")
            continue
        if not args.dry_run:
            (RENDER_D / f"{d['key']}.txt").write_text(text, encoding="utf-8")
            (RENDER_D / f"{d['key']}.html").write_text(htm, encoding="utf-8")
        print(f"{d['key']}: {'would write' if args.dry_run else 'queued'} {len(text)} chars ({h[:12]})")
        ops.append({"id": d["key"], "document_id": d["doc_id"], "replace": True, "text": text, "html": htm})
        meta[d["key"]] = h
    if args.dry_run:
        return 0
    if args.no_write or not ops:
        save_state(st)
        return 0
    res = run_writer(ops)
    bad = 0
    for k, h in meta.items():
        r = res.get(k, {})
        s = st[k]
        if r.get("ok"):
            s["synced_hash"], s["synced_at"], s["last_error"] = h, now_et().isoformat(timespec="seconds"), ""
            log(f"{k} synced ({h[:12]}): {r.get('detail', '')[:100]}")
            print(f"{k}: SYNCED {r.get('detail', '')[:90]}")
        else:
            bad += 1
            s["last_error"] = str(r.get("detail", ""))[:200]
            s["last_failed_at"] = now_et().isoformat(timespec="seconds")
            log(f"{k} FAILED: {s['last_error']}")
            print(f"{k}: FAILED {s['last_error']}")
    save_state(st)
    return 1 if bad else 0


def _u16(t):
    return len(t.encode("utf-16-le")) // 2


def connector_path(a, q=Q):
    """Fallback when the shared browser profile is contended: push a doc through the Docs connector instead.
    Flow: onboarding_sync.py --no-write (state and changelog), --emit-plan KEY, connector writes the doc
    (delete body, insert plain text, batchUpdate styles), then --mark-synced KEY. Same render, same hash."""
    key = a.emit_plan or a.mark_synced
    reg, facts = compute(q)
    d = next((x for x in reg.get("docs", []) if x["key"] == key), None)
    if not d:
        print("unknown key " + key); return 2
    st = load_state()
    s = st.setdefault(key, {})
    if a.mark_synced:
        plan = jload(RENDER_D / f"{key}.plan.json", {}) or {}
        if not plan.get("hash"):
            print(f"{key}: no plan on file, run --emit-plan first"); return 1
        s["synced_hash"], s["synced_at"], s["last_error"] = plan["hash"], now_et().isoformat(timespec="seconds"), ""
        save_state(st)
        log(f"{key} synced via Docs connector ({plan['hash'][:12]})")
        print(f"{key}: marked synced with the planned content ({plan['hash'][:12]}); stale again only if live facts change")
        return 0
    narrative = read(q / "docs" / "onboarding" / f"{key}.md")
    h = content_hash(narrative, facts, d["profile"])
    if h != s.get("last_seen_hash"):
        print("state is behind the content: run onboarding_sync.py --no-write first"); return 1
    _, blocks = render(d, facts, s, q)
    plain, reqs, pos, bullets = [], [], 1, []
    for k, t in blocks:
        bold = [(m.start(), m.end()) for m in re.finditer(r"\*\*(.+?)\*\*", t)]
        clean = re.sub(r"\*\*(.+?)\*\*", r"\1", t)
        start, end = pos, pos + _u16(clean) + 1
        if k in ("h1", "h2", "h3"):
            reqs.append({"updateParagraphStyle": {"range": {"startIndex": start, "endIndex": end}, "paragraphStyle": {"namedStyleType": "HEADING_" + k[1]}, "fields": "namedStyleType"}})
        if k == "li":
            if bullets and bullets[-1][1] == start:
                bullets[-1][1] = end
            else:
                bullets.append([start, end])
        off = 0
        for m in re.finditer(r"\*\*(.+?)\*\*", t):
            before = re.sub(r"\*\*(.+?)\*\*", r"\1", t[:m.start()])
            bs = start + _u16(before)
            reqs.append({"updateTextStyle": {"range": {"startIndex": bs, "endIndex": bs + _u16(m.group(1))}, "textStyle": {"bold": True}, "fields": "bold"}})
        plain.append(clean)
        pos = end
    for b0, b1 in bullets:
        reqs.append({"createParagraphBullets": {"range": {"startIndex": b0, "endIndex": b1}, "bulletPreset": "BULLET_DISC_CIRCLE_SQUARE"}})
    RENDER_D.mkdir(parents=True, exist_ok=True)
    text = "\n".join(plain)
    if re.search("[\u2013\u2014]", text):
        print("REFUSED: em or en dash in render"); return 1
    (RENDER_D / f"{key}.plain.txt").write_text(text, encoding="utf-8")
    (RENDER_D / f"{key}.plan.json").write_text(json.dumps({"hash": h, "chars": _u16(text), "ts": now_et().isoformat(timespec="seconds")}), encoding="utf-8")
    (RENDER_D / f"{key}.styles.json").write_text(json.dumps(reqs, separators=(",", ":")), encoding="utf-8")
    print(f"{key}: plan written, {_u16(text)} utf16 units, {len(reqs)} style requests, hash {h[:12]}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-write", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--docs", default="")
    ap.add_argument("--emit-plan", metavar="KEY", help="connector path: write state/onboarding-render/KEY.plain.txt and KEY.styles.json (Docs batchUpdate styling requests) from the current render")
    ap.add_argument("--mark-synced", metavar="KEY", help="connector path: record that KEY's Google Doc was written from the current render by another route (Docs connector)")
    a = ap.parse_args(argv)
    if a.emit_plan or a.mark_synced:
        return connector_path(a)
    if a.check or a.status:
        st = stale = None
        stale = stale_docs()
        st = load_state()
        if a.status:
            for d in registry().get("docs", []):
                s = st.get(d["key"], {})
                print(f"{d['key']:15} synced={s.get('synced_at', 'never')} stale={'yes' if any(k == d['key'] for k, _ in stale) else 'no'} err={s.get('last_error', '')[:60]}")
        if a.check:
            if stale:
                print("STALE: " + "; ".join(f"{k} ({why})" for k, why in stale))
                return 1
            print("all onboarding docs up to date")
        return 0
    LOCK_F.parent.mkdir(parents=True, exist_ok=True)
    lf = open(LOCK_F, "w")
    try:
        fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another onboarding_sync is running")
        return 0
    return sync(a)


if __name__ == "__main__":
    sys.exit(main())
