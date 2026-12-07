#!/usr/bin/env python3
"""COS-284 tests for notetaker_gate and hitmiss_log."""
import json, os, subprocess, sys, tempfile
from pathlib import Path
T = Path(__file__).resolve().parent
bad = []
def check(n, ok, x=""):
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else " " + str(x)))
    if not ok: bad.append(n)
def run(q, tool, *args):
    p = subprocess.run([sys.executable, str(T / tool), *args], capture_output=True, text=True, env=dict(os.environ, AQ_ROOT=str(q)))
    return p.returncode, p.stdout, p.stderr
with tempfile.TemporaryDirectory() as td:
    q = Path(td); (q / "state").mkdir()
    for title, jt, want in [("Call with Person-13 (Company-17 Inc)", "video", 0), ("Interview with Company-13", "video", 5), ("Company-14 Staff Engineer Interview (Person-08)", "video", 5),
                            ("Hardship call with Perpay", "video", 5), ("Rodney // Yoni", "video", 0), ("Call with Bob", "phone", 5), ("Doctor appointment", "video", 5)]:
        rc, out, _ = run(q, "notetaker_gate.py", "--title", title, "--join-type", jt)
        check(f"notetaker {title!r} ({jt}) exit {want}", rc == want, out)
    (q / "state" / "upcoming-meetings.json").write_text(json.dumps({"meetings": [{"title": "Interview with X", "start": "s", "join_type": "video"}, {"title": "Podcast check", "start": "s", "join_type": "video"}]}))
    rc, out, _ = run(q, "notetaker_gate.py", "--upcoming")
    plan = json.loads((q / "state" / "notetaker-plan.json").read_text())["meetings"]
    check("upcoming plan writes JOIN/SKIP", rc == 0 and [p["join"] for p in plan] == [False, True], out)
    rc, out, _ = run(q, "hitmiss_log.py", "add", "miss", "--rule", "drive-time estimate", "--note", "guessed 20 to 25 min, actual 30", "--agent", "t")
    rc2, out2, _ = run(q, "hitmiss_log.py", "add", "hit", "--rule", "side-conversation rule", "--note", "Diet Coke to staff read as side talk")
    rc3, out3, _ = run(q, "hitmiss_log.py", "summary")
    check("hitmiss add and summary", rc == 0 and rc2 == 0 and "drive-time estimate: 0 hit, 1 miss" in out3 and "side-conversation rule: 1 hit, 0 miss" in out3, out3)
    rc, _, err = run(q, "hitmiss_log.py", "add", "hit", "--rule", "x", "--note", "bad \u2014 dash")
    check("hitmiss refuses em dash", rc == 2)
print("cos284 helpers test", "FAIL: " + ", ".join(bad) if bad else "PASS")
sys.exit(1 if bad else 0)
