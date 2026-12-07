#!/usr/bin/env python3
"""Claude unblock: board rows, hours_today Claude lane, MCP tools, merge policy lift; Linear stays off the Claude path."""
from __future__ import annotations

import datetime as dt
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
AQ = Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue")).resolve()
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(AQ / "tools"))

from _rt import Base  # noqa: E402


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    # board_task_update is import-safe; supervisor is import-safe.
    spec.loader.exec_module(mod)
    return mod


class BoardTaskUpdate(Base):
    def test_start_and_done_enqueue_tsv_without_local_paths(self):
        board = _load("board_task_update", AQ / "tools" / "board_task_update.py")
        folder = self.queue / "T-14401-claude-board-probe"
        folder.mkdir()
        (folder / "TASK.md").write_text("# Write a short ops brief\nDo the work.\n", encoding="utf-8")
        board.update(self.queue, folder, "start", "claude", now=dt.datetime(2026, 11, 24, 20, 10, 0))
        (folder / "RESULT.md").write_text(
            "STATUS: SUCCESS\n\nOpened https://github.com/rodneyg/SafeDose/pull/999\n"
            "Local evidence is at ~/agent-queue/secret-path/evidence.md\n",
            encoding="utf-8",
        )
        board.update(self.queue, folder, "done", "claude", now=dt.datetime(2026, 11, 24, 20, 20, 0))
        tsv = (self.queue / "pending-board-update.tsv").read_text(encoding="utf-8")
        self.assertIn("task_id\tsheet\ttab\trow_or_key\tfield\tvalue\trecorded_at_et", tsv)
        self.assertIn("T-14401\tboard\tTasks\tT-14401\tStatus\tIn Progress\t", tsv)
        self.assertIn("T-14401\tboard\tTasks\tT-14401\tStatus\tDone\t", tsv)
        self.assertIn("T-14401\tboard\tTasks\tT-14401\tAgent\tClaude\t", tsv)
        self.assertIn("https://github.com/rodneyg/SafeDose/pull/999", tsv)
        self.assertNotIn("~/agent-queue/secret-path", tsv)
        self.assertIn("Write a short ops brief", tsv)
        local = (folder / "pending-board-update.tsv").read_text(encoding="utf-8")
        self.assertIn("T-14401", local)


class HoursTodayClaude(Base):
    def test_claude_start_done_counts_in_done_by_lane(self):
        work = Path(tempfile.mkdtemp(prefix="hours-claude-"))
        folder = work / "T-14402-hours-claude"
        folder.mkdir()
        (folder / "RESULT.md").write_text("STATUS: SUCCESS\n", encoding="utf-8")
        # hours_today parses `date` format: 'Tue Nov 24 12:00:00 EST 2026 claude start /path'
        log = (
            f"Tue Nov 24 12:00:00 EST 2026 claude start {folder}\n"
            f"Tue Nov 24 13:00:00 EST 2026 claude done {folder} (exit 0)\n"
        )
        (self.queue / "screen.log").write_text(log, encoding="utf-8")
        (self.queue / "CLAUDE_CAP").write_text("3\n", encoding="utf-8")
        (self.queue / "dispatch").mkdir(exist_ok=True)
        (self.queue / "dispatch" / "capacity.state").write_text("", encoding="utf-8")
        proc = subprocess.run(
            [
                sys.executable,
                str(AQ / "tools" / "hours_today.py"),
                "--queue-root",
                str(self.queue),
                "--date",
                "2026-11-24",
                "--goal",
                "1",
            ],
            cwd=str(AQ / "tools"),
            capture_output=True,
            text=True,
            check=False,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("claude 1.00 h", out)
        self.assertIn("  claude", out)
        self.assertIn("slots 3", out)


class WrapperAndDispatchPolicy(Base):
    def test_wrapper_allows_mcp_gmail_drive_and_green_merges(self):
        text = (AQ / "claude.sh").read_text(encoding="utf-8")
        self.assertIn("mcp__claude_ai_Google_Drive__share_file", text)
        self.assertIn("mcp__claude_ai_Gmail__search_threads", text)
        self.assertNotIn("--strict-mcp-config", text)
        self.assertIn("board_task_update.py", text)
        self.assertIn("board_update start", text)
        self.assertIn("Gmail read and send are allowed when TASK.md asks", text)
        self.assertIn("Google Drive reads and sharing are allowed when TASK.md asks", text)
        self.assertNotIn("Linear reads and writes are allowed when TASK.md asks", text)
        self.assertIn("Do not use Linear", text)
        self.assertNotIn("mcp__linear", text)
        self.assertIn("Stripe refresh and read-only Stripe work are allowed", text)
        self.assertIn("except Phantom Audio Lab PRs", text)
        self.assertNotIn("no sends,", text)
        self.assertIn("The Agent Task Board is the source of truth", text)
        self.assertIn('if [ -f "$DIR/DRAFT_PR" ]', text)


    def test_wrapper_exports_stripe_key_from_chmod_600_file(self):
        text = (AQ / "claude.sh").read_text(encoding="utf-8")
        self.assertIn('"$Q/.stripe-api-key"', text)
        self.assertIn("export STRIPE_API_KEY", text)
        self.assertNotIn("echo \"$STRIPE_API_KEY\"", text)
        self.assertNotIn("echo $STRIPE_API_KEY", text)
        # The load path works from a dummy file and does not print the value.
        keyfile = self.queue / ".stripe-api-key"
        dummy = ("rk" + "_test_" + "dummy_claude_stripe_env_probe_not_real")
        keyfile.write_text(dummy + "\n", encoding="utf-8")
        keyfile.chmod(0o600)
        script = r"""
set -euo pipefail
Q=%s
if [ -z "${STRIPE_API_KEY:-}" ] && [ -f "$Q/.stripe-api-key" ]; then
  set +x
  STRIPE_API_KEY="$(/usr/bin/python3 -c 'import pathlib,sys; sys.stdout.write(pathlib.Path(sys.argv[1]).read_text().strip())' "$Q/.stripe-api-key")"
  if [ -n "$STRIPE_API_KEY" ]; then
    export STRIPE_API_KEY
  else
    unset STRIPE_API_KEY
  fi
fi
python3 -c 'import os; v=os.environ.get("STRIPE_API_KEY",""); print("set=" + ("yes" if v else "no")); print("match=" + ("yes" if v==("rk" + "_test_" + "dummy_claude_stripe_env_probe_not_real") else "no"))'
""" % (self.queue,)
        # Use a string path without expanding the dummy into extra stdout besides the python prints
        import tempfile, subprocess, sys
        proc = subprocess.run(
            ["/bin/bash", "-lc", script],
            capture_output=True, text=True, check=False,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("set=yes", proc.stdout)
        self.assertIn("match=yes", proc.stdout)
        self.assertNotIn(dummy, out)



if __name__ == "__main__":
    unittest.main()
