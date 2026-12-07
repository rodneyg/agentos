#!/usr/bin/env python3
"""Test for the Google Drive filing rule (Dec 4 2026): map data, helper tool, canonical rule file, TASK_RULES section and the generated pointer stay in sync."""
import json, re, subprocess, sys
from pathlib import Path
T = Path(__file__).resolve().parent
Q = T.parent
sys.path.insert(0, str(T))
import drive_file_for as d
bad = []
def check(n, ok, x=""):
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else " " + str(x)))
    if not ok: bad.append(n)

data = d.load()
rule = (Q / "rules" / "DRIVE_FILING_RULE.md").read_text(encoding="utf-8")
rules = (Q / "TASK_RULES.md").read_text(encoding="utf-8")
agents = (Path.home() / ".codex" / "AGENTS.md").read_text(encoding="utf-8")
H = "Google Drive filing map, formats and privacy"

REQUIRED = ["resume", "cover letter", "interview prep", "contract", "invoice", "letter to mail", "product spec", "launch plan", "newsletter issue",
            "podcast asset", "report", "tracker", "meeting notes", "family doc", "onboarding doc", "task output", "unknown", "audio drama", "hardship letter"]
for k in REQUIRED:
    r = d.lookup(data, k)
    ok = bool(r) and len(r["folder_id"]) >= 20 and r["format"] and r["name_pattern"] and r["visibility"] and r["folder_path"].startswith("Example Business/")
    check(f"lookup '{k}' returns folder id, format, pattern, visibility", ok, r)
for k in data["kinds"]:
    check(f"map row appears in rule file: {k['kind']}", f"| {k['kind']} |" in rule and k["folder_id"] in rule, k["kind"])
r = d.lookup(data, "resume"); check("resume goes to 03 Career and Jobs/Resumes", r["folder_path"].endswith("03 Career and Jobs/Resumes") and r["folder_id"] == "1Gi5W2ZDhAeA-JdvS2KLh3jGkBoec5bAE", r)
r = d.lookup(data, "product spec", product="vouch"); check("product spec with --product vouch goes to 04 Products/Vouch", r["folder_path"].endswith("04 Products/Vouch"), r)
r = d.lookup(data, "Interview"); check("interview is private and never shared", r["kind"] == "interview prep" and r["never_shared"], r)
r = d.lookup(data, "estate"); check("family and estate never shared", r["kind"] == "family doc" and r["never_shared"], r)
r = d.lookup(data, "receipt"); check("receipt resolves to invoice folder", r["folder_path"].endswith("02 Finance/Invoices and Receipts"), r)
r = d.lookup(data, "onboarding"); check("onboarding doc points at the Onboarding folder", r["folder_id"] == "1Bs4WpOpNTph48iatDlPH5Z6fb8OyAyLR" and "ONBOARDING_DOCS_RULE" in (r.get("note", "")), r)
check("unknown kind returns None", d.lookup(data, "zzzz banana") is None)
p = subprocess.run([sys.executable, str(T / "drive_file_for.py"), "newsletter issue", "--json"], capture_output=True, text=True)
check("CLI example lookup (newsletter issue)", p.returncode == 0 and json.loads(p.stdout)["folder_path"].endswith("05 Content and Media/Newsletter"), p.stdout + p.stderr)
p = subprocess.run([sys.executable, str(T / "drive_file_for.py"), "zzzz banana"], capture_output=True, text=True)
check("CLI unknown kind exits 2", p.returncode == 2, p.returncode)
check("no row shares anything by default", all(("private" in k["visibility"].lower() or "never shared" in k["visibility"].lower() or "rodney decides" in k["visibility"].lower()) for k in data["kinds"]))
for agent in ("Claude Code", "Claude", "Codex", "Muse", "Instinct", "ChatGPT"):
    check(f"rule file lists agent: {agent}", re.search(rf"\| {re.escape(agent)} \|", rule) is not None, agent)
check("rule says tool agnostic", "tool agnostic" in rule)
check("rule mentions create in place and never delete", "parentId" in rule and "Never delete or trash" in rule)
check("rule mentions onboarding rule", "rules/ONBOARDING_DOCS_RULE.md" in rule)
for f in (Q / "rules" / "DRIVE_FILING_RULE.md", Q / "docs" / "drive_filing_map.json", T / "drive_file_for.py"):
    check(f"no em or en dash in {f.name}", not re.search("[\u2013\u2014]", f.read_text(encoding="utf-8")))
heads = [l[3:] for l in rules.splitlines() if l.startswith("## ")]
check("TASK_RULES.md has the Drive filing section", any(h.startswith(H) for h in heads))
sec = rules[rules.index("## " + H):]
sec = sec[: sec.index("\n## ", 5)] if "\n## " in sec[5:] else sec
check("TASK_RULES section points to canonical file and tool", "rules/DRIVE_FILING_RULE.md" in sec and "drive_file_for.py" in sec and "Claude Code" in sec)
check("no em or en dash in TASK_RULES Drive section", not re.search("[\u2013\u2014]", sec))
check("generated AGENTS.md carries the Drive pointer", f'"{H}"' in agents)
check("generated AGENTS.md, CLAUDE.md, GEMINI.md identical", all((Q / n).read_text() == agents for n in ("AGENTS.md", "CLAUDE.md", "GEMINI.md")))
print("drive filing test", "FAIL: " + "; ".join(bad) if bad else "PASS")
sys.exit(1 if bad else 0)
