#!/usr/bin/env python3
"""Periodic zero-AI GitHub PR lifecycle sweep for Mac Mini (Rodney t1401u).

Stops PRs from piling up in draft or unmerged states:
1. Excludes reserved SafeDose/held PRs only. Safe, SafeAPI, phantom-audio-lab and rodneyg/Phantom are mergeable when green.
2. Detects intentional hold drafts ([WIP], 0 changed files, explicit hold notes).
3. Skips auto-merge and leaves the PR open with a logged reason when a HOLD file
   exists for that PR, checks are not all green, the diff touches secrets or auth,
   gitleaks finds key-like strings, or the PR changes store submission or signing.
4. Marks finished green conflict-free drafts ready (`gh pr ready`) and squash-merges
   green ready PRs (`gh pr merge --squash`, never `--auto`) sequentially per repo,
   re-checking `gh pr view` after each merge so stale-base conflicts are caught.
5. Stages deduplicated 20-minute headless fix tasks for red or conflicted PRs.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

QUEUE_DEFAULT = Path.home() / "agent-queue"
SWEEP_COOLDOWN_SEC = 240  # Dec 4 20:23 ET: was 900. lookup_cache TTL is 300 s, so a 15 min cooldown always missed the cache and a sweep stayed 53 s cold (max 106 s today). At 4 min the second sweep is a cache hit (~3 s) and a typical dispatcher pass can stay under 60 s.
SWEEP_PARTIAL_COOLDOWN_SEC = 60
SWEEP_BUDGET_SEC = 90
RUN_LIST_LIMIT = 40
MAX_FIX_STAGE_PER_SWEEP = 10

_IGNORED_WORKFLOW_RE = re.compile(r"(?i)(?:changelog|deploy|scheduled)")
_FAILED_CONCLUSIONS = {"FAILURE", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE"}
OWNER = "rodneyg"

# Standing rule (Nov 26 2026, updated Dec 4 2026): no repo is wholesale-excluded
# from green-CI auto-merge. Reserved individual PRs in RESERVED_PRS still stay held.
# Auto-merge also skips (and leaves the PR open) when a HOLD file exists for that PR,
# checks are not green, the diff touches secrets or auth, gitleaks reports a finding,
# or the PR changes store submission or signing/provisioning.
# Spending and other security-setting changes still need Rodney's approval.
EXCLUDED_REPOS = set()

RESERVED_PRS: dict[str, set[int]] = {
    "rodneyg/safedose": {474, 477, 478, 481, 483, 484, 485, 486, 487, 489, 493, 502},
    "rodneyg/offer-pages": {1},
}

_AGENT_DRAFT_BOILERPLATE_RE = re.compile(
    r"(?im)^.*(?:"
    r"draft pr,\s*not to be merged by the agent|"
    r"do not merge:\s*task output for review|"
    r"do not mark (?:a )?pr ready for review"
    r").*$"
)
_HOLD_TITLE_RE = re.compile(r"(?i)(?:\[wip\]|\bwip\s*:|\bdo\s+not\s+merge\b|\bhold\s*:)")
_HOLD_BODY_RE = re.compile(
    r"(?is)(?:"
    r"(?:remains?|stays?|kept)\s+(?:as\s+)?(?:a\s+)?draft|"
    r"intentionally\s+(?:left\s+)?(?:as\s+)?draft|"
    r"marked\s+\[?wip\]?|"
    r"(?:stay|leave)\s+blank|"
    r"held\s+until|wait\s+until|readout\b|"
    r"local\s+(?:production\s+)?build\s+failed|build\s+fails?\s+locally|"
    r"supabase\s+partner\s+application|"
    r"starting\s+to\s+work\s+on\s+it"
    r")"
)


def now_et(now: dt.datetime | None = None) -> dt.datetime:
    return now or dt.datetime.now()


def stamp_et(now: dt.datetime | None = None) -> str:
    return now_et(now).strftime("%Y-%m-%d %H:%M ET")



def _event(kind: str, repo: str, number: int, url: str = "") -> dict:
    url = url or ("https://github.com/%s/pull/%s" % (repo, number) if repo and number else "")
    short = (repo or "").split("/")[-1]
    label = ("%s #%s" % (short, number)).strip()
    return {
        "id": "pr:%s:%s:%s" % (repo, number, kind),
        "kind": "pr",
        "result": kind,
        "repo": repo,
        "number": int(number),
        "url": url,
        "label": label,
    }


def _repo_num_from_pr(repo: str, pr: dict) -> tuple[str, int, str]:
    num = int(pr.get("number") or 0)
    url = pr.get("url") or ("https://github.com/%s/pull/%s" % (repo, num) if num else "")
    return repo, num, url


def is_excluded(repo: str, number: int) -> bool:
    rl = (repo or "").strip().lower()
    if rl in EXCLUDED_REPOS:
        return True
    if int(number or 0) in RESERVED_PRS.get(rl, set()):
        return True
    return False


def is_intentional_hold(pr: dict) -> bool:
    title = (pr.get("title") or "").strip()
    if _HOLD_TITLE_RE.search(title):
        return True
    changed = pr.get("changedFiles")
    if isinstance(changed, int) and changed == 0:
        return True
    body = _AGENT_DRAFT_BOILERPLATE_RE.sub("", pr.get("body") or "")
    if _HOLD_BODY_RE.search(body):
        return True
    return False



# Dec 4 2026: path and diff safeguards for auto-merge. A match skips the merge
# and leaves the PR open. *key* filenames skip secret-like names; keyboard,
# keyframe, keyword and similar false positives are allowed through.
_KEY_FALSE_POSITIVE_RE = re.compile(
    r"(?i)("
    r"keyboard|keyframe|keycode|keyword|keypress|keydown|keyup|keyevent|"
    r"keypath|keyline|hotkey|turkey|hockey|"
    r"primary[_-]?key|foreign[_-]?key|composite[_-]?key|"
    r"dict[_-]?key|map[_-]?key|cache[_-]?key"
    r")"
)
_ENV_NAME_RE = re.compile(r"(?i)^(?:\.env(?:\..+)?|.+\.env|\.envrc)$")
_SECRETISH_NAME_RE = re.compile(r"(?i)(secret|credential|(?<!izer)(?<!ising)(?<!bucket)(?<!count)token)")
_TOKEN_FALSE_RE = re.compile(r"(?i)(tokenizer|tokenising|tokenizing|token[_-]?bucket|token[_-]?count)")
_AUTH_DIR_NAMES = {"auth", "login", "oauth", "oidc"}
_AUTH_NAME_RE = re.compile(
    r"(?i)(^|[-_.])(login|oauth|oidc|keychain)|keychain|"
    r"(^|[-_.])auth(enticat|oriz|0|n_|n-|n\.|session|service|config|provider|token|client)"
)
_SIGNING_NAME_RE = re.compile(
    r"(?i)(\.entitlements$|entitlements|\.mobileprovision$|provisioning|"
    r"exportOptions\.plist$|\.p12$|\.p8$|\.pem$|\.pfx$|\.cer$|"
    r"\.certSigningRequest$|AuthKey_|codesign)"
)
_VERCEL_ENV_NAME_RE = re.compile(r"(?i)(vercel\.env|\.env\.vercel)")
_STORE_PATH_RE = re.compile(
    r"(?i)("
    r"Deliverfile|"
    r"fastlane/.*/metadata|fastlane/metadata|fastlane/screenshots|"
    r"upload_to_app_store|submit_for_review|appstoreconnect|"
    r"app-store-connect|play-?store-?publish|itms|transporter"
    r")"
)
_INFO_PLIST_AUTH_RE = re.compile(
    r"(?i)("
    r"CFBundleURL(Types|Schemes)|GIDClientID|GOOGLE_CLIENT_ID|REVERSED_CLIENT_ID|"
    r"GMSApiKey|API_KEY|NSFaceIDUsageDescription|NSBiometr|"
    r"com\.apple\.developer\.authentication-services|"
    r"keychain-access-groups|OAuth|Auth0|MSALClient|"
    r"ITSAppUsesNonExemptEncryption"
    r")"
)
_SIGNING_DIFF_RE = re.compile(
    r"(?im)^\+.*\b("
    r"CODE_SIGN_IDENTITY|CODE_SIGN_STYLE|CODE_SIGN_ENTITLEMENTS|"
    r"PROVISIONING_PROFILE(_SPECIFIER)?|DEVELOPMENT_TEAM"
    r")\b"
)
_STORE_DIFF_RE = re.compile(
    r"(?i)("
    r"upload_to_app_store|upload_to_play_store|submit_for_review|"
    r"\bdeliver\(|\bpilot\(|\bsupply\(|app_store_connect_api|"
    r"iTMSTransporter|\baltool\b|xcodebuild\s+[^\n]*-exportArchive|"
    r"fastlane\s+deliver|fastlane\s+supply"
    r")"
)
_VERCEL_ENV_DIFF_RE = re.compile(r"(?i)(vercel\s+env\b|VERCEL_ENV_|\.vercel/.env)")
_KEYCHAIN_OAUTH_DIFF_RE = re.compile(
    r"(?i)("
    r"SecItem(Add|CopyMatching|Update|Delete)|kSecClass|Keychain|"
    r"ASWebAuthenticationSession|\bOAuth\b|\bOIDC\b|\bAuth0\b|\bMSAL\b"
    r")"
)
_PR_URL_RE = re.compile(
    r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/(\d+)",
    re.I,
)


def _pr_file_paths(pr: dict) -> list[str] | None:
    """Return changed paths when the PR payload includes a files list."""
    if not isinstance(pr, dict) or "files" not in pr:
        return None
    paths: list[str] = []
    for item in pr.get("files") or []:
        if isinstance(item, str) and item.strip():
            paths.append(item.strip())
        elif isinstance(item, dict):
            path = (item.get("path") or item.get("filename") or "").strip()
            if path:
                paths.append(path)
    return paths



def _norm_path(path: str) -> str:
    """Normalize a repo-relative path. Do not use str.lstrip('./'), which would turn .env into env."""
    norm = (path or "").replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    if norm.startswith("/"):
        norm = norm[1:]
    return norm


def _is_key_filename(path: str) -> bool:
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    if not re.search(r"(?i)key", name):
        return False
    if _KEY_FALSE_POSITIVE_RE.search(name):
        return False
    return True


def _secret_auth_path_reason(path: str) -> str | None:
    norm = _norm_path(path)
    if not norm:
        return None
    name = norm.rsplit("/", 1)[-1]
    parts = [p for p in norm.split("/") if p]
    lower = norm.lower()

    if _ENV_NAME_RE.match(name):
        if "/.vercel/" in f"/{lower}" or lower.startswith(".vercel/") or _VERCEL_ENV_NAME_RE.search(name):
            return f"secrets/auth path: {path} (vercel env)"
        return f"secrets/auth path: {path}"
    if _SECRETISH_NAME_RE.search(name) and not _TOKEN_FALSE_RE.search(name):
        return f"secrets/auth path: {path}"
    for part in parts[:-1]:
        if part.lower() in _AUTH_DIR_NAMES:
            return f"secrets/auth path: {path}"
    if _AUTH_NAME_RE.search(name) or re.fullmatch(r"(?i)auth\.[^./]+", name):
        return f"secrets/auth path: {path}"
    if _SIGNING_NAME_RE.search(name):
        if re.search(r"(?i)(\.entitlements$|entitlements|AuthKey_)", name):
            return f"secrets/auth path: {path}"
        return f"signing/provisioning path: {path}"
    if _is_key_filename(norm):
        return f"secrets/auth path: {path}"
    if "/.vercel/" in f"/{lower}" or lower.endswith("/.vercel"):
        if "env" in name.lower() or name.startswith(".env"):
            return f"secrets/auth path: {path} (vercel env)"
    if _VERCEL_ENV_NAME_RE.search(name):
        return f"secrets/auth path: {path} (vercel env)"
    return None


def _store_signing_path_reason(path: str) -> str | None:
    norm = _norm_path(path)
    if not norm:
        return None
    name = norm.rsplit("/", 1)[-1]
    lower = norm.lower()
    if _STORE_PATH_RE.search(norm) or _STORE_PATH_RE.search(name):
        return f"store submission path: {path}"
    if re.search(r"(?i)(\.mobileprovision$|exportOptions\.plist$|\.p12$|\.cer$|\.certSigningRequest$|codesign)", name):
        return f"signing/provisioning path: {path}"
    if re.search(r"(?i)(^|/)(signing|provisioning)(/|$)", lower):
        return f"signing/provisioning path: {path}"
    return None


def _diff_skip_reason(files: list[str], diff_text: str) -> str | None:
    text = diff_text or ""
    if not text:
        return None
    lowered_files = [f.replace("\\", "/") for f in files or []]
    plist_touch = any(re.search(r"(?i)(^|/)([^/]+-)?Info\.plist$", f) for f in lowered_files)
    if plist_touch and _INFO_PLIST_AUTH_RE.search(text):
        return "Info.plist auth key change"
    signing_files = any(re.search(r"(?i)\.(pbxproj|xcconfig)$", f) for f in lowered_files)
    if (signing_files or not lowered_files) and _SIGNING_DIFF_RE.search(text):
        return "signing setting change in project file"
    if _STORE_DIFF_RE.search(text):
        return "store submission change"
    if any(re.search(r"(?i)(^|/)vercel\.json$", f) for f in lowered_files):
        if re.search(r'(?im)^\+\s*"env"\s*:', text) or _VERCEL_ENV_DIFF_RE.search(text):
            return "vercel env change"
    if _VERCEL_ENV_DIFF_RE.search(text):
        return "vercel env change"
    if _KEYCHAIN_OAUTH_DIFF_RE.search(text):
        return "Keychain or OAuth code change"
    return None


def _coerce_file_paths(files) -> list[str]:
    paths: list[str] = []
    for item in files or []:
        if isinstance(item, str) and item.strip():
            paths.append(item.strip())
        elif isinstance(item, dict):
            path = (item.get("path") or item.get("filename") or "").strip()
            if path:
                paths.append(path)
    return paths


def secret_auth_or_signing_skip_reason(
    files: list | None,
    diff_text: str = "",
    gitleaks_findings: list | None = None,
) -> str | None:
    """Return a short logged reason to skip auto-merge, or None if allowed."""
    paths = _coerce_file_paths(files)
    for path in paths:
        reason = _secret_auth_path_reason(path) or _store_signing_path_reason(path)
        if reason:
            return reason
    reason = _diff_skip_reason(paths, diff_text or "")
    if reason:
        return reason
    findings = gitleaks_findings or []
    if findings:
        labels = []
        for item in findings[:5]:
            if not isinstance(item, dict):
                labels.append("finding")
                continue
            rid = item.get("RuleID") or item.get("Description") or "finding"
            path = item.get("File") or item.get("FilePath") or item.get("Path") or ""
            labels.append(f"{rid}@{path}" if path else str(rid))
        return "gitleaks: " + ", ".join(labels)
    return None


def _ticket_targets_pr(folder: Path, repo: str, number: int) -> bool:
    """True only when this ticket is clearly about this exact PR."""
    repo_l = (repo or "").strip().lower()
    num = int(number or 0)
    if not repo_l or not num:
        return False
    repo_txt = ""
    repo_path = folder / "REPO"
    if repo_path.is_file():
        repo_txt = repo_path.read_text(encoding="utf-8", errors="replace").strip().lower()
    chunks = [folder.name]
    for name in ("TASK.md", "TASK.base.md", "HOLD", "PROVENANCE"):
        path = folder / name
        if path.is_file():
            chunks.append(path.read_text(encoding="utf-8", errors="replace")[:20000])
    text = "\n".join(chunks)
    for match in _PR_URL_RE.finditer(text):
        if match.group(1).lower() == repo_l and int(match.group(2)) == num:
            return True
    slug = repo_l.split("/")[-1]
    name = folder.name.lower()
    if re.search(rf"(?:^|[-_])(?:github-)?pr[-_]{re.escape(slug)}[-_]{num}(?:[-_]|$)", name):
        return True
    if repo_txt == repo_l and re.search(rf"(?:^|[-_])(?:github-)?pr[-_]{num}(?:[-_]|$)", name):
        return True
    if repo_txt == repo_l and re.search(rf"(?i)(?:\bPR\s*#|\bpull request\s*#|/pull/){num}\b", text):
        return True
    return False


def pr_hold_skip_reason(queue: Path | None, repo: str, number: int) -> str | None:
    """Skip auto-merge when a HOLD file exists for this exact PR."""
    if queue is None or not int(number or 0):
        return None
    queue = Path(queue)
    repo_name = (repo or "").strip()
    repo_flat = repo_name.replace("/", "-")
    dedicated = [
        queue / "pr-holds" / repo_name / str(int(number)),
        queue / "pr-holds" / repo_flat / str(int(number)),
        queue / "state" / "pr-holds" / repo_name / str(int(number)),
    ]
    for cand in dedicated:
        if cand.is_file():
            return f"HOLD file exists: {cand}"
        hold = cand / "HOLD"
        if cand.is_dir() and hold.is_file():
            return f"HOLD file exists: {hold}"
    for rel in ("ready", "next-queue", "held", "parked", "running"):
        base = queue / rel
        if not base.is_dir():
            continue
        try:
            entries = list(base.iterdir())
        except OSError:
            continue
        for folder in entries:
            if not folder.is_dir():
                continue
            hold = folder / "HOLD"
            if not hold.is_file():
                continue
            if _ticket_targets_pr(folder, repo_name, int(number)):
                return f"HOLD file exists: {hold}"
    return None


def _pr_diff_text(runner, repo: str, number: int) -> str:
    if not runner or not number:
        return ""
    try:
        rc, out, _err = runner(["pr", "diff", str(number), "-R", repo])
    except Exception:
        return ""
    if rc != 0:
        return ""
    return out or ""


def _materialize_diff_added(diff_text: str, dest: Path) -> int:
    """Write added lines from a unified diff into dest. Returns file count."""
    current = None
    count = 0
    buf: list[str] = []

    def flush() -> None:
        nonlocal count, buf
        if current and buf:
            path = dest / current
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("".join(buf), encoding="utf-8", errors="replace")
            count += 1
        buf = []

    for line in (diff_text or "").splitlines(keepends=True):
        if line.startswith("+++ "):
            flush()
            raw = line[4:].strip()
            if raw == "/dev/null":
                current = None
                continue
            if raw.startswith("b/"):
                raw = raw[2:]
            raw = raw.lstrip("/").replace("\\", "/")
            if not raw or ".." in Path(raw).parts:
                current = None
                continue
            current = raw
            continue
        if current is not None and line.startswith("+") and not line.startswith("+++"):
            buf.append(line[1:] if len(line) > 1 else "")
    flush()
    return count


def run_gitleaks_on_diff(diff_text: str, exe: str | None = None) -> list:
    """Scan added diff lines with gitleaks when the binary is installed."""
    if not (diff_text or "").strip():
        return []
    exe = exe or shutil.which("gitleaks")
    if not exe:
        return []
    try:
        with tempfile.TemporaryDirectory(prefix="pr-sweep-gitleaks-") as td:
            root = Path(td)
            added = root / "added"
            added.mkdir()
            if _materialize_diff_added(diff_text, added) == 0:
                # Fall back to scanning the raw diff text.
                raw = added / "diff.patch"
                raw.write_text(diff_text, encoding="utf-8", errors="replace")
            report = root / "report.json"
            proc = subprocess.run(
                [
                    exe, "detect", "--no-git", "--no-banner", "--redact",
                    "--source", str(added),
                    "--report-format", "json",
                    "--report-path", str(report),
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )
            if report.is_file() and report.stat().st_size:
                try:
                    data = json.loads(report.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    return []
                if isinstance(data, list):
                    return data
                if isinstance(data, dict):
                    findings = data.get("findings") or data.get("leaks") or []
                    return findings if isinstance(findings, list) else []
            # Exit 1 means findings; if the report was empty, do not invent any.
            _ = proc.returncode
            return []
    except (OSError, subprocess.TimeoutExpired):
        return []


def auto_merge_skip_reason(
    repo: str,
    pr: dict,
    queue: Path | None = None,
    runner=None,
    gitleaks_fn=None,
) -> str | None:
    """Return a skip reason for a merge candidate, or None to allow the merge."""
    number = int((pr or {}).get("number") or 0)
    hold = pr_hold_skip_reason(queue, repo, number)
    if hold:
        return hold
    files = _pr_file_paths(pr or {})
    diff_text = ""
    # Only fetch a diff when we have a file list (live gh view) or an explicit
    # diff already on the PR. Missing files keeps unit-test fixtures mergeable.
    if files is not None:
        diff_text = (pr or {}).get("_diff") or _pr_diff_text(runner, repo, number)
    elif (pr or {}).get("_diff"):
        diff_text = pr.get("_diff") or ""
        files = files or []
    findings = None
    if diff_text:
        scanner = gitleaks_fn if gitleaks_fn is not None else run_gitleaks_on_diff
        try:
            findings = scanner(diff_text)
        except Exception:
            findings = None
    return secret_auth_or_signing_skip_reason(files, diff_text, findings)


def _record_skip(summary: dict, repo: str, pr: dict, reason: str, log=None) -> None:
    _repo, _num, _url = _repo_num_from_pr(repo, pr)
    ref = f"{_repo}#{_num}"
    item = f"{ref}:{reason}"
    summary["held"].append(item)
    summary.setdefault("skipped", []).append(item)
    ev = _event("skipped", _repo, _num, _url)
    ev["reason"] = reason
    summary["events"].append(ev)
    if log:
        log("watchdog", "pr-sweep-skip", f"{ref} left open: {reason}")


def summarize_checks(rollup) -> tuple[int, int, int]:
    """Return (passed, failed, pending) counts from statusCheckRollup."""
    passed = failed = pending = 0
    for chk in rollup or []:
        if not isinstance(chk, dict):
            continue
        conclusion = (chk.get("conclusion") or "").upper()
        status = (chk.get("status") or "").upper()
        state = (chk.get("state") or "").upper()
        if conclusion in {
            "FAILURE", "FAILED", "ERROR", "TIMED_OUT",
            "ACTION_REQUIRED", "CANCELLED", "STARTUP_FAILURE",
        } or state in {"FAILURE", "ERROR"}:
            failed += 1
        elif (
            status in {"QUEUED", "IN_PROGRESS", "PENDING", "WAITING", "REQUESTED"}
            or state == "PENDING"
            or (status == "COMPLETED" and not conclusion and not state)
            or (not conclusion and not state and status)
        ):
            pending += 1
        elif conclusion in {"SUCCESS", "NEUTRAL", "SKIPPED"} or state == "SUCCESS":
            passed += 1
    return passed, failed, pending


def classify_lifecycle(pr: dict, repo: str = "") -> str:
    number = int(pr.get("number") or 0)
    if not number:
        return "skip-excluded"
    if is_excluded(repo, number):
        return "skip-excluded"
    is_draft = bool(pr.get("isDraft") or pr.get("is_draft") or pr.get("draft"))
    mergeable = (pr.get("mergeable") or "").upper()
    merge_state = (pr.get("mergeStateStatus") or "").upper()
    passed, failed, pending = summarize_checks(pr.get("statusCheckRollup"))

    if failed > 0 or mergeable == "CONFLICTING" or merge_state == "DIRTY":
        return "queue-fix"
    if is_draft and is_intentional_hold(pr):
        return "hold-draft"
    if pending > 0 or mergeable in {"", "UNKNOWN"}:
        return "wait-checks"
    if merge_state == "BLOCKED":
        return "blocked-protection"

    clean_states = {"CLEAN", "HAS_HOOKS", "BEHIND", ""}
    if is_draft:
        if passed > 0 and mergeable == "MERGEABLE" and merge_state in clean_states:
            return "ready-and-merge"
        return "wait-checks"
    if mergeable == "MERGEABLE" and merge_state in clean_states:
        return "merge"
    return "wait-checks"


GATE_REL = "config/pr_sweep_gate.json"
MERGE_LOG_REL = "state/pr_sweep_merge_log.tsv"


def _gate_cfg(queue: Path) -> dict:
    cfg = {"fix_staging_enabled": False, "merge_gate_enabled": True,
           "store_repos": ["rodneyg/safe", "rodneyg/safedose", "rodneyg/vouch", "rodneyg/screenhawk", "rodneyg/safeapi"],
           "store_repo_daily_merge_cap": 3}
    try:
        cfg.update(json.loads((Path(queue) / GATE_REL).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return cfg


def _auto_deploy_repos(queue: Path) -> set[str]:
    """Repos in products.tsv with a Vercel project: a merge to main ships them."""
    out: set[str] = set()
    try:
        import csv
        with open(Path(queue) / "products.tsv", newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                if (r.get("vercel") or "").strip() and (r.get("repo") or "").strip():
                    out.add(r["repo"].strip().lower())
    except OSError:
        pass
    return out


def _merges_last_24h(queue: Path, repo: str, now: dt.datetime | None = None) -> int:
    cutoff = now_et(now).timestamp() - 86400
    n = 0
    try:
        for line in (Path(queue) / MERGE_LOG_REL).read_text(encoding="utf-8", errors="replace").splitlines():
            p = line.split("\t")
            if len(p) >= 2 and p[1].lower() == repo.lower() and float(p[0]) >= cutoff:
                n += 1
    except (OSError, ValueError):
        pass
    return n


def _log_merge(queue: Path, repo: str, num: int, now: dt.datetime | None = None) -> None:
    try:
        with (Path(queue) / MERGE_LOG_REL).open("a", encoding="utf-8") as fh:
            fh.write(f"{now_et(now).timestamp():.0f}\t{repo.lower()}\t{num}\n")
    except OSError:
        pass


_RELEASE_PR_RE = re.compile(r"(?i)\b(release|releasing|hotfix|crash|testflight|app store|web store|cws|version bump|bump version|build\s*\d{2,4}|v?\d+\.\d+\.\d+|submit(?:ted)? for review)\b")


def ship_gate_reason(queue: Path, repo: str, now: dt.datetime | None = None, pr: dict | None = None) -> str | None:
    """Rodney Dec 5 2026: stop piling up merged PRs that never release. Returns a hold reason or None."""
    cfg = _gate_cfg(queue)
    if not cfg.get("merge_gate_enabled"):
        return None
    rl = (repo or "").lower()
    store = {r.lower() for r in cfg.get("store_repos") or []}
    if rl in store:
        if pr and _RELEASE_PR_RE.search(str(pr.get("title") or "")):
            return None  # release, hotfix and crash-fix PRs are the shipping path; never gate them
        cap = int(cfg.get("store_repo_daily_merge_cap") or 0)
        used = _merges_last_24h(queue, rl, now)
        if used >= cap:
            return f"ship-gate: {used} merges in 24h on store repo {repo} (cap {cap}); merge on release or raise cap in {GATE_REL}"
        return None
    if rl in _auto_deploy_repos(queue):
        return None
    return f"ship-gate: {repo} has no release path (no store release, no auto-deploy); PR left open ({GATE_REL})"



def _default_gh(args: list[str]) -> tuple[int, str, str]:
    """PR #110 lookup_cache shim: cache gh reads (5 min TTL) so a full sweep is not 40-106 s of repeat list/view calls."""
    try:
        tools = Path(__file__).resolve().parent
        if str(tools) not in sys.path:
            sys.path.insert(0, str(tools))
        import lookup_cache
        rc, out, err, _hit = lookup_cache.gh(args, timeout=60)
        def _s(blob):
            if isinstance(blob, str) or blob is None:
                return blob or ""
            return blob.decode("utf-8", "replace")
        return int(rc), _s(out), _s(err)
    except Exception:
        proc = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=60)
        return proc.returncode, proc.stdout, proc.stderr


def _gh_json(runner, args: list[str]):
    rc, out, _err = runner(args)
    if rc != 0 or not (out or "").strip():
        return None
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return None


def _existing_fix_keys(queue: Path) -> set[tuple[str, int]]:
    keys: set[tuple[str, int]] = set()
    for rel in ("ready", "next-queue", "held", "parked"):
        base = queue / rel
        if not base.is_dir():
            continue
        for d in base.iterdir():
            if not d.is_dir():
                continue
            task_path = d / "TASK.md"
            repo_path = d / "REPO"
            if not task_path.is_file():
                continue
            repo = ""
            if repo_path.is_file():
                repo = repo_path.read_text(encoding="utf-8", errors="replace").strip().lower()
            text = task_path.read_text(encoding="utf-8", errors="replace")[:4000]
            for m in re.finditer(r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/(\d+)", text):
                keys.add((m.group(1).lower(), int(m.group(2))))
            if repo:
                for m in re.finditer(r"(?:PR\s*#|#)(\d+)\b", text):
                    keys.add((repo, int(m.group(1))))
    return keys


def _stage_fix_ticket(queue: Path, repo: str, pr: dict, now: dt.datetime | None = None) -> str | None:
    tools_dir = queue / "tools"
    if str(tools_dir) not in sys.path:
        sys.path.insert(0, str(tools_dir))
    from task_ids import allocate_task_ids  # noqa: WPS433
    import stage_lint  # noqa: WPS433

    num = int(pr["number"])
    short_repo = repo.split("/")[-1].lower()
    slug = re.sub(r"[^a-z0-9]+", "-", f"fix-pr-{short_repo}-{num}").strip("-")[:48]
    tid_num = allocate_task_ids(1, queue=queue, home=queue.parent)[0]
    tid = f"T-{tid_num}"
    folder = queue / "ready" / f"{tid}-{slug}"
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "evidence").mkdir(exist_ok=True)
    title = (pr.get("title") or f"PR #{num}").strip()
    mergeable = pr.get("mergeable") or "UNKNOWN"
    merge_state = pr.get("mergeStateStatus") or "UNKNOWN"
    pr_url = pr.get("url") or f"https://github.com/{repo}/pull/{num}"
    approved_at = now_et(now).strftime("%Y-%m-%d %H:%M")

    task_md = (
        f"# {tid} Fix failing or conflicted {repo} PR #{num}\n\n"
        f"Board row: {tid}\n\n"
        f"Target: {pr_url}\n"
        f"Title: {title}\n"
        f"State at sweep: mergeable={mergeable}, mergeStateStatus={merge_state}\n\n"
        "Steps:\n"
        f"1. Clone {repo} and check out PR #{num} (`gh pr checkout {num}`).\n"
        "2. Rebase onto `origin/main` and resolve any merge conflicts cleanly.\n"
        "3. Run the repo linter, typecheck, tests, and build; fix any failing checks.\n"
        "4. If updating the PR body, validate it with `python3 ~/agent-queue/tools/pr_body_check.py`.\n"
        "5. Push fixes (`git push --force-with-lease`), wait for CI green, mark ready if draft (`gh pr ready`),\n"
        "   and squash-merge (`gh pr merge --squash`, never `--auto`).\n\n"
        "Rules:\n"
        "- No em dashes or en dashes in RESULT.md or PR text.\n"
        "- Squash-merge green-CI PRs (`gh pr merge --squash`, never `--auto`). Spending and security changes still need Rodney's approval.\n"
        "- Finish with `RESULT.md` starting with `STATUS: SUCCESS` and a `## How we verified` section.\n"
    )
    verify_sh = (
        "#!/bin/bash\nset -euo pipefail\ncd \"$(dirname \"$0\")\"\n"
        "test -f RESULT.md\n"
        "head -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$'\n"
        "grep -Fxq '## How we verified' RESULT.md\n"
        "head -1 RESULT.md | grep -q '^STATUS: SUCCESS$'\n"
        "echo PASS\n"
    )
    (folder / "TASK.md").write_text(task_md, encoding="utf-8")
    (folder / "APPROVED").write_text(
        f"Approved by: pr_sweep (t1401u)\nApproved at: {approved_at}\nBoard row: {tid}\n",
        encoding="utf-8",
    )
    (folder / "LANE").write_text("headless\n", encoding="utf-8")
    (folder / "VALUE").write_text("B\n", encoding="utf-8")  # stage_lint requires VALUE A to D (t1653u)
    (folder / "MODEL").write_text("gpt-6.2-sol\n", encoding="utf-8")
    (folder / "EFFORT").write_text("medium\n", encoding="utf-8")
    (folder / "ESTIMATE_MIN").write_text("20\n", encoding="utf-8")
    (folder / "REPO").write_text(f"{repo}\n", encoding="utf-8")
    (folder / ".metadata_never_index").write_text("", encoding="utf-8")
    v = folder / "VERIFY.sh"
    v.write_text(verify_sh, encoding="utf-8")
    v.chmod(0o755)
    (folder / "VERIFY.sh.sealed").write_text(verify_sh, encoding="utf-8")
    try:
        import grok_budget
        grok_budget.stamp_provenance(folder, "pr_sweep.py")
    except Exception:
        pass
    issues = stage_lint.lint(folder, queue)
    if issues:
        raise RuntimeError(f"stage_lint failed for {folder.name}: {issues}")
    return folder.name


def _default_branch_runs(runner, repo: str) -> tuple[str | None, list[dict], str | None]:
    """Return (branch, failing latest push runs, read error). None means unreadable."""
    rc, out, err = runner(["repo", "view", repo, "--json", "defaultBranchRef"])
    if rc != 0:
        return None, [], f"default-branch-read-failed:{repo}:{(err or out or '')[:120]}"
    try:
        branch = (json.loads(out).get("defaultBranchRef") or {}).get("name")
    except (json.JSONDecodeError, AttributeError):
        branch = None
    if not branch:
        return None, [], f"default-branch-read-failed:{repo}:missing-defaultBranchRef"

    fields = "databaseId,workflowName,event,status,conclusion,headSha,headBranch,createdAt,url"
    rc, out, err = runner(["run", "list", "-R", repo, "--branch", branch, "--limit", str(RUN_LIST_LIMIT), "--json", fields])
    if rc != 0:
        return branch, [], f"default-branch-runs-read-failed:{repo}:{(err or out or '')[:120]}"
    try:
        runs = json.loads(out)
        if not isinstance(runs, list):
            raise ValueError("run list is not an array")
    except (json.JSONDecodeError, ValueError):
        return branch, [], f"default-branch-runs-read-failed:{repo}:invalid-json"

    latest: dict[str, dict] = {}
    for run in runs:
        if not isinstance(run, dict):
            continue
        name = str(run.get("workflowName") or "").strip()
        if not name or _IGNORED_WORKFLOW_RE.search(name):
            continue
        if str(run.get("event") or "").lower() != "push" or str(run.get("status") or "").lower() != "completed":
            continue
        head_branch = run.get("headBranch")
        if head_branch and head_branch != branch:
            continue
        prev = latest.get(name)
        if prev is None or str(run.get("createdAt") or "") > str(prev.get("createdAt") or ""):
            latest[name] = run
    failing = [run for run in latest.values() if str(run.get("conclusion") or "").upper() in _FAILED_CONCLUSIONS]
    return branch, failing, None


def _open_task_folders(queue: Path) -> list[Path]:
    """Find active ticket folders without reading completed task archives."""
    root = Path(queue)
    if not root.is_dir():
        return []
    terminal = {"completed", "failed", "cancelled", "canceled", "archive", "backups", "backups-1123-r", "backups-1124-holiday"}
    buckets = {"ready", "next-queue", "held", "parked", "headless", "cloud", "claude", "gemini", "browser-parallel", "screen", "candidate", "doing", "work"}
    folders: set[Path] = set()
    for item in root.iterdir():
        if not item.is_dir() or item.name.lower() in terminal:
            continue
        if (item / "TASK.md").is_file():
            folders.add(item)
        elif item.name.lower() in buckets:
            folders.update(child for child in item.iterdir() if child.is_dir() and (child / "TASK.md").is_file())
    return sorted(folders)


def _existing_main_fix_keys(queue: Path) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    for folder in _open_task_folders(queue):
        task = folder / "TASK.md"
        repo_file = folder / "REPO"
        if not repo_file.is_file():
            continue
        text = task.read_text(encoding="utf-8", errors="replace")
        match = re.search(r"(?im)^Default branch head:\s*([0-9a-f]{7,64})\s*$", text)
        if match:
            keys.add((repo_file.read_text(encoding="utf-8", errors="replace").strip().lower(), match.group(1).lower()))
    return keys


def _matching_fix_branches(queue: Path, repo: str, sha: str) -> set[str]:
    branches: set[str] = set()
    for folder in _open_task_folders(queue):
        task = folder / "TASK.md"
        repo_file = folder / "REPO"
        if not repo_file.is_file():
            continue
        if repo_file.read_text(encoding="utf-8", errors="replace").strip().lower() != repo.lower():
            continue
        text = task.read_text(encoding="utf-8", errors="replace")
        match = re.search(r"(?im)^Default branch head:\s*([0-9a-f]{7,64})\s*$", text)
        if not match or match.group(1).lower() != sha.lower():
            continue
        branch_file = folder / "BRANCH"
        if branch_file.is_file():
            branch = branch_file.read_text(encoding="utf-8", errors="replace").strip()
            if branch:
                branches.add(branch)
        for m in re.finditer(r"(?im)^Fix branch:\s*([A-Za-z0-9._/-]+)\s*$", text):
            branches.add(m.group(1))
    return branches


def _pr_repairs_main(pr: dict, failed_main_runs: list[dict]) -> bool:
    """t1553u: a PR whose own checks for every failing default-branch workflow passed after that failure.

    pull_request CI tests the PR merged onto the default branch, so a green run of the same workflow that is
    red on main means this PR repairs main. Without this, a red main blocked the very PRs that fix it
    (vouch #200/#201, Nov 26 2026) while fix-red-main tickets kept opening duplicates.
    """
    if not failed_main_runs:
        return False
    rollup = pr.get("statusCheckRollup") or []
    for run in failed_main_runs:
        name = str(run.get("workflowName") or "").strip()
        created = str(run.get("createdAt") or "")
        mine = [c for c in rollup if isinstance(c, dict) and str(c.get("workflowName") or "").strip() == name]
        if not name or not mine:
            return False
        if any(str(c.get("conclusion") or "").upper() != "SUCCESS" for c in mine):
            return False
        if not any(str(c.get("completedAt") or "") > created for c in mine):
            return False
    return True


def _stage_main_fix_ticket(queue: Path, repo: str, branch: str, run: dict, now: dt.datetime | None = None) -> str:
    tools_dir = Path(queue) / "tools"
    if str(tools_dir) not in sys.path:
        sys.path.insert(0, str(tools_dir))
    from task_ids import allocate_task_ids  # noqa: WPS433
    import stage_lint  # noqa: WPS433

    sha = str(run.get("headSha") or "").lower()
    if not sha:
        raise RuntimeError("failing default-branch run had no headSha")
    tid_num = allocate_task_ids(1, queue=Path(queue), home=Path(queue).parent)[0]
    tid = f"T-{tid_num}"
    short_repo = repo.split("/")[-1].lower()
    slug = re.sub(r"[^a-z0-9]+", "-", f"fix-red-main-{short_repo}-{sha[:10]}").strip("-")[:48]
    folder = Path(queue) / "ready" / f"{tid}-{slug}"
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "evidence").mkdir(exist_ok=True)
    run_url = str(run.get("url") or "")
    workflow = str(run.get("workflowName") or "CI")
    approved_at = now_et(now).strftime("%Y-%m-%d %H:%M")
    task_md = (
        f"# {tid} Restore green default branch checks in {repo}\n\n"
        f"Board row: {tid}\n\nRepo: {repo}\nDefault branch: {branch}\n"
        f"Default branch head: {sha}\nFailing workflow: {workflow}\nRun: {run_url}\n"
        f"Fix branch: {tid}-{slug}\n\n"
        "Steps:\n1. Inspect the failed default-branch workflow and identify the smallest safe fix.\n"
        f"2. Use branch `{tid}-{slug}`, fix the failure, and add or update a regression test.\n"
        "3. Run the relevant checks, push the branch, and verify the default branch checks recover.\n"
        "4. Keep any pull request in draft until all required checks pass.\n\n"
        "Rules:\n- No em dashes or en dashes in RESULT.md or PR text.\n"
        "- Squash-merge green-CI PRs (`gh pr merge --squash`, never `--auto`). Spending and security changes still need Rodney's approval.\n"
    )
    verify_sh = (
        '#!/bin/bash\nset -euo pipefail\ncd "$(dirname "$0")"\n'
        "test -s RESULT.md\nhead -1 RESULT.md | grep -q '^STATUS: SUCCESS$'\n"
        "grep -Fxq '## How we verified' RESULT.md\necho PASS\n"
    )
    (folder / "TASK.md").write_text(task_md, encoding="utf-8")
    (folder / "APPROVED").write_text(f"Approved by: pr_sweep default-branch guard\nApproved at: {approved_at}\nBoard row: {tid}\n", encoding="utf-8")
    (folder / "LANE").write_text("headless\n", encoding="utf-8")
    (folder / "VALUE").write_text("B\n", encoding="utf-8")  # stage_lint requires VALUE A to D (t1653u)
    (folder / "MODEL").write_text("gpt-6-luna\n", encoding="utf-8")
    (folder / "EFFORT").write_text("low\n", encoding="utf-8")
    (folder / "ESTIMATE_MIN").write_text("20\n", encoding="utf-8")
    (folder / "REPO").write_text(f"{repo}\n", encoding="utf-8")
    (folder / ".metadata_never_index").write_text("", encoding="utf-8")
    verify = folder / "VERIFY.sh"
    verify.write_text(verify_sh, encoding="utf-8")
    verify.chmod(0o755)
    (folder / "VERIFY.sh.sealed").write_text(verify_sh, encoding="utf-8")
    issues = stage_lint.lint(folder, Path(queue))
    if issues:
        raise RuntimeError(f"stage_lint failed for {folder.name}: {issues}")
    return folder.name


def sweep(
    queue: Path,
    log=None,
    dry_run: bool = False,
    now: dt.datetime | None = None,
    runner=None,
    owner: str = OWNER,
    budget_sec: float | None = None,
    only_repos: list[str] | None = None,
) -> dict:
    """Inspect all open PRs for `owner`, merge green/ready ones, and queue fixes.

    A full `gh run list --limit 1000` per repo plus `gh pr view` per open PR
    routinely blew past the guardian's 600s hung-kill (Nov 27 2026). This sweep
    caps GitHub run history at RUN_LIST_LIMIT and stops at budget_sec, leaving
    remaining repos in summary['remaining_repos'] for the next pass.
    """
    queue = Path(queue)
    runner = runner or _default_gh
    deadline = None if budget_sec is None else (time.monotonic() + float(budget_sec))
    summary = {
        "action": "ok",
        "merged": [],
        "readied": [],
        "queued_fixes": [],
        "held": [],
        "skipped": [],
        "excluded": [],
        "waiting": [],
        "errors": [],
        "events": [],
        "remaining_repos": [],
        "processed_repos": [],
    }
    raw_list = _gh_json(
        runner,
        [
            "search", "prs", "--owner", owner, "--state", "open",
            "--limit", "100", "--json", "repository,number,title,isDraft,url",
        ],
    )
    if raw_list is None:
        summary["action"] = "gh-search-failed"
        return summary

    by_repo: dict[str, list[int]] = {}
    for item in raw_list:
        repo_obj = item.get("repository") or {}
        repo = repo_obj.get("nameWithOwner") or item.get("repo") or ""
        num = int(item.get("number") or 0)
        if not repo or not num:
            continue
        if is_excluded(repo, num):
            summary["excluded"].append(f"{repo}#{num}")
            continue
        by_repo.setdefault(repo, []).append(num)

    existing_fixes = _existing_fix_keys(queue)
    existing_main_fixes = _existing_main_fix_keys(queue)
    view_fields = "number,title,body,isDraft,mergeable,mergeStateStatus,statusCheckRollup,changedFiles,files,url,headRefName,headRefOid"

    if only_repos:
        want = {r.lower() for r in only_repos}
        by_repo = {repo: nums for repo, nums in by_repo.items() if repo.lower() in want}

    for repo, nums in sorted(by_repo.items()):
        if deadline is not None and time.monotonic() >= deadline:
            leftover = [r for r, _ in sorted(by_repo.items()) if r not in summary["processed_repos"] and r != repo]
            leftover.insert(0, repo)
            summary["remaining_repos"] = leftover
            summary["action"] = "partial"
            if log:
                log("watchdog", "pr-sweep-partial", f"budget hit after {len(summary['processed_repos'])} repos; {len(leftover)} left")
            break
        default_branch, failed_main_runs, read_error = _default_branch_runs(runner, repo)
        if read_error:
            summary["errors"].append(read_error)
        main_blocked = bool(failed_main_runs)
        if main_blocked:
            for run in failed_main_runs:
                sha = str(run.get("headSha") or "").lower()
                if not sha:
                    summary["errors"].append(f"default-branch-run-missing-head:{repo}:{run.get('workflowName', '')}")
                    continue
                key = (repo.lower(), sha)
                if key in existing_main_fixes:
                    continue
                if dry_run:
                    summary["queued_fixes"].append(f"{repo}@{sha[:10]}")
                    existing_main_fixes.add(key)
                    continue
                try:
                    folder_name = _stage_main_fix_ticket(queue, repo, default_branch or "", run, now=now)
                    summary["queued_fixes"].append(f"{repo}@{sha[:10]}->{folder_name}")
                    existing_main_fixes.add(key)
                except Exception as exc:  # noqa: BLE001
                    summary["errors"].append(f"stage-main-failed:{repo}@{sha[:10]}:{exc}")
        for num in sorted(nums, reverse=True):
            ref = f"{repo}#{num}"
            pr = _gh_json(runner, ["pr", "view", str(num), "-R", repo, "--json", view_fields])
            if not isinstance(pr, dict):
                summary["errors"].append(f"view-failed:{ref}")
                continue
            action = classify_lifecycle(pr, repo)
            if action in {"merge", "ready-and-merge"}:
                gate_why = ship_gate_reason(queue, repo, now, pr)
                if gate_why:
                    _record_skip(summary, repo, pr, gate_why, log=log)
                    continue
                skip = auto_merge_skip_reason(repo, pr, queue, runner=runner)
                if skip:
                    _record_skip(summary, repo, pr, skip, log=log)
                    continue
            if read_error and action in {"merge", "ready-and-merge"}:
                summary["waiting"].append(f"{ref}:default-branch-unreadable")
                continue
            if main_blocked and action in {"merge", "ready-and-merge"}:
                # Exception rule: merge only when the PR branch is explicitly recorded
                # by an active fix ticket for this repository and failing main head SHA.
                head_branch = str(pr.get("headRefName") or "")
                allowed = any(
                    head_branch in _matching_fix_branches(queue, repo, str(run.get("headSha") or ""))
                    for run in failed_main_runs
                ) or _pr_repairs_main(pr, failed_main_runs)
                if not allowed:
                    summary["waiting"].append(f"{ref}:default-branch-red")
                    continue
            if action == "skip-excluded":
                summary["excluded"].append(ref)
            elif action == "hold-draft":
                summary["held"].append(ref)
                _repo, _num, _url = _repo_num_from_pr(repo, pr)
                summary["events"].append(_event("held", _repo, _num, _url))
            elif action in {"wait-checks", "blocked-protection"}:
                summary["waiting"].append(f"{ref}:{action}")
            elif action == "ready-and-merge":
                if dry_run:
                    summary["readied"].append(ref)
                    summary["merged"].append(ref)
                    _repo, _num, _url = _repo_num_from_pr(repo, pr)
                    summary["events"].append(_event("merged", _repo, _num, _url))
                    continue
                rc, _out, err = runner(["pr", "ready", str(num), "-R", repo])
                if rc != 0:
                    summary["errors"].append(f"ready-failed:{ref}:{(err or '')[:80]}")
                    continue
                summary["readied"].append(ref)
                pr2 = _gh_json(runner, ["pr", "view", str(num), "-R", repo, "--json", view_fields])
                if not isinstance(pr2, dict) or classify_lifecycle(pr2, repo) != "merge":
                    summary["errors"].append(f"post-ready-not-mergeable:{ref}")
                    continue
                skip2 = auto_merge_skip_reason(repo, pr2, queue, runner=runner)
                if skip2:
                    _record_skip(summary, repo, pr2, skip2, log=log)
                    continue
                rc2, _out2, err2 = runner(["pr", "merge", str(num), "-R", repo, "--squash"])
                if rc2 != 0:
                    summary["errors"].append(f"merge-failed:{ref}:{(err2 or '')[:80]}")
                else:
                    summary["merged"].append(ref)
                    _log_merge(queue, repo, num, now)
                    _repo, _num, _url = _repo_num_from_pr(repo, pr)
                    summary["events"].append(_event("merged", _repo, _num, _url))
            elif action == "merge":
                if dry_run:
                    summary["merged"].append(ref)
                    _repo, _num, _url = _repo_num_from_pr(repo, pr)
                    summary["events"].append(_event("merged", _repo, _num, _url))
                    continue
                rc, _out, err = runner(["pr", "merge", str(num), "-R", repo, "--squash"])
                if rc != 0:
                    summary["errors"].append(f"merge-failed:{ref}:{(err or '')[:80]}")
                else:
                    summary["merged"].append(ref)
                    _log_merge(queue, repo, num, now)
                    _repo, _num, _url = _repo_num_from_pr(repo, pr)
                    summary["events"].append(_event("merged", _repo, _num, _url))
            elif action == "queue-fix":
                if not _gate_cfg(queue).get("fix_staging_enabled"):
                    summary.setdefault("fix_paused", []).append(ref)
                    continue
                key = (repo.lower(), num)
                if key in existing_fixes or len(summary["queued_fixes"]) >= MAX_FIX_STAGE_PER_SWEEP:
                    continue
                if dry_run:
                    summary["queued_fixes"].append(ref)
                    existing_fixes.add(key)
                    _repo, _num, _url = _repo_num_from_pr(repo, pr)
                    summary["events"].append(_event("fix_queued", _repo, _num, _url))
                    continue
                try:
                    folder_name = _stage_fix_ticket(queue, repo, pr, now=now)
                    if folder_name:
                        summary["queued_fixes"].append(f"{ref}->{folder_name}")
                        existing_fixes.add(key)
                        _repo, _num, _url = _repo_num_from_pr(repo, pr)
                        summary["events"].append(_event("fix_queued", _repo, _num, _url))
                except Exception as exc:  # noqa: BLE001
                    summary["errors"].append(f"stage-failed:{ref}:{exc}")

        summary["processed_repos"].append(repo)

    if log:
        log(
            "watchdog",
            "pr-sweep",
            f"action={summary['action']} merged={len(summary['merged'])} readied={len(summary['readied'])} "
            f"fixes={len(summary['queued_fixes'])} held={len(summary['held'])} "
            f"skipped={len(summary.get('skipped') or [])} "
            f"excluded={len(summary['excluded'])} errors={len(summary['errors'])} "
            f"processed={len(summary['processed_repos'])} remaining={len(summary.get('remaining_repos') or [])}",
        )
    return summary


def maybe_sweep(
    queue: Path,
    log=None,
    dry_run: bool = False,
    now: dt.datetime | None = None,
    runner=None,
    cooldown_sec: int = SWEEP_COOLDOWN_SEC,
) -> dict:
    queue = Path(queue)
    state_dir = queue / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / "pr-sweep.lock"
    state_path = state_dir / "pr-sweep.state.json"
    ts_epoch = now_et(now).timestamp()

    lock_fh = lock_path.open("a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return {"action": "locked"}
        st = {}
        if state_path.is_file():
            try:
                st = json.loads(state_path.read_text(encoding="utf-8"))
            except Exception:
                st = {}
        last = float(st.get("last_epoch") or 0)
        started = float(st.get("started_epoch") or 0)
        remaining = list(st.get("remaining_repos") or [])
        if last and ts_epoch - last < cooldown_sec:
            return {"action": "cooldown", "age_sec": int(ts_epoch - last)}
        # A sweep that started but never wrote last_epoch was hung-killed.
        # Do not immediately retry the full GitHub walk.
        if started and not remaining and ts_epoch - started < cooldown_sec and (not last or started > last):
            return {"action": "cooldown", "age_sec": int(ts_epoch - started), "reason": "in-progress-or-killed"}
        if remaining and started and ts_epoch - started < SWEEP_PARTIAL_COOLDOWN_SEC:
            return {"action": "cooldown", "age_sec": int(ts_epoch - started), "reason": "partial-resume"}
        if not dry_run:
            st["started_epoch"] = ts_epoch
            st["checked_at"] = stamp_et(now)
            try:
                state_path.write_text(json.dumps(st, indent=2) + "\n", encoding="utf-8")
            except OSError:
                pass
        res = sweep(
            queue,
            log=log,
            dry_run=dry_run,
            now=now,
            runner=runner,
            budget_sec=SWEEP_BUDGET_SEC,
            only_repos=remaining or None,
        )
        if not dry_run:
            if res.get("action") == "partial" or res.get("remaining_repos"):
                st["started_epoch"] = ts_epoch
                st["remaining_repos"] = res.get("remaining_repos") or []
                # Keep last_epoch as the last *completed* full sweep so resume can continue.
            else:
                st["last_epoch"] = ts_epoch
                st["remaining_repos"] = []
                st["started_epoch"] = ts_epoch
            st["checked_at"] = stamp_et(now)
            st["merged"] = res.get("merged") or []
            st["queued_fixes"] = res.get("queued_fixes") or []
            st["held"] = res.get("held") or []
            st["skipped"] = res.get("skipped") or []
            st["events"] = res.get("events") or []
            st["action"] = res.get("action") or "ok"
            state_path.write_text(json.dumps(st, indent=2) + "\n", encoding="utf-8")
        return res
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        lock_fh.close()


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Periodic PR lifecycle reconciler")
    ap.add_argument("--queue", default=str(QUEUE_DEFAULT))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    q = Path(args.queue)
    if args.force:
        res = sweep(q, dry_run=args.dry_run)
    else:
        res = maybe_sweep(q, dry_run=args.dry_run)
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
