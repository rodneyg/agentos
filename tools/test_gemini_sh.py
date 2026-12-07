#!/usr/bin/env python3
"""Regression test for gemini.sh (Nov 20 2026 3:50 PM ET).

T-1517/T-1518/T-1541/T-1542 (guard-generated gemini tickets with no ./repo or REPO_DIR) died right
after the auth probe: macOS /bin/bash 3.2 with `set -u` treats an empty "${ADD[@]}" as unbound, so
agy never ran, no gemini.log was written, and the guard re-generated the same tickets every pass.
This test runs gemini.sh end to end with a stub agy, for a task folder WITHOUT a repo and WITH one.
"""
import os, shutil, subprocess, sys, tempfile
from pathlib import Path

Q = Path(__file__).resolve().parent.parent
fails = 0

def check(ok, msg):
    global fails
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails += 1

STUB = """#!/bin/bash
# stub agy: record invocations; a pong probe must not be required
echo "$*" >> agy-invocations.log
for a in "$@"; do last="$a"; done
case "$*" in *pong*) echo pong; exit 0;; esac
printf 'STATUS: SUCCESS\\n## How we verified\\n- stub one\\n- stub two\\n' > RESULT.md
echo '{"ok":true,"args":"'"$#"'"}'
"""

def run_case(with_repo: bool):
    tmp = Path(tempfile.mkdtemp(prefix="gemsh-test-"))
    try:
        q = tmp / "q"
        (q / "tools").mkdir(parents=True)
        shutil.copy(Q / "gemini.sh", q / "gemini.sh")
        shutil.copy(Q / "tools" / "run_with_timeout.py", q / "tools" / "run_with_timeout.py")
        gq = Q / "tools" / "gemini_quota.py"
        if gq.exists():
            shutil.copy(gq, q / "tools" / "gemini_quota.py")
        (q / "cutoff_check.py").write_text("import sys\nsys.exit(0)\n")
        stub = tmp / "agy"
        stub.write_text(STUB)
        stub.chmod(0o755)
        task = tmp / "T-9999-gemini-test"
        task.mkdir()
        (task / "TASK.md").write_text("test\n")
        (task / "TIMEOUT_MIN").write_text("2\n")
        (task / "VERIFY.sh").write_text("head -1 RESULT.md | grep -qx 'STATUS: SUCCESS'\n")
        if with_repo:
            (task / "repo").mkdir()
        env = dict(os.environ, AGENT_QUEUE=str(q), AGY_BIN=str(stub))
        p = subprocess.run(["/bin/bash", str(q / "gemini.sh"), str(task)], env=env,
                           capture_output=True, text=True, timeout=120)
        label = "with repo" if with_repo else "no repo"
        check("unbound variable" not in p.stderr, f"{label}: no 'unbound variable' error ({p.stderr.strip()[-120:]})")
        check(p.returncode == 0, f"{label}: gemini.sh exit 0 (got {p.returncode})")
        check((task / "gemini.log").exists(), f"{label}: gemini.log written (agy main run happened)")
        check((task / "VERIFY_OUT.md").exists() and (task / "VERIFY_OUT.md").read_text().strip() == "PASS",
              f"{label}: VERIFY_OUT.md is PASS")
        check(not (task / "gemini-auth-probe.log").exists(), f"{label}: no per-job auth probe log")
        inv = (task / "agy-invocations.log").read_text() if (task / "agy-invocations.log").exists() else ""
        check("pong" not in inv, f"{label}: agy was not called with the pong auth probe ({inv!r})")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

run_case(with_repo=False)
run_case(with_repo=True)

def _prep_q(tmp):
    q = tmp / "q"
    (q / "tools").mkdir(parents=True)
    shutil.copy(Q / "gemini.sh", q / "gemini.sh")
    shutil.copy(Q / "tools" / "run_with_timeout.py", q / "tools" / "run_with_timeout.py")
    gq = Q / "tools" / "gemini_quota.py"
    if gq.exists():
        shutil.copy(gq, q / "tools" / "gemini_quota.py")
    (q / "cutoff_check.py").write_text("import sys\nsys.exit(0)\n")
    return q

def test_attempt_log_on_agy_failure():
    """A failing agy run must leave exit code and stderr in gemini-attempt.log (Dec 4 2026)."""
    tmp = Path(tempfile.mkdtemp(prefix="gemsh-fail-"))
    try:
        q = _prep_q(tmp)
        stub = tmp / "agy"
        stub.write_text("#!/bin/bash\necho 'agy boom: auth failed' >&2\nexit 2\n")
        stub.chmod(0o755)
        task = tmp / "T-9998-gemini-fail"
        task.mkdir()
        (task / "TASK.md").write_text("test\n")
        (task / "TIMEOUT_MIN").write_text("2\n")
        env = dict(os.environ, AGENT_QUEUE=str(q), AGY_BIN=str(stub))
        subprocess.run(["/bin/bash", str(q / "gemini.sh"), str(task)], env=env,
                       capture_output=True, text=True, timeout=120)
        logp = task / "gemini-attempt.log"
        check(logp.is_file() and logp.stat().st_size > 0, "agy failure: gemini-attempt.log written")
        text = logp.read_text(errors="replace") if logp.is_file() else ""
        check("exit=" in text, f"agy failure: attempt log has exit= ({text[:240]!r})")
        check("agy boom" in text, f"agy failure: attempt log includes stderr/log first lines ({text[:240]!r})")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

def test_attempt_log_on_missing_agy():
    """An early wrapper exit (missing agy) must still record exit and the error."""
    tmp = Path(tempfile.mkdtemp(prefix="gemsh-noagy-"))
    try:
        q = _prep_q(tmp)
        task = tmp / "T-9997-gemini-noagy"
        task.mkdir()
        (task / "TASK.md").write_text("test\n")
        env = dict(os.environ, AGENT_QUEUE=str(q), AGY_BIN=str(tmp / "no-such-agy"))
        p = subprocess.run(["/bin/bash", str(q / "gemini.sh"), str(task)], env=env,
                           capture_output=True, text=True, timeout=60)
        logp = task / "gemini-attempt.log"
        check(logp.is_file() and logp.stat().st_size > 0, "missing agy: gemini-attempt.log written")
        text = logp.read_text(errors="replace") if logp.is_file() else ""
        check("exit=2" in text, f"missing agy: attempt log records exit=2 ({text[:240]!r})")
        check("not installed" in text or "not installed" in p.stderr,
              f"missing agy: error text is in the attempt log or stderr ({text[:240]!r})")
        check(p.returncode == 2, f"missing agy: wrapper exit 2 (got {p.returncode})")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

test_attempt_log_on_agy_failure()
test_attempt_log_on_missing_agy()
print("RESULT", "PASS" if fails == 0 else f"FAIL ({fails})")
sys.exit(1 if fails else 0)
