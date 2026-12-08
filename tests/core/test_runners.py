import stat
import unittest
from pathlib import Path

from _base import CoreCase
from core import runners


class RunnerAdapterTests(CoreCase):
    def test_new_runner_commands_are_configurable(self):
        workdir = self.tmp / "ticket"
        self.assertEqual(runners.command("gemini", "do work", workdir), ["agy", "-p", "do work"])
        with self.assertRaisesRegex(RuntimeError, "explicit command override"):
            runners.command("codex-cloud", "do work", workdir)
        self.assertEqual(runners.command("codex-cloud", "do work", workdir,
                                         {"codex-cloud": ["codex", "cloud", "exec", "{workdir}", "{prompt}"]}),
                         ["codex", "cloud", "exec", str(workdir), "do work"])
        self.assertEqual(runners.command("gemini", "p", workdir, {"gemini": ["fake", "{workdir}", "{prompt}"]}),
                         ["fake", str(workdir), "p"])

    def test_new_runners_execute_with_fake_cli_and_preserve_result_contract(self):
        bindir = self.tmp / "bin"
        bindir.mkdir()
        cli = bindir / "fake-runner"
        cli.write_text("#!/usr/bin/env python3\nimport json, pathlib, sys\n"
                       "p = pathlib.Path(sys.argv[-1])\n"
                       "(p / 'RESULT.json').write_text(json.dumps({'status':'SUCCESS','proof':[]}))\n")
        cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
        workdir = self.tmp / "work"
        workdir.mkdir()
        for name in ("gemini", "codex-cloud"):
            with self.subTest(name=name):
                result = runners.run(name, "prompt", workdir, {}, self.pack,
                                     overrides={name: [str(cli), "{workdir}"]})
                self.assertEqual(result, {"runner": name, "returncode": 0})
                self.assertEqual((workdir / "RESULT.json").read_text(),
                                 '{"status": "SUCCESS", "proof": []}')


if __name__ == "__main__":
    unittest.main()
