"""Runner adapters. A runner gets a prompt and a working folder and must leave RESULT.json there.

  codex   `codex exec` (OpenAI Codex CLI), sandboxed to the workdir
  claude  `claude -p` (Claude Code CLI) in the workdir
  gemini       `agy -p` (Antigravity CLI, the Gemini route for Google AI Pro), AI credit overages off
  codex-cloud  `codex cloud exec` on OpenAI's servers, polled to a DIFF.patch (see core/codex_cloud.py)
  mock         deterministic, no model: calls the pack's mock_runner.py (used by tests and CI)
  auto         the first of codex, claude, agy found on PATH, else an error

Command lines can be overridden in agentos.json under "runners", e.g.
  "runners": {"claude": ["claude", "-p", "{prompt}", "--permission-mode", "acceptEdits"]}
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path

DEFAULT_CMDS = {
    "codex": ["codex", "exec", "--skip-git-repo-check", "--sandbox", "workspace-write", "-C", "{workdir}", "{prompt}"],
    "claude": ["claude", "-p", "{prompt}", "--permission-mode", "acceptEdits",
               "--allowedTools", "Read,Write,Edit,Bash(gh api notifications*),Bash(ls*),Bash(cat*)"],
    # --dangerously-skip-permissions stops a headless hang on tool approval; --sandbox keeps it in the
    # workdir; the settings file turns AI credit overages off (no spending).
    "gemini": ["agy", "-p", "{prompt}", "--output-format", "json", "--print-timeout", "{print_timeout}",
               "--mode=auto", "--sandbox", "--dangerously-skip-permissions",
               "--settings", "{workdir}/.agy-settings.json", "--add-dir", "{workdir}"],
}

# Runner name -> binary, where they differ.
BINARIES = {"gemini": "agy", "codex-cloud": "codex"}
GEMINI_SETTINGS = {"useG1Credits": False}


MAC_APP_CODEX = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"


def find_binary(name: str) -> str | None:
    """AGY_BIN for agy, then PATH, then known install spots (ChatGPT app Codex, ~/.local/bin/agy)."""
    if name == "agy" and os.environ.get("AGY_BIN"):
        b = os.environ["AGY_BIN"]
        return b if os.path.isfile(b) and os.access(b, os.X_OK) else None
    found = shutil.which(name)
    if found:
        return found
    if name == "agy":
        b = os.path.expanduser("~/.local/bin/agy")
        return b if os.path.isfile(b) and os.access(b, os.X_OK) else None
    if name == "codex" and os.path.isfile(MAC_APP_CODEX) and os.access(MAC_APP_CODEX, os.X_OK):
        return MAC_APP_CODEX
    return None


def resolve(name: str) -> str:
    if name != "auto":
        return name
    for cand in ("codex", "claude", "gemini"):
        if find_binary(BINARIES.get(cand, cand)):
            return cand
    raise RuntimeError("no runner found: install the Codex CLI, Claude Code CLI or Antigravity CLI (agy), "
                       "or set runner to mock")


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
    if name == "codex-cloud":
        from . import codex_cloud
        codex = find_binary("codex")
        if not codex:
            raise RuntimeError("codex not found on PATH (codex-cloud runner)")
        return codex_cloud.run(codex, prompt, workdir, ticket, overrides, timeout)
    tmpl = (overrides or {}).get(name) or DEFAULT_CMDS.get(name)
    if not tmpl or not isinstance(tmpl, list):
        raise RuntimeError("unknown runner %s" % name)
    if name == "gemini":
        st = workdir / ".agy-settings.json"
        if not st.exists():
            st.write_text(json.dumps(GEMINI_SETTINGS) + "\n")
    # agy gets a print timeout a minute shorter than ours so it can exit cleanly first.
    print_timeout = "%dm" % max(1, timeout // 60 - 1)
    cmd = [a.replace("{prompt}", prompt).replace("{workdir}", str(workdir)).replace("{print_timeout}", print_timeout)
           for a in tmpl]
    found = find_binary(cmd[0])
    if found:
        cmd[0] = found
    if not found:
        raise RuntimeError("%s not found on PATH" % cmd[0])
    with open(log, "w") as lf:
        try:
            p = subprocess.run(cmd, cwd=str(workdir), stdout=lf, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, timeout=timeout)
            rc = p.returncode
        except subprocess.TimeoutExpired:
            rc = -9
            lf.write("\nAGENTOS: runner timed out after %ss\n" % timeout)
    return {"runner": name, "returncode": rc}
