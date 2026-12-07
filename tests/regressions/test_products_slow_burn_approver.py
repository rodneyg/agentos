"""Incident: the live portfolio (exampleowner.com) showed Slow Burn and
Approver in the Footer (ai-research-2 / ai-research-3) but products.tsv did
not, so discover and live-verify skipped them. Guard: inventory_from_js of
the real card snippets reports no drift against the registry, and both
repos are in the loop=yes set.
"""
from _rt import Base, run
import products_registry as pr

# Real title / demoUrl / githubUrl fields from the live portfolio JS bundle
# (exampleowner.com assets, confirmed Nov 20 2026).
JS = (
    'title:"Slow Burn",insight:1,demoUrl:"https://ai-research-2.vercel.app",'
    'githubUrl:"https://github.com/rodneyg/AI-Research-2",'
    'title:"Approver in the Footer",insight:1,demoUrl:"https://ai-research-3.vercel.app",'
    'githubUrl:"https://github.com/rodneyg/AI-Research-3"'
)


class ProductsSlowBurnApprover(Base):
    def test_registry_covers_live_cards(self):
        rows = pr.load()
        keys = {r["key"] for r in rows}
        self.assertIn("slow-burn", keys)
        self.assertIn("approver-in-the-footer", keys)
        by_key = {r["key"]: r for r in rows}
        self.assertEqual(by_key["slow-burn"]["name"], "Slow Burn")
        self.assertEqual(by_key["slow-burn"]["url"], "https://ai-research-2.vercel.app")
        self.assertEqual(by_key["slow-burn"]["repo"], "rodneyg/AI-Research-2")
        self.assertEqual(by_key["slow-burn"]["loop"].lower(), "yes")
        self.assertEqual(by_key["approver-in-the-footer"]["name"], "Approver in the Footer")
        self.assertEqual(by_key["approver-in-the-footer"]["url"], "https://ai-research-3.vercel.app")
        self.assertEqual(by_key["approver-in-the-footer"]["repo"], "rodneyg/AI-Research-3")
        self.assertEqual(by_key["approver-in-the-footer"]["loop"].lower(), "yes")
        issues = pr.drift(pr.inventory_from_js(JS), rows)
        self.assertEqual(issues, [])
        repos = {t[0] for t in pr.repo_tuples(rows)}
        self.assertIn("rodneyg/AI-Research-2", repos)
        self.assertIn("rodneyg/AI-Research-3", repos)


if __name__ == "__main__":
    run()
