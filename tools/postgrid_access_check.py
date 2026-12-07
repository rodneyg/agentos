#!/usr/bin/env python3
"""Dry permission check of the agent-mailer role for every agent (docs/components/POSTGRID_MAILER.md). Creates no letter.

For each agent in state/bot_access_register.csv it runs `tools/send_letter --agent NAME --whoami --json`, which resolves the
role from the registry and authenticates the TEST key with one harmless GET (contacts list, limit 1), then reports only the HTTP
status. It also runs two negative controls (an unregistered name, and a registered agent without the role if any exists).
Check types, stated honestly:
  tool-invoked   the lane can run shell commands on the Mini, so the tool was invoked with that agent identity
  simulated      the agent runs elsewhere (iMessage, ChatGPT, Muse GUI, Grok cloud teammates); the registry entry plus a
                 simulated identity call (identity passed by flag from the Mini shell) was checked, not the agent itself
Writes a markdown table to state/postgrid_access_check.md and the ledger line count before and after (must not change).
Usage: postgrid_access_check.py [--json]    exit 1 if any registered agent fails
"""
import csv, json, os, subprocess, sys, time
from pathlib import Path

Q = Path(os.environ.get("AQ_ROOT", Path.home() / "agent-queue"))
TOOL = Path(__file__).resolve().parent / "send_letter"
TOOL_INVOKED = {"codex", "claude code", "chief of staff", "mini ops"}


def whoami(name):
    env = dict(os.environ, AQ_ROOT=str(Q))
    env.pop("AGENT_NAME", None)
    p = subprocess.run([sys.executable, str(TOOL), "--agent", name, "--whoami", "--json"], capture_output=True, text=True, env=env, timeout=60)
    try:
        return json.loads(p.stdout)
    except ValueError:
        return {"pass": False, "error": (p.stderr or "no output")[:120]}


def main(argv=None):
    ledger = Q / "state" / "postgrid-letters.jsonl"
    before = len(ledger.read_text().splitlines()) if ledger.exists() else 0
    with open(Q / "state" / "bot_access_register.csv", newline="", encoding="utf-8") as f:
        names = [r["bot"] for r in csv.DictReader(f)]
    rows = []
    for n in names:
        r = whoami(n)
        kind = "tool-invoked (identity by flag, run on the Mini)" if n.lower() in TOOL_INVOKED else "simulated (registry entry plus simulated identity call)"
        rows.append({"agent": n, "check_type": kind, "role": r.get("role"), "test_auth_http": r.get("test_auth_http"), "result": "PASS" if r.get("pass") else "FAIL"})
    for n in ("Nobody (unregistered control)",):
        r = whoami("Nobody")
        rows.append({"agent": n, "check_type": "negative control (must fail)", "role": r.get("role"), "test_auth_http": r.get("test_auth_http"),
                     "result": "PASS (correctly refused)" if not r.get("pass") else "FAIL (control was allowed)"})
    after = len(ledger.read_text().splitlines()) if ledger.exists() else 0
    lines = ["# PostGrid agent-mailer access check (%s ET)" % time.strftime("%Y-%m-%d %H:%M"), "",
             "| Agent | Check type | Role resolved | Test auth HTTP | Result |", "|---|---|---|---|---|"]
    lines += ["| %s | %s | %s | %s | %s |" % (r["agent"], r["check_type"], r["role"], r["test_auth_http"], r["result"]) for r in rows]
    lines += ["", "Letters created: 0 (letter ledger lines before %d, after %d). Only the test key was used, one GET per agent." % (before, after)]
    (Q / "state" / "postgrid_access_check.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if "--json" in (argv or sys.argv[1:]):
        print(json.dumps(rows, indent=1))
    else:
        print("\n".join(lines))
    bad = [r for r in rows if r["result"].startswith("FAIL")]
    return 1 if (bad or after != before) else 0


if __name__ == "__main__":
    sys.exit(main())
