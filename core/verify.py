"""Done-only-with-proof verification gate.

A runner must leave RESULT.json in the ticket workdir:
  {"status": "SUCCESS" | "BLOCKED" | "FAILED",
   "summary": "...",
   "proof": [{"type": "file", "path": "out/summary.md"} | {"type": "url", "url": "..."} |
             {"type": "command", "cmd": "...", "output": "..."}],
   "outbound": [{"channel": "...", "to": "...", "subject": "...", "body": "..."}],
   "blocker": "why, if BLOCKED"}
Verdicts:
  PASS     SUCCESS and every proof item checks out (files exist and are non-empty, inside workdir)
  FAIL     SUCCESS claimed without usable proof, missing or unreadable RESULT.json, or FAILED
  BLOCKED  the agent said BLOCKED (never PASS, never retried automatically)
  EMPTY    SUCCESS with no proof and no outbound items (nothing was produced)
Outbound items are never sent here. They go to the approval ledger.
"""
from __future__ import annotations

import json
from pathlib import Path

PASS, FAIL, BLOCKED, EMPTY = "PASS", "FAIL", "BLOCKED", "EMPTY"


def assess(workdir: Path) -> dict:
    workdir = Path(workdir).resolve()
    rp = workdir / "RESULT.json"
    if not rp.exists():
        return {"verdict": FAIL, "reasons": ["no RESULT.json"], "result": None}
    try:
        res = json.loads(rp.read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        return {"verdict": FAIL, "reasons": ["RESULT.json unreadable: %s" % e], "result": None}
    if not isinstance(res, dict):
        return {"verdict": FAIL, "reasons": ["RESULT.json is not an object"], "result": None}
    status = str(res.get("status", "")).upper()
    if status == "BLOCKED":
        return {"verdict": BLOCKED, "reasons": [res.get("blocker") or "agent reported BLOCKED"], "result": res}
    if status != "SUCCESS":
        return {"verdict": FAIL, "reasons": ["status %r" % status], "result": res}
    proof = res.get("proof") or []
    outbound = res.get("outbound") or []
    if not proof and not outbound:
        return {"verdict": EMPTY, "reasons": ["SUCCESS with nothing produced"], "result": res}
    if not isinstance(proof, list) or not isinstance(outbound, list):
        return {"verdict": FAIL, "reasons": ["proof and outbound must be lists"], "result": res}
    if not proof:
        return {"verdict": FAIL, "reasons": ["SUCCESS without proof"], "result": res}
    bad = []
    if not all(isinstance(o, dict) for o in outbound):
        bad.append("outbound items must be objects")
    for p in proof:
        if not isinstance(p, dict):
            bad.append("proof item is not an object: %r" % (p,))
            continue
        kind = p.get("type")
        if kind == "file":
            f = (workdir / str(p.get("path", ""))).resolve()
            if not f.is_relative_to(workdir):
                bad.append("proof file outside workdir: %s" % p.get("path"))
            elif not f.is_file() or f.stat().st_size == 0:
                bad.append("proof file missing or empty: %s" % p.get("path"))
        elif kind == "url":
            if not str(p.get("url", "")).startswith(("https://", "http://")):
                bad.append("proof url invalid")
        elif kind == "command":
            if not p.get("cmd") or not str(p.get("output", "")).strip():
                bad.append("command proof needs cmd and output")
        else:
            bad.append("unknown proof type %r" % kind)
    if bad:
        return {"verdict": FAIL, "reasons": bad, "result": res}
    return {"verdict": PASS, "reasons": [], "result": res}
