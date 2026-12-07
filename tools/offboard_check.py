#!/usr/bin/env python3
"""COS-168 (Dec 4 2026): READ-ONLY offboarding check. rules/ACCESS_CONTROL_RULE.md.

  offboard_check.py --person "<name or email>"   everything that person can still reach (register + Drive permission scan)
  offboard_check.py --audit                       everyone besides the Owner who can reach Drive items, link sharing, legacy folders
Inputs: state/access_register.csv (person, role, systems, granted_date, granted_by, status, notes) and
state/drive_permissions_snapshot.json (a Drive permission listing exported through the Drive connector by Chief of Staff;
--scan-file PATH reads a fresher export). It never writes a file, changes sharing, deletes or prints a secret.
Exit codes: 0 nothing reachable (or audit printed), 1 the person can still reach something, 2 bad input."""
import argparse, csv, json, sys
from pathlib import Path

Q = Path(__file__).resolve().parent.parent
OWNER = "owner@example.com"
ROLE_GROUPS = {"Owner": [], "Operator": ["gmtg-operators"], "Contributor": ["gmtg-contributors"], "Viewer": ["gmtg-viewers"], "External": ["gmtg-external"]}
REVOKE = ["Google role groups and shared folders", "LastPass shared folders (then rotate shared secrets they could see)", "Slack", "GitHub", "Vercel", "Notion",
          "Zoom, Calendly, DocuSign, Loom, Rippling seats", "their own agent's tokens and connectors", "Drive file ownership -> transfer to Rodney"]


def load_register(p):
    try:
        return list(csv.DictReader(Path(p).read_text(encoding="utf-8").splitlines()))
    except OSError:
        return []


def load_snapshot(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def match(person, *fields):
    p = person.strip().lower()
    return any(p and p in (f or "").lower() for f in fields)


def person_report(person, register, snap):
    reach = {"register": [], "drive": [], "removed_register": []}
    for r in register:
        if match(person, r.get("person"), r.get("notes")):
            (reach["removed_register"] if (r.get("status") or "").lower() == "removed" else reach["register"]).append(r)
    for it in (snap or {}).get("items", []):
        for perm in it.get("permissions", []):
            if match(person, perm.get("email"), perm.get("name")):
                reach["drive"].append({"item": it["name"], "path": it.get("path", it["name"]), "role": perm.get("role"), "classification": it.get("classification"), "id": it["id"]})
    return reach


def audit_report(snap):
    out = {"shared": [], "link_sharing": [], "external_legacy": []}
    for it in (snap or {}).get("items", []):
        others = [p for p in it.get("permissions", []) if not (p.get("type") == "user" and (p.get("email") or "").lower() == OWNER)]
        if it.get("classification") == "external-legacy":
            out["external_legacy"].append(it)
        for p in others:
            row = {"item": it["name"], "classification": it.get("classification"), "type": p.get("type"), "role": p.get("role"), "who": p.get("email") or p.get("name")}
            out["shared"].append(row)
            if p.get("type") == "anyone":
                out["link_sharing"].append(row)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--person")
    ap.add_argument("--audit", action="store_true")
    ap.add_argument("--register", default=str(Q / "state" / "access_register.csv"))
    ap.add_argument("--snapshot", default=str(Q / "state" / "drive_permissions_snapshot.json"))
    ap.add_argument("--scan-file")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not (a.person or a.audit):
        ap.error("give --person or --audit")
    snap = load_snapshot(a.scan_file or a.snapshot)
    register = load_register(a.register)
    print("READ ONLY: nothing is changed by this tool.")
    if snap is None:
        print("WARNING: no Drive permission snapshot; ask Chief of Staff to export one (Drive connector permission listing).")
    else:
        print(f"Drive snapshot taken {snap.get('scanned_at', '?')} ({len(snap.get('items', []))} items)")
    if a.audit:
        r = audit_report(snap)
        if a.json:
            print(json.dumps(r, indent=1)); return 0
        print(f"Besides the Owner, {len(r['shared'])} grants across Drive items; {len(r['link_sharing'])} link-sharing grants.")
        for row in r["shared"]:
            print(f"  [{row['classification']}] {row['item']}: {row['type']} {row['role']} {row['who']}")
        for it in r["external_legacy"]:
            print(f"EXTERNAL/LEGACY (not in the company tree, change nothing without Rodney): {it['name']} ({it['id']})")
        return 0
    r = person_report(a.person, register, snap)
    if a.json:
        print(json.dumps(r, indent=1))
    else:
        print(f"Person: {a.person}")
        for x in r["register"]:
            print(f"  register ACTIVE: {x.get('role')} on {x.get('systems')} (granted {x.get('granted_date')} by {x.get('granted_by')})")
            for g in ROLE_GROUPS.get(x.get("role"), []):
                print(f"    expected group membership to remove: {g}")
        for x in r["removed_register"]:
            print(f"  register removed: {x.get('role')} on {x.get('systems')}")
        for x in r["drive"]:
            print(f"  Drive [{x['classification']}] {x['path']}: {x['role']}")
        if not (r["register"] or r["drive"]):
            print("  nothing reachable in the register or the Drive snapshot")
        print("Manual offboarding steps this tool cannot see (see rules/ACCESS_CONTROL_RULE.md): " + "; ".join(REVOKE))
    return 1 if (r["register"] or r["drive"]) else 0


if __name__ == "__main__":
    sys.exit(main())
