#!/usr/bin/python3
"""Verify offer landing-page CTAs without creating Stripe Checkout Sessions.

Loading a Payment Link URL (buy.stripe.com or checkout.stripe.com) creates a
live Checkout Session. That is what filled the unpaid session list used in
overnight reports. This tool only GETs our landing pages, then compares the
advertised price and the href slug to a catalog of known live Payment Links.
It refuses to request Stripe checkout hosts, including HEAD.
"""
from __future__ import annotations

import argparse
import re
import sys
from html.parser import HTMLParser
from typing import Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

STRIPE_CHECKOUT_HOSTS = frozenset({"buy.stripe.com", "checkout.stripe.com"})

# Live Payment Link slugs, amounts, and product names as read from the Stripe
# API on 2026-11-23 (America/Detroit). Do not request these URLs to confirm
# them; use the Stripe API or this catalog.
PAYMENT_LINKS = {
    "aFaeVd0RMbtA3rgaGI0gw04": {
        "plink": "plink_1UcbJ5Ht9IYnE5IoYF5qK9Eu",
        "amount_cents": 29900,
        "product": "AI-code review for vibe-coded apps",
        "active": True,
    },
    "fZufZh43YbtA9PE7uw0gw08": {
        "plink": "plink_1UdLRIHt9IYnE5IobMQ9iomF",
        "amount_cents": 9900,
        "product": "iOS hire check: live Swift interview of your candidate",
        "active": True,
    },
    "aFa14ndEy1T01j8g120gw07": {
        "plink": "plink_1UdLREHt9IYnE5IoOVuRQIo0",
        "amount_cents": 14900,
        "product": "Mac Mini agent setup: 90-minute remote session with Rodney",
        "active": True,
    },
    "eVqaEXgQK4189PE4ik0gw02": {
        "plink": "plink_1UcFRQHt9IYnE5IoBq6tpUUm",
        "amount_cents": 2900,
        "product": "AI demo office hours: 30-minute call with Rodney",
        "active": True,
    },
    "14A8wP582fJQge27uw0gw03": {
        "plink": "plink_1UcR9MHt9IYnE5IoQgdVgZRq",
        "amount_cents": 2900,
        "product": "AI demo office hours: 30-minute call with Rodney",
        "active": True,
    },
    "3cI9ATcAugNU2nc4ik0gw09": {
        "plink": "plink_1UdzdRHt9IYnE5Io3NkVFsTX",
        "amount_cents": 14900,
        "product": "Inbox Fix: SPF, DKIM, and DMARC setup",
        "active": True,
    },
    "8x2eVddEycxEaTIeWY0gw0a": {
        "plink": "plink_1UdzdUHt9IYnE5IotPOncUKZ",
        "amount_cents": 29900,
        "product": "One n8n workflow, built and handed off",
        "active": True,
    },
}

# Landing pages that currently sell through Payment Links.
PAGES = (
    {
        "id": "ai-code-review",
        "url": "https://ai-code-review-offer.vercel.app/",
        "slug": "aFaeVd0RMbtA3rgaGI0gw04",
        "amount_cents": 29900,
        "crefs": frozenset({"index_hero", "index_footer"}),
        "min_ctas": 2,
    },
    {
        "id": "supabase-rls",
        "url": "https://ai-code-review-offer.vercel.app/supabase-rls",
        "slug": "aFaeVd0RMbtA3rgaGI0gw04",
        "amount_cents": 29900,
        "crefs": frozenset({"supabase-rls_primary"}),
        "min_ctas": 1,
        "notes": (
            "Landing title is Supabase RLS review, but the Payment Link "
            "product name is the general $299 AI-code review SKU."
        ),
    },
    {
        "id": "ios-hire-check",
        "url": "https://ai-code-review-offer.vercel.app/ios-hire-check",
        "slug": "fZufZh43YbtA9PE7uw0gw08",
        "amount_cents": 9900,
        "crefs": frozenset({"ios-hire-check_primary"}),
        "min_ctas": 1,
    },
    {
        "id": "mac-mini-agent",
        "url": "https://ai-code-review-offer.vercel.app/mac-mini-agent",
        "slug": "aFa14ndEy1T01j8g120gw07",
        "amount_cents": 14900,
        "crefs": frozenset({"mac-mini-agent_primary"}),
        "min_ctas": 1,
    },
    {
        "id": "offer-pages-code-review",
        "url": "https://rodneyg.github.io/offer-pages/code-review/",
        "slug": "aFaeVd0RMbtA3rgaGI0gw04",
        "amount_cents": 29900,
        "crefs": frozenset({"index_hero", "index_footer"}),
        "min_ctas": 2,
    },
    {
        "id": "inbox-fix",
        "url": "https://rodneyg.github.io/offer-pages/inbox-fix/",
        "slug": "3cI9ATcAugNU2nc4ik0gw09",
        "amount_cents": 14900,
        "crefs": frozenset(),
        "min_ctas": 2,
    },
    {
        "id": "n8n-workflow",
        "url": "https://rodneyg.github.io/offer-pages/n8n/",
        "slug": "8x2eVddEycxEaTIeWY0gw0a",
        "amount_cents": 29900,
        "crefs": frozenset(),
        "min_ctas": 2,
    },
)

PRICE_RE = re.compile(r"\$\s*([0-9][0-9,]*(?:\.[0-9]{2})?)")


class _HrefParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._capture: list[str] | None = None
        self.links: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        href = ""
        for key, value in attrs:
            if key.lower() == "href" and value:
                href = value.strip()
                break
        if href:
            self._capture = [href, ""]

    def handle_data(self, data: str) -> None:
        if self._capture is not None:
            self._capture[1] += data

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._capture is not None:
            href, text = self._capture
            self.links.append((href, re.sub(r"\s+", " ", text).strip()))
            self._capture = None


def is_stripe_checkout_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host in STRIPE_CHECKOUT_HOSTS


def payment_link_slug(url: str) -> str | None:
    if not is_stripe_checkout_url(url):
        return None
    path = urlparse(url).path.strip("/")
    if not path:
        return None
    return path.split("/")[-1]


def client_reference_id(url: str) -> str | None:
    query = parse_qs(urlparse(url).query)
    values = query.get("client_reference_id") or []
    return values[0] if values else None


def parse_dollar_amounts(text: str) -> list[int]:
    amounts: list[int] = []
    for raw in PRICE_RE.findall(text or ""):
        cleaned = raw.replace(",", "")
        try:
            amounts.append(int(round(float(cleaned) * 100)))
        except ValueError:
            continue
    return amounts


def format_cents(amount_cents: int) -> str:
    return f"${amount_cents / 100:.2f}".replace(".00", "") if amount_cents % 100 == 0 else f"${amount_cents / 100:.2f}"


def extract_ctas(html: str) -> list[dict]:
    parser = _HrefParser()
    parser.feed(html)
    ctas = []
    for href, text in parser.links:
        slug = payment_link_slug(href)
        if not slug:
            continue
        prices = parse_dollar_amounts(text) or parse_dollar_amounts(html)
        ctas.append({
            "href": href,
            "text": text,
            "slug": slug,
            "client_reference_id": client_reference_id(href),
            "amount_cents": prices[0] if prices else None,
        })
    return ctas


def fetch_landing(url: str, opener=None) -> tuple[int, str]:
    """GET a landing page. Raises ValueError if the URL is a Stripe checkout host."""
    if is_stripe_checkout_url(url):
        raise ValueError(
            "Refusing to request a Stripe Payment Link or hosted Checkout URL. "
            "That request creates a live Checkout Session. Check the landing "
            "page href and the Stripe API instead."
        )
    fetch = opener or _default_fetch
    return fetch(url)


def _default_fetch(url: str) -> tuple[int, str]:
    request = Request(url, headers={"User-Agent": "offer-cta-verify/1.0", "Accept": "text/html"}, method="GET")
    try:
        with urlopen(request, timeout=20) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            return response.getcode() or 200, response.read().decode(charset, errors="replace")
    except HTTPError as error:
        body = error.read().decode("utf-8", errors="replace") if error.fp else ""
        return error.code, body


def verify_page(html: str, expected: dict, links: dict | None = None) -> dict:
    catalog = links or PAYMENT_LINKS
    expected_slug = expected["slug"]
    expected_amount = expected["amount_cents"]
    expected_crefs = expected.get("crefs") or frozenset()
    min_ctas = int(expected.get("min_ctas") or 1)
    info = catalog.get(expected_slug) or {}
    problems: list[str] = []
    ctas = extract_ctas(html)
    if len(ctas) < min_ctas:
        problems.append(f"expected at least {min_ctas} Payment Link CTA(s), found {len(ctas)}")
    if expected_amount not in parse_dollar_amounts(html):
        problems.append(f"advertised price {format_cents(expected_amount)} was not found on the landing page")
    seen_crefs = set()
    for cta in ctas:
        if cta["slug"] != expected_slug:
            problems.append(f"CTA href slug {cta['slug']} does not match expected {expected_slug}")
        if info and not info.get("active", True):
            problems.append(f"Payment Link {expected_slug} is marked inactive in the catalog")
        if info and info.get("amount_cents") != expected_amount:
            problems.append("catalog amount does not match the landing-page expectation")
        if cta.get("client_reference_id"):
            seen_crefs.add(cta["client_reference_id"])
            if expected_crefs and cta["client_reference_id"] not in expected_crefs:
                problems.append(f"unexpected client_reference_id {cta['client_reference_id']}")
    missing = expected_crefs - seen_crefs
    if expected_crefs and missing:
        problems.append("missing client_reference_id values: " + ", ".join(sorted(missing)))
    # Unique, stable order
    problems = list(dict.fromkeys(problems))
    return {
        "id": expected.get("id"),
        "url": expected.get("url"),
        "ok": not problems,
        "problems": problems,
        "cta_count": len(ctas),
        "slugs": [c["slug"] for c in ctas],
        "notes": expected.get("notes"),
    }


def verify_pages(pages: Iterable[dict] | None = None, html_by_url: dict[str, str] | None = None) -> list[dict]:
    results = []
    for page in pages or PAGES:
        html = (html_by_url or {}).get(page["url"])
        if html is None:
            raise ValueError(f"no HTML supplied for {page['url']}")
        results.append(verify_page(html, page))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        action="store_true",
        help="GET the landing pages (never Payment Links) and print a pass/fail line for each",
    )
    args = parser.parse_args(argv)
    if not args.live:
        parser.print_help()
        print(
            "\nRefuses to request buy.stripe.com or checkout.stripe.com. "
            "Pass --live to check current landing pages.",
            file=sys.stderr,
        )
        return 2
    rows = []
    failed = 0
    for page in PAGES:
        try:
            status, html = fetch_landing(page["url"])
        except (URLError, TimeoutError, ValueError, OSError) as error:
            print(f"FAIL {page['id']} could not load landing page: {error}")
            failed += 1
            continue
        if status != 200:
            print(f"FAIL {page['id']} landing HTTP {status}")
            failed += 1
            continue
        result = verify_page(html, page)
        rows.append(result)
        if result["ok"]:
            note = f" note: {result['notes']}" if result.get("notes") else ""
            print(f"PASS {page['id']} {page['url']} {result['cta_count']} CTA(s) -> {page['slug']} {format_cents(page['amount_cents'])}.{note}")
        else:
            failed += 1
            print(f"FAIL {page['id']} {page['url']}: " + "; ".join(result["problems"]))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
