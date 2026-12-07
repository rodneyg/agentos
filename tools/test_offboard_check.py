#!/usr/bin/env python3
"""COS-168: tests for the read-only tools/offboard_check.py."""
import csv, hashlib, io, json, subprocess, sys, tempfile
from pathlib import Path
Q = Path(__file__).resolve().parent.parent
TOOL = Q / "tools" / "offboard_check.py"
fails = []
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond: fails.append(name)
def run(*a):
    r = subprocess.run([sys.executable, str(TOOL), *a], capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr
def h(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()

d = Path(tempfile.mkdtemp())
reg = d / "reg.csv"
reg.write_text("person,role,systems,granted_date,granted_by,status,notes\n"
               "Example Owner,Owner,all,2026-12-04,self,active,\n"
               "Pat Example,Contributor,Drive 04 Products,2026-12-01,Rodney,active,pat@example.com\n"
               "Gone Person,Operator,Slack,2026-11-01,Rodney,removed,left 2026-12-02\n")
snap = d / "snap.json"
snap.write_text(json.dumps({"scanned_at": "2026-12-04T00:00:00-05:00", "items": [
    {"id": "a", "name": "04 Products", "kind": "folder", "classification": "company", "path": "GMTG/04 Products", "permissions": [
        {"type": "user", "role": "owner", "email": "owner@example.com", "name": "Example Owner"},
        {"type": "user", "role": "writer", "email": "pat@example.com", "name": "Pat Example"}]},
    {"id": "b", "name": "old", "kind": "folder", "classification": "external-legacy", "path": "old", "permissions": [
        {"type": "user", "role": "owner", "email": "owner@example.com", "name": "Example Owner"},
        {"type": "anyone", "role": "writer", "email": "", "name": "anyone with the link"}]}]}))
before = (h(reg), h(snap))
rc, out = run("--person", "pat@example.com", "--register", str(reg), "--snapshot", str(snap))
check("person still reachable: exit 1", rc == 1)
check("lists register role and Drive folder", "Contributor" in out and "04 Products" in out and "gmtg-contributors" in out)
rc, out = run("--person", "Gone Person", "--register", str(reg), "--snapshot", str(snap))
check("removed person with no Drive access: exit 0", rc == 0 and "register removed" in out and "nothing reachable" in out)
rc, out = run("--person", "Nobody At All", "--register", str(reg), "--snapshot", str(snap))
check("unknown person: exit 0", rc == 0)
rc, out = run("--audit", "--register", str(reg), "--snapshot", str(snap))
check("audit lists link sharing and legacy, hides Owner", rc == 0 and "1 link-sharing" in out and "EXTERNAL/LEGACY" in out and "owner rodney" not in out)
rc, out = run("--audit", "--register", str(reg), "--scan-file", str(d / "missing.json"))
check("missing scan warns, does not crash", rc == 0 and "WARNING" in out)
check("inputs unchanged (read only)", before == (h(reg), h(snap)))
src = TOOL.read_text()
check("source has no write, delete or share calls", not any(w in src for w in ("write_text", "open(", "unlink", "remove(", "rmtree", "share_file", "subprocess")))
check("live register exists with header", next(csv.reader(io.StringIO((Q / "state/access_register.csv").read_text())))[:6] == ["person", "role", "systems", "granted_date", "granted_by", "status"])
live = json.loads((Q / "state/drive_permissions_snapshot.json").read_text())
legacy = [i for i in live["items"] if i["classification"] == "external-legacy"]
check("live snapshot flags the two legacy folders", len(legacy) == 2)
print("offboard_check test " + ("FAIL" if fails else "PASS"))
sys.exit(1 if fails else 0)
