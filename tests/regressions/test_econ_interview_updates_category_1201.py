"""Dec 1, 2026: ECON-DATA flagged Company-14 as an interview with no inbound evidence. The Greenhouse invite
"[Company-14] Schedule your interview" is real mail, but Gmail files it under Updates and INBOUND_FILTER drops
that category. Fix: a second per-day "interview" slice reads Updates mail about interviews and merges it into
the inbound threads."""
import csv, datetime as dt, json
from _rt import Base
import econ_refresh as er

NOW = dt.datetime(2026, 12, 1, 18, 0, tzinfo=er.now_et().tzinfo)
INVITE = {"id": "1a00000000000025", "thread_id": "1a00000000000025", "subject": "[Company-14] Schedule your interview",
          "date": "Tue, Dec 1, 2026, 3:27 PM", "senders": [{"email": "recruiter@example.com", "name": "Person-08"}]}


class UpdatesInterview(Base):
    def fetch(self, req):
        res = {}
        for q in req["queries"]:
            day, kind = q["key"].split("|")
            rows = [INVITE] if kind == "interview" and day == "2026-12-01" else []
            res[q["key"]] = {"rows": rows, "total": len(rows), "complete": True, "error": ""}
        return {"ok": True, "results": res}

    def test_query_reads_updates_category(self):
        q = er.gmail_query("interview", NOW.date())
        self.assertIn("category:updates", q)
        self.assertNotIn("-category:updates", q)
        self.assertIn("-category:updates", er.gmail_query("inbound", NOW.date()))

    def test_company_14_invite_is_evidence(self):
        ok, detail = er.refresh_gmail(self.queue, NOW, self.fetch)
        self.assertTrue(ok, detail)
        inp = er.inputs_dir(self.queue)
        det = json.loads((inp / "gmail_threads_detail.json").read_text())
        self.assertIn("1a00000000000025", [t["id"] for t in det["threads"]])
        row = {"Company": "Company-14", "URL": "https://job-boards.greenhouse.io/company-14/jobs/1",
               "Status": "Interview invite - scheduling pending", "Stage": "Interview invite",
               "Last update": "2026-12-01", "Recruiter reply": "", "Interview process": ""}
        with (inp / "jobs.csv").open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(row)); w.writeheader(); w.writerow(row)
        out = er.stage_audit(self.queue, NOW)
        self.assertTrue(out["checked"])
        self.assertEqual((out["interview_flags"], out["unsupported"]), (1, []))
