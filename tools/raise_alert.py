#!/usr/bin/env python3
"""Write a system-failure alert that reaches Rodney and the Chief of Staff.

Standing rule (Rodney, Nov 20 2026 3:39 PM ET): alerts must never live only in
a log file. This helper writes ALERT-<kind>.txt and ALERT-<kind>.flag (the
monitor brief prints every ALERT-*.flag at the top for Chief of Staff) plus
ESCALATIONS.md and alerts.log. It also texts Rodney's own number through
tools/imsg_send.sh, at most once per kind per 30 minutes.

Tests pass --imsg with a mock script and --no-imsg so osascript is never called.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import subprocess
import time
from pathlib import Path

ET = dt.timezone(dt.timedelta(hours=-5))
RODNEY_SELF = "+15555550103"
COOLDOWN_SEC = 30 * 60

# 8:00 PM ET through 8:00 AM ET: write flags, do not iMessage Rodney except
# the 4:50 AM morning proof (kind MORNING-PROOF). Routine IDLE/CAPACITY/STALL
# texts would interrupt the autonomy-test quiet window.
QUIET_START = dt.time(20, 0)
QUIET_END = dt.time(8, 0)
ALLOW_OVERNIGHT_IMSG = {"MORNING-PROOF"}


def overnight_quiet(now=None, kind: str = "") -> bool:
    """True when an iMessage to Rodney must be skipped (flags still written)."""
    norm = str(kind or "").strip().upper().replace("_", "-")
    if norm in ALLOW_OVERNIGHT_IMSG:
        return False
    t = now_et(now).time()
    return t >= QUIET_START or t < QUIET_END


KINDS = ("STALL", "DEAD", "DEADLINE", "IDLE", "GEMINI-QUOTA", "FIFO-HEAD", "CHROME", "SPOTLIGHT")


def now_et(now=None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(tz=ET)
    if now.tzinfo is None:
        return now.replace(tzinfo=ET)
    return now.astimezone(ET)


def stamp(now=None) -> str:
    return now_et(now).strftime("%Y-%m-%d %H:%M:%S ET")


def append_log(path: Path, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line if line.endswith("\n") else line + "\n")


def _cooldown_ok(queue: Path, kind: str, cooldown_sec: int, now=None) -> bool:
    flag = Path(queue) / f"ALERT-{kind}.flag"
    if not flag.exists():
        return True
    now_ts = now_et(now).timestamp()
    try:
        first = flag.read_text(encoding="utf-8").split("\t", 1)[0].strip()
        last = float(first)
    except (OSError, ValueError):
        return True
    return (now_ts - last) >= cooldown_sec


def raise_alert(
    queue: Path,
    kind: str,
    reason: str,
    send_imsg: bool = True,
    cooldown_sec: int = COOLDOWN_SEC,
    imsg_send: Path | None = None,
    dry_run: bool = False,
    now=None,
    escalation: dict | None = None,
    task: str = "",
) -> dict:
    kind = kind.strip().upper().replace("_", "-")
    try:
        import needs_rodney_guard
        gated = needs_rodney_guard.gate_alert(kind, reason, queue=Path(queue), escalation=escalation, task=task)
        if not gated.allowed:
            # Do not text Rodney an ask he does not need to answer.
            if not dry_run:
                needs_rodney_guard.append_ask(
                    reason, context=f"ALERT {kind}", task=task or "ALERT", agent="raise_alert",
                    queue=Path(queue), stage=True, now=now, escalation=escalation,
                )
                needs_rodney_guard._log(
                    Path(queue),
                    f"{stamp(now)} ALERT {kind} rejected by needs_rodney_guard "
                    f"({gated.reason}): {gated.default}",
                )
            return {
                "kind": kind,
                "wrote": False,
                "imsg": "gated",
                "reason": reason,
                "gated": gated.as_dict(),
            }
    except Exception:
        pass
    when = stamp(now)
    queue = Path(queue)
    text = (
        f"{when} ALERT {kind}\n{reason}\n"
        "Chief of Staff: text Rodney now (one message) if the iMessage was not sent, then fix the cause. "
        "The flag clears itself when the next recovered pass runs with --clear.\n"
    )
    result = {"kind": kind, "wrote": False, "imsg": "skipped", "reason": reason}
    if dry_run:
        result["wrote"] = True
        result["imsg"] = "dry-run"
        return result
    try:
        (queue / f"ALERT-{kind}.txt").write_text(text, encoding="utf-8")
        (queue / f"ALERT-{kind}.flag").write_text(
            f"{now_et(now).timestamp():.0f}\t{when}\t{reason}\n", encoding="utf-8"
        )
        append_log(queue / "alerts.log", f"{when}\t{kind}\t{reason}")
        esc = queue / "ESCALATIONS.md"
        append_log(esc, f"{when} | watchdog | ALERT-{kind} | {reason} | ALERT-{kind}.flag written for Chief of Staff and Rodney")
        result["wrote"] = True
    except OSError as error:
        result["write_error"] = str(error)
        return result

    if not send_imsg:
        result["imsg"] = "disabled"
        return result
    # Health sweep consolidation (Rodney, Dec 4 2026 7:30 PM ET): the flag above is the record. Rodney is no
    # longer texted per flag. tools/health_sweep.py folds every live ALERT flag in, posts only severe ones to
    # #needs-rodney (deduped 24h) and puts the rest in the daily digest. Only the 4:50 AM MORNING-PROOF text he
    # asked for by name still goes out. Tests that pass a mock imsg_send are unaffected. Undo: AQ_ROUTINE_IMSG=1.
    if imsg_send is None and os.environ.get("AQ_ROUTINE_IMSG") != "1" and kind not in ALLOW_OVERNIGHT_IMSG:
        result["imsg"] = "health-sweep-owns-notification"
        append_log(queue / "alerts.log", f"{when}\t{kind}\tno iMessage (health_sweep posts severe items to #needs-rodney, rest go to the digest)")
        return result
    if not _cooldown_ok(queue, kind, cooldown_sec, now=now):
        # Flag just written resets cooldown start; for imsg we check the previous
        # send stamp in alerts.log instead. If we only just wrote the flag, allow
        # the first send. Subsequent calls within cooldown skip imsg.
        # The flag timestamp is "now", so _cooldown_ok is False on the same call.
        # Use a sibling send stamp file.
        pass
    send_stamp = queue / f"ALERT-{kind}.imsg"
    if send_stamp.exists():
        try:
            last = float(send_stamp.read_text(encoding="utf-8").split("\t", 1)[0].strip())
            if now_et(now).timestamp() - last < cooldown_sec:
                result["imsg"] = "cooldown"
                return result
        except (OSError, ValueError):
            pass
    if overnight_quiet(now, kind):
        result["imsg"] = "overnight-quiet"
        append_log(queue / "alerts.log", f"{when}\t{kind}\tovernight-quiet (flag written, no iMessage)")
        return result
    script = Path(imsg_send) if imsg_send else (queue / "tools" / "imsg_send.sh")
    folder = queue / "msgs-system-alert"
    folder.mkdir(parents=True, exist_ok=True)
    msg_path = folder / f"{kind.lower()}.txt"
    body = f"Mini {kind} alert: {reason} Chief of Staff is on it.\n"
    try:
        msg_path.write_text(body, encoding="utf-8")
        proc = subprocess.run(
            [str(script), RODNEY_SELF, str(msg_path)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        detail = (proc.stdout or proc.stderr or "").strip().replace("\n", " ")[:200]
        result["imsg"] = f"rc={proc.returncode} {detail}"
        append_log(queue / "alerts.log", f"{when}\t{kind}-IMSG\trc={proc.returncode}\t{detail}")
        if proc.returncode == 0:
            send_stamp.write_text(f"{now_et(now).timestamp():.0f}\t{when}\n", encoding="utf-8")
    except Exception as error:
        result["imsg"] = f"error {type(error).__name__}: {error}"
        append_log(queue / "alerts.log", f"{when}\t{kind}-IMSG-error\t{result['imsg']}")
    return result


def clear_alert(queue: Path, kind: str, dry_run: bool = False) -> None:
    kind = kind.strip().upper().replace("_", "-")
    flag = Path(queue) / f"ALERT-{kind}.flag"
    if dry_run or not flag.exists():
        return
    flag.rename(Path(queue) / f"ALERT-{kind}.flag.cleared")
    append_log(Path(queue) / "alerts.log", f"{stamp()}\t{kind}\tcleared")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", required=True)
    ap.add_argument("--kind", required=True)
    ap.add_argument("--reason", required=True)
    ap.add_argument("--no-imsg", action="store_true")
    ap.add_argument("--imsg", default="")
    ap.add_argument("--clear", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--cooldown", type=int, default=COOLDOWN_SEC)
    args = ap.parse_args(argv)
    queue = Path(args.queue)
    if args.clear:
        clear_alert(queue, args.kind, dry_run=args.dry_run)
        print("cleared")
        return 0
    result = raise_alert(
        queue,
        args.kind,
        args.reason,
        send_imsg=not args.no_imsg,
        cooldown_sec=args.cooldown,
        imsg_send=Path(args.imsg) if args.imsg else None,
        dry_run=args.dry_run,
    )
    print(f"wrote={result.get('wrote')} imsg={result.get('imsg')}")
    return 0 if result.get("wrote") else 1


if __name__ == "__main__":
    raise SystemExit(main())
