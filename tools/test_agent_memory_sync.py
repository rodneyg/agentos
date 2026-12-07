import importlib.util, os, sys
from pathlib import Path

here = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("ams", here / "agent_memory_sync.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

# Fake allowlisted numbers only (never live agent numbers).
m.AGENT_PHONES = {"15551234567", "15557654321"}

cases = {
    "key sk-proj-abcdefghijklmnop1234": "[key]",
    "ghp_abcdefghijklmnopqrstuvwx12": "[token]",
    "password: hunter22": "[redacted]",
    "card 4111 1111 1111 1111": "[card]",
    "DOB 01/02/1990": "[dob]",
    "lives at 123 Main Street": "[address]",
    "call (313) 555-0123": "[phone]",
    "mail a@b.com": "[email]",
    "hook https://hooks.slack.com/services/T/B/x": "[webhook]",
}
keep = [
    "Dots +15551234567",
    "Instinct +15557654321",
    "L1346 2026-11-24 2026-11-24 |",
    "T-99484123229957179-econ",
]
bad = 0
for t, exp in cases.items():
    o = m.scrub(t)
    if exp not in o or (exp != "[redacted]" and t.split()[-1] in o and exp != "[redacted]"):
        # For password case the last token is hunter22, which must be redacted; already handled.
        if exp == "[redacted]":
            if "hunter22" in o:
                print("FAIL scrub", t, "->", o); bad = 1
        else:
            print("FAIL scrub", t, "->", o); bad = 1
for t in keep:
    if m.scrub(t) != t:
        print("FAIL keep", t, "->", m.scrub(t)); bad = 1
print("scrub tests", "FAIL" if bad else "PASS", len(cases) + len(keep))
sys.exit(bad)
