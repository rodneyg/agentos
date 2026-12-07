#!/usr/bin/env python3
"""t1554u: GoDaddy DNS asks route to Instinct from docs/CAPABILITIES.md, in the guard and the blocker check."""
import sys, tempfile
from pathlib import Path
T = Path(__file__).resolve().parent; sys.path.insert(0, str(T))
import capability_routes, blocker_check, needs_rodney_guard as g
q = T.parent
bad = 0
r = capability_routes.match("Need Rodney to add the control CNAME in GoDaddy")
if not r or r["agent"] != "Instinct": print("FAIL route", r); bad = 1
if capability_routes.match("Fix the failing unit test in Vouch"): print("FAIL false route"); bad = 1
d = g.classify("Can you add the control CNAME record in GoDaddy pointing to cname.vercel-dns.com?", "", q)
if d.allowed or d.reason != "capability_route" or "Instinct" not in d.default: print("FAIL guard", d); bad = 1
k, label = blocker_check.classify("BLOCKED: needs Rodney's approval to add the DNS record in GoDaddy")
if k != "self-imposed" or label != "capability-route": print("FAIL blocker", k, label); bad = 1
k2, _ = blocker_check.classify("GoDaddy asks for a 2FA verification code")
if k2 != "genuine": print("FAIL 2fa stays genuine", k2); bad = 1
with tempfile.TemporaryDirectory() as td:
    c = blocker_check.check(td, "needs Rodney to add a subdomain in GoDaddy")
    if not any("Instinct" in a for a in c["c_alternatives"]): print("FAIL alternatives", c); bad = 1
if capability_routes.match("Buy the domain on GoDaddy") or capability_routes.match("Approve buying the domain on GoDaddy"): print("FAIL purchase must stay with Rodney"); bad = 1
print("capability routes test", "FAIL" if bad else "PASS"); sys.exit(bad)
