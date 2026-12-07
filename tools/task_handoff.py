#!/usr/bin/env python3
"""Mid-task handoff between Codex and Muse (Rodney, voice, Dec 4 2026 7:32 PM ET; rules/HANDOFF_RULE.md).

Problem: when Codex (headless.sh / screen.sh) or a Muse screen job stalled or failed mid-task, the retry or
the fallback tool started from TASK.md again and redid every step (and sometimes re-sent or re-cloned).
Fix: the failing side writes HANDOFF.md (plus HANDOFF.json) in the ticket folder with the goal, what is done,
the current state, the next step, the files touched and the branch. The runner of the next tool reads it
through `prompt-line` and resumes from it instead of restarting.

  task_handoff.py write <dir> --from codex|muse|claude [--reason R] [--next N] [--done D] [--to TOOL]
  task_handoff.py stall <dir> --from TOOL [--reason R] [--route]   write + (with --route) switch the lane
  task_handoff.py prompt-line <dir> --tool codex|muse|claude       resume instruction for a runner prompt
  task_handoff.py show <dir>                                       print HANDOFF.json
  task_handoff.py resolve <dir> [--note N]                         mark the handoff picked up and finished

Never deletes. Earlier HANDOFF.md is kept as HANDOFF.md.bak-<stamp>. Secrets are redacted from log tails.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

TOOLS = ("codex", "muse", "claude", "gemini")
SECRET = re.compile(
    r"(?i)(gh[pousr]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{16,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}"
    r"|ntn_[A-Za-z0-9]{20,}|secret_[A-Za-z0-9]{20,}"
    r"|(password|passcode|api[_-]?key|access[_-]?token|refresh[_-]?token|secret|token)\s*[:=]\s*\S+"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----)")
SKIP_FILES = {"codex.log", "codex-continue.log", ".runner-prompt.txt", ".runner-prompt-continue.txt",
              "HANDOFF.md", "HANDOFF.json", ".batch_rc", "nohup-screen.out", "runner.log"}
SKIP_DIRS = {".git", "node_modules", "tmp", "shots", "__pycache__", ".venv", "venv", "dist", "build"}


def now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def stamp() -> str:
    return now().strftime("%Y-%m-%d %H:%M ET")


def redact(text: str) -> str:
    return SECRET.sub("[REDACTED]", text or "")


def _read(p: Path, limit: int = 200_000) -> str:
    try:
        return p.read_text(errors="replace")[:limit]
    except OSError:
        return ""


def _tail(p: Path, lines: int) -> str:
    txt = _read(p, 2_000_000)
    return "\n".join(txt.splitlines()[-lines:]) if txt else ""


def tool_of(d: Path) -> str:
    """Which tool owns this ticket now: muse for Muse screen jobs, claude/gemini by LANE, else codex."""
    pb = _read(d / "PLAYBOOK", 200).strip().lower()
    lane = _read(d / "LANE", 100).strip().lower()
    if "muse" in pb or (lane == "screen" and re.search(r"\bmuse\b", _read(d / "TASK.md", 6000), re.I)):
        return "muse"
    if lane in ("claude", "gemini"):
        return lane
    return "codex"


def is_writing(d: Path) -> bool:
    t = (_read(d / "TASK.md", 8000) + " " + _read(d / "PLAYBOOK", 200) + " " + d.name).lower()
    return bool(re.search(r"\b(muse|draft|write|writing|essay|post|copy|story|letter|blog|newsletter|script)\b", t))


def default_target(d: Path, frm: str) -> str:
    """Codex <-> Muse. Muse is writing only (CAPABILITIES.tsv), so non-writing Codex work resumes on a fresh Codex."""
    if frm == "muse":
        return "codex"
    if frm == "codex":
        return "muse" if is_writing(d) and not (d / "HANDOFF_NO_MUSE").exists() else "codex"
    return "codex"


def goal_of(d: Path) -> str:
    txt = _read(d / "TASK.md", 20000).strip()
    if not txt:
        return "(TASK.md missing)"
    paras = [p.strip() for p in re.split(r"\n\s*\n", txt) if p.strip()]
    out = "\n\n".join(paras[:2])
    return out[:1500]


def git_repos(d: Path, shared: Path | None = None) -> list[Path]:
    found = []
    roots = [d] + ([shared] if shared and shared.is_dir() else [])
    for root in roots:
        for cur, dirs, _files in os.walk(root):
            depth = len(Path(cur).relative_to(root).parts)
            if (Path(cur) / ".git").exists():
                found.append(Path(cur))
            dirs[:] = [x for x in dirs if x not in SKIP_DIRS] if depth < 3 else []
    return found[:6]


def _git(repo: Path, *args: str) -> str:
    try:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=15).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def repo_state(d: Path, shared: Path | None = None) -> list[dict]:
    out = []
    for r in git_repos(d, shared):
        branch = _git(r, "branch", "--show-current") or _git(r, "rev-parse", "--short", "HEAD")
        status = _git(r, "status", "--porcelain")
        base = _git(r, "merge-base", "HEAD", "origin/HEAD") or ""
        committed = _git(r, "diff", "--name-only", f"{base}..HEAD") if base else ""
        out.append({"repo": str(r), "branch": branch, "head": _git(r, "rev-parse", "--short", "HEAD"),
                    "uncommitted": [l[3:] for l in status.splitlines()][:40],
                    "committed_on_branch": committed.splitlines()[:40],
                    "remote": re.sub(r"//[^@/]+@", "//", _git(r, "remote", "get-url", "origin"))})
    return out


def touched_files(d: Path, since: float) -> list[str]:
    out = []
    for cur, dirs, files in os.walk(d):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS and not x.startswith(".")]
        for f in files:
            if f in SKIP_FILES or f.startswith(".") or ".bak" in f:
                continue
            p = Path(cur) / f
            try:
                if p.stat().st_mtime >= since:
                    out.append(str(p.relative_to(d)))
            except OSError:
                pass
        if len(out) > 60:
            break
    return sorted(out)[:60]


def launched_at(d: Path) -> float:
    for name in (".runner-prompt.txt", "CLAIMED", "APPROVED"):
        p = d / name
        if p.exists():
            return p.stat().st_mtime - 5
    return d.stat().st_mtime - 3600


def last_log(d: Path) -> Path | None:
    logs = [p for p in (d / "codex-continue.log", d / "codex.log", d / "runner.log", d / "claude.log", d / "gemini.log") if p.exists()]
    return max(logs, key=lambda p: p.stat().st_mtime) if logs else None


def log_tail(d: Path, lg: Path, lines: int = 30) -> str:
    """Last agent activity, without the echoed runner prompt (codex.log starts by printing the whole prompt)."""
    txt = _read(lg, 3_000_000)
    for pf in (".runner-prompt-continue.txt", ".runner-prompt.txt"):
        prompt = _read(d / pf, 400_000).strip()
        if prompt and prompt[-200:] in txt:
            txt = txt[txt.rfind(prompt[-200:]) + 200:]
            break
    out = [l[:300] for l in txt.splitlines() if l.strip()]
    return "\n".join(out[-lines:]) if out else "(agent produced no output after the prompt)"


def next_step_of(d: Path) -> str:
    cp = _read(d / "CHECKPOINT.md", 200000)
    for line in reversed(cp.splitlines()):
        m = re.match(r"\s*[-*]?\s*(next( step)?|todo|remaining)\s*[:\-]\s*(.+)", line, re.I)
        if m:
            return m.group(3).strip()[:500]
    return "Continue from the last completed step in CHECKPOINT.md and finish the completion criteria in TASK.md."


def write(d: Path, frm: str, reason: str = "", to: str | None = None, nxt: str | None = None,
          done: str | None = None, shared: Path | None = None) -> dict:
    d = Path(d).resolve()
    if not d.is_dir():
        raise SystemExit(f"no ticket dir {d}")
    frm = (frm or tool_of(d)).lower()
    to = (to or default_target(d, frm)).lower()
    shared = shared or (Path(os.environ["BATCH_SHARED_DIR"]) if os.environ.get("BATCH_SHARED_DIR") else None)
    cp_tail = _tail(d / "CHECKPOINT.md", 25)
    done_txt = (done + "\n" if done else "") + (cp_tail or "(no CHECKPOINT.md yet; nothing confirmed done)")
    lg = last_log(d)
    state_txt = redact(log_tail(d, lg)) if lg else "(no runner log)"
    res = _read(d / "RESULT.md", 400).strip()
    repos = repo_state(d, shared)
    files = touched_files(d, launched_at(d))
    prev = json.loads(_read(d / "HANDOFF.json") or "{}") if (d / "HANDOFF.json").exists() else {}
    chain = list(prev.get("chain", [])) + [{"from": frm, "to": to, "at": stamp(), "reason": redact(reason)[:300]}]
    data = {"version": 1, "ticket": d.name, "dir": str(d), "from": frm, "to": to, "reason": redact(reason)[:500],
            "written_at": stamp(), "goal": goal_of(d), "done": redact(done_txt)[-3000:],
            "current_state": {"result_md": redact(res), "log": str(lg.name) if lg else "", "log_tail": state_txt[-3000:]},
            "next_step": nxt or next_step_of(d), "files_touched": files, "repos": repos,
            "branch": repos[0]["branch"] if repos else "", "status": "open", "picked_up_by": [], "chain": chain[-10:]}
    for name in ("HANDOFF.md", "HANDOFF.json"):
        p = d / name
        if p.exists():
            shutil.copy2(p, d / f"{name}.bak-{now().strftime('%Y%m%d-%H%M%S')}")
    (d / "HANDOFF.json").write_text(json.dumps(data, indent=2) + "\n")
    (d / "HANDOFF.md").write_text(render(data))
    return data


def render(h: dict) -> str:
    lines = [f"# HANDOFF: {h['from']} -> {h['to']} ({h['written_at']})", "",
             f"Ticket: {h['ticket']}  ", f"Folder: {h['dir']}  ", f"Reason: {h['reason'] or 'stall or failure'}", "",
             "## Goal", h["goal"], "", "## Done so far (from CHECKPOINT.md)", "```", h["done"], "```", "",
             "## Current state", f"RESULT.md: {h['current_state']['result_md'] or '(none)'}  ",
             f"Last log ({h['current_state']['log']}), tail:", "```", h["current_state"]["log_tail"], "```", "",
             "## Next step", h["next_step"], "", "## Files touched since launch"]
    lines += [f"- {f}" for f in h["files_touched"]] or ["- (none detected)"]
    lines += ["", "## Branch and repos"]
    for r in h["repos"]:
        lines.append(f"- {r['repo']} on branch `{r['branch']}` at {r['head']} (remote {r['remote'] or 'none'}); "
                     f"uncommitted: {', '.join(r['uncommitted'][:15]) or 'none'}; committed on branch: "
                     f"{', '.join(r['committed_on_branch'][:15]) or 'none'}")
    if not h["repos"]:
        lines.append("- (no git checkout in this folder)")
    lines += ["", "## Resume rules",
              "- Do not restart from scratch. Trust the Done list, spot check the current state, then continue at Next step.",
              "- Reuse the branch and checkout above; never re-clone, re-send, re-submit or re-post anything already done.",
              "- Append progress to CHECKPOINT.md and write RESULT.md as usual when finished.",
              "", "## Handoff chain"] + [f"- {c['at']}: {c['from']} -> {c['to']} ({c['reason']})" for c in h["chain"]]
    return "\n".join(lines) + "\n"


def load(d: Path) -> dict | None:
    p = Path(d) / "HANDOFF.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def prompt_line(d: Path, tool: str, mark: bool = True) -> str:
    d = Path(d).resolve()
    h = load(d)
    if not h or h.get("status") != "open":
        return ""
    tool = tool.lower()
    extra = ""
    if tool == "codex" and h.get("from") == "muse":
        extra = (" The previous tool was the Muse desktop app (a writing tool). Any Muse thread URL or saved draft named in"
                 " HANDOFF.md or CHECKPOINT.md is partial work: reuse it, do not ask Muse again for what is already drafted.")
    if tool == "muse":
        extra = (" Paste Goal, Done so far and Next step from HANDOFF.md into the Muse prompt so Muse continues the draft"
                 " instead of writing it again from TASK.md.")
    if mark:
        h.setdefault("picked_up_by", []).append({"tool": tool, "at": stamp(), "pid": os.getppid()})
        try:
            (d / "HANDOFF.json").write_text(json.dumps(h, indent=2) + "\n")
        except OSError:
            pass
    return (f"RESUME FROM HANDOFF: {h.get('from')} stopped mid-task ({h.get('reason') or 'stall'}) at {h.get('written_at')}."
            f" Read {d}/HANDOFF.md FIRST. Do not restart from scratch: keep what it lists as done, check the current state,"
            f" continue at its Next step on branch '{h.get('branch') or 'n/a'}' with the files it lists, and append"
            f" 'Picked up by {tool}' plus your progress to CHECKPOINT.md.{extra}")


def resolve(d: Path, note: str = "") -> bool:
    h = load(d)
    if not h:
        return False
    h["status"] = "resolved"
    h["resolved_at"] = stamp()
    h["resolve_note"] = note[:300]
    (Path(d) / "HANDOFF.json").write_text(json.dumps(h, indent=2) + "\n")
    return True


def route(d: Path, to: str) -> dict:
    """Point the ticket at the target tool's lane. Keeps LANE.original and .bak copies; never deletes."""
    d = Path(d)
    ts = now().strftime("%Y%m%d-%H%M%S")
    lane_p, pb_p = d / "LANE", d / "PLAYBOOK"
    cur = _read(lane_p, 100).strip() or "headless"
    if not (d / "LANE.original").exists():
        (d / "LANE.original").write_text(cur + "\n")
    if lane_p.exists():
        shutil.copy2(lane_p, d / f"LANE.bak-handoff-{ts}")
    if to == "muse":
        if pb_p.exists():
            shutil.copy2(pb_p, d / f"PLAYBOOK.bak-handoff-{ts}")
        lane_p.write_text("screen\n")
        pb_p.write_text("muse-writing.md\n")
        lane = "screen"
    elif to in ("claude", "gemini"):
        lane_p.write_text(to + "\n")
        lane = to
    else:
        lane = "headless"
        lane_p.write_text("headless\n")
        if "muse" in _read(pb_p, 200).lower():
            shutil.copy2(pb_p, d / f"PLAYBOOK.bak-handoff-{ts}")
            pb_p.rename(d / f"PLAYBOOK.muse-handoff-{ts}")  # rename, not delete: headless Codex has no Muse
    return {"lane": lane, "to": to}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    for name in ("write", "stall"):
        s = sp.add_parser(name)
        s.add_argument("dir")
        s.add_argument("--from", dest="frm", default="")
        s.add_argument("--to", default=None, choices=list(TOOLS))
        s.add_argument("--reason", default="")
        s.add_argument("--next", default=None)
        s.add_argument("--done", default=None)
        s.add_argument("--route", action="store_true", help="stall only: switch LANE/PLAYBOOK to the target tool")
    s = sp.add_parser("prompt-line"); s.add_argument("dir"); s.add_argument("--tool", default=""); s.add_argument("--no-mark", action="store_true")
    s = sp.add_parser("show"); s.add_argument("dir")
    s = sp.add_parser("resolve"); s.add_argument("dir"); s.add_argument("--note", default="")
    a = ap.parse_args(argv)
    d = Path(a.dir)
    if a.cmd in ("write", "stall"):
        h = write(d, a.frm, a.reason, a.to, a.next, a.done)
        out = {"handoff": str(d / "HANDOFF.md"), "from": h["from"], "to": h["to"], "branch": h["branch"]}
        if a.cmd == "stall" and a.route:
            out.update(route(d, h["to"]))
        print(json.dumps(out))
        return 0
    if a.cmd == "prompt-line":
        if not d.is_dir():
            return 0
        line = prompt_line(d, a.tool or tool_of(d), mark=not a.no_mark)
        if line:
            print(line)
        return 0
    if a.cmd == "show":
        h = load(d)
        print(json.dumps(h, indent=2) if h else "{}")
        return 0 if h else 1
    if a.cmd == "resolve":
        return 0 if resolve(d, a.note) else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
