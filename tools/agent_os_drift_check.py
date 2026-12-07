#!/usr/bin/env python3
"""Compare a live Mini install against rodneyg/agent-os and report logic drift.

The live tree is the operational source of truth; this repository is a sanitized
export. Known export substitutions (loaded at runtime from a private,
gitignored file; see load_rules) are normalized before comparison so they are not reported as drift. The script never
writes into the live tree.

Usage:
  python3 tools/agent_os_drift_check.py --live-dir "$HOME/agent-queue" --repo-dir /path/to/agent-os
  python3 tools/agent_os_drift_check.py --live-dir "$HOME/agent-queue" --repo-dir . --json

Exit 0 when there is no code-level logic drift, 1 when drift exists.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

CODE_EXT = {".py", ".sh", ".mjs", ".js", ".c", ".h", ".swift", ".yml", ".yaml", ".toml", ".json"}
SKIP_DIR_PARTS = {".git", "__pycache__", "state", "ready", "running", "completed", "failed",
                  "held", "parked", "canceled", "headless", "scratch", "logs", "node_modules"}
# Docs, playbooks, templates, and launchd templates are expected to differ
# (private records stripped; live LaunchAgents are machine-local).
SKIP_PREFIXES = (
    "playbooks/", "docs/", "templates/", "launchd/", "LESSONS.md", "TASK_RULES.md",
    "README.md", "AGENTS.md", "agents/CAPABILITIES.md", "agents/versions.json",
    "handoffs/", "config/policy_rules.json", "config/assets.json", "config/private.",
)

# Owner-specific scrub rules are NOT stored in this repository. They are loaded at
# runtime from a gitignored private file (config/private.sanitize.json) shaped like
#   {"export_sanitize": [["regex", "replacement", "i"], ...]}
# (the third element is optional; "i" means case-insensitive). See
# config/private.sanitize.example.json. Without the file only the generic rules apply.
PRIVATE_FILE = "private.sanitize.json"
GENERIC_HOME = re.compile(r"/Users/(?!Shared(?:/|\b))[A-Za-z0-9._-]+")


def load_rules(*dirs) -> list:
    """Return compiled (pattern, replacement) pairs from the first private file found."""
    candidates = []
    env = os.environ.get("AQ_PRIVATE_SANITIZE")
    if env:
        candidates.append(Path(env))
    for d in dirs:
        if d:
            candidates.append(Path(d) / "config" / PRIVATE_FILE)
    for path in candidates:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rows = data.get("export_sanitize") if isinstance(data, dict) else None
        out = []
        for row in rows or []:
            if not isinstance(row, (list, tuple)) or len(row) < 2:
                continue
            flags = re.I if len(row) > 2 and "i" in str(row[2]) else 0
            try:
                out.append((re.compile(row[0], flags), str(row[1])))
            except re.error:
                continue
        return out
    return []


def export_sanitize(text: str, rules) -> str:
    """Apply private scrub rules only (used when exporting live files into the repo)."""
    for pat, repl in rules:
        text = pat.sub(repl, text)
    return text


def sanitize(text: str, rules=()) -> str:
    """Normalize owner-specific text so it is not reported as drift."""
    text = export_sanitize(text, rules)
    # Any remaining absolute home folder collapses to the portable spelling.
    return GENERIC_HOME.sub("~", text)



def is_code(rel: str) -> bool:
    name = Path(rel).name
    return Path(rel).suffix in CODE_EXT or name.endswith(".sh")


def skipped(rel: str) -> bool:
    return rel.startswith(SKIP_PREFIXES) or rel in SKIP_PREFIXES


def list_files(root: Path) -> dict[str, Path]:
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIR_PARTS and not d.startswith(".")]
        for name in filenames:
            if name.startswith(".") and name not in {".gitignore", ".gitleaks.toml"}:
                continue
            path = Path(dirpath) / name
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            out[rel] = path
    return out


def tracked_repo_files(repo: Path) -> dict[str, Path]:
    """Prefer git ls-files so we only compare what the repository actually tracks."""
    git = repo / ".git"
    if git.exists():
        import subprocess
        try:
            out = subprocess.check_output(
                ["git", "-C", str(repo), "ls-files"], text=True, stderr=subprocess.DEVNULL
            )
            return {rel: repo / rel for rel in out.splitlines() if rel and (repo / rel).is_file()}
        except (subprocess.CalledProcessError, FileNotFoundError):
            pass
    return {rel: path for rel, path in list_files(repo).items()}


def read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def compare(live_dir: Path, repo_dir: Path) -> dict:
    live_dir = live_dir.resolve()
    repo_dir = repo_dir.resolve()
    rules = load_rules(live_dir, repo_dir)
    repo_files = tracked_repo_files(repo_dir)
    live_files = list_files(live_dir)
    drifted = []
    missing_live = []
    live_only = []

    for rel, rpath in sorted(repo_files.items()):
        if skipped(rel) or not is_code(rel):
            continue
        lpath = live_dir / rel
        if rel not in live_files and not lpath.is_file():
            missing_live.append(rel)
            continue
        a = read(rpath)
        b = read(lpath)
        if a is None or b is None:
            drifted.append({"path": rel, "reason": "unreadable"})
            continue
        if sanitize(a, rules) != sanitize(b, rules):
            drifted.append({
                "path": rel,
                "reason": "content",
                "repo_bytes": rpath.stat().st_size,
                "live_bytes": lpath.stat().st_size,
            })

    # Live-only *code* under tools/, tests/, or repo-root scripts.
    # Runtime ledgers (dispatch/*.json, agents/chains, claimed tasks) stay out.
    interesting_prefixes = ("tools/", "tests/")
    for rel, lpath in sorted(live_files.items()):
        if rel in repo_files or skipped(rel) or not is_code(rel):
            continue
        if not (rel.startswith(interesting_prefixes) or "/" not in rel):
            continue
        # Ignore backups, local scratch, and recorded test artifacts.
        name = Path(rel).name
        if ".bak" in name or name.endswith("~") or name.startswith("bak-"):
            continue
        if "/results/" in rel or rel.startswith("tools/bak-") or "/__pycache__/" in rel:
            continue
        live_only.append(rel)

    return {
        "live_dir": str(live_dir),
        "repo_dir": str(repo_dir),
        "drifted": drifted,
        "live_only": live_only,
        "repo_only_code": missing_live,
        "clean": not drifted and not live_only,
    }


def format_report(result: dict) -> str:
    lines = [
        f"live: {result['live_dir']}",
        f"repo: {result['repo_dir']}",
    ]
    if result["clean"]:
        lines.append("no code-level logic drift")
        return "\n".join(lines) + "\n"
    if result["drifted"]:
        lines.append(f"content drift ({len(result['drifted'])}):")
        for item in result["drifted"]:
            extra = ""
            if "repo_bytes" in item:
                extra = f"  repo={item['repo_bytes']}B live={item['live_bytes']}B"
            lines.append(f"  {item['path']}{extra}")
    if result["live_only"]:
        lines.append(f"live-only code ({len(result['live_only'])}):")
        for rel in result["live_only"]:
            lines.append(f"  {rel}")
    if result["repo_only_code"]:
        lines.append(f"in repo, missing on live ({len(result['repo_only_code'])}):")
        for rel in result["repo_only_code"]:
            lines.append(f"  {rel}")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--live-dir", default=os.environ.get("AQ_ROOT") or str(Path.home() / "agent-queue"))
    ap.add_argument("--repo-dir", default=".", help="Path to an agent-os checkout (default: cwd)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    live = Path(args.live_dir)
    repo = Path(args.repo_dir)
    if not live.is_dir():
        print(f"live dir not found: {live}", file=sys.stderr)
        return 2
    if not repo.is_dir():
        print(f"repo dir not found: {repo}", file=sys.stderr)
        return 2
    result = compare(live, repo)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        sys.stdout.write(format_report(result))
    return 0 if result["clean"] else 1


if __name__ == "__main__":
    sys.exit(main())
