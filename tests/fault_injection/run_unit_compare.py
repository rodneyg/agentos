#!/usr/bin/python3
"""Run existing unit tests inside an isolated sandbox copy, with and without FT_OVERLAY."""
import os, shutil, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import ftlib

TESTS = ["test_gemini_lane.py", "test_gemini_sh.py", "test_headless_guard.py", "test_launchd_modes.py",
         "test_needs_rodney_guard.py", "test_raise_alert_quiet.py", "test_pipeline_ahead.py",
         "test_pipeline_ahead_funnels.py", "test_overnight_topup.py", "test_overnight_topup_promote.py",
         "test_capacity_guardian.py", "test_watchdog_held_handoff.py", "test_grok_budget.py"]
SELF = ["attempts.py", "task_ids.py"]
real_tools = Path.home() / "agent-queue" / "tools"
label = sys.argv[1]
s = ftlib.Sandbox("unit-" + label, generators=True).build()
tools = s.q / "tools"
env = s.env()
try:
    for t in TESTS:
        src = real_tools / t
        txt = src.read_text().replace("~/agent-queue", str(s.q))
        (tools / t).write_text(txt)
    for t in TESTS + [f"{x} --self-test" for x in SELF]:
        args = ["/usr/bin/python3", *t.split()]
        try:
            p = subprocess.run(args, cwd=tools, env=env, capture_output=True, text=True, timeout=300)
            rc, out = p.returncode, (p.stdout + p.stderr).strip().splitlines()
        except subprocess.TimeoutExpired:
            rc, out = "TIMEOUT", []
        print(f"{label}\t{t}\t{'PASS' if rc == 0 else 'FAIL rc=' + str(rc)}\t{(out[-1] if out else '')[:160]}", flush=True)
finally:
    s.cleanup()
