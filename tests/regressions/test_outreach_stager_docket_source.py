"""Incident COS-43 (Nov 22 2026): outreach stopped because T-10796 had 0 unsent qualified stores. The T-11165 docket
lead screen (Qualified: Shopify storefront + first-party published email) is the next source. Only stores with real
axe findings are candidates; entity suffixes are stripped from the greeting name; contacted addresses never repeat."""
import shutil
from pathlib import Path
from _rt import Base, run

HDR = "Result\tCaption or legal name\tStore URL\tContact type\tPublic contact\n"


class StagerDocket(Base):
    def _setup(self):
        lead = self.home / "T-11165-ada-shopify-docket-leads-1121" / "evidence"
        lead.mkdir(parents=True)
        (lead / "report.tsv").write_text(HDR
            + "Qualified\tOluKai, LLC\thttps://olukai.com/\tEmail\contact-a3c88400@example.com\n"
            + "Qualified\tRhone Apparel, Inc.\thttps://www.rhone.com/\tEmail\contact-a3b4da1b@example.com\n"
            + "Qualified\tShave Nation Inc.\thttps://shavenation.com/\tForm\tContact form\n"
            + "Excluded. no storefront\tX LLC\thttps://x.com/\tEmail\contact-d1f75c07@example.com\n")
        scans = self.home / "T-10155-ada-shopify-docket-remediation-test" / "evidence" / "scans"
        scans.mkdir(parents=True)
        shutil.copy(Path(__file__).with_name("fixture_scan_olukai.com.json"), scans / "olukai.com.json")

    def test_docket_rows_with_findings_become_candidates(self):
        import outreach_stager as st
        self._setup()
        c = st.candidates(self.queue, self.home)
        self.assertEqual([(x["company"], x["domain"], x["to"]) for x in c], [("OluKai", "olukai.com", "contact-669a3c6e@example.com")])
        txt = st.task_text(c, 1, "Nov 22 2026")
        import outreach_sender as osd
        d = self.home / "T-1-ada-outreach-send-1122-1741"
        d.mkdir()
        (d / "TASK.md").write_text(txt)
        self.assertEqual(osd.task_candidates(d), [{"company": "OluKai", "domain": "olukai.com", "to": "contact-669a3c6e@example.com"}])

    def test_contacted_address_is_never_a_candidate_again(self):
        import outreach_stager as st
        self._setup()
        (self.queue / "sent-ledger.tsv").write_text("sent_at_et\tto_norm\tstatus\tgmail_message_id\tto\n2026-11-22 18:00\contact-a3c88400@example.com\tsent\tabc\contact-a3c88400@example.com\n")
        self.assertEqual(st.candidates(self.queue, self.home), [])


if __name__ == "__main__":
    run()
