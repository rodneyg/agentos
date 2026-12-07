#!/usr/bin/env python3
"""Refresh the verified T-355 PR mappings in the task ledger."""
import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import re
import stat
import subprocess
import tempfile
from zoneinfo import ZoneInfo

QUEUE = Path(__file__).resolve().parents[1]
PRS = {
    "C17": ("SafeDose", 436),
    "C18": ("vouch", 26),
    "C19": ("Phantom", 22),
    "C20": ("SafeDose", 437),
    "C21": ("vouch", 27),
    "C22": ("Phantom", 23),
    "C25": ("SafeDose", 441),
    "C26": ("vouch", 29),
    "C27": ("vouch", 28),
}
FIELDS = "number,state,url,statusCheckRollup"
PASS = {"SUCCESS", "SKIPPED", "NEUTRAL"}
FAIL = {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STALE", "STARTUP_FAILURE"}


def gh(repo, *args):
    return json.loads(subprocess.check_output(
        ["gh", "pr", *args, "-R", f"rodneyg/{repo}", "--json", FIELDS],
        text=True, timeout=45,
    ))


def checks(pr):
    failed, pending = [], []
    for check in pr["statusCheckRollup"]:
        state = check.get("conclusion") or check.get("state") or check.get("status")
        name = check.get("name") or check.get("context") or "Unnamed check"
        if state in FAIL:
            failed.append(name)
        elif state not in PASS:
            pending.append(name)
    parts = []
    if failed:
        parts.append("failing checks: " + ", ".join(failed))
    if pending:
        parts.append("pending checks: " + ", ".join(pending))
    return failed, pending, "; ".join(parts) or (
        "checks green" if pr["statusCheckRollup"] else "no checks reported"
    )


def update_pr(row, pr):
    state, url = pr["state"], pr["url"]
    failed, pending, summary = checks(pr)
    if state == "MERGED":
        row["status"] = "DONE"
    elif state == "CLOSED":
        row["status"] = "CANCELLED"
    elif state != "OPEN":
        raise ValueError(f"Unexpected state {state} for {url}")
    elif pr["statusCheckRollup"] and not (failed or pending):
        row["status"] = "IN_REVIEW"
    if state == "OPEN" and (failed or pending or not pr["statusCheckRollup"]):
        if row["status"] in {"DONE", "CANCELLED", "RUNNING"}:
            row["status"] = "IN_REVIEW"
    row["proof_required"] = url
    row["next_action"] = f"GitHub {state.lower()} ({summary}). {url}"
    return row["next_action"]


def task_running(processes, directory):
    for process in processes.splitlines():
        executable, _, arguments = process.strip().partition(" ")
        if Path(executable).name in {"codex", "codex-aarch64-apple-darwin"} and re.search(
            rf"(?<!\S)(?:{re.escape(directory)}|--cd={re.escape(directory)})(?!\S)", arguments
        ):
            return True
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Show changes without writing the ledger")
    args = parser.parse_args()
    ledger = QUEUE / "TASKS.tsv"
    original = ledger.read_bytes()
    lines = original.decode("utf-8").splitlines(keepends=True)
    header = lines[0].rstrip("\r\n").split("\t")
    if not {"id", "job_dir", "status", "proof_required", "next_action", "last_checked"} <= set(header):
        raise SystemExit("Unexpected TASKS.tsv header")
    targets = {}
    for index, line in enumerate(lines[1:], 1):
        fields = line.rstrip("\r\n").split("\t")
        task_id = fields[0]
        if task_id in PRS:
            if len(fields) != len(header) or task_id in targets:
                raise SystemExit(f"Malformed or duplicate row {task_id}")
            targets[task_id] = (index, dict(zip(header, fields)))
    repos = list(dict.fromkeys(PRS[task_id][0] for task_id in targets))
    with ThreadPoolExecutor(max_workers=3) as pool:
        listings = {
            repo: {pr["number"]: pr for pr in listing}
            for repo, listing in zip(repos, pool.map(
                lambda repo: gh(repo, "list", "--state", "all", "--limit", "100"), repos
            ))
        }
    processes = subprocess.check_output(["ps", "-axo", "command="], text=True)
    for task_id, (index, row) in targets.items():
        before = row.copy()
        if task_id in {"C25", "C26"} and task_running(processes, row["job_dir"]):
            print(f"{task_id}: skipped, Codex running for {row['job_dir']}")
            continue
        repo, number = PRS[task_id]
        pr = listings[repo].get(number) or gh(repo, "view", str(number))
        evidence = update_pr(row, pr)
        changed = before != row
        print(f"{task_id}: {before['status']} -> {row['status']} ({'updated' if changed else 'unchanged'}) | {evidence}")
        if changed:
            row["last_checked"] = datetime.now(ZoneInfo("America/Detroit")).strftime("%Y-%m-%d %H:%M ET")
            ending = lines[index][len(lines[index].rstrip("\r\n")):]
            lines[index] = "\t".join(
                row[column].replace("\t", " ").replace("\n", " ").replace("\r", " ")
                for column in header
            ) + ending
    updated = "".join(lines).encode("utf-8")
    if args.dry_run or updated == original:
        return
    with tempfile.NamedTemporaryFile(dir=ledger.parent, prefix=".TASKS.tsv.", delete=False) as temp:
        path = Path(temp.name)
        try:
            temp.write(updated)
            temp.flush()
            os.fsync(temp.fileno())
            path.chmod(stat.S_IMODE(ledger.stat().st_mode))
            if ledger.read_bytes() != original:
                raise SystemExit("Ledger changed during sync. Rerun to use the latest version.")
            path.replace(ledger)
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
