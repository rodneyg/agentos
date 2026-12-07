"""t1892u/t1899u: interview prep slugs are prohibited by the operating loop; normal work is not."""
import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import operating_loop as ol

def _prohibitions():
    q = Path.home() / "agent-queue"
    cfg = {"disk_floor_gb": 0}
    try:
        return ol.obs_prohibitions(q, time.time(), cfg)
    except KeyError:
        cfg = dict(ol.DEFAULTS) if hasattr(ol, "DEFAULTS") else cfg
        return ol.obs_prohibitions(q, time.time(), cfg)

def test_interview_prep_blocked():
    pro = _prohibitions()
    for name in ("T-99484123229959212179549166-jobs-jobs-receipts-reconcile-and-interview-prep",
                 "T-1-company-14-interview-prep-1201", "T-2-company-09-interview-package"):
        hit = ol.prohibited_match(name, pro)
        assert hit and hit["activity"] == "interview_prep", name

def test_normal_work_allowed():
    pro = _prohibitions()
    for name in ("T-3-fresh-72h-remote-ai-roles-apply-1201", "T-4-vouch-onboarding-conversion-cloud",
                 "T-5-burien-rfp-capability-brief"):
        hit = ol.prohibited_match(name, pro)
        assert not (hit and hit["activity"] == "interview_prep"), name

if __name__ == "__main__":
    test_interview_prep_blocked(); test_normal_work_allowed(); print("2/2 PASS")
