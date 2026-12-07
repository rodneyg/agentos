#!/usr/bin/env python3
"""Record hard bounces from Gmail into the ledger (Nov 24 2026, Rodney t1169u: "watch bounces").

Why: seven hard bounces (Nov 22-24) were never recorded, so the same dead addresses stayed eligible and bounce rate
was invisible. This reads Gmail "Delivery Status Notification (Failure)" rows through tools/bounce_scan.mjs (read-only,
headless agent profile), finds the failed address (snippet, else the DSN thread id matched to a ledger thread id),
and runs send_queue.py record-bounce for addresses we actually mailed. Delays (temporary) are never recorded.
  bounce_sync.py [--dry-run] [--days 4]
Prints JSON {checked, recorded:[...], already:[...], unmatched:[...]}.
"""
from __future__ import annotations
import argparse, csv, json, os, re, subprocess, sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
Q = Path(os.environ.get("AQ_ROOT") or TOOLS.parent)
NODE = os.environ.get("NODE_BIN") or "/opt/homebrew/bin/node"
OWN = {"owner@example.com"}
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def read_tsv(p: Path):
    try:
        with open(p, encoding="utf-8", errors="replace", newline="") as fh:
            return list(csv.DictReader(fh, delimiter="\t"))
    except OSError:
        return []


def scan(days: int) -> dict:
    q = f'from:mailer-daemon subject:"Delivery Status Notification (Failure)" newer_than:{days}d'
    p = subprocess.run([NODE, str(TOOLS / "bounce_scan.mjs"), q], capture_output=True, text=True, timeout=300)
    try:
        return json.loads((p.stdout or "").strip().splitlines()[-1])
    except (IndexError, ValueError):
        return {"ok": False, "error": "bounce_scan no output"}


def plan(rows: list[dict], ledger: list[dict]) -> dict:
    mailed = {}
    for r in ledger:
        to = (r.get("to_norm") or r.get("to") or "").strip().lower()
        if to and (r.get("gmail_message_id") or "").strip():
            mailed.setdefault(to, r)
            for k in ("gmail_message_id", "thread_id"):
                if (r.get(k) or "").strip():
                    mailed.setdefault("#" + r[k].strip(), r)
    bounced = {(r.get("to_norm") or r.get("to") or "").strip().lower() for r in ledger if (r.get("status") or "").lower() == "bounced"}
    out = {"record": [], "already": [], "unmatched": []}
    for row in rows:
        addrs = [a.lower().rstrip(".") for a in EMAIL.findall(row.get("snippet") or "") if a.lower() not in OWN]
        to = next((a for a in addrs if a in mailed), "")
        if not to and ("#" + row.get("thread_id", "")) in mailed:
            m = mailed["#" + row["thread_id"]]
            to = (m.get("to_norm") or m.get("to") or "").lower()
        if not to:
            out["unmatched"].append({"thread_id": row.get("thread_id"), "snippet": (row.get("snippet") or "")[:120]})
            continue
        if to in bounced:
            out["already"].append(to)
            continue
        reason = re.sub(r"\s+", " ", (row.get("snippet") or ""))[:120]
        out["record"].append({"to": to, "message_id": row.get("thread_id", ""), "reason": f"Gmail DSN {row.get('date', '')}: {reason}"})
        bounced.add(to)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--days", type=int, default=4)
    a = ap.parse_args(argv)
    res = scan(a.days)
    if not res.get("ok"):
        print(json.dumps({"ok": False, "error": res.get("error")}))
        return 1
    ledger = read_tsv(Q / "sent-ledger.tsv") + read_tsv(Q / "gmail-sent-index.tsv")
    p = plan(res.get("rows", []), ledger)
    recorded = []
    if not a.dry_run:
        for r in p["record"]:
            c = subprocess.run(["/usr/bin/python3", str(TOOLS / "send_queue.py"), "record-bounce", "--to", r["to"],
                                "--message-id", r["message_id"], "--reason", r["reason"]], capture_output=True, text=True, timeout=60)
            if c.returncode == 0:
                recorded.append(r["to"])
    print(json.dumps({"ok": True, "checked": len(res.get("rows", [])), "recorded": recorded if not a.dry_run else [r["to"] for r in p["record"]],
                      "already": sorted(set(p["already"])), "unmatched": p["unmatched"], "dry_run": a.dry_run}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
