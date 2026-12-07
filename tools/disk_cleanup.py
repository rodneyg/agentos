#!/usr/bin/env python3
"""Prune raw PR-media captures and regenerable caches from finished Mini tasks.

Scheduled by launchd every 20 minutes. Never touches running tasks,
personal files, LastPass, browser profiles, Messages, stripe-helper, Luma, or
Ollama models. Nested node_modules and build folders in finished tasks are
pruned as soon as RESULT.md exists; raw work/run/capture dirs still wait 2 hours.
"""
from __future__ import annotations

import argparse
import datetime as dt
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
MIN_FREE_GIB = 10.0
PROACTIVE_GIB = 15.0  # start aggressive prune before the launch floor
LOG = QUEUE / "tools" / "disk-cleanup.log"
DRY_RUN_LOG = QUEUE / "tools" / "disk-cleanup.dry-run.log"
KEEP_SNAPSHOTS = 15
SCRATCH_AGE_SECONDS = 48 * 3600
LOG_ROTATE_BYTES = 8 * 1024 * 1024
LOG_ROTATE_KEEP_BYTES = 1 * 1024 * 1024
COMPRESSED_LOG_AGE_SECONDS = 14 * 86400
# MO-16: retention is tunable in state/disk-retention.json (shared with disk_guard).
try:
    import json as _json
    _ret = _json.loads((QUEUE / "state" / "disk-retention.json").read_text())
    SCRATCH_AGE_SECONDS = int(float(_ret.get("scratch_age_hours", 48)) * 3600)
    LOG_ROTATE_BYTES = int(float(_ret.get("log_rotate_mb", 8)) * 1024 * 1024)
except (OSError, ValueError, TypeError, AttributeError):
    pass
QUEUE_SCRATCH_RELS = (
    "scratch",
    "tmp",
    "tmp-oe",
    "state/axe-scratch",
    "state/drive-upload-tmp",
)
# Live event stream and ledger-like logs must not be truncated or deleted.
QUEUE_LOG_NEVER_ROTATE = {
    "events.log",
    "TASKS.tsv",
    "CHANGES.tsv",
}


def events_log_paths(root: Path | None = None) -> list[Path]:
    """Current events.log plus any rotated/archived copies, newest first.

    Proofs and watches must use this (or equivalent) so a future rotation cannot
    hide dispatch-reroute / board-steps lines. events.log itself is never rotated
    (QUEUE_LOG_NEVER_ROTATE); rotated names are still included if they exist.
    """
    root = Path(root or QUEUE)
    cur = root / "events.log"
    found = []
    if cur.is_file():
        found.append(cur)
    try:
        extras = [p for p in root.iterdir()
                  if p.is_file() and p.name.startswith("events.log.") or (
                      p.name.startswith("events.log") and p != cur)]
        extras = [p for p in extras if p.name.startswith("events.log") and p.resolve() != cur.resolve()]
        extras.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        found.extend(extras)
    except OSError:
        pass
    return found


FINISHED = {"SUCCESS", "FAILED", "BLOCKED", "SUPERSEDED"}
AGE_SECONDS = 2 * 3600
TASK_ID = re.compile(r"(T-\d+)")
# Finished routine job folders in $HOME that are not named T-*.
# pr-refresh-1120b was missed on Nov 20 because task_roots only scanned T-*.
HOME_JOB_DATE = re.compile(r"-(?:0[1-9]|1[0-2])[0-3]\d[a-z]?$")
HOME_JOB_IDLE = 60 * 60
BUILD_CACHE_NAMES = {
    "node_modules",
    ".next",
    ".turbo",
    ".cache",
    "npm-cache",
    "pnpm-cache",
    "yarn-cache",
    "playwright-report",
    "test-results",
    "blob-report",
    "coverage",
    "build",
    "dist",
    "out",
    ".expo",
    ".parcel-cache",
    ".vite",
}

KEEP_DIRS = {"evidence", "screenshots"}
RAW_EXACT = {
    "node_modules",
    ".next",
    ".turbo",
    ".cache",
    "npm-cache",
    "pnpm-cache",
    "yarn-cache",
    "playwright-report",
    "test-results",
    "blob-report",
    "coverage",
    "phantom-venv",
    "pip-cache",
    ".venv",
    "venv",
    "tmp",
    "scratch",
    "worktree",
    "clone",
    "run",
}
# Regenerable build artifacts, including ones nested under a repo checkout.
# These may be deleted as soon as a task has a finished RESULT.md.
NESTED_RAW = RAW_EXACT | {
    "build",
    "dist",
    "out",
    ".expo",
    ".parcel-cache",
    ".vite",
    "hf",
    "adapters",
    "artifacts",
    "checkpoints",
    "checkpoint",
    "models",
    "datasets",
    "dataset",
    "uv-cache",
    "env",
    "python",
    "pio",
    "host-venv",
    "baseline",
    "mlx-images",
    "tiktoken-cache",
    "__pycache__",
}
RAW_PREFIXES = (
    "capture.",
    "capture-",
    "work.",
    "work-",
    "run.",
    "frames-",
    "tmp.",
    "tmp-",
    "playwright",
    "pw-",
    # Nov 24 2026 7:10 PM ET: mkdtemp scratch trees from test sweeps (.sweep.XXXX, 0.5-2.6 GiB each, 26 found)
    # were never pruned, free space fell under the 10 GiB floor and the dispatcher deferred every launch.
    ".sweep.",
)
RAW_SUFFIXES = ("-frames",)

PROTECTED_PREFIXES = [
    HOME / "Work",
    HOME / "Documents",
    HOME / "Desktop",
    HOME / "Pictures",
    HOME / "Movies",
    HOME / "Music",
    HOME / "Downloads",
    HOME / "LastPass",
    HOME / "Library" / "Application Support" / "LastPass",
    HOME / "Library" / "Application Support" / "Google",
    HOME / "Library" / "Application Support" / "Arc",
    HOME / "Library" / "Application Support" / "Firefox",
    HOME / "Library" / "Application Support" / "Chromium",
    HOME / "Library" / "Messages",
    HOME / "Library" / "Group Containers",
    HOME / "Library" / "Containers",
    HOME / ".ollama",
    HOME / ".lastpass",
    HOME / "local-agent-lab",
]


def now_et() -> dt.datetime:
    return dt.datetime.now(ET)


def stamp() -> str:
    return now_et().strftime("%Y-%m-%d %H:%M:%S %Z")


def firstline(path: Path) -> str:
    try:
        return path.read_text(errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return ""


def pid_alive(pid_text: str) -> bool:
    try:
        pid = int(str(pid_text).strip())
        if pid <= 0:
            return False
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (ValueError, OSError):
        return False


def dir_size_bytes(path: Path) -> int:
    try:
        out = subprocess.check_output(["du", "-sk", str(path)], stderr=subprocess.DEVNULL)
        return int(out.split()[0]) * 1024
    except (subprocess.CalledProcessError, ValueError, OSError):
        return 0


def gib(n: int) -> float:
    return n / (1024 ** 3)


def free_gib() -> float:
    return shutil.disk_usage(HOME).free / (1024 ** 3)


def below_floor() -> bool:
    """When free space is under the 10 GiB launch floor, prune raw dirs immediately."""
    return free_gib() < MIN_FREE_GIB


def below_proactive() -> bool:
    """t1236u: start the aggressive prune at 15 GiB, not only at the 10 GiB launch floor."""
    return free_gib() < PROACTIVE_GIB


def is_protected(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    text = str(resolved)
    lowered = text.lower()
    if "stripe-helper" in lowered or "/luma" in lowered or "luma chrome" in lowered:
        return True
    if "lastpass" in lowered or "/.ollama" in lowered:
        return True
    if "local-agent-lab" in lowered:
        return True
    try:
        resolved.relative_to((QUEUE / "profiles").resolve())
        return True
    except (ValueError, OSError):
        pass
    for prefix in PROTECTED_PREFIXES:
        try:
            resolved.relative_to(prefix)
            return True
        except ValueError:
            continue
    return False


def live_task_ids() -> set[str]:
    ids: set[str] = set()
    for folder in ("headless", "cloud", "bp", "browser-parallel"):
        d = QUEUE / folder
        if not d.is_dir():
            continue
        for pid_path in d.glob("*.pid"):
            if pid_alive(firstline(pid_path)):
                match = TASK_ID.search(pid_path.stem)
                if match:
                    ids.add(match.group(1))
    for lock_name in ("task", "owner"):
        lock = firstline(QUEUE / "screen.lock" / lock_name)
        match = TASK_ID.search(lock)
        if match:
            ids.add(match.group(1))
    return ids


def is_superseded(task_dir: Path) -> bool:
    return "superseded" in Path(task_dir).parts


def result_status(task_dir: Path) -> str:
    # Superseded tickets may have no root RESULT.md; they are finished work and eligible to prune.
    if is_superseded(task_dir):
        result = task_dir / "RESULT.md"
        if result.is_file():
            pass  # fall through to the normal parse
        else:
            return "SUPERSEDED"
    result = task_dir / "RESULT.md"
    if not result.is_file():
        return ""
    try:
        text = result.read_text(errors="replace")
    except OSError:
        return ""
    for line in text.splitlines()[:20]:
        stripped = line.strip()
        if stripped.upper().startswith("STATUS:"):
            return stripped.split(":", 1)[1].strip().upper()
    first = text.strip().splitlines()[0].strip().upper() if text.strip() else ""
    if first in FINISHED:
        return first
    return ""


def result_old_enough(task_dir: Path, now: float) -> bool:
    result = task_dir / "RESULT.md"
    try:
        return result.stat().st_mtime <= now - AGE_SECONDS
    except OSError:
        return False


# Finished-task git checkouts named <product>.<random>, e.g. screenhawk.7Qk1CGrn (Nov 24 8:12 PM:
# several 0.8-1.7 GiB leftovers were invisible to prefix matching).
CHECKOUT_RE = re.compile(r"^[a-z][a-z0-9-]{2,32}\.[A-Za-z0-9_-]{6,12}$")


def is_raw_dir(path: Path) -> bool:
    name = path.name
    if name in KEEP_DIRS or name == ".git":
        return False
    if name in RAW_EXACT:
        return True
    if name.startswith(RAW_PREFIXES) or name.endswith(RAW_SUFFIXES):
        return True
    if CHECKOUT_RE.match(name):
        return True
    return False


def has_uncommitted_git(path: Path) -> bool:
    git_dir = path / ".git"
    if not git_dir.exists():
        if path.name.startswith(".sweep."):
            # scratch tree: keep it if any checkout inside (2 levels) has uncommitted work
            for sub in list(path.glob("*/.git")) + list(path.glob("*/*/.git")):
                if has_uncommitted_git(sub.parent):
                    return True
        return False
    try:
        out = subprocess.check_output(
            ["git", "-C", str(path), "status", "--porcelain"],
            stderr=subprocess.DEVNULL,
        )
    except (subprocess.CalledProcessError, OSError):
        return True
    return bool(out.strip())


def task_id_of(path: Path) -> str:
    match = TASK_ID.search(path.name)
    return match.group(1) if match else ""


def is_home_job_dir(name: str) -> bool:
    """True for T-* tickets, pr-refresh-*, and dated routine folders like *-1118."""
    if name.startswith("T-") or name.startswith("pr-refresh-"):
        return True
    return bool(HOME_JOB_DATE.search(name))


def is_build_cache(path: Path) -> bool:
    name = path.name
    return name in BUILD_CACHE_NAMES or name.startswith("tmp.")


def recently_modified(path: Path, now: float, seconds: int = HOME_JOB_IDLE) -> bool:
    try:
        if path.stat().st_mtime > now - seconds:
            return True
        result = path / "RESULT.md"
        if result.is_file() and result.stat().st_mtime > now - seconds:
            return True
    except OSError:
        return True
    return False


def _pid_cwd(pid_text: str) -> Path | None:
    try:
        proc = subprocess.run(
            ["lsof", "-a", "-p", str(pid_text).strip(), "-d", "cwd", "-Fn"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in proc.stdout.splitlines():
        if line.startswith("n") and len(line) > 1:
            return Path(line[1:])
    return None


def live_cwd_paths() -> set[Path]:
    paths: set[Path] = set()
    for folder in ("headless", "cloud", "bp", "browser-parallel", "gemini"):
        d = QUEUE / folder
        if not d.is_dir():
            continue
        for pid_path in d.glob("*.pid"):
            pid_text = firstline(pid_path)
            if not pid_alive(pid_text):
                continue
            cwd = _pid_cwd(pid_text)
            if cwd is not None:
                paths.add(cwd)
    return paths


def dir_used_by_live(path: Path, live_ids: set[str], live_paths: set[Path] | None = None) -> bool:
    tid = task_id_of(path)
    if tid and tid in live_ids:
        return True
    if not live_paths:
        return False
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    for live in live_paths:
        try:
            live_res = live.resolve() if isinstance(live, Path) else Path(live).resolve()
        except OSError:
            live_res = Path(live)
        try:
            live_res.relative_to(resolved)
            return True
        except ValueError:
            continue
    return False


def task_roots() -> list[Path]:
    roots = []
    # $HOME: T-* plus finished routine folders (pr-refresh-*, *-1118, *-1120, ...).
    if HOME.is_dir():
        try:
            for entry in HOME.iterdir():
                if entry.is_dir() and not entry.is_symlink() and is_home_job_dir(entry.name):
                    roots.append(entry)
        except OSError:
            pass
    for base in (QUEUE / "ready", QUEUE / "completed", QUEUE / "parked", QUEUE / "cancelled", QUEUE / "superseded"):
        if not base.is_dir():
            continue
        try:
            for entry in base.iterdir():
                if entry.is_dir() and entry.name.startswith("T-"):
                    roots.append(entry)
        except OSError:
            continue
    return roots


def append_log(lines: list[str]) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as fh:
        for line in lines:
            fh.write(line.rstrip() + "\n")


def remove_path(path: Path, dry_run: bool) -> None:
    if dry_run:
        return
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        try:
            path.unlink()
        except OSError:
            pass


def is_nested_raw(path: Path) -> bool:
    return path.name in NESTED_RAW


def walk_raw_dirs(root: Path) -> list[Path]:
    """Find raw and nested build dirs under a finished task, without following symlinks."""
    found: list[Path] = []

    def walk(dir_path: Path, depth: int) -> None:
        if depth > 8:
            return
        try:
            entries = list(dir_path.iterdir())
        except OSError:
            return
        for child in entries:
            if child.is_symlink() or not child.is_dir():
                continue
            if child.name in KEEP_DIRS or child.name == ".git":
                continue
            if is_protected(child):
                continue
            if is_nested_raw(child) or is_raw_dir(child):
                found.append(child)
                # work.* / run.* trees often hold node_modules and npm-cache.
                # Those nested caches may be pruned as soon as RESULT.md exists,
                # so keep walking them. Stop only inside exact nested-raw dirs.
                if not is_nested_raw(child):
                    walk(child, depth + 1)
                continue
            walk(child, depth + 1)

    walk(root, 0)
    return found


def walk_build_caches(root: Path) -> list[Path]:
    """Only node_modules, .next, build caches, and tmp.* under a home job folder."""
    found: list[Path] = []

    def walk(dir_path: Path, depth: int) -> None:
        if depth > 8:
            return
        try:
            entries = list(dir_path.iterdir())
        except OSError:
            return
        for child in entries:
            if child.is_symlink() or not child.is_dir():
                continue
            if child.name in KEEP_DIRS or child.name == ".git":
                continue
            if is_protected(child):
                continue
            if is_build_cache(child):
                found.append(child)
                continue
            walk(child, depth + 1)

    walk(root, 0)
    return found


def collect_task_targets(
    live_ids: set[str],
    now: float,
    live_paths: set[Path] | None = None,
) -> list[tuple[Path, int]]:
    targets: list[tuple[Path, int]] = []
    if live_paths is None:
        live_paths = live_cwd_paths()
    for task_dir in task_roots():
        if is_protected(task_dir):
            continue
        if dir_used_by_live(task_dir, live_ids, live_paths):
            continue
        status = result_status(task_dir)
        if status not in FINISHED:
            continue
        home_job = not task_dir.name.startswith("T-")
        if home_job and recently_modified(task_dir, now):
            continue
        children = walk_build_caches(task_dir) if home_job else walk_raw_dirs(task_dir)
        old_enough = result_old_enough(task_dir, now)
        for child in children:
            if not home_job:
                # node_modules and other regenerable build dirs can go immediately.
                # Larger work/run/capture trees still wait 2 hours after RESULT.md,
                # unless free space is already under the 15 GiB proactive threshold.
                if not is_nested_raw(child) and not old_enough and not below_proactive():
                    continue
            if has_uncommitted_git(child) and not is_superseded(task_dir):
                continue
            size = dir_size_bytes(child)
            if size > 0:
                targets.append((child, size))
    return targets


def collect_cache_targets(live_ids: set[str]) -> list[tuple[Path, int, str]]:
    """Global regenerable caches. Skip package caches while any task is live."""
    caches: list[tuple[Path, int, str]] = []
    derived = HOME / "Library" / "Developer" / "Xcode" / "DerivedData"
    if derived.is_dir() and not is_protected(derived):
        size = dir_size_bytes(derived)
        if size > 0:
            caches.append((derived, size, "xcode-deriveddata"))
    if live_ids and not below_proactive():
        return caches
    extra = [
        (HOME / ".npm", "npm-cache"),
        (HOME / "Library" / "Caches" / "pip", "pip-cache"),
        (HOME / "Library" / "Caches" / "Homebrew", "brew-cache"),
        (HOME / "Library" / "Caches" / "pnpm", "pnpm-cache"),
        (HOME / ".cache" / "huggingface", "hf-cache"),
    ]
    for path, kind in extra:
        if path.is_dir() and not is_protected(path):
            size = dir_size_bytes(path)
            if size > 0:
                caches.append((path, size, kind))
    return caches


def clean_npm(dry_run: bool) -> None:
    if dry_run:
        return
    subprocess.run(
        ["npm", "cache", "clean", "--force"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def clean_brew(dry_run: bool) -> None:
    if dry_run:
        return
    subprocess.run(
        ["brew", "cleanup", "-s", "--prune=all"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def docker_available() -> bool:
    return shutil.which("docker") is not None


def prune_unused_docker(dry_run: bool) -> list[tuple[str, int]]:
    """Remove leftover stopped containers and unused images. Keep running ones.

    MetaMCP (rg-metamcp-app / rg-metamcp-pg) stays up. Only Created/Exited
    containers and images not used by a running container are removed, and
    when free space is under the 15 GiB proactive threshold.
    """
    actions: list[tuple[str, int]] = []
    if not docker_available() or not below_proactive():
        return actions
    try:
        running = subprocess.check_output(
            ["docker", "ps", "-q"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=30,
        ).split()
    except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired):
        return actions
    try:
        # Used space before, for a logged size. docker system df can hang; use
        # a short timeout and fall back to 0.
        before = 0
        try:
            df_out = subprocess.check_output(
                ["docker", "system", "df", "--format", "{{.Type}} {{.Size}}"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=30,
            )
            before = 1  # presence flag; real bytes logged after if possible
        except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired):
            before = 0
        if dry_run:
            # Estimate reclaimable unused images/containers
            proc = subprocess.run(
                ["docker", "system", "df"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            actions.append(("docker-unused (dry-run; running containers kept)", 0))
            return actions
        # Remove non-running containers (Created/Exited), then unused images.
        subprocess.run(
            ["docker", "container", "prune", "-f"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=60,
        )
        subprocess.run(
            ["docker", "image", "prune", "-a", "-f"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=180,
        )
        # Size is computed by the caller via disk free delta; record a placeholder
        # line so the log shows docker was pruned. Re-check running still up.
        still = subprocess.check_output(
            ["docker", "ps", "--format", "{{.Names}}"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=30,
        ).split()
        actions.append((f"docker-unused (running kept: {','.join(still) or 'none'})", 0))
    except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired):
        return actions
    return actions



def _queue_resolved(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return path


def is_under_queue(path: Path) -> bool:
    try:
        _queue_resolved(path).relative_to(_queue_resolved(QUEUE))
        return True
    except ValueError:
        return False


def is_queue_protected(path: Path) -> bool:
    """True for paths the queue auto-clean must never delete."""
    if is_protected(path):
        return True
    resolved = _queue_resolved(path)
    if not is_under_queue(resolved):
        return True
    parts = {part.lower() for part in resolved.parts}
    if "profiles" in parts:
        return True
    if "lastpass" in parts or resolved.name.startswith(".stripe") or resolved.name.endswith("-api-key"):
        return True
    if resolved.name in QUEUE_LOG_NEVER_ROTATE:
        return True
    if resolved.name in {"CHANGES.tsv", "LATEST", "AGENTS.md", "TASKS.tsv"}:
        return True
    if resolved.suffix in {".py", ".sh", ".mjs", ".md", ".plist"} and "known-good" not in resolved.parts:
        if resolved.parent.name in {"tools", "tests", "docs", "launch"} or resolved.parent == _queue_resolved(QUEUE):
            return True
    return False


def is_on_auto_clean_whitelist(path: Path, kind: str = "") -> bool:
    """Only regenerable queue-internal data may be auto-deleted by the new collectors."""
    if is_queue_protected(path):
        return False
    if not is_under_queue(path):
        return False
    resolved = _queue_resolved(path)
    rel = resolved.relative_to(_queue_resolved(QUEUE))
    rel_s = rel.as_posix()
    if kind in {"known-good-snapshot", "rotated-log", "queue-scratch"}:
        if kind == "known-good-snapshot":
            return rel_s.startswith("known-good/") and resolved.suffix in {".tgz", ".sha256"}
        if kind == "rotated-log":
            name = resolved.name
            if name in QUEUE_LOG_NEVER_ROTATE:
                return False
            return name.endswith(".log") or name.endswith(".log.gz") or ".log." in name
        if kind == "queue-scratch":
            return any(rel_s == prefix or rel_s.startswith(prefix + "/") for prefix in QUEUE_SCRATCH_RELS)
    return False


def _task_in_ledger(task_id: str) -> bool:
    """True if the task already has a finished row in TASKS.tsv."""
    if not task_id:
        return False
    ledger = QUEUE / "TASKS.tsv"
    if not ledger.is_file():
        return False
    try:
        text = ledger.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    for line in text.splitlines()[1:]:
        cols = line.split("\t")
        if not cols:
            continue
        if cols[0].strip() == task_id:
            status = cols[13].strip().upper() if len(cols) > 13 else ""
            if status in {"DONE", "FAILED", "BLOCKED", "SUPERSEDED", "CANCELLED"}:
                return True
    return False


def collect_snapshot_targets() -> list[tuple[Path, int, str]]:
    """Known-good tarballs beyond the newest KEEP_SNAPSHOTS. Never touch LATEST's target."""
    folder = QUEUE / "known-good"
    if not folder.is_dir():
        return []
    latest_target = None
    latest = folder / "LATEST"
    try:
        if latest.is_symlink() or latest.is_file():
            latest_target = (folder / os.readlink(latest)).resolve() if latest.is_symlink() else latest.resolve()
    except OSError:
        latest_target = None
    archives = [p for p in folder.glob("*.tgz") if p.is_file()]
    archives.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    keep = set(archives[:KEEP_SNAPSHOTS])
    if latest_target is not None:
        for p in archives:
            try:
                if p.resolve() == latest_target:
                    keep.add(p)
            except OSError:
                continue
    targets: list[tuple[Path, int, str]] = []
    for path in archives:
        if path in keep:
            continue
        if not is_on_auto_clean_whitelist(path, "known-good-snapshot"):
            continue
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        targets.append((path, size, "known-good-snapshot"))
        sha = path.with_suffix(".sha256")
        if sha.is_file() and is_on_auto_clean_whitelist(sha, "known-good-snapshot"):
            try:
                sha_size = sha.stat().st_size
            except OSError:
                sha_size = 0
            targets.append((sha, sha_size, "known-good-snapshot"))
    return targets


def collect_scratch_targets(now: float, live_paths: set[Path] | None = None) -> list[tuple[Path, int, str]]:
    """Old regenerable scratch/tmp trees under the queue, past retention."""
    live_paths = live_paths or set()
    targets: list[tuple[Path, int, str]] = []
    for rel in QUEUE_SCRATCH_RELS:
        root = QUEUE / rel
        if not root.is_dir():
            continue
        try:
            children = list(root.iterdir())
        except OSError:
            continue
        for child in children:
            if is_queue_protected(child) or not is_on_auto_clean_whitelist(child, "queue-scratch"):
                continue
            if dir_used_by_live(child, set(), live_paths):
                continue
            if has_uncommitted_git(child):
                continue
            try:
                age_ok = child.stat().st_mtime <= now - SCRATCH_AGE_SECONDS
            except OSError:
                continue
            if not age_ok:
                continue
            if child.is_dir() and not child.is_symlink():
                size = dir_size_bytes(child)
            else:
                try:
                    size = int(child.stat().st_size)
                except OSError:
                    size = 0
            if size > 0:
                targets.append((child, size, "queue-scratch"))
    return targets


def collect_log_rotate_targets() -> list[tuple[Path, int, str]]:
    """Oversized rotatable logs and expired compressed log archives under the queue."""
    targets: list[tuple[Path, int, str]] = []
    now = time.time()
    candidates = [
        QUEUE / "tools" / "disk-cleanup.log",
        QUEUE / "tools" / "disk-cleanup.launchd.log",
        QUEUE / "tools" / "disk-cleanup.dry-run.log",
    ]
    for root in (QUEUE, QUEUE / "state"):  # MO-16: state/*.log (operating-loop, disk-hygiene, launchd) grew unrotated
        if not root.is_dir():
            continue
        try:
            for child in root.iterdir():
                if child.is_file() and (child.suffix == ".log" or child.name.endswith(".log.gz") or ".log." in child.name):
                    candidates.append(child)
        except OSError:
            pass
    seen: set[Path] = set()
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if is_queue_protected(path) or path.name in QUEUE_LOG_NEVER_ROTATE:
            continue
        if not path.exists():
            continue
        if path.name.endswith(".gz") or ".log." in path.name:
            if not is_on_auto_clean_whitelist(path, "rotated-log"):
                continue
            try:
                if path.stat().st_mtime <= now - COMPRESSED_LOG_AGE_SECONDS:
                    targets.append((path, path.stat().st_size, "rotated-log"))
            except OSError:
                continue
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size > LOG_ROTATE_BYTES and is_on_auto_clean_whitelist(path, "rotated-log"):
            targets.append((path, max(size - LOG_ROTATE_KEEP_BYTES, 0), "rotate-log"))
    return targets


def rotate_log_file(path: Path, dry_run: bool) -> int:
    """Gzip the older portion of a log and keep the last LOG_ROTATE_KEEP_BYTES."""
    try:
        size = path.stat().st_size
    except OSError:
        return 0
    if size <= LOG_ROTATE_BYTES:
        return 0
    drop = size - LOG_ROTATE_KEEP_BYTES
    if drop <= 0:
        return 0
    if dry_run:
        return drop
    stamp_id = now_et().strftime("%Y%m%d-%H%M%S")
    archive = path.with_name(path.name + f".{stamp_id}.gz")
    try:
        import gzip
        with path.open("rb") as src:
            old = src.read(drop)
            rest = src.read()
        with gzip.open(archive, "wb") as dest:
            dest.write(old)
        tmp = path.with_name(path.name + ".rotating")
        tmp.write_bytes(rest)
        tmp.replace(path)
        return drop
    except OSError:
        return 0


def write_dry_run_log(lines: list[str]) -> None:
    DRY_RUN_LOG.parent.mkdir(parents=True, exist_ok=True)
    with DRY_RUN_LOG.open("a", encoding="utf-8") as fh:
        for line in lines:
            fh.write(line.rstrip() + "\n")


def collect_queue_targets(now: float, live_paths: set[Path] | None = None) -> list[tuple[Path, int, str]]:
    """Whitelist-only regenerable data under ~/agent-queue."""
    targets: list[tuple[Path, int, str]] = []
    targets.extend(collect_snapshot_targets())
    targets.extend(collect_scratch_targets(now, live_paths))
    targets.extend(collect_log_rotate_targets())
    return targets


def run(dry_run: bool, cache_only: bool = False) -> int:
    before = shutil.disk_usage(HOME).free
    try:
        import disk_guard
        disk_guard.sample_df(note="cleanup")
    except Exception:
        pass
    live_ids = live_task_ids()
    now = time.time()
    live_paths = live_cwd_paths()
    task_targets = [] if cache_only else collect_task_targets(live_ids, now, live_paths=live_paths)
    cache_targets = collect_cache_targets(live_ids)
    queue_targets = [] if cache_only else collect_queue_targets(now, live_paths)
    planned = 0
    actions: list[str] = []
    for path, size in task_targets:
        planned += size
        rel = str(path)
        actions.append(f"  task {rel} ({gib(size):.2f} GiB)")
    for path, size, kind in cache_targets:
        planned += size
        actions.append(f"  cache {kind} {path} ({gib(size):.2f} GiB)")
    for path, size, kind in queue_targets:
        planned += size
        actions.append(f"  queue {kind} {path} ({gib(size):.2f} GiB)")
    plan_header = (
        f"{stamp()}  mode=dry-run-log  planned_gib={gib(planned):.2f}  "
        f"before_free_gib={gib(before):.2f}  items={len(actions)}  "
        f"skipped_live={','.join(sorted(live_ids)) or 'none'}"
    )
    write_dry_run_log([plan_header] + actions)
    if dry_run:
        after = before + planned
        freed = planned
        mode = "dry-run"
    else:
        for path, size in task_targets:
            remove_path(path, False)
        for path, size, kind in cache_targets:
            if kind == "npm-cache":
                clean_npm(False)
            elif kind == "brew-cache":
                clean_brew(False)
                if path.is_dir():
                    for child in list(path.iterdir()):
                        remove_path(child, False)
            elif path.is_dir() and not path.is_symlink():
                for child in list(path.iterdir()):
                    remove_path(child, False)
            else:
                remove_path(path, False)
        for path, size, kind in queue_targets:
            if kind == "rotate-log":
                rotate_log_file(path, False)
            else:
                remove_path(path, False)
        after = shutil.disk_usage(HOME).free
        freed = after - before
        mode = "real"
    try:
        from never_index import apply_markers
        marked = apply_markers(HOME)
        if marked["created"]:
            actions.append(f"  never_index marked {len(marked['created'])} roots")
    except Exception:
        pass
    header = (
        f"{stamp()}  mode={mode}  freed_gib={gib(max(freed, 0)):.2f}  "
        f"before_free_gib={gib(before):.2f}  after_free_gib={gib(after):.2f}  "
        f"items={len(actions)}  skipped_live={','.join(sorted(live_ids)) or 'none'}"
    )
    lines = [header] + actions
    append_log(lines)
    print(header)
    for line in actions:
        print(line)
    if not actions:
        print("  nothing to prune")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Prune finished Mini capture dirs and caches")
    parser.add_argument("--dry-run", action="store_true", help="Log and print targets without deleting")
    args = parser.parse_args()
    return run(dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
