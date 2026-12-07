#!/usr/bin/env python3
"""Dry checks for the Twilio 313 SMS provider. Never prints secret values. Never sends a text."""
from __future__ import annotations

import os
import stat
import subprocess
import sys
import unittest
from pathlib import Path

QUEUE = Path(os.environ.get("AGENT_QUEUE") or Path(__file__).resolve().parents[1])
ENV_FILE = Path(os.environ.get("SEND_TEXT_ENV", QUEUE / "config" / "sms_provider.env"))
SEND_TEXT = QUEUE / "tools" / "send_text.py"
REQUIRED = [
    "SMS_PROVIDER",
    "TWILIO_ACCOUNT_SID",
    "TWILIO_API_KEY_SID",
    "TWILIO_API_KEY_SECRET",
    "TWILIO_MESSAGING_SERVICE_SID",
    "TWILIO_FROM_NUMBER",
]


def _key_names(path: Path) -> list[str]:
    keys = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        keys.append(line.split("=", 1)[0].strip())
    return keys


class SmsProviderTests(unittest.TestCase):
    def test_env_file_mode_and_key_names(self):
        self.assertTrue(ENV_FILE.is_file(), "missing credentials file (location only)")
        mode = stat.S_IMODE(ENV_FILE.stat().st_mode)
        self.assertEqual(mode, 0o600, "sms_provider.env must be chmod 600")
        names = _key_names(ENV_FILE)
        for key in REQUIRED:
            self.assertIn(key, names, "missing key name %s" % key)

    def test_from_number_and_provider_are_the_313_setup(self):
        # Safe public values only: provider name, account sid, from number, messaging service sid.
        vals = {}
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() in ("SMS_PROVIDER", "TWILIO_ACCOUNT_SID", "TWILIO_FROM_NUMBER", "TWILIO_MESSAGING_SERVICE_SID"):
                vals[k.strip()] = v.strip()
        self.assertEqual(vals.get("SMS_PROVIDER"), "twilio")
        self.assertEqual(vals.get("TWILIO_ACCOUNT_SID"), "AC0cf1b94e278f205bf2f724c5790f3415")
        self.assertEqual(vals.get("TWILIO_FROM_NUMBER"), "+13134545941")
        self.assertEqual(vals.get("TWILIO_MESSAGING_SERVICE_SID"), "MGa853d29074bd4af312d001578fe62254")

    def test_dry_run_does_not_send(self):
        env = os.environ.copy()
        env["AGENT_QUEUE"] = str(QUEUE)
        env["SEND_TEXT_ENV"] = str(ENV_FILE)
        proc = subprocess.run(
            [
                sys.executable,
                str(SEND_TEXT),
                "--to",
                "Instinct",
                "--message",
                "capability closeout dry run",
                "--dry-run",
                "--force-provider",
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        self.assertEqual(proc.returncode, 0, "dry-run exit was %s; output omitted if it could contain secrets" % proc.returncode)
        self.assertTrue(out.startswith("DRY RUN OK"), "dry-run should start with DRY RUN OK")
        self.assertIn("provider=twilio", out)
        self.assertNotIn("SENT", out)


if __name__ == "__main__":
    unittest.main()
