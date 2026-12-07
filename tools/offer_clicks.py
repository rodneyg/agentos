#!/usr/bin/env python3
"""Export live Stripe Payment Link Checkout Sessions from the last seven days."""

import argparse
import csv
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


SESSIONS_URL = "https://api.stripe.com/v1/checkout/sessions"
COLUMNS = ("created_at_utc", "session_id", "payment_link", "client_reference_id",
           "status", "payment_status", "amount_total_minor", "currency")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def payment_link_sessions(api_key, now):
    query = {
        "created[gte]": int((now - timedelta(days=7)).timestamp()),
        "created[lte]": int(now.timestamp()),
        "limit": 100,
    }
    opener = build_opener(NoRedirect())
    while True:
        request = Request(
            f"{SESSIONS_URL}?{urlencode(query)}",
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            method="GET",
        )
        with opener.open(request, timeout=20) as response:
            page = json.load(response)
        sessions = page["data"]
        for session in sessions:
            if session["livemode"] and session.get("payment_link"):
                yield session
        if not page["has_more"]:
            return
        cursor = sessions[-1]["id"]
        if cursor == query.get("starting_after"):
            raise ValueError("Stripe pagination cursor repeated.")
        query["starting_after"] = cursor


def export_sessions(output, sessions):
    # Keep the last successful report if any page of the API request fails.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", dir=output.parent, encoding="utf-8", newline="", delete=False,
        ) as report:
            temporary = Path(report.name)
            writer = csv.writer(report, delimiter="\t", lineterminator="\n")
            writer.writerow(COLUMNS)
            for session in sessions:
                created = datetime.fromtimestamp(session["created"], timezone.utc)
                writer.writerow((
                    created.isoformat(timespec="seconds"), session["id"], session["payment_link"],
                    session.get("client_reference_id"), session["status"], session["payment_status"],
                    session.get("amount_total"), session.get("currency"),
                ))
        temporary.replace(output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("clicks-7d.tsv"),
                        help="TSV path (default: clicks-7d.tsv in the current directory)")
    args = parser.parse_args()
    key = os.environ.get("STRIPE_API_KEY") or os.environ.get("STRIPE_SECRET_KEY") or ""
    if not key.startswith(("rk_" + "live_", "sk_" + "live_")):
        print("Set STRIPE_API_KEY or STRIPE_SECRET_KEY to a live Stripe key with Checkout Sessions read access.",
              file=sys.stderr)
        return 1

    try:
        export_sessions(args.output, payment_link_sessions(key, datetime.now(timezone.utc)))
    except HTTPError as error:
        print(f"Stripe Checkout Sessions GET failed with HTTP {error.code}.", file=sys.stderr)
        return 1
    except URLError:
        print("Could not connect to the Stripe Checkout Sessions API.", file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, IndexError, KeyError):
        print("Could not read Checkout Sessions or write the TSV; any previous report was preserved.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
