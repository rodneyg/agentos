#!/usr/bin/env python3
"""Corrected score for an outreach ticket whose real sends were scored FAIL (COS-43: T-12106/7/9 missed evidence/report.tsv).
Only re-scores when the evidence supports it: attempt-1 RESULT is SUCCESS, every sent row has a receipt, the sent-ledger holds a
'sent' row for each recipient, and an independent Gmail Sent read-back (JSON of thread ids per recipient) matches. The original
FAIL rows stay in the ledger; this appends a separate row keyed <ticket>.rescore."""
from __future__ import annotations
import csv, json, shutil, sys
from datetime import datetime
from pathlib import Path

Q = Path.home() / "agent-queue"
sys.path.insert(0, str(Q / "tools"))


def rescore(ticket_dir: Path, readback: dict, queue: Path = Q, home: Path | None = None, now=None) -> dict:
    home = home or Path.home()
    a1 = ticket_dir / "attempt-1"
    res = (a1 / "RESULT.md").read_text() if (a1 / "RESULT.md").exists() else ""
    if not res.startswith("STATUS: SUCCESS"):
        return {"rescored": False, "why": "attempt-1 RESULT is not SUCCESS"}
    rows = list(csv.DictReader(open(a1 / "sent.tsv"), delimiter="\t"))
    sent = [r for r in rows if r["status"] == "sent"]
    if not sent:
        return {"rescored": False, "why": "no sent rows"}
    led = {}
    for l in open(queue / "sent-ledger.tsv"):
        f = l.rstrip("\n").split("\t")
        if len(f) > 10 and f[10] == "sent":
            led.setdefault(f[1].lower(), set()).update({f[6], f[7]})
    for r in sent:
        to = r["to"].lower()
        if r["message_id"] not in led.get(to, set()):
            return {"rescored": False, "why": f"ledger has no sent row for {to} with {r['message_id']}"}
        if readback.get(to) != r["message_id"]:
            return {"rescored": False, "why": f"Gmail read-back does not confirm {to}"}
    import verify_gate as vg
    work = queue / "rescored" / (ticket_dir.name + "-rescore")
    if work.exists():
        shutil.rmtree(work)
    (work / "evidence").mkdir(parents=True)
    shutil.copy(a1 / "sent.tsv", work / "sent.tsv")
    shutil.copy(a1 / "sent.tsv", work / "evidence" / "report.tsv")
    (work / "evidence" / "gmail-readback.json").write_text(json.dumps(readback, indent=1))
    (work / "RESULT.md").write_text(res)
    (work / "TASK.md").write_text((ticket_dir / "TASK.md").read_text() if (ticket_dir / "TASK.md").exists() else "")
    g = vg.assess(work, network=False)
    if g["verdict"] != "PASS":
        return {"rescored": False, "why": "gate: " + "; ".join(g.get("failures", []))[:200], "verdict": g["verdict"]}
    t = (now or datetime.now()).strftime("%Y-%m-%dT%H:%M:%S-05:00")
    tid = ticket_dir.name.split("-ada")[0]
    row = vg.record(queue, f"{tid}.rescore", work, t, gate=g, launched=t, source="rescore-cos43")
    return {"rescored": True, "verdict": row["verdict"], "sent": len(sent)}


if __name__ == "__main__":
    t, rb = Path(sys.argv[1]), json.load(open(sys.argv[2]))
    print(json.dumps(rescore(t, rb)))
