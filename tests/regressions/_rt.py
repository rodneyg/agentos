"""Shared helpers for the incident regression suite (tests/regressions).

Every test builds an isolated temp queue + temp HOME. Nothing here may touch the
live ~/agent-queue state, send a message, or call a model or network service.
AQ_ROOT points at the code under test (default ~/agent-queue), so the same suite
can run against a restored known-good copy.
"""
import datetime as dt
import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

AQ = Path(os.environ.get("AQ_ROOT") or (Path(__file__).resolve().parents[2])).resolve()
TOOLS = AQ / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
# Never let a test text Rodney or reach the network through helpers that honor these.
os.environ.setdefault("AQ_TEST_NO_IMSG", "1")
os.environ.setdefault("RAISE_ALERT_NO_IMSG", "1")
# Hard guard: no test may text, email, call a model, or reach GitHub/Google even if a code path
# under test tries to. Any such subprocess raises instead of running.
import subprocess as _sp
_BLOCK = ("imsg_send", "imsg-send", "osascript", "codex exec", "gemini.sh", "gemini -p", "claude.sh", "claude -p",
          "gh pr", "gh api", "curl ", "sendmail", "send_queue.py")


def _guarded(fn):
    def wrapper(args, *a, **k):
        text = " ".join(map(str, args)) if isinstance(args, (list, tuple)) else str(args)
        if any(b in text for b in _BLOCK):
            raise PermissionError(f"regression sandbox blocked subprocess: {text[:120]}")
        return fn(args, *a, **k)
    wrapper._aq_guard = True
    return wrapper


_REAL_POPEN = _sp.Popen
for _name in ("run", "Popen", "call", "check_call", "check_output"):
    if not getattr(getattr(_sp, _name), "_aq_guard", False):
        setattr(_sp, _name, _guarded(getattr(_sp, _name)))

QUEUE_DIRS = ("ready", "next-queue", "next-queue/dropped", "dispatch/claimed", "tickets",
              "headless", "cloud", "gemini", "claude", "bp-slots", "held", "parked", "superseded",
              "completed", "failed")


def make_env():
    root = Path(tempfile.mkdtemp(prefix="aq-reg-"))
    home = root / "home"
    queue = home / "agent-queue"
    for d in QUEUE_DIRS:
        (queue / d).mkdir(parents=True, exist_ok=True)
    (queue / "DISPATCH_ON").write_text("on\n")
    return root, home, queue


def make_task(root, tid, slug="task", lane="headless", approved=True, hold=False,
              not_before=None, verify=True, result=None, extra=None, value="A"):
    folder = Path(root) / f"{tid}-{slug}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "TASK.md").write_text(
        f"# {tid} {slug}\n\nBoard row: {tid} on the Agent Task Board (Sheet x, tab Tasks).\n"
        "Purpose: regression fixture.\nOutcome: none.\nVERIFY: exit 0.\n")
    (folder / "LANE").write_text(lane + "\n")
    if value:
        (folder / "VALUE").write_text(value + "\n")  # stage_lint requires VALUE A to D (t1653u)
    if approved:
        (folder / "APPROVED").write_text(
            f"Approved by: Example Owner\nApproved at: 2026-11-20 18:00 ET\nBoard row: {tid}\n")
    if hold:
        (folder / "HOLD").write_text("held by regression fixture\n")
    if not_before:
        (folder / "NOT_BEFORE").write_text(not_before + "\n")
    if verify:
        (folder / "VERIFY.sh").write_text("#!/bin/bash\nexit 0\n")
        (folder / "VERIFY.sh").chmod(0o755)
    if result:
        (folder / "RESULT.md").write_text(result)
    for name, text in (extra or {}).items():
        (folder / name).write_text(text)
    return folder


def load_dispatch(queue, home):
    """Import dispatch_pass.py bound to a temp queue/home (module globals read argv/HOME)."""
    os.environ["HOME"] = str(home)
    saved = sys.argv[:]
    sys.argv = ["dispatch_pass.py", str(queue)]
    try:
        name = f"dispatch_pass_reg_{abs(hash(str(queue)))}"
        spec = importlib.util.spec_from_file_location(name, AQ / "dispatch_pass.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    finally:
        sys.argv = saved
    return mod


def capture_log(mod):
    events = []
    mod.log = lambda task, event, detail: events.append((str(task), str(event), str(detail)))
    return events


def fake_launch(mod, launched):
    """Replace the Popen launch with a recorder that still claims like the real one."""
    def _launch(key, source, dest, ledger, runner="headless.sh"):
        if (mod.CLAIMED / key).exists() or any(r and r[0] == key for r in ledger):
            return False
        (mod.CLAIMED / key).mkdir(parents=True, exist_ok=True)
        launched.append((key, Path(source).name, runner))
        row = [key, str(dest), mod.stamp(), str(os.getpid())]  # a live pid so live_count counts it
        ledger.append(row)
        return True
    mod.launch = _launch


def _stub(name, **attrs):
    import types
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[name] = m
    return m


def quiet_dispatch(mod):
    """Disable side helpers that would scan GitHub, Gmail or the live Mini."""
    _stub("needs_rodney_guard", guard_pass=lambda *a, **k: None)
    _stub("pipeline_ahead", after_dispatch=lambda *a, **k: {})
    _stub("promote_next_queue", promote=lambda *a, **k: {})
    mod._run_headless_guard = lambda **kw: None
    mod.ensure_disk_headroom = lambda: True
    mod.append_load_csv = lambda *a, **k: None
    mod.write_capacity_state = lambda *a, **k: None
    mod.verify = lambda ledger, budget, launch_only=False, cap=None: budget
    mod.decide_cap = lambda: (16, {"load": 1.0, "cores": 10, "mem_free": 50.0, "swap_mb": 0.0,
                                   "swap_delta_mb": 0.0, "state": "healthy", "bp_cap": 3,
                                   "bp_state": "ok", "bp_configured": 3})
    mod.effective_headless_cap = mod.decide_cap


def dispatch_harness(queue, home):
    """dispatch_pass bound to a temp queue with every external side effect stubbed.

    Returns (mod, events, launched, real) where real holds the unstubbed verify/finish.
    """
    _stub("grok_budget", sim_blocks=lambda *a, **k: False)
    mod = load_dispatch(queue, home)
    real = {"verify": mod.verify, "finish": mod.finish, "dispatch": mod.dispatch}
    events = capture_log(mod)
    launched = []
    fake_launch(mod, launched)
    quiet_dispatch(mod)
    mod.allowed = lambda task_id, directory: True
    # Production dispatch consults claude_machine_guard.evaluate() against live load.
    # Tests must not depend on the Mini's load average (t1578u/t1579u).
    if hasattr(mod, "claude_machine_blocked"):
        mod.claude_machine_blocked = lambda entry=None: (False, "test harness")
    import types
    lint_calls = []
    mod.stage_lint = types.SimpleNamespace(lint=lambda entry, q: lint_calls.append(Path(entry).name) or [])
    mod._lint_calls = lint_calls
    return mod, events, launched, real


def spawn_sleepers(n, seconds=60):
    """Live pids for FIFO tickets and locks; caller must call kill_all(procs)."""
    return [_sp.Popen.__wrapped__(["/bin/sleep", str(seconds)]) if hasattr(_sp.Popen, "__wrapped__")
            else _REAL_POPEN(["/bin/sleep", str(seconds)]) for _ in range(n)]


def kill_all(procs):
    for p in procs:
        try:
            p.kill()
            p.wait(timeout=5)
        except Exception:
            pass


def events_named(events, name):
    return [e for e in events if e[1] == name]


def run_unit(tc, module_name, names):
    """Run named tests from an existing tools/test_*.py inside this regression.

    Plain functions are called (and a module-level FAILS list must stay empty); "Class.method"
    names run through unittest. Lets an incident regression pin an existing unit test without
    copying it.
    """
    path = TOOLS / f"{module_name}.py"
    tc.assertTrue(path.is_file(), f"missing {path}")
    spec = importlib.util.spec_from_file_location(f"{module_name}_reg", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    for name in names:
        if "." in name:
            cls, meth = name.split(".", 1)
            suite = unittest.TestSuite([getattr(mod, cls)(meth)])
            with open(os.devnull, "w") as sink:
                res = unittest.TextTestRunner(stream=sink, verbosity=0).run(suite)
            tc.assertTrue(res.wasSuccessful(), f"{module_name}.{name}: {[str(e[1])[-400:] for e in res.failures + res.errors]}")
        else:
            fails = getattr(mod, "FAILS", None)
            before = len(fails) if isinstance(fails, list) else 0
            getattr(mod, name)()
            if isinstance(fails, list):
                tc.assertEqual(fails[before:], [], f"{module_name}.{name}")
    return mod


def write_events(queue, lines):
    with (Path(queue) / "events.log").open("a") as fh:
        for ts, task, event, detail in lines:
            fh.write(f"{ts:%Y-%m-%d %H:%M:%S} ET\t{task}\t{event}\t{detail}\n")


class Base(unittest.TestCase):
    def setUp(self):
        self._old_home = os.environ.get("HOME")
        self.root, self.home, self.queue = make_env()
        # t1169u: codex_quota read the LIVE ~/.codex/sessions rate limits inside tests; point it at the temp home.
        self._old_sessions = os.environ.get("CODEX_SESSIONS_DIR")
        os.environ["CODEX_SESSIONS_DIR"] = str(self.home / ".codex" / "sessions")

    def tearDown(self):
        if self._old_home is not None:
            os.environ["HOME"] = self._old_home
        if getattr(self, "_old_sessions", None) is None:
            os.environ.pop("CODEX_SESSIONS_DIR", None)
        else:
            os.environ["CODEX_SESSIONS_DIR"] = self._old_sessions
        shutil.rmtree(self.root, ignore_errors=True)


def run():
    unittest.main(verbosity=1)
