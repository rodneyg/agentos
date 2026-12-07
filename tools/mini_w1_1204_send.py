#!/usr/bin/env python3
"""One-shot sender for Mac Mini wave 1 rewrite emails (MINI-W1-1204).

Rodney 2026-12-04 21:00 ET: "Yes, send both rewrites" (also 20:52 ET
"Yes, send both"). Sends the exact approved bodies to Michael Ash and
Eddie Vasy in the 6:01 AM ET Dec 5 window. Never uses --skip-check.
Never sends before each row's send_at. Checks Gmail Sent first.

  python3 tools/mini_w1_1204_send.py --dry-run
  python3 tools/mini_w1_1204_send.py --dry-run --as-of '2026-12-05 06:01'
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
OPEN = dt.datetime(2026, 12, 5, 6, 0, tzinfo=ET)
WINDOW_END = dt.datetime(2026, 12, 5, 6, 30, tzinfo=ET)
TASK = "MINI-W1-1204"
LOG = Q / "demand" / "oneshots" / "mini-w1-1204.log"
MARKER_DIR = Q / "demand" / "oneshots"
MANIFEST = MARKER_DIR / "mini-w1-1204-manifest.tsv"
MANIFEST_FIELDS = ["sent_at_et", "task", "to", "subject", "status", "gmail_message_id", "gmail_thread_id", "note"]

import send_queue  # noqa: E402


def now_et() -> dt.datetime:
    env = os.environ.get("AQ_CONTACT_AS_OF") or os.environ.get("AQ_SEND_AS_OF")
    if env:
        env = env.strip()
        if env.lower() == "now":
            return dt.datetime.now(ET)
        if "T" not in env and len(env) >= 16:
            return dt.datetime.fromisoformat(env[:16]).replace(tzinfo=ET)
        return dt.datetime.fromisoformat(env).astimezone(ET)
    return dt.datetime.now(ET)


def in_test_mode() -> bool:
    return bool(os.environ.get("AQ_MINIW1_TEST"))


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


def _subject_match(got: str, want: str) -> bool:
    def norm(s: str) -> str:
        s = (s or "").strip().casefold()
        if s.lower().startswith("re:"):
            s = s[3:].strip()
        return " ".join(s.split())
    return norm(got) == norm(want)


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
    if got and _subject_match(got, subject):
        return True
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
        note,
    ])
    with MANIFEST.open("a", encoding="utf-8") as f:
        if new:
            f.write("\t".join(MANIFEST_FIELDS) + "\n")
        f.write(line + "\n")


def queue_rows() -> list[dict]:
    _fields, rows = send_queue.load_queue()
    return [r for r in rows if (r.get("task") or "").strip() == TASK
            and (r.get("status") or "").strip().casefold() in {"queued", "held-draft"}]


def body_for(row: dict) -> Path | None:
    p = send_queue.body_file_for(row)
    if p is not None:
        return p
    to = (row.get("to") or "").strip()
    task = (row.get("task") or "").strip()
    first = to.split(",")[0].strip()
    for key in (to, first):
        path = Q / "send-queue-bodies" / f"{task}-{key.lower().replace('@', '_at_')}.txt"
        if path.is_file():
            return path
    return None


def check_row(row: dict, body_path: Path, as_of: dt.datetime) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["AQ_CONTACT_AS_OF"] = as_of.strftime("%Y-%m-%d %H:%M")
    args = [sys.executable, str(Q / "tools" / "send_queue.py"), "check",
            "--to", row.get("to") or "", "--subject", row.get("subject") or "",
            "--body-file", str(body_path), "--task", row.get("task") or ""]
    return subprocess.run(args, cwd=str(Q), env=env, capture_output=True, text=True)


def consider_row(row: dict, dry: bool) -> str:
    to, subject, task = row.get("to") or "", row.get("subject") or "", row.get("task") or ""
    when = send_queue.parse_et(row.get("send_at_et") or "")
    when_s = when.strftime("%Y-%m-%d %H:%M ET") if when else "?"
    body_path = body_for(row)
    log(f"consider {task} to={to} at={when_s} subject={subject!r}")
    auth_ok, auth_why = send_queue.send_authorization(row)
    if not auth_ok:
        log(f"HOLD {auth_why}")
        return "hold"
    if not body_path:
        log(f"STOP no body file for {to}")
        return "fail"
    body = body_path.read_text(encoding="utf-8")
    try:
        import send_body_guard
        vok, vwhy = send_body_guard.verify_row(row, body)
        if not vok:
            log(f"HOLD body checksum failed for {to}: {vwhy}")
            return "hold"
        log(f"body checksum ok for {to}: {vwhy}")
    except Exception as exc:  # noqa: BLE001
        log(f"HOLD body checksum error for {to}: {exc}")
        return "hold"
    as_of = when or now_et()
    if not in_test_mode():
        chk = check_row(row, body_path, as_of)
        out = ((chk.stderr or "") + "\n" + (chk.stdout or "")).strip()
        log(f"check exit {chk.returncode}: {out[-400:]}")
        if chk.returncode != 0:
            if dry:
                append_manifest(row, "dry-hold", note=f"check exit {chk.returncode}: {out[-300:]}")
            return "hold"
    if dry:
        log(f"DRY-RUN would send {task} to {to} at {when_s}")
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
    result = gmail({"mode": "send", "to": to, "subject": subject, "body": body, "task": task}, timeout=300)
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
        tid = str(result.get("thread_id") or mid)
        subprocess.run([sys.executable, str(Q / "tools" / "send_queue.py"), "record-sent",
                        "--to", to, "--subject", subject, "--task", task,
                        "--message-id", mid, "--thread-id", tid], cwd=str(Q))
        marker = MARKER_DIR / f"mini-w1-{to.replace('@', '_at_')}.sent"
        marker.write_text(json.dumps(result, indent=1) + "\n")
        append_manifest(row, "sent", mid, tid, note="sent by mini-w1-1204 job")
        return "sent"
    log(f"FAIL send to {to}: {result}")
    append_manifest(row, "fail", note=str(result)[:300])
    return "fail"


def sleep_until(target: dt.datetime) -> None:
    if in_test_mode() or os.environ.get("AQ_MINIW1_NOSLEEP"):
        return
    while True:
        remaining = (target - dt.datetime.now(ET)).total_seconds()
        if remaining <= 0:
            return
        time.sleep(min(remaining, 30))


def acquire_run_lock():
    MARKER_DIR.mkdir(parents=True, exist_ok=True)
    path = MARKER_DIR / "mini-w1-1204.lock"
    fh = path.open("a+")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    return fh


def run(dry: bool, as_of: dt.datetime | None = None) -> int:
    if as_of is not None:
        os.environ["AQ_CONTACT_AS_OF"] = as_of.strftime("%Y-%m-%d %H:%M")
    now = now_et()
    log(f"start dry={dry} now={now.strftime('%Y-%m-%d %H:%M ET')}")
    rows = sorted(queue_rows(), key=lambda r: r.get("send_at_et") or "")
    if not rows:
        log("no queued MINI-W1-1204 rows")
        return 0
    if dry:
        failures = holds = oks = 0
        for row in rows:
            outcome = consider_row(row, dry=True)
            if outcome == "fail":
                failures += 1
            elif outcome == "hold":
                holds += 1
            elif outcome == "dry":
                oks += 1
        log(f"done dry-run rows={len(rows)} check_ok={oks} check_hold={holds} failures={failures}")
        return 1 if failures else 0
    if now < OPEN and not in_test_mode():
        log(f"sleep until window open {OPEN.strftime('%Y-%m-%d %H:%M ET')}")
        sleep_until(OPEN)
    lock_fh = acquire_run_lock()
    if lock_fh is None:
        log("blocked: another mini-w1 sender already holds the lock")
        return 0
    try:
        failures = 0
        seen: set[tuple[str, str]] = set()
        while True:
            now = now_et()
            if now > WINDOW_END:
                log("window closed; exiting")
                break
            upcoming = []
            due = []
            for row in queue_rows():
                key = ((row.get("to") or ""), (row.get("subject") or ""))
                if key in seen:
                    continue
                when = send_queue.parse_et(row.get("send_at_et") or "")
                if when is None:
                    continue
                if when > now:
                    upcoming.append((when, row))
                else:
                    due.append((when, row))
            due.sort(key=lambda item: item[0])
            if due:
                for when, row in due:
                    key = ((row.get("to") or ""), (row.get("subject") or ""))
                    outcome = consider_row(row, dry=False)
                    if outcome == "retry":
                        failures += 1
                        continue
                    seen.add(key)
                    if outcome in {"fail", "hold"}:
                        failures += 1
                continue
            if not upcoming:
                break
            upcoming.sort(key=lambda item: item[0])
            next_when, _ = upcoming[0]
            log(f"sleep until {next_when.strftime('%Y-%m-%d %H:%M ET')}")
            if in_test_mode() or os.environ.get("AQ_MINIW1_NOSLEEP"):
                break
            sleep_until(next_when)
        log(f"done failures={failures}")
        return 1 if failures else 0
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        lock_fh.close()


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--as-of", default="")
    args = p.parse_args(argv)
    as_of = None
    if args.as_of:
        as_of = now_et() if args.as_of.strip().lower() == "now" else dt.datetime.fromisoformat(args.as_of).replace(tzinfo=ET)
    return run(dry=args.dry_run, as_of=as_of)


if __name__ == "__main__":
    sys.exit(main())
