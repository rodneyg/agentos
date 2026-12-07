#!/usr/bin/env python3
"""Send receipts: the only source for "sent" / "sending" claims (Dec 5 2026, t2337u phantom-send fix).

Incident: Launch Lead said "Outreach waves 2 to 5 are sending now" at 7:15 AM ET Dec 5 with zero sends behind
it: no send_queue reserve, no direct_send run, no sent-ledger row, nothing in Gmail Sent, and the X runner
(state/ll-xpost-1205/xpost.py) logged POSTED from a tab redirect, never from a status id (row 17 ImBenHultin
was logged POSTED at 08:25:46 and never went live).

Rule in code: a claim counts only sends that carry a real id.
  email -> sent-ledger.tsv row, status sent, gmail_message_id non-empty
  x     -> an xverified.tsv row with a numeric status id, reconciled against the X API

CLI:
  send_receipts.py claim --task AGENTOS-W2-1204 --task MINI-W2-1204 [--x-dir state/ll-xpost-1205] [--since 2026-12-05]
      prints real counts and ids; exit 3 when there are zero receipts ("do not say sending")
  send_receipts.py xverify --dir state/ll-xpost-1205 --posts POSTS.json
      POSTS.json: X API get_users_posts data (list or {"data": [...]}). Matches each runner row to a live
      reply by parent id, writes xverified.tsv (seq, handle, parent, status_id, url, verdict) and flags
      PHANTOM rows (runner said submitted/posted, no live reply).
"""
from __future__ import annotations
import argparse, csv, json, re, sys
from collections import Counter
from pathlib import Path

Q = Path.home() / "agent-queue"
HANDLE_RE = re.compile(r"(?<![\w@])@(\w{1,15})")


def email_receipts(tasks, since=""):
    out = []
    p = Q / "sent-ledger.tsv"
    if not p.is_file():
        return out
    with p.open(encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f, delimiter="\t"):
            if tasks and (r.get("task") or "") not in tasks:
                continue
            if since and (r.get("sent_at_et") or "") < since:
                continue
            if (r.get("status") or "") == "sent" and (r.get("gmail_message_id") or "").strip():
                out.append(r)
    return out


def x_receipts(xdir):
    p = Path(xdir) / "xverified.tsv"
    if not p.is_file():
        return []
    with p.open(encoding="utf-8", newline="") as f:
        return [r for r in csv.DictReader(f, delimiter="\t") if (r.get("status_id") or "").isdigit() and r.get("verdict") == "LIVE"]


def cmd_claim(a):
    em = email_receipts(set(a.task or []), a.since or "")
    xs = []
    for d in a.x_dir or []:
        xs += x_receipts(d)
    print(json.dumps({"emails_sent": len(em), "x_replies_live": len(xs),
                      "emails": [{"to": r["to"], "task": r["task"], "gmail_message_id": r["gmail_message_id"], "sent_at_et": r["sent_at_et"]} for r in em],
                      "x": [{"handle": r["handle"], "url": r["url"]} for r in xs]}, indent=1))
    if not em and not xs:
        print("NO RECEIPTS: nothing has been sent. Do not say sent or sending.", file=sys.stderr)
        return 3
    return 0


def cmd_xverify(a):
    d = Path(a.dir)
    posts = json.loads(Path(a.posts).read_text())
    posts = posts.get("data", posts) if isinstance(posts, dict) else posts
    by_parent = {}
    for p in posts:
        for ref in p.get("referenced_tweets") or p.get("referenced_posts") or []:
            if ref.get("type") == "replied_to":
                by_parent.setdefault(ref["id"], []).append(p)
    claimed = {}
    for line in (d / "xpost.log").read_text().splitlines():
        f = line.split("\t")
        if len(f) > 4 and f[1] in ("POSTED", "SUBMITTED"):
            claimed[f[2]] = (f[3], f[4])
    rows, bad = [], 0
    for seq, (h, parent) in sorted(claimed.items(), key=lambda kv: int(kv[0])):
        live = by_parent.get(parent) or []
        if live:
            p = live[0]
            text = (p.get("note_tweet") or {}).get("text") or p.get("text") or ""
            dup = [x for x, c in Counter(m.lower() for m in HANDLE_RE.findall(text)).items() if c > 1]
            verdict = "LIVE" if not dup else "LIVE_DOUBLED_HANDLE"
            rows.append([seq, h, parent, p["id"], f"https://x.com/Rg2official/status/{p['id']}", verdict])
            bad += bool(dup)
        else:
            rows.append([seq, h, parent, "", "", "PHANTOM"])
            bad += 1
    with (d / "xverified.tsv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter="\t", lineterminator="\n")
        w.writerow(["seq", "handle", "parent", "status_id", "url", "verdict"])
        w.writerows(rows)
    c = Counter(r[5] for r in rows)
    print(json.dumps(dict(c)))
    for r in rows:
        if r[5] != "LIVE":
            print("\t".join(r))
    return 1 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("claim"); c.add_argument("--task", action="append"); c.add_argument("--x-dir", action="append"); c.add_argument("--since")
    x = sub.add_parser("xverify"); x.add_argument("--dir", required=True); x.add_argument("--posts", required=True)
    a = ap.parse_args(argv)
    return cmd_claim(a) if a.cmd == "claim" else cmd_xverify(a)


if __name__ == "__main__":
    sys.exit(main())
