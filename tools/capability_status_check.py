#!/usr/bin/env python3
"""Capability status audit: rate every capability introduced or extended on Dec 4 2026 on five levels
(Rodney, Dec 4 2026, area 5 of the 7:35 PM directive: keep written rules, implemented tools, passing tests,
deployed controls and demonstrated real-world function distinct).

  L1 written rule exists      the rule file is on disk and still names the capability
  L2 implemented tool         every tool file is on disk and compiles
  L3 passing tests            every test command exits 0 (only with --run-tests; they are read only)
  L4 deployed control         launchd job is loaded, or a live wiring line is present in the code that enforces it
  L5 demonstrated real use    a recorded artifact from a real past use (log line, id, state file). Never created by
                              this tool: it only looks for evidence. A capability with no artifact stays at L4.

Also checks that every launchd job the audit schedule maps as `existing:launchd <job>` is really loaded, so the single
audit inventory cannot silently point at a job that does not run (rules/AUDIT_CADENCE_RULE.md).

Never sends anything, never spends, never writes outside stdout (and --write FILE). CLI:
  capability_status_check.py [--run-tests] [--json] [--write FILE]      exit 1 if any L1, L2 or L4 check fails or a mapped job is not loaded
"""
from __future__ import annotations
import argparse, json, os, re, subprocess, sys
from pathlib import Path

Q = Path(os.environ.get("AQ_ROOT", Path.home() / "agent-queue"))
LA = Path.home() / "Library" / "LaunchAgents"
PFX = "com.exampleowner.agentqueue."

# Each check is (label, ok, detail). Capabilities are data, so adding one is a dict entry plus a test run.
CAPS = {
    "PostGrid": {
        "rules": [("rules/PHYSICAL_MAIL_RULE.md", "PostGrid")],
        "tools": ["tools/send_letter", "tools/test_send_letter.py"],
        "tests": ["python3 tools/test_send_letter.py", "python3 tools/test_needs_rodney_guard.py"],
        "controls": [("contains", "docs/CAPABILITIES.md", r"route \| .*letters?.*\| Mini agent via tools/send_letter"),
                     ("contains", "dispatch_pass.py", r"needs_rodney_guard\.guard_pass"),
                     ("exists", "config/postgrid-sender.json", "")],
        "artifacts": [("jsonl_has", "state/postgrid-letters.jsonl", r'"status": "(created|sent|processing|ready)"|"id": "letter_')],
    },
    "Calendly": {
        "rules": [("rules/NOTETAKER_AND_BOOKING_RULE.md", "calendly.com/rg2official")],
        "tools": ["tools/notetaker_gate.py", "tools/test_cos284_helpers.py", "tools/test_cos284_systems.py"],
        "tests": ["python3 tools/test_cos284_helpers.py", "python3 tools/test_cos284_systems.py"],
        "controls": [("contains", "TASK_RULES.md", r"calendly\.com/rg2official"), ("contains", "AGENTS.md", r"calendly\.com/rg2official"),
                     ("contains", "CLAUDE.md", r"calendly\.com/rg2official"), ("contains", "GEMINI.md", r"calendly\.com/rg2official")],
        "artifacts": [("manual", "Calendly connector, read only: event types Work and Personal active with the rule's hours; a Calendly booking has not happened", "")],
    },
    "Onboarding sync": {
        "rules": [("rules/ONBOARDING_DOCS_RULE.md", "onboarding_sync")],
        "tools": ["tools/onboarding_sync.py", "tools/test_onboarding_docs.py", "config/onboarding_docs.json"],
        "tests": ["python3 tools/test_onboarding_docs.py"],
        "controls": [("launchd", "onboarding-sync", "")],
        "artifacts": [("contains", "state/onboarding-sync.log", r"synced via (Docs connector|browser)")],
    },
    "Document filing": {
        "rules": [("rules/DRIVE_FILING_RULE.md", "00 Drive Index")],
        "tools": ["tools/drive_file_for.py", "tools/test_drive_file_for.py", "docs/drive_filing_map.json"],
        "tests": ["python3 tools/test_drive_file_for.py"],
        "controls": [("contains", "TASK_RULES.md", r"drive_file_for\.py"), ("contains", "AGENTS.md", r"drive_file_for\.py")],
        "artifacts": [("manual", "Drive connector, read only: 00 Drive Index doc and the top level tree match docs/drive_filing_map.json", "")],
    },
    "Scheduling intelligence": {
        "rules": [("rules/SCHEDULING_JUDGMENT_RULE.md", ""), ("rules/HAIRCUT_RULE.md", "4 full days"), ("rules/PRE_MEETING_PROTOCOL.md", "")],
        "tools": ["tools/scheduling.py", "tools/test_scheduling.py", "tools/meeting_guard.sh", "tools/meeting_classify.py",
                  "tools/test_meeting_guard_cos304.sh", "tools/test_meeting_pause_cos284.sh"],
        "tests": ["python3 tools/test_scheduling.py", "bash tools/test_meeting_guard_cos304.sh", "bash tools/test_meeting_pause_cos284.sh"],
        "controls": [("launchd", "meetingguard", ""), ("launchd", "meeting-pause-sync", ""), ("launchd", "calendar-refresh", ""),
                     ("contains", "tools/calendar_invite_guard.py", r"scheduling")],
        "artifacts": [("jsonl_has", "state/scheduling-decisions.jsonl", r'"kind": "PICK"'),
                      ("contains", "tools/meeting_guard.stdout.log", r"in video window for: ")],
    },
    "Routine audits": {
        "rules": [("rules/AUDIT_CADENCE_RULE.md", "audit_schedule.yaml")],
        "tools": ["tools/run_audits.py", "tools/test_run_audits.py", "config/audit_schedule.yaml"],
        "tests": ["python3 tools/test_run_audits.py"],
        "controls": [("launchd", "run-audits", "")],
        "artifacts": [("exists", "audits/AUDIT_LOG.tsv", "")],
    },
    "Agent capability tracking": {
        "rules": [("rules/DELEGATION_LOG_RULE.md", "delegation_log.tsv")],
        "tools": ["tools/delegation_log.py", "tools/reliability_report.py", "tools/capabilities.py", "tools/test_delegation_log.py",
                  "tools/test_reliability_report.py", "CAPABILITIES.tsv"],
        "tests": ["python3 tools/test_delegation_log.py", "python3 tools/test_reliability_report.py", "python3 tools/capabilities.py --self-test"],
        "controls": [("launchd", "capabilities-refresh", ""), ("launchd", "board-drift-event", ""),
                     ("contains", "tools/delegation_log.py", r"reliability_report")],
        "artifacts": [("tsv_rows", "state/delegation_log.tsv", "5"), ("exists", "reports/reliability/2026-12.md", "")],
    },
}


def loaded_jobs() -> set[str]:
    try:
        out = subprocess.run(["launchctl", "list"], capture_output=True, text=True, timeout=20).stdout
    except Exception:
        return set()
    return {ln.split("\t")[-1].replace(PFX, "") for ln in out.splitlines() if PFX in ln}


def check_rule(rel, needle):
    p = Q / rel
    if not p.is_file():
        return False, f"{rel} missing"
    if needle and needle.lower() not in p.read_text(encoding="utf-8", errors="replace").lower():
        return False, f"{rel} no longer mentions '{needle}'"
    return True, rel


def check_tool(rel):
    p = Q / rel
    if not p.is_file():
        return False, f"{rel} missing"
    if p.suffix == ".py":
        try:
            compile(p.read_text(encoding="utf-8"), str(p), "exec")   # syntax only, writes no .pyc
        except Exception as e:  # noqa: BLE001
            return False, f"{rel} does not compile: {e}"
    return True, rel


def check_control(kind, a, b, jobs):
    if kind == "launchd":
        plist = (LA / f"{PFX}{a}.plist").is_file()
        return (a in jobs and plist), f"launchd {a} " + ("loaded" if a in jobs else ("plist present but NOT loaded" if plist else "plist missing"))
    if kind == "exists":
        return (Q / a).exists(), a
    if kind == "contains":
        p = Q / a
        ok = p.is_file() and re.search(b, p.read_text(encoding="utf-8", errors="replace")) is not None
        return ok, f"{a} wires /{b[:40]}/"
    return False, f"unknown control {kind}"


def check_artifact(kind, a, b):
    if kind == "manual":
        return None, a   # evidence is gathered through a connector by the auditor, recorded in the status doc
    p = Q / a
    if kind == "exists":
        return p.exists(), a
    if not p.is_file():
        return False, f"{a} missing"
    text = p.read_text(encoding="utf-8", errors="replace")
    if kind in ("contains", "jsonl_has"):
        return re.search(b, text) is not None, f"{a} has /{b[:40]}/"
    if kind == "tsv_rows":
        n = len([x for x in text.splitlines() if x.strip()]) - 1
        return n >= int(b), f"{a} has {n} data rows"
    return False, "unknown artifact"


def run_tests(cmds):
    res = []
    for c in cmds:
        try:
            r = subprocess.run(c, shell=True, cwd=str(Q), capture_output=True, text=True, timeout=600)
            res.append((r.returncode == 0, c if r.returncode == 0 else f"{c} exit {r.returncode}: " + (r.stdout + r.stderr).strip().splitlines()[-1][:160]))
        except subprocess.TimeoutExpired:
            res.append((False, f"{c} timed out"))
    return res


def audit_schedule_mapping(jobs):
    """Every `existing:launchd <job>` named in config/audit_schedule.yaml must be a loaded job."""
    p = Q / "config" / "audit_schedule.yaml"
    out = []
    if not p.is_file():
        return [(False, "config/audit_schedule.yaml missing")]
    rx = re.compile(r"(?:launchd\s+|\+\s*)([a-z0-9]+(?:-[a-z0-9]+)+)\b")
    seen = set()
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if s.startswith("runner: existing:") and "launchd" in s:
            for name in rx.findall(s[len("runner: existing:"):]):
                if name not in seen:
                    seen.add(name)
                    out.append((name in jobs, f"audit schedule maps launchd {name}: " + ("loaded" if name in jobs else "NOT LOADED")))
    return out


def level(checks):
    """None when there is nothing to check, True when all pass, False otherwise. Manual (None) results do not count."""
    real = [c for c in checks if c[0] is not None]
    if not real:
        return None
    return all(c[0] for c in real)


def build(do_tests):
    jobs = loaded_jobs()
    rows = {}
    for name, c in CAPS.items():
        l1 = [check_rule(r, n) for r, n in c["rules"]]
        l2 = [check_tool(t) for t in c["tools"]]
        l3 = run_tests(c["tests"]) if do_tests else None
        l4 = [check_control(k, a, b, jobs) for k, a, b in c["controls"]]
        l5 = [check_artifact(k, a, b) for k, a, b in c["artifacts"]]
        rows[name] = {"L1": l1, "L2": l2, "L3": l3, "L4": l4, "L5": l5}
    return rows, audit_schedule_mapping(jobs)


def mark(v):
    return {True: "yes", False: "NO", None: "manual/not run"}[v]


def render(rows, sched):
    L = ["| Capability | L1 rule | L2 tool | L3 tests | L4 control | L5 real use |", "|---|---|---|---|---|---|"]
    for n, r in rows.items():
        L.append(f"| {n} | {mark(level(r['L1']))} | {mark(level(r['L2']))} | {mark(level(r['L3']) if r['L3'] is not None else None)} | {mark(level(r['L4']))} | {mark(level(r['L5']))} |")
    L.append("")
    for n, r in rows.items():
        for lv in ("L1", "L2", "L3", "L4", "L5"):
            for ok, d in (r[lv] or []):
                if ok is False:
                    L.append(("NO EVIDENCE " if lv == "L5" else "FAIL ") + f"{n} {lv}: {d}")
    L += [f"{'PASS' if ok else 'FAIL'} {d}" for ok, d in sched if not ok] or ["PASS every launchd job mapped in the audit schedule is loaded"]
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-tests", action="store_true"); ap.add_argument("--json", action="store_true"); ap.add_argument("--write")
    a = ap.parse_args(argv)
    rows, sched = build(a.run_tests)
    text = json.dumps({"capabilities": rows, "audit_schedule": sched}, indent=1) if a.json else render(rows, sched)
    print(text)
    if a.write:
        Path(a.write).write_text(text + "\n", encoding="utf-8")
    bad = any(level(r[lv]) is False for r in rows.values() for lv in ("L1", "L2", "L4")) or any(not ok for ok, _ in sched)
    if a.run_tests:
        bad = bad or any(level(r["L3"]) is False for r in rows.values())
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
