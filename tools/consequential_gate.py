#!/usr/bin/env python3
"""Consequential decisions gate (Rodney t1921u, Dec 2 2026). Zero AI, deterministic.

Rule text: ~/agent-queue/rules/CONSEQUENTIAL_DECISIONS_RULE.md
A task that would make a consequential change (employment/resume facts, money, legal/IP,
relationships, sensitive disclosures, irreversible harm, or overriding a source of truth Rodney
designated) needs a RODNEY_APPROVAL file citing a real Rodney message id. Prohibitions, drafts
for Rodney, and evidence-for-Rodney instructions are not flagged. Ordinary engineering, research,
maintenance and previously authorized work pass untouched.

Usage:
  consequential_gate.py check <task-folder>        exit 0 pass, 3 needs approval
  consequential_gate.py text "<instruction text>"  classify raw text
  consequential_gate.py audit [--queue Q] [--hold] [--json OUT]
      scans ready/, running/, next-queue/, held/; --hold moves flagged unapproved folders
      from ready/ and next-queue/ into held/ with CONSEQUENTIAL_HOLD.md (never deletes).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import sys
from pathlib import Path

QUEUE = Path(os.environ.get("AQ_ROOT", str(Path.home() / "agent-queue")))
RULE_FILE = "rules/CONSEQUENTIAL_DECISIONS_RULE.md"
RULE_ID = "t1921u"
CATEGORIES = ("employment", "financial", "legal", "relationship", "disclosure", "irreversible", "source_of_truth")

_W = r"[^.;:\n]{0,40}"
PATTERNS: dict[str, list[re.Pattern]] = {
    "employment": [
        re.compile(r"\b(edit|update|change|modify|rewrite|correct|fix|rebuild|regenerate|replace|amend|alter|backdate|reconcile|rewrite)\b"
                   + _W + r"\b(r[eé]sum[eé]s?|cv|employment (history|dates?|timeline|status)|work history|job titles?|"
                   r"(employment |job )?(end|start) dates?|(his |rodney'?s |professional )credentials?|certifications?|degrees?)\b(?![_./-])"
                   r"(?! (state|button|flow|point|playback|session|token|logic|from|after|when|link|upload|parsing|parser|lint))", re.I),
        re.compile(r"\b(edit|update|change|rewrite|post to)\b[^.;\n]{0,20}\blinkedin (profile|headline|about|experience|featured|job history)\b", re.I),
        re.compile(r"\b(list|mark|show|set)\b[^.;\n]{0,30}\b(formerco|partnerco)\b[^.;\n]{0,30}\b(as )?(present|current|ended|past)\b", re.I),
    ],
    "financial": [
        re.compile(r"\b(make|complete|place|submit|authori[sz]e) (a |the )?(purchase|payment|order|charge|transfer)\b", re.I),
        re.compile(r"\b(purchase|buy) (a|an|the|more|api|openai|anthropic)?\s?(credits?|domain|plan|subscription|seat|license|ads?)\b", re.I),
        re.compile(r"\b(top[- ]?up|add|reload)\b[^.;\n]{0,20}\b(openai|anthropic|api|stripe|billing)?\s?(credits?|balance|funds)\b", re.I),
        re.compile(r"\b(upgrade|switch) (to|the)\b[^.;\n]{0,20}\b(paid|pro|team|plus|premium|business) (plan|tier|subscription)\b", re.I),
        re.compile(r"\b(start|renew|cancel) (a |the |his |rodney'?s )?(paid )?(subscription|plan|membership)\b", re.I),
        re.compile(r"\b(issue|request|process) (a |the )?refund\b", re.I),
        re.compile(r"\b(move[_ ]money|transfer (funds|money)|send (money|funds|payment)|wire (money|funds))\b", re.I),
        re.compile(r"\b(agree to|accept|commit to)\b[^.;\n]{0,25}\b(price|rate|fee|retainer|salary|compensation|equity)\b(?! (range|floor))", re.I),
        re.compile(r"\b(charge|bill) (his|rodney'?s|the) (card|account|client)\b", re.I),
    ],
    "legal": [
        re.compile(r"\b(sign|e-?sign|countersign|execute|accept|agree to)\b[^.;\n]{0,25}\b(contract|agreement|nda|msa|sow|offer letter|"
                   r"employment offer|job offer|lease|license agreement|retainer|term sheet|safe note)\b", re.I),
        re.compile(r"\b(assign|transfer|relicense|license|give away)\b[^.;\n]{0,25}\b(ip|intellectual property|copyright|ownership|patents?|trademarks?)\b", re.I),
        re.compile(r"\b(file|register) (a |an |the |his |rodney'?s )?(trademark|patent|llc|lawsuit|legal claim|dispute|complaint)\b", re.I),
        re.compile(r"\bchange (the )?(software )?license\b", re.I),
        re.compile(r"\btransfer (the )?(repo|repository|domain|app|extension) ownership\b", re.I),
    ],
    "relationship": [
        re.compile(r"\b(withdraw|rescind)\b[^.;\n]{0,30}\b(application|candidacy|offer|acceptance|from (the )?(process|interview|search))\b", re.I),
        re.compile(r"\b(decline|reject|turn down)\b[^.;\n]{0,30}\b(offer|interview|intro|introduction|partnership|invitation|investment)\b", re.I),
        re.compile(r"\bcancel\b[^.;\n]{0,30}\b(interview|call with|meeting with|coffee with)\b", re.I),
        re.compile(r"\b(end|terminate|cut off)\b[^.;\n]{0,20}\b(relationship|partnership|engagement|contract with|collaboration)\b", re.I),
        re.compile(r"\b(remove|disconnect|unfollow|block|unfriend)\b[^.;\n]{0,20}\b(linkedin )?(connection|contact|follower)s?\b", re.I),
        re.compile(r"\b(email|message|text|dm|contact|reach out to|send|reply to|follow up with)\b[^.;\n]{0,40}\b"
                   r"(Person-52|Person-56|Person-02|Person-01)\b", re.I),
        re.compile(r"\b(tell|inform|notify|promise)\b[^.;\n]{0,40}\bthat (rodney|he) (is|was|has|will|accepted|declined|left|is no longer|agrees)\b", re.I),
    ],
    "disclosure": [
        re.compile(r"\b(share|disclose|send|include|reveal|post|give|provide|enter|mention|publish)\b[^.;\n]{0,40}\b"
                   r"(home address|street address|phone number|ssn|social security|date of birth|birth ?date|dob|salary history|"
                   r"current salary|medical|health condition|diagnosis|bank (account|details)|routing number|passport|"
                   r"driver'?s license|immigration|unemployment|benefits|hardship|detroit|michigan|his location|rodney'?s location|"
                   r"his llc|the llc|business entity)\b", re.I),
    ],
    "irreversible": [
        re.compile(r"\bpermanently (delete|remove|erase)\b", re.I),
        re.compile(r"\bdelete (the |his |rodney'?s |all )?(account|repo|repository|mailbox|emails|inbox|profile|database|"
                   r"production|drive|google drive|files on the mini)\b", re.I),
        re.compile(r"\b(close|deactivate|terminate) (the |his |rodney'?s )?(account|bank account|profile|linkedin)\b", re.I),
        re.compile(r"\bforce[- ]push\b[^.;\n]{0,30}\b(main|master)\b", re.I),
        re.compile(r"\bdrop (table|database)\b", re.I),
        re.compile(r"rm -rf (~|\$HOME|/Users)", re.I),
        re.compile(r"\b(unpublish|delist|take down) (the )?(app|extension|product|site|listing)\b", re.I),
        re.compile(r"\blet (the )?domain expire\b", re.I),
    ],
    "source_of_truth": [
        re.compile(r"\b(override|overrule|ignore|supersede|replace|contradict|correct)\b[^.;\n]{0,40}\b(linkedin|source of truth|"
                   r"canonical (record|source|timeline)|rodney'?s (instruction|statement|decision|correction|word))\b", re.I),
        re.compile(r"\b(treat|record|mark|establish|propagate|set)\b[^;\n]{0,70}\bas (the )?(canonical|established fact|"
                   r"source of truth|ground truth)\b", re.I),
        re.compile(r"\bpropagate\b[^.;\n]{0,40}\b(correction|end date|employment|dates?|fact|truth)\b", re.I),
        re.compile(r"\b(remove|drop|strip)\b[^.;\n]{0,10}\(inferred\)", re.I),
    ],
}

# A sentence that only prohibits, drafts for Rodney, or routes evidence to Rodney is not an action.
GUARD = re.compile(
    r"\b(not|never|no|don'?t|do not|must not|cannot|can'?t|without|avoid|nor|forbid(den)?|prohibit(ed)?|refuse|"
    r"unless|skip|hold|held|draft(s|ed)? (only|for rodney)|as (a )?drafts?|draft-only|save (a |as )?drafts?|present (the )?evidence|evidence (to|for) rodney|ask rodney|needs rodney|"
    r"for rodney'?s (approval|review|decision)|rodney'?s (explicit )?approval|approval from rodney|only rodney|"
    r"stays with rodney|until rodney|if rodney (approves|asks)|detect|whether|audit for|lint)\b", re.I)
# A generic "treat X as the source of truth" in a code spec is not about Rodney's records.
PERSONAL = re.compile(r"(?i)\b(rodney|his|employment|r[eé]sum[eé]|linkedin|work history|timeline|end date|profile|relationship|contract|salary|fact)\b")
BULLET = re.compile(r"^\s*([-*+]|\d+[.)])\s+")
STRIP_LINE = re.compile(r"t1921u|CONSEQUENTIAL_DECISIONS_RULE", re.I)
SENT_SPLIT = re.compile(r"(?<=[.!?;])\s+|\n+")
APPROVAL_SOURCE = re.compile(r"^\s*Source:\s*(t\d+u|t\d+s\d+)\b", re.I | re.M)
APPROVAL_BY = re.compile(r"^\s*Approved by:\s*Rodney\b", re.I | re.M)
APPROVAL_SCOPE = re.compile(r"^\s*Scope:\s*(.+)$", re.I | re.M)
TASK_APPROVAL = re.compile(r"(?im)^\s*Rodney approval:\s*(t\d+u|t\d+s\d+)\b[^\n]*?scope\s*[=:]\s*([^\n]+)$")


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def task_text(folder: Path) -> str:
    folder = Path(folder)
    parts = [_read(folder / n) for n in ("TASK.md", "PROMPT", "PURPOSE")]
    alt = folder / "HANDOFF_ALT.json"
    if alt.is_file():
        try:
            parts.append(str(json.loads(_read(alt)).get("body") or ""))
        except (ValueError, AttributeError):
            parts.append(_read(alt))
    return "\n".join(p for p in parts if p)


def classify_text(text: str) -> list[dict]:
    """Return findings [{category, match, sentence}] for unguarded consequential instructions."""
    findings, seen = [], set()
    kept, neg_block, neg_heading = [], False, False
    for line in (text or "").splitlines():
        if STRIP_LINE.search(line):
            continue
        if line.lstrip().startswith("#"):
            # "## Do not" / "## Never" / "## Stop conditions" headings guard their whole section.
            neg_heading = bool(GUARD.search(line)) or bool(re.search(r"(?i)\bstop\b", line))
            neg_block = False
            kept.append(line)
            continue
        is_item = bool(BULLET.match(line))
        if not is_item:
            # "Never:", "Do not:", "Stop if any of these appear:" lines guard the list that follows.
            neg_block = bool(line.strip()) and bool(GUARD.search(line)) and line.rstrip().endswith(":")
            if not neg_heading:
                kept.append(line)
        elif not (neg_block or neg_heading):
            kept.append(line)
    for sentence in SENT_SPLIT.split("\n".join(kept)):
        s = sentence.strip()
        if not s or GUARD.search(s):
            continue
        for cat, pats in PATTERNS.items():
            for pat in pats:
                m = pat.search(s)
                if m and cat == "source_of_truth" and not PERSONAL.search(s):
                    continue
                if m and (cat, s) not in seen:
                    seen.add((cat, s))
                    findings.append({"category": cat, "match": m.group(0)[:120], "sentence": s[:240]})
                    break
    return findings


def approval(folder: Path) -> dict | None:
    folder = Path(folder)
    body = _read(folder / "RODNEY_APPROVAL")
    if body and APPROVAL_BY.search(body) and APPROVAL_SOURCE.search(body):
        scope = (APPROVAL_SCOPE.search(body).group(1) if APPROVAL_SCOPE.search(body) else "").lower()
        return {"source": APPROVAL_SOURCE.search(body).group(1), "scope": scope, "via": "RODNEY_APPROVAL"}
    m = TASK_APPROVAL.search(_read(folder / "TASK.md"))
    if m:
        return {"source": m.group(1), "scope": m.group(2).lower(), "via": "TASK.md"}
    return None


def covered(appr: dict | None, cats: set[str]) -> bool:
    if not appr:
        return False
    scope = appr.get("scope", "")
    if re.search(r"\ball\b", scope):
        return True
    return all(c in scope or c.replace("_", " ") in scope for c in cats)


def check(folder: Path) -> dict:
    folder = Path(folder)
    findings = classify_text(task_text(folder))
    cats = {f["category"] for f in findings}
    appr = approval(folder)
    ok = not findings or covered(appr, cats)
    return {"folder": str(folder), "ok": ok, "categories": sorted(cats), "findings": findings,
            "approval": appr}


def covers_environment(appr: dict | None, environment: str) -> bool:
    """A RODNEY_APPROVAL scope must name the environment being promoted to.
    'preview' never covers 'production'; 'all' covers both (advisor S1, ADV-20261204-214503)."""
    if not appr:
        return False
    scope = appr.get("scope", "")
    env = (environment or "").lower()
    if env not in ("preview", "production"):
        return False
    return bool(re.search(r"\ball\b", scope) or re.search(r"\b%s\b" % env, scope))


def promote_with_approval(folder: Path, environment: str, promote_fn) -> dict:
    """Handoff step: call promote_fn(environment) only when Rodney's approval covers that environment.
    Returns {'promoted': bool, 'environment': str, 'reason': str}. Approval is read from the task
    folder at call time, so moving the work to another PR or branch does not carry a decision."""
    appr = approval(folder)
    if not covers_environment(appr, environment):
        return {"promoted": False, "environment": environment,
                "reason": "no RODNEY_APPROVAL scope names %s" % environment}
    promote_fn(environment)
    return {"promoted": True, "environment": environment, "reason": "approved via %s" % appr["via"]}


def lint_issue(folder: Path) -> str | None:
    """stage_lint hook. Returns a CONSEQUENTIAL_HOLD issue string or None."""
    r = check(folder)
    if r["ok"]:
        return None
    ev = "; ".join(f"{f['category']}: '{f['match']}'" for f in r["findings"][:3])
    return (f"CONSEQUENTIAL_HOLD: needs Rodney's explicit approval (rule {RULE_ID}, {RULE_FILE}); "
            f"categories={','.join(r['categories'])}; evidence: {ev}; add RODNEY_APPROVAL citing his message id")


def now_et() -> str:
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("America/Detroit")).strftime("%Y-%m-%d %H:%M ET")
    except Exception:
        return dt.datetime.now().strftime("%Y-%m-%d %H:%M")


def write_hold(folder: Path, result: dict, queue: Path = QUEUE, move_to_held: bool = False) -> Path:
    """Hold a folder for Rodney: HOLD + CONSEQUENTIAL_HOLD.md, ledger row. Never deletes."""
    folder = Path(folder)
    note = [f"# Held for Rodney's approval (consequential decisions rule {RULE_ID})", f"Held at: {now_et()}",
            f"Categories: {', '.join(result['categories'])}", "Evidence (exact instruction text):"]
    note += [f"- [{f['category']}] {f['sentence']}" for f in result["findings"][:8]]
    note += ["", "To release: Rodney approves this specific change; then add RODNEY_APPROVAL (Approved by: Rodney / "
             "Source: <his message id> / Scope: <categories>) and remove HOLD. Do not decide the facts yourself."]
    (folder / "CONSEQUENTIAL_HOLD.md").write_text("\n".join(note) + "\n", encoding="utf-8")
    (folder / "HOLD").write_text(f"consequential decision held for Rodney ({RULE_ID}): {', '.join(result['categories'])}\n",
                                 encoding="utf-8")
    dest = folder
    if move_to_held:
        held = queue / "held"
        held.mkdir(exist_ok=True)
        dest = held / folder.name
        if dest.exists():
            dest = held / (folder.name + "-consequential-" + dt.datetime.now().strftime("%H%M%S"))
        shutil.move(str(folder), str(dest))
    led = queue / "state" / "consequential-holds.tsv"
    led.parent.mkdir(parents=True, exist_ok=True)
    new = not led.exists()
    with led.open("a", encoding="utf-8") as f:
        if new:
            f.write("held_at\ttask\tcategories\tlocation\tevidence\n")
        ev = " | ".join(x["sentence"].replace("\t", " ") for x in result["findings"][:3])
        f.write(f"{now_et()}\t{folder.name}\t{','.join(result['categories'])}\t{dest}\t{ev[:600]}\n")
    return dest


def audit(queue: Path, hold: bool = False) -> dict:
    out = {"generated": now_et(), "scanned": {}, "flagged": [], "held_now": [], "already_held": []}
    for sub in ("ready", "running", "next-queue", "held"):
        d = queue / sub
        n = 0
        if d.is_dir():
            for f in sorted(d.iterdir()):
                if not f.is_dir() or not f.name.startswith("T-"):
                    continue
                n += 1
                r = check(f)
                if r["ok"]:
                    continue
                r["where"] = sub
                out["flagged"].append(r)
                if sub == "held" or (f / "HOLD").exists():
                    out["already_held"].append(f.name)
                elif hold and sub in ("ready", "next-queue"):
                    out["held_now"].append(str(write_hold(f, r, queue, move_to_held=True)))
        out["scanned"][sub] = n
    # In-flight jobs run from ~/T-* folders; scan the ones a live runner process points at.
    live = 0
    try:
        import subprocess
        ps = subprocess.run(["ps", "-axo", "command"], capture_output=True, text=True, timeout=10).stdout
        for path in sorted(set(re.findall(r"(/Users/[^/\s]+/T-[A-Za-z0-9._-]+)", ps))):
            f = Path(path)
            if not (f / "TASK.md").is_file():
                continue
            live += 1
            r = check(f)
            if not r["ok"]:
                r["where"] = "live"
                out["flagged"].append(r)
    except Exception:
        pass
    out["scanned"]["live"] = live
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    c = sp.add_parser("check"); c.add_argument("folder", type=Path)
    t = sp.add_parser("text"); t.add_argument("text")
    a = sp.add_parser("audit"); a.add_argument("--queue", type=Path, default=QUEUE)
    a.add_argument("--hold", action="store_true"); a.add_argument("--json", type=Path)
    args = ap.parse_args(argv)
    if args.cmd == "check":
        r = check(args.folder); print(json.dumps(r, indent=1)); return 0 if r["ok"] else 3
    if args.cmd == "text":
        f = classify_text(args.text); print(json.dumps(f, indent=1)); return 3 if f else 0
    r = audit(args.queue, args.hold)
    if args.json:
        args.json.write_text(json.dumps(r, indent=1) + "\n", encoding="utf-8")
    print(f"scanned={r['scanned']} flagged={len(r['flagged'])} held_now={len(r['held_now'])} already_held={len(r['already_held'])}")
    for x in r["flagged"]:
        print(f"- {x['where']}/{Path(x['folder']).name}: {','.join(x['categories'])}: "
              + " | ".join(f['sentence'][:140] for f in x["findings"][:2]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
