#!/usr/bin/env python3
"""Print Agent Task Board updates for an inclusive range of task IDs."""
import argparse
from datetime import datetime
import json
import sys
from zoneinfo import ZoneInfo

import batch_report

BOARD_STATUS = {"SUCCESS": "Done", "BLOCKED": "Blocked", "FAILED": "Failed"}
EASTERN = ZoneInfo("America/Detroit")


def _task_result_inner(folder):
    result_path = folder / "RESULT.md"
    try:
        result_mtime = result_path.stat().st_mtime
    except FileNotFoundError:
        if (folder / "VERIFIED.md").is_file():
            return ("Failed", "", "VERIFIED.md present but RESULT.md is missing")
        return None

    lines = batch_report.read(result_path).splitlines()
    if not lines:
        return None
    label, separator, outcome = lines[0].partition(":")
    if not separator or label.strip().upper() != "STATUS":
        return None
    status = BOARD_STATUS.get(outcome.strip().upper())
    if status is None:
        return None
    # Nov 20 2026 attempt lifecycle: Done only when the dispatcher verify passed.
    try:
        import attempts
        view = attempts.verified_status(folder, outcome.strip().upper())
        status = {"VERIFY_FAILED": "Verify failed", "NEEDS_ATTENTION": "Needs attention"}.get(view, status)
        count = attempts.attempt_no(folder)
        if count > 1:
            lines = [lines[0], f"(attempt {count}) " + next((l for l in lines[1:] if l.strip()), "")]
    except Exception:
        pass

    summary = next((line for line in lines[1:] if line.strip()), "")
    summary = " ".join(summary.replace("\u2014", "-").replace("\u2013", "-").split())
    done_at = datetime.fromtimestamp(result_mtime, EASTERN).strftime("%Y-%m-%d %H:%M")
    # Nov 21 2026 (t1101u): PR/deploy work shows its five delivery states on the board,
    # computed by the same module as batch_report and the morning proof.
    try:
        import delivery_outcomes
        text = batch_report.read(result_path)
        if delivery_outcomes.parse_pr_urls(text) or (folder / "DELIVERY.json").exists():
            tag = delivery_outcomes.task_delivery(folder)["summary"]
            return status, done_at, (tag + " " + summary)[:230].rstrip()
    except Exception:
        pass
    return status, done_at, summary[:150].rstrip()


def task_result(folder):
    """Board status, done-at and result text, with the verification verdict stated in the text."""
    out = _task_result_inner(folder)
    if out is None:
        return out
    status, done_at, summary = out
    try:
        import verify_gate
        tag = verify_gate.board_tag(folder)
        if tag and not summary.startswith("["):
            summary = (tag + " " + summary)[:230].rstrip()
    except Exception:
        pass
    return status, done_at, summary


def board_updates(start, end):
    for number in range(start, end + 1):
        folders = batch_report.find_folders(batch_report.HOME, number)
        folders += batch_report.find_folders(batch_report.SUPERSEDED, number)
        for folder in folders:
            outcome = task_result(folder)
            if outcome is not None:
                status, done_at, summary = outcome
                yield {
                    "id": f"T-{number}",
                    "status": status,
                    "done_at": done_at,
                    "result": summary,
                }
                break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("start", help="first task ID, e.g. T-759")
    parser.add_argument("end", help="last task ID, e.g. T-810")
    parser.add_argument("--json", action="store_true", help="print a JSON array instead of TSV")
    args = parser.parse_args()
    first = batch_report.ID.fullmatch(args.start)
    last = batch_report.ID.fullmatch(args.end)
    if not first or not last or int(first[1]) > int(last[1]):
        parser.error("provide an ascending range of task IDs, e.g. T-759 T-810")

    updates = board_updates(int(first[1]), int(last[1]))
    if args.json:
        json.dump(list(updates), sys.stdout, ensure_ascii=False, indent=2)
        print()
    else:
        print("id\tStatus\tDone at (ET)\tResult")
        for row in updates:
            print(row["id"], row["status"], row["done_at"], row["result"], sep="\t")


if __name__ == "__main__":
    main()
