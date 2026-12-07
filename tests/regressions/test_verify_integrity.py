"""Incident class (Nov 22 2026 diagnostic, t1140u): "verified" meant a format-only script passed.
It passed 22 of 23 BLOCKED tasks, passed empty staging, demanded a fixed row count (5 vs 4), counted
work from before the no-Grok window, and a receipt email was recorded as an interview.

One test per false-positive pattern, plus the seven states and the dispatcher wiring:
  1 blocked-passes            BLOCKED + "PASS blocked-reported" must never be PASS
  2 empty-staging-passes      0 staged / 0 submitted / 0 sent is EMPTY, not PASS
  3 row-count mismatch        rows must match candidates.tsv, never a fixed minimum (5-vs-4)
  4 grok-window leakage       only rows launched and finished inside the no-Grok window count
  5 receipt-vs-interview      a receipt is not an interview; a draft is not a send
"""
import csv
import datetime as dt
import json
import os
import sys
from pathlib import Path

os.environ["VERIFY_GATE_NETWORK"] = "0"
os.environ["DELIVERY_AUDIT"] = "0"

from _rt import Base, dispatch_harness, make_task, TOOLS  # noqa: E402

if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
import verify_gate as vg  # noqa: E402

ET = dt.timezone(dt.timedelta(hours=-5))
SECTION = "## How we verified\n- fixture\n"
STORM8_RECEIPT = (
    "Hi Rodney,\n\nThanks for applying for the Senior Software Engineer role at Storm8. We're glad to see your "
    "interest in joining us.\n\nThis email confirms that we have received your application.\n\nOur recruitment team "
    "will review your details carefully and get back to you as soon as possible. While you wait, we invite you to "
    "explore the world of Storm8.\n\nLisa Stick\nSenior Talent Acquisition Partner\n")


def tsv(path, header, rows):
    with Path(path).open("w", newline="") as fh:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(header)
        w.writerows(rows)


def result(status, body):
    return f"STATUS: {status}\n\n{body}\n\n{SECTION}"


class BlockedNeverPasses(Base):
    def test_blocked_with_script_pass_is_blocked(self):
        folder = make_task(self.home, "T-7001", "github-pr-blocked", result=result("BLOCKED", "Vercel billing pause stopped the deploy."))
        g = vg.assess(folder)
        self.assertEqual(g["verdict"], "BLOCKED")
        self.assertEqual(g["states"]["blocked"]["value"], "yes")
        self.assertEqual(g["states"]["completed"]["value"], "no")
        self.assertEqual(g["states"]["independently_verified"]["value"], "no")
        final, _ = vg.final_verdict("BLOCKED", "PASS", folder)
        self.assertEqual(final, "BLOCKED", "a script PASS for a blocked result must not survive")

    def test_failed_or_missing_status_with_script_pass_is_fail(self):
        folder = make_task(self.home, "T-7002", "failed", result=result("FAILED", "crashed"))
        self.assertEqual(vg.final_verdict("FAILED", "PASS", folder)[0], "FAIL")
        empty = make_task(self.home, "T-7003", "noresult")
        self.assertEqual(vg.final_verdict("MISSING", "PASS", empty)[0], "FAIL")

    def test_script_fail_is_never_upgraded(self):
        folder = make_task(self.home, "T-7004", "generic", result=result("SUCCESS", "Wrote the report with real content here, long enough."))
        self.assertEqual(vg.final_verdict("SUCCESS", "FAIL", folder)[0], "FAIL")

    def test_dispatcher_records_blocked_not_pass_end_to_end(self):
        mod, events, launched, real = dispatch_harness(self.queue, self.home)
        folder = make_task(self.home, "T-7005", "blocked-e2e", result=result("BLOCKED", "Cannot proceed."))
        import json as _json
        (folder / "ATTEMPTS.json").write_text(_json.dumps([
            {"approach": f"route {i}", "result": "no"} for i in range(1, 6)
        ]) + "\n")
        (folder / "VERIFY.sh").write_text('#!/bin/bash\necho "PASS blocked-reported (not completion)"\nexit 0\n')
        mod.append(mod.LEDGER, ["T-7005", str(folder), mod.stamp(), "1"])
        real["verify"](mod.rows(mod.LEDGER), 0)
        row = [r for r in mod.rows(mod.OUTCOMES) if r and r[0] == "T-7005"][0]
        self.assertEqual((row[3], row[-1]), ("BLOCKED", "BLOCKED"))
        self.assertIn("VERDICT: BLOCKED", (mod.CLAIMED / "T-7005" / "verified.md").read_text())
        led = list(csv.DictReader((self.queue / "dispatch" / "task_states.tsv").open(), delimiter="\t"))
        self.assertEqual(led[0]["verdict"], "BLOCKED")
        self.assertEqual((led[0]["blocked"], led[0]["completed"], led[0]["independently_verified"]), ("yes", "no", "no"))
        self.assertFalse(any(e[1] == "attempt-requeued" for e in events), "a blocked task is not retried")


class EmptyNeverPasses(Base):
    def test_hunt_with_zero_staged_is_empty(self):
        folder = make_task(self.home, "T-7010", "pipeline-ahead-product-2230",
                           result=result("SUCCESS", "Screened 6 open issues; found 0 qualified new items and staged 0 tickets."))
        g = vg.assess(folder)
        self.assertEqual(g["verdict"], "EMPTY")
        self.assertEqual(g["states"]["completed"]["value"], "yes")
        self.assertEqual(g["states"]["independently_verified"]["value"], "no")
        self.assertEqual(vg.final_verdict("SUCCESS", "PASS", folder)[0], "EMPTY")

    def test_screening_report_rows_are_not_hunt_yield(self):
        # T-11274 shape: evidence/report.tsv lists the issues screened, none qualified, nothing staged.
        folder = make_task(self.home, "T-7017", "pipeline-ahead-product-2230",
                           result=result("SUCCESS", "Screened 6 open issues; found 0 qualified new items and staged 0 tickets."))
        (folder / "evidence").mkdir()
        tsv(folder / "evidence" / "report.tsv", ["issue", "verdict"], [["#1", "covered"], ["#2", "not ready"]])
        self.assertEqual(vg.assess(folder)["verdict"], "EMPTY")

    def test_hunt_claiming_tickets_that_do_not_exist_fails(self):
        os.environ["HOME"] = str(self.home)
        folder = make_task(self.home, "T-7011", "pipeline-ahead-jobs",
                           result=result("SUCCESS", "Found 2 new leads and staged 2 tickets, T-7098 and T-7099."))
        g = vg.assess(folder)
        self.assertEqual(g["verdict"], "FAIL")
        self.assertIn("none exist", " ".join(g["failures"]))

    def test_hunt_with_real_staged_ticket_is_verified(self):
        os.environ["HOME"] = str(self.home)  # ticket lookup honors HOME; Base restores it
        make_task(self.home, "T-7098", "staged-follow-up")
        folder = make_task(self.home, "T-7012", "pipeline-ahead-jobs",
                           result=result("SUCCESS", "Found 1 new lead and staged 1 headless ticket, T-7098."))
        g = vg.assess(folder)
        self.assertEqual(g["verdict"], "PASS")
        self.assertEqual(g["states"]["independently_verified"]["value"], "yes")

    def test_empty_artifact_cannot_satisfy_a_file_exists_check(self):
        folder = make_task(self.home, "T-7013", "weekly-analysis",
                           result=result("SUCCESS", "Analysis complete with enough words to be substantive, see the tsv."),
                           extra={"report.tsv": ""})
        (folder / "report.tsv").write_text("a\tb\n")  # header only
        g = vg.assess(folder)
        self.assertEqual(g["verdict"], "FAIL")
        self.assertIn("empty", " ".join(g["failures"]))

    def test_application_with_no_submissions_is_empty_and_never_retried(self):
        folder = make_task(self.home, "T-7014", "apply-sweep-x", result=result("SUCCESS", "0 applications submitted; 2 skipped."))
        tsv(folder / "apply.tsv", ["company", "role", "url", "status", "reason", "proof"],
            [["A", "r", "https://a/1", "skipped", "hybrid only", ""], ["B", "r", "https://b/1", "skipped", "salary below floor", ""]])
        g = vg.assess(folder)
        self.assertEqual((g["verdict"], g["states"]["independently_verified"]["value"]), ("EMPTY", "no"))

    def test_outreach_drafts_are_not_sends(self):
        folder = make_task(self.home, "T-7015", "outreach-x", result=result("SUCCESS", "Sent 3 emails to recruiters."))
        tsv(folder / "sent.tsv", ["gmail_draft_id", "to", "status", "message_id"],
            [["r-1", "contact-381e9b6e@example.com", "drafted", ""], ["r-2", "contact-c3775595@example.com", "drafted", ""], ["r-3", "contact-5cd8e160@example.com", "drafted", ""]])
        g = vg.assess(folder)
        self.assertEqual(g["verdict"], "FAIL")
        self.assertIn("claims 3 sent", " ".join(g["failures"]))
        self.assertTrue(g["no_retry"], "external actions are never auto-retried")

    def test_empty_stage_is_not_requeued(self):
        import attempts
        self.assertEqual(attempts.stage_for("SUCCESS", "EMPTY"), "EMPTY")
        self.assertEqual(attempts.stage_for("SUCCESS", "PASS"), "VERIFIED")
        self.assertEqual(attempts.stage_for("BLOCKED", "BLOCKED"), "BLOCKED")
        folder = make_task(self.home, "T-7016", "empty", result=result("SUCCESS", "x"))
        (folder / "VERIFIED.md").write_text("VERDICT: EMPTY\nMethod: script\n")
        self.assertEqual(attempts.verified_status(folder, "SUCCESS"), "EMPTY")
        stage = attempts.after_finish(self.queue, "T-7016", folder, "2026-11-22T01:00:00-05:00", "2026-11-22T01:05:00-05:00",
                                      "SUCCESS", "script", 1, "EMPTY", "empty")
        self.assertEqual(stage, "EMPTY")
        self.assertFalse(list((self.queue / "ready").iterdir()), "no retry was queued")


class RowCountMustMatchCandidates(Base):
    def _apply_task(self, tid, n_cand, rows, body):
        folder = make_task(self.home, tid, "apply-sweep-1122-x", result=result("SUCCESS", body))
        tsv(folder / "candidates.tsv", ["company", "title", "location", "url"],
            [[f"Co{i}", "Eng", "US", f"https://j/{i}"] for i in range(n_cand)])
        tsv(folder / "apply.tsv", ["company", "role", "url", "category", "submitted", "proof", "status", "reason"], rows)
        return folder

    def test_four_candidates_four_rows_passes_where_fixed_five_failed(self):
        rows = [["Co0", "Eng", "https://j/0", "gh", "yes", "evidence/c0.png; Gmail 1a0000000000001a", "applied", ""],
                ["Co1", "Eng", "https://j/1", "gh", "no", "", "skipped", "required Java depth"],
                ["Co2", "Eng", "https://j/2", "gh", "no", "", "skipped", "already submitted"],
                ["Co3", "Eng", "https://j/3", "gh", "yes", "Gmail 1a0000000000001b", "applied", ""]]
        folder = self._apply_task("T-7020", 4, rows, "2 applications submitted, 2 skipped.")
        g = vg.assess(folder)
        self.assertEqual(g["verdict"], "PASS", g["failures"])
        self.assertEqual(g["states"]["independently_verified"]["value"], "yes")
        self.assertEqual(g["states"]["economically_productive"]["value"], "no", "a receipt is not a reply or an interview")

    def test_candidate_without_a_row_fails(self):
        rows = [["Co0", "Eng", "https://j/0", "gh", "no", "", "skipped", "r"], ["Co1", "Eng", "https://j/1", "gh", "no", "", "skipped", "r"],
                ["Co2", "Eng", "https://j/2", "gh", "no", "", "skipped", "r"]]
        g = vg.assess(self._apply_task("T-7021", 4, rows, "0 applications submitted."))
        self.assertEqual(g["verdict"], "FAIL")
        self.assertIn("1 of 4 candidates", " ".join(g["failures"]))

    def test_more_rows_than_candidates_fails(self):
        rows = [[f"Co{i}", "Eng", f"https://j/{i}", "gh", "no", "", "skipped", "r"] for i in range(5)]
        g = vg.assess(self._apply_task("T-7022", 4, rows, "0 applications submitted."))
        self.assertEqual(g["verdict"], "FAIL")
        self.assertIn("5 rows but candidates.tsv lists 4", " ".join(g["failures"]))

    def test_claiming_five_submissions_with_four_rows_fails(self):
        rows = [[f"Co{i}", "Eng", f"https://j/{i}", "gh", "yes", f"Gmail 1a202d108510df7{i}", "applied", ""] for i in range(4)]
        g = vg.assess(self._apply_task("T-7023", 4, rows, "5 applications submitted."))
        self.assertEqual(g["verdict"], "FAIL")
        self.assertIn("claims 5 submitted", " ".join(g["failures"]))

    def test_applied_without_receipt_fails(self):
        rows = [["Co0", "Eng", "https://j/0", "gh", "yes", "https://j/0", "applied", ""]]
        g = vg.assess(self._apply_task("T-7024", 1, rows, "1 application submitted."))
        self.assertEqual(g["verdict"], "FAIL")
        self.assertIn("without receipt", " ".join(g["failures"]))


class GrokWindowLeakage(Base):
    def _window(self):
        st = self.queue / "state"
        st.mkdir(exist_ok=True)
        (st / "endurance_window.json").write_text(json.dumps({"start": "2026-11-21T22:30:00-05:00", "end": "2026-11-22T05:00:00-05:00"}))
        (st / "endurance-no-grok.stdout.log").write_text(
            json.dumps({"action": "start", "created": True, "at": "2026-11-21 22:30:04 ET"}) + "\n" +
            json.dumps({"action": "stop", "removed": True, "at": "2026-11-22 05:00:05 ET"}) + "\n")

    def test_windows_come_from_the_flag_log(self):
        self._window()
        w = vg.grok_windows(self.queue)
        self.assertEqual(len(w), 1)
        self.assertEqual((w[0][0].hour, w[0][0].minute), (22, 30))
        self.assertTrue(vg.in_window("2026-11-22T01:00:00-05:00", w))
        self.assertFalse(vg.in_window("2026-11-21T22:15:00-05:00", w), "10:15 PM was Grok-active time")

    def test_rows_before_the_flag_or_grok_assisted_do_not_count(self):
        self._window()
        s, e = "2026-11-21T22:30:00-05:00", "2026-11-22T05:00:00-05:00"
        rows = [
            {"key": "T-1", "launched": "2026-11-21T22:05:00-05:00", "finished": "2026-11-21T22:25:00-05:00"},   # wholly before
            {"key": "T-2", "launched": "2026-11-21T22:20:00-05:00", "finished": "2026-11-21T22:40:00-05:00"},   # straddles the start
            {"key": "T-3", "launched": "2026-11-22T01:00:00-05:00", "finished": "2026-11-22T01:10:00-05:00", "grok_assisted": True},
            {"key": "T-4", "launched": "2026-11-22T01:00:00-05:00", "finished": "2026-11-22T01:10:00-05:00"},   # counts
            {"key": "T-5", "launched": "2026-11-22T04:50:00-05:00", "finished": "2026-11-22T05:10:00-05:00"},   # ends after
        ]
        counted, excluded = vg.window_count(rows, s, e)
        self.assertEqual([r["key"] for r in counted], ["T-4"])
        self.assertEqual({r["key"] for r, _ in excluded}, {"T-1", "T-2", "T-3", "T-5"})

    def test_origin_grok_provenance_is_grok_assisted(self):
        a = make_task(self.home, "T-7030", "x", extra={"PROVENANCE": "origin=grok\nscript=x\n"})
        b = make_task(self.home, "T-7031", "y", extra={"PROVENANCE": "origin=mini\nscript=headless_guard.py\n"})
        c = make_task(self.home, "T-7032", "z", extra={"PROVENANCE": "origin=grok-monitor\n"})
        self.assertTrue(vg.grok_assisted(a))
        self.assertFalse(vg.grok_assisted(b))
        self.assertTrue(vg.grok_assisted(c))

    def test_window_report_recounts_without_leaked_rows(self):
        self._window()
        def row(key, launched, finished, ga="no"):
            f = vg._parse(finished)
            return {"key": key, "task_id": key, "attempt": 1, "launched": launched, "finished": finished, "work_type": "generic",
                    "verdict": "PASS", "result_status": "SUCCESS", "grok_assisted": ga, "in_no_grok_window": "yes", "source": "live",
                    **{n: "no" for n in vg.STATE_NAMES}}
        vg._append_ledger(self.queue, [
            row("T-1", "2026-11-21T22:05:00-05:00", "2026-11-21T22:25:00-05:00"),
            row("T-2", "2026-11-21T22:20:00-05:00", "2026-11-21T22:40:00-05:00"),
            row("T-3", "2026-11-22T01:00:00-05:00", "2026-11-22T01:10:00-05:00", ga="yes"),
            row("T-4", "2026-11-22T01:00:00-05:00", "2026-11-22T01:10:00-05:00"),
        ])
        rep = vg.window_report(self.queue, dt.datetime(2026, 11, 21, 22, 0), dt.datetime(2026, 11, 22, 5, 0))
        self.assertEqual(rep["rows"], 4)
        self.assertEqual(rep["no_grok"]["counted"], 1, rep["no_grok"])
        self.assertEqual(rep["no_grok"]["excluded"].get("excluded_grok_assisted"), 1)
        self.assertEqual(rep["no_grok"]["excluded"].get("excluded_launched_before_window"), 1)
        self.assertEqual(rep["no_grok"]["excluded"].get("excluded_finished_outside_window"), 1)

    def test_morning_proof_does_not_count_blocked_as_verified(self):
        from _rt import write_events
        import capacity_guardian as cg
        now = dt.datetime(2026, 11, 22, 4, 50, tzinfo=ET)
        write_events(self.queue, [
            (dt.datetime(2026, 11, 22, 1, 0), "T-1", "dispatch-verified", "status=BLOCKED method=script seconds=0.03 verdict=BLOCKED"),
            (dt.datetime(2026, 11, 22, 1, 1), "T-2", "dispatch-verified", "status=SUCCESS method=script seconds=0.03 verdict=EMPTY"),
            (dt.datetime(2026, 11, 22, 1, 2), "T-3", "dispatch-verified", "status=SUCCESS method=script seconds=0.03 verdict=PASS")])
        rep = cg.build_morning_proof(self.queue, now=now, docs_fn=lambda *a, **k: {"rows": [], "stale": False})
        self.assertEqual(rep["verified"], 1)
        self.assertIn("verification", rep)


class ReceiptIsNotInterview(Base):
    def test_storm8_receipt_is_a_receipt(self):
        c = vg.classify_inbound("Welcome to your recruitment journey with Storm8", STORM8_RECEIPT)
        self.assertEqual(c["kind"], "receipt")
        self.assertFalse(c["interview"], "'we invite you to explore' is not an interview invitation")

    def test_real_invitations_and_boilerplate(self):
        self.assertTrue(vg.classify_inbound("Next steps", "We'd like to schedule a 30 minute call with you. Here is my calendly.com/x")["interview"])
        self.assertTrue(vg.classify_inbound("Interview", "We would like to invite you to an interview with the hiring manager.")["interview"])
        self.assertFalse(vg.classify_inbound("Thanks for applying", "We received your application. If we would like to interview you we will reach out.")["interview"])
        self.assertEqual(vg.classify_inbound("Update", "Unfortunately we will not be moving forward.")["kind"], "rejection")

    def test_jobs_row_with_interview_stage_and_only_a_receipt_is_flagged(self):
        row = {"Status": "Applied", "Stage": "Interview requested", "Last update": "2026-11-21", "Applied date": "2026-11-22",
               "Recruiter reply": "TRUE", "Interview process": "TRUE"}
        probs = vg.jobs_row_problems(row, [{"subject": "Welcome", "body": STORM8_RECEIPT}])
        text = " ".join(probs)
        self.assertIn("without an inbound interview request", text)
        self.assertIn("only inbound mail is a receipt", text)
        self.assertIn("precedes Applied date", text)
        ok = vg.jobs_row_problems({"Stage": "Interview requested", "Interview process": "TRUE"},
                                  [{"subject": "Chat?", "body": "Could we schedule a call this week?"}])
        self.assertEqual(ok, [])

    def test_receipt_never_advances_the_stage(self):
        self.assertEqual(vg.stage_after_signal("Applied", "receipt"), "Applied")
        self.assertEqual(vg.stage_after_signal("Applied", "interview"), "Interview requested")

    def _screen_apply(self, tid, rows):
        folder = make_task(self.home, tid, "screen-apply-storm8-senior-software-engineer",
                           result=result("SUCCESS", "Applied to Storm8 Senior Software Engineer. Confirmed receipt 1a0000000000001c."))
        (folder / "evidence").mkdir()
        (folder / "evidence" / "gmail-receipt.txt").write_text(STORM8_RECEIPT)
        (folder / "evidence" / "storm8-confirmation.png").write_bytes(b"png")
        tsv(folder / "pending-jobs-update.tsv", ["task_id", "sheet", "tab", "row_or_key", "field", "value", "recorded_at_et"],
            [[tid, "jobs", "Jobs", "https://storm8/job", f, v, "t"] for f, v in rows])
        return folder

    def test_screen_apply_with_receipt_passes_but_is_not_an_interview(self):
        folder = self._screen_apply("T-7040", [("Status", "Applied"), ("Confirmation", "https://mail.google.com/mail/u/0/#all/1a0000000000001c")])
        g = vg.assess(folder)
        self.assertEqual(g["verdict"], "PASS", g["failures"])
        self.assertEqual(g["states"]["independently_verified"]["value"], "yes")
        self.assertEqual(g["states"]["economically_productive"]["value"], "no")

    def test_screen_apply_that_sets_interview_fields_from_a_receipt_fails(self):
        folder = self._screen_apply("T-7041", [("Status", "Applied"), ("Confirmation", "https://mail.google.com/mail/u/0/#all/1a0000000000001c"),
                                               ("Stage", "Interview requested"), ("Recruiter reply", "TRUE"), ("Interview process", "TRUE")])
        g = vg.assess(folder)
        self.assertEqual(g["verdict"], "FAIL")
        self.assertIn("a receipt is not an interview", " ".join(g["failures"]))

    def test_screen_apply_applied_without_receipt_fails(self):
        folder = self._screen_apply("T-7042", [("Status", "Applied"), ("Confirmation", "https://job-board/x")])
        for p in (folder / "evidence").glob("*"):
            p.unlink()
        folder2 = make_task(self.home, "T-7043", "screen-apply-y", result=result("SUCCESS", "Applied to Y Corp."))
        tsv(folder2 / "pending-jobs-update.tsv", ["task_id", "sheet", "tab", "row_or_key", "field", "value", "recorded_at_et"],
            [["T-7043", "jobs", "Jobs", "k", "Status", "Applied", "t"], ["T-7043", "jobs", "Jobs", "k", "Confirmation", "https://y/apply", "t"]])
        self.assertEqual(vg.assess(folder2)["verdict"], "FAIL")


class IntentFromSlugOnly(Base):
    def test_triage_task_with_merge_boilerplate_has_no_merge_intent(self):
        t = make_task(self.home, "T-7060", "phantom-open-pr-ci-triage-1121-2238", result=result("SUCCESS", "Triaged."))
        (t / "TASK.md").write_text("Rules: merge PRs when CI is green and report the result.\n")
        self.assertFalse(vg.merge_intent(t))
        self.assertTrue(vg.merge_intent(make_task(self.home, "T-7061", "screenhawk-live-verify-fix-merge-1121-2245")))


class StatesAndWiring(Base):
    def test_seven_states_are_recorded_for_every_verdict(self):
        folder = make_task(self.home, "T-7050", "generic-report", result=result("SUCCESS", "A substantive report with enough content to count as written."))
        row = vg.record(self.queue, "T-7050", folder, "2026-11-22T01:00:00-05:00", launched="2026-11-22T00:50:00-05:00")
        for name in vg.STATE_NAMES:
            self.assertIn(row[name], ("yes", "no", "n/a"), name)
        saved = json.loads((folder / "STATES.json").read_text())
        self.assertEqual(set(saved["states"]), set(vg.STATE_NAMES))
        self.assertEqual(saved["states"]["independently_verified"]["value"], "no", "format-only checks are not independent verification")
        vg.record(self.queue, "T-7050", folder, "2026-11-22T01:00:00-05:00")
        led = list(csv.DictReader((self.queue / "dispatch" / "task_states.tsv").open(), delimiter="\t"))
        self.assertEqual(len(led), 1, "ledger rows are written once per key and finish time")
        self.assertEqual(led[0]["attempt"], "1")

    def test_distribution_needs_a_live_url_and_content_check(self):
        folder = make_task(self.home, "T-7051", "vouch-listing", result=result("SUCCESS", "Listed on Example."))
        tsv(folder / "listings.tsv", ["platform", "status", "url", "evidence", "details"], [["Example", "live", "https://example.com/vouch", "e.png", "ok"]])
        self.assertEqual(vg.assess(folder)["verdict"], "FAIL")  # no content-check.tsv
        tsv(folder / "content-check.tsv", ["field", "match", "fixed"], [["name", "yes", ""]])
        g = vg.assess(folder)
        self.assertEqual(g["verdict"], "PASS", g["failures"])
        self.assertEqual(g["states"]["deployed"]["value"], "yes")
        self.assertEqual(g["states"]["economically_productive"]["value"], "no")

    def test_check_task_evidence_reports_gate_failures(self):
        import check_task_evidence as cte
        folder = make_task(self.home, "T-7052", "outreach-y", result=result("SUCCESS", "Sent 2 emails."))
        tsv(folder / "sent.tsv", ["to", "status", "message_id"], [["contact-381e9b6e@example.com", "drafted", ""]])
        self.assertTrue(any("claims 2 sent" in f for f in cte.check(folder)))

    def test_board_text_states_what_the_verdict_is_worth(self):
        folder = make_task(self.home, "T-7053", "empty-hunt", result=result("SUCCESS", "Found 0 and staged 0 tickets."))
        vg.record(self.queue, "T-7053", folder, "2026-11-22T01:00:00-05:00")
        self.assertIn("EMPTY", vg.board_tag(folder))

    def test_dispatcher_gate_overrides_a_passing_script_for_empty_work(self):
        mod, events, launched, real = dispatch_harness(self.queue, self.home)
        folder = make_task(self.home, "T-7054", "pipeline-ahead-revenue-2230",
                           result=result("SUCCESS", "Found 0 qualified items and staged 0 tickets."))
        mod.append(mod.LEDGER, ["T-7054", str(folder), mod.stamp(), "1"])
        real["verify"](mod.rows(mod.LEDGER), 0)
        row = [r for r in mod.rows(mod.OUTCOMES) if r and r[0] == "T-7054"][0]
        self.assertEqual((row[3], row[-1]), ("SUCCESS", "EMPTY"))
        self.assertTrue(any(e[1] == "verify-gate-override" for e in events))


if __name__ == "__main__":
    from _rt import run
    run()
