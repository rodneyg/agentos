import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _base import CoreCase
from core import runners


class RunnerAdapterTests(CoreCase):
    def test_hosted_names_and_aliases_are_registered(self):
        self.assertEqual(runners.resolve("antigravity"), "gemini")
        self.assertEqual(runners.resolve("cloud"), "codex_cloud")
        self.assertEqual(runners.DEFAULT_CMDS["gemini"][:2], ["agy", "-p"])
        self.assertEqual(runners.DEFAULT_CMDS["codex_cloud"][:3], ["codex", "cloud", "exec"])

    def test_gemini_uses_mock_binary_without_auth_or_network(self):
        workdir = self.tmp / "gemini"
        workdir.mkdir()
        fake = self.tmp / "agy"
        fake.write_text("#!/usr/bin/env python3\nimport pathlib,sys\npathlib.Path('argv.json').write_text(__import__('json').dumps(sys.argv[1:]))\n")
        fake.chmod(0o755)
        with patch.dict(os.environ, {"PATH": str(self.tmp) + os.pathsep + os.defpath}):
            result = runners.run("gemini", "review this", workdir, {}, self.pack)
        self.assertEqual(result["returncode"], 0)
        self.assertEqual(json.loads((workdir / "argv.json").read_text()), ["-p", "review this"])
        self.assertTrue(result["hosted"])

    def test_codex_cloud_argv_is_safe_and_overridable(self):
        workdir = self.tmp / "cloud"
        workdir.mkdir()
        fake = self.tmp / "codex"
        fake.write_text("#!/usr/bin/env python3\nimport pathlib,sys\npathlib.Path('argv.json').write_text(__import__('json').dumps(sys.argv[1:]))\n")
        fake.chmod(0o755)
        with patch.dict(os.environ, {"PATH": str(self.tmp) + os.pathsep + os.defpath}):
            result = runners.run("codex_cloud", "implement", workdir, {}, self.pack)
        self.assertEqual(result["returncode"], 0)
        argv = json.loads((workdir / "argv.json").read_text())
        self.assertEqual(argv, ["cloud", "exec", "--attempts", "1", "implement"])
        self.assertTrue(result["hosted"])

    def test_cli_overrides_apply_to_hosted_alias(self):
        workdir = self.tmp / "override"
        workdir.mkdir()
        fake = self.tmp / "wrapper"
        fake.write_text("#!/usr/bin/env python3\npass\n")
        fake.chmod(0o755)
        with patch.dict(os.environ, {"PATH": str(self.tmp) + os.pathsep + os.defpath}):
            result = runners.run("cloud", "p", workdir, {}, self.pack,
                                 overrides={"codex_cloud": ["wrapper", "--prompt", "{prompt}"]})
        self.assertEqual(result["runner"], "codex_cloud")
        self.assertEqual(result["returncode"], 0)


if __name__ == "__main__":
    unittest.main()
