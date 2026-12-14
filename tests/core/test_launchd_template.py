import plistlib
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "launchd" / "org.agentos.routines.plist.template"


class LaunchdTemplateTests(unittest.TestCase):
    def test_routine_template_is_generic_and_runs_both_commands(self):
        data = plistlib.loads(TEMPLATE.read_bytes())

        self.assertEqual(data["Label"], "org.agentos.routines")
        self.assertEqual(data["WorkingDirectory"], "__AGENTOS_DIR__")
        self.assertEqual(data["StartInterval"], 300)
        self.assertTrue(data["RunAtLoad"])
        self.assertEqual(data["ProgramArguments"][:2], ["/bin/sh", "-c"])
        command = data["ProgramArguments"][2]
        self.assertEqual(command, "./agentos routines && ./agentos run --once")
        self.assertIn("__AGENTOS_DIR__/.agentos/logs/", data["StandardOutPath"])
        self.assertIn("__AGENTOS_DIR__/.agentos/logs/", data["StandardErrorPath"])
        self.assertEqual(data["StandardOutPath"], "__AGENTOS_DIR__/.agentos/logs/routines.out.log")
        self.assertEqual(data["StandardErrorPath"], "__AGENTOS_DIR__/.agentos/logs/routines.err.log")

        raw = TEMPLATE.read_text()
        for personal_path in ("/Users/", "/home/", "agent-queue", "rodney"):
            self.assertNotIn(personal_path, raw)


if __name__ == "__main__":
    unittest.main()
