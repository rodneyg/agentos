#!/usr/bin/env python3
"""Track agent speed from first Linear handoff to verified done.

Commands:
  speed.py sent ISSUE AGENT [iso-time-ET]
  speed.py done ISSUE AGENT [iso-time-ET]
  speed.py sync

Writes ~/agent-queue/speed.csv (issue,agent,sent,done,minutes).
Posts Linear comments and state changes when a Linear API key is present
in $LINEAR_API_KEY or ~/agent-queue/.linear-api-key (chmod 600).
Does not set due dates. Time starts at the first handoff, not a refresh.
"""
from __future__ import annotations

import csv
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

QUEUE = Path(os.environ.get("WATCHDOG_QUEUE", os.path.expanduser("~/agent-queue")))
CSV_PATH = QUEUE / "speed.csv"
TASKS = QUEUE / "TASKS.tsv"
EVENTS = QUEUE / "events.log"
KEY_FILE = QUEUE / ".linear-api-key"
LINEAR_URL = "https://api.linear.app/graphql"
FIELDS = ["issue", "agent", "sent", "done", "minutes"]
ET = timezone(timedelta(hours=-5), name="ET")
SENT_RE = "Sent to {agent}: "
DONE_RE = "Done by {agent}: "


def now_et() -> datetime:
    # America/Detroit is UTC-5 on this machine in November (EST).
    return datetime.now(ET).replace(microsecond=0)


def iso_et(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ET)
    return dt.astimezone(ET).replace(microsecond=0).isoformat()


def parse_iso(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text)


def fmt_took(minutes: int) -> str:
    hours, mins = divmod(max(0, int(minutes)), 60)
    return f"{hours}h {mins}m"


def minutes_between(sent: str, done: str) -> int:
    delta = parse_iso(done) - parse_iso(sent)
    return max(0, int(round(delta.total_seconds() / 60.0)))


def log_event(ident: str, ev: str, detail: str) -> None:
    stamp = now_et().strftime("%Y-%m-%d %H:%M:%S ET")
    line = f"{stamp}\t{ident}\t{ev}\t{detail}\n"
    with EVENTS.open("a", encoding="utf-8") as fh:
        fh.write(line)


def load_rows() -> list[dict]:
    if not CSV_PATH.exists():
        return []
    with CSV_PATH.open(newline="", encoding="utf-8") as fh:
        return [dict(row) for row in csv.DictReader(fh)]


def save_rows(rows: list[dict]) -> None:
    CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="speed.", suffix=".csv", dir=str(CSV_PATH.parent))
    os.close(fd)
    tmp_path = Path(tmp)
    try:
        with tmp_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=FIELDS, lineterminator="\n")
            writer.writeheader()
            for row in rows:
                writer.writerow({k: row.get(k, "") or "" for k in FIELDS})
        tmp_path.replace(CSV_PATH)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def upsert(issue: str, agent: str, sent: str = "", done: str = "", minutes: str = "") -> dict:
    rows = load_rows()
    found = None
    for row in rows:
        if row.get("issue") == issue:
            found = row
            break
    if found is None:
        found = {"issue": issue, "agent": agent, "sent": "", "done": "", "minutes": ""}
        rows.append(found)
    if agent:
        found["agent"] = agent
    if sent and not found.get("sent"):
        found["sent"] = sent
    elif sent and not found.get("done"):
        # Keep the first handoff time; later refreshes must not reset the clock.
        pass
    if done:
        found["done"] = done
        start = found.get("sent") or sent
        if start:
            found["minutes"] = str(minutes_between(start, done))
        elif minutes:
            found["minutes"] = str(minutes)
    save_rows(rows)
    return found


def load_api_key() -> Optional[str]:
    env = os.environ.get("LINEAR_API_KEY", "").strip()
    if env:
        return env
    if KEY_FILE.exists():
        try:
            if stat_mode_world_readable(KEY_FILE):
                log_event("speed", "key-perms", f"{KEY_FILE} is readable by others; refusing to use it")
                return None
        except OSError:
            pass
        key = KEY_FILE.read_text(encoding="utf-8").strip()
        return key or None
    return None


def stat_mode_world_readable(path: Path) -> bool:
    return bool(path.stat().st_mode & 0o022)


def graphql(key: str, query: str, variables: Optional[dict] = None) -> dict:
    payload = {"query": query, "variables": variables or {}}
    req = Request(
        LINEAR_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": key,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"Linear HTTP {exc.code}: {body}") from exc
    except URLError as exc:
        raise RuntimeError(f"Linear network error: {exc}") from exc
    if data.get("errors"):
        raise RuntimeError(f"Linear GraphQL error: {data['errors']}")
    return data.get("data") or {}


def fetch_issue(key: str, identifier: str) -> Optional[dict]:
    data = graphql(
        key,
        """
        query($id: String!) {
          issue(id: $id) {
            id
            identifier
            title
            state { id name type }
            comments { nodes { body } }
            team { id }
          }
        }
        """,
        {"id": identifier},
    )
    issue = data.get("issue")
    if issue:
        return issue
    # Fallback if identifier lookup fails
    data = graphql(
        key,
        """
        query($term: String!) {
          searchIssues(term: $term, first: 5) {
            nodes { id identifier title state { id name type } comments { nodes { body } } team { id } }
          }
        }
        """,
        {"term": identifier},
    )
    nodes = ((data.get("searchIssues") or {}).get("nodes")) or []
    for node in nodes:
        if node.get("identifier") == identifier:
            return node
    return None


def team_state_id(key: str, team_id: str, name: str) -> Optional[str]:
    data = graphql(
        key,
        """
        query($id: String!) {
          team(id: $id) {
            states { nodes { id name type } }
          }
        }
        """,
        {"id": team_id},
    )
    nodes = (((data.get("team") or {}).get("states") or {}).get("nodes")) or []
    wanted = name.lower()
    for node in nodes:
        if (node.get("name") or "").lower() == wanted:
            return node.get("id")
    return None


def has_comment_prefix(issue: dict, prefix: str) -> bool:
    nodes = ((issue.get("comments") or {}).get("nodes")) or []
    for node in nodes:
        body = (node.get("body") or "").strip()
        if body.startswith(prefix) or f"\n{prefix}" in body:
            return True
    return False


def post_comment(key: str, issue_id: str, body: str) -> None:
    graphql(
        key,
        """
        mutation($id: String!, $body: String!) {
          commentCreate(input: { issueId: $id, body: $body }) {
            success
          }
        }
        """,
        {"id": issue_id, "body": body},
    )


def set_state(key: str, issue: dict, state_name: str) -> None:
    current = ((issue.get("state") or {}).get("name") or "")
    if current.lower() == state_name.lower():
        return
    state_id = team_state_id(key, issue["team"]["id"], state_name)
    if not state_id:
        raise RuntimeError(f"Linear state {state_name!r} not found")
    graphql(
        key,
        """
        mutation($id: String!, $stateId: String!) {
          issueUpdate(id: $id, input: { stateId: $stateId }) { success }
        }
        """,
        {"id": issue["id"], "stateId": state_id},
    )


def linear_apply(action: str, issue_id: str, agent: str, when: str, took: Optional[str] = None) -> str:
    # Rodney, Nov 20 2026 9:17 PM ET: "don't use linear". speed.csv stays the record; no
    # Linear comment or state write happens even if a key file exists (COS audit).
    return "linear-disabled"
    key = load_api_key()
    if not key:
        return "linear-skipped-no-key"
    issue = fetch_issue(key, issue_id)
    if not issue:
        return "linear-issue-not-found"
    if action == "sent":
        body = f"Sent to {agent}: {when}"
        if not has_comment_prefix(issue, f"Sent to {agent}:"):
            post_comment(key, issue["id"], body)
        set_state(key, issue, "In Progress")
        return "linear-sent-ok"
    if action == "done":
        body = f"Done by {agent}: {when} (took {took})"
        if not has_comment_prefix(issue, f"Done by {agent}:"):
            post_comment(key, issue["id"], body)
        set_state(key, issue, "Done")
        return "linear-done-ok"
    return "linear-unknown-action"


def cmd_sent(issue: str, agent: str, when: Optional[str]) -> int:
    when = iso_et(parse_iso(when) if when else now_et())
    row = upsert(issue, agent, sent=when)
    status = linear_apply("sent", issue, row["agent"], row["sent"])
    log_event(issue, "speed-sent", f"agent={row['agent']} sent={row['sent']} {status}")
    print(f"{issue} sent to {row['agent']} at {row['sent']} ({status})")
    return 0


def cmd_done(issue: str, agent: str, when: Optional[str]) -> int:
    when = iso_et(parse_iso(when) if when else now_et())
    rows = {r["issue"]: r for r in load_rows()}
    existing = rows.get(issue, {})
    sent = existing.get("sent") or ""
    if not sent:
        # Still record done; duration unknown until a sent time exists.
        upsert(issue, agent, done=when)
        row = [r for r in load_rows() if r["issue"] == issue][0]
        took = fmt_took(int(row["minutes"])) if row.get("minutes") else "unknown"
    else:
        mins = minutes_between(sent, when)
        row = upsert(issue, agent or existing.get("agent", ""), done=when)
        took = fmt_took(int(row["minutes"] or mins))
    status = linear_apply("done", issue, row["agent"], when, took)
    log_event(issue, "speed-done", f"agent={row['agent']} done={when} took={took} {status}")
    print(f"{issue} done by {row['agent']} at {when} (took {took}) ({status})")
    return 0


def tasks_done_issues() -> dict[str, str]:
    """Map linear_issue -> owner for TASKS.tsv rows whose status is DONE."""
    found: dict[str, str] = {}
    if not TASKS.exists():
        return found
    with TASKS.open(encoding="utf-8") as fh:
        header = fh.readline().rstrip("\n").split("\t")
        idx = {name: i for i, name in enumerate(header)}
        issue_i = idx.get("linear_issue")
        owner_i = idx.get("owner")
        status_i = idx.get("status")
        if issue_i is None or status_i is None:
            return found
        for line in fh:
            cols = line.rstrip("\n").split("\t")
            if len(cols) <= max(issue_i, status_i):
                continue
            if (cols[status_i] or "").strip().upper() != "DONE":
                continue
            issue = (cols[issue_i] or "").strip()
            if not issue or "/" in issue:
                continue
            owner = cols[owner_i].strip() if owner_i is not None and owner_i < len(cols) else ""
            found[issue] = owner
    return found


def cmd_sync() -> int:
    rows = load_rows()
    done_map = tasks_done_issues()
    updated = 0
    for row in rows:
        issue = row.get("issue") or ""
        if not issue or row.get("done"):
            continue
        if issue in done_map:
            agent = row.get("agent") or done_map.get(issue) or ""
            cmd_done(issue, agent, None)
            updated += 1
    # If Linear is available, close rows already marked Done there.
    key = load_api_key()
    linear_closed = 0
    if key:
        for row in load_rows():
            if row.get("done") or not row.get("sent"):
                continue
            try:
                issue = fetch_issue(key, row["issue"])
            except Exception as exc:
                log_event(row["issue"], "speed-sync-error", str(exc)[:200])
                continue
            if not issue:
                continue
            state_type = ((issue.get("state") or {}).get("type") or "").lower()
            state_name = ((issue.get("state") or {}).get("name") or "").lower()
            if state_type == "completed" or state_name == "done":
                completed = iso_et(now_et())
                cmd_done(row["issue"], row.get("agent") or "", completed)
                linear_closed += 1
    summary = f"tasks_done={updated} linear_closed={linear_closed}"
    log_event("watchdog", "speed-sync", summary)
    print(summary)
    return 0


def usage() -> int:
    print("Usage: speed.py sent|done ISSUE AGENT [iso-time-ET]", file=sys.stderr)
    print("       speed.py sync", file=sys.stderr)
    return 2


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return usage()
    cmd = argv[1]
    try:
        if cmd == "sync":
            return cmd_sync()
        if cmd in {"sent", "done"}:
            if len(argv) < 4:
                return usage()
            issue, agent = argv[2], argv[3]
            when = argv[4] if len(argv) > 4 else None
            if cmd == "sent":
                return cmd_sent(issue, agent, when)
            return cmd_done(issue, agent, when)
        return usage()
    except Exception as exc:
        log_event("speed", "error", str(exc)[:300])
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
