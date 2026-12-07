#!/usr/bin/env python3
"""One-shot sender for institutional wave 1 (INST-W1-1204).

Rodney t2275u, Dec 4 8:44 PM ET: "pick the best decisions." Chief of Staff
authorized rows 1-11 and row 13 (Burien no-bid). Row 12 (IACET) is canceled.

Launchd starts this Mon Dec 7 2026 at 9:05 AM ET so it can honor each row's
send_at (9:15 AM to 12:30 PM ET). It sleeps until each due send_at, never
bursts, never sends before the scheduled instant, never sends IACET, checks
Gmail Sent before every send, and records Gmail message ids to
demand/oneshots/inst-w1-1204-manifest.tsv.

  python3 tools/inst_w1_1204_send.py --dry-run
  python3 tools/inst_w1_1204_send.py --dry-run --as-of '2026-12-07 09:15'
  python3 tools/inst_w1_1204_send.py --dry-run --as-of now
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
Q = Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))
sys.path.insert(0, str(Q / "tools"))

NODE = "/opt/homebrew/bin/node" if Path("/opt/homebrew/bin/node").exists() else "node"
GMAIL = Q / "tools" / "gmail_web_send.mjs"
OPEN = dt.datetime(2026, 12, 7, 9, 0, tzinfo=ET)
WINDOW_START = dt.datetime(2026, 12, 7, 9, 15, tzinfo=ET)
WINDOW_END = dt.datetime(2026, 12, 7, 12, 45, tzinfo=ET)
TASK = "INST-W1-1204"
LABEL = "com.exampleowner.demand.inst-w1-1204"
LOG = Q / "demand" / "oneshots" / "inst-w1-1204.log"
MARKER_DIR = Q / "demand" / "oneshots"
MANIFEST = MARKER_DIR / "inst-w1-1204-manifest.tsv"
MANIFEST_FIELDS = ["sent_at_et", "task", "to", "subject", "status", "gmail_message_id", "gmail_thread_id", "note"]

import send_queue  # noqa: E402
import presend_gate  # noqa: E402


def now_et() -> dt.datetime:
    env = os.environ.get("AQ_CONTACT_AS_OF") or os.environ.get("AQ_SEND_AS_OF")
    if env:
        env = env.strip()
        if env.lower() == "now":
            return dt.datetime.now(ET)
        if "T" not in env and len(env) == 16:
            return dt.datetime.fromisoformat(env).replace(tzinfo=ET)
        return dt.datetime.fromisoformat(env).astimezone(ET)
    return dt.datetime.now(ET)


def in_test_mode() -> bool:
    return bool(os.environ.get("AQ_INSTW1_TEST"))


def log(msg: str) -> None:
    line = f"{now_et().strftime('%Y-%m-%d %H:%M:%S ET')} {msg}"
    print(line, flush=True)
    if in_test_mode():
        return
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def gmail(req: dict, timeout: int = 240) -> dict:
    p = subprocess.run([NODE, str(GMAIL)], input=json.dumps(req), capture_output=True, text=True, timeout=timeout)
    try:
        return json.loads((p.stdout or "").strip().splitlines()[-1])
    except Exception:
        return {"ok": False, "error": f"no output rc={p.returncode} {(p.stderr or '')[-200:]}"}


def meta_for(row: dict) -> dict:
    to = (row.get("to") or "").strip()
    task = (row.get("task") or "").strip()
    addr = to.lower().replace("@", "_at_")
    p = Q / "send-queue-bodies" / f"{task}-{addr}.meta.json"
    if not p.is_file():
        # Fall back to the first address only.
        first = to.split(",")[0].strip()
        p = Q / "send-queue-bodies" / f"{task}-{first.lower().replace('@', '_at_')}.meta.json"
    if p.is_file():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def body_for(row: dict) -> Path | None:
    p = send_queue.body_file_for(row)
    if p is not None:
        return p
    to = (row.get("to") or "").strip()
    task = (row.get("task") or "").strip()
    first = to.split(",")[0].strip()
    cands = [
        Q / "send-queue-bodies" / f"{task}-{to.lower().replace('@', '_at_')}.txt",
        Q / "send-queue-bodies" / f"{task}-{first.lower().replace('@', '_at_')}.txt",
    ]
    for path in cands:
        if path.is_file():
            return path
    return None


def build_send_req(row: dict, body: str) -> dict:
    meta = meta_for(row)
    to = (row.get("to") or "").strip()
    req = {
        "mode": "send",
        "to": to,
        "subject": row.get("subject") or "",
        "body": body,
        "task": row.get("task") or "",
    }
    cc = (meta.get("cc") or "").strip()
    if cc and cc.lower() not in to.lower():
        req["to"] = to + "," + cc
        req["cc"] = cc
    thread_id = (meta.get("thread_id") or "").strip()
    reply_to = (meta.get("reply_to_message_id") or "").strip()
    if meta.get("reply") or thread_id or reply_to:
        req["is_reply"] = True
        if thread_id:
            req["thread_id"] = thread_id
        if reply_to:
            req["in_reply_to"] = reply_to
    return req


def queue_rows() -> list[dict]:
    _fields, rows = send_queue.load_queue()
    return [r for r in rows if (r.get("task") or "").strip() == TASK]


def holds_by_key() -> dict[tuple[str, str, str], dict]:
    out: dict[tuple[str, str, str], dict] = {}
    for hold in send_queue.load_holds():
        if (hold.get("task") or "").strip() != TASK:
            continue
        out[send_queue.hold_key(hold)] = hold
    return out


def is_canceled(row: dict) -> bool:
    status = (row.get("status") or "").strip().casefold()
    if status in {"canceled", "cancelled", "retired", "superseded"}:
        return True
    reason = (row.get("hold_reason") or "") + " " + (row.get("resume_condition") or "")
    return "iacet no-go" in reason.casefold() or "row 12" in reason.casefold() and "canceled" in reason.casefold()


def is_authorized_row(row: dict, as_of: dt.datetime, holds: dict | None = None) -> bool:
    """True if this job may send the row at as_of. Never includes IACET."""
    if (row.get("task") or "").strip() != TASK:
        return False
    if is_canceled(row):
        return False
    status = (row.get("status") or "").strip().casefold()
    if status not in {"queued", "held-draft"}:
        return False
    auth_ok, _why = send_queue.send_authorization(row)
    if not auth_ok:
        return False
    when = send_queue.parse_et(row.get("send_at_et") or "")
    if when is None:
        return False
    hold = (holds or holds_by_key()).get(send_queue.hold_key(row)) or {}
    if is_canceled(hold):
        return False
    reason = hold.get("hold_reason") or row.get("hold_reason") or ""
    resume = hold.get("resume_condition") or row.get("resume_condition") or ""
    if presend_gate.no_auto_release(reason, resume):
        return False
    if status == "held-draft":
        probe = dict(hold or row)
        probe.setdefault("hold_reason", reason)
        probe.setdefault("resume_condition", resume)
        probe.setdefault("release_at_et", hold.get("release_at_et") or row.get("release_at_et") or row.get("send_at_et") or "")
        if not send_queue.should_release_hold(probe, as_of):
            return False
    return True


def sort_key(row: dict, now: dt.datetime):
    when = send_queue.parse_et(row.get("send_at_et") or "") or now
    return (when, (row.get("to") or "").lower())


def due_rows(now: dt.datetime) -> list[dict]:
    holds = holds_by_key()
    out = []
    for row in queue_rows():
        when = send_queue.parse_et(row.get("send_at_et") or "")
        if when is not None and now < when:
            continue
        if not is_authorized_row(row, now, holds):
            continue
        out.append(row)
    return sorted(out, key=lambda r: sort_key(r, now))


def planned_rows() -> list[dict]:
    """Rows this job would send, evaluated at each row's own send_at (no side effects)."""
    holds = holds_by_key()
    out = []
    for row in queue_rows():
        when = send_queue.parse_et(row.get("send_at_et") or "")
        as_of = when or WINDOW_START
        if when is not None and when < OPEN:
            continue
        if not is_authorized_row(row, as_of, holds):
            continue
        out.append(row)
    return sorted(out, key=lambda r: sort_key(r, WINDOW_START))


def _subject_match(got: str, want: str) -> bool:
    return send_queue.normalize_subject(got or "") == send_queue.normalize_subject(want or "")


def already_sent(to: str, subject: str, attempts: int = 3) -> list:
    last = None
    addr = to.split(",")[0].strip()
    for i in range(attempts):
        r = gmail({"mode": "sent-search", "to": addr, "subject": subject}, timeout=180)
        if r.get("ok"):
            rows = r.get("rows") or []
            return [row for row in rows if _subject_match(row.get("subject") or "", subject)]
        last = r
        err = str(r.get("error") or r)
        if "own tab not found" in err or "did not load" in err:
            time.sleep(4 + i * 4)
            continue
        raise RuntimeError("sent-search failed: " + str(r)[:240])
    raise RuntimeError("sent-search failed: " + str(last)[:240])


def sent_subject_matches(result: dict, subject: str) -> bool:
    got = result.get("subject") or ""
    if got:
        return _subject_match(got, subject)
    for row in result.get("rows") or []:
        if _subject_match(row.get("subject") or "", subject):
            return True
    return False


def append_manifest(row: dict, status: str, mid: str = "", tid: str = "", note: str = "") -> None:
    MARKER_DIR.mkdir(parents=True, exist_ok=True)
    new = not MANIFEST.exists() or MANIFEST.stat().st_size == 0
    line = "\t".join([
        now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
        row.get("task") or TASK,
        row.get("to") or "",
        row.get("subject") or "",
        status,
        mid,
        tid,
        note.replace("\t", " ").replace("\n", " ")[:400],
    ])
    with MANIFEST.open("a", encoding="utf-8") as f:
        if new:
            f.write("\t".join(MANIFEST_FIELDS) + "\n")
        f.write(line + "\n")


def check_row(row: dict, body_path: Path, as_of: dt.datetime) -> subprocess.CompletedProcess:
    to, subject, task = row.get("to") or "", row.get("subject") or "", row.get("task") or ""
    meta = meta_for(row)
    env = os.environ.copy()
    env["AQ_CONTACT_AS_OF"] = as_of.strftime("%Y-%m-%d %H:%M")
    first = to.split(",")[0].strip()
    meta_path = Q / "send-queue-bodies" / f"{task}-{to.strip().lower().replace('@','_at_')}.meta.json"
    if not meta_path.is_file():
        meta_path = Q / "send-queue-bodies" / f"{task}-{first.lower().replace('@','_at_')}.meta.json"
    if meta_path.is_file():
        env["AQ_OUTREACH_META"] = str(meta_path)
    args = [sys.executable, str(Q / "tools" / "send_queue.py"), "check",
            "--to", to, "--subject", subject, "--body-file", str(body_path), "--task", task]
    if meta.get("reply") or meta.get("thread_id"):
        args.append("--reply")
        if meta.get("thread_id"):
            args.extend(["--thread-id", str(meta.get("thread_id"))])
    return subprocess.run(args, cwd=str(Q), env=env, capture_output=True, text=True)


def consider_row(row: dict, dry: bool, run_check: bool = True) -> str:
    to, subject, task = row.get("to") or "", row.get("subject") or "", row.get("task") or ""
    when = send_queue.parse_et(row.get("send_at_et") or "")
    when_s = when.strftime("%Y-%m-%d %H:%M ET") if when else "?"
    body_path = body_for(row)
    log(f"consider {task} to={to} at={when_s} subject={subject!r} body={body_path}")
    auth_ok, auth_why = send_queue.send_authorization(row)
    if not auth_ok:
        log(f"HOLD {auth_why}")
        return "hold"
    if not body_path:
        log(f"STOP no body file for {to}")
        return "fail"
    try:
        import send_body_guard
        vok, vwhy = send_body_guard.verify_row(row, body_text=body_path.read_text(encoding="utf-8"), queue=Q)
        if not vok:
            log(f"HOLD body checksum failed for {to}: {vwhy}")
            return "hold"
        log(f"body checksum ok for {to}: {vwhy}")
    except Exception as exc:  # noqa: BLE001
        log(f"HOLD body checksum error for {to}: {exc}")
        return "hold"
    as_of = when or now_et()
    if as_of < OPEN:
        as_of = WINDOW_START
    if run_check and not in_test_mode():
        chk = check_row(row, body_path, as_of)
        if chk.returncode != 0:
            err = ((chk.stderr or chk.stdout) or "").strip()[-300:]
            log(f"HOLD check exit {chk.returncode}: {err}")
            if dry:
                append_manifest(row, "dry-hold", note=f"check exit {chk.returncode}: {err}")
            return "hold"
    if dry:
        log(f"DRY-RUN would send {task} to {to} at {when_s} subject={subject!r}")
        append_manifest(row, "dry-ok", note=f"would send at {when_s}")
        return "dry"
    try:
        sent_rows = already_sent(to, subject)
    except Exception as exc:
        log(f"RETRY sent-search error for {to}: {exc}")
        return "retry"
    if sent_rows:
        mid = sent_rows[0].get("id") or ""
        log(f"SKIP already in Sent {to}: {sent_rows[0]}")
        subprocess.run([sys.executable, str(Q / "tools" / "send_queue.py"), "record-sent",
                        "--to", to, "--subject", subject, "--task", task,
                        "--message-id", mid], cwd=str(Q))
        append_manifest(row, "already-sent", mid, note="already in Gmail Sent; job did not resend")
        return "skip"
    env = os.environ.copy()
    env["AQ_CONTACT_AS_OF"] = as_of.strftime("%Y-%m-%d %H:%M")
    rsv = subprocess.run(
        [sys.executable, str(Q / "tools" / "send_queue.py"), "reserve",
         "--to", to, "--subject", subject, "--body-file", str(body_path), "--task", task],
        cwd=str(Q), env=env, capture_output=True, text=True,
    )
    if rsv.returncode != 0:
        log(f"HOLD reserve exit {rsv.returncode}: {(rsv.stderr or rsv.stdout)[-300:]}")
        append_manifest(row, "hold", note=f"reserve exit {rsv.returncode}")
        return "hold"
    body = body_path.read_text(encoding="utf-8")
    req = build_send_req(row, body)
    result = gmail(req, timeout=300)
    log(f"send result {json.dumps(result)[:400]}")
    if result.get("error") == "already-in-sent" and not sent_subject_matches(result, subject):
        log(f"FAIL already-in-sent subject mismatch for {to}: {result}")
        append_manifest(row, "fail", note="already-in-sent subject mismatch")
        return "fail"
    if result.get("sent") or result.get("error") == "already-in-sent":
        mid = str(result.get("id") or result.get("message_id") or (result.get("rows") or [{}])[0].get("id") or "")
        if not mid:
            log(f"FAIL send to {to} reported sent but no Gmail message id: {result}")
            append_manifest(row, "fail", note="sent with no Gmail message id")
            return "fail"
        if result.get("sent") and result.get("subject") and not sent_subject_matches(result, subject):
            log(f"FAIL Sent confirmation subject mismatch for {to}: {result}")
            append_manifest(row, "fail", mid, note="Sent confirmation subject mismatch")
            return "fail"
        tid = str(result.get("thread_id") or mid)
        subprocess.run([sys.executable, str(Q / "tools" / "send_queue.py"), "record-sent",
                        "--to", to, "--subject", subject, "--task", task,
                        "--message-id", mid, "--thread-id", tid], cwd=str(Q))
        marker = MARKER_DIR / f"inst-w1-{to.split(',')[0].replace('@','_at_')}.sent"
        marker.write_text(json.dumps(result, indent=1) + "\n")
        append_manifest(row, "sent", mid, tid, note="sent by inst-w1-1204 job")
        return "sent"
    log(f"FAIL send to {to}: {result}")
    append_manifest(row, "fail", note=str(result)[:300])
    return "fail"


def acquire_run_lock():
    MARKER_DIR.mkdir(parents=True, exist_ok=True)
    path = MARKER_DIR / "inst-w1-1204.lock"
    fh = path.open("a+")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    return fh


def sleep_until(target: dt.datetime) -> None:
    if in_test_mode() or os.environ.get("AQ_INSTW1_NOSLEEP"):
        return
    while True:
        remaining = (dt.datetime.now(ET) - dt.datetime.now(ET)).total_seconds()
        remaining = (target - dt.datetime.now(ET)).total_seconds()
        if remaining <= 0:
            return
        time.sleep(min(remaining, 30))


def run(dry: bool, as_of: dt.datetime | None = None, run_check: bool = True) -> int:
    if as_of is not None:
        os.environ["AQ_CONTACT_AS_OF"] = as_of.strftime("%Y-%m-%d %H:%M")
    now = now_et()
    if not in_test_mode():
        LOG.parent.mkdir(parents=True, exist_ok=True)
    log(f"start dry={dry} now={now.strftime('%Y-%m-%d %H:%M ET')}")
    if (not dry) and now < OPEN:
        log("blocked: before Mon Dec 7 9:00 AM ET, nothing sent")
        return 0

    if dry:
        due_now = due_rows(now)
        planned = planned_rows()
        log(f"releasable_now={len(due_now)}")
        log(f"releasable_monday={len(planned)}")
        for row in planned:
            when = send_queue.parse_et(row.get("send_at_et") or "")
            when_s = when.strftime("%Y-%m-%d %H:%M ET") if when else "?"
            log(f"  planned {when_s} to={row.get('to')} subject={(row.get('subject') or '')[:80]!r}")
        failures = 0
        holds = 0
        oks = 0
        for row in planned:
            outcome = consider_row(row, dry=True, run_check=run_check)
            if outcome == "fail":
                failures += 1
            elif outcome == "hold":
                holds += 1
            elif outcome == "dry":
                oks += 1
        log(f"done dry-run releasable_now={len(due_now)} releasable_monday={len(planned)} check_ok={oks} check_hold={holds} failures={failures}")
        return 1 if failures else 0

    lock_fh = acquire_run_lock()
    if lock_fh is None:
        log("blocked: another inst-w1 sender already holds the lock; exiting so it can finish")
        return 0
    try:
        return _run_body(now)
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        lock_fh.close()


def _run_body(now: dt.datetime) -> int:
    # Do not call global release_holds: that would promote unrelated tasks.
    failures = 0
    seen: set[tuple[str, str, str]] = set()
    while True:
        now = now_et()
        holds = holds_by_key()
        upcoming: list[tuple[dt.datetime, dict]] = []
        due: list[dict] = []
        for row in queue_rows():
            key = (row.get("to") or "", row.get("subject") or "", row.get("task") or "")
            if key in seen:
                continue
            when = send_queue.parse_et(row.get("send_at_et") or "")
            if when is None:
                continue
            if when > now:
                if is_authorized_row(row, when, holds):
                    upcoming.append((when, row))
                continue
            if is_authorized_row(row, now, holds):
                due.append(row)
        due.sort(key=lambda r: sort_key(r, now))
        if due:
            log(f"{len(due)} due candidate(s)")
            for row in due:
                key = (row.get("to") or "", row.get("subject") or "", row.get("task") or "")
                outcome = consider_row(row, dry=False)
                if outcome == "retry":
                    log(f"will retry {key[0]} later in this run (transient sent-search error)")
                    failures += 1
                    continue
                seen.add(key)
                if outcome in {"fail", "hold"}:
                    failures += 1
            continue
        if not upcoming:
            break
        upcoming.sort(key=lambda item: item[0])
        next_when, _next_row = upcoming[0]
        if now > WINDOW_END:
            log("Monday window closed; later rows left for the next launchd start")
            break
        if (next_when - now).total_seconds() > 3 * 3600:
            log(f"next send_at {next_when.strftime('%Y-%m-%d %H:%M ET')} is more than 3h away; exiting until the next launchd start")
            break
        log(f"sleep until {next_when.strftime('%Y-%m-%d %H:%M ET')}")
        if in_test_mode() or os.environ.get("AQ_INSTW1_NOSLEEP"):
            break
        sleep_until(next_when)
    log(f"done failures={failures}")
    return 1 if failures else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--as-of", default="", help="ET timestamp for dry-run, or 'now'")
    p.add_argument("--skip-check", action="store_true", help="dry-run: count releasable rows without running send_queue check")
    args = p.parse_args(argv)
    as_of = None
    if args.as_of:
        if args.as_of.strip().lower() == "now":
            as_of = dt.datetime.now(ET)
        else:
            os.environ["AQ_CONTACT_AS_OF"] = args.as_of.strip()
            as_of = now_et()
    return run(dry=args.dry_run, as_of=as_of, run_check=not args.skip_check)


if __name__ == "__main__":
    raise SystemExit(main())
