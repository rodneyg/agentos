#!/usr/bin/env python3
"""Keep known-good/CHANGES.tsv as UTF-8 text. A gzip/tarball was once appended mid-line."""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

MAX_FIELD = 2000
TS_RE = re.compile(r"^20\d{2}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ET$")
GZIP_MAGIC = b"\x1f\x8b"


def field_ok(value: str | bytes) -> bool:
    if isinstance(value, str):
        raw = value.encode("utf-8", "surrogateescape")
    else:
        raw = value
    if len(raw) > MAX_FIELD:
        return False
    if b"\x00" in raw or GZIP_MAGIC in raw:
        return False
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        return False
    # Reject other control bytes (allow tab is not needed inside a field; allow newline? no)
    if any(b < 9 or (13 < b < 32) or b == 0x7F for b in raw):
        return False
    return True


def fields_ok(fields) -> bool:
    return all(field_ok(f) for f in fields)


def sanitize_field(value: str) -> str:
    raw = value.encode("utf-8", "surrogateescape")
    if GZIP_MAGIC in raw or b"\x00" in raw:
        return "corrupt-field-dropped"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return "non-utf8-field-dropped"
    text = "".join(ch if (ch >= " " or ch in "\t") and ch != "\x7f" else " " for ch in text)
    text = text.replace("\t", " ").replace("\n", " ").replace("\r", " ").strip()
    if len(text) > MAX_FIELD:
        text = text[: MAX_FIELD - 10] + "...truncated"
    return text or "empty-field"


def recover_lines(data: bytes) -> list[str]:
    """Extract unique valid CHANGES.tsv rows from a possibly concatenated file."""
    cleaned = bytearray()
    for b in data:
        if 32 <= b <= 126 or b in (9, 10, 13):
            cleaned.append(10 if b == 13 else b)
        elif cleaned and cleaned[-1] != 10:
            cleaned.append(10)
    rows = []
    seen = set()
    for line in cleaned.decode("ascii", "ignore").splitlines():
        if not line.startswith("20"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        parts = parts[:7]
        if not TS_RE.match(parts[0]):
            continue
        if any(len(f) > MAX_FIELD or not field_ok(f) for f in parts):
            continue
        key = "\t".join(parts)
        if key in seen:
            continue
        seen.add(key)
        rows.append(key)
    return rows


def recover_file(src: Path, dest: Path | None = None) -> list[str]:
    rows = recover_lines(src.read_bytes())
    if dest is not None:
        dest.write_text("\n".join(rows) + ("\n" if rows else ""), encoding="utf-8")
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", nargs="*", default=None, help="exit 0 if every field is loggable")
    ap.add_argument("--append-safe", nargs="*", default=None, metavar="ARG",
                    help="PATH TS F1 F2 F3 F4 F5 F6: append a sanitized row")
    ap.add_argument("--recover", nargs=2, metavar=("SRC", "DEST"))
    args = ap.parse_args(argv)
    if args.check is not None:
        return 0 if fields_ok(args.check) else 1
    if args.append_safe is not None:
        if len(args.append_safe) < 2:
            return 2
        path = Path(args.append_safe[0])
        fields = [sanitize_field(x) for x in args.append_safe[1:]]
        while len(fields) < 7:
            fields.append("")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write("\t".join(fields[:7]) + "\n")
        return 0
    if args.recover:
        n = len(recover_file(Path(args.recover[0]), Path(args.recover[1])))
        print(f"recovered {n} rows")
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
