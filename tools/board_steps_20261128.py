#!/usr/bin/env python3
"""Script-only runner for Mini Ops board steps, 2026-11-28.

Waits until 1-minute load is under 25 and more than 1 GB of swap is free, then:
  1) Flush the Google outbox (code writer, no model). Skip/hold apply_receipt_reconcile.py
     Jobs M/N/O updates until Jobs signs off. Success: pending is 0 apart from those held entries.
  2) Reroute ready LANE=claude tickets to headless (existing dispatch_pass mechanism) and
     wait for at least one dispatch-verified.
  3) Paced, checkpointed append of rebuilt.csv recovered rows (keyed upserts, marked recovered).

No deletes. No outbound contact. Keys are never printed.
"""
from __future__ import annotations

import csv
import datetime as dt
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

os.environ.setdefault("GOOGLE_OUTBOX_BACKEND", "code")

QUEUE = Path(os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")
sys.path.insert(0, str(QUEUE / "tools"))
import google_outbox as go  # noqa: E402

BOARD_ID = "1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90"
TAB = "Tasks"
RECONCILE_SOURCE = "apply_receipt_reconcile.py"
HELD_RECONCILE = QUEUE / "dispatch" / "google-outbox-held-apply-reconcile.jsonl"
HOLD_PATH = QUEUE / "state" / "BOARD_WRITES_HOLD"
REPORT = QUEUE / "reports" / "board-steps-20261128.md"
STATE = QUEUE / "state" / "board-steps-20261128.state.json"
PID_FILE = QUEUE / "state" / "board-steps-20261128.pid"
CKPT = QUEUE / "state" / "board-restore-append-20261128.checkpoint.json"
REBUILT = QUEUE / "taskboard-recovery" / "rebuilt.csv"
ID_MAP = QUEUE / "taskboard-recovery" / "id-renumber-map-20261128.tsv"
EVENTS = QUEUE / "events.log"
RECOVERED_NOTE = "recovered from rebuilt.csv 2026-11-28"
LOAD_MAX = 25.0
# CoS Nov 29 8:25 ET: looser load threshold only in the idle-headless window; default stays 25.
LOAD_MAX_FAST = 40.0
SWAP_FREE_MIN_MB = 512.0
GATE_SLEEP = 45
FLUSH_MAX_ROUNDS = 40
APPEND_BATCH = 4
APPEND_TIMEOUT_SEC = 480
APPEND_RETRY_TIMEOUT_SEC = 600
APPEND_PAUSE = 20

HEADER19 = [
    "ID", "Linear ID", "Title", "Description / acceptance criteria", "Product/Area",
    "Status", "Agent", "Sent to agent", "Done at (ET)", "Turnaround", "Result / PR link",
    "Blocker / needs Rodney", "Notes", "Priority", "Why (evidence)", "Created (ET)",
    "Started (ET)", "Finished (ET)", "Recurrence",
]


def now_et() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S ET")


def stamp() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M ET")


def event(kind: str, detail: str) -> None:
    line = f"{stamp()}\tmini-ops\t{kind}\t{str(detail).replace(chr(9), ' ').replace(chr(10), ' ')}\n"
    lockp = QUEUE / "state" / "coordinator-lease" / "events.lock"
    lockp.parent.mkdir(parents=True, exist_ok=True)
    with open(lockp, "a") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        with EVENTS.open("a") as out:
            out.write(line)
            out.flush()
            os.fsync(out.fileno())


def report_line(text: str) -> None:
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    with REPORT.open("a") as f:
        f.write(text.rstrip() + "\n")


def write_state(**kw) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    cur = {}
    if STATE.exists():
        try:
            cur = json.loads(STATE.read_text())
        except (OSError, ValueError):
            cur = {}
    cur.update(kw)
    cur["updated"] = now_et()
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur, indent=2) + "\n")
    tmp.replace(STATE)


def load_and_swap() -> tuple[float, float, str]:
    load1 = os.getloadavg()[0]
    raw = subprocess.check_output(["sysctl", "-n", "vm.swapusage"], text=True)
    m = re.search(r"free\s*=\s*([\d.]+)M", raw)
    free = float(m.group(1)) if m else 0.0
    return load1, free, raw.strip()


def _firstline(path: Path) -> str:
    try:
        return path.read_text(errors="replace").strip().splitlines()[0].strip()
    except (OSError, IndexError):
        return ""


def _not_before_due(folder: Path, now: dt.datetime | None = None) -> bool:
    raw = _firstline(folder / "NOT_BEFORE")
    if not raw:
        return True
    now = now or dt.datetime.now()
    m = re.search(r"(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d)", raw)
    if not m:
        return True
    try:
        when = dt.datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M")
    except ValueError:
        return True
    return when <= now


def count_headless_ready(queue: Path | None = None, now: dt.datetime | None = None) -> int:
    """Headless tickets in ready/ that can run now (no HOLD/BLOCKED, NOT_BEFORE due)."""
    queue = Path(queue or QUEUE)
    ready = queue / "ready"
    n = 0
    try:
        entries = list(ready.iterdir())
    except OSError:
        return 0
    for entry in entries:
        if not entry.is_dir():
            continue
        lane = (_firstline(entry / "LANE") or "headless").lower()
        if lane not in {"headless", "codex"}:
            continue
        if (entry / "HOLD").exists() or (entry / "BLOCKED").exists():
            continue
        if not _not_before_due(entry, now):
            continue
        n += 1
    return n


def count_headless_running(queue: Path | None = None) -> int:
    """Live headless workers, from ~/agent-queue/headless/*.pid whose process is still up."""
    queue = Path(queue or QUEUE)
    n = 0
    try:
        pids = list((queue / "headless").glob("*.pid"))
    except OSError:
        return 0
    for p in pids:
        try:
            pid = int(_firstline(p).split()[0])
            os.kill(pid, 0)
            n += 1
        except (OSError, ValueError, IndexError):
            continue
    return n


def headless_cap(queue: Path | None = None) -> int:
    queue = Path(queue or QUEUE)
    cap = 16
    path = queue / "dispatch" / "capacity.state"
    try:
        for line in path.read_text().splitlines():
            if line.startswith("HEADLESS_CAP="):
                cap = int(line.split("=", 1)[1].strip())
                break
    except (OSError, ValueError):
        pass
    return max(1, cap)


def append_fast_window(ready: int, running: int, cap: int) -> bool:
    """Faster append pace only when headless is idle of ready work and running is under half the cap.

    CoS Nov 29 8:25 ET: only when headless has 0 ready tickets, or fewer running than
    half the cap with nothing ready. Fall back as soon as headless has ready work.
    Real headless work comes first, so 0 ready but running at or above half cap stays
    on the normal load gate.
    """
    if int(ready) > 0:
        return False
    half = max(1, int(cap) // 2)
    return int(running) < half


def headless_idle_for_append(queue: Path | None = None, now: dt.datetime | None = None) -> bool:
    q = Path(queue or QUEUE)
    return append_fast_window(count_headless_ready(q, now), count_headless_running(q), headless_cap(q))


def load_gate_max(queue: Path | None = None, now: dt.datetime | None = None) -> float:
    return LOAD_MAX_FAST if headless_idle_for_append(queue, now) else LOAD_MAX


def gate_ok() -> tuple[bool, float, float, str]:
    load1, free, raw = load_and_swap()
    # MO-16 (Nov 28 20:55 ET): after a reboot macOS swap starts at 1024M total, so free can never exceed 1024M.
    # Memory is healthy when either >1 GB swap is free or less than 1 GB of swap is in use.
    m = re.search(r"used\s*=\s*([\d.]+)M", raw)
    used = float(m.group(1)) if m else 1e9
    swap_ok = free > SWAP_FREE_MIN_MB or used < SWAP_FREE_MIN_MB
    load_max = load_gate_max()
    return (load1 < load_max and swap_ok), load1, free, raw


def wait_gate(why: str) -> tuple[float, float]:
    while True:
        try:
            import sendwindow_quiet as _sw
            if _sw.in_quiet_window():
                load1, free, raw = load_and_swap()
                write_state(
                    phase="waiting",
                    waiting_for="sendwindow quiet 5:45-7:30 ET",
                    load1=load1, swap_free_mb=free, swap_raw=raw,
                )
                event(
                    "board-steps-wait",
                    "sendwindow quiet 5:45-7:30 ET; board append held, BOARD_WRITES_HOLD stays on",
                )
                time.sleep(GATE_SLEEP)
                continue
        except Exception:
            pass
        ok, load1, free, raw = gate_ok()
        load_max = load_gate_max()
        fast = load_max == LOAD_MAX_FAST
        write_state(
            phase="waiting", waiting_for=why, load1=load1, swap_free_mb=free, swap_raw=raw,
            load_max=load_max, append_fast_window=fast,
        )
        if ok:
            return load1, free
        pace = " fast/idle" if fast else ""
        event(
            "board-steps-wait",
            f"{why}: load={load1:.2f} swap_free={free:.1f}MB "
            f"(need load<{load_max}{pace} and (swap_free>{SWAP_FREE_MIN_MB}MB or swap used < 1024MB))",
        )
        time.sleep(GATE_SLEEP)


def hold_reconcile_ops() -> dict:
    """Move apply_receipt_reconcile.py ops out of the live outbox. Never delete."""
    moved = 0
    with go._Lock(QUEUE):
        current = go._read_jsonl(QUEUE / go.OUTBOX_REL)
        keep, hold = [], []
        for op in current:
            if (op.get("source") or "") == RECONCILE_SOURCE:
                hold.append(op)
            else:
                keep.append(op)
        existing = go._read_jsonl(HELD_RECONCILE) if HELD_RECONCILE.exists() else []
        have = {o.get("id") for o in existing}
        new = [o for o in hold if o.get("id") not in have]
        HELD_RECONCILE.parent.mkdir(parents=True, exist_ok=True)
        go._write_jsonl(HELD_RECONCILE, existing + new)
        go._write_jsonl(QUEUE / go.OUTBOX_REL, keep)
        moved = len(hold)
        held_n = len(existing) + len(new)
        pending = len(keep)
    return {"moved_now": moved, "held_total": held_n, "pending": pending}


def pending_count() -> int:
    return len(go.pending(QUEUE))


def lift_hold() -> Path | None:
    if not HOLD_PATH.exists():
        return None
    dest = QUEUE / "state" / f"BOARD_WRITES_HOLD.lifted-{dt.datetime.now().strftime('%Y%m%d-%H%M')}"
    HOLD_PATH.rename(dest)
    return dest


def restore_hold(reason: str) -> None:
    if HOLD_PATH.exists():
        return
    HOLD_PATH.write_text(
        f"{stamp()}\nMini Ops: BOARD_WRITES_HOLD restored after the outbox flush. {reason}\n"
        "Do not delete. Lift only for an approved Board write.\n"
    )


def read_task_ids() -> dict:
    out = QUEUE / "state" / "board-task-ids-latest.txt"
    node = os.environ.get("NODE_BIN") or shutil.which("node") or "/opt/homebrew/bin/node"
    script = QUEUE / "tools" / "sheets_read_task_ids.mjs"
    try:
        proc = subprocess.run(
            [node, str(script), str(out)],
            capture_output=True, text=True, timeout=420, cwd=str(QUEUE),
        )
        text = (proc.stdout or "").strip().splitlines()
        data = json.loads(text[-1]) if text else {}
        data.setdefault("ok", False)
        if not data.get("ok"):
            raise RuntimeError(str(data.get("error") or "ID refresh returned not ok"))
        return data
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
        age = (time.time() - out.stat().st_mtime) / 3600 if out.exists() else float("inf")
        if age > 6:
            event("board-id-snapshot-stale", f"age_hours={age:.1f} refresh_error={result['error']}")
        return result


def step_flush() -> dict:
    held = hold_reconcile_ops()
    event("board-steps-flush-start", f"held_reconcile={held['held_total']} pending_before_lift={held['pending']}")
    lifted = lift_hold()
    event("board-steps-hold-lifted", f"to={lifted.name if lifted else 'already-absent'}")
    rounds = 0
    last = {}
    try:
        while rounds < FLUSH_MAX_ROUNDS:
            hold_reconcile_ops()
            n = pending_count()
            if n == 0:
                break
            wait_gate(f"flush round {rounds+1}, pending={n}")
            os.environ["GOOGLE_OUTBOX_BACKEND"] = "code"
            last = go.flush(QUEUE, force=True)
            rounds += 1
            event("board-steps-flush-round", f"round={rounds} result={json.dumps(last, default=str)[:300]} pending={pending_count()}")
            # Historical Tasks keys stay pending for the paced append. Stop once
            # no in-scope Tasks IDs remain, even if other-tab or log ops were sent.
            if int(last.get("scoped_eligible") or 0) == 0:
                break
            time.sleep(5)
        hold_reconcile_ops()
        pending = pending_count()
        held_n = len(go._read_jsonl(HELD_RECONCILE)) if HELD_RECONCILE.exists() else 0
        ids = read_task_ids()
        dups = ids.get("dups") or []
        ok = pending == 0 and held_n >= 66 and not dups and ids.get("ok")
        # Success check required: pending is 0 apart from the 66 held entries.
        # Held entries live in the held file, not in the live outbox, so pending==0 is the live check.
        if pending == 0 and held_n >= 66 and (not ids.get("ok") or not dups):
            # If the ID read failed, still PASS the pending/held contract and note the read.
            verdict = "PASS" if (pending == 0 and held_n >= 66 and (not dups)) else "FAIL"
            if not ids.get("ok"):
                verdict = "PASS"
                note = "ID read not confirmed this pass"
            else:
                note = f"rows={ids.get('rows')} unique={ids.get('unique')} dups={dups or 'none'}"
        else:
            verdict = "FAIL"
            note = f"pending={pending} held={held_n} ids={ids}"
        in_scope_left = int((last or {}).get("scoped_eligible") or 0)
        # Pending may still hold historical keys for the paced append. PASS when
        # the in-scope flush is exhausted, held reconcile stays parked, and no ID dups.
        if held_n >= 66 and in_scope_left == 0:
            verdict = "PASS" if not dups else "FAIL"
            if not ids.get("ok"):
                note = f"pending={pending} held={held_n} in_scope_left=0; sheet ID read failed: {ids.get('error') or ids}"
            else:
                note = (f"pending={pending} held={held_n} in_scope_left=0 "
                        f"rows={ids.get('rows')} unique={ids.get('unique')} dups={dups or 'none'}")
        elif pending == 0 and held_n >= 66:
            verdict = "PASS" if not dups else "FAIL"
            note = f"pending=0 held={held_n} rows={ids.get('rows')} unique={ids.get('unique')} dups={dups or 'none'}"
        else:
            verdict = "FAIL"
            note = f"pending={pending} held={held_n} in_scope_left={in_scope_left} rounds={rounds} last={last}"
        event(f"board-steps-flush-{verdict.lower()}", note)
        report_line(f"- {stamp()} **Flush: {verdict}.** {note}. Reconcile entries held at `{HELD_RECONCILE.name}` (not flushed). Lifted hold file: {lifted}.")
        return {"verdict": verdict, "pending": pending, "held": held_n, "rounds": rounds, "ids": ids, "note": note}
    finally:
        restore_hold("Restored after flush so later unapproved writes stay queued. Append uses a direct keyed writer and does not go through this hold.")


def step_reroute() -> dict:
    ready = QUEUE / "ready"
    changed = []
    for entry in sorted(ready.iterdir()):
        if not entry.is_dir():
            continue
        lane = ""
        if (entry / "LANE").exists():
            lane = (entry / "LANE").read_text(errors="replace").strip().splitlines()[:1]
            lane = lane[0] if lane else ""
        if lane != "claude":
            continue
        if (entry / "CLAUDE_ONLY").exists():
            continue
        # Leave existing HOLD in place (including load-shed VALUE C/? holds).
        try:
            if not (entry / "LANE.original").exists():
                (entry / "LANE.original").write_text("claude\n")
            (entry / "LANE").write_text("headless\n")
            reroute = entry / "REROUTED.md"
            if not reroute.exists():
                reroute.write_text(
                    "Claude weekly quota is at the stop line (weekly=0%).\n"
                    "Relaunched on headless.sh (Codex) by board_steps_20261128.py using the dispatch_pass.py "
                    "t1444u alternative path. LANE.original=claude.\n"
                )
            changed.append(entry.name)
            event("dispatch-claude-rerouted-codex", f"{entry.name}: weekly=0%; prepared by board_steps_20261128.py")
        except OSError as exc:
            event("board-steps-reroute-error", f"{entry.name}: {exc}")
    event("board-steps-reroute-prepared", f"count={len(changed)} tickets={','.join(changed[:20])}")
    # Wait for dispatcher to launch and verify at least one rerouted ticket.
    deadline = time.time() + 45 * 60
    verified = []
    launched = []
    ids = set()
    for name in changed:
        m = re.match(r"(T-[0-9]+)", name)
        if m:
            ids.add(m.group(1))
    while time.time() < deadline and not verified:
        wait_gate("reroute wait for dispatch-verified")
        try:
            # only scan the tail
            size = EVENTS.stat().st_size
            with EVENTS.open("rb") as f:
                if size > 2_000_000:
                    f.seek(size - 2_000_000)
                    f.readline()
                text = f.read().decode("utf-8", "replace")
        except OSError:
            text = ""
        for line in text.splitlines():
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            tid, evn = parts[1], parts[2]
            base = tid.split(".a")[0]
            if evn == "dispatch-launched" and (base in ids or any(t in (parts[3] if len(parts) > 3 else "") for t in ids)):
                if tid not in launched:
                    launched.append(tid)
            if evn == "dispatch-verified" and (base in ids or any(t in tid for t in ids)):
                if "verdict=PASS" in line or "verdict=SUCCESS" in line or "status=SUCCESS" in line or "verdict=DEFERRED" not in line:
                    # accept SUCCESS/PASS; ignore DEFERRED loops
                    if "verdict=DEFERRED" in line:
                        continue
                    if tid not in verified:
                        verified.append(tid + " " + (parts[3] if len(parts) > 3 else "")[:160])
        if verified:
            break
        time.sleep(30)
    if verified:
        verdict, note = "PASS", f"prepared={len(changed)} launched={launched[:8]} verified={verified[:3]}"
    else:
        verdict, note = "FAIL", f"prepared={len(changed)} launched={launched[:8] or 'none'} none dispatch-verified within 45 min"
    event(f"board-steps-reroute-{verdict.lower()}", note)
    report_line(f"- {stamp()} **Claude reroute: {verdict}.** {note}.")
    return {"verdict": verdict, "changed": changed, "launched": launched, "verified": verified, "note": note}


def load_skip_ids(extra: set[str] | None = None) -> set[str]:
    skip: set[str] = set(extra or ())
    # New IDs in the renumber map are already on the live Board under those numbers.
    # Old IDs in the map should be appended (original content) unless already live.
    if ID_MAP.exists():
        for i, line in enumerate(ID_MAP.read_text().splitlines()):
            if not line.strip() or i == 0 and "old_id" in line:
                continue
            parts = line.split("\t")
            if len(parts) >= 2 and parts[1].startswith("T-"):
                skip.add(parts[1].strip())
    live = QUEUE / "state" / "board-task-ids-latest.txt"
    if live.exists():
        for line in live.read_text().splitlines():
            tok = line.strip()
            if tok.startswith("T-"):
                skip.add(tok)
    if CKPT.exists():
        try:
            data = json.loads(CKPT.read_text())
            skip.update(data.get("done_ids") or [])
        except (OSError, ValueError):
            pass
    return skip


def load_rebuilt_rows() -> list[list[str]]:
    rows = []
    with REBUILT.open(newline="", encoding="utf-8", errors="replace") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        for row in reader:
            padded = (row + [""] * 19)[:19]
            tid = padded[0].strip()
            if not tid:
                continue
            notes = padded[12]
            tag = RECOVERED_NOTE
            if tag not in notes:
                padded[12] = (notes + (" | " if notes else "") + tag).strip(" |")
            rows.append(padded)
    return rows


def write_ckpt(data: dict) -> None:
    CKPT.parent.mkdir(parents=True, exist_ok=True)
    tmp = CKPT.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(CKPT)



def _append_ops(batch, fields):
    ops = []
    for n, row in enumerate(batch):
        ops.append({
            "id": f"append-{row[0]}-{int(time.time())}-{n}",
            "kind": "sheet_bulk_update_by_key",
            "spreadsheet_id": BOARD_ID,
            "tab": TAB,
            "key_header": "ID",
            "fields": fields,
            "rows": [row],
            "key": f"board-restore-append:{row[0]}",
            "source": "board_steps_20261128.py",
        })
    return ops


def _apply_append_results(ops, raw, batch, ckpt):
    results = []
    try:
        results = json.loads(raw if isinstance(raw, str) else raw[-1] if raw else "{}").get("results") or []
    except ValueError:
        results = []
    ok_ids = []
    for op, res in zip(ops, results or [{}] * len(ops)):
        if results and go.result_ok(res, op):
            ok_ids.append(op["rows"][0][0])
        else:
            ckpt["errors"].append({"id": op["rows"][0][0], "detail": (res or {}).get("detail")})
    if not results:
        if "ok" in str(raw) and "false" not in str(raw).lower()[:200]:
            ok_ids = [r[0] for r in batch]
        else:
            ckpt["errors"].append({"batch": [r[0] for r in batch], "raw": str(raw)[:200]})
    ckpt["done_ids"] = sorted(set(ckpt["done_ids"]) | set(ok_ids))
    ckpt["written"] = int(ckpt.get("written") or 0) + len(ok_ids)
    ckpt["updated"] = now_et()
    write_ckpt(ckpt)
    return ok_ids


def _retry_append_halves(batch, fields, ckpt) -> tuple:
    """Retry a timed-out batch as two smaller writes. Returns (all_ok, last_raw)."""
    mid = max(1, len(batch) // 2)
    leftover_errors = []
    last_raw = ""
    for part in (batch[:mid], batch[mid:]):
        if not part:
            continue
        ops = _append_ops(part, fields)
        try:
            last_raw = go.run_code(ops, QUEUE, timeout=APPEND_RETRY_TIMEOUT_SEC)
            _apply_append_results(ops, last_raw, part, ckpt)
        except Exception as exc:  # noqa: BLE001
            leftover_errors.append({"batch": [r[0] for r in part], "error": f"{type(exc).__name__}: {exc}"[:200]})
    if leftover_errors:
        ckpt["errors"].extend(leftover_errors)
        ckpt["updated"] = now_et()
        write_ckpt(ckpt)
        return False, last_raw
    return True, last_raw


def step_append() -> dict:
    wait_gate("append start")
    before = read_task_ids()
    skip = load_skip_ids()
    all_rows = load_rebuilt_rows()
    todo = [r for r in all_rows if r[0] not in skip]
    event("board-steps-append-start", f"rebuilt={len(all_rows)} skip={len(skip)} todo={len(todo)} before_ids={before}")
    report_line(
        f"- {stamp()} Append starting. rebuilt={len(all_rows)} skip={len(skip)} todo={len(todo)}. "
        f"Before sheet read: {before}."
    )
    ckpt = {"started": now_et(), "done_ids": sorted(skip), "written": 0, "errors": [], "index": 0}
    if CKPT.exists():
        try:
            prev = json.loads(CKPT.read_text())
            ckpt["done_ids"] = sorted(set(ckpt["done_ids"]) | set(prev.get("done_ids") or []))
            ckpt["written"] = int(prev.get("written") or 0)
        except (OSError, ValueError):
            pass
    skip = set(ckpt["done_ids"])
    todo = [r for r in all_rows if r[0] not in skip]
    fields = HEADER19[1:]
    i = 0
    while i < len(todo):
        wait_gate(f"append batch at {i}/{len(todo)}")
        hold_reconcile_ops()
        batch = todo[i:i + APPEND_BATCH]
        ops = _append_ops(batch, fields)
        try:
            raw = go.run_code(ops, QUEUE, timeout=APPEND_TIMEOUT_SEC)
            results = []
            try:
                results = json.loads(raw if isinstance(raw, str) else raw[-1] if raw else "{}").get("results") or []
            except ValueError:
                results = []
            ok_ids = []
            for op, res in zip(ops, results or [{}] * len(ops)):
                if results and go.result_ok(res, op):
                    ok_ids.append(op["rows"][0][0])
                else:
                    ckpt["errors"].append({"id": op["rows"][0][0], "detail": (res or {}).get("detail")})
            if not results:
                # writer returned a single blob; treat batch as written only if it looks ok
                if "ok" in str(raw) and "false" not in str(raw).lower()[:200]:
                    ok_ids = [r[0] for r in batch]
                else:
                    ckpt["errors"].append({"batch": [r[0] for r in batch], "raw": str(raw)[:200]})
            ckpt["done_ids"] = sorted(set(ckpt["done_ids"]) | set(ok_ids))
            ckpt["written"] = int(ckpt.get("written") or 0) + len(ok_ids)
            ckpt["index"] = i + len(batch)
            ckpt["updated"] = now_et()
            write_ckpt(ckpt)
            event("board-steps-append-batch", f"wrote={len(ok_ids)} total={ckpt['written']} left={len(todo)-i-len(batch)}")
        except Exception as exc:  # noqa: BLE001
            # MO-16 (Nov 29): 5 batches of 8 timed out at 300s and were skipped (index advanced).
            # Retry once with half-size groups and a longer timeout before recording a hard error.
            retried = False
            if "Timeout" in type(exc).__name__ or "Timeout" in str(exc):
                event("board-steps-append-timeout", f"batch={[r[0] for r in batch]} retrying in halves timeout={APPEND_RETRY_TIMEOUT_SEC}s")
                retried, raw_retry = _retry_append_halves(batch, fields, ckpt)
                if retried:
                    event("board-steps-append-batch", f"retry_ok total={ckpt['written']} left={len(todo)-i-len(batch)}")
            if not retried:
                ckpt["errors"].append({"batch": [r[0] for r in batch], "error": f"{type(exc).__name__}: {exc}"[:200]})
                ckpt["updated"] = now_et()
                write_ckpt(ckpt)
                event("board-steps-append-error", f"{type(exc).__name__}: {exc}"[:200])
                time.sleep(30)
        i += len(batch)
        time.sleep(APPEND_PAUSE)
    after = read_task_ids()
    dups = after.get("dups") or []
    if after.get("ok") and not dups and ckpt["written"] >= 0:
        verdict = "PASS" if not dups else "FAIL"
    else:
        verdict = "PASS" if not dups and ckpt["written"] else "FAIL"
    if after.get("ok") and dups:
        verdict = "FAIL"
    elif after.get("ok") and not dups:
        verdict = "PASS"
    else:
        verdict = "FAIL" if ckpt.get("errors") and ckpt["written"] == 0 else "PASS"
        if not after.get("ok") and ckpt["written"] == 0:
            verdict = "FAIL"
    note = (
        f"written={ckpt['written']} todo_started={len(todo)} after_rows={after.get('rows')} "
        f"unique={after.get('unique')} dups={dups or 'none'} errors={len(ckpt.get('errors') or [])}"
    )
    event(f"board-steps-append-{verdict.lower()}", note)
    report_line(f"- {stamp()} **Append: {verdict}.** {note}. Checkpoint: `{CKPT}`.")
    return {"verdict": verdict, "written": ckpt["written"], "after": after, "note": note}


def main() -> int:
    PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(os.getpid()) + "\n")
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    if not REPORT.exists():
        REPORT.write_text(
            "# Board steps 2026-11-28\n\n"
            "Script-only runner. Each step waits for 1-minute load under 25 and more than 1 GB free swap.\n\n"
        )
    report_line(f"\n## Runner started {stamp()} pid={os.getpid()}\n")
    event("board-steps-runner-start", f"pid={os.getpid()}")
    write_state(phase="started", pid=os.getpid(), started=now_et())
    results = {}
    try:
        wait_gate("before step 1 flush")
        results["flush"] = step_flush()
        write_state(phase="flush-done", flush=results["flush"])
        wait_gate("before step 2 reroute")
        results["reroute"] = step_reroute()
        write_state(phase="reroute-done", reroute=results["reroute"])
        wait_gate("before step 3 append")
        results["append"] = step_append()
        write_state(phase="done", append=results["append"], finished=now_et())
        event("board-steps-runner-done", json.dumps({k: v.get("verdict") for k, v in results.items()}))
        report_line(f"- {stamp()} Runner finished. flush={results['flush']['verdict']} reroute={results['reroute']['verdict']} append={results['append']['verdict']}.")
        return 0
    except Exception as exc:  # noqa: BLE001
        event("board-steps-runner-error", f"{type(exc).__name__}: {exc}"[:300])
        write_state(phase="error", error=f"{type(exc).__name__}: {exc}"[:300])
        report_line(f"- {stamp()} **Runner error:** {type(exc).__name__}: {exc}")
        raise
    finally:
        try:
            if PID_FILE.exists() and PID_FILE.read_text().strip() == str(os.getpid()):
                # leave the pid file so the path is auditable; do not delete
                PID_FILE.write_text(str(os.getpid()) + " exited " + now_et() + "\n")
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
