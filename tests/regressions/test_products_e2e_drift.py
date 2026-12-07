"""Incident class: products claimed working without an end-to-end check, and products live on
exampleowner.com missing from products.tsv (Slow Burn, Approver in the Footer, ai-research-2/3 on
Nov 20 2026). Guard: products_registry.drift reports every site product absent from products.tsv,
and smoke_one fails a product whose page errors (fixture fetchers only, no network).
"""
from _rt import Base, run
import products_registry as pr


class ProductsDrift(Base):
    def test_unregistered_site_product_is_drift(self):
        rows = [{"name": "Vouch", "url": "https://vouch.example", "aliases": "", "repo": "rodneyg/vouch"}]
        js = ('title:"Vouch",insight:1,demoUrl:"https://vouch.example",'
              'title:"Slow Burn",insight:2,demoUrl:"https://slowburn.example"')
        issues = pr.drift(pr.inventory_from_js(js), rows)
        self.assertIn("site card not in registry: Slow Burn", issues)
        self.assertIn("site link not in registry: https://slowburn.example", issues)
        self.assertFalse(any("Vouch" in i for i in issues))

    def test_broken_product_fails_smoke(self):
        row = {"name": "Vouch", "url": "https://vouch.example", "aliases": "", "repo": "rodneyg/vouch",
               "smoke": "https://vouch.example", "status": "live", "kind": "web"}
        status, why = pr.smoke_one(row, fetch=lambda url, timeout=30: (500, "Internal Server Error"), domains=[])
        self.assertNotEqual(status.upper(), "PASS", why)


if __name__ == "__main__":
    run()
