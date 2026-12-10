"""Codex Cloud runner: submit the ticket to `codex cloud exec`, poll it, fetch the diff.

The cloud agent cannot write into the local workdir, so this adapter writes RESULT.json for it:
  READY with a usable diff   SUCCESS, proof DIFF.patch (the diff is never applied or pushed here)
  READY with an empty diff   SUCCESS with no proof, so the verify gate says EMPTY
  unsafe diff                FAILED (touches a secret-looking path, or is not a patch)
  ERROR / FAILED / timeout   FAILED with the last status line
  no cloud environment set   BLOCKED (needs config, not a retry)

Settings come from agentos.json, all optional except the environment:
  "runners": {"codex-cloud": {"env": "<codex cloud environment id>", "branch": "main",
                              "poll_seconds": 30, "attempts": 1}}
or AGENTOS_CODEX_CLOUD_ENV. A ticket's meta may set "cloud_env" and "branch".
Applying the diff or opening a PR is an outbound action for the pack, behind the approval ledger.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

TASK_RE = re.compile(r"\b(task_[a-z]_[0-9a-f]{6,})\b")
STATUS_RE = re.compile(r"^\[([A-Z]+)\]\s*(.*)$")
TERMINAL = {"READY", "ERROR", "FAILED", "CANCELLED", "CANCELED"}
SECRET_PATH_RE = re.compile(
    r"(^|/)(\.env(\..+)?|[^/]*credentials[^/]*|[^/]*secret[^/]*|[^/]*\.pem|id_rsa|auth\.json)$", re.I)


def parse_task_id(output: str) -> str | None:
    m = TASK_RE.search(output or "")
    return m.group(1) if m else None


def parse_status(output: str) -> tuple[str, str]:
    for line in (output or "").splitlines():
        m = STATUS_RE.match(line.strip())
        if m:
            return m.group(1).upper(), m.group(2).strip()
    return "UNKNOWN", (output or "").strip()[:300]


def diff_check(diff: str) -> tuple[bool, str]:
    """(usable, reason). reason is 'empty' for no change, 'ok' for a patch to keep."""
    text = (diff or "").strip()
    if not text or re.fullmatch(r"(?i)no diff( available to apply)?\.?", text):
        return True, "empty"
    for line in text.splitlines():
        if line.startswith("+++ ") or line.startswith("--- "):
            path = line[4:].strip().split("\t")[0]
            if path[:2] in ("a/", "b/"):
                path = path[2:]
            if path != "/dev/null" and SECRET_PATH_RE.search(path):
                return False, "refuses secret-looking path %s" % path
    if "diff --git" not in text and not any(l.startswith("+++ ") for l in text.splitlines()):
        return False, "output is not a patch"
    return True, "ok"


def _settings(ticket: dict, overrides: dict | None) -> dict:
    s = dict(((overrides or {}).get("codex-cloud") or {}) if isinstance((overrides or {}).get("codex-cloud"), dict) else {})
    meta = ticket.get("meta") or {}
    s["env"] = meta.get("cloud_env") or s.get("env") or os.environ.get("AGENTOS_CODEX_CLOUD_ENV", "")
    s["branch"] = meta.get("branch") or s.get("branch") or "main"
    s["poll_seconds"] = float(s.get("poll_seconds", 30))
    s["attempts"] = int(s.get("attempts", 1))
    return s


def _write_result(workdir: Path, status: str, summary: str, proof=None, blocker: str = "") -> None:
    res = {"status": status, "summary": summary, "proof": proof or []}
    if blocker:
        res["blocker"] = blocker
    (workdir / "RESULT.json").write_text(json.dumps(res, indent=2, sort_keys=True) + "\n")


def run(codex: str, prompt: str, workdir: Path, ticket: dict, overrides: dict | None = None,
        timeout: int = 1800, sleep=time.sleep, clock=time.monotonic) -> dict:
    workdir = Path(workdir)
    s = _settings(ticket, overrides)
    log = open(workdir / "runner.log", "a")

    def call(args, limit):
        log.write("$ codex %s\n" % " ".join(args[:3]))
        try:
            p = subprocess.run([codex] + args, cwd=str(workdir), capture_output=True, text=True,
                               stdin=subprocess.DEVNULL, timeout=limit)
        except subprocess.TimeoutExpired:
            log.write("timed out after %ss\n" % limit)
            return 124, ""
        out = (p.stdout or "") + ("\n" + p.stderr if p.stderr else "")
        log.write(out[-4000:] + "\n")
        return p.returncode, out

    try:
        if not s["env"]:
            _write_result(workdir, "BLOCKED", "codex-cloud runner not configured",
                          blocker="set runners.codex-cloud.env or AGENTOS_CODEX_CLOUD_ENV to a Codex Cloud environment id")
            return {"runner": "codex-cloud", "returncode": 0, "cloud_status": "NOT_CONFIGURED"}
        start = clock()
        rc, out = call(["cloud", "exec", "--env", s["env"], "--branch", s["branch"],
                        "--attempts", str(s["attempts"]), prompt], min(300, timeout))
        task = parse_task_id(out)
        if rc != 0 or not task:
            _write_result(workdir, "FAILED", "codex cloud exec did not return a task id (exit %s)" % rc)
            return {"runner": "codex-cloud", "returncode": rc or 1, "cloud_status": "SUBMIT_FAILED"}
        (workdir / "CLOUD_TASK").write_text(task + "\n")
        status, title = "PENDING", ""
        while True:
            rc, out = call(["cloud", "status", task], 60)
            if rc == 0:
                status, title = parse_status(out)
            if status in TERMINAL or clock() - start >= timeout:
                break
            sleep(s["poll_seconds"])
        if status != "READY":
            why = "timed out after %ss" % timeout if status not in TERMINAL else "ended %s" % status
            _write_result(workdir, "FAILED", "Codex Cloud task %s %s %s" % (task, why, title))
            return {"runner": "codex-cloud", "returncode": 1, "cloud_status": status, "task": task}
        rc, diff = call(["cloud", "diff", task], 120)
        ok, reason = diff_check(diff if rc == 0 else "")
        if rc != 0:
            ok, reason = False, "codex cloud diff exited %s" % rc
        if not ok:
            _write_result(workdir, "FAILED", "Codex Cloud task %s diff refused: %s" % (task, reason))
            return {"runner": "codex-cloud", "returncode": 1, "cloud_status": status, "task": task}
        if reason == "empty":
            _write_result(workdir, "SUCCESS", "Codex Cloud task %s finished with no change" % task)
        else:
            (workdir / "DIFF.patch").write_text(diff if diff.endswith("\n") else diff + "\n")
            _write_result(workdir, "SUCCESS", "Codex Cloud task %s: %s" % (task, title or "diff ready"),
                          proof=[{"type": "file", "path": "DIFF.patch"}])
        return {"runner": "codex-cloud", "returncode": 0, "cloud_status": status, "task": task}
    finally:
        log.close()
