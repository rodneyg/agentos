#!/usr/bin/env python3
"""Heuristic inventory of the legacy tree: core, mixed, pack, tests or docs per file (docs/CORE_VS_PACK.md).

Usage: python3 tools/core_pack_inventory.py [REF] [--json]. Path and keyword rules, no model calls.
"""
import re, subprocess, json, collections, sys

REF = sys.argv[1] if len(sys.argv) > 1 else "HEAD"
files = [f for f in subprocess.run(["git","ls-tree","-r","--name-only",REF],capture_output=True,text=True).stdout.split() if not f.startswith(("core/","packs/")) and f not in ("agentos","tools/core_pack_inventory.py")]
PERS = re.compile(r"apply|applic|outreach|\bjobs?\b|recruit|linkedin|greenhouse|ashby|workday|lever\b|resume_tailor|interview|candidate|podcast|hiring|cover.?letter|prospect|lead|newsletter|gmail|imessage|imsg|offer|pitch|sponsor|content", re.I)
PERS_PATH = re.compile(r"apply|applic|outreach|job|recruit|linkedin|greenhouse|ashby|workday|jazzhr|resume|interview|podcast|offer|pitch|lead|prospect|newsletter|content|imsg|gmail|monday|overnight|serial|1116|1117|1120|holiday|econ|stripe|vercel|products|demand|channel|comms|distribution|email|letter|sourc|company|people|contact|sponsor|cta|reply|replies", re.I)
CORE_PATH = re.compile(r"dispatch|queue|lane|breaker|verify|verif|gate|capacity|throttle|pause|resume_impl|resume\.sh|watchdog|headless|claude\.sh|cloud\.sh|gemini\.sh|browser|launchd|handoff|approval|ledger|snapshot|orchestr|proof_of_work|operating_loop|ai_decide|constraint|objective|capabilit|advisor|memory|backup|recovery|cutoff|drop_item|review_batch|speed|session_batch|screen|pr_standard|ship_pr|gen_docs|work_bank|policy|private|sanit|alert|health|runner", re.I)
rows=[]
for f in files:
    try: txt=open(f,errors="ignore").read()
    except Exception: continue
    n=txt.count("\n")
    hits=len(PERS.findall(txt)); dens=hits/max(n,1)
    top=f.split("/")[0] if "/" in f else "(root)"
    if f.startswith(("tests/","docs/",".github/")) or f.endswith(".md"):
        cat="tests" if f.startswith("tests/") else "docs"
        if f.startswith("playbooks/") or f.startswith("templates/"): cat="pack"
    elif f.startswith(("playbooks/","templates/","coordination/")) or "example" in f and f.endswith(".md"):
        cat="pack"
    elif PERS_PATH.search(f) and not re.search(r"resume_impl|resume\.sh", f):
        cat="pack"
    elif CORE_PATH.search(f):
        cat="mixed" if dens>0.02 else "core"
    else:
        cat="mixed" if dens>0.01 else "core"
    rows.append((f,cat,n,hits))
if "--json" in sys.argv: json.dump(rows, sys.stdout); sys.exit(0)
tot=collections.Counter(); cnt=collections.Counter()
for f,c,n,h in rows: tot[c]+=n; cnt[c]+=1
print({c:(cnt[c],tot[c]) for c in tot}, sum(tot.values()))
