#!/usr/bin/env python3
"""Outbound-only link between the Mini and the Remote phone app (docs/components/AGENT_HEALTH.md).

1. PUSH  POST state/agent_health_public.json (sanitized) to <URL>/api/ingest with the push token.
2. PULL  GET <URL>/api/pending (command requests tapped or spoken on the phone and confirmed), append each
         to state/pending_commands.jsonl, log it in state/agent_commands.log.tsv, then ack it.
No inbound port is opened. The push token is read from secrets/agent-health.env (mode 600) and never printed.
EXECUTION IS DISABLED (dry-run): a pulled command is logged with the line it WOULD run, nothing is run.
To enable one command later: set it true in state/agent_commands_allowlist.json AND implement it in EXECUTORS
below; see docs/components/AGENT_HEALTH.md 'Enabling a command'.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ENV_REL = "secrets/agent-health.env"
ALLOW_REL = "state/agent_commands_allowlist.json"
DEFAULT_ALLOW = {"_comment": "Dry-run version: every command is disabled. true = may execute once an executor exists.",
                 "retry": False, "pause": False, "resume": False}
# What each command WOULD run. Nothing here is executed in this version.
WOULD_RUN = {
    "retry": "touch ready/<ticket>/RELEASED after clearing HOLD, or re-queue the delegation row (via tools/delegation_log.py)",
    "pause": "create state/PAUSE_<agent_id> flag honored by dispatcher and work_feeder (lane hold)",
    "resume": "remove state/PAUSE_<agent_id> flag (rename to .cleared-<ts>, never delete)",
}


def load_env(q):
    env = {}
    try:
        for line in (q / ENV_REL).read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    except OSError:
        pass
    return env


def call(url, token, method="GET", payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode() or "{}")


def now_et():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=os.environ.get("AGENT_QUEUE") or str(Path.home() / "agent-queue"))
    ap.add_argument("--no-pull", action="store_true")
    a = ap.parse_args(argv)
    q = Path(a.queue)
    env = load_env(q)
    base, tok = env.get("AGENT_HEALTH_URL", "").rstrip("/"), env.get("AGENT_HEALTH_PUSH_TOKEN", "")
    if not base or not tok:
        print("agent_health_push: not configured", file=sys.stderr)
        return 0
    res = {"push": None, "pulled": 0}
    pub = q / "state" / "agent_health_public.json"
    try:
        res["push"] = call(base + "/api/ingest", tok, "POST", json.loads(pub.read_text())).get("ok")
    except (urllib.error.URLError, OSError, ValueError) as e:
        print("push failed:", type(e).__name__, file=sys.stderr)
    allow_p = q / ALLOW_REL
    if not allow_p.exists():
        allow_p.write_text(json.dumps(DEFAULT_ALLOW, indent=1) + "\n")
    allow = json.loads(allow_p.read_text())
    if not a.no_pull:
        try:
            pend = call(base + "/api/pending", tok).get("pending", [])
        except (urllib.error.URLError, OSError, ValueError) as e:
            print("pull failed:", type(e).__name__, file=sys.stderr)
            pend = []
        acks = []
        for rec in pend:
            act = rec.get("action")
            enabled = bool(allow.get(act))
            rec["pulled_at"] = now_et()
            rec["executed"] = False
            rec["result"] = "dry-run: would run: " + WOULD_RUN.get(act, "unknown command") if not enabled else "allowlisted but no executor implemented"
            with (q / "state" / "pending_commands.jsonl").open("a") as fh:
                fh.write(json.dumps(rec) + "\n")
            log = q / "state" / "agent_commands.log.tsv"
            new = not log.exists()
            with log.open("a") as fh:
                if new:
                    fh.write("when\tid\taction\tagent\tref\tmode\tresult\n")
                fh.write("\t".join(str(x).replace("\t", " ") for x in (rec["pulled_at"], rec.get("id"), act, rec.get("agent_id"),
                                                                       rec.get("ref_full") or rec.get("ref") or "", "dry-run", rec["result"])) + "\n")
            acks.append(rec.get("id"))
        if acks:
            try:
                call(base + "/api/pending", tok, "POST", {"ack": acks})
            except (urllib.error.URLError, OSError, ValueError) as e:
                print("ack failed:", type(e).__name__, file=sys.stderr)
        res["pulled"] = len(acks)
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
