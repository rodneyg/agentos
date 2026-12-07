#!/usr/bin/env python3
"""Verification triage (Rodney, Dec 4 2026). Read-only: groups every finished ticket in a window that did not
verify PASS by root cause and by generator, from dispatch/outcomes.tsv, dispatch/launched.tsv and the
per-key receipts in dispatch/claimed/<key>/verified.md. Also a lane circuit-breaker check: a lane whose last
N attempts all died in under 15 seconds with no RESULT.md is reported (exit 1) so a feeder can be paused.

  python3 tools/verification_triage.py [--hours 24] [--now 'YYYY-MM-DD HH:MM'] [--json] [--lane-check]
"""
import argparse, collections, datetime as dt, json, re, sys
from pathlib import Path

Q = Path(__file__).resolve().parents[1]
CAUSES = {
    "NO_EVIDENCE": "SUCCESS claimed but verify_gate found empty or missing evidence, no pr.tsv, or no proof",
    "BLOCKED_DEFERRED": "ticket ended BLOCKED or DEFERRED (self-imposed capability-route or tool blockers)",
    "NO_RESULT": "runner exited without RESULT.md (lane or wrapper crash)",
    "PR_OPEN": "PR open, CI not yet green (awaiting verification, not an error)",
    "OTHER": "run failed, timed out, yielded or other",
}
GEN_KEYS = ["followon-followon", "followon", "open-pr-ci-triage", "gemini", "econ-decline", "github-pr", "topup",
            "completeness", "fix-red-main", "live-verify", "apply-prep", "missing-link", "slack-cleanup", "cloud-"]


def cause_of(status: str, verdict: str, receipt: str) -> str:
    status, verdict = status.upper(), verdict.upper()
    if status == "MISSING" or "Runner exited without RESULT" in receipt:
        return "NO_RESULT"
    if verdict in ("DEFERRED", "BLOCKED") or status == "BLOCKED":
        return "BLOCKED_DEFERRED"
    if verdict == "PR_OPEN_UNVERIFIED":
        return "PR_OPEN"
    if verdict in ("FAIL", "EMPTY") and status == "SUCCESS":
        return "NO_EVIDENCE"
    return "OTHER"


def generator_of(folder: str, key: str) -> str:
    n = re.sub(r"^.*/T-\d+-?", "", folder or key)
    return next((k for k in GEN_KEYS if k in n), "other")


def rows(queue: Path = Q):
    names = {}
    for line in (queue / "dispatch" / "launched.tsv").read_text(errors="replace").splitlines():
        p = line.split("\t")
        if len(p) >= 2:
            names[p[0]] = p[1]
    for line in (queue / "dispatch" / "outcomes.tsv").read_text(errors="replace").splitlines():
        p = line.split("\t")
        if len(p) >= 7:
            yield p, names.get(p[0]) or names.get(p[0].split(".")[0]) or ""


def triage(start: dt.datetime, end: dt.datetime, queue: Path = Q) -> dict:
    total = passed = 0
    causes, gens, ex = collections.Counter(), collections.defaultdict(collections.Counter), {}
    for p, folder in rows(queue):
        try:
            fin = dt.datetime.fromisoformat(p[2])
        except ValueError:
            continue
        if not (start <= fin < end):
            continue
        total += 1
        if p[6] == "PASS":
            passed += 1
            continue
        try:
            rc = (queue / "dispatch" / "claimed" / p[0] / "verified.md").read_text(errors="replace")
        except OSError:
            rc = ""
        c = cause_of(p[3], p[6], rc)
        causes[c] += 1
        gens[c][generator_of(folder, p[0])] += 1
        ex.setdefault(c, [])
        if len(ex[c]) < 2:
            ex[c].append(p[0])
    return {"finished": total, "passed": passed, "not_passed": total - passed, "causes": dict(causes),
            "generators": {c: dict(g.most_common(5)) for c, g in gens.items()}, "examples": ex}


def lane_check(queue: Path = Q, n: int = 5, quick_s: int = 15) -> list[str]:
    """Lanes whose last n attempts (any day) all ended RUN_FAILED 'MISSING' in under quick_s seconds."""
    by = collections.defaultdict(list)
    for line in (queue / "dispatch" / "attempts.tsv").read_text(errors="replace").splitlines():
        p = line.split("\t")
        if len(p) >= 11 and p[2].isdigit():
            by[p[3]].append(p)
    bad = []
    for lane, rs in by.items():
        last = rs[-n:]
        if len(last) < n:
            continue
        try:
            quick = all(r[8] == "FAIL" and "MISSING" in r[10] and
                        (dt.datetime.fromisoformat(r[5]) - dt.datetime.fromisoformat(r[4])).total_seconds() < quick_s
                        for r in last)
        except ValueError:
            quick = False
        if quick:
            bad.append(lane)
    return bad


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--now")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--lane-check", action="store_true")
    a = ap.parse_args(argv)
    tz = dt.datetime.now().astimezone().tzinfo
    end = dt.datetime.strptime(a.now, "%Y-%m-%d %H:%M").replace(tzinfo=tz) if a.now else dt.datetime.now(tz)
    if a.lane_check:
        bad = lane_check()
        print("lanes tripping the circuit breaker: " + (", ".join(bad) or "none"))
        return 1 if bad else 0
    r = triage(end - dt.timedelta(hours=a.hours), end)
    if a.json:
        print(json.dumps(r, indent=1))
    else:
        print(f"finished {r['finished']}; PASS {r['passed']}; not passed {r['not_passed']}")
        for c, n in sorted(r["causes"].items(), key=lambda kv: -kv[1]):
            print(f"{c} {n}: {CAUSES[c]}; generators {r['generators'].get(c)}; examples {r['examples'].get(c)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
