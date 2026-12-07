"""Nov 24 2026 idle root cause: 0 economic tickets runnable on Mini lanes while 549 apply rows sat in the Instinct
and Dots backlogs. econ_supply now stages headless apply-prep tickets (liveness, publish date, criteria, answer
drafts; no submits) and merges dead or clearly unfit verdicts back so those rows leave the other agents' queues."""
import os
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import Base  # noqa: E402

HEAD = "company\trole\turl\treason\tsource\tstatus\n"


class ApplyPrep(Base):
    def setUp(self):
        super().setUp()
        os.environ["HOME"] = str(self.home)
        for m in ("econ_supply",):
            sys.modules.pop(m, None)
        import econ_supply
        self.es = econ_supply
        h = self.queue / "handoffs"
        h.mkdir(parents=True, exist_ok=True)
        rows = [("Acme", "Senior iOS Engineer", "https://job-boards.greenhouse.io/acme/jobs/1", ""),
                ("Acme", "Staff Engineer", "https://job-boards.greenhouse.io/acme/jobs/2", "applied 11/20"),
                ("Company-11", "Senior Android", "https://job-boards.greenhouse.io/company-11/jobs/3", ""),
                ("Beta", "Senior Mobile Engineer", "https://jobs.lever.co/beta/4", "")]
        rows += [(f"Co{i}", "Senior Engineer", f"https://jobs.lever.co/co{i}/{i}", "") for i in range(10, 30)]
        (h / "instinct-apply-backlog.tsv").write_text(HEAD + "".join(f"{c}\t{r}\t{u}\tx\tats\t{s}\n" for c, r, u, s in rows))
        self.staged = []
        fake = types.ModuleType("overnight_topup")
        fake._spec = lambda **kw: kw
        def stage_specs(q, specs, est, log, dry):
            out = []
            for sp in specs:
                tid = f"T-9{len(self.staged)}-{sp['slug']}"
                (Path(q) / "ready" / tid).mkdir(parents=True, exist_ok=True)
                self.staged.append(sp)
                out.append({"id": tid})
            return out
        fake.stage_specs = stage_specs
        fake.promote_staged = lambda *a, **k: {}
        sys.modules["overnight_topup"] = fake

    def tearDown(self):
        sys.modules.pop("overnight_topup", None)
        super().tearDown()

    def test_candidates_skip_done_and_excluded(self):
        urls = [r["url"] for _, r in self.es.prep_candidates(self.queue)]
        self.assertIn("https://job-boards.greenhouse.io/acme/jobs/1", urls)
        self.assertNotIn("https://job-boards.greenhouse.io/acme/jobs/2", urls)
        self.assertFalse([u for u in urls if "company-11" in u])

    def test_stage_is_economic_headless_no_submit_and_capped(self):
        import value_tier
        ids = self.es.stage_apply_prep(self.queue)
        self.assertEqual(len(ids), 2)
        for sp in self.staged:
            self.assertEqual(sp["lane"], "headless")
            self.assertTrue(value_tier.is_economic(Path(f"T-1-{sp['slug']}")), sp["slug"])
            self.assertIn("Do not apply, submit, send", sp["extra"])
            self.assertNotIn("company-11", sp["extra"].lower())
        # second call does not re-prep the same rows; the waiting cap stops a pile-up
        self.es.stage_apply_prep(self.queue)
        self.assertEqual(len(self.staged), 3)  # 23 candidates: 10 + 10 + 3
        self.assertEqual(self.es.stage_apply_prep(self.queue), [])
        for i in range(3):
            (self.queue / "ready" / f"T-9{i}-{self.staged[i]['slug']}" / "run.log").write_text("x")
        self.assertEqual(self.es.prep_waiting(self.queue), 0)

    def test_merge_closes_dead_and_unfit_with_evidence_only(self):
        out = self.queue / "handoffs" / "apply-prep"
        out.mkdir(parents=True)
        f = "\t".join(self.es.PREP_FIELDS)
        (out / "econ-apply-prep-instinct-x-1.tsv").write_text(
            f + "\nhttps://job-boards.greenhouse.io/acme/jobs/1\tAcme\tSenior iOS\tdead\t404\t\t\tHTTP 404\n"
            "https://jobs.lever.co/beta/4\tBeta\tSenior Mobile\tlive-unfit\tonsite SF\t\t\t\"must be onsite in SF\"\n"
            "https://jobs.lever.co/co10/10\tCo10\tSenior\tlive-unfit\tno quote\t\t\t\n"
            "https://jobs.lever.co/co11/11\tCo11\tSenior\tlive-fit\t\t\t\tok\n")
        self.assertEqual(self.es.merge_apply_prep(self.queue), 2)
        text = (self.queue / "handoffs" / "instinct-apply-backlog.tsv").read_text()
        self.assertIn("closed: posting gone", text)
        self.assertIn("skip: unfit onsite SF", text)
        self.assertEqual(self.es._pending_rows(self.queue / "handoffs" / "instinct-apply-backlog.tsv"), 21)
        self.assertEqual(self.es.merge_apply_prep(self.queue), 0)  # idempotent


if __name__ == "__main__":
    unittest.main(verbosity=1)
