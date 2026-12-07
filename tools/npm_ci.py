#!/usr/bin/env python3
"""Locked npm ci with Node 22, warm cache, and no lifecycle scripts by default.

Products (2026-11-29): pin Node 22, reuse ~/.npm with
`npm ci --prefer-offline --ignore-scripts --no-audit --no-fund`,
and let only one clone run npm ci at a time. After install,
`npx jest --version` must work when Jest is a dependency.
If a named package needs a postinstall build, `npm rebuild <pkg>`
for that package only.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

NODE22_CANDIDATES = (
    os.environ.get("NODE22_BIN"),
    "/opt/homebrew/opt/node@22/bin",
    "/usr/local/opt/node@22/bin",
)
NPM_CI_FLAGS = (
    "--prefer-offline",
    "--ignore-scripts",
    "--no-audit",
    "--no-fund",
)
DEFAULT_LOCK_STALE_SEC = 20 * 60
DEFAULT_LOCK_WAIT_SEC = 20 * 60
DEFAULT_TIMEOUT_SEC = 900  # 15 min; SafeDose installs ran past 6 min on a strained Mini


class NpmCiError(RuntimeError):
    pass


def default_queue() -> Path:
    return Path(os.environ.get("AGENT_QUEUE") or (Path.home() / "agent-queue"))


def node22_bin_dir() -> Path:
    for raw in NODE22_CANDIDATES:
        if not raw:
            continue
        d = Path(raw)
        if (d / "node").is_file() and (d / "npm").is_file():
            return d
    raise NpmCiError(
        "Node 22 not found. Expected Homebrew node@22 at "
        "/opt/homebrew/opt/node@22 or /usr/local/opt/node@22."
    )


def node22_env(base: dict | None = None) -> dict:
    env = dict(base or os.environ)
    bindir = node22_bin_dir()
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    return env


def assert_node22(env: dict | None = None) -> str:
    env = env or node22_env()
    proc = subprocess.run(
        ["node", "-v"], capture_output=True, text=True, env=env, timeout=15
    )
    ver = (proc.stdout or proc.stderr or "").strip()
    if proc.returncode != 0 or not re.match(r"v22\.", ver):
        raise NpmCiError(f"expected Node 22 on PATH, got {ver!r}")
    return ver


@contextmanager
def npm_ci_lock(lock_path: Path, wait_sec: float = DEFAULT_LOCK_WAIT_SEC):
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "a+")
    deadline = time.time() + wait_sec
    try:
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() >= deadline:
                    raise NpmCiError(f"timed out waiting for npm ci lock at {lock_path}")
                time.sleep(0.2)
        fh.seek(0)
        fh.truncate()
        fh.write(f"{os.getpid()}\n")
        fh.flush()
        yield fh
    finally:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        fh.close()


def _package_json(dest: Path) -> dict:
    path = dest / "package.json"
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def has_jest_dep(pkg: dict) -> bool:
    for key in ("dependencies", "devDependencies", "optionalDependencies"):
        deps = pkg.get(key) or {}
        if "jest" in deps or any(str(n).endswith("/jest") for n in deps):
            return True
    return False


def _run(cmd, cwd: Path, env: dict, timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout
    )


def jest_version(dest: Path, env: dict, timeout: int = 120) -> str:
    proc = _run(["npx", "--no-install", "jest", "--version"], dest, env, timeout)
    if proc.returncode != 0:
        proc = _run(["npx", "jest", "--version"], dest, env, timeout)
    out = (proc.stdout or proc.stderr or "").strip()
    if proc.returncode != 0:
        raise NpmCiError(f"npx jest --version failed: {out[-500:]}")
    # Jest prints a bare version like 29.7.0
    m = re.search(r"\d+\.\d+\.\d+", out)
    return m.group(0) if m else out.splitlines()[-1].strip()


def rebuild_package(dest: Path, env: dict, package: str, timeout: int = 180) -> None:
    proc = _run(["npm", "rebuild", package], dest, env, timeout)
    if proc.returncode != 0:
        raise NpmCiError(
            f"npm rebuild {package} failed: {(proc.stderr or proc.stdout or '')[-500:]}"
        )


def npm_ci(
    dest: Path,
    queue: Path | None = None,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    lock_wait_sec: float = DEFAULT_LOCK_WAIT_SEC,
    rebuild: list[str] | None = None,
    check_jest: bool | None = None,
    runner=_run,
) -> dict:
    """Run locked npm ci in dest if package-lock.json is present."""
    dest = Path(dest)
    queue = Path(queue) if queue is not None else default_queue()
    if not (dest / "package-lock.json").is_file():
        return {"status": "skipped", "reason": "no package-lock.json", "dest": str(dest)}
    env = node22_env()
    ver = assert_node22(env)
    lock_path = queue / "locks" / "npm-ci.lock"
    cmd = ["npm", "ci", *NPM_CI_FLAGS]
    t0 = time.monotonic()
    with npm_ci_lock(lock_path, wait_sec=lock_wait_sec):
        proc = runner(cmd, dest, env, timeout)
    elapsed = round(time.monotonic() - t0, 2)
    if proc.returncode != 0:
        raise NpmCiError(
            f"npm ci failed in {dest} after {elapsed}s: "
            f"{(proc.stderr or proc.stdout or '')[-800:]}"
        )
    rebuilt = []
    for pkg in rebuild or []:
        rebuild_package(dest, env, pkg)
        rebuilt.append(pkg)
    pkg = _package_json(dest)
    do_jest = has_jest_dep(pkg) if check_jest is None else check_jest
    jest_ver = None
    if do_jest:
        jest_ver = jest_version(dest, env)
    return {
        "status": "ok",
        "dest": str(dest),
        "node": ver,
        "elapsed_s": elapsed,
        "flags": list(NPM_CI_FLAGS),
        "rebuilt": rebuilt,
        "jest_version": jest_ver,
    }


def maybe_npm_ci(dest: Path, queue: Path | None = None) -> dict:
    """Best-effort hook for clone helpers. Never raises."""
    dest = Path(dest)
    try:
        if not (dest / "package-lock.json").is_file():
            return {"status": "skipped", "reason": "no package-lock.json"}
        return npm_ci(dest, queue=queue)
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "reason": f"{type(exc).__name__}: {exc}", "dest": str(dest)}


def main(argv: list[str] | None = None) -> int:
    import argparse
    p = argparse.ArgumentParser(description="Locked npm ci with Node 22")
    p.add_argument("dest", type=Path)
    p.add_argument("--queue", type=Path, default=None)
    p.add_argument("--rebuild", action="append", default=[])
    p.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SEC)
    args = p.parse_args(argv)
    result = npm_ci(args.dest, queue=args.queue, timeout=args.timeout, rebuild=args.rebuild)
    print(json.dumps(result, indent=2))
    return 0 if result.get("status") in {"ok", "skipped"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
