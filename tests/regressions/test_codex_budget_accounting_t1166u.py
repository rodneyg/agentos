"""Incident t1166u (Nov 23 2026): 103 Codex launches against a 40/day budget. Cause: tier A is allowed past the
budget by design, and overnight_topup._spec wrote VALUE=B on every generated spec, so 'topup-...-tests'
maintenance ran as tier B (the 08:08 ET burst launched six topup test tickets at 34/40). Fixes: maintenance names
stay tier D whatever VALUE says; economic work sorts ahead of product and maintenance work; launches are recorded
with the integer tier the gate used; the gate message reports the real over-budget count."""
import time
import os
os.environ["CODEX_QUOTA_PCT_THROTTLE"] = "1"  # t1285u: legacy pacing replay; production default is off
import unittest
from _rt import Base, make_task
import value_tier as v
import codex_quota as c


class BudgetAccounting(Base):
    def test_maintenance_not_promoted_by_value_file(self):
        f = make_task(self.queue / "ready", "T-1", "topup-add-screenhawk-options-tests", extra={"VALUE": "B\n"})
        self.assertEqual(v.tier(f), "D")
        g = make_task(self.queue / "ready", "T-2", "expand-roles-jobicy", extra={"VALUE": "B\n"})
        self.assertEqual(v.tier(g), "B")  # non-maintenance overrides still honored
        h = make_task(self.queue / "ready", "T-3", "reply-recruiter", extra={"VALUE": "C\n"})
        self.assertEqual(v.tier(h), "C")  # lowering is always allowed

    def test_economic_outranks_maintenance_and_product(self):
        import os
        os.environ["VALUE_TIER_NO_EV"] = ""
        r = self.queue / "ready"
        apply_ = make_task(r, "T-10", "apply-greenhouse-batch", value=None)
        outreach = make_task(r, "T-11", "ada-outreach-qualify-leads", value=None)
        product = make_task(r, "T-12", "screenhawk-landing-copy", value=None)
        maint = make_task(r, "T-13", "topup-lint-cleanup", extra={"VALUE": "A\n"})
        reply = make_task(r, "T-14", "reply-email-momentous", value=None)
        order = sorted([maint, product, outreach, apply_, reply], key=v.base_rank)
        self.assertEqual(order[-1], maint)
        self.assertLess(v.rank(apply_), v.rank(product))
        self.assertLess(v.rank(outreach), v.rank(product))
        self.assertLess(v.rank(reply), v.rank(apply_))
        self.assertTrue(v.is_economic(outreach) and not v.is_economic(maint))

    def test_overnight_spec_has_no_blanket_value(self):
        import overnight_topup as ot
        spec = ot._spec(slug="topup-x-tests", title="t", purpose="p", outcome="o", verify="v", estimate=5,
                        keys=["k"], source="s", extra="")
        self.assertFalse(spec.get("value"))

    def test_usage_by_tier_and_gate_message(self):
        (self.queue / "state").mkdir(exist_ok=True)
        (self.queue / "state" / "CODEX_DAILY_BUDGET").write_text("4\n")
        now = time.time()
        for i, rank in enumerate([1, 3, 0, 0, 0, 0]):
            c.record_launch(self.queue, f"T-{i}", rank, now)
        u = c.usage_by_tier(self.queue, now)
        self.assertEqual((u["total"], u["A"], u["B"], u["D"]), (6, 4, 1, 1))
        ok, why = c.budget_allows(self.queue, 0, now)
        self.assertTrue(ok)
        # t1169u: with real quota unknown the fallback count reports the real launch count (no "tier-A over budget" label)
        self.assertIn("6 launches today, fallback count 4", why)
        self.assertFalse(c.budget_allows(self.queue, 1, now, pace=(False, "closed"))[0])  # 1123-2100: pure budget path


if __name__ == "__main__":
    unittest.main()
