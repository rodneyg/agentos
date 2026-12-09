"""Runner adapters. A runner gets a prompt and a working folder and must leave RESULT.json there.

  codex   `codex exec` (OpenAI Codex CLI), sandboxed to the workdir
  claude  `claude -p` (Claude Code CLI) in the workdir
  mock    deterministic, no model: calls the pack's mock_runner.py (used by tests and CI)
  auto    the first of codex, claude found on PATH, else an error

Command lines can be overridden in agentos.json under "runners", e.g.
  "runners": {"claude": ["claude", "-p", "{prompt}", "--permission-mode", "acceptEdits"]}
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

DEFAULT_CMDS = {
    "codex": ["codex", "exec", "--skip-git-repo-check", "--sandbox", "workspace-write", "-C", "{workdir}", "{prompt}"],
    "claude": ["claude", "-p", "{prompt}", "--permission-mode", "acceptEdits",
               "--allowedTools", "Read,Write,Edit,Bash(gh api notifications*),Bash(ls*),Bash(cat*)"],
    # Both hosted runners are opt-in. Their CLIs own authentication and job
    # creation; callers can override these argv templates for local wrappers.
    "gemini": ["agy", "-p", "{prompt}"],
    "codex_cloud": ["codex", "cloud", "exec", "--attempts", "1", "{prompt}"],
}

RUNNER_ALIASES = {"antigravity": "gemini", "cloud": "codex_cloud"}
HOSTED_RUNNERS = {"gemini", "codex_cloud"}


MAC_APP_CODEX = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"


def find_binary(name: str) -> str | None:
    """PATH first, then the Codex CLI bundled inside the ChatGPT macOS app."""
    found = shutil.which(name)
    if found:
        return found
    if name == "codex" and os.path.isfile(MAC_APP_CODEX) and os.access(MAC_APP_CODEX, os.X_OK):
        return MAC_APP_CODEX
    return None


def resolve(name: str) -> str:
    name = RUNNER_ALIASES.get(name, name)
    if name in HOSTED_RUNNERS or name == "mock":
        return name
    if name != "auto":
        return name
    for cand in ("codex", "claude"):
        if find_binary(cand):
            return cand
    raise RuntimeError("no runner found: install the Codex CLI or Claude Code CLI, or set runner to mock")


def run(name: str, prompt: str, workdir: Path, ticket: dict, pack, overrides: dict | None = None,
        timeout: int = 1800) -> dict:
    name = resolve(name)
    workdir = Path(workdir)
    log = workdir / "runner.log"
    if name == "mock":
        mp = Path(pack.path) / "mock_runner.py"
        if not mp.exists():
            raise RuntimeError("runner mock needs %s" % mp)
        spec = importlib.util.spec_from_file_location("agentos_mock_runner", mp)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        mod.run(ticket, workdir, pack)
        log.write_text("mock runner ok\n")
        return {"runner": "mock", "returncode": 0}
    configured_name = name
    cmd_name = "codex" if name == "codex_cloud" else name
    tmpl = (overrides or {}).get(configured_name) or (overrides or {}).get(cmd_name) or DEFAULT_CMDS.get(name)
    if not tmpl:
        raise RuntimeError("unknown runner %s" % name)
    cmd = [a.replace("{prompt}", prompt).replace("{workdir}", str(workdir)) for a in tmpl]
    found = find_binary(cmd[0])
    if found:
        cmd[0] = found
    if not found:
        raise RuntimeError("%s not found on PATH" % cmd[0])
    # Hosted providers may create remote work and may incur account usage.
    # They are explicit opt-ins and run only through their documented CLI.
    with open(log, "w") as lf:
        try:
            p = subprocess.run(cmd, cwd=str(workdir), stdout=lf, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, timeout=timeout)
            rc = p.returncode
        except subprocess.TimeoutExpired:
            rc = -9
            lf.write("\nAGENTOS: runner timed out after %ss\n" % timeout)
    return {"runner": name, "returncode": rc, "hosted": name in HOSTED_RUNNERS}
