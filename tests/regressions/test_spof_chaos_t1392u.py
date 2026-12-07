"""Incident class (Rodney t1392u, Nov 25 2026): a side dependency could stall unrelated work. dispatch() ran
needs_rodney_guard (Slack posts plus Sheet staging) inline with no time budget, so a hung Slack or Google call
held every launch behind it; slack_post had a 20 s timeout and dropped the post on failure; a missing agent
wrapper burned the claim.

Guard: dispatch_pass._budgeted runs side dependencies under a time budget and logs dependency-timeout or
dependency-error to state/dep-health.tsv; launch() refuses a missing runner before claiming; slack_post has a
breaker plus a local outbox. Chaos: kill each dependency in turn and prove dispatch still launches eligible work.
"""
import json
import os
import subprocess
import sys
import time
import urllib.error

from _rt import AQ, Base, dispatch_harness, make_task, events_named, run, _stub


class _Codex:
    def is_blocked(self, queue):
        return False, None, ""

    def launch_allowance(self, queue):
        return 99, "ok"

    def budget_allows(self, *a, **k):
        return True, "ok"

    def record_launch(self, *a, **k):
        return None

    def mark_probe(self, *a, **k):
        return None


class DispatchChaos(Base):
    def _harness(self):
        for r in ("headless.sh", "claude.sh"):
            (self.queue / r).write_text("#!/bin/bash\nexit 0\n")
            (self.queue / r).chmod(0o755)
        mod, events, launched, real = dispatch_harness(self.queue, self.home)
        mod.codex_quota = _Codex()
        make_task(self.queue / "ready", "T-71001", "eligible-a")
        make_task(self.queue / "ready", "T-71002", "eligible-b")
        return mod, events, launched

    def _keys(self, launched):
        return {k for k, _, _ in launched}

    def test_needs_rodney_guard_hang_does_not_block(self):
        mod, events, launched = self._harness()
        _stub("needs_rodney_guard", guard_pass=lambda *a, **k: time.sleep(5))
        mod.DEP_BUDGET_S = 0.5
        t0 = time.time()
        mod.dispatch()
        self.assertLess(time.time() - t0, 4)
        self.assertEqual(self._keys(launched), {"T-71001", "T-71002"})
        self.assertTrue(events_named(events, "dependency-timeout"))
        self.assertIn("needs-rodney-guard\ttimeout", (self.queue / "state" / "dep-health.tsv").read_text())

    def test_slack_down_does_not_block_and_post_is_kept(self):
        mod, events, launched = self._harness()
        os.environ["SLACK_OUTBOX_DIR"] = str(self.queue / "state")
        self.addCleanup(os.environ.pop, "SLACK_OUTBOX_DIR", None)
        sys.modules.pop("slack_post", None)
        import slack_post
        import urllib.request
        real = urllib.request.urlopen

        def down(*a, **k):
            raise urllib.error.URLError("chaos: Slack unreachable")
        urllib.request.urlopen = down
        self.addCleanup(setattr, urllib.request, "urlopen", real)
        env = self.root / "hooks.env"
        env.write_text("SLACK_WEBHOOK_ALERTS=https://hooks.slack.com/services/T/B/x\n")
        _stub("needs_rodney_guard", guard_pass=lambda *a, **k: slack_post.post("alerts", "needs Rodney: chaos item", env_path=env))
        mod.dispatch()
        self.assertEqual(self._keys(launched), {"T-71001", "T-71002"})
        self.assertIn("needs Rodney: chaos item", (self.queue / "state" / "slack-outbox.jsonl").read_text())
        self.assertTrue((self.queue / "state" / "slack-breaker.json").exists())

    def test_sheets_and_reporting_failures_do_not_block(self):
        mod, events, launched = self._harness()
        def boom(*a, **k):
            raise RuntimeError("chaos: Google Sheets API 503")
        _stub("needs_rodney_guard", guard_pass=boom)
        _stub("google_outbox", flush=boom, enqueue=boom)
        _stub("pipeline_ahead", after_dispatch=boom)
        _stub("promote_next_queue", promote=boom)
        _stub("headless_guard", run=boom)
        # restore the real (unstubbed) headless guard wrapper, bound to this module's globals
        import types
        code = compile((AQ / "dispatch_pass.py").read_text(), str(AQ / "dispatch_pass.py"), "exec")
        fn_code = next(c for c in code.co_consts if isinstance(c, types.CodeType) and c.co_name == "_run_headless_guard")
        mod._run_headless_guard = types.FunctionType(fn_code, mod.__dict__)
        mod.dispatch()
        self.assertEqual(self._keys(launched), {"T-71001", "T-71002"})
        self.assertTrue(any("chaos" in e[2] for e in events))
        self.assertTrue(events_named(events, "dispatch-headless-guard-error"))

    def test_one_agent_cli_failing_does_not_block_other_lanes(self):
        mod, events, launched = self._harness()
        make_task(self.queue / "ready", "T-71003", "claude-job", lane="claude")
        fake = mod.launch

        def flaky(key, source, dest, ledger, runner="headless.sh"):
            if runner == "claude.sh":
                raise OSError(2, "chaos: claude CLI missing")
            return fake(key, source, dest, ledger, runner=runner)
        mod.launch = flaky
        mod.dispatch()
        self.assertEqual(self._keys(launched), {"T-71001", "T-71002"})
        self.assertTrue((self.queue / "ready" / "T-71003-claude-job").is_dir())

    def test_missing_runner_refused_before_claim(self):
        mod, events, launched = self._harness()
        import importlib.util
        spec = importlib.util.spec_from_file_location("dp_launch_only", AQ / "dispatch_pass.py")
        (self.queue / "headless.sh").unlink()
        os.environ["HOME"] = str(self.home)
        saved = sys.argv[:]
        sys.argv = ["dispatch_pass.py", str(self.queue)]
        try:
            m2 = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m2)
        finally:
            sys.argv = saved
        ev = []
        m2.log = lambda t, e, d: ev.append((t, e, d))
        src = self.queue / "ready" / "T-71001-eligible-a"
        self.assertFalse(m2.launch("T-71001", src, self.home / src.name, [], runner="headless.sh"))
        self.assertTrue(any(e[1] == "dispatch-runner-missing" for e in ev))
        self.assertTrue(src.is_dir())
        self.assertFalse((m2.CLAIMED / "T-71001").exists())

    def test_watchdog_side_steps_never_block(self):
        text = (AQ / "watchdog.sh").read_text()
        for tool in ("distribution_log.py", "google_outbox.py", "chrome_reaper.py", "spotlight_guard.py"):
            line = next(l for l in text.splitlines() if tool in l and "python3" in l)
            self.assertTrue(line.rstrip().endswith("|| true"), line)
        self.assertIn("flush --detach", text)
        self.assertTrue((AQ / "dispatch" / "LAUNCHD_SPLIT").exists(), "dispatcher must run as its own launchd job")


class SlackOutbox(Base):
    def test_breaker_then_flush(self):
        os.environ["SLACK_OUTBOX_DIR"] = str(self.queue / "state")
        self.addCleanup(os.environ.pop, "SLACK_OUTBOX_DIR", None)
        sys.modules.pop("slack_post", None)
        import slack_post as sp
        import urllib.request
        real = urllib.request.urlopen
        self.addCleanup(setattr, urllib.request, "urlopen", real)
        env = self.root / "hooks.env"
        env.write_text("SLACK_WEBHOOK_ALERTS=https://hooks.slack.com/services/T/B/x\n")

        def down(*a, **k):
            raise urllib.error.URLError("down")
        urllib.request.urlopen = down
        for text in ("one", "two", "two"):
            with self.assertRaises(sp.SlackPostError):
                sp.post("alerts", f"chaos {text}", env_path=env)
        lines = [json.loads(l) for l in (self.queue / "state" / "slack-outbox.jsonl").read_text().splitlines() if l.strip()]
        self.assertEqual([l["text"] for l in lines], ["chaos one", "chaos two"])  # deduped
        sent = []

        class _R:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def getcode(self):
                return 200

            def read(self):
                return b"ok"
        urllib.request.urlopen = lambda req, timeout=0: sent.append(req) or _R()
        (self.queue / "state" / "slack-breaker.json").unlink()
        self.assertEqual(sp.post("alerts", "chaos three", env_path=env), 200)
        self.assertEqual(len(sent), 3)
        self.assertEqual((self.queue / "state" / "slack-outbox.jsonl").read_text().strip(), "")


if __name__ == "__main__":
    run()
