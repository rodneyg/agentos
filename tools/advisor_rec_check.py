#!/usr/bin/env python3
"""Advisor recommendation tracker: every adopted rec needs a ticket, a run and proof, or it fails loudly.

Why (Dec 5 2026): Rodney was told 0 of 6 Dec 4 advisor recs ran. The tickets existed, but nothing watched them:
they sat unclaimed 10 to 12 hours, and 3 of 8 finished without the PROOF line the proof gate wants. This check
reads state/advisor/session_state.json (adopted list) plus each ticket folder and writes one row per rec to
state/advisor/rec_proof.tsv.

Statuses (per adopted rec):
  NO_TICKET       adopted but no ticket folder; FAIL once older than --ticket-sla-min (default 60)
  NOT_STARTED     ticket exists, no claim or attempt yet; FAIL once older than --start-sla-h (default 3)
  RUNNING         claimed or attempting, not finished; ok
  FAILED          run ended FAILED or the proof gate failed after the retry budget; FAIL
  DONE_NO_PROOF   completed but PROOF_EVIDENCE.json is missing or not ok; FAIL
  DONE_PROVEN     completed and proof gate ok; the proof reference is stored in the row

  python3 tools/advisor_rec_check.py [--queue DIR] [--alert] [--json]
Exit 0 when nothing fails, 1 when any rec fails, 2 when the check itself broke. --alert raises or clears
ALERT-ADVISOR-RECS through tools/raise_alert.py (flag file, no iMessage), the same path the Board integrity check uses.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ALERT_KIND = "ADVISOR-RECS"
TICKET_SLA_MIN = 60
START_SLA_H = 3.0
PROOF_RE = re.compile(r"(?im)^\s*PROOF:\s*(\S.*)$")
FAIL_STATES = ("NO_TICKET", "NOT_STARTED", "FAILED", "DONE_NO_PROOF")
HEADER = ["checked_at", "session", "rec", "adopted_at", "age_min", "ticket", "did", "status", "proof", "reason"]


def parse_et(text: str):
    """'2026-12-05 06:47:51 ET' (box local time) to epoch seconds, or None."""
    m = re.match(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", text or "")
    if not m:
        return None
    try:
        return time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return None


def find_folder(ticket: str, roots):
    if not ticket:
        return None
    for root in roots:
        try:
            for p in sorted(Path(root).iterdir()):
                if p.is_dir() and (p.name == ticket or p.name.startswith(ticket + "-")):
                    return p
        except OSError:
            continue
    return None


def read(p: Path) -> str:
    try:
        return p.read_text(errors="replace").strip()
    except OSError:
        return ""


def proof_ref(folder: Path) -> str:
    """The checkable reference a finished ticket points at: PROOF line, PROOF.json, or a merged PR."""
    m = PROOF_RE.search(read(folder / "RESULT.md"))
    if m:
        return m.group(1).strip()[:200]
    pj = read(folder / "PROOF.json")
    if pj:
        try:
            d = json.loads(pj)
            return str(d.get("proof") or d.get("evidence") or pj)[:200]
        except ValueError:
            return pj[:200]
    ev = read(folder / "PROOF_EVIDENCE.json")
    if ev:
        try:
            d = json.loads(ev)
            if d.get("proof_text"):
                return str(d["proof_text"])[:200]
            if d.get("evidence_line"):
                return str(d["evidence_line"])[:200]
        except ValueError:
            pass
    return ""


def delivery_proof(folder: Path) -> str:
    """A merged PR whose CI passed, as collected by delivery_outcomes.audit (DELIVERY.json), counts as proof."""
    try:
        d = json.loads(read(folder / "DELIVERY.json") or "{}")
    except ValueError:
        return ""
    for pr in d.get("prs", []):
        ev = pr.get("evidence", {})
        if ev.get("pr", {}).get("merged") and (ev.get("functional", {}).get("passed") or ev.get("live", {}).get("body_ok")
                                                or ev.get("deploy", {}).get("contains_commit")):
            return "%s merged, checked by delivery_outcomes.audit" % pr.get("pr", "")
    return ""


def classify(rec: dict, folder, now: float, ticket_sla_min: float, start_sla_h: float):
    """Return (status, proof, reason) for one adopted rec. Pure apart from reading the ticket folder."""
    at = parse_et(rec.get("at", ""))
    age_min = (now - at) / 60.0 if at else 0.0
    if folder is None:
        if age_min > ticket_sla_min:
            return "NO_TICKET", "", "no ticket folder %.0f min after adoption (limit %d)" % (age_min, ticket_sla_min)
        return "NO_TICKET_YET", "", "within the %d minute ticket window" % ticket_sla_min
    state = read(folder / "COMPLETION_STATE")
    stage = read(folder / "STAGE")
    ev = {}
    try:
        ev = json.loads(read(folder / "PROOF_EVIDENCE.json") or "{}")
    except ValueError:
        pass
    started = any((folder / n).exists() for n in ("LANE", "attempt-1", "attempts.json", "RESULT.md", "COMPLETION_STATE"))
    if stage.startswith("READY_ATTEMPT"):
        # The run ended and the dispatcher queued another attempt. Fine for a while, a failure when it stops moving.
        idle_h = (now - folder.stat().st_mtime) / 3600.0
        if idle_h > start_sla_h:
            return "NOT_STARTED", "", "retry %s idle %.1f h (limit %.1f h)" % (stage, idle_h, start_sla_h)
        return "RUNNING", "", "retrying: " + stage
    if state == "COMPLETED" or stage == "VERIFIED":
        if ev.get("ok") is True:
            return "DONE_PROVEN", proof_ref(folder), ""
        pr = delivery_proof(folder)
        if pr:
            return "DONE_PROVEN", pr, ""
        return "DONE_NO_PROOF", proof_ref(folder), ev.get("reason") or "completed but no passing PROOF_EVIDENCE.json"
    if state == "FAILED" or stage.startswith("FAILED"):
        return "FAILED", proof_ref(folder), "ticket state %s %s" % (state, stage)
    if started:
        return "RUNNING", "", "stage %s" % (stage or "started")
    if age_min > start_sla_h * 60:
        return "NOT_STARTED", "", "ticket %.1f h old with no claim or attempt (limit %.1f h)" % (age_min / 60.0, start_sla_h)
    return "TICKETED", "", "waiting for a lane, %.0f min old" % age_min


def run(queue=None, now=None, home=None, ticket_sla_min=TICKET_SLA_MIN, start_sla_h=START_SLA_H, alert=False, write=True):
    q = Path(queue or os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")
    now = time.time() if now is None else now
    roots = [Path(home or Path.home()), q / "ready", q / "completed", q / "failed", q / "held"]
    try:
        state = json.loads(read(q / "state" / "advisor" / "session_state.json") or "{}")
    except ValueError as e:
        raise RuntimeError("session_state.json unreadable: %s" % e)
    rows, fails = [], []
    for rec in state.get("adopted", []):
        folder = find_folder(rec.get("ticket", ""), roots)
        status, proof, reason = classify(rec, folder, now, ticket_sla_min, start_sla_h)
        at = parse_et(rec.get("at", ""))
        row = {"checked_at": dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S ET"), "session": rec.get("session", ""),
               "rec": rec.get("id", ""), "adopted_at": rec.get("at", ""), "age_min": "%.0f" % ((now - at) / 60.0 if at else 0),
               "ticket": rec.get("ticket", ""), "did": rec.get("did", ""), "status": status, "proof": proof, "reason": reason}
        rows.append(row)
        if status in FAIL_STATES:
            fails.append(row)
    res = {"ok": not fails, "total": len(rows), "failing": len(fails), "rows": rows,
           "counts": {s: sum(1 for r in rows if r["status"] == s) for s in sorted({r["status"] for r in rows})}}
    if write:
        out = q / "state" / "advisor" / "rec_proof.tsv"
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp")
        tmp.write_text("\n".join(["\t".join(HEADER)] + ["\t".join(str(r[h]).replace("\t", " ").replace("\n", " ") for h in HEADER) for r in rows]) + "\n")
        tmp.replace(out)
    if alert:
        res["alert"] = send_alert(q, res)
    return res


def send_alert(q: Path, res: dict) -> str:
    sys.path.insert(0, str(HERE))
    try:
        import raise_alert as ra
    except Exception as e:  # noqa: BLE001
        return "raise_alert unavailable: %s" % type(e).__name__
    if res["ok"]:
        ra.clear_alert(q, ALERT_KIND)
        return "cleared"
    bad = "; ".join("%s %s %s (%s)" % (r["session"][-13:], r["rec"], r["status"], r["reason"]) for r in res["rows"] if r["status"] in FAIL_STATES)
    reason = ("Advisor recommendations without proof: %d of %d adopted. %s. Detail: state/advisor/rec_proof.tsv, "
              "python3 tools/advisor_rec_check.py" % (res["failing"], res["total"], bad[:700]))
    r = ra.raise_alert(q, ALERT_KIND, reason, send_imsg=False)
    return "raised" if (r or {}).get("wrote") else "raise failed"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--queue")
    ap.add_argument("--alert", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--ticket-sla-min", type=float, default=TICKET_SLA_MIN)
    ap.add_argument("--start-sla-h", type=float, default=START_SLA_H)
    a = ap.parse_args(argv)
    try:
        res = run(a.queue, ticket_sla_min=a.ticket_sla_min, start_sla_h=a.start_sla_h, alert=a.alert)
    except Exception as e:  # noqa: BLE001 - the check failing is itself a finding
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:200])}))
        return 2
    if a.json:
        print(json.dumps(res, indent=1))
    else:
        print("advisor recs: %d adopted, %d failing %s" % (res["total"], res["failing"], res["counts"]))
        for r in res["rows"]:
            print("  %s %s %-13s %s %s" % (r["session"][-13:], r["rec"], r["status"], r["ticket"][-6:], r["reason"] or r["proof"][:80]))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
