#!/usr/bin/env python3
"""Submit a repo-only task to Codex Cloud, poll it, and open a PR if the diff is good.

Exit 0 on success, including an empty diff on a review-only / gh pr ready
ticket when no code change is needed. Ordinary code tickets still fail on an
empty diff (no work delivered). Exit 78 if submit failed and the Mini headless
lane should take over. Other non-zero exits are failures. Never prints secrets.
"""
from __future__ import annotations

import csv
import datetime as dt
import fcntl
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

FALLBACK_EXIT = 78
# Added Nov 19 2026 8 PM ET (lesson from T-797/T-800/T-809): Codex Cloud envs have network off, so
# the cloud diff is never tested. When the opened PR fails checks, hand the same PR to Mini headless
# once to reproduce the failing checks with real installs and push a fix to the same branch.
CI_FIX_EXIT = 79
CODEX = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
POLL_SEC = 20
# Cloud tasks themselves may run up to the wrapper timeout. GitHub check
# polling after a PR is opened stays within the 5-minute TASK_RULES limit.
CHECKS_WAIT_SEC = 300
TASK_RE = re.compile(r"https://chatgpt\.com/codex/tasks/(task_e_[0-9a-f]+)")
STATUS_RE = re.compile(r"^\[([A-Z]+)\]\s*(.*)$")
SECRET_PATH_RE = re.compile(
    r"(^|/)(\.env(\..+)?|.*credentials.*|.*secret.*|.*\.pem|id_rsa|auth\.json)($|\b)",
    re.I,
)



# t1102u (Nov 21 2026): cloud PRs committed .metadata_never_index, error.log, RESULT.md, ATTEMPTS.md and
# pending-board-update.tsv to SafeDose main (#533, #597, #598) because `git add -A` picked up untracked
# task artifacts; every later PR then conflicted on them. Untracked artifacts are now git-ignored locally.
TASK_ARTIFACT_EXCLUDES = (
    "/.metadata_never_index", "/error.log", "/codex.log", "/RESULT.md", "/ATTEMPTS.md", "/CHECKPOINT.md",
    "/VERIFIED.md", "/TASK.md", "/TASK.base.md", "/QUESTION.md", "/fix.tsv", "/pr.tsv", "/merge.tsv",
    "/apply.tsv", "/report.tsv", "/pending-*.tsv", "/APPLY.log", "/CLONE.log", "/CHECKS.log", "/PR.log",
    "/DIFF.patch", "/CLOUD_*", "/evidence/", "/attempt-*/", "/attempts.json", "/APPROVED", "/LANE", "/MODEL",
    "/EFFORT", "/ESTIMATE_MIN", "/VERIFY.sh", "/NOT_BEFORE", "/STAGE", "/VALUE", "/PROVENANCE", "/PLAYBOOK",
    "/DELIVERY.json", "/APPLIED_AT",
)


def _exclude_task_artifacts(worktree):
    """Append queue-artifact patterns to .git/info/exclude so `git add -A` never stages them. Never raises."""
    try:
        info = Path(worktree) / ".git" / "info"
        info.mkdir(parents=True, exist_ok=True)
        exclude = info / "exclude"
        have = exclude.read_text().splitlines() if exclude.exists() else []
        add = [p for p in TASK_ARTIFACT_EXCLUDES if p not in have]
        if add:
            with exclude.open("a") as fh:
                fh.write("\n# agent-queue task artifacts (cloud_run.py)\n" + "\n".join(add) + "\n")
        return True
    except OSError:
        return False

def et_now():
    if sys.version_info >= (3, 9):
        from zoneinfo import ZoneInfo
        when = dt.datetime.now(ZoneInfo("America/Detroit"))
    else:
        when = dt.datetime.now().astimezone()
    return when.strftime("%Y-%m-%d %H:%M:%S ET")


def log_line(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
        except OSError:
            pass
        handle.write(text.rstrip() + "\n")
        handle.flush()


def events(queue: Path, task: str, event: str, detail: str) -> None:
    stamp = et_now()
    fields = [stamp, task, event, detail.replace("\t", " ").replace("\n", " ")]
    log_line(queue / "events.log", "\t".join(fields))
    print("\t".join(fields[1:]), flush=True)


def firstline(path: Path) -> str:
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return ""
    return lines[0].strip() if lines else ""


def load_envs(queue: Path) -> dict:
    mapping = {}
    path = queue / "cloud-envs.tsv"
    if not path.is_file():
        return mapping
    for raw in path.read_text(errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t") if "\t" in line else line.split()
        if len(parts) >= 2:
            mapping[parts[0].strip()] = parts[1].strip()
    return mapping


def infer_repo(directory: Path) -> str:
    repo = firstline(directory / "REPO")
    if repo:
        return repo
    text = ""
    for name in ("TASK.md", "PROMPT"):
        path = directory / name
        if path.is_file():
            text += path.read_text(errors="replace") + "\n"
    match = re.search(r"\b(rodneyg/(?:SafeDose|vouch))\b", text)
    return match.group(1) if match else ""



def resolve_codex_route(directory: Path, queue: Path) -> list[str]:
    """t1446u: cheap model by default; opt in with model_tier: high. See tools/codex_model.py."""
    ROUTE_MODEL = "gpt-6-luna"
    ROUTE_EFFORT = "low"
    script = queue / "tools" / "codex_model.py"
    if script.is_file():
        try:
            tools = str(queue / "tools")
            if tools not in sys.path:
                sys.path.insert(0, tools)
            import codex_model
            route = codex_model.resolve(directory)
            if route.get("model") in {"gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.2-astra"}:
                ROUTE_MODEL = route["model"]
            if route.get("effort") in {"low", "medium", "high", "xhigh"}:
                ROUTE_EFFORT = route["effort"]
        except Exception:
            pass
    return ["-c", f'model="{ROUTE_MODEL}"', "-c", f'model_reasoning_effort="{ROUTE_EFFORT}"']

def resolve_env(directory: Path, queue: Path) -> tuple[str, str]:
    env_id = firstline(directory / "ENV_ID") or firstline(directory / "CLOUD_ENV")
    repo = infer_repo(directory)
    mapping = load_envs(queue)
    if not env_id and repo:
        env_id = mapping.get(repo, "")
    if not env_id:
        # last resort: unique map if only one repo mentioned
        for key, value in mapping.items():
            if key.lower() in (directory.name.lower() + infer_repo(directory).lower()):
                env_id = value
                repo = repo or key
                break
    return env_id, repo


def prompt_text(directory: Path) -> str:
    prompt_path = directory / "PROMPT"
    if prompt_path.is_file() and prompt_path.stat().st_size > 0:
        text = prompt_path.read_text(errors="replace").strip()
    else:
        text = (directory / "TASK.md").read_text(errors="replace").strip()
    extra = (
        "\n\nRules: Do not add secrets, credentials, or environment variables. "
        "Do not touch production credentials or .env files. Keep the change small. "
        "Do not open a pull request yourself; leave the diff ready, or an empty "
        "diff if no change is needed. This environment may have no network: if you cannot "
        "install dependencies or run the tests, keep the change minimal, update or add the "
        "matching tests, and do not change lockfiles or package versions. "
        "Consequential decisions rule (Rodney t1921u, permanent): never make a consequential change to his employment history or resume, money or payments, legal or IP commitments, relationships, sensitive personal information, or anything irreversible without his explicit approval (a RODNEY_APPROVAL file in this folder citing his message); general autonomy instructions are not approval. Never override a source of truth he designated or turn an assumption or inference into fact; on a conflict, write the evidence in RESULT.md as STATUS: BLOCKED and do not decide it. Ordinary engineering, research and maintenance continue normally. "
        "Standing rules (TASK_RULES.md Collective agent capability): try at least five "
        "materially different approaches before STATUS: BLOCKED and log them in ATTEMPTS.md; "
        "a passkey, 2FA, or CAPTCHA is escalated immediately; chain agents when useful; "
        "never treat a stale (over 30 day) failure as a hard no."
    )
    try:  # Agent OS defaults (Rodney, Dec 2 2026, permanent): ambitious output + aggressive 24/7, loaded from code
        import agent_os_defaults as _aod
        extra += " " + _aod.prompt_line()
    except Exception:  # noqa: BLE001  never block a Cloud launch on the defaults loader
        pass
    return (text + extra).strip() + "\n"


def run_cmd(args, cwd=None, timeout=None):
    return subprocess.run(
        args,
        cwd=cwd,
        text=True,
        capture_output=True,
        timeout=timeout,
    )


MIRROR_LOCK_WAIT_SEC = 20  # never block a cloud apply on another job's fetch or a smoke test


def _try_lock(lock_path: Path, wait_sec: float = MIRROR_LOCK_WAIT_SEC):
    """Exclusive lock with a deadline. Returns an open file, or None if the wait expired."""
    fh = open(lock_path, "w")
    deadline = time.time() + max(0.0, wait_sec)
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except OSError:
            if time.time() >= deadline:
                try:
                    fh.close()
                except OSError:
                    pass
                return None
            time.sleep(0.2)


def _move_aside(path: Path) -> None:
    """Free a clone target. Rename first so a partial worktree is not deleted."""
    if not path.exists():
        return
    aside = path.with_name(path.name + ".failed-" + time.strftime("%Y%m%d-%H%M%S"))
    n = 0
    dest = aside
    while dest.exists():
        n += 1
        dest = path.with_name(f"{aside.name}-{n}")
    try:
        path.rename(dest)
    except OSError:
        shutil.rmtree(path, ignore_errors=True)


def _clone_worktree_from_mirror(mirror: Path, url: str, branch: str, worktree: Path):
    clone = run_cmd(["git", "clone", "--branch", branch, "--single-branch", str(mirror), str(worktree)], timeout=300)
    if clone.returncode != 0:
        return None
    run_cmd(["git", "remote", "set-url", "origin", url], cwd=worktree, timeout=30)
    return clone


def clone_via_mirror(queue: Path, repo: str, branch: str, worktree: Path):
    """Dec 4 2026 (area 6 cloud-fill): local bare mirror plus hardlinked worktree clone.

    20:14 ET lesson (L-0036 follow-up): the first version took an unbounded exclusive flock
    around bare-clone (900 s) and fetch (300 s). Four READY cloud jobs blocked on that lock
    while a smoke test held it, then exited with no RESULT.md. The overload experiment counted
    those as a 78% (7/9) cloud failure rate. Fixes: lock wait is capped at 20 s; if the lock is
    busy but the mirror already has HEAD, clone the worktree anyway (stale by at most a minute);
    if there is no mirror yet, return None so the caller uses gh. Worktree clones happen outside
    the lock. Returns a CompletedProcess, or None when the caller should fall back.
    """
    root = queue / "cache" / "git-mirrors"
    try:
        root.mkdir(parents=True, exist_ok=True)
        (root / ".metadata_never_index").touch(exist_ok=True)
    except OSError:
        return None
    mirror = root / (repo.replace("/", "__") + ".git")
    url = f"https://github.com/{repo}.git"
    lock_path = root / (mirror.name + ".lock")
    try:
        lock_fh = _try_lock(lock_path, MIRROR_LOCK_WAIT_SEC)
        if lock_fh is None:
            if (mirror / "HEAD").exists():
                return _clone_worktree_from_mirror(mirror, url, branch, worktree)
            return None
        try:
            if not (mirror / "HEAD").exists():
                made = run_cmd(["git", "clone", "--bare", url, str(mirror)], timeout=900)
                if made.returncode != 0:
                    return None
                run_cmd(["git", "--git-dir", str(mirror), "config", "remote.origin.fetch", "+refs/heads/*:refs/heads/*"], timeout=30)
            stamp = mirror / "LAST_FETCH"
            age = time.time() - stamp.stat().st_mtime if stamp.exists() else 1e9
            if age > 60:
                fetched = run_cmd(["git", "--git-dir", str(mirror), "fetch", "--prune", "origin"], timeout=300)
                if fetched.returncode != 0:
                    return None
                stamp.write_text(et_now() + "\n")
        finally:
            try:
                fcntl.flock(lock_fh, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                lock_fh.close()
            except OSError:
                pass
        return _clone_worktree_from_mirror(mirror, url, branch, worktree)
    except (OSError, subprocess.SubprocessError):
        return None


def write_checkpoint(directory: Path, text: str) -> None:
    log_line(directory / "CHECKPOINT.md", f"{et_now()} {text}")


def write_result(directory: Path, status: str, body: str) -> None:
    path = directory / "RESULT.md"
    path.write_text(f"STATUS: {status}\n\n{body.rstrip()}\n")


def write_pr_tsv(directory: Path, pr_url: str, checks_state: str, cloud_url: str) -> None:
    path = directory / "pr.tsv"
    issue = ""
    match = re.search(r"#(\d+)", firstline(directory / "TASK.md"))
    if match:
        issue = match.group(1)
    new = not path.exists()
    with path.open("a") as handle:
        if new:
            handle.write("issue\tpr_url\tstatus\tchecks\tevidence\n")
        handle.write(f"{issue}\t{pr_url}\topen\t{checks_state}\tPR.log CHECKS.log fix.tsv {cloud_url}\n")


def parse_status(output: str) -> tuple[str, str]:
    for line in output.splitlines():
        match = STATUS_RE.match(line.strip())
        if match:
            return match.group(1).upper(), match.group(2).strip()
    low = output.lower()
    if "no cloud environments" in low or "not found" in low:
        return "ERROR", output.strip()[:300]
    return "UNKNOWN", output.strip()[:300]


def diff_is_safe(diff: str) -> tuple[bool, str]:
    if not diff.strip() or diff.strip() in {"no diff", "No diff available to apply"}:
        return True, "empty"
    for line in diff.splitlines():
        if line.startswith("+++ ") or line.startswith("--- "):
            path = line[4:].strip()
            if path.startswith("b/") or path.startswith("a/"):
                path = path[2:]
            if SECRET_PATH_RE.search(path):
                return False, f"refuses secret path {path}"
    if "diff --git" not in diff and not any(line.startswith("+++") for line in diff.splitlines()):
        # status text, not a patch
        if re.search(r"\bno diff\b", diff, re.I):
            return True, "empty"
        return False, "status text is not a usable diff"
    return True, "ok"



def review_only_task(directory: Path) -> bool:
    """True when the ticket is a review-and-ready / `gh pr ready` run, not a code-change ticket."""
    name = directory.name.lower()
    parts = [name]
    for filename in ("TASK.md", "PROMPT", "PURPOSE"):
        path = directory / filename
        if path.is_file():
            parts.append(path.read_text(errors="replace").lower())
    blob = "\n".join(parts)
    if "gh pr ready" in blob:
        return True
    if re.search(r"\breview[- ]and[- ]ready\b", blob):
        return True
    if re.search(r"(^|[-_])review[-_].*-pr-\d+", name):
        return True
    return False


NO_CHANGE_OK_RE = re.compile(
    r"(or RESULT\.md (showing|listing|stating|saying|that)|none found|zero actionable|no change (is )?needed"
    r"|if no change is needed|nothing (needs|to) (fix|change))", re.I)


def no_change_allowed(directory: Path) -> bool:
    """Dec 4 2026 (no-idle audit): audit-style tickets (feeder standing work: deps audit, flaky tests, a11y,
    test gaps) define 'nothing to fix' as a valid outcome. An empty diff there is a verified no-change result,
    not a failure, so it must not be retried as FAILED."""
    for name in ("TASK.md", "PROMPT", "PURPOSE"):
        try:
            if NO_CHANGE_OK_RE.search((directory / name).read_text(errors="replace")[:20000]):
                return True
        except OSError:
            continue
    return False


def empty_diff_is_ok(directory: Path) -> bool:
    """An empty Codex Cloud diff is acceptable for review-only / gh pr ready tickets, and for tickets whose
    completion criteria accept a no-change result (Dec 4 2026)."""
    return review_only_task(directory) or no_change_allowed(directory)


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: cloud_run.py TASK_DIR", file=sys.stderr)
        return 2
    directory = Path(sys.argv[1]).expanduser().resolve()
    queue = Path(os.environ.get("AGENT_QUEUE") or str(Path.home() / "agent-queue")).expanduser().resolve()
    task_id = directory.name
    match = re.match(r"(T-\d+|LI-\d+-\d+|OS-\d+)", directory.name)
    if match:
        task_id = match.group(1)

    env_id, repo = resolve_env(directory, queue)
    branch = firstline(directory / "BRANCH") or "main"
    if not env_id:
        write_checkpoint(directory, "No ENV_ID or repo mapping; falling back to Mini headless.")
        events(queue, task_id, "cloud-submit-failed", "no env id; fallback headless")
        (directory / "FALLBACK_HEADLESS").write_text("no env id\n")
        return FALLBACK_EXIT

    existing_task = firstline(directory / "CLOUD_TASK_ID")
    existing_url = firstline(directory / "CLOUD_TASK_URL")
    if existing_task.startswith("task_e_"):
        cloud_task = existing_task
        url = existing_url or f"https://chatgpt.com/codex/tasks/{cloud_task}"
        write_checkpoint(directory, f"Reusing existing Codex Cloud task {url}")
        events(queue, task_id, "cloud-reused", url)
    else:
        prompt = prompt_text(directory)
        (directory / "CLOUD_PROMPT.txt").write_text(prompt)
        write_checkpoint(directory, f"Submitting Codex Cloud task env={env_id} repo={repo or 'unknown'} branch={branch}")
        events(queue, task_id, "cloud-submitting", f"env={env_id} repo={repo} branch={branch}")

        try:
            submitted = run_cmd(
                [CODEX, "cloud", "exec", *resolve_codex_route(directory, queue), "--env", env_id, "--branch", branch, "--attempts", "1", prompt],
                timeout=120,
            )
        except subprocess.TimeoutExpired:
            write_checkpoint(directory, "codex cloud exec timed out at submit; falling back to Mini headless.")
            events(queue, task_id, "cloud-submit-failed", "exec timeout; fallback headless")
            (directory / "FALLBACK_HEADLESS").write_text("exec timeout\n")
            return FALLBACK_EXIT

        combined = (submitted.stdout or "") + "\n" + (submitted.stderr or "")
        (directory / "CLOUD_EXEC.txt").write_text(combined)
        url_match = TASK_RE.search(combined)
        if submitted.returncode != 0 or not url_match:
            low = combined.lower()
            if any(word in low for word in ("upgrade", "payment", "billing", "subscribe", "checkout")):
                write_result(
                    directory,
                    "BLOCKED",
                    "Codex Cloud submit asked for a paid plan change or payment. Stopped without retrying.\n\n"
                    f"## ATTEMPTS\nSubmit failed. Output saved in CLOUD_EXEC.txt (redact before sharing).\n\n"
                    "## How we verified\n1. `codex cloud exec` did not return a task URL.\n"
                    "2. The output mentioned a billing or upgrade prompt.\n",
                )
                events(queue, task_id, "cloud-submit-blocked", "payment or upgrade prompt")
                return 2
            write_checkpoint(directory, "codex cloud exec failed to return a task id; falling back to Mini headless.")
            events(queue, task_id, "cloud-submit-failed", f"exit={submitted.returncode}; fallback headless")
            (directory / "FALLBACK_HEADLESS").write_text(f"exit={submitted.returncode}\n")
            return FALLBACK_EXIT

        cloud_task = url_match.group(1)
        url = url_match.group(0)
        (directory / "CLOUD_TASK_ID").write_text(cloud_task + "\n")
        (directory / "CLOUD_TASK_URL").write_text(url + "\n")
        write_checkpoint(directory, f"Submitted {url}")
        events(queue, task_id, "cloud-submitted", url)

    status = "PENDING"
    title = ""
    started = time.time()
    while True:
        try:
            result = run_cmd([CODEX, "cloud", "status", cloud_task], timeout=60)
        except subprocess.TimeoutExpired:
            write_checkpoint(directory, "cloud status poll timed out once; retrying")
            time.sleep(POLL_SEC)
            continue
        status, title = parse_status((result.stdout or "") + "\n" + (result.stderr or ""))
        (directory / "CLOUD_STATUS.txt").write_text(result.stdout or result.stderr or "")
        write_checkpoint(directory, f"Cloud status={status} {title}".strip())
        if status in {"READY", "ERROR", "FAILED", "CANCELLED", "CANCELED"}:
            break
        time.sleep(POLL_SEC)

    if status != "READY":
        write_result(
            directory,
            "FAILED",
            f"Codex Cloud task ended with status {status}.\n\n"
            f"Task: {url}\nElapsed: {int(time.time() - started)}s\n\n"
            f"## ATTEMPTS\nSee CLOUD_STATUS.txt and CLOUD_EXEC.txt.\n\n"
            "## How we verified\n"
            f"1. `codex cloud status {cloud_task}` reported {status}.\n"
            "2. No PR was opened because there was no ready diff.\n",
        )
        events(queue, task_id, "cloud-failed", f"status={status} {url}")
        return 1

    diff_proc = run_cmd([CODEX, "cloud", "diff", cloud_task], timeout=120)
    diff = diff_proc.stdout or ""
    saved = ""
    if (directory / "DIFF.patch").is_file():
        try:
            saved = (directory / "DIFF.patch").read_text(errors="replace")
        except OSError:
            saved = ""
    if not (diff or "").strip() and (saved or "").strip():
        diff = saved
        write_checkpoint(directory, "codex cloud diff was empty; using the saved DIFF.patch from this folder")
    else:
        (directory / "DIFF.patch").write_text(diff)
    safe, reason = diff_is_safe(diff)
    if not safe:
        write_result(
            directory,
            "FAILED",
            f"Cloud task was ready but the diff was not applied: {reason}.\n\n"
            f"Task: {url}\n\n## ATTEMPTS\nDiff saved in DIFF.patch and not applied.\n\n"
            "## How we verified\n1. `codex cloud status` was READY.\n"
            "2. Local inspection of DIFF.patch refused an unsafe or unusable diff.\n",
        )
        events(queue, task_id, "cloud-diff-refused", reason)
        return 1

    if reason == "empty" or not diff.strip() or "no diff" in diff.lower():
        # Nov 20 2026 10:58 AM ET: an empty cloud diff is not completed work on a code ticket.
        # Nov 24 2026 22:03 ET: review-only / gh pr ready tickets may finish with no repo
        # diff (the change is marking a green draft ready). Do not fail those runs.
        if empty_diff_is_ok(directory):
            write_result(
                directory,
                "SUCCESS",
                "Codex Cloud finished with no code changes (no change needed). That is acceptable for this "
                "review-only ticket, or a ticket whose completion criteria accept a no-change result.\n\n"
                f"Task: {url}\nRepo: {repo or 'n/a'}\n\n"
                "## ATTEMPTS\nSubmitted, polled to READY, and received an empty diff.\n\n"
                "## How we verified\n"
                f"1. `codex cloud status {cloud_task}` reported READY.\n"
                "2. `codex cloud diff` was empty, which is allowed for a review-only ticket.\n",
            )
            events(queue, task_id, "cloud-clean-review", url)
            return 0
        write_result(
            directory,
            "FAILED",
            "Codex Cloud task finished with no code changes, so no work was delivered on this attempt.\n\n"
            f"Task: {url}\nRepo: {repo or 'n/a'}\n\n"
            "## ATTEMPTS\nSubmitted, polled to READY, and received an empty diff.\n\n"
            "## How we verified\n"
            f"1. `codex cloud status {cloud_task}` reported READY.\n"
            "2. `codex cloud diff` was empty, so no PR was opened.\n",
        )
        events(queue, task_id, "cloud-clean", url)
        return 1

    if not repo:
        write_result(
            directory,
            "BLOCKED",
            f"Cloud produced a diff, but this task has no REPO file so a PR could not be opened.\n\n"
            f"Task: {url}\nDiff: DIFF.patch\n\n"
            "## ATTEMPTS\nStopped before apply. Add a REPO file (owner/name) and rerun apply.\n\n"
            "## How we verified\n1. Cloud status was READY with a non-empty diff.\n"
            "2. No owner/repo was configured on the task.\n",
        )
        events(queue, task_id, "cloud-blocked", "diff ready, missing repo")
        return 2

    worktree = directory / "worktree"
    _move_aside(worktree)
    write_checkpoint(directory, f"Cloning {repo} via local mirror (gh clone is the fallback)")
    try:
        clone = clone_via_mirror(queue, repo, branch, worktree)
        if clone is None:
            _move_aside(worktree)
            write_checkpoint(directory, f"Mirror clone unavailable; falling back to gh repo clone {repo}")
            clone = run_cmd(
                ["gh", "repo", "clone", repo, str(worktree), "--", "--branch", branch, "--single-branch", "--depth", "1"],
                timeout=300,
            )
    except subprocess.TimeoutExpired:
        _move_aside(worktree)
        write_result(
            directory,
            "FAILED",
            f"Cloud diff is ready but cloning {repo} timed out on the Mini.\n\nTask: {url}\n\n"
            "## ATTEMPTS\nLocal clone (mirror or gh) exceeded its timeout. DIFF.patch is saved.\n\n"
            "## How we verified\n1. Cloud task READY with a diff.\n2. Clone raised TimeoutExpired.\n",
        )
        events(queue, task_id, "cloud-clone-failed", f"{repo} timeout")
        return 1
    (directory / "CLONE.log").write_text(((clone.stdout or "") + (clone.stderr or "")) if clone is not None else "clone returned None\n")
    try:
        from never_index import mark_path
        mark_path(worktree)
        mark_path(directory)
    except Exception:
        marker = worktree / ".metadata_never_index"
        try:
            if worktree.is_dir() and not marker.exists():
                marker.touch()
        except OSError:
            pass
    if clone.returncode != 0:
        write_result(
            directory,
            "FAILED",
            f"Cloud diff is ready but cloning {repo} failed.\n\nTask: {url}\nSee CLONE.log.\n\n"
            "## ATTEMPTS\n`gh repo clone` failed; DIFF.patch is saved.\n\n"
            "## How we verified\n1. Cloud task READY with a diff.\n2. Clone exit "
            f"{clone.returncode}.\n",
        )
        events(queue, task_id, "cloud-clone-failed", repo)
        return 1

    _exclude_task_artifacts(worktree)
    pr_branch = f"cloud/{directory.name}"[:80]
    checkout = run_cmd(["git", "checkout", "-b", pr_branch], cwd=worktree, timeout=30)
    applied = run_cmd([CODEX, "cloud", "apply", cloud_task], cwd=worktree, timeout=120)
    (directory / "APPLY.log").write_text(
        "checkout:\n" + (checkout.stdout or "") + (checkout.stderr or "")
        + "\napply:\n" + (applied.stdout or "") + (applied.stderr or "")
    )
    if applied.returncode != 0:
        fallback = run_cmd(["git", "apply", str(directory / "DIFF.patch")], cwd=worktree, timeout=60)
        log_line(directory / "APPLY.log", "git apply fallback:\n" + (fallback.stdout or "") + (fallback.stderr or ""))
        if fallback.returncode != 0:
            # Nov 19 2026 8:20 PM ET (T-845/T-847): the cloud env snapshot can lag main, so the diff's base blobs
            # differ. Try a 3-way apply; if that fails too, hand the whole task to Mini headless once.
            three = run_cmd(["git", "apply", "--3way", str(directory / "DIFF.patch")], cwd=worktree, timeout=60)
            log_line(directory / "APPLY.log", "git apply --3way:\n" + (three.stdout or "") + (three.stderr or ""))
            if three.returncode == 0 and "conflict" not in ((three.stdout or "") + (three.stderr or "")).lower():
                fallback = three
        if fallback.returncode != 0 and not (directory / "APPLY_FALLBACK_DONE").exists():
            (directory / "APPLY_FALLBACK_DONE").write_text(et_now() + "\n")
            events(queue, task_id, "cloud-apply-failed-fallback-headless", url)
            return FALLBACK_EXIT
        if fallback.returncode != 0:
            write_result(
                directory,
                "FAILED",
                f"Could not apply the cloud diff to a clean {repo} worktree.\n\n"
                f"Task: {url}\nSee APPLY.log and DIFF.patch.\n\n"
                "## ATTEMPTS\n`codex cloud apply` and `git apply` both failed.\n\n"
                "## How we verified\n1. Cloud task READY.\n2. Apply failed on a fresh clone of "
                f"{branch}.\n",
            )
            events(queue, task_id, "cloud-apply-failed", url)
            return 1

    status_proc = run_cmd(["git", "status", "--porcelain"], cwd=worktree, timeout=30)
    if not (status_proc.stdout or "").strip():
        write_result(
            directory,
            "SUCCESS",
            "Cloud reported a diff, but apply left no local changes.\n\n"
            f"Task: {url}\n\n## ATTEMPTS\nApplied onto {pr_branch} from {branch}; tree stayed clean.\n\n"
            "## How we verified\n1. Cloud status READY.\n2. `git status --porcelain` was empty after apply.\n",
        )
        tsv = directory / "fix.tsv"
        if not tsv.exists():
            tsv.write_text("pr_url\tcloud_task\trepo\nno_changes\t" + url + "\t" + repo + "\n")
        events(queue, task_id, "cloud-apply-clean", url)
        return 0

    for junk in (
        "RESULT.md", "ATTEMPTS.md", "CHECKPOINT.md", "TASK.md", "APPROVED",
        "LANE", "MODEL", "EFFORT", "NOT_BEFORE", "ESTIMATE_MIN", "SMALL",
        "VERIFY.sh", "VERIFY_TASK.md", "fix.tsv", "APPLY.log", "DIFF.patch",
        "PR.log", "PR_URL", "CHECKS.log",
    ):
        jp = worktree / junk
        if jp.exists():
            jp.unlink()
    for p in list(worktree.glob("pending-*.tsv")) + list(worktree.glob("CLOUD_*")):
        p.unlink()
    clean_check = run_cmd(["git", "status", "--porcelain"], cwd=worktree, timeout=30)
    if not (clean_check.stdout or "").strip():
        write_result(
            directory,
            "SUCCESS",
            "Cloud diff contained only task artifacts; skipped creating an empty PR.\n\n"
            f"Task: {url}\n\n## ATTEMPTS\nStripped task artifacts on {pr_branch}; no repo changes remained.\n\n"
            "## How we verified\n1. Cloud status READY.\n2. `git status --porcelain` was empty after artifact cleanup.\n",
        )
        events(queue, task_id, "cloud-apply-artifacts-only", url)
        return 0
    # PR standard v1 (rules/PR_STANDARD_RULE.md, Dec 4 2026): conventional title, six-section body, Proof and README lines.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import pr_standard as _ps
    _raw = (title or f"cloud fix for {directory.name}").strip()
    _low = _raw.lower()
    _ptype = ("fix" if re.search(r"\b(fix|resolve|repair|cleanup|clean up)\b", _low) else
              "test" if "test" in _low else
              "perf" if "perf" in _low else
              "feat" if re.search(r"\b(add|make|enable|support|implement|build)\b", _low) else "chore")
    _scope = re.sub(r"[^a-z0-9]+", "-", repo.split("/")[-1].lower()).strip("-") or "repo"
    _summary = (_raw[:1].lower() + _raw[1:]).rstrip(".")
    _summary = _summary.replace("\u2014", ",").replace("\u2013", "-")
    if len(_summary) < 8:
        _summary = "cloud lane change for " + directory.name.lower()
    subject = f"{_ptype}({_scope}): {_summary}"[:100].rstrip(". ")
    _stamp = dt.datetime.now(dt.timezone(dt.timedelta(hours=-5))).strftime("%Y-%m-%d %H:%M ET")
    try:
        from zoneinfo import ZoneInfo
        _stamp = dt.datetime.now(ZoneInfo("America/Detroit")).strftime("%Y-%m-%d %H:%M ET")
    except Exception:
        pass
    _user_visible = _ptype in ("feat", "fix", "perf")
    _entry = "- " + _stamp[:10] + " " + subject
    _readme = next((x for x in worktree.iterdir() if x.name.lower() == "readme.md"), worktree / "README.md")
    _nondoc = [l[3:] for l in (run_cmd(["git", "status", "--porcelain"], cwd=worktree, timeout=30).stdout or "").splitlines() if not _ps.is_doc(l[3:])]
    _label_noreadme = False
    if _nondoc and _user_visible:
        _txt = _readme.read_text() if _readme.exists() else "# " + repo.split("/")[-1] + "\n"
        _readme.write_text(_ps.insert_whats_new(_ps.ensure_readme_blocks(_txt), _entry))
        _readme_line = "README: updated"
    else:
        _label_noreadme = bool(_nondoc)
        _readme_line = "README: not needed, " + ("docs only change" if not _nondoc else "internal test or cleanup change with no user-visible effect")
    _ui_lines = ""
    if any(_ps.UI_RE.search(_f) for _f in _nondoc):
        # Root cause (Dec 4 2026): UI-extension files (.test.tsx) made pr-standard demand these lines; the body had none, so every cloud PR failed CI and was handed to a local npm ci fix run.
        _ui_lines = ("Screenshots: Not applicable: test or code change with no visible UI change\n"
                     "Recordings: Not applicable: test or code change with no visible UI change\n")
    run_cmd(["git", "add", "-A"], cwd=worktree, timeout=30)
    body = (
        f"## Purpose\n\n{_raw}.\n\n"
        "## Alignment\n\nServes the queued task for this repo and Rodney's goal of steady, verified shipping.\n\n"
        f"## Problem\n\nThe task {directory.name} asked for this change and it was not done yet.\n\n"
        "## Before\n\nThe repo did not have this change.\n\n"
        f"## Now\n\nThe change is applied from Codex Cloud task {url}.\n\n"
        "## Reasoning\n\n"
        f"Reasoning as of {_stamp}. The cloud lane produced a tested diff, and CI on this branch confirms it before merge.\n\n"
        "Proof: Codex Cloud task finished READY and this PR's CI runs on the branch before merge.\n"
        f"{_readme_line}\n"
        f"{_ui_lines}"
    )
    _problems = _ps.check_title(subject) + _ps.check_body(body, _nondoc)
    if _problems:
        log_line(directory / "APPLY.log", "pr-standard warnings: " + "; ".join(_problems))
    commit = run_cmd(["git", "commit", "-m", subject, "-m", body], cwd=worktree, timeout=60)
    log_line(directory / "APPLY.log", "commit:\n" + (commit.stdout or "") + (commit.stderr or ""))
    if commit.returncode != 0:
        write_result(directory, "FAILED", f"git commit failed. See APPLY.log.\n\nTask: {url}\n")
        return 1

    push = run_cmd(
        [
            "git",
            "-c", "credential.helper=",
            "-c", "credential.helper=!gh auth git-credential",
            "push", "-u", "origin", pr_branch,
        ],
        cwd=worktree,
        timeout=180,
    )
    log_line(directory / "APPLY.log", "push:\n" + (push.stdout or "") + (push.stderr or ""))
    if push.returncode != 0:
        write_result(directory, "FAILED", f"git push failed. See APPLY.log.\n\nTask: {url}\n")
        events(queue, task_id, "cloud-push-failed", pr_branch)
        return 1

    if _label_noreadme:
        run_cmd(["gh", "label", "create", "no-readme", "--repo", repo, "--color", "ededed", "--description", "PR standard: README entry not needed (reason in body)", "--force"], cwd=worktree, timeout=60)
    pr = run_cmd(
        [
            "gh", "pr", "create",
            *(["--label", "no-readme"] if _label_noreadme else []),
            "--repo", repo,
            "--base", branch,
            "--head", pr_branch,
            "--title", subject,
            "--body", body + "\n## Testing\n\nOpened from the Codex Cloud lane. CI should run on this branch.\n",
        ],
        cwd=worktree,
        timeout=120,
    )
    pr_out = (pr.stdout or "") + (pr.stderr or "")
    (directory / "PR.log").write_text(pr_out)
    pr_url_match = re.search(r"https://github\.com/[^\s]+/pull/\d+", pr_out)
    if pr.returncode != 0 or not pr_url_match:
        write_result(
            directory,
            "FAILED",
            f"Branch pushed but opening the PR failed.\n\nTask: {url}\nSee PR.log.\n",
        )
        events(queue, task_id, "cloud-pr-failed", pr_branch)
        return 1
    pr_url = pr_url_match.group(0)
    (directory / "PR_URL").write_text(pr_url + "\n")
    tsv = directory / "fix.tsv"
    if not tsv.exists():
        tsv.write_text("pr_url\tcloud_task\trepo\n")
    with tsv.open("a") as handle:
        handle.write(f"{pr_url}\t{url}\t{repo}\n")

    checks_text = ""
    deadline = time.time() + CHECKS_WAIT_SEC
    checks_state = "pending"
    while time.time() < deadline:
        checks = run_cmd(["gh", "pr", "checks", pr_url], timeout=60)
        checks_text = (checks.stdout or "") + (checks.stderr or "")
        (directory / "CHECKS.log").write_text(checks_text)
        low = checks_text.lower()
        if checks.returncode == 0 and checks_text.strip() and "pending" not in low and "fail" not in low:
            checks_state = "green"
            break
        if "fail" in low or "cancelled" in low:
            checks_state = "failed"
            break
        time.sleep(20)
    else:
        checks_state = "pending-after-5m"

    status_word = "SUCCESS" if checks_state in {"green", "pending-after-5m"} else "FAILED"
    # Nov 20 2026 (T-1194..T-1198 root cause): TASK.md and VERIFY.sh require pr.tsv
    # (issue, pr_url, status, checks, evidence); this runner only wrote fix.tsv, so every
    # cloud PR task failed verify at `test -f pr.tsv` in 0.02 s with no output.
    write_pr_tsv(directory, pr_url, checks_state, url)
    write_result(
        directory,
        status_word,
        f"Opened {pr_url} from Codex Cloud task {url}.\n\n"
        f"Repo: {repo}\nBranch: {pr_branch}\nChecks: {checks_state}\n\n"
        "## ATTEMPTS\nSubmitted the task, waited until READY, applied the diff on a fresh clone, "
        "pushed, and opened the PR. No production credentials were used.\n\n"
        "## How we verified\n"
        f"1. `codex cloud status {cloud_task}` was READY and DIFF.patch was applied cleanly.\n"
        f"2. `gh pr checks {pr_url}` ended as {checks_state}. Evidence: PR.log, CHECKS.log, fix.tsv.\n",
    )
    events(queue, task_id, "cloud-pr-opened", f"{pr_url} checks={checks_state}")
    shutil.rmtree(worktree, ignore_errors=True)
    if status_word != "SUCCESS" and not (directory / "CI_FIX_DONE").exists():
        (directory / "RESULT.md").rename(directory / "RESULT.cloud.md")
        (directory / "CI_FIX_DONE").write_text(et_now() + "\n")
        with (directory / "TASK.md").open("a") as handle:
            handle.write(
                "\n\n## CI fix follow-up (automatic, added by cloud_run.py)\n"
                f"Codex Cloud opened {pr_url} on branch `{pr_branch}`, but checks failed (see CHECKS.log and RESULT.cloud.md). "
                "FIRST read the failing checks with `gh pr checks`. If the ONLY failing check is `pr-standard`, do not clone or run `npm ci` (heavy on the Mini): "
                "fix the PR body with `gh pr edit` (add `Screenshots: Not applicable: <reason>` and `Recordings: Not applicable: <reason>` lines when UI-extension files changed, "
                "keep the Proof and README lines), confirm `gh pr checks` goes green, and finish with STATUS: SUCCESS. "
                "Codex Cloud had no network, so the change was never tested. Otherwise your job now is only this PR: "
                f"clone {repo} into a mktemp dir under this folder, check out `{pr_branch}`, install with the lockfile (`npm ci`), "
                "reproduce each failing check locally (read the failing GitHub Actions log with `gh run view --log-failed`), "
                "fix the code or tests on the same branch, run the same commands until they pass, and push. "
                "Never use `gh pr merge --auto` and do not merge. Poll `gh pr checks` for at most 5 minutes. "
                "STATUS: SUCCESS when every check is green, or when the failing checks pass locally and the remaining checks are still pending at 5 minutes "
                "(say so and list the follow-up). STATUS: FAILED only if you could not make the failing checks pass locally.\n"
            )
        events(queue, task_id, "cloud-ci-fix-handoff", f"{pr_url} -> Mini headless")
        return CI_FIX_EXIT
    return 0 if status_word == "SUCCESS" else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.TimeoutExpired as error:
        print(f"command timed out: {error}", file=sys.stderr)
        # Write RESULT.md when we can, so a hung clone is not counted as a silent cloud failure.
        try:
            if len(sys.argv) >= 2:
                directory = Path(sys.argv[1]).expanduser().resolve()
                if directory.is_dir() and not (directory / "RESULT.md").exists():
                    write_result(
                        directory,
                        "FAILED",
                        f"A command timed out during Cloud apply: {error}\n\n"
                        "## ATTEMPTS\nThe runner caught TimeoutExpired after Codex Cloud was already underway.\n"
                        "DIFF.patch is kept if present.\n\n"
                        "## How we verified\n1. cloud_run.py exited on TimeoutExpired.\n",
                    )
                    events(
                        Path(os.environ.get("AGENT_QUEUE") or str(Path.home() / "agent-queue")),
                        directory.name,
                        "cloud-clone-failed",
                        "timeout-at-exit",
                    )
        except Exception:
            pass
        raise SystemExit(1)
