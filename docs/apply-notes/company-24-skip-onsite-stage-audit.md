# Apply note: Company-24 "interview flag with no inbound evidence" (ALERT ECON-DATA)

Cause: INTERVIEW_RE matches "ONSITE" inside the skip code SKIP-PAY/DEGREE/ONSITE (Company-24 row, Not submitted).
The audit read it as an onsite interview with no inbound mail, so wrong_stage:jobs fired every refresh.

Fix (already on main since #74): funnels.interview_blob drops a SKIP status, and econ_refresh.stage_audit
ignores skipped rows unless Interview process is TRUE or the Stage itself says interview.
This PR adds tools/test_stage_audit_skip.py (4 cases) and runs it in CI.

Apply to the live queue (~/agent-queue/tools): copy tools/funnels.py and tools/econ_refresh.py from main
(live copies still lack the fix; live stage_audit still returns Company-24 as unsupported). Then run
tools/econ_refresh.py and confirm ALERT-ECON-DATA clears. Keep the live owner email constants as they are.
