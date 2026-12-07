#!/usr/bin/env python3
"""Mirror state/delegation_log.tsv (source of truth) to the Notion 'Delegation Log' database under
Personal Home (rules/DELEGATION_LOG_RULE.md). One-way, Mini to Notion. Never deletes Notion rows.

Notion database: https://app.notion.com/p/42c1fa2d4b9e8177ac90ff214b00de5e
Data source:     collection://42c1fa2d-4b9e-81a9-8023-000b9fe87e4a

Modes:
  plan          write state/delegation_log_notion_outbox.json with every id whose latest revision is not
                yet mirrored (default). Chief of Staff applies it with the Notion connector (create a row,
                or update the row whose ID matches), then runs 'mark'.
  mark ID:REV[:PAGE_URL] ...   record rows as mirrored in state/delegation_log_notion_state.json
  push          if NOTION_TOKEN is in the environment (fetched from LastPass at run time, never stored or
                printed), upsert directly through the Notion API, then mark. Otherwise behaves like plan.
"""
import argparse, json, os, sys, urllib.request
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import delegation_log as dl

DB_URL = "https://app.notion.com/p/42c1fa2d4b9e8177ac90ff214b00de5e"
DS_ID = "42c1fa2d-4b9e-81a9-8023-000b9fe87e4a"
DB_ID = "42c1fa2d-4b9e-8177-ac90-ff214b00de5e"
PROPS = [("userDefined:ID", "id"), ("Task", "task"), ("Task type", "task_type"), ("Bot", "bot"), ("Tool", "tool"),
         ("Outcome", "outcome"), ("Failure reason", "failure_reason"), ("Learned", "learned"),
         ("Delegated by", "delegated_by"), ("Evidence", "evidence"), ("Date ET", "date_et"), ("Revision", "rev")]


def state_path(q): return q / "state" / "delegation_log_notion_state.json"


def load_state(q):
    p = state_path(q)
    return json.loads(p.read_text()) if p.exists() else {}


def pending(q):
    st = load_state(q)
    out = []
    for r in dl.current(dl.read_rows(q)):
        s = st.get(r["id"], {})
        if int(s.get("rev", 0)) < int(r["rev"]):
            props = {k: (int(r[c]) if c == "rev" else r.get(c, "")) for k, c in PROPS}
            out.append({"id": r["id"], "rev": int(r["rev"]), "page_url": s.get("page_url", ""), "properties": props})
    return out


def plan(q):
    rows = pending(q)
    ob = q / "state" / "delegation_log_notion_outbox.json"
    ob.write_text(json.dumps({"database": DB_URL, "data_source_id": DS_ID, "generated_et": dl.now_et(),
                              "upserts": rows}, indent=1))
    print(f"notion sync: {len(rows)} row(s) to mirror, outbox state/delegation_log_notion_outbox.json")
    return rows


def mark(q, items):
    st = load_state(q)
    for it in items:
        parts = it.split(":", 2)
        st[parts[0]] = {"rev": int(parts[1]), "page_url": parts[2] if len(parts) > 2 else st.get(parts[0], {}).get("page_url", ""),
                        "synced_et": dl.now_et()}
    state_path(q).write_text(json.dumps(st, indent=1))
    print(f"notion sync: marked {len(items)}")


def _api(method, path, body, token):
    req = urllib.request.Request("https://api.notion.com/v1/" + path, method=method,
                                 data=json.dumps(body).encode(), headers={"Authorization": "Bearer " + token,
                                 "Notion-Version": "2022-06-28", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def _api_props(p):
    out = {}
    for k, v in p.items():
        name = "ID" if k == "userDefined:ID" else k
        if name == "ID": out[name] = {"title": [{"text": {"content": str(v)[:1900]}}]}
        elif name in ("Task type", "Bot", "Outcome"): out[name] = {"select": {"name": str(v)} if v else None}
        elif name == "Revision": out[name] = {"number": v}
        else: out[name] = {"rich_text": [{"text": {"content": str(v)[:1900]}}] if v else []}
    return out


def push(q):
    token = os.environ.get("NOTION_TOKEN")
    if not token:
        print("notion sync: NOTION_TOKEN not set, writing outbox for the Notion connector instead")
        return plan(q)
    done = []
    for r in pending(q):
        props = _api_props(r["properties"])
        found = _api("POST", f"databases/{DB_ID}/query", {"filter": {"property": "ID", "title": {"equals": r["id"]}}}, token)
        if found.get("results"):
            pg = found["results"][0]; _api("PATCH", f"pages/{pg['id']}", {"properties": props}, token)
        else:
            pg = _api("POST", "pages", {"parent": {"database_id": DB_ID}, "properties": props}, token)
        done.append(f"{r['id']}:{r['rev']}:{pg.get('url', '')}")
    if done: mark(q, done)
    print(f"notion sync: pushed {len(done)}")
    return done


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", nargs="?", default="plan", choices=["plan", "mark", "push"])
    ap.add_argument("items", nargs="*"); ap.add_argument("--queue")
    a = ap.parse_args(argv)
    q = dl.queue(a.queue)
    if a.mode == "mark": mark(q, a.items)
    elif a.mode == "push": push(q)
    else: plan(q)
    return 0


if __name__ == "__main__":
    sys.exit(main())
