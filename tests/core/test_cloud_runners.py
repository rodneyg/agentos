"""Gemini (agy) and Codex Cloud runners, driven by fake CLIs on PATH. No model, no network, no credentials."""
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

from _base import CoreCase
from core import codex_cloud, dispatch, runners
from core.ticketqueue import TicketQueue

FAKE_AGY = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
open(os.environ["FAKE_ARGS"], "w").write(json.dumps(a))
wd = a[a.index("--add-dir") + 1]
if os.environ.get("FAKE_MODE") == "ok":
    open(os.path.join(wd, "out.md"), "w").write("done\n")
    json.dump({"status": "SUCCESS", "summary": "ok", "proof": [{"type": "file", "path": "out.md"}]},
              open(os.path.join(wd, "RESULT.json"), "w"))
print(json.dumps({"result": "ok"}))
'''

DIFF = "diff --git a/x.txt b/x.txt\n--- a/x.txt\n+++ b/x.txt\n@@ -1 +1 @@\n-a\n+b\n"
SECRET_DIFF = "diff --git a/.env b/.env\n--- a/.env\n+++ b/.env\n@@ -1 +1 @@\n-A=1\n+A=2\n"

FAKE_CODEX = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
mode = os.environ.get("FAKE_MODE", "ready")
calls = os.environ["FAKE_ARGS"]
with open(calls, "a") as f:
    f.write(json.dumps(a) + "\n")
n = sum(1 for _ in open(calls))
if a[:2] == ["cloud", "exec"]:
    if mode == "submit-fail":
        sys.stderr.write("error: not logged in\n"); sys.exit(1)
    print("https://chatgpt.com/codex/tasks/task_e_0123abcd")
elif a[:2] == ["cloud", "status"]:
    if mode == "error":
        print("[ERROR] Fix it")
    elif mode == "pending":
        print("[PENDING] Fix it")
    else:
        print("[READY] Fix it" if n >= 3 else "[PENDING] Fix it")
elif a[:2] == ["cloud", "diff"]:
    sys.stdout.write(os.environ.get("FAKE_DIFF", ""))
'''


def write_exe(d: Path, name: str, body: str) -> Path:
    p = d / name
    p.write_text(body)
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return p


class FakeCliCase(CoreCase):
    def setUp(self):
        super().setUp()
        self.bin = Path(tempfile.mkdtemp(prefix="agentos-fakebin-", dir=self.tmp))
        self.args = self.bin / "args.txt"
        self.saved = {k: os.environ.get(k) for k in ("PATH", "FAKE_ARGS", "FAKE_MODE", "FAKE_DIFF", "AGY_BIN",
                                                     "AGENTOS_CODEX_CLOUD_ENV")}
        for k in ("AGY_BIN", "AGENTOS_CODEX_CLOUD_ENV", "FAKE_MODE", "FAKE_DIFF"):
            os.environ.pop(k, None)
        os.environ["FAKE_ARGS"] = str(self.args)
        os.environ["PATH"] = str(self.bin) + os.pathsep + os.environ.get("PATH", "")
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.ticket = {"id": "t1", "title": "x", "lane": "default"}

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDown()


class GeminiRunnerTests(FakeCliCase):
    def setUp(self):
        super().setUp()
        write_exe(self.bin, "agy", FAKE_AGY.replace("/usr/bin/env python3", sys.executable))

    def test_agy_command_line_and_no_credit_settings(self):
        os.environ["FAKE_MODE"] = "ok"
        info = runners.run("gemini", "do it", self.work, self.ticket, self.pack, timeout=600)
        self.assertEqual((info["runner"], info["returncode"]), ("gemini", 0))
        args = json.loads(self.args.read_text())
        self.assertEqual(args[:2], ["-p", "do it"])
        for flag in ("--sandbox", "--dangerously-skip-permissions", "--mode=auto"):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index("--print-timeout") + 1], "9m")
        self.assertEqual(args[args.index("--add-dir") + 1], str(self.work))
        settings = Path(args[args.index("--settings") + 1])
        self.assertEqual(json.loads(settings.read_text()), {"useG1Credits": False})

    def test_dispatch_with_gemini_runner_passes_gate(self):
        os.environ["FAKE_MODE"] = "ok"
        os.environ["AGENTOS_RUNNER"] = "gemini"
        from core import config
        cfg = config.load(self.tmp)
        TicketQueue(cfg.state_dir).create("summarize", lane="default")
        r = dispatch.run_once(cfg, self.pack)
        self.assertEqual((r["runner"], r["verdict"]), ("gemini", "PASS"))

    def test_agy_without_result_is_fail_not_crash(self):
        os.environ["AGENTOS_RUNNER"] = "gemini"
        from core import config
        cfg = config.load(self.tmp)
        TicketQueue(cfg.state_dir).create("x", lane="default")
        self.assertEqual(dispatch.run_once(cfg, self.pack)["verdict"], "FAIL")

    def test_agy_bin_env_wins_and_missing_is_error(self):
        os.environ["AGY_BIN"] = str(self.bin / "nope")
        with self.assertRaises(RuntimeError):
            runners.run("gemini", "x", self.work, self.ticket, self.pack)


class CodexCloudRunnerTests(FakeCliCase):
    def setUp(self):
        super().setUp()
        write_exe(self.bin, "codex", FAKE_CODEX.replace("/usr/bin/env python3", sys.executable))
        self.ov = {"codex-cloud": {"env": "env_test", "branch": "dev", "poll_seconds": 0}}

    def result(self):
        return json.loads((self.work / "RESULT.json").read_text())

    def test_ready_diff_becomes_proof(self):
        os.environ["FAKE_DIFF"] = DIFF
        info = runners.run("codex-cloud", "fix", self.work, self.ticket, self.pack, self.ov)
        self.assertEqual((info["cloud_status"], info["task"]), ("READY", "task_e_0123abcd"))
        self.assertEqual(self.result()["status"], "SUCCESS")
        self.assertEqual((self.work / "DIFF.patch").read_text(), DIFF)
        first = json.loads(self.args.read_text().splitlines()[0])
        self.assertEqual(first[:8], ["cloud", "exec", "--env", "env_test", "--branch", "dev", "--attempts", "1"])
        from core import verify
        self.assertEqual(verify.assess(self.work)["verdict"], "PASS")

    def test_prompt_is_not_written_to_log(self):
        os.environ["FAKE_DIFF"] = DIFF
        runners.run("codex-cloud", "SECRET-PROMPT-TEXT", self.work, self.ticket, self.pack, self.ov)
        self.assertNotIn("SECRET-PROMPT-TEXT", (self.work / "runner.log").read_text())

    def test_empty_diff_is_empty_verdict(self):
        runners.run("codex-cloud", "fix", self.work, self.ticket, self.pack, self.ov)
        from core import verify
        self.assertEqual(verify.assess(self.work)["verdict"], "EMPTY")
        self.assertFalse((self.work / "DIFF.patch").exists())

    def test_secret_path_diff_refused(self):
        os.environ["FAKE_DIFF"] = SECRET_DIFF
        runners.run("codex-cloud", "fix", self.work, self.ticket, self.pack, self.ov)
        self.assertEqual(self.result()["status"], "FAILED")
        self.assertIn(".env", self.result()["summary"])

    def test_cloud_error_status_fails(self):
        os.environ["FAKE_MODE"] = "error"
        info = runners.run("codex-cloud", "fix", self.work, self.ticket, self.pack, self.ov)
        self.assertEqual(info["cloud_status"], "ERROR")
        self.assertEqual(self.result()["status"], "FAILED")

    def test_submit_failure_fails(self):
        os.environ["FAKE_MODE"] = "submit-fail"
        info = runners.run("codex-cloud", "fix", self.work, self.ticket, self.pack, self.ov)
        self.assertEqual(info["cloud_status"], "SUBMIT_FAILED")
        self.assertEqual(self.result()["status"], "FAILED")

    def test_poll_stops_at_timeout(self):
        os.environ["FAKE_MODE"] = "pending"
        t = iter(range(0, 10000, 100))
        info = codex_cloud.run(str(self.bin / "codex"), "fix", self.work, self.ticket, self.ov,
                               timeout=250, sleep=lambda s: None, clock=lambda: next(t))
        self.assertEqual(info["cloud_status"], "PENDING")
        self.assertIn("timed out", self.result()["summary"])

    def test_no_env_is_blocked(self):
        runners.run("codex-cloud", "fix", self.work, self.ticket, self.pack, {})
        self.assertEqual(self.result()["status"], "BLOCKED")
        self.assertFalse(self.args.exists())

    def test_ticket_meta_env_and_env_var(self):
        os.environ["AGENTOS_CODEX_CLOUD_ENV"] = "env_var"
        t = dict(self.ticket, meta={"cloud_env": "env_meta", "branch": "feat"})
        runners.run("codex-cloud", "fix", self.work, t, self.pack, {"codex-cloud": {"poll_seconds": 0}})
        first = json.loads(self.args.read_text().splitlines()[0])
        self.assertEqual(first[3], "env_meta")
        self.assertEqual(first[5], "feat")

    def test_diff_check_cases(self):
        self.assertEqual(codex_cloud.diff_check("No diff available to apply"), (True, "empty"))
        self.assertEqual(codex_cloud.diff_check("some status text")[0], False)
        self.assertEqual(codex_cloud.diff_check(DIFF), (True, "ok"))
        self.assertFalse(codex_cloud.diff_check(DIFF.replace("x.txt", "config/prod.pem"))[0])
        self.assertEqual(codex_cloud.diff_check(DIFF.replace("x.txt", "docs/secrets-policy.md"))[0], False)


if __name__ == "__main__":
    unittest.main()
