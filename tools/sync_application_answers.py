#!/usr/bin/env python3
"""Generate docs/application-answers.tsv from the Mini answer files.

Authoritative records:
  ~/agent-queue/application_answers.md (standing answers and later overrides)
  ~/agent-queue/candidate/application_answers.md (contact details and extended answers)

The Jobs Sheet Application Answers tab is a generated view of this TSV.
This script never deletes a question that exists only on a prior sheet
export; pass --sheet-tsv to merge those in.

  python3 tools/sync_application_answers.py
  python3 tools/sync_application_answers.py --sheet-tsv PATH --import-unique-into-md
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import re
import sys
from pathlib import Path

QUEUE = Path.home() / "agent-queue"
STANDING = QUEUE / "application_answers.md"
CANDIDATE = QUEUE / "candidate" / "application_answers.md"
OUT = QUEUE / "docs" / "application-answers.tsv"
HEADER = ["Question", "Answer", "Source file", "Section", "Date"]

BULLET_RE = re.compile(r"^-\s+(.*)$")
DATE_RE = re.compile(r"(Nov\s+\d{1,2}(?:\s+\d{4})?|\d{4}-\d{2}-\d{2}|t\d+u)", re.I)


def _split_qa(text: str) -> tuple[str, str]:
    # "Question: Answer" or "Question - Answer" after the first colon
    if ":" in text:
        q, a = text.split(":", 1)
        return q.strip(), a.strip()
    return text.strip(), ""


def parse_md(path: Path, source: str) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    section = ""
    date = ""
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s.startswith("#"):
            section = s.lstrip("#").strip()
            found = DATE_RE.findall(section)
            date = found[-1] if found else date
            continue
        m = BULLET_RE.match(s)
        if not m:
            continue
        q, a = _split_qa(m.group(1).strip())
        if not q:
            continue
        rows.append({"Question": q, "Answer": a, "Source file": source, "Section": section, "Date": date})
    return rows


def parse_sheet_tsv(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8", newline="") as f:
        sample = f.read(4096)
        f.seek(0)
        dialect = csv.excel_tab if sample.count("\t") >= sample.count(",") else csv.excel
        reader = csv.DictReader(f, dialect=dialect)
        for r in reader:
            q = (r.get("Question") or r.get("question") or "").strip()
            if not q:
                continue
            rows.append({
                "Question": q,
                "Answer": (r.get("Answer") or r.get("answer") or "").strip(),
                "Source file": "Application Answers tab (imported)",
                "Section": (r.get("Used for") or r.get("Used For") or "").strip(),
                "Date": (r.get("Date") or "").strip(),
            })
    return rows


def _norm(q: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", q.lower()).strip()


def merge(primary: list[dict], extra: list[dict]) -> list[dict]:
    """Primary wins on the same normalized question. Extra-only rows are kept."""
    out = []
    seen = set()
    for r in primary:
        key = _norm(r["Question"])
        if key in seen:
            # later primary row overrides earlier one
            out = [x for x in out if _norm(x["Question"]) != key]
        seen.add(key)
        out.append(r)
    for r in extra:
        key = _norm(r["Question"])
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


def write_tsv(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEADER, delimiter="\t", lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in HEADER})
    tmp.replace(path)


def unique_md_block(rows: list[dict]) -> str:
    lines = [
        "",
        "## Imported from the Application Answers tab (Nov 20 2026 9:50 PM ET)",
        "Sheet-only questions that were not already in the Mini answer files. The Mini markdown stays the source of truth; the tab is regenerated from this file and candidate/application_answers.md.",
        "",
    ]
    for r in rows:
        q = r["Question"].replace("\n", " ")
        a = r["Answer"].replace("\n", " ")
        date = r.get("Date") or ""
        used = r.get("Section") or ""
        suffix = " ".join(x for x in [used, date] if x)
        if suffix:
            lines.append(f"- {q}: {a} ({suffix})")
        else:
            lines.append(f"- {q}: {a}")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", type=Path, default=QUEUE)
    ap.add_argument("--sheet-tsv", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--import-unique-into-md", action="store_true")
    args = ap.parse_args(argv)
    queue = args.queue
    standing = queue / "application_answers.md"
    candidate = queue / "candidate" / "application_answers.md"
    out = args.out or (queue / "docs" / "application-answers.tsv")
    # Candidate first (contact defaults), then standing file (later Rodney rules win).
    primary = parse_md(candidate, "candidate/application_answers.md") + parse_md(standing, "application_answers.md")
    extra = parse_sheet_tsv(args.sheet_tsv) if args.sheet_tsv else []
    merged = merge(primary, extra)
    write_tsv(merged, out)
    unique = []
    if extra:
        primary_keys = {_norm(r["Question"]) for r in primary}
        unique = [r for r in extra if _norm(r["Question"]) not in primary_keys]
    if args.import_unique_into_md and unique:
        marker = "## Imported from the Application Answers tab"
        text = standing.read_text(encoding="utf-8")
        if marker not in text:
            bak = standing.with_suffix(".md.bak-20261120-2150-answers-import")
            if not bak.exists():
                bak.write_text(text)
            standing.write_text(text.rstrip() + unique_md_block(unique))
    print(f"wrote {out} rows={len(merged)} sheet_unique={len(unique)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
