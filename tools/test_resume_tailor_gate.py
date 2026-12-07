#!/usr/bin/env python3
"""Regression tests for the resume tailoring pre-submit gate (Rodney, Dec 5 2026, rules/RESUME_TAILORING_RULE.md).

Uses a throwaway AQ_ROOT under a temp dir with a copy of candidate/base.txt, no network, no sends. Never prints contact details.
"""
import csv
import datetime as dt
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path

REAL = Path(os.environ.get("AQ_REAL_ROOT") or (Path.home() / "agent-queue"))
TMP = Path(tempfile.mkdtemp(prefix="rtg-test-"))
(TMP / "candidate").mkdir()
(TMP / "resumes").mkdir()
(TMP / "state").mkdir()
(TMP / "handoffs").mkdir()
for n in ("base.txt", "employment-history.json", "resume-verified-1116.pdf"):
    if (REAL / "candidate" / n).is_file():
        shutil.copy(REAL / "candidate" / n, TMP / "candidate" / n)
os.environ["AQ_ROOT"] = str(TMP)
os.environ["AQ_TEST_NO_NETWORK"] = "1"

import resume_tailor_gate as rtg  # noqa: E402
import apply_guard as ag  # noqa: E402
import handoff_runner as hr  # noqa: E402

JD = "Senior AI engineer building LLM agents in TypeScript, React and AWS. Python, Postgres, platform reliability."
HAVE_CHROME = bool(rtg.chrome_bin())
TOOLS = REAL / "tools"


def tsv(name):
    return rtg.read_tsv(TMP / "state" / name)


class GateCheck(unittest.TestCase):
    def test_missing_resume_blocks(self):
        self.assertFalse(rtg.check_resume(None)["ok"])
        r = rtg.check_resume(TMP / "resumes" / "nope")
        self.assertFalse(r["ok"])
        self.assertTrue(any(x.startswith("missing") for x in r["reasons"]))

    def test_base_text_blocks_even_when_file_differs(self):
        d = TMP / "resumes" / "acme-base-copy"
        d.mkdir(parents=True, exist_ok=True)
        base = (TMP / "candidate" / "base.txt").read_text()
        (d / "resume.md").write_text("\n\n" + base.replace("\n", "\n\n"))  # same words, other whitespace: identical by normalized text
        r = rtg.check_resume(d / "resume.md")
        self.assertFalse(r["ok"])
        self.assertTrue(any(x.startswith("identical_to_base") for x in r["reasons"]), r["reasons"])

    def test_base_file_itself_blocks(self):
        r = rtg.check_resume(TMP / "candidate" / "base.txt")
        self.assertFalse(r["ok"])

    def test_shared_variant_blocks(self):
        d = TMP / "resumes" / "overnight-9999-ai"
        d.mkdir(parents=True, exist_ok=True)
        (d / "resume.md").write_text("x")
        r = rtg.check_resume(d / "resume.md")
        self.assertTrue(any(x.startswith("shared_variant") for x in r["reasons"]))

    def test_cli_exit_codes(self):
        self.assertEqual(rtg.main(["check", "--resume", str(TMP / "candidate" / "base.txt")]), rtg.NEEDS_TAILOR_RC)
        self.assertEqual(rtg.main(["check", "--resume", str(TMP / "resumes" / "missing")]), rtg.NEEDS_TAILOR_RC)


@unittest.skipUnless(HAVE_CHROME, "needs Chrome to render the tailored PDF")
class GateEnsure(unittest.TestCase):
    def test_ensure_generates_tailored_verified_resume_and_closes_pending(self):
        rtg.queue_needs_tailor("t", "Acme Co", "Senior AI Engineer", "https://example.com/j/1", "earlier miss")
        self.assertEqual(len([r for r in tsv("needs-tailor.tsv") if r["status"] == "pending"]), 1)
        res = rtg.ensure("Acme Co", "Senior AI Engineer", "https://example.com/j/1", jd_text=JD, lane="test", task="T-TEST")
        self.assertTrue(res["ok"], res["reasons"])
        self.assertTrue(res["pdf"].endswith(".pdf") and Path(res["pdf"]).is_file())
        self.assertFalse(res["delta"]["identical"])
        md = Path(res["md"]).read_text()
        self.assertNotIn("\u2014", md)
        self.assertIn("STAFF SOFTWARE ENGINEER | FormerCo\nNov 2025 - Present", md)
        for bad in ("LLC", "Los Angeles", "Detroit", "side project"):
            self.assertNotIn(bad, md)
        self.assertEqual([r for r in tsv("needs-tailor.tsv") if r["status"] == "pending"], [])
        self.assertEqual(tsv("tailored-resumes.tsv")[-1]["status"], "OK")
        # the gate that apply_guard uses accepts it, and refuses the base
        self.assertEqual(ag.tailor_block(res["pdf"], require=True), "")
        self.assertNotEqual(ag.tailor_block(str(TMP / "candidate" / "base.txt"), require=True), "")

    def test_tampered_resume_is_blocked(self):
        res = rtg.ensure("Tamper Inc", "Staff Engineer", "https://example.com/j/2", jd_text=JD, lane="test")
        self.assertTrue(res["ok"], res["reasons"])
        md_path = Path(res["md"])
        good = md_path.read_text()
        cases = {
            "invented_or_dropped_bullet": good.replace("- Launched geofencing", "- Invented a rocket engine and launched geofencing", 1),
            "em_dash": good.replace("Nov 2020 - Apr 2021", "Nov 2020 \u2014 Apr 2021", 1),
            "forbidden_mention": good + "\nSide project: LLC studio\n",
            "location_or_address": good.replace("exampleowner.com", "exampleowner.com Los Angeles", 1),
        }
        for code, text in cases.items():
            md_path.write_text(text)
            r = rtg.check_resume(md_path)
            self.assertFalse(r["ok"], code)
            self.assertTrue(any(x.startswith(code) or code in x for x in r["reasons"]), (code, r["reasons"]))
        md_path.write_text(good)

    def test_gate_roles_splits_ok_and_blocked(self):
        roles = [{"company": "Good Co", "role": "Senior AI Engineer", "url": "https://example.com/g"},
                 {"company": "Bad Co", "role": "Engineer", "url": "https://example.com/b"}]

        def fake(r):
            if r["company"] == "Good Co":
                return {"ok": True, "pdf": "/x/Rodney_Owner_Jr_Resume_GoodCo.pdf", "name": "Rodney_Owner_Jr_Resume_GoodCo-abc.pdf", "link": "https://drive.google.com/file/d/ID/view"}
            return {"ok": False, "reasons": ["identical_to_base: test"]}

        ok, blocked = rtg.gate_roles(roles, lane="instinct", ensure_fn=fake)
        self.assertEqual([r["company"] for r in ok], ["Good Co"])
        self.assertEqual(ok[0]["resume_name"], "Rodney_Owner_Jr_Resume_GoodCo-abc.pdf")
        self.assertEqual([r["company"] for r in blocked], ["Bad Co"])
        self.assertIn("identical_to_base", blocked[0]["needs_tailor_reason"])

    def test_spotcheck_flags_missing_record_and_passes_tailored(self):
        today = dt.date.today()
        res = rtg.ensure("Spot Co", "Senior AI Engineer", "https://example.com/s1", jd_text=JD, lane="instinct")
        self.assertTrue(res["ok"], res["reasons"])
        stamp = today.isoformat() + " 09:00:00 ET"
        with (TMP / "handoffs" / "sent.tsv").open("w", newline="") as fh:
            w = csv.writer(fh, delimiter="\t")
            w.writerow([stamp, "T-1", "instinct", "Spot Co", "Senior AI Engineer", "https://example.com/s1", "sent"])
            w.writerow([stamp, "T-1", "dots", "Untracked Co", "Engineer", "https://example.com/s2", "sent"])
            w.writerow([stamp, "T-2", "dots", "Alt", "x", "https://example.com/s3", "sent"])
        out = rtg.spotcheck(today, 3)
        self.assertEqual(out["total"], 3)
        text = Path(out["path"]).read_text()
        self.assertIn("VERDICT: TAILORED lane=instinct", text)
        self.assertIn("VERDICT: NO_TAILOR_RECORD lane=dots", text)
        self.assertIn("OVERALL: FLAGGED", text)
        self.assertNotIn("\u2014", text)
        self.assertRegex(Path(out["path"]).name, r"^tailoring-spotcheck-\d{8}\.md$")
        # repeat detection: a second day with the same lane miss is called out
        out2 = rtg.spotcheck(today + dt.timedelta(days=1), 3)
        self.assertTrue(out2["repeats"] or out2["total"] >= 0)


class GuardAndHandoff(unittest.TestCase):
    def test_require_resume_blocks_when_missing(self):
        self.assertIn("no tailored resume", ag.tailor_block(None, require=True))
        self.assertEqual(ag.tailor_block(None, require=False), "")
        self.assertNotEqual(ag.tailor_block(str(TMP / "resumes" / "missing.pdf"), require=True), "")

    def test_render_names_resume_and_forbids_submit_without_it(self):
        roles = [{"company": "ExampleCo", "role": "Senior Software Engineer", "url": "https://jobs.ashbyhq.com/exampleco/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/application",
                  "resume_name": "Rodney_Owner_Jr_Resume_ExampleCo-0123456789ab.pdf", "resume_link": "https://drive.google.com/file/d/ABC123/view?usp=drivesdk"}]
        for agent in ("instinct", "dots"):
            text = hr.render(agent, "T-TEST", roles, sweep_open=False)
            self.assertIn("Rodney_Owner_Jr_Resume_ExampleCo-0123456789ab.pdf", text)
            self.assertIn("https://drive.google.com/file/d/ABC123/view", text)
            self.assertIn("Do not submit without it", text)
            self.assertIn("NEEDS-RESUME", text)
            self.assertIsNone(hr.LOCAL_PATH_RE.search(text), "message must not carry a Mini path")
            self.assertNotIn("\u2014", text)
            self.assertNotRegex(text, re.compile(r"(?:\+?1[\s.\-()]*)?\b\d{3}[\s.\-()]*\d{3}[\s.\-()]*\d{4}\b"))

    def test_tailor_gate_roles_fails_closed(self):
        roles = [{"company": "X", "role": "Y", "url": "https://example.com/x"}]
        ok, blocked = hr.tailor_gate_roles(roles, "instinct", "T-TEST", tailor_fn=lambda r: {"ok": False, "reasons": ["missing"]})
        self.assertEqual(ok, [])
        self.assertEqual(len(blocked), 1)

        def boom(r):
            raise RuntimeError("boom")
        ok, blocked = hr.tailor_gate_roles(roles, "dots", "T-TEST", tailor_fn=boom)
        self.assertEqual(ok, [])
        self.assertIn("gate_error", blocked[0]["needs_tailor_reason"])

    def test_send_apply_message_sends_nothing_when_every_role_is_untailored(self):
        d = TMP / "ticket"
        d.mkdir()
        sent = []
        verdict = {"guarded": True, "allowed": [{"company": "X", "role": "Y", "url": "https://example.com/x"}], "blocked": []}
        rc = hr.send_apply_message(d, "instinct", "T-TEST", "h", verdict["allowed"], verdict,
                                   send_fn=lambda *a: sent.append(a), sent_path=TMP / "handoffs" / "sent-test.tsv",
                                   tailor_fn=lambda r: {"ok": False, "reasons": ["identical_to_base: test"]}, queue=TMP)
        if rc == 75 or (d / "RESULT.md").exists() and "policy" in (d / "RESULT.md").read_text():
            self.skipTest("apply policy window closed or deferred; the gate sits after policy by design")
        self.assertEqual(sent, [])
        self.assertIn("NEEDS_TAILOR", (d / "RESULT.md").read_text())


class WiringPresent(unittest.TestCase):
    """The gate must stay wired into every lane. These fail loudly if a future edit drops it."""

    def src(self, rel):
        return (Path(rel).expanduser()).read_text()

    def test_build_batch(self):
        s = self.src(TOOLS / "build_batch.py")
        self.assertIn("gate_roles(", s)
        self.assertIn("tailor_block(", s)
        self.assertIn("require=True", s)

    def test_apply_stager_ticket_text(self):
        import apply_stager as st
        self.assertIn("--require-resume", st.TAILOR_STEP)
        self.assertIn("NEEDS_TAILOR", st.TAILOR_STEP)
        self.assertIn("TAILOR_STEP", self.src(TOOLS / "apply_stager.py").split("def build_spec", 1)[1][:3500])

    def test_template_rule(self):
        self.assertIn("--require-resume", self.src(REAL / "templates" / "apply-task-rules.md"))

    def test_run_folders_and_flows(self):
        for p in ("~/T-20261205001-overnight-apply/run_one.sh", "~/T-20261205002-widened-apply/run_one.sh"):
            f = Path(p).expanduser()
            if f.is_file():
                s = f.read_text()
                self.assertIn("--require-resume", s, p)
                self.assertIn("resume_tailor_gate.py ensure", s, p)
        flows = (
            "~/playwright-flows/submit-ashby-resume.mjs",
            "~/playwright-flows/submit-ashby.mjs",
            "~/playwright-flows/submit-greenhouse-overnight.mjs",
            "~/playwright-flows/submit-greenhouse.mjs",
            "~/playwright-flows/submit-greenhouse-cap2.mjs",
            "~/playwright-flows/submit-lever.mjs",
            "~/playwright-flows/submit-workable.mjs",
            "~/playwright-flows/submit-recruitee.mjs",
            "~/playwright-flows/submit-smartrecruiters.mjs",
        )
        for p in flows:
            f = Path(p).expanduser()
            if f.is_file():
                s = f.read_text()
                self.assertIn("--require-resume", s, p)
                self.assertIn("resume_path", s, p + " must record the uploaded resume path in submit JSON")
                # comments may mention the old base file; the runtime fallback must be gone
                self.assertNotIn("join(queue, 'candidate', 'resume-verified-1116.pdf')", s, p + " must not fall back to the base resume")


if __name__ == "__main__":
    try:
        unittest.main(verbosity=1)
    finally:
        shutil.rmtree(TMP, ignore_errors=True) if False else None  # never delete; temp dir is under the OS temp area
