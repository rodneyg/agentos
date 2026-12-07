#!/usr/bin/env python3
"""Tests for tools/capability_status_check.py: the audit schedule mapping check catches a job that is named but not
loaded, level() ignores manual evidence, and a fixture queue with a missing rule or tool fails L1 and L2.
Exit 0 only if everything passes. Fixture queues only; nothing is sent or written outside a temp dir."""
import os, sys, tempfile
from pathlib import Path
T = Path(__file__).resolve().parent
sys.path.insert(0, str(T))
import capability_status_check as C
bad = []
def check(n, ok, x=""):
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else " " + str(x)))
    if not ok: bad.append(n)

q = Path(tempfile.mkdtemp(prefix="capstat-"))
(q / "config").mkdir(); (q / "rules").mkdir(); (q / "tools").mkdir()
(q / "config" / "audit_schedule.yaml").write_text(
    "audits:\n  - id: a\n    runner: existing:launchd alpha-job (daily) + beta-job\n"
    "  - id: b\n    runner: existing:Burn Watch weekly usage report + launchd gamma-job\n"
    "  - id: c\n    runner: existing:Sunday board audit routine\n  - id: d\n    runner: mini\n")
C.Q = q
res = dict((d.split(":")[0].replace("audit schedule maps launchd ", ""), ok) for ok, d in C.audit_schedule_mapping({"alpha-job", "gamma-job"}))
check("mapped job that is loaded passes", res.get("alpha-job") is True and res.get("gamma-job") is True, res)
check("mapped job that is not loaded fails", res.get("beta-job") is False, res)
check("non launchd runners are not treated as jobs", set(res) == {"alpha-job", "beta-job", "gamma-job"}, res)
check("level ignores manual evidence", C.level([(None, "x"), (True, "y")]) is True and C.level([(None, "x")]) is None and C.level([(True, "a"), (False, "b")]) is False)
(q / "rules" / "R.md").write_text("Mentions PostGrid here")
check("rule present with its keyword passes", C.check_rule("rules/R.md", "postgrid")[0])
check("rule missing keyword fails", not C.check_rule("rules/R.md", "calendly")[0])
check("missing rule fails", not C.check_rule("rules/NOPE.md", "")[0])
(q / "tools" / "ok.py").write_text("x = 1\n"); (q / "tools" / "broken.py").write_text("def (:\n")
check("compiling tool passes", C.check_tool("tools/ok.py")[0])
check("syntax error in tool fails", not C.check_tool("tools/broken.py")[0])
check("missing tool fails", not C.check_tool("tools/gone.py")[0])
check("compile check leaves no pyc behind", not list((q / "tools").rglob("*.pyc")))
check("no em or en dash in the module", not any(c in (T / "capability_status_check.py").read_text(encoding="utf-8") for c in "\u2014\u2013"))
print("capability_status_check test", "FAIL: " + "; ".join(bad) if bad else "PASS")
sys.exit(1 if bad else 0)
