#!/usr/bin/env python3
"""Add a headless application handoff to the screen backlog."""
import argparse
import csv
import fcntl
from pathlib import Path
from urllib.parse import urlsplit

HEADER = ("company", "role", "url", "category", "reason", "tailored_pdf")
DEFAULT_BACKLOG = Path.home() / "agent-queue/handoffs/screen-apply-backlog-1120.tsv"
# t1140u (Nov 22 2026): rows that need a captcha, login, or a new job-site account go to Instinct
# (cloud browser, own vault). Prefer the agent browser; fall back to regular Chrome if that profile is blocked on authorized work.
INSTINCT_BACKLOG = Path.home() / "agent-queue/handoffs/instinct-apply-backlog.tsv"


def append_handoff(path, values):
    row = tuple(value.strip() for value in values)
    if len(row) != len(HEADER) or any(not value for value in row):
        raise ValueError("all six fields are required")
    if any(any(ord(char) < 32 or ord(char) == 127 for char in value) for value in values):
        raise ValueError("fields must be single-line text without control characters")
    url = urlsplit(row[2])
    if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None:
        raise ValueError("url must be a public HTTP(S) application link")

    # Deduplicate while holding the same lock used for the append. Preserve the
    # first handoff even if another worker reports a different reason later.
    key = (row[0].casefold(), row[1].casefold(), row[2])
    with path.open("a+", encoding="utf-8", newline="") as backlog:
        fcntl.flock(backlog, fcntl.LOCK_EX)
        backlog.seek(0)
        reader = csv.reader(backlog, delimiter="\t")
        header = next(reader, None)
        if header is not None and tuple(header) != HEADER:
            raise ValueError("backlog header does not match the expected schema")

        for existing in reader:
            if len(existing) == len(HEADER):
                existing_key = (existing[0].strip().casefold(), existing[1].strip().casefold(), existing[2].strip())
                if existing_key == key:
                    return False

        backlog.seek(0)
        existing_text = backlog.read()
        if not existing_text:
            backlog.write("\t".join(HEADER) + "\n")
        elif not existing_text.endswith(("\n", "\r")):
            backlog.write("\n")
        writer = csv.writer(backlog, delimiter="\t", lineterminator="\n")
        writer.writerow(row)
        # Closing flushes the write before the file descriptor releases flock.
    return True


def main():
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "instinct":
        # screen_backlog.py instinct <company> <role> <url> <reason> [--backlog PATH]
        p = argparse.ArgumentParser(description="Queue one application for the next Instinct handoff.")
        p.add_argument("mode"); p.add_argument("company"); p.add_argument("role"); p.add_argument("url"); p.add_argument("reason")
        p.add_argument("--backlog", type=Path, default=INSTINCT_BACKLOG)
        a = p.parse_args()
        try:
            appended = append_handoff(a.backlog, (a.company, a.role, a.url, "instinct", a.reason, "-"))
        except (OSError, ValueError, csv.Error) as exc:
            p.exit(1, f"instinct backlog: {exc}\n")
        print("appended" if appended else "already queued")
        return
    parser = argparse.ArgumentParser(description=__doc__)
    for field in HEADER:
        parser.add_argument(field)
    parser.add_argument("--backlog", type=Path, default=DEFAULT_BACKLOG)
    args = parser.parse_args()
    try:
        appended = append_handoff(args.backlog, tuple(getattr(args, field) for field in HEADER))
    except (OSError, ValueError, csv.Error) as exc:
        parser.exit(1, f"screen backlog: {exc}\n")
    print("appended" if appended else "already queued")


if __name__ == "__main__":
    main()
