#!/usr/bin/env python3
"""COS-168: onboarding docs test. Fails when a doc's synced section is stale, a narrative source is missing or holds a
dash or secret pattern, or the rule, tool, pointers or launchd job are missing. rules/ONBOARDING_DOCS_RULE.md."""
import json, re, subprocess, sys
from pathlib import Path
Q = Path(__file__).resolve().parent.parent
fails = []
def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ((" :: " + detail) if (detail and not cond) else ""))
    if not cond: fails.append(name)
def rd(p):
    try: return Path(p).read_text(encoding="utf-8")
    except OSError: return ""

reg = json.loads(rd(Q / "config/onboarding_docs.json") or "{}")
docs = reg.get("docs", [])
check("registry lists 7 docs with unique ids", len(docs) == 7 and len({d["doc_id"] for d in docs}) == 7)
check("both Start Here docs are registered", {"start-people", "start-agent"} <= {d["key"] for d in docs})
SECRET = re.compile(r"(sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{12,}|ghp_[A-Za-z0-9]{20,}|xox[bp]-[A-Za-z0-9-]{10,}|(?i:password|passcode)\s*[:=]\s*\S{4,}|-----BEGIN [A-Z ]*PRIVATE KEY)")
for d in docs:
    src = Q / "docs/onboarding" / f"{d['key']}.md"
    t = rd(src)
    check(f"{d['key']}: narrative source exists with {{{{FACTS}}}}", bool(t) and "{{FACTS}}" in t)
    check(f"{d['key']}: no em or en dash", not re.search("[\u2013\u2014]", t))
    check(f"{d['key']}: no secret pattern", not SECRET.search(t))
    check(f"{d['key']}: no personal phone", not re.search(r"\+?1?[ -]?\(?\d{3}\)?[ -]\d{3}[ -]\d{4}", t))
r = subprocess.run([sys.executable, str(Q / "tools/onboarding_sync.py"), "--dry-run"], capture_output=True, text=True, cwd=str(Q))
check("dry-run renders every doc without refusal", r.returncode == 0 and "REFUSED" not in r.stdout and r.stdout.count("would write") + r.stdout.count("up to date") == 7, r.stdout[-200:] + r.stderr[-200:])
r = subprocess.run([sys.executable, str(Q / "tools/onboarding_sync.py"), "--check"], capture_output=True, text=True, cwd=str(Q))
check("no doc has a stale synced section (onboarding_sync --check)", r.returncode == 0, r.stdout.strip()[:300] + " (fix: python3 tools/onboarding_sync.py)")
check("rule file exists", (Q / "rules/ONBOARDING_DOCS_RULE.md").is_file())
tr = rd(Q / "TASK_RULES.md")
check("TASK_RULES points at the rule and the tool", "ONBOARDING_DOCS_RULE" in tr and "onboarding_sync.py" in tr)
check("gen_agents_md carries the onboarding pointer", "Onboarding docs stay true automatically" in rd(Q / "tools/gen_agents_md.py"))
for f in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
    check(f"{f} carries the onboarding pointer", "Onboarding docs stay true" in rd(Q / f))
plist = Path.home() / "Library/LaunchAgents/com.exampleowner.agentqueue.onboarding-sync.plist"
pl = rd(plist)
check("launchd onboarding-sync plist exists with WatchPaths and hourly interval", "WatchPaths" in pl and "StartInterval" in pl and "onboarding_sync.py" in pl)
check("docs/RECOVERY.md exists", (Q / "docs/RECOVERY.md").is_file())
print("onboarding docs test " + ("FAIL" if fails else "PASS"))
sys.exit(1 if fails else 0)
