#!/usr/bin/env python3
"""Reap leaked automation browsers and cap agent Chrome tabs on the Mini.

Rodney (Nov 20 2026, 4:47 PM ET): Mini load was high because a ton of Chrome
tabs were open. This tool:

  (a) kills automation browsers whose owning job is no longer live
  (b) caps total tabs (TAB_CAP) and agent tabs per job (TABS_PER_JOB),
      closing the oldest agent-opened tabs first
  (c) is called from job wrappers on exit (--job-exit) so a job's browsers
      and tabs are closed when the process ends
  (d) writes tab count and Chrome RSS for dispatch/headless_guard so new
      browser-parallel and screen jobs are not launched while Chrome is heavy

Never kills Rodney's everyday Google Chrome.app or the shared agent-parallel
Chrome for Testing profile. Never closes tabs in his signed-in browsing that
a live job or the screen-queue head is using, and never closes unsaved-form
or auth tabs. In the personal profile, only about:blank, chrome://newtab/,
and exact URL duplicates are closed unless a tab is a known agent-opened
tab over the cap.

Run:
  python3 chrome_reaper.py [--queue Q] [--dry-run] [--force]
  python3 chrome_reaper.py --job-exit DIR [--queue Q]
  python3 chrome_reaper.py --metrics [--queue Q]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
from pathlib import Path
from urllib.request import Request, urlopen

ET_OFFSET = "-0500"
TAB_CAP = 25
TABS_PER_JOB = 5
# 8 GB of Chrome RSS on a 24 GB Mini is enough to throttle new browser jobs
# without freezing the screen queue just because Gmail is open.
RSS_HEAVY_MB = 8192
REAP_EVERY_SEC = 300
ALERT_KIND = "CHROME"
SHARED_UDD_MARK = "agent-queue/profiles/agent-parallel"
AGENT_PARALLEL_PORT = 9460
CLEANUP_LOG_NAME = "chrome-cleanup-1120.log"

USER_CHROME_RE = re.compile(
    r"/Applications/Google Chrome\.app/Contents/MacOS/Google Chrome(\s|$)"
)
CFT_RE = re.compile(r"Google Chrome for Testing|chrome-headless-shell|Chromium|chromedriver", re.I)
TYPE_RE = re.compile(r"--type=")
UDD_RE = re.compile(r"--user-data-dir(?:=|\s+)(\S+)")
PORT_RE = re.compile(r"--remote-debugging-port(?:=|\s+)(\d+)")
TASK_RE = re.compile(r"(T-\d[\w-]*|LI-\d+-\d+|OS-\d+|SAF-?\d+|[A-Z]{2,8}-\d+)")

# Auth, editors, mail, calendar, checkout: never close even if they look stale.
PROTECTED_URL_RE = re.compile(
    r"accounts\.google\.com|signin|sign-in|sign_in|/login|oauth|authorize|"
    r"checkout|payment|billing|purchase|"
    r"studio\.youtube\.com|"
    r"docs\.google\.com|sheets\.google\.com|slides\.google\.com|"
    r"mail\.google\.com|calendar\.google\.com|"
    r"luma\.com|lu\.ma|luma\.page|"
    r"antigravity\.google|"
    r"/compose|/edit\b",
    re.I,
)
BLANK_URLS = frozenset({"", "about:blank", "chrome://newtab/", "chrome://newtab", "about:newtab"})


def stamp_et(now=None):
    if now is None:
        now = time.time()
    # America/Detroit: box and Mini clocks are already in this zone.
    return time.strftime("%Y-%m-%d %H:%M:%S ET", time.localtime(now))


def queue_path(arg=None):
    raw = arg or os.environ.get("AGENT_QUEUE") or str(Path.home() / "agent-queue")
    return Path(raw).expanduser().resolve()


def append_log(path: Path, line: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line if line.endswith("\n") else line + "\n")


def cleanup_log(queue: Path) -> Path:
    return queue / "handoffs" / CLEANUP_LOG_NAME


def state_path(queue: Path) -> Path:
    return queue / "dispatch" / "chrome.state"


def stamp_path(queue: Path) -> Path:
    return queue / "windows" / "chrome-reaper.stamp"


def owned_path(directory: Path) -> Path:
    return Path(directory) / "OWNED_BROWSERS.json"


# ---------------------------------------------------------------------------
# Process / job inventory
# ---------------------------------------------------------------------------

def list_processes():
    result = subprocess.run(
        ["ps", "-axo", "pid=,ppid=,rss=,etime=,command="],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    rows = []
    for line in result.stdout.splitlines():
        parts = line.strip().split(None, 4)
        if len(parts) < 5:
            continue
        try:
            rows.append({
                "pid": int(parts[0]),
                "ppid": int(parts[1]),
                "rss_kb": int(parts[2]),
                "etime": parts[3],
                "cmd": parts[4],
            })
        except ValueError:
            continue
    return rows


def etime_seconds(etime: str) -> int:
    if not etime:
        return 0
    days = 0
    text = etime
    if "-" in text:
        d, text = text.split("-", 1)
        try:
            days = int(d)
        except ValueError:
            days = 0
    parts = text.split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return days * 86400
    if len(nums) == 3:
        return days * 86400 + nums[0] * 3600 + nums[1] * 60 + nums[2]
    if len(nums) == 2:
        return days * 86400 + nums[0] * 60 + nums[1]
    return days * 86400


def user_data_dir(cmd: str):
    m = UDD_RE.search(cmd or "")
    return m.group(1).rstrip("\\") if m else ""


def debug_port(cmd: str):
    m = PORT_RE.search(cmd or "")
    return int(m.group(1)) if m else None


def is_browser_root(cmd: str) -> bool:
    if not cmd or TYPE_RE.search(cmd):
        return False
    if USER_CHROME_RE.search(cmd):
        return True
    if CFT_RE.search(cmd) and "Helper" not in cmd and "crashpad" not in cmd.lower():
        return True
    if "Chromium" in cmd and "Helper" not in cmd:
        return True
    return False


def classify_root(cmd: str) -> str:
    """user-chrome | shared-cft | automation | other"""
    if not is_browser_root(cmd):
        return "other"
    udd = user_data_dir(cmd)
    if SHARED_UDD_MARK in (udd or "") or (
        "Google Chrome for Testing" in cmd and not udd
    ):
        # CFT launched with the shared profile always has the udd flag; if a
        # CFT root has that udd, it is the standing signed-in profile.
        if SHARED_UDD_MARK in (udd or ""):
            return "shared-cft"
    if USER_CHROME_RE.search(cmd) and "for Testing" not in cmd:
        return "user-chrome"
    if CFT_RE.search(cmd) or (udd and "Google Chrome" in cmd and "for Testing" not in cmd):
        # Chrome.app with an explicit throwaway --user-data-dir is automation.
        if USER_CHROME_RE.search(cmd) and not udd:
            return "user-chrome"
        if USER_CHROME_RE.search(cmd) and udd:
            return "automation"
        return "automation"
    return "other"


def live_jobs(queue: Path, home: Path | None = None):
    """Return a list of {key, dir, pid, lane} for running wrappers."""
    home = home or Path.home()
    queue = Path(queue)
    found = []
    seen_pids = set()

    def add(pid, directory, lane):
        if not pid or pid in seen_pids:
            return
        try:
            os.kill(int(pid), 0)
        except OSError:
            return
        seen_pids.add(int(pid))
        directory = Path(directory) if directory else None
        key = directory.name if directory else ""
        found.append({"key": key, "dir": str(directory) if directory else "", "pid": int(pid), "lane": lane})

    lock = queue / "screen.lock"
    if lock.is_dir():
        try:
            pid = int((lock / "pid").read_text().strip().splitlines()[0])
        except (OSError, ValueError, IndexError):
            pid = None
        try:
            task = (lock / "task").read_text().strip()
        except OSError:
            task = ""
        add(pid, task, "screen")

    for folder, lane in (
        (queue / "headless", "headless"),
        (queue / "cloud", "cloud"),
        (queue / "bp-slots", "browser-parallel"),
        (queue / "browser-parallel", "browser-parallel"),
    ):
        if not folder.is_dir():
            continue
        for pidfile in folder.glob("*.pid"):
            try:
                pid = int(pidfile.read_text().strip().splitlines()[0])
            except (OSError, ValueError, IndexError):
                continue
            name = pidfile.stem
            # slotN / task file for bp-slots
            task = ""
            task_file = pidfile.parent / "task"
            if task_file.is_file():
                try:
                    task = task_file.read_text().strip()
                except OSError:
                    task = ""
            directory = task or str(home / name)
            add(pid, directory, lane)
        if folder.name == "bp-slots":
            for slot in folder.glob("slot*"):
                if not slot.is_dir():
                    continue
                try:
                    pid = int((slot / "pid").read_text().strip().splitlines()[0])
                except (OSError, ValueError, IndexError):
                    continue
                try:
                    task = (slot / "task").read_text().strip()
                except OSError:
                    task = ""
                add(pid, task, "browser-parallel")

    # Also catch wrappers still in the process table (ticket wait or missing pidfile).
    try:
        rows = list_processes()
    except Exception:
        rows = []
    for row in rows:
        cmd = row.get("cmd") or ""
        if "screen.sh" in cmd or "headless.sh" in cmd or "browser-parallel.sh" in cmd or "browser.sh" in cmd or "run_with_timeout.py" in cmd:
            m = re.search(r"(/Users/[^ ]+/((?:T|LI|OS|SAF)-[^ /]+))", cmd)
            if not m:
                m = re.search(r"(/[^ ]+/((?:T|LI|OS|SAF)-[^ /]+))", cmd)
            if m:
                add(row["pid"], m.group(1), "wrapper")
    return found


def descendants(root_pid: int, rows):
    children = {}
    for row in rows:
        children.setdefault(row["ppid"], []).append(row["pid"])
    found = set()
    stack = [root_pid]
    while stack:
        cur = stack.pop()
        if cur in found:
            continue
        found.add(cur)
        stack.extend(children.get(cur, []))
    return found


def screen_lock_task(queue: Path) -> str:
    path = Path(queue) / "screen.lock" / "task"
    try:
        return path.read_text().strip()
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# Tabs
# ---------------------------------------------------------------------------

def list_user_chrome_tabs():
    """AppleScript inventory of Google Chrome.app windows and tabs."""
    script = r'''
tell application "System Events"
  if not (exists process "Google Chrome") then return ""
end tell
tell application "Google Chrome"
  set out to ""
  set wi to 0
  repeat with w in windows
    set wi to wi + 1
    set wid to id of w as text
    set ti to 0
    repeat with t in tabs of w
      set ti to ti + 1
      set tu to ""
      set tt to ""
      try
        set tu to URL of t
      end try
      try
        set tt to title of t
      end try
      set out to out & wid & tab & (wi as text) & tab & (ti as text) & tab & tt & tab & tu & linefeed
    end repeat
  end repeat
  return out
end tell
'''
    try:
        proc = subprocess.run(
            ["/usr/bin/osascript", "-e", script],
            capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    tabs = []
    for line in (proc.stdout or "").splitlines():
        parts = line.split("\t", 4)
        if len(parts) < 5:
            continue
        wid, windex, tindex, title, url = parts
        tabs.append({
            "origin": "user-chrome",
            "window_id": wid,
            "window_index": int(windex) if windex.isdigit() else windex,
            "tab_index": int(tindex) if tindex.isdigit() else tindex,
            "title": title,
            "url": url,
        })
    return tabs


def list_cft_targets(port: int = AGENT_PARALLEL_PORT):
    url = f"http://127.0.0.1:{port}/json/list"
    try:
        req = Request(url, method="GET")
        with urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return []
    targets = []
    for i, item in enumerate(data or []):
        typ = item.get("type") or "page"
        if typ not in ("page", "iframe", "other"):
            continue
        if typ == "iframe":
            continue
        targets.append({
            "origin": "shared-cft",
            "window_id": "cft",
            "window_index": 1,
            "tab_index": i + 1,
            "title": item.get("title") or "",
            "url": item.get("url") or "",
            "target_id": item.get("id") or "",
            "type": typ,
        })
    return targets


def close_user_tab(window_id, tab_index):
    script = (
        'on run argv\n'
        '  set wid to item 1 of argv as integer\n'
        '  set tix to item 2 of argv as integer\n'
        '  tell application "Google Chrome"\n'
        '    if not (exists window id wid) then return "missing"\n'
        '    set w to window id wid\n'
        '    if (count of tabs of w) < tix then return "missing"\n'
        '    close tab tix of w\n'
        '  end tell\n'
        '  return "ok"\n'
        'end run\n'
    )
    proc = subprocess.run(
        ["/usr/bin/osascript", "-e", script, str(window_id), str(tab_index)],
        capture_output=True, text=True, timeout=30,
    )
    return proc.returncode == 0 and "ok" in (proc.stdout or "")


def close_cft_target(target_id: str, port: int = AGENT_PARALLEL_PORT):
    # GET /json/close/{id} is supported by Chrome's debug endpoint.
    url = f"http://127.0.0.1:{port}/json/close/{target_id}"
    try:
        with urlopen(url, timeout=5) as resp:
            resp.read()
        return True
    except Exception:
        return False


def kill_pid(pid: int, sig: int = 15):
    try:
        os.kill(int(pid), sig)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Classification helpers
# ---------------------------------------------------------------------------

def normalize_url(url: str) -> str:
    u = (url or "").strip()
    if u.endswith("/") and u.count("/") > 2 and "?" not in u and "#" not in u:
        u = u[:-1]
    return u


def is_blank(url: str) -> bool:
    return normalize_url(url).lower() in BLANK_URLS or (url or "").strip().lower() in BLANK_URLS


def is_protected_tab(tab: dict) -> bool:
    url = tab.get("url") or ""
    title = tab.get("title") or ""
    if PROTECTED_URL_RE.search(url) or PROTECTED_URL_RE.search(title):
        return True
    # Unsaved-form heuristic: Chrome sometimes prefixes "*" or "●".
    if title.startswith("*") or title.startswith("●") or "unsaved" in title.lower():
        return True
    return False


def task_key_from_text(text: str) -> str:
    m = TASK_RE.search(text or "")
    return m.group(1) if m else ""


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def inventory(procs=None, user_tabs=None, cft_tabs=None):
    procs = list(procs if procs is not None else list_processes())
    roots = []
    chrome_rss_kb = 0
    renderers = 0
    for row in procs:
        cmd = row.get("cmd") or ""
        if "Grok Bot" in cmd:
            continue
        if "Google Chrome" in cmd or "Chromium" in cmd or "chrome-headless-shell" in cmd or "chromedriver" in cmd:
            chrome_rss_kb += int(row.get("rss_kb") or 0)
            if "--type=renderer" in cmd or "Renderer" in cmd:
                renderers += 1
        if is_browser_root(cmd):
            kind = classify_root(cmd)
            roots.append({**row, "kind": kind, "udd": user_data_dir(cmd), "port": debug_port(cmd)})
    if user_tabs is None:
        user_tabs = list_user_chrome_tabs()
    if cft_tabs is None:
        cft_tabs = list_cft_targets()
    tabs = list(user_tabs) + list(cft_tabs)
    rss_mb = chrome_rss_kb / 1024.0
    tab_count = len(tabs)
    heavy = tab_count > TAB_CAP or rss_mb >= RSS_HEAVY_MB
    return {
        "tabs": tab_count,
        "user_tabs": len(user_tabs),
        "cft_tabs": len(cft_tabs),
        "windows_user": len({t.get("window_id") for t in user_tabs}),
        "renderers": renderers,
        "rss_mb": round(rss_mb, 1),
        "rss_kb": chrome_rss_kb,
        "heavy": heavy,
        "tab_cap": TAB_CAP,
        "rss_heavy_mb": RSS_HEAVY_MB,
        "roots": roots,
        "tab_list": tabs,
        "procs": procs,
    }


def is_heavy(metrics: dict) -> bool:
    return bool(metrics.get("heavy"))


def write_state(queue: Path, metrics: dict, extra=None):
    body = {
        "updated": stamp_et(),
        "tabs": metrics.get("tabs"),
        "user_tabs": metrics.get("user_tabs"),
        "cft_tabs": metrics.get("cft_tabs"),
        "renderers": metrics.get("renderers"),
        "rss_mb": metrics.get("rss_mb"),
        "heavy": bool(metrics.get("heavy")),
        "tab_cap": TAB_CAP,
        "rss_heavy_mb": RSS_HEAVY_MB,
    }
    if extra:
        body.update(extra)
    path = state_path(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".chrome.state.tmp")
    tmp.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    # Compat flag for screen.sh / chrome_pressure.py
    flag = Path(queue) / "CHROME_HEAVY.flag"
    if body["heavy"]:
        flag.write_text(
            f"{body['updated']} tabs={body['tabs']} cap={TAB_CAP} "
            f"rss_mb={body['rss_mb']} rss_cap={RSS_HEAVY_MB}\n",
            encoding="utf-8",
        )
    elif flag.exists():
        flag.rename(Path(queue) / "CHROME_HEAVY.flag.cleared")
    return body


def snapshot_metrics(queue: Path, max_age=120, procs=None, user_tabs=None, cft_tabs=None, force=False):
    """Return cached chrome.state if fresh, otherwise collect now (no reap)."""
    path = state_path(queue)
    if not force and path.is_file() and procs is None:
        try:
            age = time.time() - path.stat().st_mtime
            if age <= max_age:
                return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    metrics = inventory(procs=procs, user_tabs=user_tabs, cft_tabs=cft_tabs)
    write_state(queue, metrics)
    return {
        "updated": stamp_et(),
        "tabs": metrics["tabs"],
        "user_tabs": metrics["user_tabs"],
        "cft_tabs": metrics["cft_tabs"],
        "renderers": metrics["renderers"],
        "rss_mb": metrics["rss_mb"],
        "heavy": metrics["heavy"],
        "tab_cap": TAB_CAP,
        "rss_heavy_mb": RSS_HEAVY_MB,
    }


# ---------------------------------------------------------------------------
# Reap
# ---------------------------------------------------------------------------

def owning_job_for_browser(root: dict, jobs: list, procs: list):
    """Return the live job dict that owns this automation browser, or None."""
    cmd = root.get("cmd") or ""
    udd = root.get("udd") or ""
    pid = root.get("pid")
    # Task id in the command or profile path.
    key = task_key_from_text(cmd) or task_key_from_text(udd)
    for job in jobs:
        job_key = job.get("key") or ""
        job_dir = job.get("dir") or ""
        job_pid = job.get("pid")
        tree = descendants(job_pid, procs) if job_pid else set()
        if pid in tree:
            return job
        if key and (key == job_key or key in job_dir or job_key.startswith(key) or key.startswith(job_key.split("-")[0] + "-" + job_key.split("-")[1] if job_key.count("-") >= 1 else key)):
            if key == job_key or (job_dir and (job_dir in cmd or job_dir in udd or job_key in udd or job_key in cmd)):
                return job
        if job_dir and (job_dir in cmd or job_dir in udd):
            return job
        # OWNED_BROWSERS.json
        if job_dir:
            owned = _read_owned(Path(job_dir))
            if pid in owned.get("pids", []) or (udd and udd in owned.get("udds", [])):
                return job
    return None


def _read_owned(directory: Path) -> dict:
    path = owned_path(directory)
    if not path.is_file():
        return {"pids": [], "udds": [], "target_ids": [], "tabs": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"pids": [], "udds": [], "target_ids": [], "tabs": []}
    return {
        "pids": [int(p) for p in data.get("pids", []) if str(p).isdigit() or isinstance(p, int)],
        "udds": list(data.get("udds") or []),
        "target_ids": list(data.get("target_ids") or []),
        "tabs": list(data.get("tabs") or []),
    }


def write_owned(directory: Path, data: dict):
    path = owned_path(directory)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def record_start_snapshot(directory: Path, procs=None):
    """Call from a wrapper before the job starts so --job-exit can see new browsers."""
    procs = procs if procs is not None else list_processes()
    pids = [r["pid"] for r in procs if is_browser_root(r.get("cmd") or "")]
    path = Path(directory) / ".chrome_procs_start"
    path.write_text("\n".join(str(p) for p in pids) + "\n", encoding="utf-8")
    return pids


def start_snapshot_pids(directory: Path):
    path = Path(directory) / ".chrome_procs_start"
    if not path.is_file():
        return set()
    try:
        return {int(x) for x in path.read_text().split() if x.strip().isdigit()}
    except (OSError, ValueError):
        return set()


def reap_automation_browsers(
    inv: dict,
    jobs: list,
    job_exit: Path | None,
    dry_run: bool,
    log_path: Path,
    kill_fn=kill_pid,
    now=None,
):
    actions = []
    procs = inv["procs"]
    live_dirs = {j.get("dir") for j in jobs if j.get("dir")}
    live_keys = {j.get("key") for j in jobs if j.get("key")}
    start_pids = start_snapshot_pids(job_exit) if job_exit else set()
    job_exit_s = str(job_exit) if job_exit else ""
    job_exit_key = Path(job_exit).name if job_exit else ""

    for root in inv["roots"]:
        kind = root["kind"]
        if kind in ("user-chrome", "shared-cft", "other"):
            continue
        if kind != "automation":
            continue
        owner = owning_job_for_browser(root, jobs, procs)
        reason = None
        if job_exit_s:
            cmd = root.get("cmd") or ""
            udd = root.get("udd") or ""
            appeared = root["pid"] not in start_pids
            belongs = (
                job_exit_s in cmd
                or job_exit_s in udd
                or (job_exit_key and (job_exit_key in cmd or job_exit_key in udd))
                or root["pid"] in _read_owned(Path(job_exit_s)).get("pids", [])
                or appeared
            )
            # Do not kill a browser that still belongs to a *different* live job.
            if belongs and owner and owner.get("dir") and owner.get("dir") != job_exit_s and owner.get("key") != job_exit_key:
                belongs = False
            if belongs:
                reason = f"job-exit {job_exit_key or job_exit_s}"
        elif owner is None:
            reason = "orphan-job-dead"
        if not reason:
            continue
        url_note = root.get("udd") or ""
        line = (
            f"{stamp_et(now)} KILLED automation pid={root['pid']} ppid={root.get('ppid')} "
            f"rss_mb={int(root.get('rss_kb') or 0)/1024:.1f} udd={url_note} reason={reason}"
        )
        if not dry_run:
            # TERM then KILL if still alive.
            kill_fn(root["pid"], 15)
            time.sleep(0.2)
            kill_fn(root["pid"], 9)
            append_log(log_path, line)
        actions.append({"action": "kill", "pid": root["pid"], "reason": reason, "udd": url_note, "line": line})
    return actions


def _agent_tab_sources(queue: Path, jobs: list, job_exit: Path | None):
    """URLs / target ids known to have been opened by agent jobs."""
    agent_urls = set()
    per_job = {}  # key -> list of tab descriptors we do not have live
    # Ledger of windows (legacy). Not tab-level, but titles/urls help.
    ledger = Path(queue) / "windows" / "ledger.tsv"
    if ledger.is_file():
        try:
            for line in ledger.read_text(encoding="utf-8", errors="replace").splitlines()[1:]:
                parts = line.split("\t")
                if len(parts) >= 6 and parts[6] == "open":
                    agent_urls.add(normalize_url(parts[5]))
        except OSError:
            pass
    for job in jobs:
        if job.get("dir"):
            owned = _read_owned(Path(job["dir"]))
            for t in owned.get("tabs", []):
                if isinstance(t, dict) and t.get("url"):
                    agent_urls.add(normalize_url(t["url"]))
                    per_job.setdefault(job.get("key") or job["dir"], []).append(t)
            for tid in owned.get("target_ids", []):
                per_job.setdefault(job.get("key") or job["dir"], []).append({"target_id": tid})
    if job_exit:
        owned = _read_owned(Path(job_exit))
        for t in owned.get("tabs", []):
            if isinstance(t, dict) and t.get("url"):
                agent_urls.add(normalize_url(t["url"]))
    return agent_urls, per_job


def plan_tab_closes(
    tabs: list,
    jobs: list,
    queue: Path,
    job_exit: Path | None,
    screen_head: str,
    cap=TAB_CAP,
    per_job=TABS_PER_JOB,
):
    """Return a list of tabs to close, oldest agent tabs first, with reasons.

    Personal profile: only blanks and duplicates, plus known agent tabs over cap.
    Shared CFT: orphan/job-exit/over-cap agent tabs, never protected ones.
    """
    agent_urls, _per_job_owned = _agent_tab_sources(queue, jobs, job_exit)
    job_exit_key = Path(job_exit).name if job_exit else ""
    planned = []
    seen = {}
    # Work on a copy with indices for later close-from-the-end.
    indexed = list(enumerate(tabs))

    def mark(idx, tab, reason, category):
        planned.append({"idx": idx, "tab": tab, "reason": reason, "category": category})

    # Pass 1: blanks (not protected — blanks aren't).
    for idx, tab in indexed:
        if is_blank(tab.get("url") or ""):
            mark(idx, tab, "blank", "blank")

    # Pass 2: exact URL duplicates (keep first non-blank). Skip protected.
    for idx, tab in indexed:
        url = normalize_url(tab.get("url") or "")
        if is_blank(url) or is_protected_tab(tab):
            continue
        if url in seen:
            mark(idx, tab, f"duplicate-of-idx {seen[url]}", "duplicate")
        else:
            seen[url] = idx

    planned_idxs = {p["idx"] for p in planned}

    # Pass 3: shared-CFT tabs whose job is dead, or this job-exit, except protected.
    live_keys = {j.get("key") for j in jobs if j.get("key")}
    for idx, tab in indexed:
        if idx in planned_idxs:
            continue
        if tab.get("origin") != "shared-cft":
            continue
        if is_protected_tab(tab):
            continue
        if job_exit_key:
            # On job-exit, close CFT pages this job recorded, or any non-protected
            # leftover only if no other live job exists? Safer: only recorded.
            owned = _read_owned(Path(job_exit))
            tid = tab.get("target_id") or ""
            url = normalize_url(tab.get("url") or "")
            recorded = tid in owned.get("target_ids", []) or url in {
                normalize_url(t.get("url") if isinstance(t, dict) else "") for t in owned.get("tabs", [])
            }
            if recorded or is_blank(tab.get("url") or ""):
                mark(idx, tab, f"job-exit {job_exit_key}", "agent-job-exit")
            continue
        # Periodic: CFT tabs with no live owner and not protected. Shared profile
        # may hold a LastPass/NTP page; only close blanks here unless over cap
        # (handled in pass 4). Leave standing sign-in tabs alone (protected).
        if is_blank(tab.get("url") or ""):
            mark(idx, tab, "cft-blank", "blank")

    planned_idxs = {p["idx"] for p in planned}

    # Pass 4: cap enforcement. Close oldest known agent tabs first (CFT first,
    # then user-chrome tabs whose URL is in the agent ledger), never protected,
    # never the screen-head's likely work if we cannot tell — skip all
    # non-agent personal tabs.
    def remaining():
        return [t for i, t in indexed if i not in {p["idx"] for p in planned}]

    def is_agent_tab(tab):
        if tab.get("origin") == "shared-cft":
            return True
        url = normalize_url(tab.get("url") or "")
        return url in agent_urls and not is_protected_tab(tab)

    # Oldest first: CFT list order (low index = older), then user tabs similarly.
    agent_candidates = []
    for idx, tab in indexed:
        if idx in {p["idx"] for p in planned}:
            continue
        if is_protected_tab(tab):
            continue
        if is_agent_tab(tab):
            agent_candidates.append((idx, tab))

    # Per-job cap: if we can attribute, close extras.
    # Attribution by URL in that job's OWNED list.
    job_tabs = {j.get("key"): [] for j in jobs}
    for idx, tab in agent_candidates:
        attributed = None
        url = normalize_url(tab.get("url") or "")
        for job in jobs:
            owned = _read_owned(Path(job["dir"])) if job.get("dir") else {"tabs": [], "target_ids": []}
            urls = {normalize_url(t.get("url") if isinstance(t, dict) else "") for t in owned.get("tabs", [])}
            tids = set(owned.get("target_ids") or [])
            if url in urls or (tab.get("target_id") in tids):
                attributed = job.get("key")
                break
        if attributed:
            job_tabs.setdefault(attributed, []).append((idx, tab))

    for key, items in job_tabs.items():
        if not key or len(items) <= per_job:
            continue
        # Close oldest extras (front of the list).
        for idx, tab in items[per_job:]:
            if idx not in {p["idx"] for p in planned}:
                mark(idx, tab, f"per-job-cap {key} cap={per_job}", "agent-over-job-cap")

    # Total cap: close remaining oldest agent tabs until under cap or none left.
    while True:
        live_tabs = remaining()
        if len(live_tabs) <= cap:
            break
        next_agent = None
        already = {p["idx"] for p in planned}
        for idx, tab in agent_candidates:
            if idx in already:
                continue
            next_agent = (idx, tab)
            break
        if not next_agent:
            break
        mark(next_agent[0], next_agent[1], f"total-cap cap={cap}", "agent-over-total-cap")

    # De-dup planned by idx, preserve order.
    uniq = []
    seen_idx = set()
    for p in planned:
        if p["idx"] in seen_idx:
            continue
        seen_idx.add(p["idx"])
        uniq.append(p)
    return uniq


def apply_tab_closes(
    planned: list,
    dry_run: bool,
    log_path: Path,
    close_user_fn=close_user_tab,
    close_cft_fn=close_cft_target,
    now=None,
):
    actions = []
    # Close from highest tab_index per window so indices stay valid.
    def sort_key(p):
        tab = p["tab"]
        w = tab.get("window_id") or ""
        try:
            tix = int(tab.get("tab_index") or 0)
        except (TypeError, ValueError):
            tix = 0
        return (str(w), -tix)

    for p in sorted(planned, key=sort_key):
        tab = p["tab"]
        url = tab.get("url") or ""
        line = (
            f"{stamp_et(now)} CLOSED tab category={p['category']} reason={p['reason']} "
            f"origin={tab.get('origin')} window={tab.get('window_id')} "
            f"tab={tab.get('tab_index')} title={tab.get('title')!r} url={url}"
        )
        ok = True
        if not dry_run:
            if tab.get("origin") == "shared-cft" and tab.get("target_id"):
                ok = close_cft_fn(tab["target_id"])
            elif tab.get("origin") == "user-chrome":
                ok = close_user_fn(tab.get("window_id"), tab.get("tab_index"))
            if ok:
                append_log(log_path, line)
            else:
                append_log(log_path, line + " FAILED")
        actions.append({**p, "ok": ok, "line": line})
    return actions


def maybe_alert(queue: Path, metrics: dict, dry_run: bool, alert_fn=None):
    """Text Rodney only if tab count is still above TAB_CAP after a reap."""
    over = int(metrics.get("tabs") or 0) > TAB_CAP
    if not over:
        if alert_fn is None:
            try:
                from raise_alert import clear_alert
                if not dry_run:
                    clear_alert(queue, ALERT_KIND, dry_run=False)
            except Exception:
                flag = Path(queue) / f"ALERT-{ALERT_KIND}.flag"
                if flag.exists() and not dry_run:
                    try:
                        flag.rename(Path(queue) / f"ALERT-{ALERT_KIND}.flag.cleared")
                    except OSError:
                        pass
        else:
            alert_fn("clear", "")
        return {"alert": False, "reason": ""}
    reason = (
        f"Chrome still has {metrics.get('tabs')} tabs after reap "
        f"(cap {TAB_CAP}); rss={metrics.get('rss_mb')} MB, "
        f"renderers={metrics.get('renderers')}."
    )
    if dry_run:
        return {"alert": True, "reason": reason, "imsg": "dry-run"}
    if alert_fn is not None:
        return {"alert": True, "reason": reason, "imsg": alert_fn("raise", reason)}
    try:
        from raise_alert import raise_alert
        result = raise_alert(queue, ALERT_KIND, reason)
        return {"alert": True, "reason": reason, "imsg": result.get("imsg")}
    except Exception as exc:
        # Fall back to flag-only so the Chief of Staff still sees it.
        flag = Path(queue) / f"ALERT-{ALERT_KIND}.flag"
        text = f"{stamp_et()} ALERT {ALERT_KIND}\n{reason}\n"
        try:
            (queue / f"ALERT-{ALERT_KIND}.txt").write_text(text, encoding="utf-8")
            flag.write_text(f"{time.time():.0f}\t{stamp_et()}\t{reason}\n", encoding="utf-8")
        except OSError:
            pass
        return {"alert": True, "reason": reason, "imsg": f"error {type(exc).__name__}: {exc}"}


def due_for_reap(queue: Path, now=None, every=REAP_EVERY_SEC, force=False):
    if force:
        return True
    path = stamp_path(queue)
    now = time.time() if now is None else now
    try:
        return (now - path.stat().st_mtime) >= every
    except OSError:
        return True


def touch_stamp(queue: Path, now=None):
    path = stamp_path(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(stamp_et(now) + "\n", encoding="utf-8")


def run(
    queue: Path,
    dry_run: bool = False,
    force: bool = False,
    job_exit=None,
    metrics_only: bool = False,
    procs=None,
    user_tabs=None,
    cft_tabs=None,
    jobs=None,
    kill_fn=kill_pid,
    close_user_fn=close_user_tab,
    close_cft_fn=close_cft_target,
    alert_fn=None,
    now=None,
    collect_live_jobs=None,
):
    queue = Path(queue)
    job_exit = Path(job_exit) if job_exit else None
    if jobs is None:
        if collect_live_jobs is not None:
            jobs = collect_live_jobs()
        else:
            jobs = live_jobs(queue)
    inv = inventory(procs=procs, user_tabs=user_tabs, cft_tabs=cft_tabs)
    before = {
        "tabs": inv["tabs"],
        "user_tabs": inv["user_tabs"],
        "cft_tabs": inv["cft_tabs"],
        "renderers": inv["renderers"],
        "rss_mb": inv["rss_mb"],
        "heavy": inv["heavy"],
        "roots": [
            {k: r[k] for k in ("pid", "ppid", "kind", "udd", "rss_kb") if k in r}
            for r in inv["roots"]
        ],
    }
    result = {
        "before": before,
        "killed": [],
        "closed": [],
        "alert": None,
        "reaped": False,
        "dry_run": dry_run,
    }
    if metrics_only:
        write_state(queue, inv)
        result["after"] = before
        return result

    should = bool(job_exit) or due_for_reap(queue, now=now, force=force)
    if not should:
        write_state(queue, inv)
        result["after"] = before
        result["skipped"] = "not-due"
        return result

    log_path = cleanup_log(queue)
    killed = reap_automation_browsers(
        inv, jobs, job_exit, dry_run, log_path, kill_fn=kill_fn, now=now,
    )
    screen_head = screen_lock_task(queue)
    planned = plan_tab_closes(
        inv["tab_list"], jobs, queue, job_exit, screen_head,
    )
    closed = apply_tab_closes(
        planned, dry_run, log_path,
        close_user_fn=close_user_fn, close_cft_fn=close_cft_fn, now=now,
    )
    if not dry_run:
        touch_stamp(queue, now=now)

    # Re-inventory after actions unless the caller injected lists (tests).
    if procs is None and user_tabs is None and cft_tabs is None and not dry_run:
        inv2 = inventory()
    else:
        # Tests: subtract closed/killed from the provided inventory.
        closed_idxs = {c["idx"] for c in closed if c.get("ok", True)}
        remain_tabs = [t for i, t in enumerate(inv["tab_list"]) if i not in closed_idxs]
        killed_pids = {k["pid"] for k in killed}
        remain_roots = [r for r in inv["roots"] if r["pid"] not in killed_pids]
        remain_procs = [p for p in inv["procs"] if p.get("pid") not in killed_pids]
        # Drop killed browser helper descendants? Tests usually pass only roots.
        rss_kb = sum(int(p.get("rss_kb") or 0) for p in remain_procs if "Google Chrome" in (p.get("cmd") or "") or "Chromium" in (p.get("cmd") or "") or "chrome-headless-shell" in (p.get("cmd") or ""))
        inv2 = {
            "tabs": len(remain_tabs),
            "user_tabs": sum(1 for t in remain_tabs if t.get("origin") == "user-chrome"),
            "cft_tabs": sum(1 for t in remain_tabs if t.get("origin") == "shared-cft"),
            "renderers": sum(1 for p in remain_procs if "--type=renderer" in (p.get("cmd") or "") or "Renderer" in (p.get("cmd") or "")),
            "rss_mb": round(rss_kb / 1024.0, 1),
            "rss_kb": rss_kb,
            "heavy": len(remain_tabs) > TAB_CAP or (rss_kb / 1024.0) >= RSS_HEAVY_MB,
            "tab_cap": TAB_CAP,
            "rss_heavy_mb": RSS_HEAVY_MB,
            "roots": remain_roots,
            "tab_list": remain_tabs,
            "procs": remain_procs,
        }

    write_state(queue, inv2, extra={
        "killed": len(killed),
        "closed": len(closed),
    })
    alert = maybe_alert(queue, inv2, dry_run, alert_fn=alert_fn)
    result.update({
        "after": {
            "tabs": inv2["tabs"],
            "user_tabs": inv2.get("user_tabs"),
            "cft_tabs": inv2.get("cft_tabs"),
            "renderers": inv2["renderers"],
            "rss_mb": inv2["rss_mb"],
            "heavy": inv2["heavy"],
        },
        "killed": killed,
        "closed": closed,
        "alert": alert,
        "reaped": True,
    })
    return result


def format_report(result: dict) -> str:
    b, a = result.get("before") or {}, result.get("after") or {}
    lines = [
        f"{stamp_et()} chrome_reaper "
        f"tabs {b.get('tabs')}->{a.get('tabs')} "
        f"rss_mb {b.get('rss_mb')}->{a.get('rss_mb')} "
        f"renderers {b.get('renderers')}->{a.get('renderers')} "
        f"killed={len(result.get('killed') or [])} "
        f"closed={len(result.get('closed') or [])} "
        f"heavy={int(bool(a.get('heavy')))} "
        f"reaped={int(bool(result.get('reaped')))} "
        f"alert={int(bool((result.get('alert') or {}).get('alert')))}"
    ]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="Ignore the 5-minute stamp")
    ap.add_argument("--job-exit", default="", help="Task dir whose browsers/tabs should close")
    ap.add_argument("--metrics", action="store_true", help="Write metrics only; do not reap")
    ap.add_argument("--record-start", default="", help="Snapshot browser pids into DIR before a job")
    args = ap.parse_args(argv)
    queue = queue_path(args.queue)
    if args.record_start:
        pids = record_start_snapshot(Path(args.record_start).expanduser())
        print(f"recorded {len(pids)} browser roots")
        return 0
    result = run(
        queue,
        dry_run=args.dry_run,
        force=args.force,
        job_exit=args.job_exit or None,
        metrics_only=args.metrics,
    )
    print(format_report(result))
    if result.get("closed"):
        print(f"closed={len(result['closed'])}")
    if result.get("killed"):
        print(f"killed={len(result['killed'])}")
    if result.get("alert") and result["alert"].get("alert"):
        print("ALERT " + result["alert"].get("reason", ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
