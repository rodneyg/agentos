#!/usr/bin/env python3
"""Collect seven-day production Web Analytics using the signed-in Vercel CLI."""

import argparse
import csv
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import subprocess
import tempfile

QUEUE = Path(__file__).resolve().parent.parent
WINDOW_DAYS = 7
METRIC = "vercel.analytics.page_view.count"
TOTAL = "vercel_analytics_page_view_count"
PRODUCT_ROWS = {
    "safedose": "safedose",
    "screenhawk": "screenhawk",
    "templetoss": "templetoss",
    "seenclearly": "seenclearly",
    "reddit-analytics": "reddit-analytics",
    "phantom": "phantom-audio-lab",
}


class MetricsError(Exception):
    """A fixed diagnostic safe to share without CLI response data."""


def projects(queue):
    with (queue / "products.tsv").open(encoding="utf-8", newline="") as handle:
        rows = {row["key"]: row for row in csv.DictReader(handle, delimiter="\t")}
    return {key: (rows.get(row_key, {}).get("vercel") or "").strip()
            for key, row_key in PRODUCT_ROWS.items()}


def parse_total(payload, field):
    if not isinstance(payload, dict) or not isinstance(payload.get("summary"), list):
        raise MetricsError("invalid Vercel metrics summary")
    summary = payload["summary"]
    if not summary:
        return None
    if len(summary) != 1 or not isinstance(summary[0], dict):
        raise MetricsError("expected one ungrouped Vercel metrics total")
    value = summary[0].get(field)
    if type(value) is not int or value < 0:
        raise MetricsError("invalid Vercel metrics count")
    return value


def metric_total(project, aggregation, field, now, cwd):
    cmd = [
        "vercel", "metrics", METRIC, "--project", project, "--environment",
        "production", "--since", (now - dt.timedelta(days=WINDOW_DAYS)).isoformat(),
        "--until", now.isoformat(), "--aggregation", aggregation, "--json",
        "--non-interactive",
    ]
    try:
        result = subprocess.run(
            cmd, cwd=cwd, env={**os.environ, "VERCEL_TELEMETRY_DISABLED": "1"},
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=25,
        )
    except subprocess.TimeoutExpired:
        raise MetricsError("Vercel metrics timed out") from None
    except (OSError, UnicodeError):
        raise MetricsError("could not read Vercel CLI output") from None
    if result.returncode:
        # CLI diagnostics can contain credentials. Emit only fixed descriptions.
        diagnostic = (result.stderr + result.stdout).lower()
        if any(marker in diagnostic for marker in (
            "analytics is not enabled", "analytics is disabled",
            "analytics not enabled", "analytics_not_enabled", "analytics_disabled",
        )):
            return None
        if any(marker in diagnostic for marker in ("401", "unauthorized", "vercel login", "not authenticated")):
            raise MetricsError("Vercel CLI authentication rejected") from None
        raise MetricsError(f"Vercel metrics failed (exit {result.returncode})")
    try:
        payload = json.loads(result.stdout)
    except ValueError:
        raise MetricsError("Vercel metrics returned invalid JSON") from None
    return parse_total(payload, field)


def collect(project, now, cwd):
    pageviews = metric_total(project, "count", f"{TOTAL}_count", now, cwd)
    if pageviews is None:
        return None
    visitors = metric_total(project, "unique/visitorId", f"{TOTAL}_unique_visitorId", now, cwd)
    if visitors is None:
        return None
    return {
        "as_of": now.isoformat(),
        "source": "Vercel Web Analytics (production)",
        "visitors": visitors,
        "installs": None,
        "active_users": visitors,
        "window_days": WINDOW_DAYS,
        "notes": "Active users counts distinct Web Analytics visitors. Installs are unavailable.",
        "pageviews": pageviews,
    }


def write_snapshot(path, snapshot):
    # Lock the stable directory inode across replacements, without a sidecar.
    directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory_fd, fcntl.LOCK_EX)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.",
            delete=False,
        ) as handle:
            temp = Path(handle.name)
            try:
                json.dump(snapshot, handle, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
    finally:
        os.close(directory_fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--product", choices=PRODUCT_ROWS)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return subprocess.call([
            os.sys.executable, "-B", str(Path(__file__).with_name("test_collect_vercel_usage.py"))
        ])

    targets = projects(QUEUE)
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    failed = False
    for key in (args.product,) if args.product else PRODUCT_ROWS:
        project = targets[key]
        if not project:
            print(f"{key}\tskip\tno Vercel project configured")
            continue
        try:
            snapshot = collect(project, now, Path.cwd())
            if snapshot is None:
                print(f"{key}\tskip\tno production analytics totals or analytics disabled")
                continue
            if not args.dry_run:
                write_snapshot(QUEUE / "funnels" / "inputs" / f"usage_{key}.json", snapshot)
            print(f"{key}\t{'dry-run' if args.dry_run else 'written'}\t{json.dumps(snapshot)}")
        except MetricsError as exc:
            print(f"{key}\terror\t{exc}")
            failed = True
        except OSError:
            print(f"{key}\terror\tcould not write snapshot")
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
