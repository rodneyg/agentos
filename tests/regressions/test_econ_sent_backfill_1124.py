"""Nov 24, 2026, 7:30 PM ET: sent-ledger.tsv missed today's Gmail sends (Ben, Person-68, Person-43, John at Starpilot,
Zach) so the duplicate check could not see them, and econ-refresh exited 1 on every run because Stripe has no key on
the Mini. econ_refresh now backfills Gmail Sent threads into the ledger after each Gmail refresh (idempotent), and a
missing Stripe key no longer fails the job."""
import csv, datetime as dt, json, os, sys, tempfile, unittest
from pathlib import Path
from zoneinfo import ZoneInfo

QUEUE = Path(os.environ.get("AQ_ROOT", str(Path(__file__).resolve().parents[2])))
sys.path.insert(0, str(QUEUE / "tools"))
import econ_refresh as er  # noqa: E402

ET = ZoneInfo("America/Detroit")
HDR = "sent_at_et\tto_norm\tsubject_norm\tbody_hash\tto\tsubject\tgmail_message_id\tthread_id\tsource\ttask\tstatus\n"


class SentBackfill(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.q = Path(self.tmp.name)
        (self.q / "sent-ledger.tsv").write_text(HDR + "2026-11-24 12:46\contact-e8fd52e5@example.com\tcompany-18\t\contact-e8fd52e5@example.com\tCompany-18\tm1\tt-person-67\tgmail-sent\t\tsent\n")
        rows = [{"id": "t-person-68", "senders": [{"email": "contact-30bf26d5@example.com", "name": "Person-61"}, {"email": "contact-1adc806f@example.com", "name": "me"}, {"email": "contact-4964d05a@example.com", "name": "Person-68"}, {"email": "contact-1adc806f@example.com", "name": "me"}], "subject": "Rodney <> Person-68 (Greptile)", "date": "Tue, Nov 24, 2026, 5:39\u202fPM"},
                {"id": "t-person-67", "senders": [{"email": "contact-1adc806f@example.com", "name": "me"}, {"email": "contact-ec792c38@example.com", "name": "Person-67"}], "subject": "Company-18", "date": "Tue, Nov 24, 2026, 12:46\u202fPM"}]
        (er.inputs_dir(self.q) / "gmail-days.json").write_text(json.dumps({"days": {"2026-11-24": {"sent": {"complete": True, "rows": rows}}}}))
        self.env = {k: os.environ.get(k) for k in ("SENT_LEDGER_PATH", "GMAIL_SENT_INDEX_PATH", "SEND_QUEUE_LOCK")}

    def tearDown(self):
        for k, v in self.env.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v

    def test_backfills_missing_thread_once(self):
        now = dt.datetime(2026, 11, 24, 19, 30, tzinfo=ET)
        self.assertEqual(er.sent_backfill(self.q, now), 1)
        rows = list(csv.DictReader((self.q / "sent-ledger.tsv").open(), delimiter="\t"))
        d = [r for r in rows if r["thread_id"] == "t-person-68"]
        self.assertEqual(len(d), 1)
        self.assertEqual(d[0]["to"], "contact-4964d05a@example.com")
        self.assertEqual(d[0]["sent_at_et"], "2026-11-24 17:39")
        self.assertEqual(d[0]["status"], "sent")
        self.assertEqual(er.sent_backfill(self.q, now), 0)  # idempotent
        self.assertEqual(self.env, {k: os.environ.get(k) for k in self.env})  # env restored

    def test_missing_stripe_key_not_fatal(self):
        out = {"refresh": {"jobs": {"ok": True, "detail": "x"}, "stripe": {"ok": False, "detail": "no Stripe key on the Mini (set STRIPE_API_KEY)"}}, "health": {}}
        orig = er.run
        er.run = lambda *a, **k: out
        try:
            self.assertEqual(er.main(["--queue", str(self.q)]), 0)
            out["refresh"]["jobs"]["ok"] = False
            self.assertEqual(er.main(["--queue", str(self.q)]), 1)
        finally:
            er.run = orig



    def test_backfill_upgrades_thread_id_placeholder_without_duplicate_sent(self):
        import send_queue as sq
        tid = "1a00000000000026"
        real_mid = "1a00000000000027"
        (self.q / "sent-ledger.tsv").write_text(
            HDR + f"2026-11-24 01:17\contact-93b5313e@example.com\ttext contrast\thash1\contact-93b5313e@example.com\tText contrast\t{tid}\t{tid}\tgmail-sent\tT-13161\tsent\n",
            encoding="utf-8",
        )
        (self.q / "gmail-sent-index.tsv").write_text(HDR, encoding="utf-8")
        tsv = self.q / "api-backfill.tsv"
        tsv.write_text(
            "sent_at_et\tto\tsubject\tgmail_message_id\tthread_id\tbody_hash\n"
            f"2026-11-24 01:17\contact-93b5313e@example.com\tText contrast\t{real_mid}\t{tid}\thash1\n",
            encoding="utf-8",
        )
        old = {k: os.environ.get(k) for k in ("SENT_LEDGER_PATH", "GMAIL_SENT_INDEX_PATH", "SEND_QUEUE_LOCK")}
        os.environ["SENT_LEDGER_PATH"] = str(self.q / "sent-ledger.tsv")
        os.environ["GMAIL_SENT_INDEX_PATH"] = str(self.q / "gmail-sent-index.tsv")
        os.environ["SEND_QUEUE_LOCK"] = str(self.q / "send.lock")
        try:
            self.assertEqual(sq.cmd_backfill(tsv), 0)
        finally:
            for k, v in old.items():
                if v is None: os.environ.pop(k, None)
                else: os.environ[k] = v
        rows = [r for r in csv.DictReader((self.q / "sent-ledger.tsv").open(), delimiter="\t") if r["status"] == "sent"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["gmail_message_id"], real_mid)
        self.assertEqual(rows[0]["source"], "gmail-sent")
        self.assertEqual(rows[0]["task"], "T-13161")

if __name__ == "__main__":
    unittest.main()
