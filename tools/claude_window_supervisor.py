#!/usr/bin/env python3
"""Run a Claude window: up to 3 concurrent real-backlog jobs, refill the queue,
stop launching at the window end or at 90% of the 5-hour session or the
configured weekly ceiling (state/CLAUDE_PACE_CEILING.txt, default 90), and honor STOP_LAUNCH plus the machine guard.

Does not write a MODEL file; claude.sh / claude_difficulty.py choose Sonnet or
Opus. Ordinary product PRs may be opened ready and squash-merged once CI is green, except Phantom Audio Lab. Never enables usage credits.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
Q_DEFAULT = Path(os.environ.get("AGENT_QUEUE", Path.home() / "agent-queue"))
HOME = Path.home()
SESSION_STOP_PCT = 90.0
WEEK_STOP_PCT = 90.0
CAP = 3
USAGE_EVERY_SEC = 15 * 60
# Dec 6 2026 (Rodney, lane starvation fix): cloud and gemini tickets belong to their own lanes. The window used to claim
# every ready ticket and overwrite LANE with claude, so Codex Cloud and Gemini sat at 0 (verified on T-...482372/73/74,
# staged as cloud/gemini/gemini and claimed as claude 18 s later). Revert: cp claude_window_supervisor.py.bak-20261206-lane-skip claude_window_supervisor.py
SKIP_LANES = {"screen", "browser-parallel", "cloud", "gemini"}
SKIP_NAME = (
    "-apply-", "easy-apply", "outreach-send", "ada-outreach",
    "phantom-audio-lab", "safe-ios", "safeapi", "test-sweep",
    "linear-comment", "linear-post", "linear-issue",
    "handoff-instinct", "handoff-dots",
    "hardship-",
)
ADDENDUM = """
## Claude window addendum
This job is running on LANE=claude. Split work into cloud parts and machine parts. Cloud parts run remotely: use GitHub Actions or other remote CI for full builds and full test suites. Do not start a Claude cloud/web session if it would open a browser or the desktop. Machine parts on the Mini must not freeze it: no heavy local builds, no full test suites, no large downloads, no npm ci of a whole monorepo. Run only small targeted tests locally if needed. Keep at least 10 GB free. Ordinary product PRs may be opened ready for review. Squash-merge them with gh once CI is green, except Phantom Audio Lab, Safe (rodneyg/Safe), and SafeAPI (rodneyg/SafeAPI) PRs, which must not be merged. Open a PR as a draft only when it is experimental, an onboarding or trial change, or TASK.md says not to merge. Gmail, Drive, and Stripe work are allowed when TASK.md asks, using already-connected MCP or Mini CLI credentials; never print secrets. Do not use Linear; the Task Board is the source of truth. Finish and write RESULT.md as soon as the completion criteria are met.
"""
LIMIT_RE = re.compile(
    r"(you'?ve (?:reached|hit) (?:your )?(?:usage|rate|weekly|session) limit|"
    r"(?:usage|rate|weekly|session) limit (?:reached|hit|exceeded)|"
    r"5-hour limit reached|five-hour limit reached)",
    re.I,
)


def now() -> datetime:
    return datetime.now(ET)


def stamp() -> str:
    return now().strftime("%Y-%m-%d %H:%M:%S ET")


def clean_env(queue: Path) -> dict:
    return {
        "HOME": str(HOME),
        "USER": os.environ.get("USER", "exampleowner"),
        "PATH": "/Users/exampleowner/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "TZ": "America/Detroit",
        "BROWSER": "/usr/bin/true",
        "AGENT_QUEUE": str(queue),
        "LANG": "en_US.UTF-8",
    }


def log(batch: Path, msg: str) -> None:
    with (batch / "supervisor.log").open("a", encoding="utf-8") as fh:
        fh.write(f"{stamp()}\t{msg}\n")


def append_tsv(path: Path, row: list[str], header: list[str] | None = None) -> None:
    new = not path.exists()
    with path.open("a", encoding="utf-8") as fh:
        if new and header:
            fh.write("\t".join(header) + "\n")
        fh.write("\t".join(row) + "\n")


def eligible(folder: Path, now=None) -> bool:
    if not folder.is_dir() or not folder.name.startswith("T-"):
        return False
    if (folder / "HOLD").exists() or (folder / "RESULT.md").exists():
        return False
    if (folder / "NOT_BEFORE").is_file():
        try:
            nb = (folder / "NOT_BEFORE").read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
            if nb:
                cur = now
                if cur is None:
                    env_now = os.environ.get("AQ_NOW")
                    cur = datetime.fromisoformat(env_now) if env_now else datetime.now(ET)
                if cur.tzinfo is None:
                    cur = cur.replace(tzinfo=ET)
                if nb > cur.astimezone(ET).strftime("%Y-%m-%d %H:%M"):
                    return False
        except (OSError, IndexError, ValueError):
            pass
    # Backlog-status items stay on the board but are not auto-picked (t1236u).
    if (folder / "BACKLOG").exists():
        return False
    try:
        status = (folder / "STATUS").read_text(encoding="utf-8", errors="replace").strip().splitlines()
        if status and status[0].split(":", 1)[-1].strip().lower() == "backlog":
            return False
    except OSError:
        pass
    try:
        lane = (folder / "LANE").read_text().strip().lower() or "headless"
    except OSError:
        lane = "headless"
    if lane in SKIP_LANES:
        return False
    if any(s in folder.name.lower() for s in SKIP_NAME):
        return False
    # Green-CI merges are allowed except Phantom Audio Lab (in SKIP_NAME).
    # Linear tickets stay skipped; board rows are the source of truth.
    return True


def discover(queue: Path, used: set[str]) -> list[Path]:
    ready = queue / "ready"
    if not ready.is_dir():
        return []
    found = []
    for p in sorted(ready.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if p.name in used:
            continue
        dest = HOME / p.name
        # Skip any dest that already exists. Rewriting LANE on a live folder
        # caused T-16819 to run on headless and claude at once (Nov 25).
        if dest.exists():
            used.add(p.name)
            continue
        if eligible(p):
            found.append(p)
    def _rank(folder: Path):
        try:
            import value_tier
            econ = 0 if value_tier.is_economic(folder) else 1
        except Exception:
            name = folder.name.lower()
            econ = 0 if any(k in name for k in ("econ-", "outreach", "buyer", "sponsor", "consult", "lead", "qualif")) else 1
        try:
            mtime = -folder.stat().st_mtime
        except OSError:
            mtime = 0
        # 1125-2100 PROACTIVE DISCOVERY: while Codex is held, Claude is the only AI runner, so queued
        # pipeline-ahead hunts run first; otherwise every stream stays 'hunt already open' for hours.
        hunt = 0 if "pipeline-ahead-" in folder.name else 1
        return (hunt, econ, mtime)
    found.sort(key=_rank)
    return found


def parse_usage(text: str) -> dict:
    out = {"session_pct": None, "week_pct": None, "fable_pct": None, "raw": text, "error": ""}
    m = re.search(r"Current session:\s*(\d+(?:\.\d+)?)%\s*used", text, re.I)
    if m:
        out["session_pct"] = float(m.group(1))
    m = re.search(r"Current week \(all models\):\s*(\d+(?:\.\d+)?)%\s*used", text, re.I)
    if m:
        out["week_pct"] = float(m.group(1))
    m = re.search(r"Current week \(Fable\):\s*(\d+(?:\.\d+)?)%\s*used", text, re.I)
    if m:
        out["fable_pct"] = float(m.group(1))
    return out


def snapshot_usage(queue: Path, batch: Path, label: str) -> dict:
    out_path = batch / f"usage-{label}.json"
    cmd = [
        "/usr/bin/python3", str(queue / "tools/run_with_timeout.py"),
        "--dir", str(batch), "--default-min", "1", "--lane", "claude",
        "--queue", str(queue), "--cwd", str(batch), "--stdout", str(out_path),
        "--", str(HOME / ".local/bin/claude"), "-p", "/usage",
        "--output-format", "json", "--permission-mode", "dontAsk",
        "--allowedTools", "",
    ]
    try:
        subprocess.run(cmd, env=clean_env(queue), timeout=90, check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        rec = {"session_pct": None, "week_pct": None, "fable_pct": None, "raw": "", "error": str(e)}
        (batch / f"usage-{label}.txt").write_text(json.dumps(rec, indent=2) + "\n")
        return rec
    raw = ""
    if out_path.exists():
        try:
            data = json.loads(out_path.read_text(encoding="utf-8", errors="replace"))
            raw = data.get("result") or ""
        except json.JSONDecodeError:
            raw = out_path.read_text(encoding="utf-8", errors="replace")[:8000]
    rec = parse_usage(raw)
    rec["label"] = label
    rec["at"] = stamp()
    (batch / f"usage-{label}.txt").write_text(
        f"{rec['at']} {label}\nsession={rec['session_pct']}% week={rec['week_pct']}% fable={rec['fable_pct']}%\n{raw}\n"
    )
    append_tsv(
        batch / "usage-polls.tsv",
        [rec["at"], label, str(rec["session_pct"]), str(rec["week_pct"]), str(rec["fable_pct"]), rec.get("error") or ""],
        ["at_et", "label", "session_pct", "week_pct", "fable_pct", "error"],
    )
    log(batch, f"USAGE {label} session={rec['session_pct']} week={rec['week_pct']} fable={rec['fable_pct']}")
    try:
        import claude_pacer as _pacer
        _pacer.record_usage(queue, {
            "session_pct": rec["session_pct"],
            "week_pct": rec["week_pct"],
            "session_reset": "",
            "week_reset": "",
        })
        # Re-parse reset phrases if present.
        parsed = _pacer.parse_usage_text(raw)
        if parsed.get("week_reset") or parsed.get("session_reset"):
            _pacer.record_usage(queue, parsed)
    except Exception:
        pass
    return rec


def machine_guard(queue: Path, task: Path) -> tuple[int, str]:
    r = subprocess.run(
        ["/usr/bin/python3", str(queue / "tools/claude_machine_guard.py"),
         "--queue", str(queue), "--task", str(task), "--log"],
        env=clean_env(queue), capture_output=True, text=True,
    )
    why = (r.stderr or r.stdout or "").strip()
    return r.returncode, why


def prepare(src: Path) -> Path | None:
    dest = HOME / src.name
    # If dest already exists, a runner may already be using it. Never rewrite LANE.
    if dest.exists():
        return None
    if src.exists():
        try:
            (src / "HOLD").write_text("claude-window\n")
        except OSError:
            pass
        try:
            shutil.move(str(src), str(dest))
        except OSError:
            return None
    if not dest.is_dir():
        return None
    try:
        import lane_lock
        queue = Path(src).resolve().parents[1] if (Path(src) / "TASK.md").exists() else Path.home() / "agent-queue"
        # src lives in ready/, so parents[1] is the queue root.
        if src.parent.name == "ready":
            queue = src.parent.parent
        if not lane_lock.acquire(queue, dest.name, "claude", dest):
            return None
    except Exception:
        pass
    (dest / "LANE").write_text("claude\n")
    # Do not write DRAFT_PR: the draft-only rule was Claude policy, not a technical limit.
    # Do not write MODEL: claude.sh scores difficulty and defaults to Sonnet.
    if (dest / "MODEL").exists() and (dest / "MODEL").read_text().strip() and not (dest / "EXPLICIT_MODEL").exists():
        # A leftover heuristic MODEL from an older supervisor is not an explicit
        # ticket flag. Rename it so the scorer does not treat it as MODEL=opus.
        try:
            (dest / "MODEL").replace(dest / "MODEL.auto-old")
        except OSError:
            pass
    task = dest / "TASK.md"
    try:
        existing = task.read_text(encoding="utf-8", errors="replace") if task.exists() else ""
        if "Claude window addendum" not in existing and "Claude batch-1 addendum" not in existing:
            with task.open("a", encoding="utf-8") as fh:
                fh.write(ADDENDUM)
    except OSError:
        pass
    return dest


def pid_live(pid: int) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _drop_own_hold(dest: Path) -> None:
    """PM-075 (Nov 25 2026): prepare() writes HOLD=claude-window as a move lock. policy.check treats any HOLD as
    'task has HOLD', so every launch after 20:33 ET refused its own lock marker. Remove only our own marker."""
    hold = Path(dest) / "HOLD"
    try:
        if hold.is_file() and hold.read_text(errors="replace").strip() == "claude-window":
            hold.unlink()
    except OSError:
        pass


def unprepare(queue: Path, dest: Path, name: str) -> bool:
    """PM-075: a refused launch (throttle, policy, PAUSED) used to leave the folder in ~ with HOLD, outside ready/,
    so nothing ever launched it and batch_report showed MISSING. Put it back in ready/ untouched by a runner."""
    dest = Path(dest)
    src = Path(queue) / "ready" / name
    if not dest.is_dir() or src.exists():
        return False
    if any((dest / f).exists() for f in ("RESULT.md", "claude.log", "codex.log", "RUN_STARTED")):
        return False
    _drop_own_hold(dest)
    try:
        shutil.move(str(dest), str(src))
    except OSError:
        return False
    try:
        import lane_lock
        lane_lock.release(Path(queue), name, "claude")
    except Exception:
        pass
    return True


def launch(queue: Path, batch: Path, dest: Path, name: str) -> dict | None:
    _drop_own_hold(dest)
    code, why = machine_guard(queue, dest)
    if code == 3:
        append_tsv(batch / "throttle.tsv", [stamp(), name, why], ["at_et", "task", "reason"])
        log(batch, f"THROTTLE {name}: {why}")
        if unprepare(queue, dest, name):
            log(batch, f"RETURNED {name} to ready/ after throttle")
        return None
    try:  # Rodney t1392u: one shared policy entry point for every launch path, not only dispatch_pass
        import sys as _sys
        _sys.path.insert(0, str(Path(__file__).resolve().parent))
        import policy
        pd = policy.check({"kind": "launch", "queue": str(queue), "task_dir": str(dest), "manual": True,
                           "caller": "claude_window_supervisor"})
        if not pd.allowed:
            append_tsv(batch / "throttle.tsv", [stamp(), name, f"policy {pd.verdict}: {pd.reason}"], ["at_et", "task", "reason"])
            log(batch, f"POLICY-HOLD {name}: {pd.reason}")
            if unprepare(queue, dest, name):
                log(batch, f"RETURNED {name} to ready/ after policy hold")
            return None
    except Exception:  # noqa: BLE001 - machine_guard above still ran
        pass
    start = stamp()
    log(batch, f"START {name} dest={dest}")
    out = batch / "logs" / f"{name}.out"
    out.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        ["/bin/bash", str(queue / "claude.sh"), str(dest)],
        env=clean_env(queue),
        stdout=out.open("w"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
        cwd=str(dest),
    )
    state = {
        "name": name, "dest": str(dest), "start": start, "pid": proc.pid, "adopted": False,
    }
    (batch / "pids").mkdir(exist_ok=True)
    (batch / "pids" / f"{name}.pid").write_text(str(proc.pid) + "\n")
    (batch / "pids" / f"{name}.json").write_text(json.dumps(state) + "\n")
    state["_proc"] = proc
    return state


def finish_job(batch: Path, state: dict, rc: int | None) -> None:
    dest = Path(state["dest"])
    end = stamp()
    status, verify, cost, pr, model = "UNKNOWN", "", "", "", ""
    result = dest / "RESULT.md"
    if result.exists() and result.stat().st_size:
        first = result.read_text(errors="replace").splitlines()[:1]
        status = (first[0] if first else "").replace("STATUS: ", "").strip() or "UNKNOWN"
        m = re.search(r"https://github.com/[^ \]\)]+/pull/\d+", result.read_text(errors="replace"))
        if m:
            pr = m.group(0)
    vout = dest / "VERIFY_OUT.md"
    if vout.exists() and vout.stat().st_size:
        verify = vout.read_text(errors="replace").splitlines()[0]
    diff = dest / "claude-difficulty.json"
    if diff.exists():
        try:
            model = str(json.loads(diff.read_text()).get("model") or "")
        except (json.JSONDecodeError, OSError):
            model = ""
    if (dest / "RETRIED_OPUS").exists():
        model = "opus"
    clog = dest / "claude.log"
    if clog.exists() and clog.stat().st_size:
        try:
            data = json.loads(clog.read_text(encoding="utf-8", errors="replace"))
            if data.get("total_cost_usd") is not None:
                cost = f"{float(data['total_cost_usd']):.6f}"
        except (json.JSONDecodeError, TypeError, ValueError):
            pass
    blob = ""
    for n in ("claude.log", "claude-continue.log", "claude-opus-retry.log", "verify.log"):
        fp = dest / n
        if fp.exists():
            blob += fp.read_text(errors="replace")[-20000:]
    if LIMIT_RE.search(blob):
        with (batch / "limit-hits.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{end}\t{state['name']}\tHIT\n")
        log(batch, f"LIMIT HIT in {state['name']}")
    append_tsv(
        batch / "jobs.tsv",
        [state["name"], model, state["dest"], state["start"], end, status, verify, cost, pr, f"rc={rc}"],
        ["task", "model", "src", "start_et", "end_et", "status", "verify", "cost_usd", "pr", "notes"],
    )
    log(batch, f"END {state['name']} status={status} verify={verify} cost={cost} pr={pr} model={model}")


def live(batch: Path, procs: dict) -> dict:
    alive = {}
    for name, state in list(procs.items()):
        proc = state.get("_proc")
        if proc is not None:
            rc = proc.poll()
            if rc is None:
                alive[name] = state
            else:
                finish_job(batch, state, rc)
            continue
        pid = int(state.get("pid") or 0)
        if pid_live(pid):
            alive[name] = state
        else:
            finish_job(batch, state, None)
    return alive


def adopt(batch: Path, used: set[str]) -> dict:
    procs = {}
    pdir = batch / "pids"
    if not pdir.is_dir():
        return procs
    for meta in pdir.glob("*.json"):
        try:
            state = json.loads(meta.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        name = state.get("name") or meta.stem
        if name in used:
            continue
        pid = int(state.get("pid") or 0)
        if pid_live(pid):
            state["adopted"] = True
            state["_proc"] = None
            procs[name] = state
            used.add(name)
    return procs


def load_used(batch: Path) -> set[str]:
    used: set[str] = set()
    if (batch / "jobs.tsv").exists():
        for line in (batch / "jobs.tsv").read_text().splitlines()[1:]:
            if line.strip():
                used.add(line.split("\t", 1)[0])
    return used


def week_stop_pct(queue: Path | None = None) -> float:
    """Weekly launch-stop line. Honors the persisted ceiling; default 90. Never enables credits."""
    if queue is None:
        return WEEK_STOP_PCT
    try:
        import claude_quota as _cq
        return float(_cq._pace_ceiling(Path(queue)))
    except Exception:
        return WEEK_STOP_PCT


def should_stop(batch: Path, stop_launch: datetime, usage: dict, queue: Path | None = None) -> str:
    if (batch / "STOP_LAUNCH").exists():
        why = (batch / "STOP_LAUNCH").read_text(errors="replace").strip() or "STOP_LAUNCH"
        return f"STOP_LAUNCH: {why}"
    if now() >= stop_launch:
        return f"time: reached {stop_launch.strftime('%Y-%m-%d %H:%M')} ET"
    sp, wp = usage.get("session_pct"), usage.get("week_pct")
    if sp is not None and sp >= SESSION_STOP_PCT:
        return f"session limit headroom: session {sp}% >= {SESSION_STOP_PCT}%"
    stop = week_stop_pct(queue)
    if wp is not None and wp >= stop:
        return f"weekly ceiling: week {wp}% >= {stop}%"
    return ""


def write_report(batch: Path, started: str, stop_reason: str, usage_start: dict, usage_end: dict) -> None:
    jobs = []
    if (batch / "jobs.tsv").exists():
        lines = (batch / "jobs.tsv").read_text().splitlines()
        header = lines[0].split("\t") if lines else []
        for line in lines[1:]:
            if line.strip():
                jobs.append(dict(zip(header, line.split("\t"))))
    launched = len({*(jobs and [j.get("task") for j in jobs]), *list((batch / "pids").glob("*.json"))})
    # Prefer unique names from tsv
    names = [j.get("task") for j in jobs]
    completed = len(jobs)
    by_status: dict[str, int] = {}
    by_model: dict[str, int] = {}
    prs = []
    verify_pass = 0
    blocked = failed = 0
    for j in jobs:
        st = (j.get("status") or "").upper()
        by_status[st] = by_status.get(st, 0) + 1
        md = (j.get("model") or "unknown") or "unknown"
        by_model[md] = by_model.get(md, 0) + 1
        if (j.get("verify") or "").upper().startswith("PASS"):
            verify_pass += 1
        if st == "BLOCKED":
            blocked += 1
        if st == "FAILED":
            failed += 1
        if j.get("pr"):
            prs.append(j["pr"])
    throttles = []
    if (batch / "throttle.tsv").exists():
        throttles = (batch / "throttle.tsv").read_text().splitlines()[1:]
    body = [
        f"# Claude window report",
        f"",
        f"- start_et: {started}",
        f"- stop_launch_et: {stamp()}",
        f"- stop_reason: {stop_reason}",
        f"- session_pct_start: {usage_start.get('session_pct')}  week_pct_start: {usage_start.get('week_pct')}",
        f"- session_pct_end: {usage_end.get('session_pct')}  week_pct_end: {usage_end.get('week_pct')}",
        f"- jobs in tsv (completed): {completed}",
        f"- VERIFY PASS: {verify_pass}  BLOCKED: {blocked}  FAILED: {failed}",
        f"- by status: {by_status}",
        f"- by model: {by_model}",
        f"- draft PRs: {', '.join(prs) if prs else 'none'}",
        f"- throttle events: {len(throttles)}",
        f"",
    ]
    (batch / "REPORT.md").write_text("\n".join(body) + "\n")
    (batch / "STOP.txt").write_text(
        f"start_et={started}\nstop_launch_et={stamp()}\nstop_reason={stop_reason}\n"
        f"session_pct_end={usage_end.get('session_pct')}\nweek_pct_end={usage_end.get('week_pct')}\n"
        f"completed={completed}\nverify_pass={verify_pass}\nblocked={blocked}\nfailed={failed}\n"
    )


def register_window(queue: Path, batch: Path) -> None:
    pid_path = queue / "state" / "CLAUDE_WINDOW.pid"
    meta_path = queue / "state" / "CLAUDE_WINDOW.json"
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(str(os.getpid()) + "\n")
    meta_path.write_text(json.dumps({
        "pid": os.getpid(),
        "batch": str(batch),
        "started_et": stamp(),
    }, indent=2) + "\n")


def unregister_window(queue: Path) -> None:
    pid_path = queue / "state" / "CLAUDE_WINDOW.pid"
    try:
        if pid_path.is_file() and pid_path.read_text().strip() == str(os.getpid()):
            pid_path.unlink()
    except OSError:
        pass


def parse_stop(text: str) -> datetime:
    text = text.strip().replace(" ET", "")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=ET)
        except ValueError:
            continue
    raise SystemExit(f"bad --stop-launch: {text}")


def run(queue: Path, batch: Path, stop_launch: datetime, cap: int | None = None) -> int:
    batch.mkdir(parents=True, exist_ok=True)
    (batch / "logs").mkdir(exist_ok=True)
    (batch / "pids").mkdir(exist_ok=True)
    register_window(queue, batch)
    log(batch, f"window supervisor starting pid={os.getpid()} stop={stop_launch.strftime('%Y-%m-%d %H:%M')} ET cap={cap}")
    usage_start = snapshot_usage(queue, batch, "start") if not (batch / "START.txt").exists() else {}
    if (batch / "START.txt").exists() and not usage_start:
        # Keep the original start snapshot on a restart/adopt.
        pass
    started = stamp()
    if not (batch / "START.txt").exists():
        (batch / "START.txt").write_text(
            f"start_et={started}\n"
            f"session_pct_start={usage_start.get('session_pct')}\n"
            f"week_pct_start={usage_start.get('week_pct')}\n"
            f"fable_pct_start={usage_start.get('fable_pct')}\n"
            f"stop_launch_planned={stop_launch.strftime('%Y-%m-%d %H:%M:00 ET')}\n"
            f"session_stop_pct={SESSION_STOP_PCT}\n"
            f"week_stop_pct={week_stop_pct(queue)}\n"
            f"cap={cap}\n"
        )
    else:
        # Preserve original start; still record a restart line.
        started_line = ""
        for line in (batch / "START.txt").read_text().splitlines():
            if line.startswith("start_et="):
                started_line = line.split("=", 1)[1]
                break
        if started_line:
            started = started_line
        log(batch, f"adopt/restart; original start {started}")
        if not usage_start:
            # Parse from START.txt
            usage_start = {}
            for line in (batch / "START.txt").read_text().splitlines():
                if line.startswith("session_pct_start="):
                    try:
                        usage_start["session_pct"] = float(line.split("=", 1)[1])
                    except ValueError:
                        pass
                if line.startswith("week_pct_start="):
                    try:
                        usage_start["week_pct"] = float(line.split("=", 1)[1])
                    except ValueError:
                        pass

    used = load_used(batch)
    procs = adopt(batch, used)
    if procs:
        log(batch, f"adopted live jobs: {list(procs)}")
    last_usage = time.time()
    current_usage = usage_start or {"session_pct": None, "week_pct": None}
    stop_reason = ""

    try:
        while True:
            procs = live(batch, procs)
            stop_reason = should_stop(batch, stop_launch, current_usage, queue=queue)
            if stop_reason:
                log(batch, f"stop launching: {stop_reason}; live={len(procs)}")
                break
            if time.time() - last_usage >= USAGE_EVERY_SEC:
                current_usage = snapshot_usage(queue, batch, "poll")
                last_usage = time.time()
                stop_reason = should_stop(batch, stop_launch, current_usage, queue=queue)
                if stop_reason:
                    log(batch, f"stop launching after usage poll: {stop_reason}")
                    break
            try:
                import claude_machine_guard as _cmg
                eff_cap = int(_cmg.effective_cap(queue)) if cap is None else min(cap, int(_cmg.effective_cap(queue)))
            except Exception:
                eff_cap = cap or CAP
            if len(procs) < eff_cap:
                pool = discover(queue, used)
                launched = 0
                for src in pool:
                    if len(procs) >= eff_cap or should_stop(batch, stop_launch, current_usage, queue=queue):
                        break
                    dest = prepare(src)
                    used.add(src.name)
                    if dest is None:
                        continue
                    state = launch(queue, batch, dest, src.name)
                    if state is None:
                        used.discard(src.name)
                        time.sleep(15)
                        break
                    procs[src.name] = state
                    launched += 1
                if launched == 0:
                    time.sleep(8 if procs else 20)
                    continue
            time.sleep(8)

        log(batch, "waiting for in-flight jobs")
        deadline = time.time() + 40 * 60
        while procs and time.time() < deadline:
            procs = live(batch, procs)
            if time.time() - last_usage >= USAGE_EVERY_SEC:
                current_usage = snapshot_usage(queue, batch, "inflight")
                last_usage = time.time()
            time.sleep(10)
        if procs:
            log(batch, f"still live after wait: {list(procs)}")
        usage_end = snapshot_usage(queue, batch, "end")
        write_report(batch, started, stop_reason or "complete", usage_start, usage_end)
        log(batch, "window supervisor finished")
        return 0
    finally:
        unregister_window(queue)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Claude scheduled window supervisor")
    ap.add_argument("--queue", default=str(Q_DEFAULT))
    ap.add_argument("--batch", required=True)
    ap.add_argument("--stop-launch", required=True, help="YYYY-MM-DD HH:MM in America/Detroit")
    ap.add_argument("--reason", default="")
    ap.add_argument("--cap", type=int, default=None)  # PM-075: None = CLAUDE_CAP file via claude_machine_guard
    args = ap.parse_args(argv)
    queue = Path(args.queue)
    batch = Path(args.batch)
    stop = parse_stop(args.stop_launch)
    return run(queue, batch, stop, cap=args.cap)


if __name__ == "__main__":
    raise SystemExit(main())
