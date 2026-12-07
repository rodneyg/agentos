#!/usr/bin/env python3
"""Automatic hit and miss log (Rodney, Dec 4 2026, COS-284).

Every hit and every miss is logged as it happens, with no prompt from Rodney and no confirmation step, each tied to the rule
or estimate it tests, so reasoning improves both ways (examples: the drive-time miss, the Diet Coke side-talk win, the
voice-name correction). Side-conversation rule part 2: wrongly answering when he was talking to someone nearby is
acceptable and is the learning signal; log it as a miss tagged [behavior].

  python3 tools/hitmiss_log.py add hit|miss --rule <rule or estimate> --note "what happened" [--agent NAME]
  python3 tools/hitmiss_log.py summary [--rule R]
Log: state/hitmiss.jsonl (append only). It is a FEED, not a lesson store: tools/learning_bridge.py promotes every row into
state/postmortems.jsonl (the one lesson store routing reads). See docs/ARCHITECTURE_MAP.md. Agents on the Mini call this directly; Grok Bot agents also save a [behavior] memory.
"""
import argparse, json, os, sys, time
from pathlib import Path

Q = Path(os.environ.get("AQ_ROOT", Path.home() / "agent-queue"))
LOG = Q / "state" / "hitmiss.jsonl"
EM = "\u2014"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add"); a.add_argument("kind", choices=("hit", "miss")); a.add_argument("--rule", required=True)
    a.add_argument("--note", required=True); a.add_argument("--agent", default=os.environ.get("AQ_AGENT", "unknown"))
    s = sub.add_parser("summary"); s.add_argument("--rule")
    args = ap.parse_args(argv)
    if args.cmd == "add":
        if EM in args.note or EM in args.rule:
            print("hitmiss_log: no em dashes", file=sys.stderr); return 2
        LOG.parent.mkdir(parents=True, exist_ok=True)
        row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "kind": args.kind, "rule": args.rule, "note": args.note, "agent": args.agent, "tag": "behavior"}
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
        print(f"logged {args.kind} for rule: {args.rule}")
        return 0
    rows = []
    if LOG.exists():
        for line in LOG.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if not args.rule or args.rule.lower() in r.get("rule", "").lower():
                rows.append(r)
    agg = {}
    for r in rows:
        agg.setdefault(r["rule"], {"hit": 0, "miss": 0})[r["kind"]] += 1
    for rule, c in sorted(agg.items()):
        print(f'{rule}: {c["hit"]} hit, {c["miss"]} miss')
    if not agg:
        print("no entries")
    return 0


if __name__ == "__main__":
    sys.exit(main())
