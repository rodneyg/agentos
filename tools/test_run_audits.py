#!/usr/bin/env python3
"""Tests for tools/run_audits.py (COS-287). Uses a temp queue; never touches the real ready/."""
import shutil, subprocess, sys, tempfile, json
from pathlib import Path
Q = Path.home() / "agent-queue"
sys.path.insert(0, str(Q / "tools"))
import run_audits as r

bad = []
def check(n, ok):
    print(("PASS " if ok else "FAIL ") + n)
    if not ok: bad.append(n)

text = (Q / "config" / "audit_schedule.yaml").read_text()
audits = r.parse_schedule(text)
ids = {a["id"] for a in audits}
need = {"slack", "google-drive", "notion", "github", "vercel", "zoom", "calendly", "docusign", "loom", "rippling", "mini-bot-tools", "agent-os-rules",
        "usage-cost", "time-saved", "disk-growth", "results-report", "devices-privacy", "logins-security"}
check("schedule covers every required system", need <= ids)
check("ids unique", len(ids) == len(audits))
check("no em or en dash in schedule or rule", not any(c in text + (Q / "rules" / "AUDIT_CADENCE_RULE.md").read_text() for c in "\u2013\u2014"))
owners = {"Security", "Mini Ops", "Privacy", "Burn Watch", "Products", "Content Engine", "Chief of Staff", "Time Ledger"}
check("every owner is a known teammate bot", all(a["owner"] in owners for a in audits))
try:
    r.parse_schedule("audits:\n  - id: x\n    cadence: hourly\n"); check("rejects bad entry", False)
except ValueError:
    check("rejects bad entry", True)

tmp = Path(tempfile.mkdtemp())
(tmp / "config").mkdir(); (tmp / "ready").mkdir()
shutil.copy(Q / "config" / "audit_schedule.yaml", tmp / "config")
run = lambda *a: subprocess.run([sys.executable, str(Q / "tools" / "run_audits.py"), *a, "--queue", str(tmp)], capture_output=True, text=True)
p = run("stage", "--date", "2026-12-06")
staged = sorted(x.name for x in (tmp / "ready").iterdir())
check("stage writes a ticket per due mini audit", p.returncode == 0 and "T-AUDIT-github-20261206" in staged and "T-AUDIT-agent-os-rules-20261206" in staged)
check("continuous and existing runners never staged", not any("disk-growth" in s or "usage-cost" in s for s in staged))
t = tmp / "ready" / "T-AUDIT-github-20261206"
check("ticket has TASK.md, LANE, VERIFY.sh and no APPROVED by default", (t / "TASK.md").is_file() and (t / "LANE").read_text().strip() == "headless" and (t / "VERIFY.sh").is_file() and not (t / "APPROVED").exists())
check("ticket says read-only and needs-rodney gate", "Read-only" in (t / "TASK.md").read_text() and "#needs-rodney" in (t / "TASK.md").read_text())
check("audit log written", (tmp / "audits" / "AUDIT_LOG.tsv").read_text().count("staged") == len(staged))
p2 = run("stage", "--date", "2026-12-07")
new = sorted(x.name for x in (tmp / "ready").iterdir() if x.name.endswith("20261207"))
check("idempotent within a period (only Monday mini-bot-tools and loom new, plus the daily threat-watch)", set(new) == {"T-AUDIT-mini-bot-tools-20261207", "T-AUDIT-loom-20261207", "T-AUDIT-threat-watch-20261207"})
p3 = run("due", "--date", "2026-12-13")
check("next Sunday weekly audits due again", "github" in p3.stdout.split() and "slack" not in p3.stdout.split())
tw = [x for x in audits if x["id"] == "threat-watch"]
check("threat-watch entry is daily, Security, mini, with output file and notify", len(tw) == 1 and tw[0]["cadence"] == "daily" and tw[0]["owner"] == "Security" and tw[0]["runner"] == "mini" and tw[0].get("writes") == "state/threat_watch.md" and "C0CMW7XT85N" in tw[0].get("notify", ""))
tt = tmp / "ready" / "T-AUDIT-threat-watch-20261206"
tk = tt / "TASK.md"
check("threat-watch staged daily with output file and notify text", tk.is_file() and "state/threat_watch.md" in tk.read_text() and "C0CMW7XT85N" in tk.read_text() and "Read-only" in tk.read_text())
check("threat-watch ticket is not approved by default", not (tt / "APPROVED").exists())
check("ordinary audits get no output-file paragraph", "Output file:" not in (tmp / "ready" / "T-AUDIT-github-20261206" / "TASK.md").read_text())
check("threat-watch due the next day and not again on a day already staged", "threat-watch" in run("due", "--date", "2026-12-08").stdout.split() and "threat-watch" not in run("due", "--date", "2026-12-07").stdout.split())
check("no em or en dash in run_audits.py", not any(c in (Q / "tools" / "run_audits.py").read_text() for c in "\u2013\u2014"))
shutil.rmtree(tmp)
print("run_audits test", "FAIL: " + "; ".join(bad) if bad else "PASS")
sys.exit(1 if bad else 0)
