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
import shutil
import subprocess
from pathlib import Path

DEFAULT_CMDS = {
    "codex": ["codex", "exec", "--skip-git-repo-check", "--sandbox", "workspace-write", "-C", "{workdir}", "{prompt}"],
    "claude": ["claude", "-p", "{prompt}", "--permission-mode", "acceptEdits",
               "--allowedTools", "Read,Write,Edit,Bash(gh api notifications*),Bash(ls*),Bash(cat*)"],
}


def resolve(name: str) -> str:
    if name != "auto":
        return name
    for cand in ("codex", "claude"):
        if shutil.which(cand):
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
    tmpl = (overrides or {}).get(name) or DEFAULT_CMDS.get(name)
    if not tmpl:
        raise RuntimeError("unknown runner %s" % name)
    cmd = [a.replace("{prompt}", prompt).replace("{workdir}", str(workdir)) for a in tmpl]
    if not shutil.which(cmd[0]):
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
