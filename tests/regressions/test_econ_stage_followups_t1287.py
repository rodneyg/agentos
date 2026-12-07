"""t1287u: ready_econ=0 and all 192 discovery slices exhausted. Advance actual leads via Claude, with a stage
and next action per qualified opportunity. No sends, no guessed email, no duplicate followup tasks."""
import csv, datetime as dt, unittest
from _rt import Base
import econ_stage_ledger as L
import claude_feed as cf

class EconomicStages(Base):
    def leads(self):
        d=self.home/"T-999-econ-scout-consult-leads"/"evidence";d.mkdir(parents=True)
        (d/"qualified.tsv").write_text("company\tfit\tbusiness_email\temail_source_url\turl\nA\t5\contact-7b550639@example.com\thttps://a.example/contact\thttps://a.example\nB\t4\contact-86712f93@example.com\t\thttps://b.example\nC\t3\t\t\thttps://c.example\nD\t4\contact-b0bf0cb3@example.com\thttps://d.example/contact\thttps://d.example\nE\t4\contact-cbf86cdc@example.com\thttps://e.example/contact\thttps://e.example\nCompany-07\t5\contact-66337aab@example.com\thttps://s.example/contact\thttps://s.example\n")
        (self.queue/"sent-ledger.tsv").write_text("to_norm\n"+"contact-e8332ba0@example.com\n")
        (self.queue/"send-queue.tsv").write_text("to\tstatus\tsend_at_et\contact-7d777e07@example.com\theld-draft\t2026-11-30 09:00\n")

    def test_stages_actions_exclusions_and_email_source_required(self):
        self.leads();r={x['name']:x for x in L.build(self.queue,self.home)}
        self.assertNotIn('C',r)
        self.assertEqual(r['A']['stage'],'contactable')
        self.assertEqual(r['B']['stage'],'qualified')  # email without published source not verified
        self.assertEqual(r['D']['stage'],'sent')
        self.assertEqual(r['E']['stage'],'queued')
        self.assertEqual(r['Company-07']['stage'],'parked')
        self.assertTrue(all(x['next_action'] for x in r.values()))

    def test_followups_are_real_targets_read_only_and_idempotent(self):
        self.leads();n=dt.datetime(2026,11,25,10,tzinfo=L.ET)
        s=cf.opportunity_followups(self.queue,set(),now=n,home=self.home)
        self.assertEqual(len(s),1)
        self.assertIn('B | opportunity',s[0]['purpose'])
        self.assertIn('Never send',s[0]['extra'])
        self.assertEqual(s[0]['model'],'claude')
        self.assertEqual(cf.opportunity_followups(self.queue,{s[0]['slug']},now=n,home=self.home),[])
        self.assertTrue((self.queue/'state'/'econ-stage-ledger.tsv').exists())

if __name__=='__main__':unittest.main()
