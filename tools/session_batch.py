#!/usr/bin/env python3
"""Session batching for the headless Codex lane (Rodney, voice, Dec 4 2026 7:32 PM ET).

Problem: every ready ticket got a fresh `codex exec` session, so 3 SafeDose tickets meant 3 cold starts, 3 repo
clones / dependency installs and 3 times the same "read TASK_RULES, find the repo, learn the layout" tokens.
Fix: the dispatcher groups similar ready tickets (same lane, same project or repo, same model) into a batch of
2 to MAX (default 3, hard cap 4). Each member is still claimed, ledgered and verified on its own; only the agent
SESSION is shared: one detached leader runs the members in order through headless.sh, the first one fresh and
the rest with `codex exec resume <session>` and a shared checkout dir (state/batches/<id>/shared).

Isolation: each ticket keeps its own folder, RESULT.md, VERIFY.sh, timeout and ledger pid (its member process
waits for its own .batch_rc). A failing or timed-out member gets its own rc and the leader moves on; if a resumed
session cannot start, that member reruns fresh. If the leader dies, a waiting member re-elects itself (flock).
Earlier members' RESULT.md are snapshotted and restored if a later member writes into the wrong folder.

  session_batch.py plan <ready-dir>...        (dispatcher hook does this in-process)
  session_batch.py member <task-dir>          (runner: session_batch.sh)
  session_batch.py lead <batch-id>            (detached; started by the first member)
  session_batch.py prompt-line <task-dir>     (headless.sh adds this to the prompt when BATCH_ID is set)
  session_batch.py status [<batch-id>]
Off switch: state/SESSION_BATCH_OFF, env AQ_NO_SESSION_BATCH=1, or "enabled": false in state/session-batch.json.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

Q = Path(os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")
HOME = Path.home()
HARD_CAP = 4
DEFAULTS = {"enabled": True, "max_batch": 3, "register_wait_s": 120, "manifest_stale_s": 900}
EXCLUDE_FILES = ("CLAUDE_ONLY", "LANE_PIN", "DWYW_UI", "NO_BATCH", "HOLD", "HANDOFF.json")
REPO_RE = re.compile(r"github\.com[/:]rodneyg/([A-Za-z0-9_.-]+?)(?:\.git)?(?=[/\s)#'\"`]|$)", re.I)
SESSION_RE = re.compile(r"session id:\s*([0-9a-f-]{36})", re.I)
RESUME_FAIL_RE = re.compile(r"(no (saved |recorded )?session|session .* not found|could not (find|resume)|failed to resume)", re.I)


def now_et() -> str:
    return dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S ET")


def batches_dir(q: Path = None) -> Path:
    return Path(q or Q) / "state" / "batches"


def config(q: Path = None) -> dict:
    q = Path(q or Q)
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads((q / "state" / "session-batch.json").read_text()))
    except (OSError, ValueError):
        pass
    cfg["max_batch"] = max(2, min(HARD_CAP, int(cfg.get("max_batch", 3))))
    return cfg


def enabled(q: Path = None) -> bool:
    q = Path(q or Q)
    return (config(q).get("enabled", True) and not (q / "state" / "SESSION_BATCH_OFF").exists()
            and os.environ.get("AQ_NO_SESSION_BATCH") != "1")


def event(q: Path, task: str, ev: str, detail: str = ""):
    try:
        with (Path(q) / "events.log").open("a") as f:
            f.write(f"{now_et()}\t{task}\t{ev}\t{str(detail).replace(chr(10), ' ')[:400]}\n")
    except OSError:
        pass


def _read(p: Path, n: int = 20000) -> str:
    try:
        return p.read_text(errors="replace")[:n]
    except OSError:
        return ""


def project_of(entry: Path) -> str:
    """REPO file, else the repo slug named in TASK.md, else the playbook, else '' (not batchable)."""
    repo = _read(entry / "REPO", 300).strip().splitlines()
    if repo and repo[0].strip():
        return "repo:" + re.sub(r"(\.git)?/*$", "", repo[0].strip()).split("/")[-1].lower()
    task = _read(entry / "TASK.md")
    m = REPO_RE.search(task)
    if m:
        return "repo:" + m.group(1).lower()
    pb = _read(entry / "PLAYBOOK", 200).strip()
    if pb:
        return "playbook:" + pb.lower()
    m = re.search(r"(?i)\brepo(?:sitory)?\s*[:=]\s*([A-Za-z0-9_.-]+/)?([A-Za-z0-9_.-]+)", task)
    if m:
        return "repo:" + m.group(2).lower()
    return ""


def group_key(entry: Path) -> str:
    entry = Path(entry)
    lane = _read(entry / "LANE", 100).strip().lower() or "headless"
    if lane != "headless":
        return ""
    if any((entry / f).exists() for f in EXCLUDE_FILES):
        return ""
    proj = project_of(entry)
    if not proj:
        return ""
    model = (_read(entry / "MODEL", 100).strip() + "/" + _read(entry / "EFFORT", 100).strip()).lower()
    return f"headless|{proj}|{model}"


def _manifest(bid: str, q: Path) -> dict:
    try:
        return json.loads((batches_dir(q) / bid / "manifest.json").read_text())
    except (OSError, ValueError):
        return {}


def current_batch(entry: Path, q: Path = None) -> str:
    """BATCH_ID of this ready ticket if its manifest is fresh and still lists it."""
    q = Path(q or Q)
    bid = _read(Path(entry) / "BATCH_ID", 200).strip()
    if not bid:
        return ""
    m = _manifest(bid, q)
    if not m or Path(entry).name not in m.get("members", []):
        return ""
    if time.time() - m.get("created_epoch", 0) > config(q)["manifest_stale_s"] and not m.get("leader_started"):
        return ""
    if batch_spent_for(bid, Path(entry).name, q):
        return ""
    return bid


def batch_spent_for(bid: str, name: str, q: Path = None) -> str:
    """Why this batch can no longer run `name`, else "".

    Dec 5 2026 8:50 AM ET root cause (Rodney t2328u, 125-minute coding-lane stall): a ticket that ran in a
    batch, got requeued (deferred / verify fail), kept its old BATCH_ID. On relaunch session_batch.sh made it a
    member of the FINISHED batch; the leader saw it already in results, exited at once, never wrote .batch_rc,
    and the member waited forever, respawning a leader every ~5 s (14,898 leaders for one batch) while holding a
    headless slot. By 03:40 ET 20 such members held all 20 headless slots with zero Codex processes running."""
    bd = batches_dir(q) / bid
    st = _state(bd)
    if name in st.get("results", {}):
        return f"{name} already has a result in {bid}"
    if st.get("finished"):
        return f"{bid} finished at {st['finished']}"
    return ""


def plan(q: Path, entries, log=None) -> dict:
    """Group ready headless tickets. Writes BATCH_ID files and manifests. Returns {name: batch_id}."""
    q = Path(q)
    if not enabled(q):
        return {}
    cap = config(q)["max_batch"]
    groups: dict[str, list[Path]] = {}
    assigned = {}
    for e in entries:
        e = Path(e)
        if not e.is_dir():
            continue
        bid = current_batch(e, q)
        if bid:
            assigned[e.name] = bid
            continue
        k = group_key(e)
        if k:
            groups.setdefault(k, []).append(e)
    for k, members in groups.items():
        for i in range(0, len(members), cap):
            chunk = members[i:i + cap]
            if len(chunk) < 2:
                continue
            bid = "B-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + hashlib.sha1(
                ("|".join(m.name for m in chunk) + str(time.time())).encode()).hexdigest()[:6]
            bd = batches_dir(q) / bid
            bd.mkdir(parents=True, exist_ok=True)
            (bd / "shared").mkdir(exist_ok=True)
            (bd / "manifest.json").write_text(json.dumps({
                "batch_id": bid, "group": k, "members": [m.name for m in chunk], "created": now_et(),
                "created_epoch": time.time(), "max_batch": cap}, indent=2) + "\n")
            for m in chunk:
                old = m / "BATCH_ID"
                if old.exists():
                    old.rename(m / f"BATCH_ID.stale-{int(time.time())}")
                (m / "BATCH_ID").write_text(bid + "\n")
                assigned[m.name] = bid
            if log:
                log("watchdog", "session-batch-planned", f"{bid} {k} n={len(chunk)}: {', '.join(m.name for m in chunk)}"[:300])
            else:
                event(q, "watchdog", "session-batch-planned", f"{bid} {k} n={len(chunk)}")
    return assigned


def runner_for(entry: Path, default: str, q: Path = None) -> str:
    """Dispatcher hook: session_batch.sh for a planned batch member, else the default runner."""
    q = Path(q or Q)
    try:
        if default == "headless.sh" and enabled(q) and current_batch(entry, q) and (q / "session_batch.sh").is_file():
            return "session_batch.sh"
    except Exception:  # noqa: BLE001
        pass
    return default


# ------------------------------------------------------------------ runtime
class Locked:
    def __init__(self, path: Path, blocking=True):
        self.path, self.blocking, self.fd = path, blocking, None

    def __enter__(self):
        self.fd = open(self.path, "a+")
        fcntl.flock(self.fd, fcntl.LOCK_EX | (0 if self.blocking else fcntl.LOCK_NB))
        return self

    def __exit__(self, *a):
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        self.fd.close()


def _state(bd: Path) -> dict:
    try:
        return json.loads((bd / "state.json").read_text())
    except (OSError, ValueError):
        return {"registered": {}, "results": {}, "session": "", "leaders": []}


def _save(bd: Path, st: dict):
    tmp = bd / "state.json.tmp"
    tmp.write_text(json.dumps(st, indent=2) + "\n")
    tmp.replace(bd / "state.json")


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def _rc_path(d: Path) -> Path:
    return Path(d) / ".batch_rc"


def member(d: Path, q: Path = None, poll: float = 3.0) -> int:
    q = Path(q or Q)
    d = Path(d).resolve()
    bid = _read(d / "BATCH_ID", 200).strip()
    runner = q / "headless.sh"
    if not bid or not (batches_dir(q) / bid / "manifest.json").exists():
        os.execv("/bin/bash", ["/bin/bash", str(runner), str(d)])  # not a batch: plain headless run
    bd = batches_dir(q) / bid
    spent = batch_spent_for(bid, d.name, q)
    if spent:  # requeued ticket still pointing at a finished batch: run it plain, never wait on a dead batch
        try:
            (d / "BATCH_ID").rename(d / f"BATCH_ID.spent-{int(time.time())}")
        except OSError:
            pass
        event(q, d.name, "session-batch-spent-fallback", f"{spent}; plain headless run")
        os.execv("/bin/bash", ["/bin/bash", str(runner), str(d)])
    with Locked(bd / "state.lock"):
        st = _state(bd)
        st["registered"][d.name] = {"dir": str(d), "pid": os.getpid(), "at": now_et()}
        _save(bd, st)
    event(q, d.name, "session-batch-member", f"{bid} pid={os.getpid()}")
    last_beat = 0.0
    leader_spawns = 0
    while True:
        if time.time() - last_beat > 60:  # honest heartbeat so stall detectors see a queued, not dead, member
            try:
                st = _state(bd)
                running = [n for n in st.get("registered", {}) if n not in st.get("results", {})]
                (d / "BATCH_WAIT.md").write_text(f"{now_et()} waiting in session batch {bid}; leader alive="
                                                 f"{_leader_alive(bd)}; not finished yet: {', '.join(running)}\n")
            except OSError:
                pass
            last_beat = time.time()
        rc = _read(_rc_path(d), 50).strip()
        if rc:
            try:
                return int(rc)
            except ValueError:
                return 1
        if not _leader_alive(bd):
            # Guard (Dec 5 2026): a leader that keeps exiting without giving this member an rc means the batch
            # cannot run it. Release the slot with a no-attempt DEFERRED instead of spinning forever.
            if leader_spawns >= MAX_LEADER_RESPAWNS and not _read(_rc_path(d), 50).strip():
                why = (f"session batch {bid}: {leader_spawns} leaders exited without running this member; "
                       f"released for a fresh plain run")
                _release(d, bid, q, why)
                return 75
            _spawn_leader(bid, q)
            leader_spawns += 1
            time.sleep(2)
        time.sleep(poll)


MAX_LEADER_RESPAWNS = 5


def _release(d: Path, bid: str, q: Path, why: str):
    """Free a waiting member's slot: DEFERRED.md (dispatcher records DEFERRED, no attempt burned) + stale BATCH_ID."""
    d = Path(d)
    try:
        (d / "DEFERRED.md").write_text(f"{now_et()} {why}\n")
    except OSError:
        pass
    try:
        if (d / "BATCH_ID").exists():
            (d / "BATCH_ID").rename(d / f"BATCH_ID.spent-{int(time.time())}")
    except OSError:
        pass
    event(q, d.name, "session-batch-member-released", why)


def _leader_alive(bd: Path) -> bool:
    try:
        fd = open(bd / "leader.lock", "a+")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        except BlockingIOError:
            return True
        finally:
            fd.close()
    except OSError:
        return False


def _spawn_leader(bid: str, q: Path):
    log = batches_dir(q) / bid / "leader.log"
    with open(log, "a") as out:
        subprocess.Popen(["/usr/bin/python3", str(Path(__file__).resolve()), "lead", bid],
                         stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True,
                         env=dict(os.environ, AGENT_QUEUE=str(q)))


def _snapshot(d: Path) -> str:
    p = Path(d) / "RESULT.md"
    return p.read_text(errors="replace") if p.exists() else ""


def _session_from_log(d: Path) -> str:
    for name in ("codex.log", "codex-continue.log"):
        m = SESSION_RE.search(_read(Path(d) / name, 400000))
        if m:
            return m.group(1)
    return ""


def _run_member(d: Path, q: Path, bid: str, idx: int, n: int, session: str, shared: Path) -> tuple[int, bool]:
    env = dict(os.environ, AGENT_QUEUE=str(q), BATCH_ID=bid, BATCH_INDEX=str(idx), BATCH_SIZE=str(n),
               BATCH_SHARED_DIR=str(shared))
    env.pop("CODEX_RESUME_SESSION", None)
    if session:
        env["CODEX_RESUME_SESSION"] = session
    t0 = time.time()
    rc = subprocess.run(["/bin/bash", str(q / "headless.sh"), str(d)], env=env, stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
    resumed = bool(session)
    if session and rc != 0 and not (Path(d) / "RESULT.md").exists() and (
            time.time() - t0 < 60 or RESUME_FAIL_RE.search(_read(Path(d) / "codex.log", 20000))):
        event(q, Path(d).name, "session-batch-resume-fallback", f"{bid}: resume of {session} failed rc={rc}; fresh session")
        for name in ("codex.log", "CONTINUED"):
            p = Path(d) / name
            if p.exists():
                p.rename(Path(d) / f"{name}.batch-resume-{int(t0)}")
        env.pop("CODEX_RESUME_SESSION", None)
        rc = subprocess.run(["/bin/bash", str(q / "headless.sh"), str(d)], env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
        resumed = False
    return rc, resumed


def lead(bid: str, q: Path = None) -> int:
    q = Path(q or Q)
    bd = batches_dir(q) / bid
    man = _manifest(bid, q)
    if not man:
        return 2
    lockf = open(bd / "leader.lock", "a+")
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return 0  # another leader is running
    cfg = config(q)
    order = man["members"]
    with Locked(bd / "state.lock"):
        st = _state(bd)
        st.setdefault("leaders", []).append({"pid": os.getpid(), "at": now_et()})
        first = "leader_started" not in man
        _save(bd, st)
    if first:
        man["leader_started"] = now_et()
        (bd / "manifest.json").write_text(json.dumps(man, indent=2) + "\n")
    deadline = time.time() + cfg["register_wait_s"]
    event(q, "watchdog", "session-batch-leader", f"{bid} pid={os.getpid()} members={len(order)}")
    snapshots: dict[str, str] = {}
    while True:
        with Locked(bd / "state.lock"):
            st = _state(bd)
        reg, res = st.get("registered", {}), st.get("results", {})
        pending = [n for n in order if n in reg and n not in res]
        if not pending:
            missing = [n for n in order if n not in reg]
            if not missing or time.time() > deadline:
                break
            time.sleep(3)
            continue
        name = pending[0]
        info = reg[name]
        d = Path(info["dir"])
        if not _alive(info.get("pid")) or not d.is_dir():
            res_row = {"rc": 1, "skipped": "member process gone", "at": now_et()}
        else:
            idx = order.index(name) + 1
            t0 = time.time()
            rc, resumed = _run_member(d, q, bid, idx, len(order), st.get("session", ""), bd / "shared")
            sess = _session_from_log(d)
            for other, snap in snapshots.items():  # isolation guard: a later member must not rewrite an earlier result
                od = Path(reg[other]["dir"])
                if od.is_dir() and _snapshot(od) != snap:
                    (od / "RESULT.md").write_text(snap)
                    event(q, other, "session-batch-result-restored", f"{bid}: {name} touched {other}/RESULT.md; restored")
            snapshots[name] = _snapshot(d)
            res_row = {"rc": rc, "secs": round(time.time() - t0, 1), "resumed": resumed, "session": sess,
                       "status": (_snapshot(d).splitlines() or [""])[0][:80], "at": now_et()}
            with Locked(bd / "state.lock"):
                st = _state(bd)
                if sess and not st.get("session"):
                    st["session"] = sess
                st.setdefault("results", {})[name] = res_row
                _save(bd, st)
        if "skipped" in res_row:
            with Locked(bd / "state.lock"):
                st = _state(bd)
                st.setdefault("results", {})[name] = res_row
                _save(bd, st)
        tmp = d / ".batch_rc.tmp"
        try:
            tmp.write_text(str(res_row["rc"]))
            tmp.replace(_rc_path(d))
        except OSError:
            pass
        event(q, name, "session-batch-member-done", f"{bid} rc={res_row['rc']} {json.dumps(res_row)[:250]}")
    with Locked(bd / "state.lock"):
        st = _state(bd)
        st["finished"] = now_et()
        _save(bd, st)
    event(q, "watchdog", "session-batch-done", f"{bid} results={json.dumps(st.get('results', {}))[:300]}")
    return 0


def prompt_line(d: Path) -> str:
    bid = os.environ.get("BATCH_ID", "")
    if not bid:
        return ""
    idx, n = os.environ.get("BATCH_INDEX", "?"), os.environ.get("BATCH_SIZE", "?")
    shared = os.environ.get("BATCH_SHARED_DIR", "")
    resumed = bool(os.environ.get("CODEX_RESUME_SESSION"))
    return (f"SESSION BATCH {bid}: this is ticket {idx} of {n} handled in one agent session"
            + (" (you are resuming the session that did the earlier ticket(s); reuse what you learned)" if resumed else "")
            + f". THIS ticket's folder is {Path(d).resolve()} and every relative path in these instructions means that folder;"
            f" read its TASK.md now and write RESULT.md, CHECKPOINT.md and ATTEMPTS.md ONLY there. Never edit an earlier"
            f" ticket's folder or result. Shared checkout dir for this batch: {shared}. If the task needs a repo, reuse"
            f" {shared}/<repo> (clone once if missing, then git fetch) and create this ticket's own worktree and branch from it"
            f" (git -C {shared}/<repo> worktree add <this folder>/wt -b <branch>); never reuse another ticket's branch."
            f" Judge this ticket on its own: a failure in another ticket is not yours to fix or report.")


def status(bid: str = "", q: Path = None) -> dict:
    q = Path(q or Q)
    out = {}
    ids = [bid] if bid else sorted(p.name for p in batches_dir(q).glob("B-*"))[-10:]
    for b in ids:
        bd = batches_dir(q) / b
        out[b] = {"manifest": _manifest(b, q), "state": _state(bd), "leader_alive": _leader_alive(bd)}
    return out


def main(argv=None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    if not a:
        print(__doc__)
        return 2
    cmd = a[0]
    if cmd == "plan":
        print(json.dumps(plan(Q, [Path(x) for x in a[1:]]), indent=2))
        return 0
    if cmd == "member":
        return member(Path(a[1]))
    if cmd == "lead":
        return lead(a[1])
    if cmd == "prompt-line":
        line = prompt_line(Path(a[1]))
        if line:
            print(line)
        return 0
    if cmd == "status":
        print(json.dumps(status(a[1] if len(a) > 1 else ""), indent=2))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
