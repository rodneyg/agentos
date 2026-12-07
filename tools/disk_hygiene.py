#!/usr/bin/env python3
"""Central disk hygiene for the Mini (Rodney t1394u, Nov 25 2026 8:01 PM ET; PM-005 recurrence).

Why this exists: ~250 GiB filled in two weeks. 149 GiB sat in finished job folders in $HOME
(T-* and dated routine folders). disk_cleanup.py only treated a job as finished when RESULT.md
carried STATUS: SUCCESS/FAILED/BLOCKED/SUPERSEDED, so cloud jobs (RESULT.cloud.md + VERIFIED.md)
and jobs whose runner never wrote RESULT.md were never reaped. Hidden mkdtemp scratch trees
(.work.XXXXXX, .bp/.retry/.audit.XXXXXX holding pnpm stores, browsers and caches) did not match
any prune pattern, and TMPDIR copies (imsg-ro-*) were never retired.

One module, used by every lane (no per-agent rules):
  reap-job DIR [--key K]   completion hook (dispatch_pass.finish): drop rebuildable output now,
                           measure the job against its disk budget, flag it when over.
  sweep                    every finished job root: rebuildable output + mkdtemp scratch trees.
  retention                TMPDIR imsg copies, old job logs (gzip), old screenshots/recordings.
  growth-check             Slack #alerts when daily growth is high or free < floor + 2x worst day.
  cron                     sweep + retention + growth-check (launchd every 30 minutes).
Every deletion is logged with path and size to state/disk-hygiene.log.

Safety: never touches a path with an open file (one lsof pass), a live task, a git repo with
uncommitted, untracked, stashed or unpushed work, git-tracked directories, evidence/ (except the
age-based retention rules), PAUSED, profiles, LastPass, browser profiles, Documents and friends,
local-agent-lab, or anything outside $HOME job roots and the user TMPDIR.
"""
from __future__ import annotations

import argparse
import bisect
import datetime as dt
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
HOME = Path(os.environ.get("DISK_CLEANUP_HOME", str(Path.home())))
QUEUE = Path(os.environ.get("AGENT_QUEUE", str(HOME / "agent-queue")))
STATE = QUEUE / "state"
LOG = STATE / "disk-hygiene.log"
BUDGET_TSV = STATE / "job-disk.tsv"
APPROVAL = STATE / "disk-approval-list.tsv"
ALERT_STATE = STATE / "disk-growth-alert.json"
HISTORY = STATE / "disk-free.tsv"
TMPDIR = Path(os.environ.get("DISK_HYGIENE_TMPDIR", os.environ.get("TMPDIR", "/tmp")))
EVENTS = QUEUE / "events.log"

MIN_FREE_GIB = 10.0
JOB_BUDGET_GIB = float(os.environ.get("DISK_HYGIENE_JOB_BUDGET_GIB", "1.0"))
FINISH_GRACE_SECONDS = 2 * 3600  # scratch trees wait 2h after finish (verifier, follow-ons)
UNFINISHED_IDLE_SECONDS = 72 * 3600  # no finish record + idle 3 days: rebuildable output only
GROWTH_ALERT_GIB_PER_DAY = 25.0
ALERT_COOLDOWN_SECONDS = 6 * 3600
WORST_DAY_WINDOW_DAYS = 7
IMSG_COPY_AGE_SECONDS = 6 * 3600
LOG_GZIP_AGE_SECONDS = 7 * 86400
LOG_GZIP_MIN_BYTES = 1 * 1024 * 1024
MEDIA_RETENTION_SECONDS = 30 * 86400  # screenshots/recordings outside evidence/
EVIDENCE_MEDIA_RETENTION_SECONDS = 60 * 86400  # proof screenshots kept twice as long
CODEX_SESSION_GZIP_AGE_SECONDS = 14 * 86400

# Regenerable output. A directory with one of these names is deleted unless git tracks files in it.
REBUILDABLE = {
    "node_modules", ".next", ".nuxt", ".svelte-kit", ".turbo", ".expo", ".parcel-cache", ".vite",
    "dist", "build", "out", "coverage", ".nyc_output", "DerivedData", ".gradle", "Pods", ".build",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".venv", "venv",
    "pnpm-store", ".pnpm-store", "npm-cache", "pnpm-cache", "yarn-cache", "bun-cache", ".npm",
    "swift-cache", "module-cache", "metro-cache", "uv-cache", "pip-cache", "tiktoken-cache",
    "playwright-report", "test-results", "blob-report", "playwright-browsers", "ms-playwright",
    ".pio", ".tool-cache", "node-compile-cache",
}
# Generic output names are only rebuildable next to a project manifest (else they may be a deliverable).
GENERIC_OUTPUT = {"dist", "build", "out", "coverage", ".build"}
MANIFESTS = ("package.json", "pyproject.toml", "setup.py", "Package.swift", "Cargo.toml", "build.gradle",
             "build.gradle.kts", "platformio.ini", "Makefile", "go.mod", "tsconfig.json", "vite.config.ts",
             "next.config.js", "next.config.mjs")
# mkdtemp scratch trees: .work.aB3dE9, .bp.XXXXXX, tmp.Bx9FBl, .sweep.XXXX, .phantom-work.aUJrjMxq
SCRATCH_RE = re.compile(r"^(?:\.[A-Za-z0-9_-]{1,40}|tmp)\.[A-Za-z0-9_]{6,10}$")
KEEP_NAMES = {"evidence", "screenshots", ".git", "retained", "proof"}
MEDIA_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".mov", ".webm", ".mkv", ".m4a", ".wav"}
HOME_JOB_DATE = re.compile(r"-(?:0[1-9]|1[0-2])[0-3]\d[a-z]?$")
TASK_ID = re.compile(r"(T-\d+)")
FINISHED_STATUS = {"SUCCESS", "FAILED", "BLOCKED", "SUPERSEDED", "DONE", "PARTIAL", "CANCELLED"}

PROTECTED = [
    HOME / "Documents", HOME / "Desktop", HOME / "Pictures", HOME / "Movies", HOME / "Music",
    HOME / "Downloads", HOME / "Work", HOME / "Library", HOME / "LastPass", HOME / ".lastpass",
    HOME / "local-agent-lab", HOME / ".ollama", HOME / ".ssh", HOME / ".gnupg", HOME / ".config",
    QUEUE / "profiles", QUEUE / "PAUSED", QUEUE / "known-good", QUEUE / "events.log",
    QUEUE / "TASKS.tsv", QUEUE / "dispatch", QUEUE / "state",
]


# ---------------------------------------------------------------- basics
def now_et() -> dt.datetime:
    return dt.datetime.now(ET)


def stamp() -> str:
    return now_et().strftime("%Y-%m-%d %H:%M:%S ET")


def gib(n: int | float) -> float:
    return float(n) / (1024 ** 3)


def free_gib() -> float:
    sim = os.environ.get("DISK_GUARD_SIMULATE_FREE_GIB")
    if sim:
        return float(sim)
    return gib(shutil.disk_usage(str(HOME)).free)


def size_bytes(path: Path) -> int:
    try:
        out = subprocess.run(["du", "-sk", str(path)], capture_output=True, text=True, timeout=600)
        return int(out.stdout.split()[0]) * 1024
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        total = 0
        for root, _dirs, files in os.walk(path):
            for f in files:
                try:
                    total += os.lstat(os.path.join(root, f)).st_blocks * 512
                except OSError:
                    pass
        return total


def is_protected(path: Path) -> bool:
    p = Path(os.path.abspath(path))
    for prot in PROTECTED:
        try:
            p.relative_to(prot)
            return True
        except ValueError:
            continue
    name = p.name.lower()
    return "lastpass" in name or name in {"paused", "chrome-profile", "user-data-dir"}


def append_log(rows: list[list[str]]) -> None:
    if not rows:
        return
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as fh:
        for r in rows:
            fh.write("\t".join(str(x).replace("\t", " ").replace("\n", " ") for x in r) + "\n")


def event(name: str, detail: str) -> None:
    try:
        with EVENTS.open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp()}\tdisk-hygiene\t{name}\t{detail}\n")
    except OSError:
        pass


# ---------------------------------------------------------------- open files and live jobs
class OpenSet:
    """Sorted list of every path the user's processes hold open (files and cwds)."""

    def __init__(self, paths: list[str] | None = None):
        self.failed = False
        if paths is None:
            paths = self._scan()
        self.paths = sorted(set(paths))

    def _scan(self) -> list[str]:
        try:
            proc = subprocess.run(["lsof", "-nP", "-w", "-u", str(os.getuid()), "-Fn"],
                                  capture_output=True, text=True, timeout=180)
            out = proc.stdout
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        paths = [line[1:] for line in out.splitlines() if line.startswith("n/")]
        if not paths:
            self.failed = True  # cannot prove anything is unused: hold everything
        return paths

    def holds(self, path: Path) -> bool:
        if self.failed:
            return True
        base = os.path.abspath(path)
        i = bisect.bisect_left(self.paths, base)
        while i < len(self.paths):
            cand = self.paths[i]
            if cand == base or cand.startswith(base + "/"):
                return True
            if not cand.startswith(base):
                break
            i += 1  # e.g. base "/a/node" vs "/a/node_modules": keep scanning siblings with the prefix
        return False


def live_task_ids() -> set[str]:
    try:
        sys.path.insert(0, str(QUEUE / "tools"))
        import disk_cleanup  # type: ignore
        return set(disk_cleanup.live_task_ids())
    except Exception:
        return set()


# ---------------------------------------------------------------- finished-job detection
def _first_status(path: Path) -> str:
    try:
        for line in path.read_text(errors="replace").splitlines()[:20]:
            s = line.strip()
            if s.upper().startswith("STATUS:"):
                return s.split(":", 1)[1].strip().upper().split()[0] if s.split(":", 1)[1].strip() else ""
            if s.upper().startswith("VERDICT:"):
                return "DONE"
        first = path.read_text(errors="replace").strip().splitlines()[0].strip().upper()
        return first if first in FINISHED_STATUS else ""
    except (OSError, IndexError):
        return ""


def _outcome_keys() -> set[str]:
    keys: set[str] = set()
    for p in (QUEUE / "dispatch" / "outcomes.tsv", QUEUE / "state" / "outcomes.tsv"):
        try:
            for line in p.read_text(errors="replace").splitlines():
                k = line.split("\t", 1)[0].strip()
                if k:
                    keys.add(k)
        except OSError:
            continue
    return keys


def finish_time(job: Path, outcome_keys: set[str] | None = None) -> float | None:
    """Epoch when the job finished, or None if it has no finish record.

    Any of: VERIFIED.md (dispatch_pass.finish writes it for every lane), claimed/<key>/verified.md,
    a dispatch outcomes.tsv row, RESULT.md / RESULT.cloud.md with a finished status, or a folder
    under completed/ superseded/ cancelled/.
    """
    times: list[float] = []
    for name in ("VERIFIED.md", "RESULT.md", "RESULT.cloud.md"):
        p = job / name
        if p.is_file():
            if name == "VERIFIED.md" or _first_status(p) in FINISHED_STATUS:
                try:
                    times.append(p.stat().st_mtime)
                except OSError:
                    pass
    tid = TASK_ID.match(job.name)
    key = tid.group(1) if tid else job.name
    claimed = QUEUE / "dispatch" / "claimed" / key / "verified.md"
    if claimed.is_file():
        times.append(claimed.stat().st_mtime)
    if outcome_keys is not None and key in outcome_keys and not times:
        times.append(_newest_mtime_shallow(job))
    if any(part in {"completed", "superseded", "cancelled"} for part in job.parts[-2:-1]):
        times.append(_newest_mtime_shallow(job))
    if not times and (job / "RESULT.md").is_file():
        # Routine folders (pr-refresh-1117, code-*-1117) write a free-form RESULT.md with no STATUS line.
        # A result that has sat untouched for 3 days is finished work.
        newest = _newest_mtime_shallow(job)
        if time.time() - newest >= UNFINISHED_IDLE_SECONDS:
            times.append(newest)
    return max(times) if times else None


def _newest_mtime_shallow(path: Path) -> float:
    newest = 0.0
    try:
        newest = path.stat().st_mtime
        for child in path.iterdir():
            try:
                newest = max(newest, child.lstat().st_mtime)
            except OSError:
                continue
    except OSError:
        pass
    return newest


def is_home_job_dir(name: str) -> bool:
    return name.startswith("T-") or name.startswith("pr-refresh") or bool(HOME_JOB_DATE.search(name))


def job_roots() -> list[Path]:
    roots: list[Path] = []
    try:
        for e in HOME.iterdir():
            if e.is_dir() and not e.is_symlink() and is_home_job_dir(e.name) and not is_protected(e):
                roots.append(e)
    except OSError:
        pass
    for base in ("ready", "completed", "parked", "cancelled", "superseded"):
        d = QUEUE / base
        if d.is_dir():
            roots.extend(e for e in d.iterdir() if e.is_dir() and not e.is_symlink() and e.name.startswith("T-"))
    return roots


# ---------------------------------------------------------------- git safety
def _git(args: list[str], cwd: Path) -> tuple[int, str]:
    try:
        p = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=60)
        return p.returncode, p.stdout
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


def repo_has_unsaved_work(repo: Path) -> str:
    """'' when the repo is clean and fully pushed; otherwise the reason to keep it."""
    rc, out = _git(["status", "--porcelain", "--untracked-files=normal"], repo)
    if rc != 0:
        return "git-status-failed"
    if out.strip():
        return "uncommitted-or-untracked"
    rc, out = _git(["stash", "list"], repo)
    if rc == 0 and out.strip():
        return "stash"
    rc, remotes = _git(["remote"], repo)
    rc2, head = _git(["rev-parse", "--verify", "-q", "HEAD"], repo)
    if not remotes.strip():
        return "no-remote" if head.strip() else ""
    rc, out = _git(["log", "--branches", "--not", "--remotes", "-1", "--format=%H"], repo)
    if rc != 0:
        return "git-log-failed"
    if out.strip():
        return "unpushed-commits"
    # detached HEAD with commits that no remote branch contains
    if head.strip():
        rc, out = _git(["branch", "-r", "--contains", head.strip()], repo)
        if rc == 0 and not out.strip():
            rc, br = _git(["symbolic-ref", "-q", "HEAD"], repo)
            if not br.strip():
                return "detached-unpushed"
    return ""


def repos_inside(path: Path, depth: int = 5) -> list[Path]:
    found: list[Path] = []

    def walk(d: Path, lvl: int) -> None:
        if lvl > depth:
            return
        try:
            entries = list(d.iterdir())
        except OSError:
            return
        if any(e.name == ".git" for e in entries):
            found.append(d)
        for e in entries:
            if e.is_dir() and not e.is_symlink() and e.name not in REBUILDABLE and e.name != ".git":
                walk(e, lvl + 1)

    walk(path, 0)
    return found


def git_tracks(path: Path) -> bool:
    parent = path.parent
    rc, top = _git(["rev-parse", "--show-toplevel"], parent)
    if rc != 0 or not top.strip():
        return False
    rc, out = _git(["ls-files", "--", path.name], parent)
    return bool(out.strip())


def scratch_keep_reason(path: Path, job: Path) -> str:
    for repo in repos_inside(path):
        why = repo_has_unsaved_work(repo)
        if why:
            return f"{why}:{repo}"
    for ref in ("RESULT.md", "RESULT.cloud.md", "VERIFIED.md"):
        try:
            if path.name in (job / ref).read_text(errors="replace"):
                return f"referenced-by-{ref}"
        except OSError:
            continue
    return ""


# ---------------------------------------------------------------- artifact discovery
def find_artifacts(job: Path, include_scratch: bool) -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []

    def walk(d: Path, lvl: int) -> None:
        if lvl > 8:
            return
        try:
            entries = list(d.iterdir())
        except OSError:
            return
        for e in entries:
            if e.is_symlink() or not e.is_dir() or e.name in KEEP_NAMES or is_protected(e):
                continue
            if e.name in REBUILDABLE:
                if e.name in GENERIC_OUTPUT and not (any((d / m).exists() for m in MANIFESTS)
                                                     or any(d.glob("*.xcodeproj"))):
                    walk(e, lvl + 1)
                    continue
                found.append((e, "rebuildable"))
                continue
            if include_scratch and SCRATCH_RE.match(e.name):
                found.append((e, "scratch"))
                continue
            walk(e, lvl + 1)

    walk(job, 0)
    return found


# ---------------------------------------------------------------- reaping
def reap(job: Path, *, dry_run: bool, include_scratch: bool, opens: OpenSet, mode: str,
         live_ids: set[str] | None = None) -> tuple[int, list[list[str]]]:
    rows: list[list[str]] = []
    freed = 0
    tid = TASK_ID.match(job.name)
    if live_ids and tid and tid.group(1) in live_ids:
        return 0, [[stamp(), mode, "skip", str(job), "0.000", "job", "live-task"]]
    for path, kind in find_artifacts(job, include_scratch):
        if opens.holds(path):
            rows.append([stamp(), mode, "skip", str(path), "", kind, "open-file"])
            continue
        if kind == "rebuildable":
            if git_tracks(path):
                rows.append([stamp(), mode, "skip", str(path), "", kind, "git-tracked"])
                continue
        else:
            why = scratch_keep_reason(path, job)
            if why:
                rows.append([stamp(), mode, "skip", str(path), "", kind, why])
                continue
        n = size_bytes(path)
        if not dry_run:
            shutil.rmtree(path, ignore_errors=True)
            if path.exists():
                rows.append([stamp(), mode, "partial", str(path), f"{gib(n):.3f}", kind, "rmtree-left-files"])
                n = max(0, n - size_bytes(path))
        freed += n
        rows.append([stamp(), mode, "would-delete" if dry_run else "deleted", str(path), f"{gib(n):.3f}", kind, ""])
    return freed, rows


def record_budget(job: Path, key: str, before: int, after: int, budget_gib: float | None = None) -> bool:
    budget_gib = JOB_BUDGET_GIB if budget_gib is None else budget_gib
    over = gib(after) > budget_gib
    new = not BUDGET_TSV.exists()
    BUDGET_TSV.parent.mkdir(parents=True, exist_ok=True)
    with BUDGET_TSV.open("a", encoding="utf-8") as fh:
        if new:
            fh.write("time_et\tkey\tjob_dir\tbefore_gib\tafter_gib\tbudget_gib\tover_budget\n")
        fh.write(f"{stamp()}\t{key}\t{job}\t{gib(before):.3f}\t{gib(after):.3f}\t{budget_gib:.1f}\t{int(over)}\n")
    if over:
        event("job-disk-over-budget", f"key={key} after_gib={gib(after):.2f} budget_gib={budget_gib:.1f}")
        add_approval(job, gib(after), f"job {key} is {gib(after):.2f} GiB after reaping rebuildable output "
                     f"(budget {budget_gib:.1f} GiB); what is left is source, evidence or unpushed work")
    return over


def add_approval(path: Path, size_gib: float, reason: str, risk: str = "review") -> None:
    header = "path\tsize_gib\twhat\twhy_it_looks_unneeded\trisk\taction\tdeleted_gib\tnotes\trecorded_at\n"
    existing = ""
    try:
        existing = APPROVAL.read_text(encoding="utf-8")
    except OSError:
        pass
    for line in existing.splitlines():
        cols = line.split("\t")
        if cols and cols[0] == str(path) and len(cols) > 5 and cols[5] in ("pending-approval", "left-in-place"):
            return
    with APPROVAL.open("a", encoding="utf-8") as fh:
        if not existing:
            fh.write(header)
        fh.write(f"{path}\t{size_gib:.2f}\t{path.name}\t{reason}\t{risk}\tpending-approval\t\tdisk_hygiene\t"
                 f"{now_et().strftime('%Y-%m-%d %H:%M:%S %Z')}\n")


def reap_job(job: Path, key: str = "", dry_run: bool = False, opens: OpenSet | None = None) -> dict:
    """Completion hook: rebuildable output only (scratch waits for the sweep grace period)."""
    key = key or (TASK_ID.match(job.name).group(1) if TASK_ID.match(job.name) else job.name)
    if not job.is_dir() or is_protected(job):
        return {"key": key, "freed_gib": 0.0, "skipped": "missing-or-protected"}
    opens = opens or OpenSet()
    before = size_bytes(job)
    freed, rows = reap(job, dry_run=dry_run, include_scratch=False, opens=opens, mode="reap-job")
    after = before - freed if dry_run else size_bytes(job)
    append_log(rows)
    over = record_budget(job, key, before, after) if not dry_run else gib(after) > JOB_BUDGET_GIB
    return {"key": key, "before_gib": round(gib(before), 3), "after_gib": round(gib(after), 3),
            "freed_gib": round(gib(freed), 3), "freed_bytes": freed, "over_budget": over}


def sweep(dry_run: bool = False, now: float | None = None, opens: OpenSet | None = None) -> dict:
    now = time.time() if now is None else now
    opens = opens or OpenSet()
    live = live_task_ids()
    outcomes = _outcome_keys()
    before_free = free_gib()
    total = 0
    jobs = 0
    all_rows: list[list[str]] = []
    done = _load_reaped()
    for job in job_roots():
        ft = finish_time(job, outcomes)
        newest = _newest_mtime_shallow(job)
        if done.get(str(job)) == round(newest, 1):
            continue  # reaped already and nothing changed since
        if ft is not None:
            if now - ft < FINISH_GRACE_SECONDS or now - newest < FINISH_GRACE_SECONDS:
                continue
            include_scratch = True
        else:
            if now - newest < UNFINISHED_IDLE_SECONDS:
                continue
            include_scratch = False  # unfinished: only regenerable output, never clones
        freed, rows = reap(job, dry_run=dry_run, include_scratch=include_scratch, opens=opens,
                           mode="sweep-dry" if dry_run else "sweep", live_ids=live)
        all_rows.extend(r for r in rows if r[2] != "skip" or r[6] not in ("open-file",))
        if not dry_run and include_scratch and not any(r[2] == "skip" for r in rows):
            done[str(job)] = round(_newest_mtime_shallow(job), 1)
        if freed:
            jobs += 1
            total += freed
    append_log(all_rows)
    if not dry_run:
        _save_reaped(done)
    after_free = free_gib()
    summary = {"mode": "dry-run" if dry_run else "real", "jobs": jobs, "freed_gib": round(gib(total), 3),
               "before_free_gib": round(before_free, 2), "after_free_gib": round(after_free, 2)}
    append_log([[stamp(), "sweep-summary", json.dumps(summary)]])
    return summary


REAPED = STATE / "disk-hygiene-reaped.json"


def _load_reaped() -> dict:
    try:
        return json.loads(REAPED.read_text())
    except (OSError, ValueError):
        return {}


def _save_reaped(done: dict) -> None:
    REAPED.parent.mkdir(parents=True, exist_ok=True)
    tmp = REAPED.with_name(".disk-hygiene-reaped.tmp")
    tmp.write_text(json.dumps(done))
    tmp.replace(REAPED)


# ---------------------------------------------------------------- retention
def retention(dry_run: bool = False, now: float | None = None, opens: OpenSet | None = None) -> dict:
    now = time.time() if now is None else now
    opens = opens or OpenSet()
    rows: list[list[str]] = []
    freed = 0
    # 1) TMPDIR read-only copies of the Messages database (private data and 0.7 GiB each).
    try:
        for d in TMPDIR.glob("imsg-ro-*"):
            try:
                age = now - d.stat().st_mtime
            except OSError:
                continue
            if age < IMSG_COPY_AGE_SECONDS or opens.holds(d):
                continue
            n = size_bytes(d)
            if not dry_run:
                shutil.rmtree(d, ignore_errors=True) if d.is_dir() else d.unlink(missing_ok=True)
            freed += n
            rows.append([stamp(), "retention", "would-delete" if dry_run else "deleted", str(d), f"{gib(n):.3f}", "imsg-tmp-copy", ""])
    except OSError:
        pass
    # 2) Job logs older than 7 days: gzip in place (kept, ~10x smaller).
    # 3) Screenshots and recordings in finished jobs older than 30 days: delete unless RESULT/VERIFIED names them.
    outcomes = _outcome_keys()
    for job in job_roots():
        ft = finish_time(job, outcomes)
        if ft is None or now - ft < FINISH_GRACE_SECONDS:
            continue
        refs = ""
        for ref in ("RESULT.md", "RESULT.cloud.md", "VERIFIED.md"):
            try:
                refs += (job / ref).read_text(errors="replace")
            except OSError:
                pass
        for root, dirs, files in os.walk(job):
            dirs[:] = [x for x in dirs if x not in REBUILDABLE and x != ".git" and not SCRATCH_RE.match(x)]
            for f in files:
                p = Path(root) / f
                try:
                    st = p.lstat()
                except OSError:
                    continue
                age = now - st.st_mtime
                if f.endswith(".log") and age > LOG_GZIP_AGE_SECONDS and st.st_size >= LOG_GZIP_MIN_BYTES:
                    if opens.holds(p):
                        continue
                    if not dry_run:
                        gz = p.with_name(p.name + ".gz")
                        with p.open("rb") as src, gzip.open(gz, "wb") as dst:
                            shutil.copyfileobj(src, dst)
                        os.utime(gz, (st.st_atime, st.st_mtime))
                        p.unlink()
                        freed += max(0, st.st_size - gz.stat().st_size)
                    rows.append([stamp(), "retention", "would-gzip" if dry_run else "gzipped", str(p), f"{gib(st.st_size):.3f}", "job-log", ""])
                elif p.suffix.lower() in MEDIA_SUFFIXES and age > (
                        EVIDENCE_MEDIA_RETENTION_SECONDS if ("evidence" in p.parts or "proof" in p.parts)
                        else MEDIA_RETENTION_SECONDS):
                    if f in refs or opens.holds(p):
                        continue
                    if not dry_run:
                        p.unlink(missing_ok=True)
                    freed += st.st_blocks * 512
                    rows.append([stamp(), "retention", "would-delete" if dry_run else "deleted", str(p), f"{gib(st.st_blocks * 512):.3f}", "old-media", ""])
    # 4) Codex session rollouts older than 14 days: gzip (history kept).
    sessions = HOME / ".codex" / "sessions"
    if sessions.is_dir():
        for p in sessions.rglob("*.jsonl"):
            try:
                st = p.stat()
            except OSError:
                continue
            if now - st.st_mtime < CODEX_SESSION_GZIP_AGE_SECONDS or opens.holds(p):
                continue
            if not dry_run:
                gz = p.with_name(p.name + ".gz")
                with p.open("rb") as src, gzip.open(gz, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                os.utime(gz, (st.st_atime, st.st_mtime))
                p.unlink()
                freed += max(0, st.st_size - gz.stat().st_size)
            rows.append([stamp(), "retention", "would-gzip" if dry_run else "gzipped", str(p), f"{gib(st.st_size):.3f}", "codex-session", ""])
    append_log(rows)
    return {"items": len(rows), "freed_gib": round(gib(freed), 3), "mode": "dry-run" if dry_run else "real"}


# ---------------------------------------------------------------- growth alert
def load_history(path: Path = HISTORY) -> list[tuple[dt.datetime, float]]:
    out: list[tuple[dt.datetime, float]] = []
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        cols = line.split("\t")
        if len(cols) < 2 or not cols[0][:4].isdigit():
            continue
        try:
            t = dt.datetime.strptime(cols[0].replace(" ET", "").strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET)
            out.append((t, float(cols[1])))
        except ValueError:
            continue
    out.sort(key=lambda x: x[0])
    return out


def drawdown(samples: list[float]) -> float:
    """Largest drop in free space from a running peak (GiB consumed before cleanup caught up)."""
    peak = None
    worst = 0.0
    for v in samples:
        peak = v if peak is None or v > peak else peak
        worst = max(worst, peak - v)
    return worst


def growth_stats(hist: list[tuple[dt.datetime, float]], now: dt.datetime) -> dict:
    last24 = [v for t, v in hist if now - t <= dt.timedelta(hours=24)]
    by_day: dict[str, list[float]] = {}
    for t, v in hist:
        if now - t <= dt.timedelta(days=WORST_DAY_WINDOW_DAYS):
            by_day.setdefault(t.strftime("%Y-%m-%d"), []).append(v)
    days = {d: round(drawdown(v), 2) for d, v in by_day.items()}
    worst = max(days.values()) if days else 0.0
    return {"growth_24h_gib": round(drawdown(last24), 2), "worst_day_gib": worst, "days": days}


def growth_check(post: bool = True, now: dt.datetime | None = None, free: float | None = None,
                 hist: list[tuple[dt.datetime, float]] | None = None, poster=None) -> dict:
    now = now or now_et()
    free = free_gib() if free is None else free
    stats = growth_stats(load_history() if hist is None else hist, now)
    required = MIN_FREE_GIB + 2.0 * stats["worst_day_gib"]
    reasons = []
    if stats["growth_24h_gib"] > GROWTH_ALERT_GIB_PER_DAY:
        reasons.append(f"disk use grew {stats['growth_24h_gib']:.1f} GiB in the last 24h (alert above {GROWTH_ALERT_GIB_PER_DAY:.0f})")
    if free < required:
        reasons.append(f"free space {free:.1f} GiB is under floor + 2x worst day ({MIN_FREE_GIB:.0f} + 2x{stats['worst_day_gib']:.1f} = {required:.1f} GiB)")
    result = {"free_gib": round(free, 2), "required_gib": round(required, 2), **stats, "alert": bool(reasons), "posted": False}
    if not reasons:
        return result
    try:
        st = json.loads(ALERT_STATE.read_text())
    except (OSError, ValueError):
        st = {}
    sig = "|".join(sorted(r.split(" ")[0] + r.split(" ")[1] for r in reasons))
    last = float(st.get("last_post_epoch", 0))
    if st.get("sig") == sig and now.timestamp() - last < ALERT_COOLDOWN_SECONDS:
        result["suppressed"] = "cooldown"
        return result
    try:
        import slack_format
        text = slack_format.compose(
            "Disk alert",
            status="warning",
            bullets=reasons + ["Top items waiting on approval are in the disk approval list."],
        )
    except Exception:
        text = "Mac Mini disk: " + "; ".join(reasons) + ". Top items waiting on approval are in the disk approval list."
    result["text"] = text
    if not post:
        return result  # preview only: no event, no cooldown stamp
    if post:
        try:
            if poster is None:
                sys.path.insert(0, str(QUEUE / "tools"))
                import slack_rate  # type: ignore
                def poster(channel, body):
                    return slack_rate.submit(channel, body, queue=QUEUE)
            posted = poster("alerts", text)
            result["posted"] = bool(posted) if not isinstance(posted, dict) else bool(posted.get("posted"))
            if isinstance(posted, dict):
                result["slack_status"] = posted.get("status")
        except Exception as error:  # queued by slack_post on failure; record and move on
            result["post_error"] = type(error).__name__
    event("disk-growth-alert", text)
    ALERT_STATE.parent.mkdir(parents=True, exist_ok=True)
    ALERT_STATE.write_text(json.dumps({"sig": sig, "last_post_epoch": now.timestamp(), "text": text}))
    result["text"] = text
    return result


_LOCK_FH = None


def _take_lock() -> bool:
    """One sweep at a time (launchd every 30 min plus manual runs)."""
    global _LOCK_FH
    import fcntl
    STATE.mkdir(parents=True, exist_ok=True)
    _LOCK_FH = open(STATE / "disk-hygiene.lock", "w")
    try:
        fcntl.flock(_LOCK_FH, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- cli
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("reap-job"); r.add_argument("dir"); r.add_argument("--key", default=""); r.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("sweep"); s.add_argument("--dry-run", action="store_true")
    t = sub.add_parser("retention"); t.add_argument("--dry-run", action="store_true")
    g = sub.add_parser("growth-check"); g.add_argument("--no-post", action="store_true")
    c = sub.add_parser("cron"); c.add_argument("--dry-run", action="store_true"); c.add_argument("--no-post", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd in ("sweep", "cron", "retention") and not _take_lock():
        print(json.dumps({"skipped": "another disk_hygiene sweep is running"}))
        return 0
    if a.cmd == "reap-job":
        print(json.dumps(reap_job(Path(a.dir), a.key, a.dry_run)))
    elif a.cmd == "sweep":
        print(json.dumps(sweep(a.dry_run)))
    elif a.cmd == "retention":
        print(json.dumps(retention(a.dry_run)))
    elif a.cmd == "growth-check":
        print(json.dumps(growth_check(post=not a.no_post)))
    elif a.cmd == "cron":
        opens = OpenSet()
        print(json.dumps({"sweep": sweep(a.dry_run, opens=opens), "retention": retention(a.dry_run, opens=opens),
                          "growth": growth_check(post=not (a.no_post or a.dry_run))}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
