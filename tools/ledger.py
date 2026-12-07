#!/usr/bin/env python3
"""Canonical Mini work ledger (t1100u).

Every overnight and daily report must use the same terms and the same window
math, deduped by task id where a "outcome" is requested.

Terms:
  attempts                 every finished attempts.tsv row in the window
  retries                  attempts with attempt number > 1
  completed_jobs           process exit: any finished attempt (SUCCESS, BLOCKED,
                           RUN_FAILED, VERIFY_FAILED, MISSING_FOLDER)
  independently_verified   last attempt per task id has stage=VERIFIED (or
                           run_result=RUN_OK and verify_result=PASS and status
                           SUCCESS on the outcome). This is the "verified" number.
  verify_pass_events       raw verify_result=PASS rows, including BLOCKED
  failed                   last attempt per task is RUN_FAILED or VERIFY_FAILED
                           or MISSING (not BLOCKED)
  failed_events            raw failed attempt rows (retries can appear twice)
  blocked                  last attempt per task is BLOCKED
  recovered                task ids whose earlier attempt failed and whose last
                           attempt in the window is independently verified

Windows are [start, end] in America/Detroit, keyed by the attempt finished time.
If attempts.tsv is missing a row, outcomes.tsv is used as a fallback.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

ET = dt.timezone(dt.timedelta(hours=-5))
ID_RE = re.compile(r"^(T-\d+|SAF-\d+|D-\d+|OS-\d+|R\d+)")
FAILED_STAGES = {"RUN_FAILED", "VERIFY_FAILED", "MISSING", "MISSING_FOLDER"}
VERIFIED_STAGES = {"VERIFIED"}


def parse_iso(value: str) -> dt.datetime | None:
    raw = (value or "").strip()
    if not raw:
        return None
    raw = raw.replace(" ET", "")
    try:
        when = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                when = dt.datetime.strptime(raw[:19], fmt)
                break
            except ValueError:
                when = None
        if when is None:
            return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=ET)
    return when.astimezone(ET)


def base_id(key: str) -> str:
    match = ID_RE.match((key or "").strip())
    return match.group(1) if match else (key or "").strip()


def _read_tsv(path: Path) -> list[list[str]]:
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [line.split("\t") for line in lines if line.strip()]


def _attempt_rows(queue: Path) -> list[dict]:
    path = Path(queue) / "dispatch" / "attempts.tsv"
    rows = _read_tsv(path)
    if not rows:
        return []
    header = rows[0]
    out = []
    for parts in rows[1:]:
        rec = {header[i]: (parts[i] if i < len(parts) else "") for i in range(len(header))}
        fin = parse_iso(rec.get("finished") or "")
        start = parse_iso(rec.get("started") or "")
        if fin is None:
            continue
        rec["_fin"] = fin
        rec["_start"] = start
        rec["_tid"] = base_id(rec.get("task_id") or rec.get("key") or "")
        try:
            rec["_attempt"] = int(rec.get("attempt") or 1)
        except ValueError:
            rec["_attempt"] = 1
        out.append(rec)
    return out


def _outcome_fallback(queue: Path) -> list[dict]:
    """Map outcomes.tsv into attempt-shaped rows when attempts.tsv is empty."""
    path = Path(queue) / "dispatch" / "outcomes.tsv"
    rows = _read_tsv(path)
    out = []
    for parts in rows:
        if len(parts) < 7:
            continue
        # headerless: key, started, finished, status, method, seconds, verdict
        if parts[0].lower() in {"task_id", "key", "id"}:
            continue
        fin = parse_iso(parts[2])
        start = parse_iso(parts[1])
        if fin is None:
            continue
        status = parts[3].strip()
        verdict = parts[6].strip()
        if status == "SUCCESS" and verdict == "PASS":
            stage, run, verify = "VERIFIED", "RUN_OK", "PASS"
        elif status == "SUCCESS" and verdict == "EMPTY":
            stage, run, verify = "EMPTY", "RUN_OK", "EMPTY"
        elif status == "BLOCKED":
            stage, run, verify = "BLOCKED", "BLOCKED", verdict or "PASS"
        elif "VERIFY" in status or (status == "SUCCESS" and verdict != "PASS"):
            stage, run, verify = "VERIFY_FAILED", "RUN_OK", "FAIL"
        elif "MISSING" in status:
            stage, run, verify = "MISSING_FOLDER", "RUN_FAILED", "FAIL"
        else:
            stage, run, verify = "RUN_FAILED", "RUN_FAILED", verdict or "FAIL"
        out.append({
            "task_id": parts[0], "key": parts[0], "attempt": "1", "lane": "",
            "started": parts[1], "finished": parts[2], "run_result": run,
            "verify_method": parts[4], "verify_result": verify, "stage": stage,
            "cause": status, "folder": "", "recorded": parts[2],
            "_fin": fin, "_start": start, "_tid": base_id(parts[0]), "_attempt": 1,
        })
    return out


def window_rows(queue: Path, start: dt.datetime, end: dt.datetime) -> list[dict]:
    start = start if start.tzinfo else start.replace(tzinfo=ET)
    end = end if end.tzinfo else end.replace(tzinfo=ET)
    start, end = start.astimezone(ET), end.astimezone(ET)
    rows = _attempt_rows(queue)
    if not rows:
        rows = _outcome_fallback(queue)
    return [r for r in rows if start <= r["_fin"] <= end]


def summarize(queue: Path, start: dt.datetime, end: dt.datetime) -> dict:
    rows = sorted(window_rows(queue, start, end), key=lambda r: (r["_fin"], r.get("_attempt", 1)))
    last: dict[str, dict] = {}
    earlier_failed: set[str] = set()
    for rec in rows:
        tid = rec["_tid"]
        if tid in last and last[tid].get("stage") in FAILED_STAGES:
            earlier_failed.add(tid)
        last[tid] = rec
    independently = [t for t, r in last.items() if r.get("stage") in VERIFIED_STAGES
                     or (r.get("run_result") == "RUN_OK" and r.get("verify_result") == "PASS"
                         and r.get("stage") not in {"BLOCKED", *FAILED_STAGES}
                         and (r.get("cause") or "").upper() in {"", "SUCCESS", "VERIFIED"})]
    # Prefer stage=VERIFIED; the or-clause catches outcomes fallback SUCCESS+PASS.
    independently = []
    for tid, rec in last.items():
        stage = (rec.get("stage") or "").upper()
        cause = (rec.get("cause") or "").upper()
        if stage == "VERIFIED":
            independently.append(tid)
        elif stage not in FAILED_STAGES and stage != "BLOCKED" and rec.get("run_result") == "RUN_OK" and rec.get("verify_result") == "PASS" and cause in {"", "SUCCESS", "VERIFIED"}:
            independently.append(tid)
    failed_ids = [t for t, r in last.items() if (r.get("stage") or "") in FAILED_STAGES]
    blocked_ids = [t for t, r in last.items() if (r.get("stage") or "") == "BLOCKED"]
    recovered = [t for t in independently if t in earlier_failed or (last[t].get("_attempt") or 1) > 1 and t in earlier_failed]
    # Recovered: earlier failed in window, last is verified.
    recovered = [t for t in independently if t in earlier_failed]
    failed_events = [r for r in rows if (r.get("stage") or "") in FAILED_STAGES]
    verify_pass_events = [r for r in rows if (r.get("verify_result") or "") == "PASS"]
    retries = [r for r in rows if (r.get("_attempt") or 1) > 1]
    return {
        "window_start": start.astimezone(ET).strftime("%Y-%m-%d %H:%M ET") if start.tzinfo else str(start),
        "window_end": end.astimezone(ET).strftime("%Y-%m-%d %H:%M ET") if end.tzinfo else str(end),
        "attempts": len(rows),
        "retries": len(retries),
        "completed_jobs": len(rows),
        "completed_jobs_unique": len(last),
        "independently_verified": len(independently),
        "independently_verified_ids": sorted(independently),
        "verify_pass_events": len(verify_pass_events),
        "failed": len(failed_ids),
        "failed_events": len(failed_events),
        "failed_ids": sorted(failed_ids),
        "blocked": len(blocked_ids),
        "blocked_ids": sorted(blocked_ids),
        "recovered": len(recovered),
        "recovered_ids": sorted(recovered),
    }


def format_lines(summary: dict) -> list[str]:
    return [
        f"Window: {summary.get('window_start')} to {summary.get('window_end')} America/Detroit.",
        f"Attempts: {summary.get('attempts')} (retries {summary.get('retries')}).",
        f"Completed jobs (process exit): {summary.get('completed_jobs')} "
        f"({summary.get('completed_jobs_unique')} unique task ids).",
        f"Independently verified (VERIFY-pass, last attempt per task): {summary.get('independently_verified')}.",
        f"Failed (RUN_FAILED or VERIFY_FAILED, last attempt per task): {summary.get('failed')} "
        f"(raw failed events {summary.get('failed_events')}).",
        f"Blocked: {summary.get('blocked')}. Recovered after retry: {summary.get('recovered')}.",
        "Blocked is not failed and is not independently verified. verify_pass_events counts every "
        f"PASS verdict including blocked ({summary.get('verify_pass_events')}).",
    ]


def main(argv=None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    parser.add_argument("--start", required=True, help="e.g. 2026-11-20 22:00")
    parser.add_argument("--end", required=True, help="e.g. 2026-11-21 04:50")
    args = parser.parse_args(argv)
    start = parse_iso(args.start)
    end = parse_iso(args.end)
    if not start or not end:
        raise SystemExit("could not parse --start/--end")
    summary = summarize(Path(args.queue), start, end)
    print("\n".join(format_lines(summary)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
