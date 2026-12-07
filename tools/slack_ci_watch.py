#!/usr/bin/env python3
"""Mirror completed GitHub Actions runs and Vercel deploys to #ci-and-prs.

Polls default-branch and open-PR runs for rodneyg/SafeDose, rodneyg/Vouch,
and rodneyg/Phantom, plus Vercel deployments for projects linked to those
repos when the Vercel CLI is authenticated. If Vercel is unavailable,
falls back to GitHub deployment statuses and records the gap. Holds new events for a morning (8:00 AM ET) or evening (6:00 PM ET)
digest, at most two per day. Dedupes by run or deploy id. The first run seeds
state silently.

Usage:
  python3 tools/slack_ci_watch.py [--queue DIR] [--dry-run] [--seed-only]
"""
from __future__ import annotations

import argparse
import fcntl
import json
import re
import subprocess
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
import slack_post
import slack_format
import slack_rate

REPOS = (
    {"repo": "rodneyg/SafeDose", "default_branch": "main", "vercel": ("safe-dose",)},
    {"repo": "rodneyg/Vouch", "default_branch": "main", "vercel": ("vouch",)},
    # No Vercel project is linked to the Phantom GitHub repo.
    {"repo": "rodneyg/Phantom", "default_branch": "main", "vercel": ()},
)
RUN_LIMIT = 30
DEPLOY_LIMIT = 20
COMPLETED_RUN = {"success": "pass", "failure": "fail", "cancelled": "cancelled", "timed_out": "timed_out"}
# Skip skipped/neutral/stale conclusions.
VERCEL_STATE = {"READY": "pass", "ERROR": "fail", "CANCELED": "cancelled"}
GH_DEPLOY_STATE = {"success": "pass", "failure": "fail", "error": "fail"}


def _queue_default() -> Path:
    return Path.home() / "agent-queue"


def state_path(queue: Path) -> Path:
    return Path(queue) / "state" / "slack-ci-watch.json"


def load_state(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def acquire_lock(queue: Path):
    lock_path = Path(queue) / "state" / "slack-ci-watch.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = lock_path.open("a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def _run_cmd(args, timeout=60):
    proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _repo_short(repo: str) -> str:
    return repo.split("/", 1)[-1]



def _ci_item(item_id: str, kind: str, repo: str, where: str, result: str, url: str, name: str = "") -> dict:
    short = _repo_short(repo)
    number = None
    match = re.search(r"(?i)(?:PR\s*#|#)(\d+)\b", where or "")
    if match:
        number = int(match.group(1))
        label = "%s #%s" % (short, number)
    else:
        label = ("%s %s" % (short, where or "")).strip()
    if kind == "ci":
        text = "%s %s: CI %s (%s) %s" % (short, where, result, name, url)
    elif kind == "pr":
        text = "%s %s: %s %s" % (short, where, result.replace("_", " "), url)
    else:
        text = "%s %s: deploy %s %s" % (short, where, result, url)
    return {
        "id": item_id,
        "kind": kind,
        "repo": repo,
        "where": where,
        "number": number,
        "result": result,
        "name": name,
        "url": url,
        "label": label,
        "text": text.strip(),
    }


def _parse_pr_ref(ref: str) -> tuple[str, int, str]:
    """Return (repo, number, remainder) from 'owner/name#123' or 'owner/name#123->folder'."""
    raw = (ref or "").strip()
    leftover = ""
    if "->" in raw:
        raw, leftover = raw.split("->", 1)
        leftover = leftover.strip()
    match = re.match(r"([^#]+)#(\d+)$", raw.strip())
    if not match:
        return "", 0, leftover
    return match.group(1).strip(), int(match.group(2)), leftover


def collect_pr_sweep_events(queue: Path) -> list:
    """Lifecycle events recorded by tools/pr_sweep.py since the last state write."""
    path = Path(queue) / "state" / "pr-sweep.state.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, dict):
        return []
    events = data.get("events")
    if isinstance(events, list) and events:
        items = []
        for ev in events:
            if not isinstance(ev, dict) or not ev.get("id"):
                continue
            repo = ev.get("repo") or ""
            number = ev.get("number")
            result = ev.get("result") or ev.get("kind") or ""
            url = ev.get("url") or ""
            if not url and repo and number:
                url = "https://github.com/%s/pull/%s" % (repo, number)
            items.append({
                "id": ev["id"],
                "kind": "pr",
                "repo": repo,
                "number": number,
                "where": ("PR #%s" % number) if number else "",
                "result": result,
                "name": "",
                "url": url,
                "label": ev.get("label") or slack_format.pr_label(repo, number),
                "text": ev.get("text") or "",
            })
        return items
    items = []
    mapping = (
        ("merged", data.get("merged") or []),
        ("fix_queued", data.get("queued_fixes") or []),
        ("held", data.get("held") or []),
    )
    for result, refs in mapping:
        for ref in refs:
            repo, number, _rest = _parse_pr_ref(str(ref))
            if not repo or not number:
                continue
            url = "https://github.com/%s/pull/%s" % (repo, number)
            items.append(_ci_item("pr:%s:%s:%s" % (repo, number, result), "pr", repo, "PR #%s" % number, result, url))
    return items

def _load_json(text: str):
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def fetch_open_prs(repo: str, runner=_run_cmd) -> list:
    code, out, err = runner([
        "gh", "pr", "list", "--repo", repo, "--state", "open",
        "--json", "number,headRefName,url", "--limit", "50",
    ])
    if code != 0:
        raise RuntimeError("gh pr list failed for %s" % repo)
    data = _load_json(out) or []
    return data if isinstance(data, list) else []


def fetch_runs(repo: str, branch: str, runner=_run_cmd) -> list:
    code, out, err = runner([
        "gh", "run", "list", "--repo", repo, "--branch", branch,
        "--status", "completed", "--limit", str(RUN_LIMIT),
        "--json", "databaseId,headBranch,conclusion,status,url,event,displayTitle,name,number",
    ])
    if code != 0:
        raise RuntimeError("gh run list failed for %s" % repo)
    data = _load_json(out) or []
    return data if isinstance(data, list) else []


def collect_github_runs(repo: str, default_branch: str, runner=_run_cmd) -> list:
    prs = fetch_open_prs(repo, runner=runner)
    branches = {default_branch: None}
    for pr in prs:
        head = pr.get("headRefName") or ""
        if head:
            branches[head] = pr
    seen = set()
    items = []
    for branch, pr in branches.items():
        for run in fetch_runs(repo, branch, runner=runner):
            run_id = run.get("databaseId")
            if run_id is None or run_id in seen:
                continue
            if (run.get("status") or "") != "completed":
                continue
            conclusion = (run.get("conclusion") or "").lower()
            if conclusion not in COMPLETED_RUN:
                continue
            seen.add(run_id)
            head = run.get("headBranch") or branch
            pr_info = pr
            if pr_info is None:
                for cand in prs:
                    if cand.get("headRefName") == head:
                        pr_info = cand
                        break
            if pr_info:
                where = "PR #%s" % pr_info.get("number")
            else:
                where = head
            result = COMPLETED_RUN[conclusion]
            name = (run.get("name") or "CI").strip()
            url = run.get("url") or ""
            items.append(_ci_item(
                "run:%s:%s" % (repo, run_id), "ci", repo, where, result, url, name,
            ))
    return items


def _vercel_items_for_project(project: str, repo: str, prs: list, runner=_run_cmd):
    wanted = repo.split("/", 1)[-1].lower()
    code, out, err = runner([
        "vercel", "ls", project, "--json", "--limit", str(DEPLOY_LIMIT), "--yes",
    ])
    if code != 0:
        raise RuntimeError("vercel ls failed for %s" % project)
    data = _load_json(out) or {}
    deployments = data.get("deployments") if isinstance(data, dict) else data
    if not isinstance(deployments, list):
        return []
    items = []
    for dep in deployments:
        if not isinstance(dep, dict):
            continue
        meta = dep.get("meta") or {}
        git_repo = str(meta.get("githubRepo") or "").lower()
        git_org = str(meta.get("githubOrg") or meta.get("githubCommitOrg") or "").lower()
        # Accept unlinked names only when the project was explicitly mapped.
        if git_repo and git_repo != wanted.lower():
            continue
        if git_org and git_org != "rodneyg":
            continue
        state = (dep.get("state") or "").upper()
        if state not in VERCEL_STATE:
            continue
        url = dep.get("url") or ""
        deploy_id = url or "%s:%s" % (project, dep.get("createdAt") or dep.get("ready") or "")
        if not deploy_id:
            continue
        ref = meta.get("githubCommitRef") or ""
        pr_id = meta.get("githubPrId")
        if pr_id:
            where = "PR #%s" % pr_id
        elif ref:
            # Map branch to an open PR number when we have one.
            where = ref
            for pr in prs:
                if pr.get("headRefName") == ref:
                    where = "PR #%s" % pr.get("number")
                    break
        else:
            where = dep.get("target") or "deploy"
        link = ("https://%s" % url) if url and not url.startswith("https://") else url
        items.append(_ci_item(
            "vercel:%s" % deploy_id, "deploy", repo, where, VERCEL_STATE[state], link,
        ))
    return items


def collect_github_deployments(repo: str, runner=_run_cmd) -> list:
    code, out, err = runner([
        "gh", "api", "repos/%s/deployments?per_page=%s" % (repo, DEPLOY_LIMIT),
    ])
    if code != 0:
        return []
    deploys = _load_json(out) or []
    if not isinstance(deploys, list):
        return []
    items = []
    for dep in deploys:
        if not isinstance(dep, dict):
            continue
        dep_id = dep.get("id")
        if dep_id is None:
            continue
        scode, sout, _ = runner([
            "gh", "api", "repos/%s/deployments/%s/statuses?per_page=5" % (repo, dep_id),
        ])
        if scode != 0:
            continue
        statuses = _load_json(sout) or []
        if not isinstance(statuses, list) or not statuses:
            continue
        latest = statuses[0]
        state = (latest.get("state") or "").lower()
        if state not in GH_DEPLOY_STATE:
            continue
        env = dep.get("environment") or "deploy"
        link = latest.get("target_url") or latest.get("log_url") or dep.get("url") or ""
        # Never include descriptions (they can contain emails).
        items.append(_ci_item(
            "ghdeploy:%s:%s" % (repo, dep_id), "deploy", repo, env, GH_DEPLOY_STATE[state], link,
        ))
    return items


def collect_all(runner=_run_cmd, queue: Path | None = None) -> tuple[list, list]:
    """Return (items, gaps). Includes PR lifecycle events from pr_sweep state."""
    items = []
    gaps = []
    for spec in REPOS:
        repo = spec["repo"]
        try:
            prs = fetch_open_prs(repo, runner=runner)
        except Exception as exc:
            gaps.append("github runs: %s (%s)" % (repo, type(exc).__name__))
            prs = []
        else:
            try:
                items.extend(collect_github_runs(repo, spec["default_branch"], runner=runner))
            except Exception as exc:
                gaps.append("github runs: %s (%s)" % (repo, type(exc).__name__))
        vercel_ok = False
        if spec["vercel"]:
            for project in spec["vercel"]:
                try:
                    items.extend(_vercel_items_for_project(project, repo, prs, runner=runner))
                    vercel_ok = True
                except Exception as exc:
                    gaps.append("vercel %s: %s" % (project, type(exc).__name__))
        if spec["vercel"] and not vercel_ok:
            items.extend(collect_github_deployments(repo, runner=runner))
            gaps.append("vercel unavailable for %s; used GitHub deployment statuses" % repo)
        if not spec["vercel"]:
            items.extend(collect_github_deployments(repo, runner=runner))
            gaps.append("no Vercel project linked to %s; used GitHub deployment statuses" % repo)
    # Dedupe within this poll by id, keep first.
    unique = []
    seen = set()
    for item in items:
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        unique.append(item)
    # Unique gaps
    gap_seen = []
    for gap in gaps:
        if gap not in gap_seen:
            gap_seen.append(gap)
    if queue is not None:
        for item in collect_pr_sweep_events(queue):
            if item["id"] not in seen:
                seen.add(item["id"])
                unique.append(item)
    return unique, gap_seen


def plan_posts(items: list, state: dict) -> tuple[list, dict, bool]:
    """Return (new_items, new_state, first_run)."""
    prev_ids = set(state.get("ids") or [])
    first_run = not bool(state.get("seeded"))
    all_ids = sorted(set(prev_ids) | {item["id"] for item in items})
    new_state = {
        "seeded": True,
        "ids": all_ids,
        "gaps": list(state.get("gaps") or []),
    }
    if first_run:
        return [], new_state, True
    fresh = [item for item in items if item["id"] not in prev_ids]
    return fresh, new_state, False


def run(queue: Path, dry_run: bool = False, seed_only: bool = False, runner=_run_cmd, now=None) -> dict:
    lock = acquire_lock(queue)
    if lock is None:
        return {"ok": True, "skipped": "locked"}
    try:
        path = state_path(queue)
        state = load_state(path)
        items, gaps = collect_all(runner=runner, queue=queue)
        fresh, new_state, first_run = plan_posts(items, state)
        if gaps:
            merged = list(new_state.get("gaps") or [])
            for gap in gaps:
                if gap not in merged:
                    merged.append(gap)
            new_state["gaps"] = merged
        already_seeded = bool(state.get("seeded"))
        if dry_run:
            digest = slack_rate.preview_flush(
                queue, "ci-and-prs", now=now, extra=fresh if already_seeded else []
            )
            return {
                "ok": True,
                "seeded": already_seeded,
                "planned": 0 if not already_seeded else (1 if digest else 0),
                "sent": 0,
                "dry_run": True,
                "posts": [digest] if digest else [],
                "held": 0 if not already_seeded else len(fresh),
                "would_seed": not already_seeded,
                "gaps": gaps,
            }
        if not already_seeded or seed_only:
            save_state(path, new_state)
            return {
                "ok": True,
                "seeded": True,
                "planned": 0,
                "sent": 0,
                "held": 0,
                "gaps": gaps,
                "seed_only": seed_only,
            }
        if fresh:
            slack_rate.enqueue_items(queue, "ci-and-prs", fresh, now=now)
        save_state(path, new_state)
        sent = 0
        errors = []
        digest = None
        try:
            flushed = slack_rate.flush_due(queue, now=now, poster=slack_post.post, channels=["ci-and-prs"])
            if flushed.get("_errors"):
                errors.extend(str(v) for v in flushed["_errors"].values())
            digest = flushed.get("ci-and-prs")
            sent = 1 if digest else 0
        except slack_post.SlackPostError as exc:
            errors.append(str(exc))
        result = {
            "ok": not errors,
            "seeded": True,
            "planned": sent,
            "sent": sent,
            "held": 0 if digest else len(slack_rate.pending_items(queue, "ci-and-prs")),
            "gaps": gaps,
        }
        if errors:
            result["errors"] = errors
        return result
    finally:
        lock.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--seed-only", action="store_true")
    args = parser.parse_args(argv)
    queue = Path(args.queue) if args.queue else _queue_default()
    result = run(queue, dry_run=args.dry_run, seed_only=args.seed_only)
    printable = {k: v for k, v in result.items() if k != "posts"}
    print(json.dumps(printable, default=str))
    if args.dry_run and result.get("posts"):
        for text in result["posts"]:
            print("---")
            print(slack_post.sanitize(text))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
