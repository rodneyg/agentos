#!/usr/bin/env python3
"""Tests for tools/reliability_report.py recommend_bot (rules/DELEGATION_LOG_RULE.md routing sentence):
prefer the bot with the best all-time rate for a task_type with at least 3 finished tasks, else None (easiest path).
Exit 0 only if everything passes. Pure functions, no queue access, no sends."""
import os, subprocess, sys
from pathlib import Path
T = Path(__file__).resolve().parent
sys.path.insert(0, str(T))
import reliability_report as R
bad = []
def check(n, ok, x=""):
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else " " + str(x)))
    if not ok: bad.append(n)
def row(bot, tt, outcome): return {"bot": bot, "task_type": tt, "outcome": outcome, "failure_reason": "", "id": "D-0", "learned": ""}
cur = ([row("Codex", "code-change", "success")] * 3 + [row("Codex", "code-change", "failed")] +      # 75% over 4
       [row("Claude", "code-change", "success")] * 3 +                                                   # 100% over 3
       [row("Instinct", "booking/appointment", "success")] * 2 +                                        # only 2 finished
       [row("Gemini", "research", "success"), row("Gemini", "research", "pending")])
rec = R.recommend_bot(cur, "code-change")
check("best rate with 3 or more finished wins", rec and rec["bot"] == "Claude" and rec["finished"] == 3, rec)
check("fewer than 3 finished means no recommendation (easiest path)", R.recommend_bot(cur, "booking/appointment") is None)
check("pending rows do not count as finished", R.recommend_bot(cur, "research") is None)
check("unknown task type returns None", R.recommend_bot(cur, "nope") is None)
tie = [row("A", "x", "success")] * 3 + [row("B", "x", "success")] * 4
check("tie on rate goes to the bot with more finished tasks", R.recommend_bot(tie, "x")["bot"] == "B")
r = subprocess.run([sys.executable, str(T / "reliability_report.py"), "recommend", "--task-type", "no-such-type", "--no-notify"], capture_output=True, text=True, timeout=60)
check("CLI recommend exits 1 and prints null when nothing qualifies", r.returncode == 1 and r.stdout.strip() == "null", (r.returncode, r.stdout, r.stderr[-200:]))
check("no em or en dash in the module", not any(c in (T / "reliability_report.py").read_text(encoding="utf-8") for c in "\u2014\u2013"))
print("reliability_report test", "FAIL: " + "; ".join(bad) if bad else "PASS")
sys.exit(1 if bad else 0)
