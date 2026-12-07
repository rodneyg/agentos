#!/usr/bin/env python3
"""Post-merge production SHA check (Nov 24 2026 7:40 PM ET).

A live health or deploy SHA is accepted if it equals the merge commit or has that
merge as an ancestor on the repo's main branch (`git merge-base --is-ancestor MERGE DEPLOYED`
and DEPLOYED is on main). Lookups that error fail closed: never a silent pass.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


class LookupErrorClosed(Exception):
    """Ancestry could not be determined; callers must fail, not pass."""


def norm_sha(value: str) -> str:
    s = "".join(ch for ch in str(value or "").strip().lower() if ch in "0123456789abcdef")
    if len(s) < 7:
        return ""
    return s


def shas_equal(a: str, b: str) -> bool:
    a, b = norm_sha(a), norm_sha(b)
    return bool(a and b and (a.startswith(b) or b.startswith(a)))


def _run_git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
    )


def _git_ok(repo: Path, *args: str) -> str:
    r = _run_git(repo, *args)
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "").strip() or f"git {' '.join(args)} exit {r.returncode}"
        raise LookupErrorClosed(err)
    return (r.stdout or "").strip()


def resolve_main(repo: Path) -> str:
    """Return the SHA of the repo's main branch (main, then master, then origin/*)."""
    for ref in ("main", "master", "origin/main", "origin/master", "refs/heads/main", "refs/heads/master"):
        r = _run_git(repo, "rev-parse", "--verify", ref)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    raise LookupErrorClosed("repo has no main or master branch")


def resolve_commit(repo: Path, sha: str) -> str:
    raw = norm_sha(sha)
    if not raw:
        raise LookupErrorClosed(f"invalid sha {sha!r}")
    return _git_ok(repo, "rev-parse", "--verify", f"{raw}^{{commit}}")


def _is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool:
    """True if ancestor is an ancestor of descendant (or they are the same commit)."""
    r = _run_git(repo, "merge-base", "--is-ancestor", ancestor, descendant)
    if r.returncode == 0:
        return True
    if r.returncode == 1:
        return False
    err = (r.stderr or r.stdout or "").strip() or f"git merge-base --is-ancestor exit {r.returncode}"
    raise LookupErrorClosed(err)


def git_contains_merge(repo: Path, merge_sha: str, deployed_sha: str) -> bool:
    """True iff deployed equals merge or has merge as an ancestor, and deployed is on main."""
    repo = Path(repo)
    if not (repo / ".git").exists() and not (repo / "HEAD").exists():
        raise LookupErrorClosed(f"not a git repo: {repo}")
    merge = resolve_commit(repo, merge_sha)
    deployed = resolve_commit(repo, deployed_sha)
    main = resolve_main(repo)
    if not _is_ancestor(repo, deployed, main) and not shas_equal(deployed, main):
        return False
    if shas_equal(merge, deployed):
        return True
    return _is_ancestor(repo, merge, deployed)


def gh_contains_merge(gh_repo: str, merge_sha: str, deployed_sha: str, runner=None) -> bool:
    """Same check via the GitHub compare API. Fail closed on any API or parse error."""
    merge, deployed = norm_sha(merge_sha), norm_sha(deployed_sha)
    if not merge or not deployed:
        raise LookupErrorClosed("invalid merge or deployed sha")
    if shas_equal(merge, deployed):
        # Still confirm the sha exists on main so a typo cannot pass without a lookup.
        pass
    run = runner or (lambda args: subprocess.run(args, capture_output=True, text=True))
    repo = str(gh_repo or "").strip()
    if not repo or "/" not in repo:
        raise LookupErrorClosed("gh repo must be owner/name")

    def compare(base: str, head: str) -> dict:
        r = run(["gh", "api", f"repos/{repo}/compare/{base}...{head}"])
        if r.returncode != 0:
            err = (r.stderr or r.stdout or "").strip() or f"gh api compare exit {r.returncode}"
            raise LookupErrorClosed(err)
        try:
            data = json.loads(r.stdout)
        except json.JSONDecodeError as exc:
            raise LookupErrorClosed(f"gh compare returned non-json: {exc}") from exc
        if not isinstance(data, dict):
            raise LookupErrorClosed("gh compare returned a non-object")
        return data

    # deployed must be on main: compare deployed...main has behind_by 0 (main contains deployed).
    on_main = compare(deployed, "main")
    behind = on_main.get("behind_by")
    status = on_main.get("status")
    if behind is None or status not in {"identical", "ahead", "behind", "diverged"}:
        raise LookupErrorClosed(f"gh compare deployed...main missing status/behind_by: {on_main!r}"[:200])
    if int(behind) != 0 and status != "identical":
        return False
    if shas_equal(merge, deployed):
        return True
    ahead = compare(merge, deployed)
    behind2 = ahead.get("behind_by")
    status2 = ahead.get("status")
    if behind2 is None or status2 not in {"identical", "ahead", "behind", "diverged"}:
        raise LookupErrorClosed(f"gh compare merge...deployed missing status/behind_by: {ahead!r}"[:200])
    return int(behind2) == 0 and status2 in {"identical", "ahead"}


def contains_merge(merge_sha: str, deployed_sha: str, *, git_dir=None, gh_repo=None, gh_runner=None) -> bool:
    """Return True when deployed SHA is the merge or a descendant of it on main. Errors raise."""
    if not norm_sha(merge_sha) or not norm_sha(deployed_sha):
        raise LookupErrorClosed("merge and deployed shas are required")
    if git_dir is not None:
        return git_contains_merge(Path(git_dir), merge_sha, deployed_sha)
    if gh_repo:
        return gh_contains_merge(gh_repo, merge_sha, deployed_sha, runner=gh_runner)
    if shas_equal(merge_sha, deployed_sha):
        # Equal shas still need a repo or API to prove the commit exists on main.
        raise LookupErrorClosed("equal shas still need git_dir or gh_repo to confirm they are on main")
    raise LookupErrorClosed("ancestry lookup needs git_dir or gh_repo")


def check_health_commit(merge_sha: str, health: dict, health_end: dict | None = None, *,
                        git_dir=None, gh_repo=None, gh_runner=None) -> str:
    """Validate live health payloads. Returns a reason string or raises AssertionError/LookupErrorClosed."""
    if not isinstance(health, dict) or not health.get("ok"):
        raise AssertionError(f"health not ok: {health!r}"[:200])
    if health_end is not None and health_end != health:
        raise AssertionError("health-after-flow does not match health-after")
    deployed = str(health.get("commit") or "")
    if not contains_merge(merge_sha, deployed, git_dir=git_dir, gh_repo=gh_repo, gh_runner=gh_runner):
        raise AssertionError(
            f"deployed health sha {deployed} does not contain merge {merge_sha} on main"
        )
    return f"health sha {norm_sha(deployed)} contains merge {norm_sha(merge_sha)} on main"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--merge", required=True, help="merge commit SHA")
    ap.add_argument("--deployed", required=True, help="deployed or health-endpoint SHA")
    ap.add_argument("--git-dir", help="path to a checkout of the product repo")
    ap.add_argument("--gh-repo", help="owner/name for gh compare on main")
    args = ap.parse_args(argv)
    try:
        ok = contains_merge(args.merge, args.deployed, git_dir=args.git_dir, gh_repo=args.gh_repo)
    except LookupErrorClosed as exc:
        print(f"LOOKUP_FAIL {exc}", file=sys.stderr)
        return 2
    if not ok:
        print(f"FAIL deployed {args.deployed} does not contain merge {args.merge} on main")
        return 1
    print(f"PASS deployed {args.deployed} contains merge {args.merge} on main")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
