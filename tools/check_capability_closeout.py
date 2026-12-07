#!/usr/bin/env python3
"""Small closeout check for a named capability (rules/CAPABILITY_CLOSEOUT_RULE.md).

Used by tools/check_entry_format.py --closeout and by the proof/done gate.
Prints PASS or FAIL with missing items. Never prints secret values.

  python3 tools/check_capability_closeout.py PostGrid
  python3 tools/check_capability_closeout.py Twilio-313
  python3 tools/check_entry_format.py --closeout PostGrid
"""
from __future__ import annotations

import argparse, csv, os, re, sys
from pathlib import Path

QUEUE = Path(os.environ.get("AQ_QUEUE") or os.environ.get("AQ_ROOT") or Path(__file__).resolve().parents[1])
HEADINGS = ["Purpose", "Alignment", "Problem", "Before", "Now", "Reasoning"]
HEAD_RE = re.compile(r"^(#{2,3})\s+(Purpose|Alignment|Problem|Before|Now|Reasoning)\s*$", re.M)
STAMP_RE = re.compile(r"Reasoning as of \d{4}-\d{2}-\d{2} \d{1,2}:\d{2} ET")
SECRET_RE = re.compile(
    r"(?i)(\b(?:sk|rk|pk|live|test)_[A-Za-z0-9]{16,}\b"
    r"|\b(?:ghp|gho|github_pat|xox[abprs])-[A-Za-z0-9-]{12,}\b"
    r"|\b(password|passwd|api[_ -]?key|token|secret)\s*[:=]\s*\S{8,})"
)
PLACEHOLDER_RE = re.compile(r"(?i)(\[key\]|<key>|live=<key>|test=<key>|\.env|LastPass|secrets/)")

CATALOG = {
    "PostGrid": {
        "needles": ["PostGrid", "send_letter", "physical mail"],
        "components": ["docs/components/POSTGRID_MAILER.md", "docs/components/POSTGRID.md"],
        "rules": ["rules/PHYSICAL_MAIL_RULE.md"],
        "role": "agent-mailer",
        "keys": True,
        "tests": ["tools/test_send_letter.py"],
        "dry": ["tools/send_letter"],
    },
    "Twilio-313": {
        "needles": ["Twilio-313", "Twilio 313", "TWILIO_FROM_NUMBER"],
        "loose": ["Twilio"],
        "components": ["docs/components/TWILIO_313.md", "docs/components/TWILIO.md"],
        "rules": ["rules/TWILIO_313_RULE.md", "rules/TWILIO_RULE.md"],
        "role": "agent-sms",
        "keys": True,
        "tests": ["tools/test_twilio.py"],
        "dry": ["tools/send_sms"],
    },
}
ALIASES = {
    "postgrid": "PostGrid", "physical-mail": "PostGrid", "physical_mail": "PostGrid",
    "physical mail": "PostGrid", "mailer": "PostGrid",
    "twilio-313": "Twilio-313", "twilio313": "Twilio-313", "twilio_313": "Twilio-313",
    "twilio": "Twilio-313",
}


def default_capabilities():
    return list(CATALOG.keys())


def canonical_name(name):
    raw = (name or "").strip()
    if raw in CATALOG:
        return raw
    return ALIASES.get(raw.lower().replace("_", "-")) or ALIASES.get(raw.lower()) or raw


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _entry_ok(text: str) -> bool:
    if not text:
        return False
    start = text.find("## Summary")
    block = text[start:] if start >= 0 else text
    term = re.search(r"^---\s*$", block, re.M)
    if term:
        block = block[: term.end()]
    order = [m.group(2) for m in HEAD_RE.finditer(block)]
    return order == HEADINGS and bool(STAMP_RE.search(block))


def _has(text, needles):
    low = (text or "").lower()
    return any(n.lower() in low for n in needles if n)


def _secret_leak(text, path, q, missing):
    if not text:
        return
    for m in SECRET_RE.finditer(text):
        if PLACEHOLDER_RE.search(m.group(0)) or "<" in m.group(0):
            continue
        try:
            rel = path.relative_to(q)
        except ValueError:
            rel = path
        missing.append("secrets referenced by value in %s (location only is allowed)" % rel)
        return


def check(name, queue=None):
    q = Path(queue or QUEUE)
    name = canonical_name(name)
    cat = dict(CATALOG.get(name) or {})
    slug = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_").upper() or "CAPABILITY"
    needles = list(cat.get("needles") or [name])
    loose = needles + list(cat.get("loose") or [])
    components = [q / p for p in (cat.get("components") or ["docs/components/%s.md" % slug])]
    rules = [q / p for p in (cat.get("rules") or ["rules/%s_RULE.md" % slug])]
    tests = [q / p for p in (cat.get("tests") or [])]
    dry = [q / p for p in (cat.get("dry") or [])]
    role = cat.get("role")
    keys = bool(cat.get("keys", True if not cat else cat.get("keys")))
    items, missing = {}, []

    hits = [str(p.relative_to(q)) for p in rules + components if p.is_file() and _entry_ok(_read(p))]
    if hits:
        items["1_entry_format"] = "PASS (%s)" % ", ".join(hits)
    else:
        items["1_entry_format"] = "FAIL"
        missing.append("rule or entry in entry format")

    comp = next((p for p in components if p.is_file()), None)
    if comp is not None:
        items["2_component"] = "PASS (%s)" % comp.relative_to(q)
        _secret_leak(_read(comp), comp, q, missing)
    else:
        items["2_component"] = "FAIL"
        missing.append("docs/components/<NAME>.md (looked for %s)" % ", ".join(
            cat.get("components") or ["docs/components/%s.md" % slug]))

    cap = q / "docs" / "CAPABILITIES.md"
    cap_text = _read(cap)
    start, end = cap_text.find("<!-- CURATED:routes START -->"), cap_text.find("<!-- CURATED:routes END -->")
    routes = cap_text[start:end] if start >= 0 and end > start else ""
    if cap.is_file() and _has(routes, needles):
        items["3_capabilities_route"] = "PASS"
        _secret_leak(cap_text, cap, q, missing)
    else:
        items["3_capabilities_route"] = "FAIL"
        missing.append("docs/CAPABILITIES.md route")

    readme = q / "README.md"
    if readme.is_file() and _has(_read(readme), needles):
        items["4_readme"] = "PASS"
        _secret_leak(_read(readme), readme, q, missing)
    else:
        items["4_readme"] = "FAIL"
        missing.append("README.md line")

    if not keys:
        items["5_access_register"] = "PASS (no keys involved)"
    else:
        ok, reg = False, q / "state" / "bot_access_register.csv"
        if reg.is_file():
            try:
                with reg.open(newline="", encoding="utf-8") as f:
                    for row in csv.DictReader(f):
                        roles = row.get("roles") or row.get("role") or ""
                        if (role and role in roles) or (not role and _has(roles, loose)):
                            ok = True
                            break
            except OSError:
                ok = False
        if ok:
            items["5_access_register"] = "PASS (role %s)" % (role or "matched")
        else:
            items["5_access_register"] = "FAIL"
            missing.append("access-register role%s in state/bot_access_register.csv (secrets only by location)"
                           % ((" " + role) if role else ""))

    test_hit = next((p for p in tests if p.is_file()), None)
    dry_hit = next((p for p in dry if p.exists()), None)
    if test_hit or dry_hit:
        bits = []
        if test_hit:
            bits.append(str(test_hit.relative_to(q)))
        if dry_hit:
            bits.append("dry-run " + str(dry_hit.relative_to(q)))
        items["6_test_or_dry_run"] = "PASS (%s)" % ", ".join(bits)
    else:
        items["6_test_or_dry_run"] = "FAIL"
        missing.append("test or dry-run check")

    log = q / "state" / "decision_log.tsv"
    if log.is_file() and _has(_read(log), loose):
        items["7_decision_log"] = "PASS"
    else:
        items["7_decision_log"] = "FAIL"
        missing.append("state/decision_log.tsv row")

    uniq, seen = [], set()
    for m in missing:
        if m not in seen:
            seen.add(m); uniq.append(m)
    status = "PASS" if not uniq else "FAIL"
    return {"name": name, "status": status, "missing": uniq, "items": items}


def format_result(res):
    lines = ["%s: %s" % (res["status"], res["name"])]
    if res["status"] == "FAIL":
        lines.append("  missing:")
        for m in res["missing"]:
            lines.append("    - %s" % m)
    for k, v in res.get("items", {}).items():
        lines.append("  %s: %s" % (k, v))
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name", nargs="?")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--queue", default=str(QUEUE))
    a = ap.parse_args(argv)
    names = default_capabilities() if a.all or not a.name else [a.name]
    if not names:
        print("FAIL: no capability name given")
        return 1
    results = [check(n, queue=Path(a.queue)) for n in names]
    print("\n".join(format_result(r) for r in results))
    return 0 if all(r["status"] == "PASS" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
