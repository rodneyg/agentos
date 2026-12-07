#!/usr/bin/env python3
# Run: python3 ~/agent-queue/tools/refresh_jobs_export.py
# Supply GOOGLE_SHEETS_ACCESS_TOKEN with Sheets read access for the direct API.
# Run with connector data: python3 ~/agent-queue/tools/refresh_jobs_export.py --values-json PATH
# Use fresh, formatted Jobs!A:O values, or Jobs!A1:O<grid row count> for a bounded read.

import argparse
import csv
from datetime import datetime
import fcntl
import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


SHEET_ID = "EXAMPLE_DOC_ID_01"
RANGE = "Jobs!A:O"
HEADERS = ("Company", "Role", "URL", "Status", "Date", "Applied date",
           "Is application", "Confirmation")
ET = ZoneInfo("America/Detroit")


def fetch_jobs():
    token = os.environ.get("GOOGLE_SHEETS_ACCESS_TOKEN")
    if not token:
        raise ValueError("Set GOOGLE_SHEETS_ACCESS_TOKEN or pass --values-json")
    url = f"https://sheets.googleapis.com/v4/spreadsheets/{SHEET_ID}/values/{RANGE}"
    request = Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urlopen(request, timeout=30) as response:
            return json.load(response)
    except HTTPError as exc:
        raise ValueError(f"Sheets API returned HTTP {exc.code}") from None
    except (URLError, TimeoutError):
        raise ValueError("Could not reach the Sheets API") from None


def populated(rows):
    return [row for row in rows if any(cell.strip() for cell in row)]


def jobs_rows(payload):
    source_range = payload.get("range", "")
    match = re.fullmatch(r"(?:Jobs|'Jobs')!(?:A:O|A1:O([1-9][0-9]*))", source_range)
    if payload.get("majorDimension") != "ROWS" or not match:
        raise ValueError("Expected row-oriented Jobs!A:O values starting at row 1")

    values = payload.get("values") or [[]]
    last_row = match.group(1)
    if last_row and len(values) > int(last_row):
        raise ValueError("Jobs response has more rows than its stated range")

    header, *rows = values
    if any(header.count(name) != 1 for name in HEADERS):
        raise ValueError("Jobs response must contain each export header exactly once")

    columns = [header.index(name) for name in HEADERS]
    projected = populated([
        [str(row[i]) if i < len(row) and row[i] is not None else "" for i in columns]
        for row in rows
    ])
    if not projected:
        raise ValueError("Jobs response contains no populated rows")
    return projected


def previous_row_count(output_dir):
    exports = (p for p in output_dir.glob("jobs-all*.csv") if p.is_file())
    latest = max(exports, key=lambda p: (p.stat().st_mtime_ns, p.name), default=None)
    if latest is None:
        return 0
    with latest.open(encoding="utf-8-sig", newline="") as stream:
        header, *rows = csv.reader(stream, strict=True)
    required = HEADERS[:4]
    if any(name not in header for name in required):
        raise ValueError(f"Previous export lacks the preflight columns: {latest}")
    columns = [i for i, name in enumerate(header) if name in HEADERS]
    return len(populated([[row[i] for i in columns if i < len(row)] for row in rows]))


def publish(rows, output_dir, staging_dir):
    # Serialize count checks and publishing without altering earlier exports.
    lock = os.open(output_dir, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous_count = previous_row_count(output_dir)
        if len(rows) < previous_count:
            raise ValueError(f"Refusing {len(rows)} rows because the previous export has {previous_count}")

        with NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=staging_dir, prefix=".jobs-export-"
        ) as temporary:
            writer = csv.writer(temporary)
            writer.writerow(HEADERS)
            writer.writerows(rows)
            temporary.flush()
            os.fsync(temporary.fileno())

            timestamp = datetime.now(ET)
            path = output_dir / f"jobs-all-{timestamp:%Y%m%d-%H%M%S-%f}.csv"
            os.link(temporary.name, path)
        return path, timestamp, previous_count
    finally:
        os.close(lock)


def main():
    parser = argparse.ArgumentParser(description="Refresh the apply preflight Jobs CSV.")
    parser.add_argument("--values-json", type=Path, help="fresh Jobs tab values from the Sheets connector")
    parser.add_argument("--output-dir", type=Path, default=Path.home() / "agent-queue/verify")
    parser.add_argument("--staging-dir", type=Path, help="staging directory on the same filesystem")
    args = parser.parse_args()
    try:
        payload = json.loads(args.values_json.read_text()) if args.values_json else fetch_jobs()
        rows = jobs_rows(payload)
        path, timestamp, previous_count = publish(
            rows, args.output_dir, args.staging_dir or args.output_dir
        )
    except (ValueError, OSError, csv.Error) as exc:
        parser.exit(1, f"Jobs export failed: {exc}\n")
    print(f"{path}\t{len(rows)}\t{timestamp.isoformat(timespec='seconds')}\t{previous_count}")


if __name__ == "__main__":
    main()
