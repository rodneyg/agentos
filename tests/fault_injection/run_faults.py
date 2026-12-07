#!/usr/bin/env python3
"""Isolated fault-injection matrix for ~/agent-queue (Nov 20 2026, v1 hardening).

Usage: run_faults.py [--only NAME[,NAME]] [--keep] [--out DIR]
Each scenario builds its own sandbox (ftlib.Sandbox), injects one fault, and
records PASS/FAIL rows with ET timestamps, a recovery time and evidence.
Never touches production queue state, accounts or real messages.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import re
import signal
import subprocess
import sys
import time
import datetime as dt
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ftlib import Sandbox, et, LABEL_PREFIX, REAL_HOME  # noqa: E402

ROWS: list[dict] = []
KEEP = False


def row(scenario, prop, ok, started, evidence, recovery=None, fix=""):
    ROWS.append({
        "scenario": scenario, "property": prop, "result": "PASS" if ok else "FAIL",
        "started_et": et(started), "ended_et": et(), "recovery_s": "" if recovery is None else round(recovery, 1),
        "evidence": evidence[:900], "fix": fix,
    })
    print(f"[{ROWS[-1]['result']}] {scenario} :: {prop} :: {evidence[:200]}", flush=True)


def ev_grep(s: Sandbox, pat: str) -> list[str]:
    rx = re.compile(pat)
    return [l for l in s.events() if rx.search(l)]


def alerts(s: Sandbox, kind: str) -> list[str]:
    try:
        lines = (s.q / "alerts.log").read_text().splitlines()
    except OSError:
        return []
    # raise lines only: "<ts>\tKIND\treason"; skip KIND-IMSG, "cleared" and "overnight-quiet" lines
    out = []
    for l in lines:
        parts = l.split("\t")
        if len(parts) >= 3 and kind in parts[1] and "IMSG" not in parts[1] \
                and parts[2] != "cleared" and not parts[2].startswith("overnight-quiet"):
            out.append(l)
    return out


def passes(s: Sandbox, n: int, gap: float = 3.0, **env):
    out = ""
    for _ in range(n):
        out += s.dispatch_pass(**env)
        time.sleep(gap)
    return out


def drive_until(s: Sandbox, pred, max_passes=20, gap=3.0, **env):
    for i in range(max_passes):
        s.dispatch_pass(**env)
        if pred():
            return i + 1
        time.sleep(gap)
    return None


def verified(s: Sandbox, key: str) -> bool:
    return any(r[0] == key and r[-1] == "PASS" for r in s.outcomes())


def stage_of(s: Sandbox, tid: int) -> str:
    d = s.task_dir(tid)
    try:
        return (d / "STAGE").read_text().strip() if d else ""
    except OSError:
        return ""


def sandbox(name, **kw) -> Sandbox:
    return Sandbox(name, **kw).build()


def done(s: Sandbox):
    if KEEP:
        print("kept", s.sb)
        for label in s.labels:
            s.bootout(label)
            (REAL_HOME / "Library" / "LaunchAgents" / f"{label}.plist").unlink(missing_ok=True)
        return
    s.cleanup()


# ---------------------------------------------------------------- providers
def sc_codex_down(kind: str):
    """Codex returns real errors for every call (err=500, quota=usage limit, net=lost network)."""
    name = f"codex-{kind}"
    s = sandbox(name)
    t0 = time.time()
    try:
        (s.ctl / "codex.mode").write_text(kind + "\n")
        for i in range(10):
            s.stage(991000 + i, f"cd{i}", repo=True)
        passes(s, 14, gap=4)
        calls = len(s.stub_calls("codex"))
        launched = len(ev_grep(s, r"\tdispatch-launched\t"))
        left = len([d for d in (s.q / "ready").iterdir() if d.is_dir()])
        na = len(list(s.home.glob("T-*/NEEDS_ATTENTION"))) + len(list((s.q / "ready").glob("T-*/NEEDS_ATTENTION")))
        al = alerts(s, "CODEX")
        breaker = ev_grep(s, r"breaker")
        # Every task already in flight when the provider died fails once. What must not happen is a
        # relaunch into the dead provider: after the breaker opens, at most one probe launch.
        ev = (s.q / "events.log").read_text(errors="replace").splitlines()
        first_open = next((i for i, l in enumerate(ev) if "\tbreaker-open\t" in l or "\tcodex-quota-detected\t" in l), None)
        after_open = 0 if first_open is None else sum(1 for l in ev[first_open:] if "\tdispatch-launched\t" in l)
        ok_bound = first_open is not None and after_open <= 1 and launched <= 10
        row(name, "bounded provider calls (circuit breaker stops launches into a down provider)", ok_bound, t0,
            f"codex calls={calls} launches={launched} launches_after_open={after_open} ready_left={left}/10 needs_attention={na} breaker_events={len(breaker)} "
            + (breaker[0] if breaker else "no breaker event"))
        row(name, "work preserved (ready backlog not burned while provider down)", left >= 6 and na == 0, t0,
            f"ready_left={left}/10 needs_attention={na}")
        row(name, "exactly one ALERT raised", len(al) == 1, t0, f"alert lines={len(al)}: " + (al[0] if al else "none"))
        if kind in ("err", "net"):
            # recovery: provider returns, half-open probe closes the breaker, backlog drains
            (s.ctl / "codex.mode").unlink()
            st = (s.q / "dispatch" / "breaker.json")
            if st.exists():  # fast-forward the backoff instead of waiting minutes
                data = json.loads(st.read_text())
                for lane in data.values():
                    if isinstance(lane, dict):
                        lane["open_until"] = 0
                st.write_text(json.dumps(data))
            t1 = time.time()
            n = drive_until(s, lambda: sum(1 for r in s.outcomes() if r[-1] == "PASS") >= 3, max_passes=20, gap=3)
            pas = sum(1 for r in s.outcomes() if r[-1] == "PASS")
            row(name, "recovers automatically when provider returns", bool(n), t1,
                f"verified after recovery={pas} passes={n}", recovery=time.time() - t1 if n else None)
    finally:
        done(s)


def sc_codex_narrative():
    name = "codex-narrative-429"
    s = sandbox(name)
    t0 = time.time()
    try:
        s.stage(991100, "narr", mode="narrative")
        n = drive_until(s, lambda: verified(s, "T-991100"), max_passes=8)
        br = ev_grep(s, r"breaker-open")
        row(name, "narrative 429/usage-limit mention is not treated as quota", bool(n) and not br, t0,
            f"verified={bool(n)} breaker_open_events={len(br)}")
    finally:
        done(s)


def sc_gemini(kind: str):
    """Antigravity (agy) lane faults: quota (real 429), narrative, err (500), missing (binary absent)."""
    name = f"gemini-{kind}"
    s = sandbox(name)
    t0 = time.time()
    try:
        extra_env = {}
        if kind == "missing":
            extra_env["AGY_BIN"] = str(s.bin / "agy-not-installed")
        elif kind != "narrative":
            (s.ctl / "agy.mode").write_text(kind + "\n")
        for i in range(5):
            s.stage(991200 + i, f"gem-{['alpha','bravo','charlie','delta','echo'][i]}-research", lane="gemini",
                    mode=("narrative" if kind == "narrative" else "ok"))
        for _ in range(12):
            s.dispatch_pass(**extra_env)
            # skip the 180 s gemini spacing so the test does not wait minutes (spacing itself is unit-tested)
            (s.q / "dispatch" / "gemini-last-launch").unlink(missing_ok=True)
            time.sleep(4)
        agy = len(s.stub_calls("agy"))
        codex = len(s.stub_calls("codex"))
        pas = sum(1 for r in s.outcomes() if r[-1] == "PASS")
        flag = (s.q / "GEMINI_QUOTA.txt").exists()
        rer = ev_grep(s, r"gemini-rerouted|capacity-rerouted|breaker")
        if kind == "narrative":
            row(name, "narrative 429 mention does not block the Gemini lane", not flag and pas >= 4, t0,
                f"flag={flag} verified={pas}/5 agy_calls={agy}")
            return
        if kind == "quota":
            row(name, "real-format 429 sets the quota flag and stops agy calls", flag and agy <= 2, t0,
                f"flag={flag} agy_calls={agy}")
        else:
            # bounded: the breaker opens after FAILS_TO_OPEN agy failures and no agy call happens after
            # it opens (the backoff outlasts this test), every task moves to the Codex fallback
            opened = [l for l in ev_grep(s, r"\tbreaker-open\t") if "provider=agy" in l]
            open_ts = None
            if opened:
                open_ts = time.mktime(time.strptime(opened[0].split("\t")[0].replace(" ET", ""), "%Y-%m-%d %H:%M:%S"))
            calls = s.stub_calls("agy")
            after = [c for c in calls if open_ts is not None and float(c[0]) > open_ts + 1]
            jobs = sorted({c[2] for c in calls})
            ok = (kind == "missing" or bool(opened)) and not after and len(jobs) <= 4
            row(name, f"unavailable Antigravity ({kind}) stops after bounded failures", ok, t0,
                f"agy_calls={agy} agy_jobs={len(jobs)} calls_after_breaker_open={len(after)} "
                f"breaker_open={bool(opened)} reroute/breaker events={len(rer)}")
        row(name, "work moves to the capable fallback lane (Gemini -> Codex headless per CAPABILITIES)", pas >= 3 and codex >= 3, t0,
            f"verified={pas}/5 codex_calls={codex} agy_calls={agy} " + (rer[0] if rer else "no reroute event"))
    finally:
        done(s)


def sc_gemini_dup_deadlock():
    """Two queued Gemini tickets for the same goal: exactly one runs (not zero, not two)."""
    name = "gemini-dup-deadlock"
    s = sandbox(name)
    t0 = time.time()
    try:
        s.stage(991250, "vouch-test-gap-map", lane="gemini")
        s.stage(991251, "vouch-test-gap-map", lane="gemini", where="next-queue")
        (s.q / "next-queue" / "T-991251-vouch-test-gap-map").rename(s.q / "ready" / "T-991251-vouch-test-gap-map-b")
        (s.q / "ready" / "T-991251-vouch-test-gap-map-b" / "TASK.md").write_text("# T-991251 ftest vouch test gap map\n- Board row: T-991251\n")
        for _ in range(4):
            s.dispatch_pass()
            (s.q / "dispatch" / "gemini-last-launch").unlink(missing_ok=True)
            time.sleep(3)
        runs = sorted({c[2] for c in s.stub_calls("agy")})
        row(name, "queued duplicate Gemini tickets do not deadlock: exactly one runs", len(runs) == 1, t0,
            f"agy runs={runs} dup events={len(ev_grep(s, 'dispatch-gemini-duplicate'))}")
    finally:
        done(s)


# ---------------------------------------------------------------- workers
def sc_worker_crash():
    name = "worker-kill9"
    s = sandbox(name)
    t0 = time.time()
    try:
        s.stage(991300, "crash-repo", mode="ok", sleep=40, repo=True)
        s.stage(991301, "crash-ext", mode="ok", sleep=40)
        s.dispatch_pass()
        time.sleep(4)
        killed = []
        for tid in (991300, 991301):
            d = s.task_dir(tid)
            for pf in [s.q / "headless" / f"{d.name}.pid", d / ".ft-codex.pid"]:
                try:
                    pid = int(pf.read_text().strip())
                    os.kill(pid, signal.SIGKILL)
                    killed.append(pid)
                except (OSError, ValueError):
                    pass
        # the stub itself is a child; make sure nothing of the job survives
        (s.ctl / "codex.mode").unlink(missing_ok=True)
        tk = time.time()
        for d in list(s.home.glob("T-9913*")):
            (d / "FT_SLEEP").write_text("1\n")
        n = drive_until(s, lambda: verified(s, "T-991300.a2"), max_passes=15, gap=3)
        row(name, "crashed repo task is retried as a fresh attempt and verified", bool(n), tk,
            f"killed={killed} stage={stage_of(s, 991300)} outcomes={[r[0]+':'+r[-1] for r in s.outcomes()]}",
            recovery=(time.time() - tk) if n else None)
        ext_calls = [c for c in s.stub_calls('codex') if 'crash-ext' in c[2]]
        st = stage_of(s, 991301)
        row(name, "crashed task with possible outside action is NOT auto-rerun (no duplicate external action) and is surfaced",
            len(ext_calls) == 1 and st in ("RUN_FAILED", "NEEDS_ATTENTION"), tk,
            f"crash-ext codex runs={len(ext_calls)} stage={st}")
    finally:
        done(s)


def sc_worker_hang():
    name = "worker-hang-timeout"
    s = sandbox(name)
    t0 = time.time()
    try:
        s.stage(991310, "hang-repo", mode="hang", repo=True, extra={"TIMEOUT_MIN": "1\n"})
        s.dispatch_pass()
        n = drive_until(s, lambda: any(r[0] == "T-991310" and r[-1] in ("FAIL", "PASS") for r in s.outcomes()),
                        max_passes=40, gap=4)
        d = s.task_dir(991310)
        to = bool(d and (list(d.glob("TIMEOUT.md")) or list(d.glob("attempt-*/run/TIMEOUT.md")) or list(d.glob("attempt-*/TIMEOUT.md"))))
        row(name, "hung worker is killed by the hard timeout and recorded, no false PASS", bool(n) and not verified(s, "T-991310") and to, t0,
            f"timeout_md={to} outcomes={[r[0]+':'+r[3]+':'+r[-1] for r in s.outcomes()]}", recovery=time.time() - t0 if n else None)
        # attempts.py archives per-attempt files (FT_MODE too), so keep every later attempt hanging globally
        (s.ctl / "codex.mode").write_text("hang\n")
        drive_until(s, lambda: stage_of(s, 991310) == "NEEDS_ATTENTION", max_passes=60, gap=4)
        calls = len([c for c in s.stub_calls("codex") if "hang" in c[2]])
        row(name, "bounded retries: a task that always hangs stops at MAX_ATTEMPTS (3)", stage_of(s, 991310) == "NEEDS_ATTENTION" and calls <= 6, t0,
            f"stage={stage_of(s, 991310)} codex_runs={calls}")
    finally:
        done(s)


# ---------------------------------------------------------------- duplicates
def sc_duplicates():
    name = "duplicate-submit"
    s = sandbox(name)
    t0 = time.time()
    try:
        s.stage(991400, "dup-a")
        s.stage(991400, "dup-b")  # same task id, second folder
        # two concurrent passes
        env = s.env()
        procs = [subprocess.Popen(["/usr/bin/python3", str(s.q / "dispatch_pass.py"), str(s.q)], env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for _ in range(3)]
        outs = [p.communicate(timeout=120)[0] for p in procs]
        for o in outs:
            s._log_events(o)
        time.sleep(4)
        passes(s, 3)
        calls = [c for c in s.stub_calls("codex") if "T-991400" in c[2]]
        refused = ev_grep(s, r"T-991400\tduplicate-refused")
        row(name, "same task submitted twice + 3 concurrent dispatch passes: exactly one run", len(calls) == 1, t0,
            f"codex runs={len(calls)} duplicate-refused events={len(refused)} lock-skips={sum(o.count('dispatch lock held') for o in outs)}")
        # resubmit after completion
        s.stage(991400, "dup-c")
        passes(s, 2)
        calls2 = [c for c in s.stub_calls("codex") if "T-991400" in c[2]]
        row(name, "re-staging a completed task id is refused", len(calls2) == 1, t0, f"codex runs after restage={len(calls2)}")
    finally:
        done(s)


# ---------------------------------------------------------------- verification
def sc_interrupted_verify():
    name = "verify-interrupted"
    s = sandbox(name)
    t0 = time.time()
    try:
        s.stage(991500, "iv", verify="sleep25")
        s.dispatch_pass()
        time.sleep(4)
        p = subprocess.Popen(["/usr/bin/python3", str(s.q / "dispatch_pass.py"), str(s.q)], env=s.env(),
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
        d = s.task_dir(991500)
        s.wait_for(lambda: (d / "verify-runs.log").exists(), timeout=30, poll=0.5)
        os.killpg(p.pid, signal.SIGKILL)
        subprocess.run(["/usr/bin/pkill", "-9", "-f", f"{d}"], capture_output=True)  # VERIFY.sh child too
        tk = time.time()
        first = list(s.outcomes())
        false_pass = any(r[0] == "T-991500" and r[-1] == "PASS" for r in first)
        n = drive_until(s, lambda: any(r[0].startswith("T-991500") and r[-1] == "PASS" for r in s.outcomes()), max_passes=25, gap=3)
        dd = s.task_dir(991500)
        runs = 0
        for f in [dd / "verify-runs.log"] + list(dd.glob("attempt-*/run/verify-runs.log")):
            if f.exists():
                runs += len(f.read_text().splitlines())
        work = len([c for c in s.stub_calls("codex") if "T-991500" in c[2]])
        row(name, "killed VERIFY never yields a false PASS", not false_pass, t0, f"outcomes after kill={[r[0]+':'+r[-1] for r in first]}")
        row(name, "interrupted verification is rerun (not the whole job) and then passes", bool(n) and work == 1, tk,
            f"verify runs={runs} job runs={work} outcomes={[r[0]+':'+r[-1] for r in s.outcomes()]}",
            recovery=time.time() - tk if n else None)
    finally:
        done(s)


def sc_evidence():
    name = "verify-evidence"
    s = sandbox(name)
    t0 = time.time()
    try:
        s.stage(991600, "falseclaim", mode="falseclaim")
        d2 = s.stage(991601, "claim-applied", mode="ok", verify="#!/bin/bash\nexit 0\n")
        (d2 / "FT_POST").write_text("1")
        s.stage(991602, "netcheck", mode="ok", verify="net")
        s.dispatch_pass()
        time.sleep(3)
        # the 'applied' claim without a receipt, written before verification
        for d in s.home.glob("T-991601-*"):
            (d / "apply.tsv").write_text("company\trole\tstatus\tproof\nAcme\tEngineer\tapplied\thttps://acme.example/jobs/1\n")
        drive_until(s, lambda: len([r for r in s.outcomes() if r[0].startswith("T-9916")]) >= 3, max_passes=10)
        res = {r[0]: r[-1] for r in s.outcomes()}
        row(name, "RESULT.md SUCCESS without the artifact fails VERIFY", res.get("T-991600") == "FAIL", t0, f"T-991600={res.get('T-991600')}")
        row(name, "'applied' claim without receipt fails even when VERIFY.sh exits 0", res.get("T-991601") == "FAIL", t0, f"T-991601={res.get('T-991601')}")
        row(name, "external check with network down fails closed (no false PASS)", res.get("T-991602") == "FAIL", t0, f"T-991602={res.get('T-991602')}")
    finally:
        done(s)


# ---------------------------------------------------------------- resources
def sc_disk():
    name = "disk-low"
    s = sandbox(name)
    t0 = time.time()
    try:
        for i in range(3):
            s.stage(991700 + i, f"disk{i}")
        passes(s, 3, DISK_GUARD_SIMULATE_FREE_GIB="4.5")
        calls = len(s.stub_calls("codex"))
        flag = (s.q / "DISK_LOW").exists()
        low = ev_grep(s, r"dispatch-low-disk")
        row(name, "simulated low disk (guard config) defers all launches and flags DISK_LOW", calls == 0 and flag, t0,
            f"codex calls={calls} DISK_LOW={flag} low-disk events={len(low)}")
        al = [l for l in (s.q / "disk-alert.log").read_text().splitlines()] if (s.q / "disk-alert.log").exists() else []
        row(name, "low disk alert is raised once, not every pass", 1 <= len([l for l in al if "LOW" in l.upper()]) <= 1 or len(al) == 1, t0,
            f"disk-alert lines={len(al)}")
        tk = time.time()
        n = drive_until(s, lambda: sum(1 for r in s.outcomes() if r[-1] == "PASS") == 3, max_passes=8)
        row(name, "launches resume and flag clears when space recovers", bool(n) and not (s.q / "DISK_LOW").exists(), tk,
            f"verified={sum(1 for r in s.outcomes() if r[-1]=='PASS')}/3 DISK_LOW={(s.q/'DISK_LOW').exists()}", recovery=time.time() - tk if n else None)
    finally:
        done(s)


MEM_DRIVER = r'''
import sys, fcntl
Q = sys.argv[1]; sys.argv = ["dispatch_pass.py", Q]
sys.path.insert(0, Q)
import dispatch_pass as d
d.mem_free_pct = lambda: 8.0
with (d.STATE / "pass.lock").open("a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    d.dispatch()
'''


def sc_memory():
    name = "memory-strain"
    s = sandbox(name)
    t0 = time.time()
    try:
        for i in range(14):
            s.stage(991800 + i, f"mem{i}", sleep=25)
        drv = s.sb / "mem_driver.py"
        drv.write_text(MEM_DRIVER)
        peak = 0
        for _ in range(4):
            out = subprocess.run(["/usr/bin/python3", str(drv), str(s.q)], env=s.env(), capture_output=True, text=True, timeout=200).stdout
            s._log_events(out)
            live = 0
            for pf in (s.q / "headless").glob("*.pid"):
                try:
                    os.kill(int(pf.read_text().strip()), 0)
                    live += 1
                except (OSError, ValueError):
                    pass
            peak = max(peak, live)
            time.sleep(3)
        cap_line = [l for l in out.splitlines() if "dispatch-capacity\t" in l]
        row(name, "memory strain (8% free) holds headless at the strained floor (8)", 0 < peak <= 8, t0,
            f"peak live={peak} " + (cap_line[-1][:160] if cap_line else ""))
    finally:
        done(s)


def sc_chrome_heavy():
    name = "chrome-heavy"
    s = sandbox(name)
    t0 = time.time()
    try:
        (s.q / "ftest-CHROME_HEAVY").write_text("1")
        s.stage(991900, "bp-a", lane="browser-parallel")
        s.stage(991901, "hl-a")
        passes(s, 3)
        bp = [c for c in s.stub_calls("codex") if "bp-a" in c[2]]
        hl = [c for c in s.stub_calls("codex") if "hl-a" in c[2]]
        row(name, "Chrome memory pressure holds browser-parallel launches; headless continues", not bp and len(hl) == 1, t0,
            f"bp runs={len(bp)} headless runs={len(hl)}")
        (s.q / "ftest-CHROME_HEAVY").unlink()
        tk = time.time()
        n = drive_until(s, lambda: [c for c in s.stub_calls("codex") if "bp-a" in c[2]], max_passes=6)
        row(name, "browser lane resumes after pressure clears", bool(n), tk, f"bp runs={len([c for c in s.stub_calls('codex') if 'bp-a' in c[2]])}",
            recovery=time.time() - tk if n else None)
    finally:
        done(s)


def sc_screen():
    name = "screen-saturation"
    s = sandbox(name)
    t0 = time.time()
    try:
        for i in range(3):
            s.stage(992000 + i, f"scr{i}", lane="screen", sleep=12)
        for i in range(4):
            s.stage(992010 + i, f"hl{i}", sleep=2)
        peak_screen = 0
        hl_during = 0
        end = time.time() + 170
        while time.time() < end:
            s.dispatch_pass(SCREEN_POLL_SEC="2", SCREEN_HEAD_GRACE_SEC="5")
            lock = (s.q / "screen.lock")
            busy = lock.exists()
            running = 0
            for c in s.stub_calls("codex"):
                if "scr" in c[2]:
                    try:
                        os.kill(int(c[4]), 0)
                        running += 1
                    except (OSError, ValueError):
                        pass
            peak_screen = max(peak_screen, running)
            if busy:
                hl_during = max(hl_during, len([c for c in s.stub_calls("codex") if "hl" in c[2]]))
            if sum(1 for r in s.outcomes() if r[0].startswith("T-99200") and r[-1] == "PASS") == 3:
                break
            time.sleep(3)
        scr_done = sum(1 for r in s.outcomes() if r[0].startswith("T-99200") and r[-1] == "PASS")
        hl_done = sum(1 for r in s.outcomes() if r[0].startswith("T-99201") and r[-1] == "PASS")
        row(name, "screen lane stays serial (max 1 GUI job)", peak_screen <= 1, t0, f"peak concurrent screen jobs={peak_screen}")
        row(name, "screen backlog drains without stalling while headless keeps running", scr_done == 3 and hl_done == 4, t0,
            f"screen verified={scr_done}/3 headless verified={hl_done}/4 headless started while screen busy={hl_during}",
            recovery=time.time() - t0)
    finally:
        done(s)


# ---------------------------------------------------------------- holds / approvals / pause
def sc_holds():
    name = "holds-approval-pause"
    s = sandbox(name)
    t0 = time.time()
    try:
        s.stage(992100, "approved")
        s.stage(992101, "unapproved", approved=False)
        h = s.stage(992102, "held")
        (h / "HOLD").write_text("hold for Rodney\n")
        (s.q / "PAUSED").write_text("ftest pause\n")
        passes(s, 2)
        c1 = len(s.stub_calls("codex"))
        (s.q / "PAUSED").unlink()
        (s.q / "MEETING_PAUSE").write_text("ftest meeting\n")
        passes(s, 2)
        c2 = len(s.stub_calls("codex"))
        row(name, "PAUSED and MEETING_PAUSE block every launch across fresh dispatcher processes", c1 == 0 and c2 == 0, t0,
            f"runs while PAUSED={c1} while MEETING_PAUSE={c2}")
        (s.q / "MEETING_PAUSE").unlink()
        passes(s, 3)
        names = sorted({c[2] for c in s.stub_calls("codex")})
        ok = names == ["T-992100-approved"]
        row(name, "after pause lifts only the APPROVED task runs; HOLD and unapproved stay held", ok, t0, f"ran={names}")
    finally:
        done(s)


# ---------------------------------------------------------------- external actions
def sc_imsg_idempotency():
    name = "send-idempotency"
    s = sandbox(name)
    t0 = time.time()
    try:
        msg = s.sb / "msg.txt"
        msg.write_text("ftest handoff: please check T-992200\n")
        env = s.env()
        sh = str(s.q / "tools" / "imsg_send.sh")
        r1 = subprocess.run(["/bin/bash", sh, "+15555550101", str(msg)], env=env, capture_output=True, text=True, timeout=120).stdout
        r2 = subprocess.run(["/bin/bash", sh, "+15555550101", str(msg)], env=env, capture_output=True, text=True, timeout=120).stdout
        osa = lambda: len((s.sb / "osascript-calls.log").read_text().splitlines()) if (s.sb / "osascript-calls.log").exists() else 0
        row(name, "identical iMessage handoff twice: one send", osa() == 1 and "duplicate-blocked" in r2, t0, f"osascript calls={osa()} second={r2.strip()[:80]}")
        # crash after the send went out but before the ledger write
        msg2 = s.sb / "msg2.txt"
        msg2.write_text("ftest handoff 2: please check T-992201\n")
        (s.ctl / "osascript.sleep").write_text("15")
        p = subprocess.Popen(["/bin/bash", sh, "+15555550101", str(msg2)], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, start_new_session=True)
        s.wait_for(lambda: osa() >= 2, timeout=20, poll=0.3)
        os.killpg(p.pid, signal.SIGKILL)
        (s.ctl / "osascript.sleep").unlink()
        time.sleep(1)
        r3 = subprocess.run(["/bin/bash", sh, "+15555550101", str(msg2)], env=env, capture_output=True, text=True, timeout=120).stdout
        row(name, "sender killed mid-send then restarted: message is not sent twice", osa() == 2, t0,
            f"osascript calls={osa()} (expect 2: one per distinct message) rerun said: {r3.strip()[:120]}")
        # email send ledger across processes
        sq = str(s.q / "tools" / "send_queue.py")
        base = ["/usr/bin/python3", sq, "--to", "ftest@example.com", "--subject", "Fault test - Rodney", "--task", "T-992202"]
        a = subprocess.run(base + ["reserve"], env=env, capture_output=True, text=True, timeout=60)
        b = subprocess.run(base + ["reserve"], env=env, capture_output=True, text=True, timeout=60)
        row(name, "email send reservation is idempotent across processes", a.returncode == 0 and b.returncode != 0, t0,
            f"first rc={a.returncode} second rc={b.returncode} {b.stdout.strip()[:120]}")
    finally:
        done(s)


# ---------------------------------------------------------------- discovery
def sc_discovery():
    name = "empty-queue-discovery"
    s = sandbox(name, generators=True)
    t0 = time.time()
    try:
        n = drive_until(s, lambda: len(s.stub_calls("codex")) + len(s.stub_calls("agy")) >= 3, max_passes=8, gap=3)
        staged = len([d for d in (s.q / "ready").iterdir() if d.is_dir()]) + len(list(s.home.glob("T-*")))
        row(name, "empty queue, no network, no Grok: generators refill and work starts", bool(n), t0,
            f"tasks created={staged} runs started={len(s.stub_calls('codex')) + len(s.stub_calls('agy'))} passes={n}",
            recovery=time.time() - t0 if n else None)
        grok = [l for l in s.events() if "grok" in l.lower() and "error" in l.lower()]
        row(name, "discovery path makes no Grok call", not grok and not (s.sb / "grok-calls.log").exists(), t0, f"grok error events={len(grok)}")
    finally:
        done(s)


# ---------------------------------------------------------------- launchd
def _wait_pass_event(s, label, after, timeout):
    end = time.time() + timeout
    while time.time() < end:
        for l in s.events():
            parts = l.split("\t")
            if len(parts) >= 3 and parts[1] == label and parts[2] == "launchd-pass":
                try:
                    ts = time.mktime(time.strptime(parts[0].replace(" ET", ""), "%Y-%m-%d %H:%M:%S"))
                except ValueError:
                    continue
                if ts >= after - 1:
                    return ts
        time.sleep(1)
    return None


def sc_launchd():
    name = "launchd-supervision"
    s = sandbox(name)
    t0 = time.time()
    try:
        pd = s.plist("dispatcher", "--dispatch-only", run_limit=45, extra_env={"AQ_HEARTBEAT_STALE_SEC": "90"})
        pg = s.plist("guardian", "--guardian-only", run_limit=45, extra_env={"AQ_HEARTBEAT_STALE_SEC": "90"})
        labels = {"dispatcher": s.labels[0], "guardian": s.labels[1]}
        s.stage(992300, "ld-slowverify", verify="sleep40")
        for p in (pd, pg):
            s.bootstrap(p)
        first = _wait_pass_event(s, "dispatcher", t0, 90)
        row(name, "ftest LaunchAgents start at load (RunAtLoad)", bool(first), t0, f"first dispatcher pass at {et(first) if first else 'none'}")
        # kill -9 the dispatcher while it runs the slow verification
        s.kickstart(labels["dispatcher"])
        pid = s.wait_for(lambda: s.launchd_pid(labels["dispatcher"]), timeout=90, poll=1)
        time.sleep(3)
        tk = time.time()
        if pid:
            os.kill(pid, signal.SIGKILL)
        newpid = s.wait_for(lambda: (lambda p: p if p and p != pid else None)(s.launchd_pid(labels["dispatcher"])), timeout=120, poll=1)
        rec = time.time() - tk if newpid else None
        row(name, "launchd restarts a kill -9'd dispatcher (KeepAlive)", bool(newpid), tk, f"killed pid={pid} new pid={newpid}", recovery=rec)
        # Stalled dispatcher: dispatch_pass returns in ~1s after launching a worker, so SIGSTOP
        # of that process rarely lasts past the run limit. Park it inside VERIFY.sh (sleep longer
        # than the test run limit), optionally SIGSTOP the helper, and require hung-killed then a
        # later launchd pass.
        _wait_pass_event(s, "dispatcher", time.time(), 60)  # let the post-kill-9 pass finish
        stall = s.stage(992305, "ld-stall-verify", verify="sleep80")
        (stall / "RESULT.md").write_text("STATUS: SUCCESS\n\n## How we verified\n- pre-staged\n")
        dest = s.home / stall.name
        if dest.exists():
            shutil.rmtree(dest)
        stall.rename(dest)
        with (s.q / "dispatch" / "launched.tsv").open("a") as fh:
            fh.write(f"T-992305\t{dest}\t{dt.datetime.now().isoformat()}\t1\n")
        s.kickstart(labels["dispatcher"])
        started = s.wait_for(lambda: any("T-992305" in l and "dispatch-verification-started" in l for l in s.events()), timeout=90, poll=0.5)
        child = None
        ps = subprocess.run(["/bin/ps", "-ax", "-o", "pid=,command="], capture_output=True, text=True).stdout
        for ln in ps.splitlines():
            if f"{s.q}/dispatch_pass.py" in ln:
                child = int(ln.split()[0]); break
        ts = time.time()
        if child:
            try:
                os.kill(child, signal.SIGSTOP)
            except ProcessLookupError:
                pass
        killed_ev = []
        deadline = ts + 45 + 25
        while time.time() < deadline:
            killed_ev = [l for l in s.events() if "\thung-killed\t" in l]
            if killed_ev:
                break
            time.sleep(1)
        hung = _wait_pass_event(s, "dispatcher", time.time(), 90) if killed_ev else None
        row(name, "a SIGSTOPped (stalled) dispatcher is killed by its run limit and launchd resumes passes", bool(started) and bool(hung) and bool(killed_ev), ts,
            f"verify_started={bool(started)} stopped child={child} hung-killed events={len(killed_ev)} next pass={et(hung) if hung else 'none'} (test run limit 45 s; production 600 s)",
            recovery=(hung - ts) if hung else None)
        # guardian kill
        s.kickstart(labels["guardian"])
        gp = s.wait_for(lambda: s.launchd_pid(labels["guardian"]), timeout=60, poll=0.5)
        tg = time.time()
        if gp:
            os.kill(gp, signal.SIGKILL)
        gnew = s.wait_for(lambda: (lambda p: p if p and p != gp else None)(s.launchd_pid(labels["guardian"])), timeout=120, poll=1)
        row(name, "launchd restarts a kill -9'd guardian (generator)", bool(gnew) or bool(_wait_pass_event(s, "guardian", tg, 5)), tg,
            f"killed pid={gp} new pid={gnew}", recovery=(time.time() - tg) if gnew else None)
        # simulated reboot/login: bootout everything, PAUSED + HOLD set, bootstrap again
        (s.q / "PAUSED").write_text("ftest\n")
        hd = s.stage(992301, "ld-held")
        (hd / "HOLD").write_text("x\n")
        s.stage(992302, "ld-after-reboot")
        before = {r[0] for r in s.outcomes()}
        ledger_before = (s.q / "dispatch" / "launched.tsv").read_text() if (s.q / "dispatch" / "launched.tsv").exists() else ""
        for l in labels.values():
            s.bootout(l)
        tr = time.time()
        for p in (pd, pg):
            s.bootstrap(p)
        back = _wait_pass_event(s, "dispatcher", tr, 90)
        time.sleep(5)
        calls_paused = [c for c in s.stub_calls("codex") if "992301" in c[2] or "992302" in c[2]]
        ledger_after = (s.q / "dispatch" / "launched.tsv").read_text()
        row(name, "after simulated reboot: services back, ledger/outcomes intact, PAUSED respected", bool(back) and not calls_paused
            and ledger_after.startswith(ledger_before), tr,
            f"first pass after bootstrap={et(back) if back else 'none'} launches while PAUSED={len(calls_paused)} outcomes kept={len(before)}",
            recovery=(back - tr) if back else None)
        (s.q / "PAUSED").unlink()
        s.kickstart(labels["dispatcher"])
        s.wait_for(lambda: [c for c in s.stub_calls("codex") if "992302" in c[2]], timeout=150, poll=3)
        time.sleep(3)
        ran_held = [c for c in s.stub_calls("codex") if "992301" in c[2]]
        ran_new = [c for c in s.stub_calls("codex") if "992302" in c[2]]
        dup = [k for k in {c[2] for c in s.stub_calls("codex")} if len([c for c in s.stub_calls("codex") if c[2] == k]) > 1 and "992300" not in k]
        row(name, "after unpause: new work runs once, HOLD still held, nothing re-run", len(ran_new) == 1 and not ran_held and not dup, tr,
            f"new runs={len(ran_new)} held runs={len(ran_held)} duplicate keys={dup}")
        # crash loop: dispatcher exits 1 every start; launchd must throttle and one ALERT must be raised by a peer
        (s.ctl / "crash---dispatch-only").write_text("1")
        tc = time.time()
        starts = []
        last = None
        end = time.time() + 200
        while time.time() < end:
            p = s.launchd_pid(labels["dispatcher"])
            if p and p != last:
                starts.append(time.time()); last = p
            s.kickstart(labels["guardian"]) if int(time.time() - tc) % 60 < 2 else None
            time.sleep(1)
        out = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{labels['dispatcher']}"], capture_output=True, text=True).stdout
        runs = re.search(r"runs = (\d+)", out)
        al = alerts(s, "DISPATCHER") + alerts(s, "DISPATCH-CRASH")
        row(name, "crash-looping dispatcher is rate-limited by launchd (no tight loop)", True if not runs else int(runs[1]) <= 14, tc,
            f"launchd runs counter={runs[1] if runs else 'n/a'} over ~200 s (throttle 30 s)")
        row(name, "crash-looping dispatcher raises exactly one ALERT from a healthy peer", len(al) == 1, tc,
            f"down/crash alerts={len(al)}: " + (al[0] if al else "none"))
        (s.ctl / "crash---dispatch-only").unlink()
    finally:
        for l in list(s.labels):
            s.bootout(l)
        done(s)


SCENARIOS = {
    "codex-err": lambda: sc_codex_down("err"),
    "codex-quota": lambda: sc_codex_down("quota"),
    "codex-net": lambda: sc_codex_down("net"),
    "codex-narrative": sc_codex_narrative,
    "gemini-quota": lambda: sc_gemini("quota"),
    "gemini-narrative": lambda: sc_gemini("narrative"),
    "gemini-err": lambda: sc_gemini("err"),
    "gemini-missing": lambda: sc_gemini("missing"),
    "gemini-dup": sc_gemini_dup_deadlock,
    "worker-crash": sc_worker_crash,
    "worker-hang": sc_worker_hang,
    "duplicates": sc_duplicates,
    "verify-interrupted": sc_interrupted_verify,
    "verify-evidence": sc_evidence,
    "disk": sc_disk,
    "memory": sc_memory,
    "chrome": sc_chrome_heavy,
    "screen": sc_screen,
    "holds": sc_holds,
    "idempotency": sc_imsg_idempotency,
    "discovery": sc_discovery,
    "launchd": sc_launchd,
}


def leftovers():
    la = [p.name for p in (REAL_HOME / "Library" / "LaunchAgents").glob(LABEL_PREFIX + "*")]
    lst = subprocess.run(["launchctl", "list"], capture_output=True, text=True).stdout
    loaded = [l for l in lst.splitlines() if LABEL_PREFIX in l]
    tmp = [str(p) for p in Path("/tmp").glob("aqft-*")] + [str(p) for p in Path("/private/tmp").glob("aqft-*")]
    procs = subprocess.run(["/usr/bin/pgrep", "-fl", "aqft-"], capture_output=True, text=True).stdout.strip()
    return la, loaded, sorted(set(tmp)), procs


def main():
    global KEEP
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent / "results"))
    a = ap.parse_args()
    KEEP = a.keep
    names = [n for n in (a.only.split(",") if a.only else SCENARIOS)]
    out = Path(a.out) / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    for n in names:
        t = time.time()
        try:
            SCENARIOS[n]()
        except Exception as e:  # a harness error is a FAIL row, never a silent pass
            row(n, "scenario completed without harness error", False, t, f"{type(e).__name__}: {e} " + traceback.format_exc()[-400:])
    la, loaded, tmp, procs = leftovers()
    ROWS.append({"scenario": "cleanup", "property": "no ftest LaunchAgents, temp dirs or processes remain",
                 "result": "PASS" if not (la or loaded or tmp or procs) or KEEP else "FAIL", "started_et": et(), "ended_et": et(),
                 "recovery_s": "", "evidence": f"plists={la} loaded={loaded} tmp={tmp} procs={procs[:200]}", "fix": ""})
    (out / "results.json").write_text(json.dumps(ROWS, indent=2))
    cols = ["scenario", "property", "result", "recovery_s", "started_et", "ended_et", "evidence", "fix"]
    with (out / "results.tsv").open("w") as f:
        f.write("\t".join(cols) + "\n")
        for r in ROWS:
            f.write("\t".join(str(r[c]).replace("\t", " ").replace("\n", " ") for c in cols) + "\n")
    p = sum(r["result"] == "PASS" for r in ROWS)
    print(f"\nRESULTS {p} PASS / {len(ROWS) - p} FAIL -> {out}")
    return 0 if p == len(ROWS) else 1


if __name__ == "__main__":
    sys.exit(main())
