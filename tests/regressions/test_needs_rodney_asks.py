"""Incident class: needless asks and local-only deliverables sent to Rodney (rules: deliverables need
shareable links; never surface trivial admin noise; merge green PRs without asking; search auth paths
before asking for a credential). Pins tools/test_needs_rodney_guard.py cases from those incidents.
"""
from _rt import Base, run_unit, run


class NeedsRodney(Base):
    def test_gate_cases(self):
        mod = run_unit(self, "test_needs_rodney_guard", [])
        cases = {
            "test_local_only_kit_fails", "test_local_users_path_fails", "test_missing_link_generic",
            "test_linkedin_account_notice_is_admin_noise", "test_green_pr_merge",
            "test_credential_ask_without_auth_search_is_rejected", "test_person-01_nogo",
        }
        names = []
        for cname in dir(mod):
            cls = getattr(mod, cname)
            if isinstance(cls, type):
                names += [f"{cname}.{m}" for m in cases if hasattr(cls, m)]
        self.assertGreaterEqual(len(names), 6, names)
        run_unit(self, "test_needs_rodney_guard", names)


if __name__ == "__main__":
    run()
