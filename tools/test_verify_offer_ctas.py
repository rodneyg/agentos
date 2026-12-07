#!/usr/bin/python3
"""Tests for verify_offer_ctas. No network. Does not open Payment Links."""
from __future__ import annotations

import unittest

import verify_offer_ctas as v


HOME = """<!doctype html><html><head><title>AI code review · $299 · Example Owner</title></head>
<body>
<a href="https://buy.stripe.com/aFaeVd0RMbtA3rgaGI0gw04?client_reference_id=index_hero">Pay $299 and start</a>
<a href="https://buy.stripe.com/aFaeVd0RMbtA3rgaGI0gw04?client_reference_id=index_footer">Pay $299 and start</a>
</body></html>"""

IOS = """<!doctype html><html><head><title>iOS hire check</title></head>
<body><a href="https://buy.stripe.com/fZufZh43YbtA9PE7uw0gw08?client_reference_id=ios-hire-check_primary">Book a hire check for $99</a></body></html>"""


class RefuseStripeHosts(unittest.TestCase):
    def test_buy_stripe_is_blocked(self):
        with self.assertRaises(ValueError) as err:
            v.fetch_landing("https://buy.stripe.com/aFaeVd0RMbtA3rgaGI0gw04")
        self.assertIn("Checkout Session", str(err.exception))

    def test_checkout_stripe_is_blocked(self):
        with self.assertRaises(ValueError):
            v.fetch_landing("https://checkout.stripe.com/c/pay/cs_live_example")

    def test_head_equivalent_also_blocked_by_host_check(self):
        self.assertTrue(v.is_stripe_checkout_url("https://buy.stripe.com/eVqaEXgQK4189PE4ik0gw02"))
        self.assertFalse(v.is_stripe_checkout_url("https://ai-code-review-offer.vercel.app/"))


class VerifyPages(unittest.TestCase):
    def test_matching_home_ctas_pass(self):
        result = v.verify_page(HOME, v.PAGES[0])
        self.assertTrue(result["ok"], result["problems"])
        self.assertEqual(result["cta_count"], 2)

    def test_matching_ios_cta_passes(self):
        page = next(p for p in v.PAGES if p["id"] == "ios-hire-check")
        result = v.verify_page(IOS, page)
        self.assertTrue(result["ok"], result["problems"])

    def test_wrong_price_fails(self):
        html = HOME.replace("$299", "$199")
        result = v.verify_page(html, v.PAGES[0])
        self.assertFalse(result["ok"])
        self.assertTrue(any("199" in p or "299" in p for p in result["problems"]))

    def test_wrong_slug_fails(self):
        html = HOME.replace("aFaeVd0RMbtA3rgaGI0gw04", "eVqaEXgQK4189PE4ik0gw02")
        result = v.verify_page(html, v.PAGES[0])
        self.assertFalse(result["ok"])
        self.assertTrue(any("slug" in p for p in result["problems"]))

    def test_missing_cta_fails(self):
        result = v.verify_page("<html><body>Pay $299 later</body></html>", v.PAGES[0])
        self.assertFalse(result["ok"])
        self.assertTrue(any("CTA" in p for p in result["problems"]))

    def test_inactive_catalog_entry_fails(self):
        links = {**v.PAYMENT_LINKS, "aFaeVd0RMbtA3rgaGI0gw04": {**v.PAYMENT_LINKS["aFaeVd0RMbtA3rgaGI0gw04"], "active": False}}
        result = v.verify_page(HOME, v.PAGES[0], links=links)
        self.assertFalse(result["ok"])
        self.assertTrue(any("inactive" in p for p in result["problems"]))

    def test_supabase_page_with_shared_sku_still_passes_href_and_price(self):
        page = next(p for p in v.PAGES if p["id"] == "supabase-rls")
        html = """<!doctype html><html><head><title>Supabase RLS review · Example Owner</title></head>
<body><p>A focused review.</p>
<a href="https://buy.stripe.com/aFaeVd0RMbtA3rgaGI0gw04?client_reference_id=supabase-rls_primary">Pay $299 and start</a>
</body></html>"""
        result = v.verify_page(html, page)
        self.assertTrue(result["ok"], result["problems"])
        self.assertIn("Supabase RLS", page["notes"])


    def test_inbox_fix_and_n8n_pages_configured(self):
        inbox = next(p for p in v.PAGES if p["id"] == "inbox-fix")
        n8n = next(p for p in v.PAGES if p["id"] == "n8n-workflow")
        html_inbox = '<html><body><a href="https://buy.stripe.com/3cI9ATcAugNU2nc4ik0gw09?client_reference_id=inbox-fix_hero">Pay $149</a><a href="https://buy.stripe.com/3cI9ATcAugNU2nc4ik0gw09?client_reference_id=inbox-fix_footer">Pay $149</a></body></html>'
        html_n8n = '<html><body><a href="https://buy.stripe.com/8x2eVddEycxEaTIeWY0gw0a?client_reference_id=n8n_hero">Pay $299</a><a href="https://buy.stripe.com/8x2eVddEycxEaTIeWY0gw0a?client_reference_id=n8n_footer">Pay $299</a></body></html>'
        self.assertTrue(v.verify_page(html_inbox, inbox)["ok"])
        self.assertTrue(v.verify_page(html_n8n, n8n)["ok"])


if __name__ == "__main__":
    unittest.main()
