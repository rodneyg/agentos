#!/usr/bin/env python3
"""Task Board -> Linear mirror migration (Rodney, Dec 4 2026; docs/LINEAR_MIGRATION.md).

The Task Board Sheet stays the source of truth. Linear is a read-only MIRROR. This tool never writes
the Board. It reads a Board export CSV (tools/sheets_export_tasks_csv.mjs output, e.g.
state/taskboard/board-live-*.csv), maps every row to a Linear issue payload, tracks what is already
in Linear through a checkpoint, and audits Linear against the Board.

  linear_migrate.py plan    --source CSV                   -> state/linear_migration/plan.jsonl (+ mapping stats)
  linear_migrate.py batch   --n 25 [--tranche pilot|active|all] -> next payloads not yet imported (JSONL on stdout)
  linear_migrate.py ingest  --dump F1.json [F2.json ...]   -> checkpoint from a Linear read-back (list_issues dumps)
  linear_migrate.py audit   --dump F1.json [...] [--scope imported|all] -> state/linear_audit/<ts>.md and .csv
  linear_migrate.py export-csv                             -> state/linear_migration/linear_import.csv (bulk importer path)

Writes to Linear happen outside this tool (the Linear MCP connector save_issue, one call per payload),
because the Mini has no Linear API key and minting one needs Rodney's approval. The checkpoint is
rebuilt ONLY from Linear read-backs, never from what a caller says it created, so a rerun cannot
duplicate: an issue whose title starts with "[<Board ID>]" and carries the "Board mirror" label is
treated as already imported.
"""
from __future__ import annotations

import argparse, collections, csv, json, os, re, sys
from datetime import datetime
from pathlib import Path

Q = Path(os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")
MIG = Q / "state" / "linear_migration"
AUD = Q / "state" / "linear_audit"
PLAN = MIG / "plan.jsonl"
CKPT = MIG / "checkpoint.json"
SHEET = "1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90"
TEAM = "Income Lab"
MIRROR_LABEL = "Board mirror"

# ---- status: Board word -> (Linear state, Board status label or None). Nothing collapses silently:
# Failed, Blocked, Deferred, Waiting on Rodney and Done stay distinguishable by state+label.
STATUS_MAP = {
    "done": ("Done", None), "verified": ("Done", None),
    "canceled": ("Canceled", None), "cancelled": ("Canceled", None),
    "duplicate": ("Duplicate", None),
    "failed": ("Canceled", "Board: Failed"),
    "blocked": ("Todo", "Board: Blocked"),
    "needs attention": ("Todo", "Board: Blocked"),
    "waiting on rodney": ("Todo", "Board: Waiting on Rodney"),
    "parked": ("Backlog", "Board: Deferred"), "hold": ("Backlog", "Board: Deferred"),
    "scheduled": ("Backlog", "Board: Deferred"), "pending": ("Backlog", "Board: Deferred"),
    "skipped": ("Backlog", "Board: Deferred"), "deferred": ("Backlog", "Board: Deferred"),
    "backlog": ("Backlog", None),
    "todo": ("Todo", None), "ready": ("Todo", None),
    "in progress": ("In Progress", None),
    "in review": ("In Review", None), "review": ("In Review", None), "pr opened (not merged)": ("In Review", None),
}
UNPARSED = ("Todo", "Board: No status")


def map_status(raw: str):
    s = (raw or "").strip().lower()
    if s in STATUS_MAP:
        return STATUS_MAP[s]
    for pre in ("failed", "skipped", "pending", "blocked"):
        if s.startswith(pre):
            return STATUS_MAP[pre]
    return UNPARSED  # blank, "Empty", "No change", or an Area/Agent word typed in the Status column


PRIORITY_MAP = {"urgent": 1, "high": 2, "medium": 3, "low": 4}


def map_priority(raw: str) -> int:
    return PRIORITY_MAP.get((raw or "").strip().lower(), 0)


def map_agent(raw: str):
    a = (raw or "").strip().lower()
    if not a or a in ("ready", "done"):
        return None
    if a == "rodney":
        return "Rodney"  # real Linear user: becomes the assignee, not a label
    if "instinct" in a: return "Agent: Instinct"
    if "dots" in a: return "Agent: Dots"
    if "muse" in a: return "Agent: Muse"
    if a in ("chief of staff", "cos", "cos / claude") or a.startswith("grok bot"): return "Agent: Chief of Staff"
    if "launch lead" in a: return "Agent: Launch Lead"
    if a.startswith("gemini"): return "Agent: Gemini"
    if a.startswith("claude"): return "Agent: Claude"
    if a.startswith("local model"): return "Agent: Local model"
    if a.startswith("codex") or a.startswith("browser-parallel") or a in ("mini headless", "headless", "mini (next-queue)"):
        return "Agent: Codex"
    return "Agent: Other"  # Jobs, Products, Mini Ops, Cursor Agent: raw value kept in the description


AREA_PROJECT = {}
for p, names in {
    "SafeDose": ["safedose", "safedose landing page", "safe", "safeapi", "safe easy privacy", "safe-dose-landing-page", "safedose-landing"],
    "Vouch": ["vouch"],
    "Phantom": ["phantom", "phantom audio lab", "phantom + omi"],
    "Job Search": ["jobs", "jobs / investor-network hiring"],
    "Agent Ops": ["operations", "system", "agent ops", "ops", "agent system", "mini ops", "mini ops / continuity", "queue operations", "control", "security", "github"],
    "Income Experiments": ["income", "revenue", "experiments", "revenue ops"],
    "Next income tests": ["distribution", "launch", "outreach", "follow-on", "investors", "relationships", "network / investor reconnect", "consulting", "opportunities", "opportunity"],
    "ScreenHawk": ["screenhawk"], "TempleToss": ["templetoss"], "SeenClearly": ["seenclearly"],
}.items():
    for n in names:
        AREA_PROJECT[n] = p
OTHER_PROJECT = "Other products (Board mirror)"


def map_project(raw: str):
    a = (raw or "").strip().lower()
    if not a:
        return None
    return AREA_PROJECT.get(a, OTHER_PROJECT)


def board_key(row, n):
    return (row.get("ID") or "").strip() or f"BOARD-ROW-{n}"


def clip(s, n=1500):
    s = (s or "").strip()
    return s if len(s) <= n else s[:n] + " [clipped; full text on the Board]"


def build(row, n):
    key = board_key(row, n)
    state, slabel = map_status(row.get("Status"))
    agent = map_agent(row.get("Agent"))
    labels = [MIRROR_LABEL] + ([slabel] if slabel else []) + ([agent] if agent and agent.startswith("Agent:") else [])
    title_src = (row.get("Title") or "").strip() or "(untitled on Board)"
    fields = [("Board ID", key), ("Board row", str(n)), ("Board status (raw)", row.get("Status")),
              ("Agent (raw)", row.get("Agent")), ("Product/Area (raw)", row.get("Product/Area")),
              ("Priority (raw)", row.get("Priority")), ("Board Linear ID", row.get("Linear ID")),
              ("Sent to agent", row.get("Sent to agent")), ("Created (ET)", row.get("Created (ET)")),
              ("Started (ET)", row.get("Started (ET)")), ("Finished (ET)", row.get("Finished (ET)")),
              ("Done at (ET)", row.get("Done at (ET)")), ("Recurrence", row.get("Recurrence"))]
    meta = "\n".join(f"- **{k}:** {clip(v, 300)}" for k, v in fields if (v or "").strip())
    body = []
    for k in ("Description / acceptance criteria", "Result / PR link", "Blocker / needs Rodney", "Notes", "Why (evidence)"):
        if (row.get(k) or "").strip():
            body.append(f"**{k}:** {clip(row.get(k))}")
    desc = ("> [!NOTE]\n> Mirror of the Agent Task Board (the source of truth). Edit the Board, not this issue.\n\n"
            + meta + ("\n\n" + "\n\n".join(body) if body else "")
            + f"\n\nBoard-ID: {key}\n")
    def et_date(raw):
        s = (raw or "").strip()
        if not s:
            return ""
        s = s.replace(" ET", "").strip()
        return s
    p = {"board_id": key, "row": n, "team": TEAM, "title": f"[{key}] {title_src}"[:250],
         "state": state, "priority": map_priority(row.get("Priority")), "labels": labels,
         "project": map_project(row.get("Product/Area")),
         "assignee": "Example Owner" if agent == "Rodney" else None,
         "dueDate": None,  # the Board has no due date column
         "created": et_date(row.get("Created (ET)")),
         "started": et_date(row.get("Started (ET)")),
         "completed": et_date(row.get("Finished (ET)") or row.get("Done at (ET)")) if state == "Done" else "",
         "description": desc,
         "links": [{"url": f"https://docs.google.com/spreadsheets/d/{SHEET}/edit#gid=1998753471&range=A{n}", "title": f"Task Board {key}"}],
         "status_raw": row.get("Status") or "", "existing_linear": None}
    li = (row.get("Linear ID") or "").strip()
    if re.fullmatch(r"SAF-\d+", li):
        p["existing_linear"] = li  # a native Linear issue already exists; link, do not create a duplicate
    return p


def read_board(src):
    with open(src, newline="") as f:
        rows = list(csv.DictReader(f))
    return [(r, i + 2) for i, r in enumerate(rows)]  # row 1 is the header


def cmd_plan(a):
    MIG.mkdir(parents=True, exist_ok=True)
    out, stats = [], collections.defaultdict(collections.Counter)
    seen = collections.Counter()
    for r, n in read_board(a.source):
        p = build(r, n)
        seen[p["board_id"]] += 1
        out.append(p)
        stats["state"][(p["status_raw"], p["state"], ",".join(l for l in p["labels"] if l.startswith("Board:")))] += 1
        stats["agent"][next((l for l in p["labels"] if l.startswith("Agent:")), p["assignee"] or "(none)")] += 1
        stats["project"][p["project"] or "(none)"] += 1
        stats["priority"][p["priority"]] += 1
    with open(PLAN, "w") as f:
        for p in out:
            f.write(json.dumps(p) + "\n")
    meta = {"source": str(a.source), "rows": len(out), "planned_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "duplicate_board_ids": {k: v for k, v in seen.items() if v > 1},
            "stats": {k: [[list(kk) if isinstance(kk, tuple) else kk, vv] for kk, vv in v.most_common()] for k, v in stats.items()}}
    (MIG / "plan_meta.json").write_text(json.dumps(meta, indent=1))
    print(json.dumps({"rows": len(out), "dupe_ids": len(meta["duplicate_board_ids"])}))


def load_plan():
    return [json.loads(l) for l in open(PLAN)]


def load_ckpt():
    return json.loads(CKPT.read_text()) if CKPT.exists() else {"imported": {}, "updated_at": None}


def tranche(plan, name):
    if name == "all":
        return plan
    if name == "active":
        act = {"In Progress", "In Review"}
        return [p for p in plan if p["state"] in act or "Board: Waiting on Rodney" in p["labels"]]
    # pilot: smallest set covering every raw status, priority, agent label, project, plus existing-link rows
    pick, cover = [], set()
    for p in plan:
        keys = {("s", p["status_raw"]), ("p", p["priority"]), ("pr", p["project"]), ("e", bool(p["existing_linear"]))}
        keys |= {("l", l) for l in p["labels"]}
        if p["assignee"]: keys.add(("a", p["assignee"]))
        if keys - cover:
            pick.append(p); cover |= keys
    return pick


def cmd_batch(a):
    ck = load_ckpt()["imported"]
    todo = [p for p in tranche(load_plan(), a.tranche) if p["board_id"] not in ck and not p["existing_linear"]]
    for p in todo[: a.n]:
        print(json.dumps({k: v for k, v in p.items() if k in ("board_id", "team", "title", "state", "priority", "labels", "project", "assignee", "description", "links") and v not in (None, [])}))
    print(json.dumps({"_remaining_in_tranche": max(0, len(todo) - a.n)}), file=sys.stderr)


TITLE_KEY = re.compile(r"^\[([^\]]+)\]\s")


def read_dumps(files):
    issues = []
    for fp in files:
        txt = Path(fp).read_text()
        try:
            d = json.loads(txt)
        except json.JSONDecodeError:  # connector result files may wrap the JSON
            d = json.loads(txt[txt.index("{"): txt.rindex("}") + 1])
        issues += d.get("issues", d if isinstance(d, list) else [])
    return issues


def cmd_ingest(a):
    issues = read_dumps(a.dump)
    ck = load_ckpt(); imp = ck["imported"]; dup = collections.defaultdict(list)
    for i in issues:
        m = TITLE_KEY.match(i.get("title", ""))
        if not m or MIRROR_LABEL not in (i.get("labels") or []):
            continue
        dup[m.group(1)].append(i["id"])
        imp[m.group(1)] = i["id"]
    ck["duplicates_in_linear"] = {k: v for k, v in dup.items() if len(v) > 1}
    ck["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    CKPT.write_text(json.dumps(ck, indent=1))
    print(json.dumps({"imported": len(imp), "dupes": len(ck["duplicates_in_linear"])}))


def cmd_audit(a):
    AUD.mkdir(parents=True, exist_ok=True)
    plan = load_plan(); issues = read_dumps(a.dump)
    by_key = collections.defaultdict(list); native = {}
    for i in issues:
        native[i["id"]] = i
        m = TITLE_KEY.match(i.get("title", ""))
        if m and MIRROR_LABEL in (i.get("labels") or []):
            by_key[m.group(1)].append(i)
    rows, counts = [], collections.Counter()
    scope = plan if a.scope == "all" else [p for p in plan if p["board_id"] in by_key or p["existing_linear"]]
    for p in scope:
        found = by_key.get(p["board_id"], [])
        rec = {"board_id": p["board_id"], "board_row": p["row"], "linear_id": ",".join(i["id"] for i in found), "result": "pass", "issues": ""}
        probs = []
        if p["existing_linear"]:
            i = native.get(p["existing_linear"])
            rec["linear_id"] = p["existing_linear"]
            if not i:
                probs.append("missing:existing_linear_not_in_dump")
            else:
                probs.append("documented:native_issue_predates_mirror(not edited, Board status=%s, Linear=%s)" % (p["status_raw"], i.get("status")))
        elif not found:
            probs.append("missing")
        else:
            if len(found) > 1:
                probs.append("duplicate:%d" % len(found))
            i = found[0]
            if i.get("title") != p["title"]: probs.append("title")
            if i.get("status") != p["state"]: probs.append("status:%s!=%s" % (i.get("status"), p["state"]))
            want = {l for l in p["labels"] if l.startswith("Board:")}; have = {l for l in (i.get("labels") or []) if l.startswith("Board:")}
            if want != have: probs.append("status_label:%s!=%s" % (sorted(have), sorted(want)))
            ip = (i.get("priority") or {}).get("value", 0) if isinstance(i.get("priority"), dict) else (i.get("priority") or 0)
            if ip != p["priority"]: probs.append("priority:%s!=%s" % (ip, p["priority"]))
            wa = {l for l in p["labels"] if l.startswith("Agent:")}; ha = {l for l in (i.get("labels") or []) if l.startswith("Agent:")}
            if wa != ha: probs.append("agent:%s!=%s" % (sorted(ha), sorted(wa)))
            if (i.get("assignee") or None) != p["assignee"]: probs.append("assignee:%s!=%s" % (i.get("assignee"), p["assignee"]))
            if (i.get("dueDate") or None) != p["dueDate"]: probs.append("due:%s!=%s" % (i.get("dueDate"), p["dueDate"]))
        if probs:
            hard = [x for x in probs if not x.startswith("documented:")]
            rec["result"] = "fail" if hard else "documented"
            rec["issues"] = ";".join(probs)
            for x in probs: counts[x.split(":")[0] if not x.startswith("documented") else "documented"] += 1
        rows.append(rec)
    extra = [k for k in by_key if k not in {p["board_id"] for p in plan}]
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    with open(AUD / f"{ts}.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["board_id"]); w.writeheader(); w.writerows(rows)
    n = len(rows); ok = sum(1 for r in rows if r["result"] == "pass"); doc = sum(1 for r in rows if r["result"] == "documented")
    full = len(plan); cov = len([p for p in plan if p["board_id"] in by_key])
    md = [f"# Linear mirror audit {ts}", "", f"- Scope: {a.scope} ({n} Board rows checked; Board export has {full} rows)",
          f"- Linear mirror issues found: {sum(len(v) for v in by_key.values())} for {len(by_key)} Board IDs (coverage {cov}/{full} = {100*cov/max(full,1):.2f}%)",
          f"- Pass: {ok}/{n} = {100*ok/max(n,1):.2f}%; documented exceptions: {doc}; failing: {n-ok-doc}",
          f"- Mirror issues with no Board row: {len(extra)} {extra[:20]}", "", "## Discrepancies by type", ""]
    md += [f"- {k}: {v}" for k, v in counts.most_common()] or ["- none"]
    md += ["", "Fields compared: title, status (Linear state plus Board status label), priority, assignee (agent label, or Linear assignee for Rodney), due date (the Board has no due date column, so Linear must have none).", f"CSV: state/linear_audit/{ts}.csv"]
    (AUD / f"{ts}.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))


PRIORITY_NAMES = {0: "No priority", 1: "Urgent", 2: "High", 3: "Medium", 4: "Low"}
# Linear's CSV importer (packages/import LinearCsvImporter) splits Labels on ", " (comma space)
# and reads Title, Description, Priority (those names), Status, Assignee, Labels, Created,
# Completed, Started, Estimate. Project and Due Date are in the export template but are not
# imported today; they are included so a later importer can use them, and so a person can see them.
LINEAR_CSV_FIELDS = ["Title", "Description", "Status", "Priority", "Assignee", "Labels",
                     "Project", "Due Date", "Created", "Started", "Completed", "Archived"]
UNTITLED = {"", "(untitled on Board)"}


def is_untitled(p):
    src = (p["title"] or "").split("] ", 1)
    body = src[1] if len(src) == 2 else (p["title"] or "")
    return body.strip() in UNTITLED


def is_done(p):
    return p["state"] == "Done"  # Board Done or Verified


def csv_row(p):
    return {
        "Title": p["title"],
        "Description": p["description"],
        "Status": p["state"],
        "Priority": PRIORITY_NAMES.get(p["priority"], "No priority"),
        "Assignee": p["assignee"] or "",
        "Labels": ", ".join(p["labels"]),
        "Project": p["project"] or "",
        "Due Date": p.get("dueDate") or "",
        "Created": p.get("created") or "",
        "Started": p.get("started") or "",
        "Completed": p.get("completed") or "",
        "Archived": "",
    }


def write_linear_csv(path, rows):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=LINEAR_CSV_FIELDS, extrasaction="ignore")
        w.writeheader(); w.writerows(rows)
    return path


def active_pending(plan, ck=None):
    """Not Done/Verified, real title, not already in Linear, not a native SAF issue."""
    imported = (ck or load_ckpt()).get("imported", {})
    return [p for p in plan
            if not is_done(p) and not is_untitled(p)
            and p["board_id"] not in imported and not p["existing_linear"]]


def cmd_export_csv(a):
    plan = load_plan()
    rows = [csv_row(p) for p in plan if not p["existing_linear"]]
    print(write_linear_csv(MIG / "linear_import.csv", rows))


def cmd_export_active(a):
    """Active-only CSV (Chief of Staff, 8:00 PM ET Dec 4): skip Done history, untitled rows, already imported."""
    MIG.mkdir(parents=True, exist_ok=True)
    plan, ck = load_plan(), load_ckpt()
    pending = active_pending(plan, ck)
    # counts for the doc
    stats = {
        "board_rows": len(plan),
        "already_imported": len(ck.get("imported", {})),
        "native_existing_linear": sum(1 for p in plan if p["existing_linear"]),
        "done_or_verified": sum(1 for p in plan if is_done(p)),
        "untitled_not_done": sum(1 for p in plan if (not is_done(p)) and is_untitled(p)),
        "untitled_not_done_by_state": __import__("collections").Counter(
            p["state"] + (("/" + next((l for l in p["labels"] if l.startswith("Board:")), "")) if any(l.startswith("Board:") for l in p["labels"]) else "")
            for p in plan if (not is_done(p)) and is_untitled(p)
        ),
        "active_pending": len(pending),
        "active_pending_by_state": __import__("collections").Counter(
            p["state"] + (("/" + next((l for l in p["labels"] if l.startswith("Board:")), "")) if any(l.startswith("Board:") for l in p["labels"]) else "")
            for p in pending
        ),
        "source_plan": str(MIG / "plan_meta.json"),
        "written_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    # make Counter JSON-safe
    stats["untitled_not_done_by_state"] = dict(stats["untitled_not_done_by_state"])
    stats["active_pending_by_state"] = dict(stats["active_pending_by_state"])
    (MIG / "active_export_stats.json").write_text(json.dumps(stats, indent=1))
    path = write_linear_csv(MIG / "linear_import_active.csv", [csv_row(p) for p in pending])
    # 20-row trial: first one of every (state, Board-status label, priority-class, agent label,
    # project, assignee) combo that is still rare, so Failed/Deferred/Backlog are not crowded out
    # by the many early Todo rows.
    pick, cover = [], set()
    def rare_key(p):
        return (p["state"], next((l for l in p["labels"] if l.startswith("Board:")), ""),
                0 if p["priority"] == 0 else 1,
                next((l for l in p["labels"] if l.startswith("Agent:")), p["assignee"] or ""),
                bool(p["project"]), bool(p["assignee"]))
    # pass 1: unique rare keys
    for p in pending:
        k = rare_key(p)
        if k not in cover:
            pick.append(p); cover.add(k)
    # pass 2: unique projects not yet in the trial
    have_pr = {p["project"] for p in pick}
    for p in pending:
        if p["project"] and p["project"] not in have_pr and p["board_id"] not in {x["board_id"] for x in pick}:
            pick.append(p); have_pr.add(p["project"])
    # pass 3: fill to 20
    seen = {p["board_id"] for p in pick}
    for p in pending:
        if len(pick) >= 20:
            break
        if p["board_id"] not in seen:
            pick.append(p); seen.add(p["board_id"])
    pick = pick[:20]
    trial = write_linear_csv(MIG / "linear_import_trial20.csv", [csv_row(p) for p in pick])
    (MIG / "trial20_ids.json").write_text(json.dumps([p["board_id"] for p in pick], indent=1))
    print(json.dumps({"active": str(path), "n": len(pending), "trial": str(trial), "trial_n": len(pick), **{k: stats[k] for k in ("done_or_verified","untitled_not_done","already_imported")}}))


def main():
    ap = argparse.ArgumentParser(); sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("plan"); s.add_argument("--source", required=True)
    s = sp.add_parser("batch"); s.add_argument("--n", type=int, default=25); s.add_argument("--tranche", default="pilot")
    s = sp.add_parser("ingest"); s.add_argument("--dump", nargs="+", required=True)
    s = sp.add_parser("audit"); s.add_argument("--dump", nargs="+", required=True); s.add_argument("--scope", default="imported", choices=["imported", "all"])
    sp.add_parser("export-csv")
    sp.add_parser("export-active")
    a = ap.parse_args()
    {"plan": cmd_plan, "batch": cmd_batch, "ingest": cmd_ingest, "audit": cmd_audit, "export-csv": cmd_export_csv, "export-active": cmd_export_active}[a.cmd](a)


if __name__ == "__main__":
    main()
