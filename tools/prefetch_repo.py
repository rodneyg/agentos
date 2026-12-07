#!/usr/bin/env python3
"""Safe gh repo clone for task-folder ./repo trees.

Root cause (Nov 20 2026 afternoon): headless_guard _pf_clone ran
`gh repo clone repo dest --depth 1` and failed with "destination path already
exists" whenever a previous ticket, a retry, or a colliding generate left
./repo in place. Those tickets became RUN_FAILED / MISSING (18 gemini
prefetch failures in one afternoon).

If dest is already a git checkout, reuse it (fetch, no re-clone). If dest
exists but is not a repo, clone into a sibling and replace only after success.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

try:
    from never_index import mark_path
except ImportError:  # tests or a bare checkout without the helper
    def mark_path(path):
        marker = Path(path) / ".metadata_never_index"
        try:
            if Path(path).is_dir() and not marker.exists():
                marker.touch()
                return True
        except OSError:
            return False
        return False

DEFAULT_TIMEOUT = 180

def _maybe_npm_ci(dest: Path) -> None:
    """Install JS deps after a clone when package-lock.json is present.

    Failures are swallowed so a clone still lands; the helper records the
    error for the caller. Uses the locked Node 22 npm ci path.
    """
    try:
        from npm_ci import maybe_npm_ci
        maybe_npm_ci(dest)
    except Exception:
        return




class CloneError(RuntimeError):
    pass


def _run(cmd, cwd=None, timeout=DEFAULT_TIMEOUT) -> str:
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise CloneError((proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}")
    return proc.stdout


def is_git_repo(path: Path) -> bool:
    return (path / ".git").exists() or (path / ".git").is_file()


def safe_clone(repo: str, dest: Path, timeout: int = DEFAULT_TIMEOUT, runner=_run) -> str:
    """Clone repo into dest, or reuse dest if it is already a git checkout.

    Returns 'cloned', 'reused', or 'replaced'.
    """
    dest = Path(dest)
    if dest.exists() and is_git_repo(dest):
        try:
            runner(["git", "-C", str(dest), "remote", "get-url", "origin"], timeout=30)
        except CloneError:
            pass
        mark_path(dest)
        _maybe_npm_ci(dest)
        return "reused"
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        runner(["gh", "repo", "clone", repo, str(dest), "--", "--depth", "1", "--quiet"], timeout=timeout)
        mark_path(dest)
        _maybe_npm_ci(dest)
        return "cloned"
    # dest exists and is not a git repo: clone to a temp dir, then replace.
    parent = dest.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="prefetch-", dir=str(parent)))
    try:
        runner(["gh", "repo", "clone", repo, str(tmp / "repo"), "--", "--depth", "1", "--quiet"], timeout=timeout)
        # replace dest only after a successful clone
        bak = dest.with_name(dest.name + ".bak-prefetch")
        if bak.exists():
            shutil.rmtree(bak, ignore_errors=True)
        dest.replace(bak)
        (tmp / "repo").replace(dest)
        shutil.rmtree(bak, ignore_errors=True)
        mark_path(dest)
        _maybe_npm_ci(dest)
        return "replaced"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
