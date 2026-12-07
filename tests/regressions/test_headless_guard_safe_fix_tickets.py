"""t1529u follow-up: headless_guard generates fix-failing-checks tickets for
Safe and SafeAPI. Green-CI merges need no review in every repo; spending and
security changes still need Rodney's approval. Never gh pr merge --auto.

Dec 5 2026 (t2360u): those tickets are paused unless
config/pr_sweep_gate.json sets fix_staging_enabled true. tests/ is not
exported by agent-os-sync; when that contract changes, land a tests-only PR.
"""
import sys
from pathlib import Path

_here = Path(__file__).resolve().parent
_aq = Path(__import__("os").environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))
for _p in (_here, _aq / "tests" / "regressions"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
from _rt import Base, run  # noqa: E402
import headless_guard as hg  # noqa: E402
import pr_sweep as _prs  # noqa: E402


def _failing_safe_prs(args, timeout=45):
    repo = args[args.index("-R") + 1] if "-R" in args else ""
    kind = args[0]
    if kind == "pr" and repo.lower() == "rodneyg/safe":
        return [{"number": 24, "title": "CI workflow",
                 "statusCheckRollup": [{"conclusion": "FAILURE", "name": "CI"}]}]
    if kind == "pr" and repo.lower() == "rodneyg/safeapi":
        return [{"number": 3, "title": "API tests",
                 "statusCheckRollup": [{"conclusion": "FAILURE", "name": "CI"}]}]
    if kind == "pr" and repo.lower() == "rodneyg/safedose":
        return [{"number": 474, "title": "Reserved",
                 "statusCheckRollup": [{"conclusion": "FAILURE", "name": "CI"}]}]
    return []


class HeadlessGuardSafeFixTickets(Base):
    def test_sets_no_longer_exclude_safe_or_safeapi(self):
        repos = {r.lower() for r in hg.NO_AUTO_MERGE_REPOS}
        products = {p.lower() for p in hg.NO_AUTO_MERGE_PRODUCTS}
        self.assertNotIn("rodneyg/safe", repos)
        self.assertNotIn("rodneyg/safeapi", repos)
        self.assertNotIn("safe", products)
        self.assertNotIn("safeapi", products)

    def test_failing_safe_and_safeapi_prs_generate_fix_tickets(self):
        scanned = {(r[0].lower(), r[2].lower()) for r in hg.REPOS}
        self.assertIn(("rodneyg/safe", "safe"), scanned)
        self.assertIn(("rodneyg/safeapi", "safeapi"), scanned)

        orig_gh, orig_taken, orig_gate = hg._gh_json, hg._taken, _prs._gate_cfg
        try:
            _prs._gate_cfg = lambda queue: {"fix_staging_enabled": True}
            hg._gh_json = _failing_safe_prs
            hg._taken = lambda *a, **k: False
            got = hg._issue_candidates({})
        finally:
            hg._gh_json, hg._taken = orig_gh, orig_taken
            _prs._gate_cfg = orig_gate
        by_slug = {c["slug"]: c for c in got}
        self.assertIn("safe-pr24-fix-checks", by_slug)
        self.assertIn("safeapi-pr3-fix-checks", by_slug)
        self.assertEqual(by_slug["safe-pr24-fix-checks"]["repo"], "rodneyg/Safe")
        self.assertEqual(by_slug["safeapi-pr3-fix-checks"]["repo"], "rodneyg/SafeAPI")
        self.assertNotIn("safedose-pr474-fix-checks", by_slug)
        body = by_slug["safe-pr24-fix-checks"]["body"]
        self.assertIn("Never use", body)
        self.assertIn("--auto", body)
        self.assertNotIn("gh pr merge --auto", body)

    def test_fix_tickets_skipped_when_staging_paused(self):
        """t2360u default: fix_staging_enabled is false, so no fix-checks tickets."""
        orig_gh, orig_taken, orig_gate = hg._gh_json, hg._taken, _prs._gate_cfg
        try:
            _prs._gate_cfg = lambda queue: {"fix_staging_enabled": False}
            hg._gh_json = _failing_safe_prs
            hg._taken = lambda *a, **k: False
            got = hg._issue_candidates({})
        finally:
            hg._gh_json, hg._taken = orig_gh, orig_taken
            _prs._gate_cfg = orig_gate
        self.assertNotIn("safe-pr24-fix-checks", {c["slug"] for c in got})
        self.assertNotIn("safeapi-pr3-fix-checks", {c["slug"] for c in got})


if __name__ == "__main__":
    run()
