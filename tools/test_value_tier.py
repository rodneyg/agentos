"""Regression for COS 2026-11-23: topup- prefix must not force maintenance tier or drop the economic flag."""
import os, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["VALUE_TIER_NO_EV"] = "1"
import value_tier as vt

def d(name):
    p = Path(tempfile.mkdtemp()) / name
    p.mkdir()
    return p

def test_topup_economic():
    for n in ["T-12851-topup-scout-10-paid-ai-engineering-contract-leads-worth-5k-or-more",
              "T-12850-topup-find-verified-recipients-for-held-consulting-drafts",
              "T-12852-topup-ashby-sweep-for-staff-and-senior-ai-roles-us-remote"]:
        e = d(n)
        assert vt.is_economic(e), n
        assert vt.base_rank(e) <= 2, (n, vt.base_rank(e))

def test_topup_tests_stay_maintenance():
    for n in ["T-12922-topup-add-remaining-safedose-authcontext-recovery-tests",
              "T-12933-cloud-tests-safedose-lib-billing-server",
              "T-12000-topup-dedupe-board-rows"]:
        e = d(n)
        assert vt.tier(e) == "D", (n, vt.tier(e))
        assert not vt.is_economic(e), n

def test_generated_value_file_cannot_promote_maintenance():
    e = d("T-12999-topup-add-vouch-popup-tests")
    (e / "VALUE").write_text("B\n")
    assert vt.tier(e) == "D"

def test_unchanged_classes():
    assert vt.tier(d("T-1-apply-acme-ios")) == "B"
    assert vt.is_economic(d("T-2-apply-acme-ios"))
    assert vt.tier(d("T-3-recruiter-reply-acme")) == "A"
    assert not vt.is_economic(d("T-4-seenclearly-changelog-and-docs-drift-1122"))

if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
    print("test_value_tier OK")
