#!/usr/bin/env python3
"""Claude lane machine-pressure guard (Rodney voice 2026-11-24 12:55 ET).

Cloud parts of a Claude job should run remotely (CI / GitHub Actions, or a
Claude Code cloud session when that can be started from the CLI without a
browser). Machine parts on the Mini must not freeze it.

Exit 0: clear to start a local Claude job.
Exit 3: throttle / defer (caller logs and waits).
Exit 2: usage error.
"""
from __future__ import annotations

import argparse
import re
import datetime as dt
import os
import shutil
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
QUEUE_DEFAULT = Path.home() / "agent-queue"
LOG_REL = "dispatch/claude-throttle.tsv"
MIN_FREE_GIB = 10.0
LOAD_THROTTLE = 0.85          # 1-min load / ncpu
LOAD_HARD = 1.25
LOAD_HARD_LIGHT = 3.0         # t1579u: research/writing/docs; inference is remote
LIGHT_HIGHLOAD_CAP = 3        # a few light jobs may run even around 3x cores
MEM_FREE_MIN_PCT = 12.0       # reclaimable (free+inactive+purgeable) vs physical
DEFAULT_CAP = 3
STRAINED_CAP = 2

# Local builds/tests load the Mini. Research, writing and docs tickets do not.
CODE_RE = re.compile(
    r"(npm|jest|expo|xcode|xcodebuild|xcpretty|open-pr-ci-triage|github-issue|"
    r"native-build|topup-add-.*tests?|topup-fix-|topup-wire-|topup-review-and-fix|"
    r"topup-retry-safedose|topup-investigate-safedose|topup-build-|"
    r"live-verify-fix-merge|changelog-and-docs-drift)",
    re.I,
)
TASK_CODE_RE = re.compile(
    r"\b(npm (?:test|ci|run)|npx jest|yarn test|pnpm test|expo (?:export|build)|"
    r"xcodebuild|xcode)\b",
    re.I,
)
LIGHT_RE = re.compile(
    r"(research|writing|leads-copy|consulting-leads|sponsor-leads|"
    r"partnership-leads|market-research|conversion-analysis|job-discovery|"
    r"demand-qualify|demand-discovery|job-campaign|checklist|"
    r"monday-pack|bto-monday|community-drafts|product-hunt-kit|"
    r"acq-monday|jobs-stage|jobs-mon|leads-monday|"
    r"verify-holiday-outputs|research-monday|conversion-weekly|"
    r"topup-scout|topup-discover|topup-find-verified|topup-write-|"
    r"topup-dedupe|topup-correct-the-devhunt|opportunity-scan|"
    r"econ-decline-(qualified-lead|qualifying-job|market-research|conversion|acquisition)|"
    r"pipeline-ahead-(distribution|product-competitor)|qualify-inbound)",
    re.I,
)


def now_et():
    return dt.datetime.now(ET)


def ncpu() -> int:
    return os.cpu_count() or 8


def load_avg():
    return os.getloadavg()


def disk_free_gib(path: Path) -> float:
    return shutil.disk_usage(path).free / (1024 ** 3)


def mem_free_pct() -> float | None:
    """Best-effort free+purgeable percentage of physical RAM (macOS vm_stat)."""
    try:
        raw = subprocess.check_output(["/usr/bin/vm_stat"], text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    page = 16384
    fields = {}
    for line in raw.splitlines():
        if "page size of" in line:
            digits = "".join(ch for ch in line if ch.isdigit())
            if digits:
                page = int(digits)
            continue
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        digits = "".join(ch for ch in v if ch.isdigit())
        if digits:
            fields[k.strip().strip('"')] = int(digits)
    # Reclaimable: free + speculative + purgeable + inactive (file cache).
    # Using only "Pages free" would throttle healthy Macs that keep cache.
    reclaimable = (
        fields.get("Pages free", 0)
        + fields.get("Pages speculative", 0)
        + fields.get("Pages purgeable", 0)
        + fields.get("Pages inactive", 0)
    )
    try:
        phys = int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.memsize"], text=True, timeout=5))
    except (OSError, subprocess.SubprocessError, ValueError):
        phys = 0
    if phys <= 0:
        return None
    return 100.0 * (reclaimable * page) / phys


def live_claude_jobs(queue: Path) -> int:
    root = queue / "claude"
    if not root.is_dir():
        return 0
    n = 0
    for path in root.glob("*.pid"):
        try:
            pid = int(path.read_text().strip().splitlines()[0])
        except (OSError, ValueError, IndexError):
            continue
        if pid <= 1:
            continue
        try:
            os.kill(pid, 0)
            n += 1
        except OSError:
            continue
    return n


def configured_cap(queue: Path, strained: bool) -> int:
    raw = os.environ.get("CLAUDE_LOCAL_CAP")
    if raw and raw.isdigit():
        cap = int(raw)
    else:
        try:
            text = (queue / "CLAUDE_CAP").read_text().splitlines()[0]
            digits = "".join(ch for ch in text if ch.isdigit())
            cap = int(digits) if digits else DEFAULT_CAP
        except (OSError, IndexError, ValueError):
            cap = DEFAULT_CAP
    if strained:
        cap = min(cap, STRAINED_CAP)
    return max(1, cap)



def strained_now(load=None, mem_pct=None) -> bool:
    cores = ncpu()
    if load is None:
        load = load_avg()[0]
    ratio = load / max(1, cores)
    if mem_pct is None:
        mem_pct = mem_free_pct()
    return ratio >= LOAD_THROTTLE or (mem_pct is not None and mem_pct < MEM_FREE_MIN_PCT)


def effective_cap(queue: Path, strained=None, load=None, mem_pct=None) -> int:
    """Single source of truth for the Claude concurrency cap.

    Dispatch and the window supervisor both call this. Default is 3; when the
    machine is strained the cap drops to 2. Honor CLAUDE_LOCAL_CAP / CLAUDE_CAP
    when they are set.
    """
    if strained is None:
        strained = strained_now(load=load, mem_pct=mem_pct)
    return configured_cap(Path(queue), bool(strained))


def ticket_class(task) -> str:
    """'light' for research/writing/docs (near-zero local CPU). 'code' otherwise.

    Code wins if the name or TASK.md calls for npm, jest, expo or xcode, or a
    local test/build ticket. Unknown tickets stay 'code' so the Mini stays safe.
    """
    if task is None:
        return "code"
    path = Path(task)
    name = path.name if path.name else str(path)
    text = ""
    try:
        text = (path / "TASK.md").read_text(encoding="utf-8", errors="replace")[:8000]
    except OSError:
        text = ""
    blob = name + "\n" + text
    if CODE_RE.search(name) or TASK_CODE_RE.search(text):
        return "code"
    if LIGHT_RE.search(blob):
        return "light"
    return "code"


def evaluate(queue: Path, now=None, load=None, free_gib=None, mem_pct=None, live=None, task=None) -> tuple[int, str]:
    """Return (exit_code, reason). 0 = ok, 3 = throttle.

    t1579u: research/writing/docs ('light') tickets may start under a higher load
    line (LOAD_HARD_LIGHT, a few concurrent) because inference is remote. Code
    tickets keep LOAD_HARD. With no task, the strict code line applies.
    """
    cores = ncpu()
    if load is None:
        load = load_avg()[0]
    ratio = load / max(1, cores)
    if free_gib is None:
        free_gib = disk_free_gib(Path("/"))
    if mem_pct is None:
        mem_pct = mem_free_pct()
    if live is None:
        live = live_claude_jobs(queue)
    cls = ticket_class(task)
    hard = LOAD_HARD_LIGHT if cls == "light" else LOAD_HARD
    strained = ratio >= LOAD_THROTTLE or (mem_pct is not None and mem_pct < MEM_FREE_MIN_PCT)
    cap = effective_cap(queue, strained=strained)
    if cls == "light" and ratio >= LOAD_HARD:
        cap = min(configured_cap(Path(queue), strained=False), LIGHT_HIGHLOAD_CAP)
    if free_gib < MIN_FREE_GIB:
        return 3, f"disk {free_gib:.1f} GiB free is under the 10 GiB floor"
    if ratio >= hard:
        return 3, f"load {load:.2f} on {cores} cores (ratio {ratio:.2f}) is at the hard throttle line ({cls})"
    if mem_pct is not None and mem_pct < 8.0:
        return 3, f"memory free+purgeable {mem_pct:.1f}% is too low to start another Claude job"
    if live >= cap:
        why = "strained cap" if strained and not (cls == "light" and ratio >= LOAD_HARD) else "concurrent cap"
        if cls == "light" and ratio >= LOAD_HARD:
            why = "light high-load cap"
        return 3, f"{why} {cap} already has {live} live local Claude jobs (load {load:.2f}, mem {mem_pct if mem_pct is not None else 'na'}%)"
    return 0, f"ok live={live} cap={cap} class={cls} load={load:.2f} mem={mem_pct if mem_pct is not None else 'na'}% disk={free_gib:.1f}GiB"


def log_throttle(queue: Path, reason: str, task: str = "") -> None:
    path = queue / LOG_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    line = f"{now_et().strftime('%Y-%m-%d %H:%M:%S ET')}\t{task}\tthrottle\t{reason}\n"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Claude local machine-pressure guard")
    ap.add_argument("--queue", default=str(QUEUE_DEFAULT))
    ap.add_argument("--task", default="")
    ap.add_argument("--log", action="store_true")
    args = ap.parse_args(argv)
    queue = Path(args.queue)
    task = Path(args.task) if args.task else None
    code, reason = evaluate(queue, task=task)
    if code != 0:
        print(reason, file=sys.stderr)
        if args.log:
            log_throttle(queue, reason, args.task)
    else:
        print(reason)
    return code


if __name__ == "__main__":
    sys.exit(main())
