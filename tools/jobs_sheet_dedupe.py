#!/usr/bin/env python3
"""Report potential Jobs Sheet duplicates and application lock discrepancies."""

import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from pathlib import Path
import re
import sys
import unicodedata


# Keep aliases, normalization, and application statuses aligned with apply_guard.py.
ALIASES = {
    "zip co": "zip",
    "zip co limited": "zip",
    "fivetran dbt labs": "fivetran",
    "fivetran and dbt labs": "fivetran",
    "dbt labs": "fivetran",
}
CAP = 2
APPLIED = re.compile(
    r"^(?:applied|application (?:submitted|received)|submitted|confirmation received|"
    r"rejected|interview(?:ing|ed)?|recruiter reply|tech(?:nical)? assessment|"
    r"in review queue|offer(?: received| accepted| declined)?|hired)\b"
)
REPORT_COLUMNS = ("finding", "company", "role", "url", "source", "row_or_key", "detail")


def company_key(company):
    name = unicodedata.normalize("NFKC", company).casefold()
    name = " ".join(re.findall(r"[^\W_]+", name))
    name = re.sub(r" (?:inc|llc|ltd|corp)$", "", name)
    return ALIASES.get(name, name)


def url_key(url):
    # Match the posting and application URLs accepted by build_batch.jobs_seen.
    return re.sub(r"/(?:application|apply)$", "", url.strip().rstrip("/"))


@dataclass(frozen=True)
class Job:
    company: str
    role: str
    url: str
    status: str
    source: str
    row: str
    tab: str = "Jobs"

    @property
    def company_key(self):
        return company_key(self.company)

    @property
    def keys(self):
        company, role = self.company_key, company_key(self.role)
        url = url_key(self.url)
        keys = []
        if company and role:
            keys.append(("company and role", company, role))
        if url:
            keys.append(("URL", url))
        return keys

    @property
    def status_key(self):
        return " ".join(self.status.casefold().split())

    @property
    def location(self):
        return f"{self.source} [{self.tab} {self.row}]"


def newest_export(home):
    # Order candidate groups by mtime as in build_batch.jobs_seen.
    candidates = sorted((home / "agent-queue/verify").glob("jobs-all*.csv"))
    candidates += sorted(home.glob("jobs-*/jobs-all*.csv"))
    candidates = [path for path in candidates if path.is_file()]
    if not candidates:
        raise FileNotFoundError(f"no Jobs export under {home}/agent-queue/verify or {home}/jobs-*")
    return max(reversed(candidates), key=lambda path: path.stat().st_mtime)


def read_table(path, delimiter, schemas, allow_empty=False, allow_extra=False):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, delimiter=delimiter, strict=True)
        columns = [name.strip().casefold() for name in next(reader, [])]
        if not columns and allow_empty:
            return
        if len(set(columns)) != len(columns) or not any(schema <= set(columns) for schema in schemas):
            raise ValueError(f"{path}: unexpected header")
        for number, row in enumerate(reader, 2):
            if not row or not any(value.strip() for value in row):
                continue
            if len(row) < len(columns) or (len(row) > len(columns) and not allow_extra):
                raise ValueError(f"{path}:{reader.line_num}: unexpected number of fields")
            yield dict(zip(columns, (value.strip() for value in row))), number, row[len(columns):]


def read_export(path):
    schema = {"company", "role", "url", "status"}
    jobs = []
    for row, number, extra in read_table(path, ",", [schema], allow_extra=True):
        status = row["status"]
        # Historical Nov 17 export joined Sparq's submitted row to a proposal.
        if extra and company_key(row["company"]) == "sparq" and status.casefold() == "submitteddropbox":
            status = "Submitted"
        elif extra:
            raise ValueError(f"{path}: export row {number} has extra fields")
        sheet_row = row.get("row", row.get("row number", "")) or str(number)
        jobs.append(Job(row["company"], row["role"], row["url"], status, str(path), sheet_row))
    return jobs


def read_staged(path, exported_by_row):
    fields = {"task_id", "sheet", "tab", "row_or_key", "field", "value", "recorded_at_et"}
    legacy = {"spreadsheet_id", "tab", "row", "status", "applied_date", "note_to_append"}
    groups = {}
    for row, number, _ in read_table(path, "\t", [fields, legacy], allow_empty=True):
        tab = row["tab"]
        key = row.get("row_or_key", row.get("row", ""))
        if not tab or not key:
            raise ValueError(f"{path}: staged row {number} needs a tab and row key")
        if "field" in row and row["sheet"].casefold() != "jobs":
            continue
        group = groups.setdefault((tab, key), {})
        if "field" in row:
            group[row["field"].casefold()] = row["value"]
        else:
            group["status"] = row["status"]

    for (tab, key), fields in groups.items():
        company, role, url = (fields.get(field, "") for field in ("company", "role", "url"))
        existing = exported_by_row.get(key) if tab.casefold() == "jobs" and key.isdecimal() else None
        if existing and (
            (not company or company_key(company) == existing.company_key)
            and (not role or company_key(role) == company_key(existing.role))
            and (not url or url_key(url) == url_key(existing.url))
        ):
            # A plain full-sheet export starts with its header on sheet row 1.
            company = company or existing.company
            role = role or existing.role
            url = url or existing.url
        if key.casefold().startswith(("https://", "http://")):
            url = url or key
        yield Job(company, role, url, fields.get("status", ""), str(path), key, tab)


def cap_counts(jobs):
    # Count linked application identities once even when one copy lacks a URL.
    parents = []

    def root(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    indexes = {}
    companies = []
    for job in jobs:
        if not job.company_key or not APPLIED.match(job.status_key):
            continue
        index = len(parents)
        parents.append(index)
        companies.append(job.company_key)
        for key in job.keys:
            previous = indexes.setdefault((job.company_key, key), index)
            parents[root(previous)] = root(index)
    groups = defaultdict(set)
    for index, company in enumerate(companies):
        groups[company].add(root(index))
    return {company: len(roots) for company, roots in groups.items()}


def audit(staged, exported, locks):
    exported_by_key = {}
    for job in exported:
        for key in job.keys:
            exported_by_key.setdefault(key, job)

    staged_by_key = {}
    for job in staged:
        for index, kind in ((staged_by_key, "duplicate_staged"), (exported_by_key, "already_exported")):
            matches = [f"{key[0]} matches {index[key].location}" for key in job.keys if key in index]
            if matches:
                yield (kind, job.company, job.role, job.url, job.source, job.row, " | ".join(matches))
        for key in job.keys:
            staged_by_key.setdefault(key, job)
        if re.match(r"^applied\b", job.status_key) and job.company_key not in locks:
            detail = "no matching company lock" if job.company_key else "company unavailable for lock lookup"
            yield ("applied_without_lock", job.company, job.role, job.url, job.source, job.row, detail)

    all_jobs = exported + staged
    for company, count in sorted(cap_counts(all_jobs).items()):
        if count > CAP:
            yield ("over_company_cap", company, "", "", "", "", f"{count} distinct applications (cap {CAP})")

    represented = {job.company_key for job in all_jobs}
    for company in sorted(locks.keys() - represented):
        for lock in locks[company]:
            yield ("orphan_lock", company, "", "", str(lock), "", "no staged or exported company row")


def lock_names(directory):
    locks = defaultdict(list)
    for path in sorted(directory.iterdir()):
        if path.is_dir():
            locks[company_key(path.name)].append(path)
    return locks


def write_report(stream, findings):
    writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
    writer.writerow(REPORT_COLUMNS)
    writer.writerows(findings)


def self_test():
    exported = [Job("Zip Co Limited", "Engineer I", "https://example.test/1", "Submitted", "export", "2")]
    staged = [
        Job("Ｚｉｐ Inc.", "Engineer I", "https://example.test/1/apply/", "Applied", "a", "one"),
        Job("Zip", "Engineer II", "https://example.test/2", "Applied", "a", "two"),
        Job("Zip", "Engineer III", "https://example.test/3", "Applied", "b", "three"),
        Job("Zip", "Alternate title", "https://example.test/3/application", "Applied", "c", "four"),
        Job("Other", "Engineer", "", "Applied", "b", "five"),
    ]
    expected = Counter({
        "duplicate_staged": 1, "already_exported": 1, "applied_without_lock": 1,
        "over_company_cap": 1, "orphan_lock": 1,
    })
    actual = Counter(row[0] for row in audit(staged, exported, {"zip": ["zip-co"], "unused": ["unused"]}))
    if actual != expected or list(audit([], exported, {"zip": ["zip-co"]})):
        print(f"self-test failed: expected {expected}, got {actual}", file=sys.stderr)
        return 1
    print("self-test passed")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs="*", help="staged TSVs (default: ~/T-*/pending-jobs-update.tsv)")
    parser.add_argument("--export", type=Path, help="override newest Jobs export")
    parser.add_argument("--locks", type=Path, help="override apply-locks directory")
    parser.add_argument("--out", type=Path, help="write TSV to a file instead of stdout")
    parser.add_argument("--self-test", action="store_true", help="run built-in fixtures without reading the queue")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()

    home = Path.home()
    try:
        paths = args.paths or sorted(home.glob("T-*/pending-jobs-update.tsv"))
        paths = list(dict.fromkeys(path.expanduser().resolve() for path in paths))
        export = (args.export or newest_export(home)).expanduser()
        lock_directory = (args.locks or home / "agent-queue/apply-locks").expanduser()
        exported = read_export(export)
        exported_by_row = {job.row: job for job in exported}
        staged = [job for path in paths for job in read_staged(path, exported_by_row)]
        locks = lock_names(lock_directory)
        findings = list(audit(staged, exported, locks))
        if args.out:
            output = args.out.expanduser()
            if output.resolve() in {*paths, export.resolve()}:
                raise ValueError("report path overlaps an input file")
            with output.open("w", encoding="utf-8", newline="") as stream:
                write_report(stream, findings)
        else:
            write_report(sys.stdout, findings)
    except (OSError, ValueError, csv.Error) as exc:
        print(f"jobs_sheet_dedupe: {exc}", file=sys.stderr)
        return 2
    print(
        f"Scanned {len(paths)} staged files ({len(staged)} rows), {len(exported)} export rows "
        f"from {export}, and {sum(map(len, locks.values()))} lock directories. {len(findings)} findings.",
        file=sys.stderr,
    )
    return int(bool(findings))


if __name__ == "__main__":
    raise SystemExit(main())
