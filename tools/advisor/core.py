"""Advisor Loop core: config, backend selection with fall-through, context pack, handoff, decisions, logging.

Backend independent by construction: the transcript lives in state/advisor/session_state.json and is replayed to
whichever backend the selection rule picks, so a fallback or a model swap never loses context.
"""
from __future__ import annotations

import csv
import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .providers import Provider, ProviderError, build

TOOLS = Path(__file__).resolve().parents[1]
DASH_RE = re.compile("[\u2013\u2014]")


def queue_root(q=None) -> Path:
    return Path(q or os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")


def now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def stamp(t: Optional[dt.datetime] = None) -> str:
    return (t or now()).strftime("%Y%m%d-%H%M%S")


def et(t: Optional[dt.datetime] = None) -> str:
    return (t or now()).strftime("%Y-%m-%d %H:%M:%S ET")


def nodash(s: str) -> str:
    return DASH_RE.sub(", ", s or "")


class Paths:
    def __init__(self, q: Path):
        self.q = q
        self.config = q / "config" / "advisor.json"
        self.state_dir = q / "state" / "advisor"
        self.state = self.state_dir / "session_state.json"
        self.sessions = self.state_dir / "sessions"
        self.handoffs = self.state_dir / "handoffs"
        self.events = self.state_dir / "provider_events.tsv"
        self.lock = self.state_dir / "run.lock"
        self.off = self.state_dir / "ADVISOR_OFF"
        self.pending_learning = self.state_dir / "learning_pending.tsv"
        self.open_questions = self.state_dir / "open_questions.md"
        for d in (self.state_dir, self.sessions, self.handoffs):
            d.mkdir(parents=True, exist_ok=True)


# ------------------------------------------------------------------ config
def load_config(p: Paths) -> Dict:
    cfg = json.loads(p.config.read_text())
    problems = validate_config(cfg)
    if problems:
        raise ValueError("advisor config invalid: " + "; ".join(problems))
    return cfg


def validate_config(cfg: Dict) -> List[str]:
    """Light check of config/advisor.schema.json rules (no jsonschema dependency on the Mini's python 3.9)."""
    probs = []
    for k in ("schema_version", "enabled", "selection", "backends", "session", "handoff"):
        if k not in cfg:
            probs.append(f"missing {k}")
    names, ranks = set(), set()
    from .providers import REGISTRY
    for b in cfg.get("backends", []):
        for k in ("rank", "name", "type", "enabled", "context_limit_tokens"):
            if k not in b:
                probs.append(f"backend missing {k}: {b.get('name')}")
        if b.get("type") not in REGISTRY:
            probs.append(f"unknown type {b.get('type')}")
        if b.get("name") in names:
            probs.append(f"duplicate name {b.get('name')}")
        if b.get("rank") in ranks:
            probs.append(f"duplicate rank {b.get('rank')}")
        names.add(b.get("name")); ranks.add(b.get("rank"))
        if re.search(r"(sk-|sk_live|sk_test)[A-Za-z0-9]", json.dumps(b)):
            probs.append(f"backend {b.get('name')} appears to hold a key; use key_env")
    return probs


# ------------------------------------------------------------------ events
def log_event(p: Paths, session: str, event: str, backend: str, model: str = "", kind: str = "", detail: str = "") -> Dict:
    row = {"at": et(), "session": session, "event": event, "backend": backend, "model": model, "kind": kind,
           "detail": nodash(detail).replace("\t", " ").replace("\n", " ")[:300]}
    new = not p.events.exists()
    with p.events.open("a", newline="") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        w = csv.DictWriter(f, fieldnames=list(row), delimiter="\t")
        if new:
            w.writeheader()
        w.writerow(row)
        fcntl.flock(f, fcntl.LOCK_UN)
    return row


# ------------------------------------------------------------------ selection
def forced_unavailable(p: Paths, b: Dict, extra: List[str]) -> bool:
    env = [x.strip() for x in os.environ.get("ADVISOR_FORCE_UNAVAILABLE", "").split(",") if x.strip()]
    return bool(b.get("force_unavailable")) or b["name"] in extra or b["name"] in env or \
        (p.state_dir / f"FORCE_UNAVAILABLE_{b['name']}").exists()


class Selector:
    """Rule: highest-ranked backend that is enabled, available and (optionally) answers a ping; else fall through."""

    def __init__(self, p: Paths, cfg: Dict, session: str, force_unavailable: Optional[List[str]] = None, events=None,
                 role: str = "advisor"):
        self.p, self.cfg, self.session = p, cfg, session
        self.role = role  # advisor | decider | probe; written on every event so a decider pick never reads as a fallback
        self.force = force_unavailable or []
        self.events = events if events is not None else []
        self.failed: set = set()

    def ranked(self) -> List[Dict]:
        return sorted([b for b in self.cfg["backends"] if b.get("enabled")], key=lambda b: b["rank"])

    def _ev(self, event, b, kind="", detail="", model=""):
        self.events.append(log_event(self.p, self.session, event, b["name"], model or b.get("model", ""), kind,
                                     f"role={self.role}; {detail}"))

    def pick(self, exclude: Tuple[str, ...] = (), ping: Optional[bool] = None) -> Optional[Provider]:
        sel = self.cfg.get("selection", {})
        ping = sel.get("health_ping", True) if ping is None else ping
        screen_hold = (self.p.q / "MEETING_SCREEN_HOLD").exists()
        for b in self.ranked():
            if b["name"] in exclude or b["name"] in self.failed:
                continue
            if forced_unavailable(self.p, b, self.force):
                self._ev("skip", b, "unavailable", "forced unavailable (test flag or config)")
                self.failed.add(b["name"]); continue
            if b.get("gui") and screen_hold:
                self._ev("skip", b, "unavailable", "MEETING_SCREEN_HOLD present; GUI backend respects meeting guard")
                continue
            prov = build(b)
            ok, why = prov.available()
            if not ok:
                self._ev("skip", b, "unavailable", why); self.failed.add(b["name"]); continue
            if ping:
                ok, why, lat = prov.health(timeout=int(sel.get("health_timeout_s", 120)))
                if not ok:
                    kind = "rate_limit" if "rate_limit" in why else ("timeout" if "timeout" in why else "error")
                    self._ev("skip", b, kind, f"health ping failed: {why}"); self.failed.add(b["name"]); continue
                self._ev("health_ok", b, "", f"{why} in {lat:.1f}s")
            self._ev("selected", b, "", b.get("label", ""))
            return prov
        return None

    def converse(self, prov: Provider, messages: List[Dict]) -> Tuple[Provider, "object"]:
        """Call prov; on failure fall through to the next ranked backend with the same transcript."""
        while prov is not None:
            try:
                r = prov.call(messages)
                self.events.append(log_event(self.p, self.session, "answered", prov.name, r.model, "",
                                             f"role={self.role}; {r.latency_s:.0f}s {json.dumps(r.raw_meta)[:150]}"))
                return prov, r
            except ProviderError as e:
                self._ev("fallback", prov.cfg, e.kind, f"call failed: {e.detail}")
                self.failed.add(prov.name)
                if not self.cfg.get("selection", {}).get("mid_session_fallback", True):
                    break
                prov = self.pick()
        raise ProviderError("unavailable", "no backend could answer")


# ------------------------------------------------------------------ context pack
def _read(path: Path, limit: int) -> str:
    try:
        t = path.read_text(errors="replace")
    except OSError:
        return "(missing)"
    return t if len(t) <= limit else t[:limit] + f"\n...(truncated, {len(t)} chars total)"


def _tsv_tail(path: Path, n: int, cols: Optional[List[str]] = None) -> str:
    if not path.exists():
        return "(missing)"
    with path.open(newline="", errors="replace") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    rows = rows[-n:]
    if not rows:
        return "(empty)"
    cols = [c for c in (cols or list(rows[0].keys())) if c in rows[0]]
    return "\n".join(["\t".join(cols)] + ["\t".join(str(r.get(c, "")) for c in cols) for r in rows])


def _run(cmd: List[str], q: Path, timeout: int = 60) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=str(q))
        return (r.stdout or r.stderr).strip()
    except Exception as e:  # noqa: BLE001
        return f"(failed: {type(e).__name__})"


def delegation_stats(q: Path) -> str:
    out = _run([sys.executable, str(TOOLS / "delegation_log.py"), "current", "--json"], q)
    try:
        rows = json.loads(out)
        rows = rows if isinstance(rows, list) else rows.get("rows", [])
    except Exception:  # noqa: BLE001
        return "(delegation log unreadable)"
    by = {}
    for r in rows:
        by[r.get("outcome")] = by.get(r.get("outcome"), 0) + 1
    lines = [f"{len(rows)} delegations (latest revision each): " + ", ".join(f"{k} {v}" for k, v in sorted(by.items()))]
    bots = {}
    for r in rows:
        k = r.get("bot", "?"); bots.setdefault(k, {}); bots[k][r.get("outcome")] = bots[k].get(r.get("outcome"), 0) + 1
    lines.append("By bot: " + "; ".join(f"{b}: " + ", ".join(f"{o} {c}" for o, c in v.items()) for b, v in bots.items()))
    for r in rows:
        if r.get("outcome") in ("failed", "partial"):
            lines.append(f"- {r['id']} {r.get('outcome')}: {r.get('task','')[:140]} | reason: {r.get('failure_reason','')[:160]} | learned: {r.get('learned','')[:160]}")
    return "\n".join(lines)


def learning_log_section(q: Path, limit: int) -> str:
    tsv = q / "state" / "learning_log.tsv"
    if not tsv.exists():
        return "(state/learning_log.tsv not created yet; incident_log.py exists but no rows recorded)"
    body = _tsv_tail(tsv, 25, ["lid", "occurred_at", "title", "patterns", "root_cause", "repeat", "new_fix", "confidence", "verify_status"])
    pats = _run([sys.executable, str(TOOLS / "incident_log.py"), "patterns"], q)
    return (body + "\n\nRepeated patterns:\n" + pats)[:limit]


def recent_infra_changes(q: Path, hours: int = 24) -> str:
    cutoff = time.time() - hours * 3600
    out = []
    for sub in ("tools", "rules", "runbooks", "docs"):
        d = q / sub
        if not d.is_dir():
            continue
        for f in sorted(d.iterdir()):
            if f.is_file() and ".bak" not in f.name and not f.name.endswith((".log", ".pyc")) and f.stat().st_mtime > cutoff:
                out.append(f"{sub}/{f.name}")
    return ", ".join(out) or "(none)"


def build_context(p: Paths, cfg: Dict, slot: str, brief: str = "", state: Optional[Dict] = None) -> str:
    q = p.q
    lim = int(cfg["session"].get("context_section_max_chars", 6000))
    day = now().strftime("%Y-%m-%d")
    caps = " ".join(f"{n}={(q / n).read_text().split()[0] if (q / n).exists() and (q / n).read_text().split() else '?'}"
                    for n in ("CAP", "CAP_MAX", "CLOUD_CAP", "CLAUDE_CAP", "BP_CAP", "GEMINI_CAP"))
    load = _run(["uptime"], q)
    ncpu = _run(["sysctl", "-n", "hw.ncpu"], q)
    sec = []
    sec.append(("Run", f"{slot} session at {et()}. Mini: {ncpu} cores; {load}"))
    if brief:
        sec.append(("Chief of Staff briefing for this session", brief[:lim * 2]))
    ch = q / "docs" / f"CHANGELOG-{now().strftime('%Y-%m-%d')}.md"
    if not ch.exists() and slot == "morning":
        ch = q / "docs" / f"CHANGELOG-{(now() - dt.timedelta(days=1)).strftime('%Y-%m-%d')}.md"
    sec.append(("Changelog (what changed and why)", _read(ch, lim)))
    sec.append(("Capacity caps (live files)", caps))
    ov = q / "state" / "overload_cycle1.json"
    if ov.exists():
        try:
            o = json.loads(ov.read_text())
            sec.append(("Progressive overload experiment", json.dumps({k: o.get(k) for k in ("cycle", "start_et", "end_et", "lanes", "held_lanes", "baseline", "result", "verdict") if k in o}, indent=1)[:lim]))
        except Exception:  # noqa: BLE001
            pass
        sec.append(("Overload samples (latest)", _tsv_tail(q / "state" / "overload_cycle1.tsv", 6,
                    ["ts_et", "elapsed_min", "spotlight_cpu_pct", "cpu_idle", "load1", "mem_free_pct", "swap_used_mb", "headless_run", "claude_run", "cloud_run", "cloud_cap", "ready_tickets", "done_ok", "done_fail", "stall_events", "run_failed_events", "harm", "action"])))
    sec.append(("Delegation log", delegation_stats(q)[:lim]))
    sec.append(("Learning log (post-incident, tools/incident_log.py)", learning_log_section(q, lim)))
    sec.append(("Health sweep (last runs)", _tsv_tail(q / "state" / "health-sweep" / "sweep.log.tsv", 4)))
    sr = q / "state" / "self_recovery"
    if sr.exists():
        sec.append(("Self-recovery", "last_run " + _read(sr / "last_run.json", 600) + "\nincidents: " + _read(sr / "incidents.json", 1500)))
    sec.append(("Task Board drift (latest checks)", _tsv_tail(q / "state" / "taskboard_drift.tsv", 4)))
    holds = sorted(x.name for x in (q / "state").glob("BOARD_WRITES_HOLD*"))
    sec.append(("Board write hold files", ", ".join(holds) + ("; ACTIVE hold file present" if (q / "state" / "BOARD_WRITES_HOLD").exists() else "; no active hold file")))
    sec.append(("Linear migration", _read(q / "docs" / "LINEAR_MIGRATION.md", lim)))
    sec.append(("Tools, rules, runbooks and docs changed in the last 24h", recent_infra_changes(q)))
    if state and state.get("adopted"):
        sec.append(("Earlier Advisor Loop adoptions and their tickets", "\n".join(
            f"- {a.get('at')} {a.get('title')} -> {a.get('ticket') or 'no ticket'} {a.get('did') or ''}" for a in state["adopted"][-12:])))
    if p.open_questions.exists():
        sec.append(("Open questions from Chief of Staff", _read(p.open_questions, lim)))
    return "\n\n".join(f"## {t}\n{nodash(b)}" for t, b in sec)


# ------------------------------------------------------------------ prompts
SYSTEM = ("You are the external advisor to Chief of Staff, the coordinating agent of Example Owner's personal "
          "agent organization (AgentOS) that runs on a Mac Mini with Codex, Claude, Gemini, Muse, Instinct and Dots "
          "lanes. Your job is to catch blind spots in the organization's own self-assessment: be specific, skeptical "
          "and evidence driven, cite the numbers you were given, and prefer small verifiable changes with clear "
          "payoff over big rewrites. Hard boundaries you must not recommend crossing without Rodney's explicit "
          "approval: spending money or plan upgrades, outward messages to people, deleting files, credential "
          "rotation or access changes, app store submissions, code signing. Never use em dashes.")

SUGG_SCHEMA = ('```json\n{"assessment": "two or three sentences", "suggestions": [{"id": "S1", "title": "...", '
               '"problem": "...", "approach": "...", "expected_gain": "...", "effort": "S|M|L", "risk": "...", '
               '"first_step": "...", "measure": "how we know in 48h"}]}\n```')


def turn1(context: str, slot: str) -> str:
    when = "tonight, before the overnight run" if slot == "nightly" else "this morning, after the overnight run"
    return (f"Here is the state of the organization {when}. Real numbers pulled from the Mini's files.\n\n{context}\n\n"
            "Give (1) your honest assessment of how the system is doing and where its self-assessment is likely "
            "wrong, (2) the highest-value next improvements, ranked, at most 7. End with one fenced JSON block in "
            f"exactly this shape:\n{SUGG_SCHEMA}")


def followup(sugs: List[Dict], n: int, idx: int) -> str:
    top = ", ".join(f"{s.get('id')} ({s.get('title')})" for s in sugs[:n])
    if idx == 0:
        return (f"Go deeper on your top {n}: {top}. For each: the smallest first step that can be verified on this "
                "Mini within a day, the exact signal that proves it worked, the failure mode we should guard "
                "against, and what existing mechanism it should extend rather than duplicate.")
    return ("Last turn. Re-rank everything in light of that discussion, add anything you would now rank above "
            f"these, and drop anything that is not worth doing. Return the final list as one fenced JSON block in the same shape:\n{SUGG_SCHEMA}")


def parse_suggestions(text: str) -> Tuple[str, List[Dict]]:
    blocks = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    for b in reversed(blocks):
        try:
            d = json.loads(b)
            if isinstance(d.get("suggestions"), list):
                return d.get("assessment", ""), d["suggestions"]
        except Exception:  # noqa: BLE001
            continue
    return "", []


DECIDER_PROMPT = """You are Chief of Staff's decision step for the Advisor Loop. Decide, for each advisor suggestion, adopted, rejected or deferred, with a one or two sentence reasoning.
Adopt at most {max_adopt}: the ones with the best value for effort that Chief of Staff can do under existing authority as a ticket on the Mini (code, config, rules, tests, runbooks). Reject if it duplicates something that already exists (see inventory), is vague, or the evidence does not support it. Defer if it needs Rodney's approval (money, plan changes, outward messages, deletions, credentials or access, store submissions, signing) or depends on unfinished work; say what it waits on.
For each adopted item give a ticket_title (under 90 chars), a ticket_outcome (one verifiable deliverable) and verify (how a reviewer proves it).
Return only one fenced JSON block: ```json {{"decisions": [{{"id": "S1", "decision": "adopted|rejected|deferred", "reasoning": "...", "ticket_title": "", "ticket_outcome": "", "verify": ""}}]}} ```

Inventory of existing tools and rules on the Mini (names only):
{inventory}

Recent Advisor Loop adoptions (avoid repeats):
{recent}

Advisor suggestions:
{suggestions}
"""


def inventory(q: Path) -> str:
    names = []
    for sub in ("tools", "rules", "runbooks"):
        d = q / sub
        if d.is_dir():
            names += [f"{sub}/{f.name}" for f in sorted(d.iterdir()) if f.is_file() and ".bak" not in f.name and f.suffix in (".py", ".sh", ".md", ".mjs")]
    return ", ".join(names)[:12000]


def parse_decisions(text: str) -> List[Dict]:
    for b in reversed(re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S) + [text]):
        try:
            d = json.loads(b)
            if isinstance(d.get("decisions"), list):
                return d["decisions"]
        except Exception:  # noqa: BLE001
            continue
    return []


def apply_policy(decisions: List[Dict], sugs: List[Dict], cfg: Dict, state: Dict) -> List[Dict]:
    """Deterministic guard after the model decides: boundaries force deferral, cap adoptions, block repeats."""
    pats = [re.compile(x, re.I) for x in cfg.get("decider", {}).get("hard_boundary_patterns", [])]
    cap = int(cfg.get("decider", {}).get("max_adopted_per_session", 3))
    by_id = {s.get("id"): s for s in sugs}
    days = int(cfg.get("tickets", {}).get("dedup_days", 14))
    cutoff = (now() - dt.timedelta(days=days)).strftime("%Y-%m-%d")
    recent = [a.get("title", "").lower() for a in state.get("adopted", []) if a.get("at", "") >= cutoff]
    seen = {d.get("id") for d in decisions}
    for s in sugs:
        if s.get("id") not in seen:
            decisions.append({"id": s.get("id"), "decision": "deferred", "reasoning": "Decider returned no decision; deferred for the next session."})
    adopted = 0
    for d in decisions:
        s = by_id.get(d.get("id"), {})
        if d.get("decision") != "adopted":
            continue
        blob = " ".join(str(x) for x in (s.get("title"), s.get("approach"), s.get("first_step"), d.get("ticket_title"), d.get("ticket_outcome")))
        hit = next((p.pattern for p in pats if p.search(blob)), None)
        title = (d.get("ticket_title") or s.get("title") or "").lower()
        toks = set(re.findall(r"[a-z0-9]{4,}", title))
        dup = next((r for r in recent if toks and len(toks & set(re.findall(r"[a-z0-9]{4,}", r))) / len(toks) >= 0.6), None)
        if hit:
            d["decision"] = "deferred"; d["reasoning"] = f"Policy guard: touches an approval boundary ({hit}); needs Rodney's OK. Model said: " + d.get("reasoning", "")
        elif dup:
            d["decision"] = "rejected"; d["reasoning"] = f"Policy guard: repeats a recent adoption ({dup[:60]}). Model said: " + d.get("reasoning", "")
        elif adopted >= cap:
            d["decision"] = "deferred"; d["reasoning"] = f"Policy guard: session cap of {cap} adoptions reached. Model said: " + d.get("reasoning", "")
        else:
            adopted += 1
    return decisions


# ------------------------------------------------------------------ tickets and logs
def create_ticket(q: Path, d: Dict, s: Dict, cfg: Dict, session: str, dry: bool) -> Dict:
    """Normal ticket path: overnight_topup stage_specs + promote_staged, then a delegation_log row."""
    tcfg = cfg.get("tickets", {})
    if dry or not tcfg.get("enabled", True):
        return {"ticket": "DRY", "did": "D-DRY"}
    sys.path.insert(0, str(TOOLS))
    import overnight_topup as ot  # noqa: E402
    title = nodash(d.get("ticket_title") or s.get("title") or "Advisor item")[:90]
    slug = re.sub(r"[^a-z0-9]+", "-", f"advisor-{title}".lower()).strip("-")[:56]
    extra = (f"Advisor Loop session {session}, suggestion {s.get('id')}.\n\nProblem: {nodash(s.get('problem',''))}\n"
             f"Approach: {nodash(s.get('approach',''))}\nFirst step: {nodash(s.get('first_step',''))}\n"
             f"Expected gain: {nodash(s.get('expected_gain',''))}\nMeasure: {nodash(s.get('measure',''))}\n"
             f"Decision reasoning: {nodash(d.get('reasoning',''))}\n\n## Limits\n- Extend existing mechanisms, do not "
             "add a competing source of truth. Back up any live file before editing (.bak-<date>-advisor).\n- No sends, "
             "no spending, no deletions, no credential or signing changes. If needed, stop with RESULT.md STATUS: BLOCKED.\n"
             "- Record the outcome with tools/incident_log.py and tools/delegation_log.py update.\n\n"
             "## Proof of completion (required)\n- RESULT.md must contain one line that starts with `PROOF:` and names checkable "
             "evidence: files under evidence/ with the test or command output, a merged PR URL, or a live URL. A run without "
             "that line fails the proof gate and tools/advisor_rec_check.py raises ALERT-ADVISOR-RECS.\n"
             "- If the change cannot be finished or verified today, say so with STATUS: BLOCKED and name what is missing.\n")
    spec = ot._spec(slug=slug, title=title, purpose=f"Advisor Loop adoption: {nodash(s.get('problem',''))[:400]}",
                    outcome=nodash(d.get("ticket_outcome") or s.get("first_step") or title)[:500],
                    verify=nodash(d.get("verify") or s.get("measure") or "RESULT.md with evidence")[:400],
                    estimate=int(tcfg.get("estimate_min", 60)), keys=[f"advisor:{session}:{s.get('id')}"],
                    source="tools/advisor_loop.py adoption", extra=extra, category=tcfg.get("category", "code"),
                    kind=tcfg.get("kind", "system"), area="System")
    logs = []
    staged = ot.stage_specs(q, [spec], want_minutes=10 ** 6, dry_run=False, max_jobs=1,
                            log=lambda t, e, dd: logs.append(f"{t} {e} {dd}"))
    if not staged:
        return {"ticket": "", "did": "", "error": "stage_specs staged nothing: " + " | ".join(logs[-3:])[:300]}
    try:
        ot.promote_staged(q, lambda t, e, dd: logs.append(f"{t} {e} {dd}"), False, staged)
    except Exception as e:  # noqa: BLE001
        logs.append(f"promote failed {type(e).__name__}")
    st = staged[0]
    did = deleg_add(q, f"Advisor Loop ticket {st['id']}: {title}", "Codex headless lane (auto-routed)",
                    f"ready/{Path(st['folder']).name}; advisor session {session} {s.get('id')}")
    return {"ticket": st["id"], "folder": Path(st["folder"]).name, "did": did}


def deleg_add(q: Path, task: str, tool: str, evidence: str, task_type: str = "code-change") -> str:
    r = subprocess.run([sys.executable, str(TOOLS / "delegation_log.py"), "add", "--task", nodash(task)[:400], "--task-type",
                        task_type, "--bot", "Chief of Staff", "--tool", nodash(tool)[:120], "--delegated-by",
                        "Advisor Loop (tools/advisor_loop.py)", "--evidence", nodash(evidence)[:400]],
                       capture_output=True, text=True, timeout=60, cwd=str(q))
    m = re.search(r"D-\d{4,}", r.stdout + r.stderr)
    return m.group() if m else ""


def deleg_update(q: Path, did: str, outcome: str, evidence: str = "", reason: str = "", learned: str = "") -> None:
    if not did:
        return
    cmd = [sys.executable, str(TOOLS / "delegation_log.py"), "update", did, "--outcome", outcome]
    for flag, val in (("--evidence", evidence), ("--failure-reason", reason), ("--learned", learned)):
        if val:
            cmd += [flag, nodash(val)[:380]]
    r = subprocess.run(cmd + ["--no-notify"], capture_output=True, text=True, timeout=60, cwd=str(q))
    if r.returncode != 0 and "no-notify" in (r.stderr or ""):
        subprocess.run(cmd, capture_output=True, text=True, timeout=60, cwd=str(q))


def learning_record(p: Paths, fields: Dict) -> str:
    """Write one row through tools/incident_log.py; if that tool is missing or refuses, park it in learning_pending.tsv."""
    q = p.q
    tool = TOOLS / "incident_log.py"
    flags = [k for k, v in fields.items() if v is True]
    clean = {k: nodash(str(v))[:600] for k, v in fields.items() if v not in (None, "") and v is not True}
    if tool.exists():
        cmd = [sys.executable, str(tool), "record"] + ["--" + k.replace("_", "-") for k in flags]
        for k, v in clean.items():
            cmd += ["--" + k.replace("_", "-"), v]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=90, cwd=str(q))
        m = re.search(r"L-\d{4,}", r.stdout + r.stderr)
        if r.returncode == 0 and m:
            return m.group()
        clean["_incident_log_error"] = (r.stderr or r.stdout)[-200:].replace("\n", " ")
    new = not p.pending_learning.exists()
    with p.pending_learning.open("a", newline="") as f:
        w = csv.writer(f, delimiter="\t")
        if new:
            w.writerow(["at", "json"])
        w.writerow([et(), json.dumps(clean)])
    return "pending:" + p.pending_learning.name


# ------------------------------------------------------------------ state and handoff
def load_state(p: Paths) -> Dict:
    if p.state.exists():
        return json.loads(p.state.read_text())
    return {"conversation_id": "", "messages": [], "sessions": [], "handoffs": [], "adopted": [], "deferred": []}


def save_state(p: Paths, st: Dict) -> None:
    tmp = p.state.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1))
    os.replace(tmp, p.state)


def est_tokens(messages: List[Dict], cfg: Dict) -> int:
    cpt = float(cfg["handoff"].get("chars_per_token", 4))
    return int(sum(len(m["content"]) for m in messages) / cpt)


def token_budget(cfg: Dict, prov: Provider) -> int:
    h = cfg["handoff"]
    return int(min(int(h.get("max_conversation_tokens", 90000)), float(h.get("context_ratio", 0.5)) * prov.context_limit_tokens))


HANDOFF_PROMPT = ("We are near this conversation's context budget, so Chief of Staff will start a fresh conversation "
                  "seeded only with a handoff document. Write that document now in markdown with these sections: "
                  "Organization snapshot (with the key numbers), Advice given so far (ranked, with status adopted, "
                  "rejected or deferred where known), Open threads and questions, What to check first next session. "
                  "Keep it under 1500 words. No em dashes.")


def deterministic_handoff(st: Dict) -> str:
    lines = ["# Advisor Loop handoff (deterministic fallback summary)", "", "## Sessions", ""]
    lines += [f"- {s}" for s in st.get("sessions", [])[-10:]]
    lines += ["", "## Adopted", ""] + [f"- {a.get('at')} {a.get('title')} ({a.get('ticket')})" for a in st.get("adopted", [])[-15:]]
    lines += ["", "## Deferred", ""] + [f"- {a.get('at')} {a.get('title')}: {a.get('reasoning','')[:160]}" for a in st.get("deferred", [])[-15:]]
    last_asst = [m["content"] for m in st.get("messages", []) if m["role"] == "assistant"][-1:]
    if last_asst:
        lines += ["", "## Last advisor reply (excerpt)", "", last_asst[0][:4000]]
    return "\n".join(lines)


def maybe_handoff(p: Paths, cfg: Dict, st: Dict, sel: Selector, prov: Provider, incoming_tokens: int, session: str,
                  force: bool = False) -> Optional[str]:
    """Backend independent: if transcript + incoming would exceed the budget, summarize and reseed."""
    if not st.get("messages"):
        return None
    budget = token_budget(cfg, prov)
    used = est_tokens(st["messages"], cfg)
    reserve = int(cfg["handoff"].get("reply_reserve_tokens", 15000))
    if not force and used + incoming_tokens + reserve <= budget:
        return None
    msgs = st["messages"] + [{"role": "user", "content": HANDOFF_PROMPT}]
    try:
        prov2, r = sel.converse(prov, msgs)
        doc, by = nodash(r.text), f"{prov2.name} {r.model}"
    except ProviderError:
        doc, by = deterministic_handoff(st), "deterministic fallback"
    ts = stamp()
    path = p.handoffs / f"{ts}.md"
    path.write_text(f"# Advisor Loop handoff {ts}\n\nPrevious conversation: {st.get('conversation_id')}\n"
                    f"Reason: estimated {used} + {incoming_tokens} incoming tokens vs budget {budget} "
                    f"({'forced' if force else 'threshold'}). Summarized by: {by}.\n\n{doc}\n")
    log_event(p, session, "handoff", prov.name, prov.model, "", f"{used}+{incoming_tokens} vs {budget}; {path.name}")
    st.setdefault("handoffs", []).append({"at": et(), "file": f"state/advisor/handoffs/{path.name}", "from": st.get("conversation_id")})
    st["conversation_id"] = "C-" + ts
    st["messages"] = [{"role": "system", "content": SYSTEM},
                      {"role": "user", "content": "HANDOFF FROM THE PREVIOUS ADVISOR CONVERSATION (context carried forward):\n\n" + doc},
                      {"role": "assistant", "content": "Understood. I have the handoff and will build on it."}]
    return str(path)
