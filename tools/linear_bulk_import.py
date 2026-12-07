#!/usr/bin/env python3
"""Bulk create Board-mirror issues in Linear (team SAF) from a linear_migrate CSV.

Why this exists: the Linear MCP connector creates one issue per call, so 2,438 rows
need the GraphQL API. Idempotency comes from the "[<Board ID>] " title prefix plus
label "Board mirror": before creating, the script reads every existing mirror issue
back from Linear and skips any Board ID already there, so reruns and crashes never
duplicate. The checkpoint file only records progress; Linear read-back is the truth.
The API key is read from ~/agent-queue/secrets/linear.env and never printed.

Usage: linear_bulk_import.py CSV [--ids-file trial20_ids.json] [--exclude-ids-file ...]
       [--limit N] [--batch 25] [--dry-run]
"""
import argparse, csv, json, os, re, sys, time, urllib.request, urllib.error
from pathlib import Path

ROOT = Path.home() / "agent-queue"
ENV = ROOT / "secrets" / "linear.env"
STATE = ROOT / "state" / "linear_migration"
CKPT = STATE / "bulk_checkpoint.json"
LOG = STATE / "bulk_import.log"
API = "https://api.linear.app/graphql"
PRIO = {"No priority": 0, "Urgent": 1, "High": 2, "Medium": 3, "Low": 4}
TEAM_KEY = "SAF"

def key():
    for line in ENV.read_text().splitlines():
        if line.startswith("LINEAR_API_KEY="):
            return line.split("=", 1)[1].strip()
    sys.exit("LINEAR_API_KEY missing in secrets/linear.env")
KEY = None

def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ET ") + msg
    print(line, flush=True)
    with open(LOG, "a") as f: f.write(line + "\n")

def gql(query, variables=None, tries=8):
    global KEY
    KEY = KEY or key()
    body = json.dumps({"query": query, "variables": variables or {}}).encode()
    delay = 5
    for i in range(tries):
        req = urllib.request.Request(API, body, {"Authorization": KEY, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            txt = e.read().decode("utf8", "replace")[:300]
            if e.code in (429, 500, 502, 503, 504) or "RATELIMITED" in txt:
                reset = e.headers.get("X-RateLimit-Requests-Reset") or e.headers.get("X-RateLimit-Complexity-Reset")
                wait = delay
                if reset and reset.isdigit():
                    wait = max(delay, min(300, int(reset) / (1000 if int(reset) > 10**10 else 1) - time.time() + 1))
                log(f"backoff {wait:.0f}s after HTTP {e.code}")
                time.sleep(wait); delay = min(delay * 2, 120); continue
            sys.exit(f"HTTP {e.code}: {txt}")
        except (urllib.error.URLError, TimeoutError) as e:
            log(f"backoff {delay}s after {type(e).__name__}"); time.sleep(delay); delay = min(delay * 2, 120); continue
        errs = data.get("errors")
        if errs and any("ratelimit" in json.dumps(e).lower() for e in errs):
            log(f"backoff {delay*2}s (graphql ratelimited)"); time.sleep(delay * 2); delay = min(delay * 2, 120); continue
        return data
    sys.exit("gave up after retries")

def board_id(title):
    m = re.match(r"\[([^\]]+)\]", title)
    return m.group(1) if m else None

def lookups():
    d = gql('{ teams(first:50){nodes{id key name states{nodes{id name}} labels(first:250){nodes{id name}}}} users(first:100){nodes{id name}} projects(first:100){nodes{id name}} }')
    if d.get("errors"): sys.exit("lookup failed: " + json.dumps(d["errors"])[:300])
    d = d["data"]
    team = next(t for t in d["teams"]["nodes"] if t["key"] == TEAM_KEY)
    states = {s["name"]: s["id"] for s in team["states"]["nodes"]}
    labels = {l["name"]: l["id"] for l in team["labels"]["nodes"]}
    # workspace labels too
    wl = gql('{ issueLabels(first:250){nodes{id name team{key}}} }')["data"]["issueLabels"]["nodes"]
    for l in wl:
        if l["name"] not in labels and (l["team"] is None or l["team"]["key"] == TEAM_KEY): labels[l["name"]] = l["id"]
    users = {u["name"]: u["id"] for u in d["users"]["nodes"]}
    projects = {p["name"]: p["id"] for p in d["projects"]["nodes"]}
    return team["id"], states, labels, users, projects

def existing_ids():
    """Board IDs of every mirror issue already in Linear (read-back = truth)."""
    ids = {}; after = None
    while True:
        d = gql('query($a:String){ issues(first:200, after:$a, filter:{labels:{name:{eq:"Board mirror"}}}){ nodes{identifier title} pageInfo{hasNextPage endCursor} } }', {"a": after})
        if d.get("errors"): sys.exit("read-back failed: " + json.dumps(d["errors"])[:300])
        c = d["data"]["issues"]
        for n in c["nodes"]:
            b = board_id(n["title"])
            if b: ids[b] = n["identifier"]
        if not c["pageInfo"]["hasNextPage"]: return ids
        after = c["pageInfo"]["endCursor"]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv"); ap.add_argument("--ids-file"); ap.add_argument("--exclude-ids-file")
    ap.add_argument("--limit", type=int); ap.add_argument("--batch", type=int, default=25)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    rows = list(csv.DictReader(open(a.csv)))
    if a.ids_file:
        want = set(json.load(open(a.ids_file))); rows = [r for r in rows if board_id(r["Title"]) in want]
    if a.exclude_ids_file:
        ex = set(json.load(open(a.exclude_ids_file))); rows = [r for r in rows if board_id(r["Title"]) not in ex]
    team_id, states, labels, users, projects = lookups()
    have = existing_ids()
    todo = [r for r in rows if board_id(r["Title"]) not in have]
    if a.limit: todo = todo[:a.limit]
    log(f"csv rows={len(rows)} already in Linear={len(rows)-len([r for r in rows if board_id(r['Title']) not in have])} to create={len(todo)}")
    # create missing labels (labels only; never delete)
    need = {l for r in todo for l in r["Labels"].split(", ") if l}
    for l in sorted(need - set(labels)):
        if a.dry_run: log(f"would create label {l}"); continue
        d = gql('mutation($i:IssueLabelCreateInput!){ issueLabelCreate(input:$i){ success issueLabel{id name} } }', {"i": {"name": l, "teamId": team_id}})
        labels[l] = d["data"]["issueLabelCreate"]["issueLabel"]["id"]; log(f"created label {l}")
    missing_proj = {r["Project"] for r in todo if r["Project"] and r["Project"] not in projects}
    if missing_proj: sys.exit(f"projects missing in Linear: {sorted(missing_proj)}")
    missing_state = {r["Status"] for r in todo} - set(states)
    if missing_state: sys.exit(f"states missing: {missing_state}")
    if a.dry_run: log("dry run ok"); return
    ck = json.load(open(CKPT)) if CKPT.exists() else {"created": {}}
    made = fail = 0
    for i in range(0, len(todo), a.batch):
        chunk = todo[i:i + a.batch]; inputs = []
        for r in chunk:
            inp = {"teamId": team_id, "title": r["Title"], "description": r["Description"],
                   "stateId": states[r["Status"]], "priority": PRIO.get(r["Priority"], 0),
                   "labelIds": [labels[l] for l in r["Labels"].split(", ") if l]}
            if r["Project"]: inp["projectId"] = projects[r["Project"]]
            if r["Assignee"] and r["Assignee"] in users: inp["assigneeId"] = users[r["Assignee"]]
            if r["Created"]: inp["createdAt"] = r["Created"].replace(" ", "T") + ":00-05:00"
            if r["Due Date"]: inp["dueDate"] = r["Due Date"]
            inputs.append(inp)
        d = gql('mutation($i:[IssueCreateInput!]!){ issueBatchCreate(input:{issues:$i}){ success issues{identifier title} } }', {"i": inputs})
        res = (d.get("data") or {}).get("issueBatchCreate")
        if d.get("errors") or not res or not res.get("success"):
            log("batch error: " + json.dumps(d.get("errors"))[:300] + " -> falling back to single creates for this chunk")
            have = existing_ids()  # a partial batch may have landed
            for r, inp in zip(chunk, inputs):
                if board_id(r["Title"]) in have: continue
                s = gql('mutation($i:IssueCreateInput!){ issueCreate(input:$i){ success issue{identifier title} } }', {"i": inp})
                ok = (s.get("data") or {}).get("issueCreate")
                if ok and ok["success"]: ck["created"][board_id(ok["issue"]["title"])] = ok["issue"]["identifier"]; made += 1
                else: fail += 1; log("single create failed: " + board_id(r["Title"]) + " " + json.dumps(s.get("errors"))[:200])
        else:
            for n in res["issues"]: ck["created"][board_id(n["title"])] = n["identifier"]
            made += len(res["issues"])
        json.dump(ck, open(CKPT, "w"))
        log(f"progress {i+len(chunk)}/{len(todo)} made={made} fail={fail}")
        time.sleep(1.0)
    log(f"done made={made} fail={fail}")

if __name__ == "__main__":
    main()
