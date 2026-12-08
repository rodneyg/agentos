"""Lint the generic launchd routine schedule template without macOS or user paths."""
import plistlib
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "launchd" / "com.agentos.routines-and-run.plist.template"


class LaunchdTemplateTests(unittest.TestCase):
    def test_template_is_valid_and_runs_routines_at_a_safe_interval(self):
        raw = TEMPLATE.read_text()
        self.assertNotRegex(raw, r"/(?:Users|home)/[^<\s]+")
        self.assertEqual(raw.count("__AGENTOS_ROOT__"), 4)
        rendered = raw.replace("__AGENTOS_ROOT__", "/opt/agentos")
        plist = plistlib.loads(rendered.encode())
        self.assertEqual(plist["Label"], "com.agentos.routines-and-run")
        self.assertEqual(plist["ProgramArguments"], [
            "/bin/sh", "-c",
            '"$AGENTOS_ROOT/agentos" routines && "$AGENTOS_ROOT/agentos" run --once',
        ])
        self.assertEqual(plist["StartInterval"], 300)
        self.assertTrue(plist["RunAtLoad"])
        self.assertEqual(plist["WorkingDirectory"], "/opt/agentos")
        self.assertEqual(plist["EnvironmentVariables"]["AGENTOS_ROOT"], "/opt/agentos")


if __name__ == "__main__":
    unittest.main()
