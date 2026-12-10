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
        self.assertIn("./agentos routines", command)
        self.assertIn("./agentos run --once", command)
        self.assertIn("&&", command)
        self.assertIn("__AGENTOS_DIR__/.agentos/logs/", data["StandardOutPath"])
        self.assertIn("__AGENTOS_DIR__/.agentos/logs/", data["StandardErrorPath"])

        raw = TEMPLATE.read_text()
        for personal_path in ("/Users/", "/home/", "agent-queue", "rodney"):
            self.assertNotIn(personal_path, raw)


    def test_install_docs_match_the_agentos_placeholder_and_schedule(self):
        docs = (ROOT / "launchd" / "README.md").read_text()

        self.assertIn("Most templates use `__HOME__`", docs)
        self.assertIn("`__AGENTOS_DIR__`", docs)
        self.assertIn('sed "s#__AGENTOS_DIR__#$agentos_dir#g"', docs)
        self.assertIn("launchctl bootstrap", docs)
        self.assertIn("at load and every five minutes", docs)
        self.assertIn(".agentos/logs/", docs)
        self.assertNotIn("Templates use `__HOME__`", docs)


if __name__ == "__main__":
    unittest.main()
