#!/usr/bin/env python3
"""Hard timeout watchdog for Mini queue jobs (Rodney t775u, Nov 19 2026).

macOS has no GNU timeout(1). This starts the job in its own process group,
waits until the limit, then SIGTERM, waits 20 seconds, then SIGKILL.

Usage:
  run_with_timeout.py --dir DIR --default-min N [--lane LANE] [--queue QUEUE]
                      [--cwd DIR] [--stdout FILE] -- cmd [args...]
  run_with_timeout.py --sweep [--queue QUEUE]

A one-line TIMEOUT_MIN file in the task folder overrides --default-min, capped
at 180. Exit 124 on timeout; otherwise the job's exit code.

Never signals Google Chrome.app, tmux, Terminal, WindowServer, or launchd.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import fcntl
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

CAP_MIN = 180
TERM_GRACE_SEC = 20
TIMEOUT_EXIT = 124
ET = "America/Detroit"

PROTECTED_RE = re.compile(
    r"Google Chrome\.app|Google Chrome Helper|/Applications/Google Chrome|"
    r"(^|[ /])tmux([ :]|$)|Terminal\.app|/Applications/Utilities/Terminal|"
    r"WindowServer|loginwindow|(^|[ /])launchd$|ChatGPT\.app/Contents/MacOS/ChatGPT",
    re.I,
)

ID_RE = re.compile(r"(T-\d+|LI-\d+-\d+|OS-\d+|SAF-\d+|[A-Z]{2,8}-\d+)")

LANE_DEFAULTS = {
    "screen": 30,
    "headless": 60,
    "cloud": 60,
    "browser-parallel": 20,
}


def et_now(ts=None):
    if sys.version_info >= (3, 9):
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(ET)
        when = dt.datetime.fromtimestamp(ts if ts is not None else time.time(), tz)
    else:
        when = dt.datetime.fromtimestamp(ts if ts is not None else time.time()).astimezone()
    return when.strftime("%Y-%m-%d %H:%M:%S ET")


def et_iso(ts=None):
    if sys.version_info >= (3, 9):
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(ET)
        when = dt.datetime.fromtimestamp(ts if ts is not None else time.time(), tz)
    else:
        when = dt.datetime.fromtimestamp(ts if ts is not None else time.time()).astimezone()
    return when.isoformat(timespec="seconds")


def queue_path(arg=None):
    raw = arg or os.environ.get("AGENT_QUEUE") or str(Path.home() / "agent-queue")
    return Path(raw).expanduser().resolve()


def task_id(directory: Path) -> str:
    name = directory.name
    m = ID_RE.match(name)
    return m.group(1) if m else name


def read_timeout_min(directory: Path, default_min: int) -> int:
    val = default_min
    path = directory / "TIMEOUT_MIN"
    if path.is_file():
        try:
            line = path.read_text(errors="replace").splitlines()[0].strip()
            parsed = int(line)
            if parsed >= 1:
                val = parsed
        except (IndexError, ValueError, OSError):
            val = default_min
    if val < 1:
        val = default_min if default_min >= 1 else 1
    if val > CAP_MIN:
        val = CAP_MIN
    return val


def last_status_line(directory: Path) -> str:
    names = (
        "CHECKPOINT.md",
        "checkpoint.md",
        "CHECKPOINT",
        "checkpoint",
        "STATUS.md",
        "STATUS",
        "status.md",
        "RESULT.md",
    )
    best = ""
    best_mtime = -1.0
    result_status = ""
    seen = set()
    for name in names:
        path = directory / name
        try:
            st = path.stat()
        except OSError:
            continue
        if not path.is_file():
            continue
        # macOS is case-insensitive; keep the first (preferred) spelling of the same file.
        inode = (st.st_dev, st.st_ino)
        if inode in seen:
            continue
        seen.add(inode)
        try:
            lines = [ln.strip() for ln in path.read_text(errors="replace").splitlines() if ln.strip()]
            mtime = st.st_mtime
        except OSError:
            continue
        if not lines:
            continue
        if name == "RESULT.md":
            result_status = lines[0]
        if mtime >= best_mtime:
            best_mtime = mtime
            snippet = lines[-1]
            if len(snippet) > 400:
                snippet = snippet[:400] + "..."
            best = f"{name}: {snippet}"
    if result_status and "RESULT.md:" not in best:
        extra = result_status
        if len(extra) > 200:
            extra = extra[:200] + "..."
        best = (best + " | " if best else "") + f"RESULT.md first line: {extra}"
    return best or "(none)"


def append_locked_line(path: Path, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.touch()
    with path.open("a", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        handle.write(line if line.endswith("\n") else line + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def append_locked_tsv(path: Path, fields) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.touch()
    with path.open("a", newline="", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        csv.writer(handle, delimiter="\t", lineterminator="\n").writerow(fields)
        handle.flush()
        os.fsync(handle.fileno())


def write_timeout_md(directory: Path, start_ts: float, limit_min: int, lane: str, extra="") -> Path:
    path = directory / "TIMEOUT.md"
    last = last_status_line(directory)
    body = (
        f"# Timeout\n\n"
        f"- Task: {directory.name}\n"
        f"- Lane: {lane or unknown}\n"
        f"- Start: {et_now(start_ts)}\n"
        f"- Limit: {limit_min} minutes\n"
        f"- Timed out: {et_now()}\n"
        f"- Last STATUS/checkpoint: {last}\n"
    )
    if extra:
        body += f"- Notes: {extra}\n"
    body += (
        "\nThe wrapper sent SIGTERM to the process group, waited 20 seconds, "
        "then SIGKILL if needed.\n"
        "The verifier still decides the result. If verified evidence already "
        "exists, the check may mark this task done.\n"
    )
    path.write_text(body, encoding="utf-8")
    return path


def log_timeout(queue: Path, directory: Path, start_ts: float, limit_min: int, lane: str) -> None:
    ident = task_id(directory)
    last = last_status_line(directory).replace("\t", " ").replace("\n", " ")
    detail = (
        f"lane={lane or unknown} limit={limit_min}m "
        f"start={et_now(start_ts)} last_status={last}"
    )
    append_locked_line(
        queue / "events.log",
        f"{et_now()}\t{ident}\ttimeout\t{detail}",
    )
    seconds = int(max(0, time.time() - start_ts))
    append_locked_tsv(
        queue / "dispatch" / "outcomes.tsv",
        [ident, et_iso(start_ts), et_iso(), "timeout", "wrapper", seconds, "timeout"],
    )


def list_processes():
    result = subprocess.run(
        ["ps", "-axo", "pid=,ppid=,pgid=,command="],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    rows = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 3)
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
            pgid = int(parts[2])
        except ValueError:
            continue
        cmd = parts[3] if len(parts) > 3 else ""
        rows.append((pid, ppid, pgid, cmd))
    return rows


def descendants(root_pid: int, rows=None):
    rows = rows or list_processes()
    children = {}
    for pid, ppid, pgid, cmd in rows:
        children.setdefault(ppid, []).append((pid, pgid, cmd))
    found = {}
    stack = [root_pid]
    # include the root itself
    for pid, ppid, pgid, cmd in rows:
        if pid == root_pid:
            found[pid] = (pgid, cmd)
    while stack:
        current = stack.pop()
        for pid, pgid, cmd in children.get(current, []):
            if pid not in found:
                found[pid] = (pgid, cmd)
                stack.append(pid)
    return found


def is_protected(cmd: str, pid: int) -> bool:
    if pid <= 1:
        return True
    return bool(PROTECTED_RE.search(cmd or ""))


def signal_tree(root_pid: int, sig: int) -> list:
    """Signal root and descendants, skipping protected processes. Returns pids signaled."""
    signaled = []
    tree = descendants(root_pid)
    # Also try the process group of the root, but only pids already in the tree
    # plus any same-pgid descendants we already collected.
    for pid, (pgid, cmd) in tree.items():
        if is_protected(cmd, pid):
            continue
        try:
            os.kill(pid, sig)
            signaled.append(pid)
        except ProcessLookupError:
            continue
        except PermissionError:
            continue
    return signaled


def signal_group(pgid: int, sig: int) -> None:
    if pgid <= 1:
        return
    # Per-pid in the group so we can skip protected processes.
    for pid, ppid, g, cmd in list_processes():
        if g != pgid:
            continue
        if is_protected(cmd, pid):
            continue
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            continue


def pid_alive(pid: int) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def process_start_ts(pid: int):
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "lstart="],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    text = result.stdout.strip()
    if not text:
        return None
    for fmt in ("%a %b %d %H:%M:%S %Y", "%a %b %d %H:%M:%S %Z %Y"):
        try:
            return dt.datetime.strptime(text, fmt).timestamp()
        except ValueError:
            pass
    # lstart is like "Thu Nov 19 18:03:27 2026" (no TZ)
    try:
        return dt.datetime.strptime(" ".join(text.split()), "%a %b %d %H:%M:%S %Y").timestamp()
    except ValueError:
        return None


def parse_log_start(log_path: Path, needle: str):
    """Return timestamp of the last log line that contains needle."""
    if not log_path.is_file():
        return None
    last = None
    try:
        lines = log_path.read_text(errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        if needle not in line:
            continue
        # "Thu Nov 19 18:17:16 EST 2026 start PATH"
        parts = line.split()
        if len(parts) < 6:
            continue
        try:
            parsed = dt.datetime.strptime(
                f"{parts[0]} {parts[1]} {parts[2]} {parts[3]} {parts[5]}",
                "%a %b %d %H:%M:%S %Y",
            )
            last = parsed.timestamp()
        except ValueError:
            continue
    return last


def stop_job(root_pid: int, pgid=None, kill_after=None) -> None:
    grace = TERM_GRACE_SEC if kill_after is None else max(0.1, float(kill_after))
    if pgid and pgid > 1:
        signal_group(pgid, signal.SIGTERM)
    signal_tree(root_pid, signal.SIGTERM)
    deadline = time.time() + grace
    while time.time() < deadline:
        tree = descendants(root_pid)
        alive = [
            pid for pid, (g, cmd) in tree.items()
            if not is_protected(cmd, pid) and pid_alive(pid)
        ]
        if not alive and not pid_alive(root_pid):
            return
        # root may already be gone while a child remains
        if not alive:
            return
        time.sleep(0.5)
    if pgid and pgid > 1:
        signal_group(pgid, signal.SIGKILL)
    signal_tree(root_pid, signal.SIGKILL)
    # last try: if root still exists and is not protected
    if pid_alive(root_pid):
        # check command
        tree = descendants(root_pid)
        info = tree.get(root_pid)
        if not info or not is_protected(info[1], root_pid):
            try:
                os.kill(root_pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass


_DESKTOP_GUARD_MOD = None


def _desktop_guard():
    """Load desktop_guard.py from this tools/ directory, not a shadowed sys.path entry."""
    global _DESKTOP_GUARD_MOD
    if _DESKTOP_GUARD_MOD is not None:
        return _DESKTOP_GUARD_MOD
    import importlib.util
    path = Path(__file__).resolve().parent / "desktop_guard.py"
    spec = importlib.util.spec_from_file_location("desktop_guard_timeout", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _DESKTOP_GUARD_MOD = mod
    return mod


# t1581u: Rodney's Pause and Stop buttons in the Do What You Want app write CONTROL_PAUSE or
# CONTROL_STOP into the task folder. The screen runner honours them like a desktop yield:
# stop agent input, then park (pause, with HOLD so it does not relaunch) or end (stop).
UI_CONTROL_FILES = (("CONTROL_STOP", "stop"), ("CONTROL_PAUSE", "pause"))


def ui_control_request(directory):
    """Return 'stop', 'pause' or None for a pending app control file."""
    d = Path(directory)
    for name, kind in UI_CONTROL_FILES:
        if (d / name).is_file():
            return kind
    return None


STOP_ACTORS = {"rodney": "Rodney", "test-harness": "the DWYW test harness (not Rodney)"}


def stop_actor(directory) -> str:
    """t1597: who pressed Stop, from the by= line the app writes into CONTROL_STOP. Default Rodney."""
    try:
        for line in (Path(directory) / "CONTROL_STOP").read_text(encoding="utf-8").splitlines():
            if line.startswith("by="):
                return STOP_ACTORS.get(line[3:].strip().lower(), "Rodney")
    except OSError:
        pass
    return "Rodney"


def apply_ui_control(directory, kind) -> None:
    """Write the markers that make dispatch park (pause) or close (stop) the ticket. Never raises."""
    d = Path(directory)
    stamp = et_now()[:16]
    try:
        if kind == "pause":
            try:
                _desktop_guard().write_yield_marker(d, reason="rodney_pause")
            except Exception:
                (d / "YIELD.md").write_text("yielded reason=rodney_pause\ndo_not_fail=1\nresume=rodney_resume\n", encoding="utf-8")
            if not (d / "HOLD").exists():
                (d / "HOLD").write_text(f"Paused by Rodney from the Do What You Want app at {stamp} ET.\n", encoding="utf-8")
            (d / "CONTROL_PAUSE").replace(d / "CONTROL_PAUSE.done")
        elif kind == "stop":
            who = stop_actor(d)
            for name, text in (("STOPPED.md", f"Stopped by {who} from the Do What You Want app at {stamp} ET.\n"),
                               ("NO_RETRY", f"Stopped by {who}.\n"), ("HOLD", f"Stopped by {who} at {stamp} ET.\n")):
                if not (d / name).exists():
                    (d / name).write_text(text, encoding="utf-8")
            res = d / "RESULT.md"
            if res.is_file():
                res.replace(d / "RESULT.before-stop.md")
            res.write_text(f"STATUS: BLOCKED\n\n## Summary\nStopped by {who} from the Do What You Want app at "
                           f"{stamp} ET before the task finished. The runner stopped agent input.\n\n"
                           "## How we verified\n- STOPPED.md in this folder\n", encoding="utf-8")
            (d / "CONTROL_STOP").replace(d / "CONTROL_STOP.done")
    except OSError:
        pass


# t1581u round 2: exclusive screen ownership for Do What You Want GUI tasks.
# dwyw_focus_app.py writes .focus_expect (the app the task is driving) once that app is verified
# frontmost with a usable window. While the file exists, the screen runner checks the frontmost app
# every second. On an unexpected change it freezes the job's whole process tree (SIGSTOP, so no
# more synthetic input), re-activates the expected app, re-verifies, and resumes (SIGCONT). If the
# app cannot be brought back, or focus is stolen more than FOCUS_MAX_RECOVER times, the job is
# stopped with STATUS: BLOCKED and NO_RETRY. Every step is logged to FOCUS_GUARD.log.
FOCUS_EXPECT = ".focus_expect"
FOCUS_MAX_RECOVER = 3


def front_app_name():
    """Name of the frontmost app via lsappinfo (no AppleScript, no input). '' if unknown."""
    try:
        asn = subprocess.run(["/usr/bin/lsappinfo", "front"], capture_output=True, text=True, timeout=3).stdout.strip()
        if not asn:
            return ""
        out = subprocess.run(["/usr/bin/lsappinfo", "info", "-only", "name", asn],
                             capture_output=True, text=True, timeout=3).stdout
        m = re.search(r'"([^"]+)"', out)
        return m.group(1) if m else ""
    except (OSError, subprocess.SubprocessError):
        return ""


CONTROL_POLL_SEC = 0.1   # t1597: how often the screen lane looks for CONTROL_STOP / CONTROL_PAUSE
HEAVY_CHECK_SEC = 1.0    # focus guard, desktop-yield poll and tree cache keep their 1 s cadence


def cached_tree(root_pid) -> list:
    """Non-protected pids in the job tree (root first). Refreshed once a second for fast_freeze. Never raises."""
    try:
        tree = descendants(root_pid)
        return [root_pid] + [pid for pid, (g, cmd) in tree.items() if pid != root_pid and not is_protected(cmd, pid)]
    except Exception:
        return [root_pid]


def fast_freeze(pids) -> list:
    """SIGSTOP pids already known to be in the job tree, with no ps call (microseconds)."""
    done = []
    for pid in pids or []:
        try:
            os.kill(pid, signal.SIGSTOP)
            done.append(pid)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    return done


def freeze_tree(root_pid, pgid=None, sig=signal.SIGSTOP) -> list:
    """Freeze (SIGSTOP) or thaw (SIGCONT) the job's group and tree. Returns pids signaled. Never raises."""
    pids = []
    try:
        if pgid and pgid > 1:
            signal_group(pgid, sig)
        pids = signal_tree(root_pid, sig)
    except Exception:
        pass
    return pids


def kill_frozen(pids) -> list:
    """t1581u r7: SIGKILL every pid frozen at Stop. On Nov 27 12:37 a dwyw node child (own pgid) was frozen,
    then reparented to launchd when codex died, so the descendant-based kill pass missed it and it sat
    stopped (a later SIGCONT would have resumed typing). Returns pids still alive afterwards."""
    for pid in pids or []:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    time.sleep(0.2)
    return [p for p in (pids or []) if pid_alive(p)]


def _refocus(directory, app) -> bool:
    helper = Path(__file__).resolve().parent / "dwyw_focus_app.py"
    try:
        r = subprocess.run(["/usr/bin/python3", str(helper), app, "--dir", str(directory)],
                           capture_output=True, text=True, timeout=40)
        return r.returncode == 0 and "FRONTMOST_OK" in r.stdout
    except (OSError, subprocess.SubprocessError):
        return False


class FocusGuard:
    def __init__(self, directory, front=front_app_name, refocus=_refocus, sleep=time.sleep):
        self.d = Path(directory)
        self.front = front
        self.refocus = refocus
        self.sleep = sleep
        self.recovered = 0

    def log(self, text):
        try:
            with open(self.d / "FOCUS_GUARD.log", "a", encoding="utf-8") as fh:
                fh.write(f"{et_now()} {text}\n")
        except OSError:
            pass

    def expected(self):
        try:
            return (self.d / FOCUS_EXPECT).read_text(encoding="utf-8").strip().splitlines()[0]
        except (OSError, IndexError):
            return ""

    def check(self, freeze, thaw):
        """Return None when fine, 'recovered', or 'stop:<reason>'."""
        want = self.expected()
        if not want:
            return None
        got = self.front()
        if not got or got == want:
            return None
        freeze()
        self.log(f"focus-lost expected={want} front={got}; agent input frozen")
        self.sleep(0.5)
        again = self.front()
        if again == want:
            thaw()
            self.log("focus-transient; resumed")
            return "recovered"
        if self.recovered >= FOCUS_MAX_RECOVER:
            self.log(f"focus-stop: stolen {self.recovered + 1} times")
            return f"stop:focus kept moving away from {want} (last to {again or got})"
        expect_snapshot = self.expected()
        ok = self.refocus(self.d, want)
        if ok and self.expected() == "":
            ok = False
        if ok:
            self.recovered += 1
            thaw()
            self.log(f"focus-recovered #{self.recovered} {want} frontmost again; resumed")
            return "recovered"
        try:
            if expect_snapshot:
                (self.d / FOCUS_EXPECT).write_text(expect_snapshot + "\n", encoding="utf-8")
        except OSError:
            pass
        self.log(f"focus-stop: could not bring {want} back (front={again or got})")
        return f"stop:could not bring {want} back to the front (front app {again or got})"


def stop_for_focus(directory, reason) -> None:
    """End the ticket like Rodney's Stop, with the focus reason. Never raises."""
    d = Path(directory)
    stamp = et_now()[:16]
    try:
        (d / "NO_RETRY").write_text(f"Stopped by focus guard: {reason}\n", encoding="utf-8")
        res = d / "RESULT.md"
        if res.is_file():
            res.replace(d / "RESULT.before-stop.md")
        res.write_text("STATUS: BLOCKED\n\n## Summary\nThe screen runner stopped agent input at "
                       f"{stamp} ET because {reason}. No further input was sent.\n\n"
                       "## How we verified\n- FOCUS_GUARD.log in this folder\n", encoding="utf-8")
    except OSError:
        pass


DWYW_AUDIT = Path.home() / ".dwyw" / "audit.jsonl"


def _stamp_dwyw_input(directory, dg, audit=None, now=None) -> bool:
    """t1581u r5: dwyw posts synthetic keys/clicks through a short-lived dwyw-macos-helper that the 1 s
    process poll often misses, so its own typing read as Rodney's input (hid_idle 0.2 s) and yielded
    T-...512284 and T-...512356 mid-task. dwyw appends ~/.dwyw/audit.jsonl right after every action, so a
    fresh audit write means the latest HID event was the agent's: stamp it as agent input."""
    audit = audit or (Path.home() / ".dwyw" / "audit.jsonl")
    try:
        mtime = audit.stat().st_mtime
    except OSError:
        return False
    now = time.time() if now is None else now
    if 0 <= now - mtime <= 3.0:
        try:
            dg.note_agent_input(directory, now=mtime)
            return True
        except Exception:
            return False
    return False


def _poll_screen_yield(directory, prev_hid, last_decision, pgid):
    """Return (decision, hid, last_decision). Never raises into the wait loop."""
    try:
        dg = _desktop_guard()
        _stamp_dwyw_input(directory, dg)
        decision, hid = dg.poll_yield(
            directory, prev_hid, last_decision=last_decision, pgid=pgid
        )
        return decision, hid, decision
    except Exception:
        return "no", prev_hid, last_decision


def _write_screen_yield(directory, hid) -> None:
    try:
        dg = _desktop_guard()
        dg.write_yield_marker(directory, reason="user_input", hid_idle=hid)
        return
    except Exception:
        pass
    try:
        (Path(directory) / "YIELD.md").write_text(
            "yielded reason=user_input\ndo_not_fail=1\nresume=next_idle_window\n",
            encoding="utf-8",
        )
    except OSError:
        pass


# t1576u follow-up: cap jest/expo/metro fan-out and deprioritize headless
# children so one web build cannot push 1-minute load into the 50s.
HEADLESS_WORKER_ENV = {
    "JEST_MAX_WORKERS": "2",
    "UV_THREADPOOL_SIZE": "2",
    "npm_config_jobs": "2",
    "WORKERS": "2",
    "METRO_MAX_WORKERS": "2",
}


def headless_worker_env(base=None) -> dict:
    """Return env with worker caps filled in only when the caller left them unset."""
    env = dict(base or os.environ)
    for key, value in HEADLESS_WORKER_ENV.items():
        env.setdefault(key, value)
    return env


def background_process(pid: int, nice: int = 10) -> None:
    """renice and taskpolicy -b a child we just started. Best-effort, same user."""
    try:
        subprocess.run(
            ["/usr/bin/renice", str(nice), "-p", str(pid)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, check=False, timeout=2,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        subprocess.run(
            ["/usr/sbin/taskpolicy", "-b", "-p", str(pid)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, check=False, timeout=2,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def run_command(args) -> int:

    directory = Path(args.dir).expanduser().resolve()
    queue = queue_path(args.queue)
    default_min = args.default_min
    limit = read_timeout_min(directory, default_min)
    lane = args.lane or ""
    cmd = args.cmd
    if not cmd:
        print("run_with_timeout.py: no command", file=sys.stderr)
        return 2

    cwd = args.cwd or None
    stdout_handle = None
    env = {
        **os.environ,
        "JOB_TIMEOUT_APPLIED": "1",
        "JOB_TIMEOUT_MIN": str(limit),
        "AGENT_QUEUE": str(queue),
    }
    if lane != "screen":
        env = headless_worker_env(env)
    popen_kwargs = {
        "cwd": cwd,
        "start_new_session": True,
        "env": env,
    }
    stdin_handle = None
    if getattr(args, "stdin_file", None):
        stdin_handle = open(args.stdin_file, "r", encoding="utf-8", errors="replace")
        popen_kwargs["stdin"] = stdin_handle
    if args.stdout:
        stdout_handle = open(args.stdout, "w", encoding="utf-8", errors="replace")
        popen_kwargs["stdout"] = stdout_handle
        popen_kwargs["stderr"] = subprocess.STDOUT

    start_ts = time.time()
    try:
        try:
            tools_dir = str(queue / "tools")
            if tools_dir not in sys.path:
                sys.path.insert(0, tools_dir)
            import chrome_reaper
            chrome_reaper.record_start_snapshot(directory)
        except Exception:
            pass
        proc = subprocess.Popen(cmd, **popen_kwargs)
        if lane != "screen":
            background_process(proc.pid, nice=10)
    except OSError as exc:
        if stdout_handle:
            stdout_handle.close()
        if stdin_handle:
            stdin_handle.close()
        print(f"run_with_timeout.py: failed to start: {exc}", file=sys.stderr)
        return 127

    pgid = None
    try:
        pgid = os.getpgid(proc.pid)
    except ProcessLookupError:
        pgid = proc.pid

    if lane == "screen":
        try:
            _desktop_guard().rotate_yield_marker(directory)
        except Exception:
            marker = directory / "YIELD.md"
            if marker.is_file():
                try:
                    marker.replace(directory / "YIELD.prev.md")
                except OSError:
                    pass

    try:
        yield_prev_hid = None
        yield_last = "no"
        focus_guard = None
        heavy_at = 0.0
        known_tree = []
        while True:
            remaining = (start_ts + limit * 60) - time.time()
            if remaining <= 0:
                break
            try:
                # t1597: the screen lane wakes every CONTROL_POLL_SEC so a Stop/Pause click is honoured within
                # about 0.1 s (it was 1 s, and one in-flight dwyw step landed 0.5 s after Stop on Nov 27 15:15).
                rc = proc.wait(timeout=min(CONTROL_POLL_SEC if lane == "screen" else 1.0, remaining))
                return rc if rc is not None else 0
            except subprocess.TimeoutExpired:
                if lane == "screen":
                    ui_kind = ui_control_request(directory)
                    if ui_kind:
                        # Freeze first: SIGSTOP cannot be ignored, so no further input is sent
                        # while the markers are written and the tree is killed. The cached tree is frozen at
                        # once (no ps call), then the full group/tree pass catches anything newer.
                        frozen = fast_freeze(known_tree) + freeze_tree(proc.pid, pgid)
                        apply_ui_control(directory, ui_kind)
                        stop_job(proc.pid, pgid=pgid, kill_after=2)
                        kill_frozen(frozen)
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            try:
                                proc.kill()
                            except OSError:
                                pass
                        return 75 if ui_kind == "pause" else 143
                    now_ts = time.time()
                    if now_ts - heavy_at < HEAVY_CHECK_SEC:
                        continue
                    heavy_at = now_ts
                    known_tree = cached_tree(proc.pid)
                    if focus_guard is None:
                        focus_guard = FocusGuard(directory)
                    fg = focus_guard.check(lambda: freeze_tree(proc.pid, pgid),
                                           lambda: freeze_tree(proc.pid, pgid, signal.SIGCONT))
                    if fg and fg.startswith("stop:"):
                        frozen = freeze_tree(proc.pid, pgid)
                        stop_for_focus(directory, fg[5:])
                        stop_job(proc.pid, pgid=pgid, kill_after=2)
                        kill_frozen(frozen)
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            try:
                                proc.kill()
                            except OSError:
                                pass
                        return 143
                    decision, hid, yield_last = _poll_screen_yield(
                        directory, yield_prev_hid, yield_last, pgid
                    )
                    yield_prev_hid = hid
                    if decision == "yield":
                        _write_screen_yield(directory, hid)
                        # Stop agent input now. Do not activate apps or move
                        # the cursor. Shorter SIGKILL grace than a timeout so
                        # synthetic input cannot keep colliding with him.
                        stop_job(proc.pid, pgid=pgid, kill_after=2)
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            try:
                                proc.kill()
                            except OSError:
                                pass
                            try:
                                proc.wait(timeout=5)
                            except subprocess.TimeoutExpired:
                                pass
                        return 75
                continue

        # Timed out.
        write_timeout_md(directory, start_ts, limit, lane)
        log_timeout(queue, directory, start_ts, limit, lane)
        stop_job(proc.pid, pgid=pgid)
        try:
            rc = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        return TIMEOUT_EXIT
    finally:
        if stdout_handle:
            stdout_handle.close()
        if stdin_handle:
            stdin_handle.close()
        # Close automation browsers and agent tabs this job started (Rodney Nov 20 4:58 PM ET).
        # Never signals everyday Google Chrome.app or the shared agent-parallel profile.
        try:
            tools_dir = str(queue / "tools")
            if tools_dir not in sys.path:
                sys.path.insert(0, tools_dir)
            import chrome_reaper
            chrome_reaper.run(queue, job_exit=directory, force=True)
        except Exception:
            pass


def read_pid(path: Path):
    try:
        text = path.read_text(errors="replace").strip().splitlines()[0].strip()
        return int(text)
    except (OSError, IndexError, ValueError):
        return None


def sweep(queue: Path) -> int:
    """Kill running jobs that are already over their limit. One-time / on demand."""
    killed = []
    skipped = []
    examined = []

    def consider(lane, directory, root_pid, start_ts, default_min, after=None):
        directory = Path(directory).expanduser()
        if not directory.exists():
            skipped.append((lane, str(directory), root_pid, "missing-dir"))
            return
        limit = read_timeout_min(directory, default_min)
        if start_ts is None:
            start_ts = process_start_ts(root_pid) or time.time()
        elapsed = time.time() - start_ts
        examined.append((lane, str(directory), root_pid, elapsed, limit * 60))
        if elapsed <= limit * 60:
            skipped.append((lane, str(directory), root_pid, f"under-limit {int(elapsed)}s/{limit}m"))
            return
        write_timeout_md(
            directory,
            start_ts,
            limit,
            lane,
            extra=f"one-time sweep; pid {root_pid}; elapsed {int(elapsed)}s",
        )
        log_timeout(queue, directory, start_ts, limit, lane)
        pgid = None
        try:
            pgid = os.getpgid(root_pid)
        except ProcessLookupError:
            pgid = None
        stop_job(root_pid, pgid=pgid)
        if after:
            after(directory, root_pid)
        killed.append((lane, str(directory), root_pid, int(elapsed), limit))

    # browser-parallel first (stricter 20m default); a bp job may also have a headless pid.
    slots = queue / "bp-slots"
    if slots.is_dir():
        for slot in sorted(slots.glob("slot*")):
            if not slot.is_dir():
                continue
            pid = read_pid(slot / "pid")
            task = ""
            try:
                task = (slot / "task").read_text(errors="replace").strip()
            except OSError:
                task = ""
            if not pid or not pid_alive(pid):
                skipped.append(("browser-parallel", task or str(slot), pid, "dead-or-stale"))
                continue
            start_ts = None
            if task:
                start_ts = parse_log_start(queue / "bp.log", f"bp start {task}")
            if start_ts is None:
                try:
                    start_ts = slot.stat().st_mtime
                except OSError:
                    start_ts = process_start_ts(pid)
            consider("browser-parallel", Path(task) if task else slot, pid, start_ts, 20)

    lock = queue / "screen.lock"
    if lock.is_dir():
        pid = read_pid(lock / "pid")
        task = ""
        try:
            task = (lock / "task").read_text(errors="replace").strip()
        except OSError:
            task = ""

        def after_screen(directory, root_pid):
            # Release the lock if the wrapper did not exit cleanly.
            current = read_pid(lock / "pid")
            if current == root_pid or (current is not None and not pid_alive(current)):
                # screen.sh cleanup removes the directory; if it is still here, drop it.
                try:
                    for name in ("pid", "task"):
                        p = lock / name
                        if p.exists():
                            # leave files; only remove the lock dir if we still own it
                            pass
                    if read_pid(lock / "pid") == root_pid or not pid_alive(read_pid(lock / "pid") or 0):
                        # rmdir after unlinking pid/task is how screen.sh releases; we
                        # must release so the next ticket can start.
                        for name in ("pid", "task"):
                            try:
                                (lock / name).unlink()
                            except OSError:
                                pass
                        try:
                            lock.rmdir()
                        except OSError:
                            # leftover files, do not recursively delete unknowns
                            pass
                except OSError:
                    pass
            cleanup = queue / "tools" / "screen_cleanup.sh"
            if cleanup.is_file() or os.access(cleanup, os.X_OK):
                subprocess.run(
                    ["/bin/bash", str(cleanup), "end", str(directory)],
                    stdout=open(queue / "screen-cleanup.log", "a"),
                    stderr=subprocess.STDOUT,
                    check=False,
                )

        if not pid or not pid_alive(pid):
            skipped.append(("screen", task or str(lock), pid, "dead-or-stale"))
        else:
            start_ts = None
            if task:
                start_ts = parse_log_start(queue / "screen.log", f"start {task}")
            if start_ts is None:
                try:
                    start_ts = lock.stat().st_mtime
                except OSError:
                    start_ts = process_start_ts(pid)
            consider("screen", Path(task) if task else lock, pid, start_ts, 30, after=after_screen)

    headless_dir = queue / "headless"
    if headless_dir.is_dir():
        for pidfile in sorted(headless_dir.glob("*.pid")):
            pid = read_pid(pidfile)
            name = pidfile.stem
            if not pid or not pid_alive(pid):
                skipped.append(("headless", name, pid, "dead-or-stale"))
                continue
            # Skip if this process was already stopped as a bp child.
            if not pid_alive(pid):
                continue
            # Infer task dir: from screen.log or common locations.
            task_dir = None
            start_ts = parse_log_start(queue / "screen.log", f"headless start ")
            # Find the matching start line for this folder name.
            start_ts = None
            log_path = queue / "screen.log"
            if log_path.is_file():
                try:
                    for line in log_path.read_text(errors="replace").splitlines():
                        if "headless start " in line and name in line:
                            parts = line.split()
                            # path is after "start"
                            try:
                                idx = parts.index("start")
                                task_dir = Path(parts[idx + 1])
                            except (ValueError, IndexError):
                                pass
                            try:
                                start_ts = dt.datetime.strptime(
                                    f"{parts[0]} {parts[1]} {parts[2]} {parts[3]} {parts[5]}",
                                    "%a %b %d %H:%M:%S %Y",
                                ).timestamp()
                            except (ValueError, IndexError):
                                pass
                except OSError:
                    pass
            if task_dir is None:
                for candidate in (Path.home() / name, queue / "ready" / name, queue / name):
                    if candidate.is_dir():
                        task_dir = candidate
                        break
            if task_dir is None:
                task_dir = Path.home() / name
            if start_ts is None:
                start_ts = process_start_ts(pid) or pidfile.stat().st_mtime
            consider("headless", task_dir, pid, start_ts, 60)

            def after_headless(directory, root_pid, pidfile=pidfile):
                # If the wrapper died before removing its pid file, leave it.
                # Do not delete. The next dispatch pass already treats dead pids as stale.
                return

            # after is already invoked inside consider only if we passed after=; add it
            # for pid-file awareness only if killed — no deletes.

    cloud_dir = queue / "cloud"
    if cloud_dir.is_dir():
        for pidfile in sorted(cloud_dir.glob("*.pid")):
            pid = read_pid(pidfile)
            name = pidfile.stem
            if not pid or not pid_alive(pid):
                skipped.append(("cloud", name, pid, "dead-or-stale"))
                continue
            task_dir = None
            start_ts = None
            for log_path in (queue / "cloud.log", queue / "screen.log"):
                if not log_path.is_file():
                    continue
                try:
                    for line in log_path.read_text(errors="replace").splitlines():
                        if "cloud start " in line and name in line:
                            parts = line.split()
                            try:
                                idx = parts.index("start")
                                task_dir = Path(parts[idx + 1])
                            except (ValueError, IndexError):
                                pass
                            try:
                                start_ts = dt.datetime.strptime(
                                    f"{parts[0]} {parts[1]} {parts[2]} {parts[3]} {parts[5]}",
                                    "%a %b %d %H:%M:%S %Y",
                                ).timestamp()
                            except (ValueError, IndexError):
                                pass
                except OSError:
                    pass
            if task_dir is None:
                for candidate in (Path.home() / name, queue / "ready" / name, queue / name):
                    if candidate.is_dir():
                        task_dir = candidate
                        break
            if task_dir is None:
                skipped.append(("cloud", name, pid, "no-task-dir"))
                continue
            if start_ts is None:
                try:
                    start_ts = process_start_ts(pid) or pidfile.stat().st_mtime
                except OSError:
                    start_ts = process_start_ts(pid) or time.time()
            consider("cloud", task_dir, pid, start_ts, 60)

    print("TIMEOUT SWEEP")
    print(f"queue={queue}")
    print(f"examined={len(examined)} skipped={len(skipped)} killed={len(killed)}")
    for row in examined:
        lane, path, pid, elapsed, limit_sec = row
        print(f"  exam {lane} pid={pid} elapsed={int(elapsed)}s limit={int(limit_sec)}s {path}")
    for row in skipped:
        lane, path, pid, why = row
        print(f"  skip {lane} pid={pid} {why} {path}")
    if not killed:
        print("  killed: none")
    for row in killed:
        lane, path, pid, elapsed, limit = row
        print(f"  KILLED {lane} pid={pid} elapsed={elapsed}s limit={limit}m {path}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Hard timeout watchdog for queue jobs.")
    parser.add_argument("--sweep", action="store_true", help="kill running jobs already over their limit")
    parser.add_argument("--dir", help="task folder")
    parser.add_argument("--default-min", type=int, default=None, help="default timeout in minutes")
    parser.add_argument("--lane", default="", help="screen, headless, or browser-parallel")
    parser.add_argument("--queue", default=None, help="agent queue path")
    parser.add_argument("--cwd", default=None, help="working directory for the command")
    parser.add_argument("--stdout", default=None, help="redirect command stdout/stderr to this file")
    parser.add_argument("--stdin-file", default=None, help="feed this file to the command's stdin (overrides inherited /dev/null from dispatch nohup)")
    parser.add_argument("cmd", nargs=argparse.REMAINDER, help="command after --")
    args = parser.parse_args(argv)

    if args.sweep:
        return sweep(queue_path(args.queue))

    if not args.dir:
        parser.error("--dir is required unless --sweep")
    if args.default_min is None:
        args.default_min = LANE_DEFAULTS.get(args.lane or "", 60)
    # Strip a leading -- from remainder
    cmd = list(args.cmd or [])
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    args.cmd = cmd
    return run_command(args)


if __name__ == "__main__":
    sys.exit(main())
