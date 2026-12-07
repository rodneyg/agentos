#!/usr/bin/env python3
"""Collective agent capability map (Rodney, voice, Nov 24, 2026, 1:05-1:07 PM ET).

Scores each agent by skill from real Mini execution history. Marks entries STALE
when last_tried is older than STALE_DAYS (30) or predates a known agent/version
update. Stale or untried entries stay eligible for routing; only a fresh failure
may deprioritize an agent, and a stale failure must never be a hard no.

API
  build(queue, now=None) -> dict
  write(queue, data) -> (md_path, json_path)
  refresh(queue, now=None, queue_retests=True, max_retests=3) -> dict
  can_route(data, agent, skill) -> bool          True unless a FRESH failure
  is_hard_no(data, agent, skill) -> bool         only fresh failures
  pick_agent(data, skill, preferred=None) -> str
  queue_stale_retests(queue, data, max_retests=3, now=None) -> list
CLI
  capabilities.py refresh [--queue Q] [--no-retest]
  capabilities.py --self-test
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
STALE_DAYS = 30
HISTORY_KEEP = 20
AGENTS = ("Claude", "Codex", "Gemini", "Instinct", "Dots", "Muse")
SKILLS = (
    "coding_prs",
    "research",
    "browser_web",
    "email_gmail",
    "sheets_drive",
    "linear",
    "linkedin",
    "imessage",
    "writing",
    "ops_scripts",
)
SKILL_LABELS = {
    "coding_prs": "coding PRs",
    "research": "research",
    "browser_web": "browser web flows",
    "email_gmail": "email/Gmail",
    "sheets_drive": "Sheets/Drive",
    "linear": "Linear",
    "linkedin": "LinkedIn",
    "imessage": "iMessage",
    "writing": "writing",
    "ops_scripts": "ops scripts",
}
# keyword -> skill, first match wins. Applied to folder + work_type + lane.
SKILL_RX = [
    (re.compile(r"linear", re.I), "linear"),
    (re.compile(r"linkedin", re.I), "linkedin"),
    (re.compile(r"imsg|imessage", re.I), "imessage"),
    (re.compile(r"gmail|\bemail\b|inbox", re.I), "email_gmail"),
    (re.compile(r"google.outbox|\bdrive\b|sheets?|gdoc|google.?doc", re.I), "sheets_drive"),
    (re.compile(r"research|pipeline-ahead|sourc|\bhunt\b", re.I), "research"),
    (re.compile(r"github-pr|refactor|lint|unit-test|safedose|vouch|coding|\bpr\b|test-pr", re.I), "coding_prs"),
    (re.compile(r"outreach|draft|writing|blog|caption|style.?guide", re.I), "writing"),
    (re.compile(r"apply|application|playwright|browser|screen-", re.I), "browser_web"),
    (re.compile(r"ops-brief|\bops\b|watchdog|guardian|quota|dispatch", re.I), "ops_scripts"),
]
WORK_TYPE_SKILL = {
    "pr": "coding_prs",
    "tests": "coding_prs",
    "hunt": "research",
    "application": "browser_web",
    "outreach": "writing",
    "distribution": "writing",
}
LANE_AGENT = {
    "claude": "Claude",
    "gemini": "Gemini",
    "headless": "Codex",
    "cloud": "Codex",
    "screen": "Codex",
    "browser-parallel": "Codex",
    "codex": "Codex",
}
AGENT_ALIASES = {
    "codex": "Codex",
    "codex-screen": "Codex",
    "codex-headless": "Codex",
    "codex headless": "Codex",
    "codex cloud": "Codex",
    "codex-dispatch": "Codex",
    "codex screen": "Codex",
    "claude": "Claude",
    "claude code": "Claude",
    "gemini": "Gemini",
    "antigravity": "Gemini",
    "instinct": "Instinct",
    "dots": "Dots",
    "muse": "Muse",
}
LIMITS = {
    "Claude": "Max 5x plan; 90% weekly ceiling on the Mini lane; no usage credits; Gmail reads use Mini tools/gmail_read.py / econ_fetch_google.mjs (no claude.ai Gmail OAuth needed); Linear is not used (Task Board is source of truth); ordinary green-CI PRs may be squash-merged except Phantom Audio Lab",
    "Codex": "Daily Codex budget; cloud and headless lanes; Auto-review may block some shell commands",
    "Gemini": "Google AI Pro; hard cap 3 staggered jobs; GEMINI_QUOTA.txt gates the lane (out until Nov 28 2026 as of Nov 24)",
    "Instinct": "iMessage handoff; LinkedIn and recruiter replies; not a Mini CLI lane",
    "Dots": "iMessage handoff; outreach batches; FormerCo/PartnerCo are no-go",
    "Muse": "Computer-use / email probe lane; not a standing Mini dispatcher lane",
}
CLAUDE_TRIALS = {
    "T-13603-trial1-safedose-pr": ("coding_prs", "success"),
    "T-13603-trial4-refactor": ("coding_prs", "success"),
    "T-13603-trial2-research": ("research", "success"),
    "T-13603-trial3-linear": ("linear", "blocked"),
    "T-13603-trial5-mcp": ("sheets_drive", "success"),
    "T-13603-trial6-ops": ("ops_scripts", "success"),
}


def _now(now=None):
    if now is None:
        return dt.datetime.now(ET)
    if now.tzinfo is None:
        return now.replace(tzinfo=ET)
    return now.astimezone(ET)


def _parse_ts(raw):
    if not raw:
        return None
    s = raw.strip()
    for fmt in (None,):
        pass
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return dt.datetime.fromisoformat(s)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M ET", "%Y-%m-%d %H:%M:%S ET", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            d = dt.datetime.strptime(s, fmt)
            return d.replace(tzinfo=ET)
        except ValueError:
            continue
    return None


def canon_agent(name):
    n = (name or "").strip()
    if not n:
        return None
    return AGENT_ALIASES.get(n.lower(), n if n in AGENTS else None)


def skill_for(text, work_type=""):
    wt = (work_type or "").strip().lower()
    if wt in WORK_TYPE_SKILL:
        # still allow a more specific keyword to win
        blob = f"{text} {work_type}"
        for rx, skill in SKILL_RX[:8]:
            if rx.search(blob or ""):
                return skill
        return WORK_TYPE_SKILL[wt]
    blob = f"{text} {work_type}"
    for rx, skill in SKILL_RX:
        if rx.search(blob or ""):
            return skill
    return "ops_scripts"


def agent_for(lane, folder="", text=""):
    blob = f"{folder} {text} {lane}"
    if re.search(r"\bclaude\b", blob, re.I):
        return "Claude"
    if re.search(r"\bgemini\b|antigravity", blob, re.I):
        return "Gemini"
    if re.search(r"\bmuse\b", blob, re.I):
        return "Muse"
    if re.search(r"\binstinct\b", blob, re.I):
        return "Instinct"
    if re.search(r"\bdots\b", blob, re.I):
        return "Dots"
    return LANE_AGENT.get((lane or "").strip().lower(), "Codex")


def _empty_skill():
    return {
        "score": None,
        "successes": 0,
        "failures": 0,
        "blocked": 0,
        "verify_pass": 0,
        "verify_total": 0,
        "verify_pass_rate": None,
        "median_time_min": None,
        "durations_min": [],
        "cost_limits": "",
        "known_blockers": [],
        "last_tried": None,
        "last_result": None,
        "status": "untried",
        "history": [],
    }


def _blank_map():
    agents = {}
    for a in AGENTS:
        agents[a] = {"version": None, "version_at": None, "skills": {s: _empty_skill() for s in SKILLS},
                     "cost_limits": LIMITS.get(a, "")}
    return {"generated_at_et": "", "stale_days": STALE_DAYS, "agents": agents, "retests_queued": []}


def _result_of(stage="", run_result="", verify_result="", verdict="", result_status=""):
    st = (stage or verdict or result_status or run_result or "").upper()
    vr = (verify_result or "").upper()
    if st in {"VERIFIED", "SUCCESS", "RUN_OK"} or verdict == "PASS" or vr == "PASS" and st not in {"BLOCKED", "FAIL", "FAILED"}:
        if st in {"BLOCKED"}:
            return "blocked"
        if st in {"VERIFIED"} or verdict == "PASS" or (run_result == "RUN_OK" and vr == "PASS"):
            return "success"
    if st in {"BLOCKED"} or result_status == "BLOCKED":
        return "blocked"
    if st in {"DEFERRED", "EMPTY"}:
        return "deferred"
    if st in {"VERIFY_FAILED", "RUN_FAILED", "FAILED", "FAIL", "NEEDS_ATTENTION"} or verdict == "FAIL":
        return "fail"
    if run_result == "RUN_OK" and vr == "PASS":
        return "success"
    if run_result == "RUN_OK":
        return "success" if vr in {"", "PASS"} else "fail"
    return "fail"


def _duration_min(started, finished):
    a, b = _parse_ts(started), _parse_ts(finished)
    if not a or not b:
        return None
    if a.tzinfo is None:
        a = a.replace(tzinfo=ET)
    if b.tzinfo is None:
        b = b.replace(tzinfo=ET)
    sec = (b - a).total_seconds()
    if sec < 0 or sec > 8 * 3600:
        return None
    return round(sec / 60.0, 2)


def _add_event(data, agent, skill, at, result, task_id, duration=None, blocker=""):
    if agent not in data["agents"] or skill not in SKILLS:
        return
    sk = data["agents"][agent]["skills"][skill]
    ev = {"at": at.isoformat(timespec="seconds") if isinstance(at, dt.datetime) else (at or ""),
          "result": result, "task_id": task_id or ""}
    if duration is not None:
        ev["duration_min"] = duration
        sk["durations_min"].append(duration)
    sk["history"].append(ev)
    if result == "success":
        sk["successes"] += 1
        sk["verify_pass"] += 1
        sk["verify_total"] += 1
    elif result == "blocked":
        sk["blocked"] += 1
        sk["verify_total"] += 1
    elif result == "deferred":
        sk["verify_total"] += 1
    else:
        sk["failures"] += 1
        sk["verify_total"] += 1
    if blocker and blocker not in sk["known_blockers"]:
        sk["known_blockers"].append(blocker)
    ts = at if isinstance(at, dt.datetime) else _parse_ts(at)
    last = _parse_ts(sk["last_tried"]) if sk["last_tried"] else None
    # mixed naive/aware timestamps crashed capabilities-refresh (Nov 26): treat naive as ET
    if ts is not None and ts.tzinfo is None:
        ts = ts.replace(tzinfo=ZoneInfo("America/Detroit"))
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=ZoneInfo("America/Detroit"))
    if ts and (last is None or ts >= last):
        sk["last_tried"] = ts.isoformat(timespec="seconds")
        sk["last_result"] = result


def _ingest_attempts(queue: Path, data):
    path = Path(queue) / "dispatch" / "attempts.tsv"
    if not path.is_file():
        return
    with path.open(encoding="utf-8", errors="replace") as fh:
        for row in csv.DictReader(fh, delimiter="\t"):
            folder = row.get("folder") or ""
            lane = row.get("lane") or ""
            agent = agent_for(lane, folder, folder)
            skill = skill_for(folder, "")
            result = _result_of(stage=row.get("stage", ""), run_result=row.get("run_result", ""),
                                verify_result=row.get("verify_result", ""))
            at = _parse_ts(row.get("finished") or row.get("started") or row.get("recorded"))
            if not at:
                continue
            dur = _duration_min(row.get("started"), row.get("finished"))
            _add_event(data, agent, skill, at, result, row.get("task_id") or "", dur, row.get("cause") or "")


def _ingest_task_states(queue: Path, data):
    path = Path(queue) / "dispatch" / "task_states.tsv"
    if not path.is_file():
        return
    seen = set()
    already_ids = set()
    for a in data["agents"].values():
        for sk in a["skills"].values():
            for h in sk["history"]:
                already_ids.add((h.get("task_id") or "", (h.get("at") or "")[:16]))
    with path.open(encoding="utf-8", errors="replace") as fh:
        for row in csv.DictReader(fh, delimiter="\t"):
            tid = row.get("task_id") or row.get("key") or ""
            key = (tid, row.get("attempt") or "1", row.get("finished") or "")
            if key in seen:
                continue
            seen.add(key)
            # attempts.tsv is the primary; use work_type here to refine only when we have little else
            # Skip if this exact task is already in history? Keep both sources but prefer attempts.
            # We already ingested attempts; task_states adds work_type coverage for rows without attempts.
            folder = row.get("key") or tid
            wt = row.get("work_type") or ""
            stamp = (row.get("finished") or "")[:16]
            if (tid, stamp) in already_ids:
                continue
            already_ids.add((tid, stamp))
            agent = agent_for("", folder, folder)
            skill = skill_for(folder, wt)
            verdict = row.get("verdict") or ""
            result = _result_of(verdict=verdict, result_status=row.get("result_status", ""),
                                verify_result="PASS" if row.get("independently_verified") == "yes" else "")
            at = _parse_ts(row.get("finished") or row.get("recorded") or row.get("launched"))
            if not at:
                continue
            dur = _duration_min(row.get("launched"), row.get("finished"))
            _add_event(data, agent, skill, at, result, tid, dur, row.get("reasons") or "")


def _ingest_claude_trials(queue: Path, data):
    root = Path(queue) / "projects" / "claude-onboarding" / "trials"
    for name, (skill, fallback) in CLAUDE_TRIALS.items():
        folder = root / name
        result = fallback
        at = None
        if (folder / "RESULT.md").is_file():
            body = (folder / "RESULT.md").read_text(encoding="utf-8", errors="replace")
            m = re.search(r"^STATUS:\s*(\w+)", body, re.M)
            if m:
                st = m.group(1).upper()
                if st == "SUCCESS":
                    result = "success"
                elif st == "BLOCKED":
                    # Trial 2/3/5 were VERIFY PASS with a narrow leftover; score the primary skill as success
                    # when VERIFY.sh passed, else blocked.
                    result = "success" if (folder / "VERIFY.sh").is_file() and "PASS" in body.upper() else "blocked"
                    if skill in {"research", "sheets_drive"} and (folder / "evidence").exists():
                        result = "success"
                    if skill == "linear":
                        result = "blocked"
                elif st == "FAILED":
                    result = "fail"
            at = dt.datetime.fromtimestamp((folder / "RESULT.md").stat().st_mtime, ET)
        if at is None:
            at = dt.datetime(2026, 11, 24, 12, 30, tzinfo=ET)
        _add_event(data, "Claude", skill, at, result, name.replace("T-13603-", "T-13603 / "), None)


def _ingest_capabilities_tsv(queue: Path, data, now):
    """Undated legacy rows: fill known_blockers; if no dated event exists, last_tried stays empty (STALE)."""
    path = Path(queue) / "CAPABILITIES.tsv"
    if not path.is_file():
        return
    with path.open(encoding="utf-8", errors="replace") as fh:
        for row in csv.DictReader(fh, delimiter="\t"):
            agent = canon_agent(row.get("agent") or "")
            if not agent:
                continue
            skill = skill_for(row.get("task_type") or "", row.get("task_type") or "")
            sk = data["agents"][agent]["skills"][skill]
            blockers = (row.get("known_blockers") or "").strip()
            if blockers:
                for part in re.split(r";\s*", blockers):
                    part = part.strip()
                    if part and part not in sk["known_blockers"]:
                        sk["known_blockers"].append(part[:200])
            if not sk["last_tried"]:
                # undated legacy evidence: do not invent a recent try
                last = (row.get("last_result") or "").strip().lower()
                if last in {"success", "verified"}:
                    sk["last_result"] = sk["last_result"] or "success"
                elif last in {"fail", "failure", "failed"}:
                    sk["last_result"] = sk["last_result"] or "fail"


def _read_versions(queue: Path, data, now):
    state_path = Path(queue) / "agents" / "versions.json"
    prev = {}
    if state_path.is_file():
        try:
            prev = json.loads(state_path.read_text(encoding="utf-8"))
        except ValueError:
            prev = {}
    versions = dict(prev)
    import shutil
    import subprocess
    claude = shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude")
    try:
        if Path(claude).exists():
            out = subprocess.run([claude, "--version"], capture_output=True, text=True, timeout=8)
            ver = (out.stdout or out.stderr or "").strip().splitlines()[0][:80] if out.returncode == 0 or out.stdout else ""
            if ver:
                versions["Claude"] = {"version": ver, "at": now.isoformat(timespec="seconds")}
    except (OSError, subprocess.SubprocessError):
        pass
    for agent, meta in versions.items():
        if agent in data["agents"] and isinstance(meta, dict):
            data["agents"][agent]["version"] = meta.get("version")
            data["agents"][agent]["version_at"] = meta.get("at")
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(versions, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass
    return prev


def _finalize(data, now, previous_versions):
    data["generated_at_et"] = now.strftime("%Y-%m-%d %H:%M ET")
    stale_cut = now - dt.timedelta(days=STALE_DAYS)
    for agent, ad in data["agents"].items():
        prev = (previous_versions or {}).get(agent) or {}
        prev_ver = prev.get("version") if isinstance(prev, dict) else None
        cur_ver = ad.get("version")
        version_changed = bool(prev_ver and cur_ver and prev_ver != cur_ver)
        version_at = _parse_ts(ad.get("version_at") or "")
        for skill, sk in ad["skills"].items():
            sk["cost_limits"] = ad.get("cost_limits") or LIMITS.get(agent, "")
            hist = sk["history"]
            hist.sort(key=lambda h: h.get("at") or "")
            sk["history"] = hist[-HISTORY_KEEP:]
            durs = sk.pop("durations_min", [])
            if durs:
                sk["median_time_min"] = round(statistics.median(durs), 2)
            if sk["verify_total"]:
                sk["verify_pass_rate"] = round(sk["verify_pass"] / sk["verify_total"], 3)
            total = sk["successes"] + sk["failures"] + sk["blocked"]
            if total:
                sk["score"] = round(100.0 * sk["successes"] / total, 1)
            last = _parse_ts(sk["last_tried"]) if sk["last_tried"] else None
            if not sk["last_tried"] and total == 0 and not sk["last_result"]:
                sk["status"] = "untried"
            elif last is None:
                sk["status"] = "STALE"
            elif last < stale_cut:
                sk["status"] = "STALE"
            elif version_changed and version_at and last < version_at:
                sk["status"] = "STALE"
            else:
                sk["status"] = "current"


def is_hard_no(data, agent, skill):
    """A hard no is only a FRESH (non-STALE) failure. Stale failures are never a hard no."""
    try:
        sk = data["agents"][agent]["skills"][skill]
    except KeyError:
        return False
    if sk.get("status") in {"STALE", "untried"}:
        return False
    return sk.get("last_result") == "fail" and sk.get("status") == "current"


def can_route(data, agent, skill):
    if agent not in data.get("agents", {}) or skill not in SKILLS:
        return True
    return not is_hard_no(data, agent, skill)


def pick_agent(data, skill, preferred=None):
    if preferred and can_route(data, preferred, skill):
        return preferred
    ranked = []
    for agent in AGENTS:
        sk = data["agents"][agent]["skills"][skill]
        if is_hard_no(data, agent, skill):
            continue
        status = sk.get("status") or "untried"
        score = sk.get("score")
        # prefer current success, then stale/untried, then current blocked, never fresh fail (already skipped)
        if status == "current" and sk.get("last_result") == "success":
            key = (0, -(score or 0))
        elif status in {"STALE", "untried"}:
            key = (1, -(score or 0))
        elif sk.get("last_result") == "blocked":
            key = (2, -(score or 0))
        else:
            key = (3, -(score or 0))
        ranked.append((key, agent))
    ranked.sort()
    return ranked[0][1] if ranked else "Codex"


def _retest_spec(agent, skill, now):
    label = SKILL_LABELS[skill]
    slug = f"retest-{agent.lower()}-{skill.replace('_', '-')}"
    body = (
        f"# Retest: {agent} / {label}\n\n"
        f"Board row: (queued by tools/capabilities.py on {now.strftime('%Y-%m-%d %H:%M ET')}).\n\n"
        f"Purpose: this skill score for {agent} is STALE (older than {STALE_DAYS} days, or from before a "
        f"version update). Past failure is not proof of current inability. Run a small, cheap, "
        f"browser-free check of {label} only. No everyday Chrome, no focus stealing, no clipboard, "
        f"no sends, no purchases. Keep CPU and memory moderate. Write RESULT.md and a short evidence "
        f"file under evidence/. Log the result so the next capabilities refresh can update last_tried.\n"
    )
    return slug, body


def queue_stale_retests(queue, data, max_retests=3, now=None):
    now = _now(now)
    queue = Path(queue)
    ready = queue / "ready"
    ready.mkdir(parents=True, exist_ok=True)
    # already queued?
    existing = " ".join(p.name for p in ready.iterdir() if p.is_dir()) if ready.exists() else ""
    queued = []
    stale = []
    for agent, ad in data["agents"].items():
        for skill, sk in ad["skills"].items():
            if sk.get("status") != "STALE":
                continue
            stale.append((agent, skill, sk.get("last_tried") or ""))
    stale.sort(key=lambda x: x[2] or "")  # oldest first
    for agent, skill, _ in stale:
        if len(queued) >= max_retests:
            break
        slug = f"retest-{agent.lower()}-{skill.replace('_', '-')}"
        if slug in existing or any(slug in (q.get("slug") or "") for q in queued):
            continue
        # Prefer a cheap script/ops-style folder, LANE matches the agent when it has a Mini lane.
        lane = {"Claude": "claude", "Gemini": "gemini", "Codex": "headless"}.get(agent)
        # Instinct, Dots, and Muse are not Mini CLI lanes. Park those retests
        # under agents/retests/pending so a Codex headless worker does not run them.
        if not lane:
            dest_root = queue / "agents" / "retests" / "pending"
            dest_root.mkdir(parents=True, exist_ok=True)
            folder = dest_root / f"T-RETEST-{agent.upper()}-{skill}"
        else:
            folder = ready / f"T-RETEST-{agent.upper()}-{skill}"
        if folder.exists() or any(p.name.endswith(f"-{slug}") or p.name.startswith(f"T-RETEST-{agent.upper()}-{skill}") for p in ready.iterdir() if p.is_dir()):
            continue
        folder.mkdir(parents=True, exist_ok=True)
        _, body = _retest_spec(agent, skill, now)
        (folder / "TASK.md").write_text(body + "\n" + (queue / "templates" / "standing-agent-rules.md").read_text(encoding="utf-8") if (queue / "templates" / "standing-agent-rules.md").is_file() else body, encoding="utf-8")
        # t1819u: parked (non-Mini) retests have no lane; record "parked" instead of crashing on None.
        (folder / "LANE").write_text((lane or "parked") + "\n")
        (folder / "SMALL").write_text("1\n")
        (folder / "PRIORITY").write_text("low\n")
        (folder / "TIMEOUT_MIN").write_text("15\n")
        (folder / "APPROVED").write_text(
            "Approved by: standing rule Collective agent capability (monthly retest)\n"
            f"Approved at: {now.strftime('%Y-%m-%d %H:%M')}\n"
            "Board row: queued-retest\n"
        )
        (folder / "VERIFY.sh").write_text(
            "#!/bin/bash\nset -euo pipefail\n"
            "test -f RESULT.md\n"
            "head -1 RESULT.md | grep -Eq 'STATUS: (SUCCESS|BLOCKED|FAILED)'\n"
            "echo PASS\n"
        )
        (folder / "VERIFY.sh").chmod(0o755)
        item = {"agent": agent, "skill": skill, "folder": str(folder), "slug": slug, "lane": lane}
        queued.append(item)
    data["retests_queued"] = queued
    return queued


def build(queue, now=None, previous_versions=None):
    now = _now(now)
    queue = Path(queue)
    data = _blank_map()
    prev = previous_versions
    if prev is None:
        prev = {}
        vp = queue / "agents" / "versions.json"
        if vp.is_file():
            try:
                prev = json.loads(vp.read_text(encoding="utf-8"))
            except ValueError:
                prev = {}
    _ingest_attempts(queue, data)
    _ingest_task_states(queue, data)
    _ingest_claude_trials(queue, data)
    _ingest_capabilities_tsv(queue, data, now)
    # versions: caller may already have updated versions.json
    vp = queue / "agents" / "versions.json"
    if vp.is_file():
        try:
            cur = json.loads(vp.read_text(encoding="utf-8"))
            for agent, meta in cur.items():
                if agent in data["agents"] and isinstance(meta, dict):
                    data["agents"][agent]["version"] = meta.get("version")
                    data["agents"][agent]["version_at"] = meta.get("at")
        except ValueError:
            pass
    _finalize(data, now, prev)
    return data


def render_md(data):
    lines = [
        "# Agent capability map",
        "",
        f"Generated {data.get('generated_at_et') or ''}. Scores come from Mini execution history "
        f"(dispatch/attempts.tsv, dispatch/task_states.tsv, Claude onboarding trials, and CAPABILITIES.tsv). "
        f"An entry is STALE when last_tried is older than {data.get('stale_days', STALE_DAYS)} days, has no date, "
        "or predates a known agent/version update. A stale failure is never a hard no, and the dispatcher must "
        "not exclude that agent from the skill. Retest those entries with a small cheap task.",
        "",
        "Skills: coding PRs, research, browser web flows, email/Gmail, Sheets/Drive, Linear, LinkedIn, "
        "iMessage, writing, ops scripts.",
        "",
    ]
    for agent in AGENTS:
        ad = data["agents"][agent]
        ver = ad.get("version") or "version not recorded"
        lines.append(f"## {agent}")
        lines.append("")
        lines.append(f"Limits: {ad.get('cost_limits') or LIMITS.get(agent, '')}. Agent version: {ver}.")
        lines.append("")
        lines.append("| Skill | Status | Score | Success | Fail | Blocked | Verify pass rate | Median min | Last tried | Last result |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        strengths, weaknesses = [], []
        for skill in SKILLS:
            sk = ad["skills"][skill]
            rate = "" if sk["verify_pass_rate"] is None else f"{sk['verify_pass_rate']*100:.0f}%"
            score = "" if sk["score"] is None else f"{sk['score']:.0f}"
            last = (sk.get("last_tried") or "never")[:16].replace("T", " ")
            lines.append(
                f"| {SKILL_LABELS[skill]} | {sk.get('status')} | {score} | {sk['successes']} | "
                f"{sk['failures']} | {sk['blocked']} | {rate} | {sk.get('median_time_min') or ''} | "
                f"{last} | {sk.get('last_result') or ''} |"
            )
            if sk.get("status") == "current" and (sk.get("score") or 0) >= 70 and sk["successes"] >= 2:
                strengths.append(SKILL_LABELS[skill])
            if sk.get("last_result") in {"fail", "blocked"} and sk.get("status") in {"current", "STALE"}:
                weaknesses.append(f"{SKILL_LABELS[skill]} ({sk.get('status')}, {sk.get('last_result')})")
        lines.append("")
        lines.append("Top strengths: " + (", ".join(strengths) if strengths else "not enough current successes yet") + ".")
        lines.append("Weak spots or blockers: " + (", ".join(weaknesses[:6]) if weaknesses else "none recorded") + ".")
        blockers = []
        for sk in ad["skills"].values():
            blockers.extend(sk.get("known_blockers") or [])
        if blockers:
            lines.append("Known blockers (trimmed): " + "; ".join(dict.fromkeys(blockers))[:800])
        lines.append("")
    if data.get("retests_queued"):
        lines.append("## Retests queued")
        lines.append("")
        for item in data["retests_queued"]:
            lines.append(f"- {item['agent']} / {SKILL_LABELS.get(item['skill'], item['skill'])}: `{item.get('folder','')}`")
        lines.append("")
    return "\n".join(lines) + "\n"


def write(queue, data):
    queue = Path(queue)
    dest = queue / "agents"
    dest.mkdir(parents=True, exist_ok=True)
    md = dest / "CAPABILITIES.md"
    js = dest / "capabilities.json"
    # drop bulky raw durations already popped; keep json serializable
    md.write_text(render_md(data), encoding="utf-8")
    js.write_text(json.dumps(data, indent=2, default=str) + "\n", encoding="utf-8")
    return md, js


def refresh(queue, now=None, queue_retests=True, max_retests=3, read_versions=True):
    now = _now(now)
    queue = Path(queue)
    prev = {}
    vp = queue / "agents" / "versions.json"
    if vp.is_file():
        try:
            prev = json.loads(vp.read_text(encoding="utf-8"))
        except ValueError:
            prev = {}
    if read_versions:
        # build a throwaway to run _read_versions against a temp map
        tmp = _blank_map()
        _read_versions(queue, tmp, now)
    data = build(queue, now=now, previous_versions=prev)
    if queue_retests:
        queue_stale_retests(queue, data, max_retests=max_retests, now=now)
    write(queue, data)
    return data


def _self_test():
    import os
    import tempfile
    import unittest

    class T(unittest.TestCase):
        def setUp(self):
            self.root = Path(tempfile.mkdtemp(prefix="cap-"))
            (self.root / "dispatch").mkdir()
            (self.root / "templates").mkdir()
            (self.root / "templates" / "standing-agent-rules.md").write_text("rules\n")
            now = dt.datetime(2026, 11, 24, 13, 0, tzinfo=ET)
            self.now = now
            # recent Codex coding success, stale Codex research failure (40 days ago)
            attempts = [
                "task_id\tkey\tattempt\tlane\tstarted\tfinished\trun_result\tverify_method\tverify_result\tstage\tcause\tfolder\trecorded",
                "T-1\tT-1\t1\theadless\t2026-11-24T12:00:00-05:00\t2026-11-24T12:10:00-05:00\tRUN_OK\tscript\tPASS\tVERIFIED\t\t/x/T-1-safedose-pr\t2026-11-24T12:10:00-05:00",
                "T-2\tT-2\t1\theadless\t2026-10-10T12:00:00-05:00\t2026-10-10T12:20:00-05:00\tRUN_FAILED\tscript\tFAIL\tRUN_FAILED\tresearch failed\t/x/T-2-research-brief\t2026-10-10T12:20:00-05:00",
            ]
            (self.root / "dispatch" / "attempts.tsv").write_text("\n".join(attempts) + "\n")
            (self.root / "agents").mkdir()
            (self.root / "agents" / "versions.json").write_text(json.dumps({
                "Claude": {"version": "2.1.0", "at": "2026-10-01T00:00:00-05:00"}
            }) + "\n")

        def test_stale_failure_is_not_hard_no_and_queues_retest(self):
            # Simulate a Claude version update so old Claude skills would stale; we also have a dated stale Codex research fail.
            (self.root / "agents" / "versions.json").write_text(json.dumps({
                "Claude": {"version": "2.1.331", "at": "2026-11-24T12:00:00-05:00"}
            }) + "\n")
            prev = {"Claude": {"version": "2.1.0", "at": "2026-10-01T00:00:00-05:00"}}
            data = build(self.root, now=self.now, previous_versions=prev)
            sk = data["agents"]["Codex"]["skills"]["research"]
            self.assertEqual(sk["status"], "STALE")
            self.assertEqual(sk["last_result"], "fail")
            self.assertFalse(is_hard_no(data, "Codex", "research"))
            self.assertTrue(can_route(data, "Codex", "research"))
            # current coding success is a hard yes and not stale
            ck = data["agents"]["Codex"]["skills"]["coding_prs"]
            self.assertEqual(ck["status"], "current")
            self.assertEqual(ck["last_result"], "success")
            self.assertTrue(can_route(data, "Codex", "coding_prs"))
            queued = queue_stale_retests(self.root, data, max_retests=3, now=self.now)
            self.assertTrue(any(q["agent"] == "Codex" and q["skill"] == "research" for q in queued), queued)
            self.assertTrue(any(p.name.startswith("T-RETEST-CODEX-research") for p in (self.root / "ready").iterdir()))
            # pick_agent must still consider Codex for research (stale failure is not a no)
            self.assertEqual(pick_agent(data, "research", preferred="Codex"), "Codex")

        def test_fresh_failure_is_hard_no_and_not_preferred(self):
            attempts = (self.root / "dispatch" / "attempts.tsv").read_text()
            attempts += "T-3\tT-3\t1\theadless\t2026-11-23T12:00:00-05:00\t2026-11-23T12:05:00-05:00\tRUN_FAILED\tscript\tFAIL\tRUN_FAILED\tlinear failed\t/x/T-3-linear-update\t2026-11-23T12:05:00-05:00\n"
            (self.root / "dispatch" / "attempts.tsv").write_text(attempts)
            data = build(self.root, now=self.now, previous_versions={})
            self.assertTrue(is_hard_no(data, "Codex", "linear"))
            self.assertFalse(can_route(data, "Codex", "linear"))
            picked = pick_agent(data, "linear", preferred="Codex")
            self.assertNotEqual(picked, "Codex")

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(T)
    res = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if res.wasSuccessful() else 1


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("cmd", nargs="?", default="refresh", choices=["refresh", "--self-test"])
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--no-retest", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test or a.cmd == "--self-test":
        return _self_test()
    data = refresh(a.queue, queue_retests=not a.no_retest)
    md = Path(a.queue) / "agents" / "CAPABILITIES.md"
    print(f"wrote {md}")
    print(f"retests queued: {len(data.get('retests_queued') or [])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
