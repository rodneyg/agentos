#!/usr/bin/env python3
"""Fail if a resume file contains em/en dashes or banned AI-sounding language.

Usage: resume_lint.py <file> [file ...]

Employment integrity (Dec 2 2026, resume incident): also fails a resume whose own dated roles leave
a gap of more than GAP_MAX_MONTHS months, and, once ~/agent-queue/candidate/employment-history.json
exists (locked by Rodney, never invented), fails any role whose dates differ from it. File format:
{"roles":[{"match":"Safe","start":"May 2020","end":"Nov 2025"}, ...]}  (end may be "Present").
Accepts .md, .txt, .docx, .pdf. Exit 0 if clean, 1 if findings, 2 on read error.
"""
from __future__ import annotations

import re
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

BANNED_PHRASES = [
    "proven track record",
    "cutting-edge",
    "fast-paced",
    "results-driven",
    "scalable solutions",
    "driven by",
    "adept at",
]

BANNED_WORDS = [
    "leverage",
    "leveraged",
    "leveraging",
    "spearheaded",
    "spearhead",
    "robust",
    "seamless",
    "seamlessly",
    "passionate",
    "dynamic",
    "synergy",
    "delve",
    "delved",
    "delving",
    "innovative",
    "utilize",
    "utilized",
    "utilizing",
    "utilized",
    "orchestrated",
    "orchestrating",
    "transformative",
    "impactful",
    "furthermore",
    "moreover",
    "nestled",
    "embarked",
    "realm",
    "landscape",
    "unlock",
    "unlocking",
    "elevate",
    "elevating",
    "holistic",
    "meticulously",
    "groundbreaking",
]

DASHES = {
    "\u2012": "figure dash",
    "\u2013": "en dash",
    "\u2014": "em dash",
    "\u2015": "horizontal bar",
}

ENTITIES = {
    "&mdash;": "em dash",
    "&ndash;": "en dash",
    "&#8212;": "em dash",
    "&#8211;": "en dash",
    "&#x2014;": "em dash",
    "&#x2013;": "en dash",
}


def extract_text(path: Path) -> str:
    suffix = path.suffix.lower()
    data = path.read_bytes()
    if suffix in {".md", ".txt"}:
        return data.decode("utf-8", "replace")
    if suffix == ".docx":
        return extract_docx(path)
    if suffix == ".pdf":
        return extract_pdf(path)
    raise ValueError(f"unsupported file type: {suffix or '(no extension)'}")


def extract_docx(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        xml = zf.read("word/document.xml")
    root = ET.fromstring(xml)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    parts = []
    for node in root.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"):
        if node.text:
            parts.append(node.text)
        if node.tail:
            parts.append(node.tail)
    # Fallback if namespace search missed text.
    if not parts:
        parts = [t for t in root.itertext()]
    return "\n".join(parts)


def _add_pdf_venv():
    venv = Path.home() / "jobs-variants-1116/.venv/lib"
    if not venv.exists():
        return
    for site in venv.glob("python*/site-packages"):
        s = str(site)
        if s not in sys.path:
            sys.path.append(s)


def extract_pdf(path: Path) -> str:
    errors = []
    _add_pdf_venv()
    try:
        import pymupdf

        doc = pymupdf.open(path)
        try:
            return "\n".join(page.get_text() for page in doc)
        finally:
            doc.close()
    except Exception as e:
        errors.append(f"pymupdf: {e}")
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception as e:
        errors.append(f"pypdf: {e}")
    raise RuntimeError("could not extract PDF text (" + "; ".join(errors) + ")")


def line_for(text: str, index: int) -> tuple[int, str]:
    start = text.rfind("\n", 0, index) + 1
    end = text.find("\n", index)
    if end < 0:
        end = len(text)
    line_no = text.count("\n", 0, start) + 1
    return line_no, text[start:end].strip()


def lint(text: str) -> list[str]:
    findings = []
    for ch, name in DASHES.items():
        start = 0
        while True:
            i = text.find(ch, start)
            if i < 0:
                break
            line_no, line = line_for(text, i)
            findings.append(f"L{line_no}: {name} (U+{ord(ch):04X}) in: {line}")
            start = i + 1
    lower = text.lower()
    for ent, name in ENTITIES.items():
        start = 0
        while True:
            i = lower.find(ent, start)
            if i < 0:
                break
            line_no, line = line_for(text, i)
            findings.append(f"L{line_no}: {name} entity ({ent}) in: {line}")
            start = i + len(ent)
    for phrase in BANNED_PHRASES:
        start = 0
        while True:
            i = lower.find(phrase, start)
            if i < 0:
                break
            line_no, line = line_for(text, i)
            findings.append(f"L{line_no}: banned phrase '{phrase}' in: {line}")
            start = i + 1
    for word in BANNED_WORDS:
        for m in re.finditer(r"\b" + re.escape(word) + r"\b", lower):
            line_no, line = line_for(text, m.start())
            findings.append(f"L{line_no}: banned word '{word}' in: {line}")
    return findings


GAP_MAX_MONTHS = 3
EMPLOYMENT_FILE = Path.home() / "agent-queue/candidate/employment-history.json"
_MON = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_RANGE = re.compile(
    r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? ?(\d{4})\s*(?:-|to)\s*"
    r"(?:(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? ?(\d{4})|(Present))",
    re.I,
)


def _ym(mon: str, year: str) -> int:
    return int(year) * 12 + _MON[mon[:3].lower()]


def _fmt(ym: int) -> str:
    names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    return f"{names[(ym - 1) % 12]} {(ym - 1) // 12}"


def parse_ranges(text: str) -> list[dict]:
    """Dated ranges as dicts with start/end month index, line number, nearby text and the range text."""
    import datetime as _dt

    now = _dt.date.today()
    lines = text.split("\n")
    out = []
    for i, line in enumerate(lines):
        for m in _RANGE.finditer(line):
            start = _ym(m.group(1), m.group(2))
            end = now.year * 12 + now.month if m.group(5) else _ym(m.group(3), m.group(4))
            rest = (line[:m.start()] + " " + line[m.end():]).strip(" |-")
            if not re.search(r"[A-Za-z]", rest):  # date-only line: the role header is the line above
                ctx = lines[i - 1].strip() if i else ""
            elif "|" in rest:
                ctx = rest
            else:  # "TITLE  dates" then "Company  location" on the next line
                ctx = rest + " " + (lines[i + 1].strip() if i + 1 < len(lines) else "")
            out.append({
                "start": start, "end": end, "line": i + 1, "ctx": ctx, "text": m.group(0),
                "start_txt": f"{m.group(1)[:3].title()} {m.group(2)}",
                "end_txt": "Present" if m.group(5) else f"{m.group(3)[:3].title()} {m.group(4)}",
            })
    return out


def employment_findings(text: str) -> list[str]:
    ranges = parse_ranges(text)
    if len(ranges) < 3:  # not a resume (proposal, letter, etc.)
        return []
    findings = []
    locked = []
    if EMPLOYMENT_FILE.is_file():
        try:
            import json as _json

            locked = _json.loads(EMPLOYMENT_FILE.read_text()).get("roles", [])
        except Exception as e:  # an unreadable lock file must stop distribution, not pass silently
            return [f"EMPLOYMENT HISTORY FILE unreadable ({EMPLOYMENT_FILE}): {e}"]
    # Months with no role in the locked LinkedIn history are real gaps; a resume may show them.
    locked_covered = set()
    for role in locked:
        try:
            s_ = _ym(role["start"][:3], role["start"][-4:])
            e_ = _ym(role["end"][:3], role["end"][-4:]) if role["end"].lower() != "present" else 10**6
        except Exception:
            continue
        locked_covered.update(range(s_, min(e_, s_ + 1200) + 1))
    ordered = sorted(ranges, key=lambda r: (r["start"], r["end"]))
    covered_to = ordered[0]["end"]
    for r in ordered[1:]:
        gap = r["start"] - covered_to - 1
        if gap > GAP_MAX_MONTHS:
            months = range(covered_to + 1, r["start"])
            if not (locked_covered and not any(m in locked_covered for m in months)):
                findings.append(
                    f"EMPLOYMENT GAP: {gap} months with no role between {_fmt(covered_to)} and {_fmt(r['start'])} "
                    f"(L{r['line']}: {r['text']}). Resume must match candidate/employment-history.json; do not submit."
                )
        covered_to = max(covered_to, r["end"])
    for role in locked:
        key = role["match"].lower()
        hit = [r for r in ranges if re.search(r"(^|[^a-z])" + re.escape(key) + r"([^a-z]|$)", r["ctx"].lower())]
        if not hit:
            continue  # a tailored resume may drop a role; the gap rule above covers omissions
        if not any(r["start_txt"].lower() == role["start"][:3].lower() + role["start"][3:].lower()
                   and r["end_txt"].lower() == role["end"].lower() for r in hit):
            got = "; ".join(r["text"] for r in hit)
            findings.append(
                f"EMPLOYMENT DATES differ from employment-history.json for {role['match']}: "
                f"resume has {got}, locked {role['start']} - {role['end']}"
            )
    return findings

def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: resume_lint.py <file> [file ...]", file=sys.stderr)
        return 2
    any_findings = False
    status = 0
    for raw in argv[1:]:
        path = Path(raw).expanduser()
        if not path.is_file():
            print(f"ERROR: not a file: {path}", file=sys.stderr)
            status = 2
            continue
        try:
            text = extract_text(path)
        except Exception as e:
            print(f"ERROR: {path}: {e}", file=sys.stderr)
            status = 2
            continue
        findings = lint(text) + employment_findings(text)
        if findings:
            any_findings = True
            print(f"FAIL {path} ({len(findings)} finding(s))")
            for item in findings:
                print(f"  {item}")
        else:
            print(f"PASS {path}")
    if status == 2:
        return 2
    return 1 if any_findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
