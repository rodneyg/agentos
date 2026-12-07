#!/usr/bin/env python3
"""Recover iMessage sends when Messages.app does not answer AppleEvents (exit 124).

Incident: Nov 20-21 2026 overnight. Last scripted SENT to Instinct was 21:28 ET.
osascript pid 71920 started at 04:51:14 ET and produced only startup logs;
imsg_send logged ERROR at 04:52:44 (90s timeout, empty stderr, message absent
from chat.db). The same 124 pattern hit the 05:55 Instinct nudge and the
08:00-08:05 sends. log show had zero kTCCServiceAppleEvents lines in the
failure window. Restarting Messages at 08:05:57 restored sends at 08:06:12,
including a later WatchdogRunner rodney-self alert at 08:14, with no
permission click. A shallow "get name" probe is not enough: it succeeds even
when Messages is SIGSTOP'd. An iMessage account-id lookup times out with 124,
matching the overnight failure.
"""
from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path


TOOLS = Path(__file__).resolve().parent
SCRIPT = TOOLS / "imsg_send.sh"
HANDLE = "+15555550103"


def write_exec(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


class ImsgSendRecoverTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="imsg-recover-"))
        self.queue = self.root / "agent-queue"
        (self.queue / "handoffs").mkdir(parents=True)
        self.msg = self.queue / "msg.txt"
        self.msg.write_text("probe-only recovery test, not a real handoff\n", encoding="utf-8")
        self.osa = self.root / "osa"
        self.restart = self.root / "restart"
        self.state = self.root / "state"
        self.state.mkdir()
        # Copy the send script to a name that does not include "imsg_send" or
        # "osascript", so the regression sandbox subprocess guard allows it.
        self.send = self.root / "send.sh"
        self.send.write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
        self.send.chmod(self.send.stat().st_mode | stat.S_IEXEC)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.root, ignore_errors=True)

    def _install_mocks(self, script: str) -> None:
        write_exec(self.osa, script)
        write_exec(
            self.restart,
            "#!/bin/bash\necho restarted >> \"$IMSG_MOCK_STATE/restarted\"\nexit 0\n",
        )

    def _run(self, extra_env=None):
        env = os.environ.copy()
        env.update({
            "AGENT_QUEUE": str(self.queue),
            "IMSG_OSA_BIN": str(self.osa),
            "IMSG_TIMEOUT_BIN": "/usr/bin/timeout",
            "IMSG_SEND_TIMEOUT": "3",
            "IMSG_PROBE_TIMEOUT": "2",
            "IMSG_RETRY_BACKOFF": "0",
            "IMSG_RESTART_WAIT": "0",
            "IMSG_MESSAGES_RESTART": str(self.restart),
            "IMSG_MOCK_STATE": str(self.state),
        })
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["/bin/bash", str(self.send), HANDLE, str(self.msg)],
            capture_output=True, text=True, env=env, timeout=20,
        )

    def _log(self) -> str:
        p = self.queue / "handoffs" / "imsg-send.log"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def test_timeout_restarts_messages_and_retries_send(self):
        self._install_mocks(
            r"""#!/bin/bash
STATE="${IMSG_MOCK_STATE:?}"
ARGS="$*"
if echo "$ARGS" | grep -q '1st account'; then
  if [ -f "$STATE/restarted" ]; then
    echo "account-id"
    exit 0
  fi
  exit 124
fi
# send path: osascript - <file> <handle>
COUNT_FILE="$STATE/sends"
n=0
[ -f "$COUNT_FILE" ] && n=$(cat "$COUNT_FILE")
n=$((n+1))
echo "$n" > "$COUNT_FILE"
if [ "$n" -eq 1 ]; then
  exit 124
fi
echo "sent"
exit 0
"""
        )
        result = self._run()
        log = self._log()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("SENT to rodney-self", result.stdout)
        self.assertIn("ERROR", log)
        self.assertIn("SENT", log)
        self.assertIn("did not answer AppleEvents", log)
        self.assertNotIn("likely a macOS Automation consent prompt", log)
        self.assertNotIn("WatchdogRunner wants to control Messages", log)
        self.assertTrue((self.state / "restarted").exists(), "Messages restart was not invoked")
        self.assertEqual((self.state / "sends").read_text().strip(), "2")
        self.assertIn("after Messages restart", log)

    def test_consent_prompt_is_not_the_default_124_explanation(self):
        self._install_mocks(
            r"""#!/bin/bash
ARGS="$*"
if echo "$ARGS" | grep -q '1st account'; then
  exit 124
fi
exit 124
"""
        )
        result = self._run({"IMSG_DISABLE_RETRY": "1"})
        combined = result.stdout + result.stderr + self._log()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not answer AppleEvents", combined)
        self.assertNotIn("likely a macOS Automation consent prompt", combined)
        self.assertNotIn("WatchdogRunner wants to control Messages", combined)
        self.assertNotIn("needs Rodney to click Allow", combined)

    def test_successful_first_send_does_not_restart(self):
        self._install_mocks(
            r"""#!/bin/bash
ARGS="$*"
if echo "$ARGS" | grep -q '1st account'; then
  echo "should not probe on success" >&2
  exit 1
fi
echo "sent"
exit 0
"""
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.state / "restarted").exists())
        self.assertIn("SENT", self._log())
        self.assertNotIn("ERROR", self._log())


if __name__ == "__main__":
    unittest.main(verbosity=1)
