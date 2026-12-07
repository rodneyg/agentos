#!/usr/bin/env python3
"""Durable send bodies. Rodney's hard rule (relayed by Chief of Staff, 7:24 AM ET Mon Nov 30 2026):
an email must never be lost.

Every approved or scheduled email row in send-queue.tsv gets its exact to, cc, bcc, subject and body
written to send-queue-bodies/<row-id>.json at approval time, and the sha256 of that record goes in the
row's body_sha256 column. <row-id> is "<task>-<to with @ as _at_>", the same key the legacy .txt bodies use.

  writer gate   send_queue.py refuses to add a row (or release a hold to queued) without a verified body
  fire time     senders call verify_row() right before sending; on failure the send stops and alert() fires
  nightly       check-all lists queued rows with a missing body file or a bad checksum

alert() uses the Mini's existing agent alert path: tools/raise_alert.py writes ALERT-SEND-BODY.flag
(printed at the top of the monitor brief for Chief of Staff), alerts.log and ESCALATIONS.md. It also
writes state/send-body-alerts.jsonl and an events.log ALERT line. No iMessage to Rodney from here.
This module never sends mail.

CLI:
  send_body_guard.py write --task T --to A --subject S --body-file F [--cc C] [--bcc B] [--source X] [--approved-by Y]
  send_body_guard.py verify --task T --to A --subject S --sha SHA [--body-file F] [--sender N] [--dry-run]
  send_body_guard.py check-all [--report PATH] [--no-alert]
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
BODY_DIR = "send-queue-bodies"
SHA_COL = "body_sha256"
ALERT_KIND = "SEND-BODY"
ENVELOPE = ("to", "cc", "bcc", "subject", "body")
# Statuses that mean "approved or scheduled to fire". A held draft counts once it has a per-item
# authorization in send-authorizations.tsv (the mon1130 job sends authorized held drafts at their slot).
LIVE_STATUSES = {"queued"}
FIRE_STATUSES = {"queued", "held-draft"}
EXIT_BODY = 18
_SAFE = re.compile(r"[^A-Za-z0-9._@,+=-]")


def queue_root() -> Path:
    if os.environ.get("SEND_QUEUE_PATH"):
        return Path(os.environ["SEND_QUEUE_PATH"]).parent
    if os.environ.get("AQ_ROOT"):
        return Path(os.environ["AQ_ROOT"])
    return Path.home() / "agent-queue"


def now_et() -> dt.datetime:
    return dt.datetime.now(ET)


def stamp() -> str:
    return now_et().strftime("%Y-%m-%d %H:%M:%S ET")


def is_email_row(row: dict) -> bool:
    """Substack DMs and other non-email rows are out of scope for the email body rule."""
    to = (row.get("to") or "").strip()
    return "@" in to and "://" not in to and " " not in to.strip()


def row_id(row: dict) -> str:
    task = (row.get("task") or "").strip() or "draft"
    addr = (row.get("to") or "").strip().lower().replace("@", "_at_")
    return _SAFE.sub("_", f"{task}-{addr}")


def record_path(row: dict, queue: Path | None = None) -> Path:
    return Path(queue or queue_root()) / BODY_DIR / f"{row_id(row)}.json"


def _norm_body(text: str) -> str:
    return (text or "").replace("\r\n", "\n").strip()


def canonical(rec: dict) -> bytes:
    env = {k: (rec.get(k) or "") for k in ENVELOPE}
    env["body"] = _norm_body(env["body"])
    return json.dumps(env, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def digest(rec: dict) -> str:
    return hashlib.sha256(canonical(rec)).hexdigest()


def write_record(row: dict, body: str, *, cc: str = "", bcc: str = "", source: str = "",
                 approved_by: str = "", queue: Path | None = None) -> tuple[Path, str]:
    """Write the durable body record atomically and return (path, sha256). Raises on an empty body."""
    if not _norm_body(body):
        raise ValueError("empty body: nothing durable to write")
    rec = {
        "to": (row.get("to") or "").strip(),
        "cc": cc or "",
        "bcc": bcc or "",
        "subject": row.get("subject") or "",
        "body": _norm_body(body),
    }
    sha = digest(rec)
    full = dict(rec, row_id=row_id(row), task=(row.get("task") or "").strip(),
                send_at_et=row.get("send_at_et") or "", written_at_et=stamp(),
                source=source, approved_by=approved_by, sha256=sha)
    path = record_path(row, queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(full, fh, indent=1, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    return path, sha


def load_record(row: dict, queue: Path | None = None) -> dict | None:
    path = record_path(row, queue)
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def verify_row(row: dict, body_text: str | None = None, queue: Path | None = None) -> tuple[bool, str]:
    """(ok, reason). ok means the body file exists, its sha256 matches the row, the envelope matches,
    and (if given) the body about to be sent is the approved body."""
    path = record_path(row, queue)
    if not path.is_file():
        return False, f"no-body-file {path.name}"
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"body-file-unreadable {path.name}: {type(exc).__name__}"
    want = (row.get(SHA_COL) or "").strip()
    if not want:
        return False, "no-checksum-on-row"
    got = digest(rec)
    if got != want:
        return False, f"checksum-mismatch row={want[:12]} file={got[:12]}"
    if (rec.get("to") or "").strip().lower() != (row.get("to") or "").strip().lower():
        return False, "envelope-mismatch to"
    if (rec.get("subject") or "").strip() != (row.get("subject") or "").strip():
        return False, "envelope-mismatch subject"
    if not _norm_body(rec.get("body") or ""):
        return False, "empty-body"
    if body_text is not None and _norm_body(body_text) != _norm_body(rec.get("body") or ""):
        return False, "body-differs-from-approved"
    return True, "ok"


def events_line(queue: Path, kind: str, detail: str) -> None:
    line = f"{stamp()}\tsend-body-guard\t{kind}\t{detail}\n"
    with (Path(queue) / "events.log").open("a", encoding="utf-8") as fh:
        fh.write(line)


def alert(row: dict, reason: str, sender: str, *, dry_run: bool = False, queue: Path | None = None) -> dict:
    """Stop-the-send alert. Never quiet: jsonl + events.log ALERT + ALERT-SEND-BODY flag for Chief of Staff."""
    queue = Path(queue or queue_root())
    rec = {
        "at_et": stamp(), "kind": ALERT_KIND, "sender": sender, "row_id": row_id(row),
        "task": row.get("task") or "", "to": row.get("to") or "", "subject": row.get("subject") or "",
        "send_at_et": row.get("send_at_et") or "", "reason": reason, "action": "send stopped",
        "dry_run": bool(dry_run),
    }
    state = queue / "state"
    state.mkdir(parents=True, exist_ok=True)
    with (state / "send-body-alerts.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    text = (f"send stopped{' (dry-run)' if dry_run else ''}: {rec['task']} to {rec['to']} "
            f"subject {rec['subject']!r} at {rec['send_at_et'] or '?'}: {reason}. "
            f"Body record send-queue-bodies/{rec['row_id']}.json. Sender {sender}.")
    events_line(queue, "ALERT", text)
    flag = {"wrote": False}
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import raise_alert
        flag = raise_alert.raise_alert(queue, ALERT_KIND, text, send_imsg=False)
    except Exception as exc:  # noqa: BLE001 - the jsonl and events.log lines already exist
        events_line(queue, "ALERT-FLAG-ERROR", f"{type(exc).__name__}: {exc}")
    if not flag.get("wrote"):
        # Fail loud even if the ask gate or a write error stopped raise_alert: write the flag ourselves.
        try:
            (queue / f"ALERT-{ALERT_KIND}.txt").write_text(f"{stamp()} ALERT {ALERT_KIND}\n{text}\n", encoding="utf-8")
            (queue / f"ALERT-{ALERT_KIND}.flag").write_text(f"{now_et().timestamp():.0f}\t{stamp()}\t{text}\n",
                                                            encoding="utf-8")
            flag = {"wrote": True, "fallback": True}
        except OSError as exc:
            events_line(queue, "ALERT-FLAG-ERROR", f"{type(exc).__name__}: {exc}")
    rec["flag"] = bool(flag.get("wrote"))
    print(f"SEND-BODY-ALERT {text}", file=sys.stderr)
    return rec


def gate_new_row(row: dict, queue: Path | None = None) -> tuple[bool, str]:
    """Writer gate for a row being added or promoted to queued. Non-email rows pass."""
    if not is_email_row(row):
        return True, "not-email"
    return verify_row(row, queue=queue)


def reject(row: dict, reason: str, writer: str, queue: Path | None = None) -> None:
    queue = Path(queue or queue_root())
    events_line(queue, "send-queue-write-rejected",
                f"{writer}: row {row_id(row)} ({row.get('task') or ''} to {row.get('to') or ''}) has no verified "
                f"durable body: {reason}")
    print(f"send-body-rejected: {reason} (row {row_id(row)}); write the body with send_body_guard.write_record "
          "and set body_sha256 first", file=sys.stderr)


def find_queue_row(rows: list[dict], to: str, subject: str, task: str = "", statuses=None) -> dict | None:
    statuses = statuses or LIVE_STATUSES

    def norm(s):
        return re.sub(r"\s+", " ", (s or "").strip()).casefold()
    hits = [r for r in rows
            if (r.get("status") or "").strip().casefold() in statuses
            and norm(r.get("to")) == norm(to) and norm(r.get("subject")) == norm(subject)
            and (not task or (r.get("task") or "").strip() == task.strip())]
    return hits[0] if hits else None


def _key(to, subject) -> tuple[str, str]:
    subj = re.sub(r"^\s*((re|fw|fwd)\s*:\s*)+", "", (subject or ""), flags=re.I)
    return ((to or "").strip().lower(), re.sub(r"\s+", " ", subj).strip().casefold())


def _sent_keys(queue: Path) -> set:
    import csv
    path = Path(os.environ.get("SENT_LEDGER_PATH") or (Path(queue) / "sent-ledger.tsv"))
    if not path.is_file():
        return set()
    with path.open(newline="", encoding="utf-8") as fh:
        return {_key(r.get("to"), r.get("subject")) for r in csv.DictReader(fh, delimiter="\t")
                if (r.get("status") or "").strip() == "sent"}


def is_scheduled(row: dict) -> bool:
    """Queued, or a held draft with a per-item send authorization (approved for its slot)."""
    status = (row.get("status") or "").strip().casefold()
    if status in LIVE_STATUSES:
        return True
    if status != "held-draft":
        return False
    try:
        import send_queue
        return bool(send_queue.send_authorization(row)[0])
    except Exception:  # noqa: BLE001
        return False


def check_all(queue: Path | None = None, report: Path | None = None, send_alert: bool = True) -> dict:
    import csv
    queue = Path(queue or queue_root())
    path = Path(os.environ.get("SEND_QUEUE_PATH") or (queue / "send-queue.tsv"))
    with path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh, delimiter="\t"))
    bad, ok, skipped = [], 0, 0
    sent = _sent_keys(queue)
    for r in rows:
        if not is_scheduled(r):
            continue
        if _key(r.get("to"), r.get("subject")) in sent:
            continue
        if not is_email_row(r):
            skipped += 1
            continue
        good, why = verify_row(r, queue=queue)
        if good:
            ok += 1
        else:
            bad.append({"row_id": row_id(r), "task": r.get("task"), "to": r.get("to"),
                        "subject": r.get("subject"), "send_at_et": r.get("send_at_et"), "reason": why})
    out = {"at_et": stamp(), "queued_email_rows": ok + len(bad), "ok": ok, "bad": bad, "non_email_skipped": skipped}
    report = Path(report or (queue / "state" / "send-body-nightly.json"))
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    if bad:
        events_line(queue, "nightly-check", f"{len(bad)} queued row(s) missing a verified body; report {report}")
        if send_alert:
            for b in bad:
                alert({"task": b["task"], "to": b["to"], "subject": b["subject"], "send_at_et": b["send_at_et"]},
                      b["reason"], "send_body_nightly", queue=queue)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("write")
    v = sub.add_parser("verify")
    for p in (w, v):
        p.add_argument("--task", required=True)
        p.add_argument("--to", required=True)
        p.add_argument("--subject", required=True)
        p.add_argument("--body-file")
    w.add_argument("--cc", default="")
    w.add_argument("--bcc", default="")
    w.add_argument("--source", default="cli")
    w.add_argument("--approved-by", default="")
    v.add_argument("--sha", default="")
    v.add_argument("--sender", default="cli")
    v.add_argument("--dry-run", action="store_true")
    c = sub.add_parser("check-all")
    c.add_argument("--report")
    c.add_argument("--no-alert", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "write":
        body = Path(a.body_file).read_text(encoding="utf-8")
        path, sha = write_record({"task": a.task, "to": a.to, "subject": a.subject}, body, cc=a.cc, bcc=a.bcc,
                                 source=a.source, approved_by=a.approved_by)
        print(f"{path}\t{sha}")
        return 0
    if a.cmd == "verify":
        row = {"task": a.task, "to": a.to, "subject": a.subject, SHA_COL: a.sha}
        body = Path(a.body_file).read_text(encoding="utf-8") if a.body_file else None
        ok, why = verify_row(row, body)
        if ok:
            print(f"PASS {row_id(row)}")
            return 0
        alert(row, why, a.sender, dry_run=a.dry_run)
        print(f"STOP {row_id(row)} {why}")
        return EXIT_BODY
    out = check_all(report=Path(a.report) if a.report else None, send_alert=not a.no_alert)
    print(json.dumps({k: (len(v) if k == "bad" else v) for k, v in out.items()}))
    return 1 if out["bad"] else 0


if __name__ == "__main__":
    sys.exit(main())
