#!/usr/bin/env python3
"""Five delivery states with type-matched functional verification (Nov 21 2026).

States: 1 opened/created, 2 merged/accepted, 3 deployed/published, 4 functionally
verified, 5 measurable user or economic result. Each is verified, unverified or n/a.
A later state is never inferred from an earlier one. PR success, green CI, Vercel
READY and HTTP 200 never set state 4 on their own. Missing evidence stays
unverified. Covers the 8 overnight overclaims plus the general patterns.
"""
import json
import os
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from _rt import AQ, TOOLS, make_env, make_task

sys.path.insert(0, str(TOOLS))
os.environ["DELIVERY_AUDIT"] = "0"
import delivery_outcomes as d  # noqa: E402
import check_task_evidence as ev  # noqa: E402
import batch_report as br  # noqa: E402
import board_reconcile as bd  # noqa: E402
import capacity_guardian as cg  # noqa: E402


def pr_ev(url, merged=True, base="main", sha="7e3bcf5d4d5f", state=None, files=None):
    pr = {"url": url, "merged": merged, "merge_sha": sha if merged else "", "base": base, "default_branch": "main"}
    if state:
        pr["state"] = state
    return {"pr": pr, "files": files or []}


def prod_ready(ev_, sha="9999999aaaaa"):
    ev_["deploy"] = {"environment": "Production", "state": "READY", "sha": sha, "contains_commit": True}
    return ev_


def func(check, target="production", **kw):
    f = {"check": check, "passed": True, "target": target, "collected_by": "verifier",
         "link": "https://example.test/evidence", "detail": "ok", "criteria_met": [], "matched": [], "relevant_tests": []}
    f.update(kw)
    return f


TASK_UI = "# T\n\nAcceptance criteria:\n- homepage shows the communities panel\n- /communities link works\n"
U = "https://github.com/rodneyg/%s/pull/%s"


class EightOvernightClaims(unittest.TestCase):
    """Each case is a real overnight claim and what the evidence actually supported."""

    def test_ai_research_2_3_docs_pr_claimed_live(self):
        url = U % ("AI-Research-2", 3)
        text = f"STATUS: SUCCESS\nOpened and merged {url}. Slow Burn docs are live.\n"
        e = pr_ev(url, sha="48ac3b7e313c", files=["CHANGELOG.md", "README.md"])
        fs = d.five_states(text, e)
        self.assertEqual(fs["category"], "docs")
        self.assertEqual(fs["merged"]["status"], "verified")
        self.assertEqual(fs["deployed"]["status"], "n/a")
        self.assertEqual(fs["functional"]["status"], "unverified")
        self.assertTrue(fs["overclaims"])
        # intended content found at the documented location is what verifies docs
        e["functional"] = func("doc_content", target="default_branch", matched=["CHANGELOG.md", "README.md"])
        self.assertEqual(d.five_states(text, e)["functional"]["status"], "verified")

    def test_ai_research_3_2_docs_pr_claimed_live(self):
        url = U % ("AI-Research-3", 2)
        text = f"STATUS: SUCCESS\nSquash-merged {url}. Live at https://ai-research-3.vercel.app/\n"
        fs = d.five_states(text, pr_ev(url, sha="ed47a5ffa989", files=["README.md", "docs/CHANGELOG.md"]))
        self.assertEqual(fs["category"], "docs")
        self.assertEqual(fs["functional"]["status"], "unverified")
        self.assertTrue(fs["overclaims"])

    def test_phantom_51_install_script_claimed_live_on_wrong_site(self):
        url = U % ("Phantom", 51)
        text = f"STATUS: SUCCESS\nMerged {url}; live at https://phantom-personal.vercel.app/ HTTP 200.\n"
        e = pr_ev(url, sha="9f455eb59969", files=["install.sh", "QUICKSTART.md"])
        e["live"] = {"url": "https://phantom-personal.vercel.app/", "http_status": 200, "body_ok": True}
        fs = d.five_states(text, e)
        self.assertNotEqual(fs["category"], "ui")
        self.assertEqual(fs["deployed"]["status"], "n/a")
        self.assertNotEqual(fs["functional"]["status"], "verified")  # a site 200 is not proof of an installer
        self.assertTrue(fs["overclaims"])

    def test_safedose_551_open_pr_claimed_merged_and_live(self):
        url = U % ("SafeDose", 551)
        text = f"STATUS: SUCCESS\nMerged {url} and verified live.\n"
        fs = d.five_states(text, pr_ev(url, merged=False, state="OPEN", files=["tests/guardrails.test.ts"]))
        self.assertEqual(fs["opened"]["status"], "verified")
        self.assertEqual(fs["merged"]["status"], "unverified")
        self.assertEqual(fs["functional"]["status"], "unverified")
        self.assertTrue(fs["overclaims"])

    def test_safedose_566_draft_claimed_live(self):
        url = U % ("SafeDose", 566)
        text = f"STATUS: SUCCESS\nOpened {url}. Live in production.\n"
        fs = d.five_states(text, pr_ev(url, merged=False, state="OPEN", files=["tests/billing.test.ts"]))
        self.assertEqual(fs["merged"]["status"], "unverified")
        self.assertTrue(fs["overclaims"])

    def test_safedose_588_closed_unmerged_claimed_live(self):
        url = U % ("SafeDose", 588)
        text = f"STATUS: SUCCESS\n{url}\nNext prescribed dose is live.\n"
        e = pr_ev(url, merged=False, state="CLOSED", base="t-safedose-protocol-scheduler-368", files=["src/components/Dose.tsx"])
        e["live"] = {"url": "https://safedose.exampleowner.com/", "http_status": 200, "body_ok": True}
        fs = d.five_states(text, e, task_md=TASK_UI)
        self.assertEqual(fs["merged"]["status"], "unverified")
        self.assertEqual(fs["deployed"]["status"], "unverified")
        self.assertEqual(fs["functional"]["status"], "unverified")
        self.assertTrue(fs["overclaims"])

    def test_vouch_77_draft_pr_url_used_as_live_url(self):
        url = U % ("vouch", 77)
        text = f"STATUS: SUCCESS\nLive: {url}\n"
        fs = d.five_states(text, pr_ev(url, merged=False, state="OPEN", files=["src/web/hn.tsx"]))
        self.assertEqual(fs["merged"]["status"], "unverified")
        self.assertEqual(fs["functional"]["status"], "unverified")
        self.assertFalse(fs["reachable"])
        self.assertEqual(d.distribution_status_from_result(text, url=url), "queued")

    def test_vouch_94_merged_to_non_default_branch(self):
        url = U % ("vouch", 94)
        text = f"STATUS: SUCCESS\nSquash-merged {url} at b4309b9bff0e. Embed placement live.\n"
        e = pr_ev(url, base="t-vouch-embeddable-badge", sha="b4309b9bff0e", files=["src/web/app.ts", "tests/product-events.test.ts"])
        fs = d.five_states(text, e)
        self.assertEqual(fs["merged"]["status"], "unverified")
        self.assertEqual(fs["deployed"]["status"], "unverified")
        self.assertEqual(fs["functional"]["status"], "unverified")
        self.assertTrue(fs["overclaims"])


class GeneralPatterns(unittest.TestCase):
    URL = U % ("vouch", 141)

    def merged_ui(self):
        return prod_ready(pr_ev(self.URL, files=["src/web/public-pages.ts"]))

    def test_ready_and_http_200_never_set_functional(self):
        e = self.merged_ui()
        e["live"] = {"url": "https://vouch.exampleowner.com/", "http_status": 200, "body_ok": True}
        fs = d.five_states(f"STATUS: SUCCESS\n{self.URL}\n", e, task_md=TASK_UI)
        self.assertEqual(fs["category"], "ui")
        self.assertEqual(fs["merged"]["status"], "verified")
        self.assertEqual(fs["deployed"]["status"], "verified")
        self.assertEqual(fs["functional"]["status"], "unverified")
        self.assertTrue(fs["reachable"])

    def test_non_functional_checks_do_not_verify(self):
        for check in sorted(d.NOT_FUNCTIONAL_CHECKS):
            e = self.merged_ui()
            e["functional"] = func(check)
            fs = d.five_states(f"{self.URL}\n", e, task_md=TASK_UI)
            self.assertEqual(fs["functional"]["status"], "unverified", check)

    def test_ui_needs_dom_check_against_every_criterion(self):
        e = self.merged_ui()
        e["functional"] = func("ui_dom", criteria_met=["homepage shows the communities panel"])
        self.assertEqual(d.five_states(f"{self.URL}\n", e, task_md=TASK_UI)["functional"]["status"], "unverified")
        e["functional"] = func("ui_dom", criteria_met=["homepage shows the communities panel", "/communities link works"])
        fs = d.five_states(f"{self.URL}\n", e, task_md=TASK_UI)
        self.assertEqual(fs["functional"]["status"], "verified")
        self.assertEqual(fs["result"]["status"], "unverified")  # no measured user result yet

    def test_criteria_come_from_task_md_not_executor_text(self):
        e = self.merged_ui()
        e["functional"] = func("ui_dom", criteria_met=["everything works"])
        fs = d.five_states("STATUS: SUCCESS\nAcceptance criteria:\n- everything works\n" + self.URL, e, task_md=TASK_UI)
        self.assertEqual(fs["functional"]["status"], "unverified")
        self.assertEqual(d.five_states(self.URL, e, task_md="")["functional"]["status"], "unverified")

    def test_wrong_type_check_and_executor_collected_check_do_not_verify(self):
        e = self.merged_ui()
        e["functional"] = func("native_build", criteria_met=d.extract_criteria(TASK_UI))
        self.assertEqual(d.five_states(self.URL, e, task_md=TASK_UI)["functional"]["status"], "unverified")
        e["functional"] = func("ui_dom", criteria_met=d.extract_criteria(TASK_UI), collected_by="executor")
        self.assertEqual(d.five_states(self.URL, e, task_md=TASK_UI)["functional"]["status"], "unverified")
        e["functional"] = func("ui_dom", target="preview", criteria_met=d.extract_criteria(TASK_UI))
        self.assertEqual(d.five_states(self.URL, e, task_md=TASK_UI)["functional"]["status"], "unverified")

    def test_backend_api_probe(self):
        e = prod_ready(pr_ev(U % ("vouch", 142), files=["server/product-events.ts"]))
        task = "Acceptance:\n- POST /api/events accepts docs_embed_view\n"
        e["functional"] = func("api_probe", criteria_met=["POST /api/events accepts docs_embed_view"])
        fs = d.five_states("x", e, task_md=task)
        self.assertEqual(fs["category"], "backend")
        self.assertEqual(fs["functional"]["status"], "verified")

    def test_native_green_tests_only_and_website_200_is_not_enough(self):
        e = pr_ev(U % ("SafeDose", 519), files=["ios/Podfile", "android/app/build.gradle"])
        e["live"] = {"url": "https://safedose.exampleowner.com/", "http_status": 200, "body_ok": True}
        fs = d.five_states("x", e, task_md="Acceptance:\n- native build passes\n")
        self.assertEqual(fs["category"], "native")
        self.assertEqual(fs["deployed"]["status"], "n/a")
        self.assertEqual(fs["functional"]["status"], "unverified")
        e["functional"] = func("native_build", target="ci", criteria_met=["native build passes"])
        self.assertEqual(d.five_states("x", e, task_md="Acceptance:\n- native build passes\n")["functional"]["status"], "verified")

    def test_tests_infra_needs_relevant_tests_named(self):
        e = pr_ev(U % ("SafeDose", 626), files=["tests/photoscan.integration.test.ts"])
        e["functional"] = func("ci_tests", target="ci")
        self.assertEqual(d.five_states("x", e)["functional"]["status"], "unverified")
        e["functional"] = func("ci_tests", target="ci", relevant_tests=["photoscan.integration"])
        fs = d.five_states("x", e)
        self.assertEqual(fs["category"], "tests_infra")
        self.assertEqual(fs["functional"]["status"], "verified")
        self.assertEqual(fs["deployed"]["status"], "n/a")

    def test_distribution_needs_published_listing_content(self):
        text = "STATUS: SUCCESS\nSubmitted to the directory. Listing live.\n"
        fs = d.five_states(text, {"category": "distribution"})
        self.assertEqual(fs["deployed"]["status"], "unverified")
        self.assertEqual(fs["functional"]["status"], "unverified")
        self.assertTrue(fs["overclaims"] or fs["functional"]["status"] == "unverified")
        e = {"category": "distribution", "published": {"url": "https://example.com/listing/vouch", "content_ok": True},
             "functional": func("listing_content", target="public", criteria_met=["listing names Vouch"])}
        fs = d.five_states(text, e, task_md="Acceptance:\n- listing names Vouch\n")
        self.assertEqual(fs["deployed"]["status"], "verified")
        self.assertEqual(fs["functional"]["status"], "verified")

    def test_external_action_needs_receipt(self):
        fs = d.five_states("STATUS: SUCCESS\nSent the application.\n", {"category": "external"})
        self.assertEqual(fs["functional"]["status"], "unverified")

    def test_success_text_claims_do_not_upgrade(self):
        text = "STATUS: SUCCESS\nVerified working in production. Everything works.\n"
        fs = d.five_states(text, {})
        self.assertEqual(fs["functional"]["status"], "unverified")
        self.assertTrue(fs["overclaims"])
        self.assertTrue(d.success_claim_failures(text))

    def test_measurable_result_requires_metric_and_source(self):
        e = self.merged_ui()
        e["result"] = {"metric": "signups", "value": 0}
        self.assertEqual(d.five_states("x", e)["result"]["status"], "unverified")
        e["result"] = {"metric": "signups", "value": 3, "link": "https://example.test/analytics"}
        self.assertEqual(d.five_states("x", e)["result"]["status"], "verified")

    def test_preview_deploy_is_not_production(self):
        e = pr_ev(self.URL, files=["src/web/public-pages.ts"])
        e["deploy"] = {"environment": "Preview", "state": "READY", "sha": "7e3bcf5d4d5f", "contains_commit": True}
        self.assertEqual(d.five_states(self.URL, e)["deployed"]["status"], "unverified")

    def test_categorize_by_changed_files_not_executor_words(self):
        self.assertEqual(d.categorize(["README.md"], "ships a new UI"), "docs")
        self.assertEqual(d.categorize(["src/web/app.tsx"]), "ui")
        self.assertEqual(d.categorize(["server/app.ts"]), "backend")
        self.assertEqual(d.categorize(["ios/App.swift"]), "native")
        self.assertEqual(d.categorize(["tests/a.test.ts"]), "tests_infra")
        self.assertEqual(d.categorize(["docs/shot.png", "README.md"]), "docs")

    def test_cache_key_changes_with_commit(self):
        self.assertNotEqual(d.cache_key("ui", "o/r", "aaaaaaaaaaaa", "b"), d.cache_key("ui", "o/r", "cccccccccccc", "b"))


class Consumers(unittest.TestCase):
    """RESULT handling, Task Board, batch_report, distribution log and morning proof share definitions."""

    def folder_with_delivery(self, home, tid="T-1301", merged=True, functional=True):
        url = U % ("vouch", 141)
        e = prod_ready(pr_ev(url, merged=merged, files=["src/web/public-pages.ts"]))
        if functional:
            e["functional"] = func("ui_dom", criteria_met=d.extract_criteria(TASK_UI))
        folder = make_task(home, tid, slug="vouch-home", result=f"STATUS: SUCCESS\nMerged {url}\n",
                           extra={"TASK.md": TASK_UI,
                                  "DELIVERY.json": json.dumps({"collected_by": "delivery_outcomes.audit", "prs": [{"pr": url, "evidence": e}]})})
        return folder

    def test_task_delivery_reads_verifier_evidence(self):
        root, home, queue = make_env()
        fs = d.task_delivery(self.folder_with_delivery(home))
        self.assertEqual(fs["functional"]["status"], "verified")
        self.assertIn("functional=yes", fs["summary"])

    def test_task_delivery_without_evidence_is_conservative(self):
        root, home, queue = make_env()
        folder = make_task(home, "T-1302", slug="x", result=f"STATUS: SUCCESS\nMerged {U % ('vouch', 141)}. Live and working.\n")
        fs = d.task_delivery(folder)
        self.assertEqual(fs["merged"]["status"], "unverified")
        self.assertEqual(fs["functional"]["status"], "unverified")
        self.assertIn("OVERSTATED", fs["summary"])

    def test_batch_report_row_has_five_state_columns(self):
        root, home, queue = make_env()
        self.folder_with_delivery(home, "T-1301")
        old = br.HOME
        br.HOME = home
        try:
            row = br.report(1301)
        finally:
            br.HOME = old
        text = "\t".join(str(c) for c in row)
        self.assertIn("ui", text)
        self.assertIn("verified https://example.test/evidence", text)

    def test_check_task_evidence_rejects_claim_without_collected_evidence(self):
        root, home, queue = make_env()
        folder = make_task(home, "T-1303", slug="claim", result=f"STATUS: SUCCESS\nMerged {U % ('vouch', 94)} and verified live in production.\n")
        self.assertTrue(any("SUCCESS-WITHOUT-EVIDENCE" in f for f in ev.check(folder)))

    def test_ensure_delivery_evidence_uses_collector_and_writes_file(self):
        root, home, queue = make_env()
        folder = make_task(home, "T-1304", slug="collect", result=f"STATUS: SUCCESS\n{U % ('vouch', 141)}\n")
        os.environ["DELIVERY_AUDIT"] = "1"
        try:
            calls = []

            def collector(repo, num, task_md):
                calls.append((repo, num))
                return pr_ev(U % ("vouch", 141), files=["README.md"])

            self.assertTrue(d.ensure_delivery_evidence(folder, collector))
        finally:
            os.environ["DELIVERY_AUDIT"] = "0"
        self.assertEqual(calls, [("rodneyg/vouch", 141)])
        self.assertEqual(d.task_delivery(folder)["merged"]["status"], "verified")

    def test_distribution_live_needs_verifier_pass_or_listing(self):
        text = "STATUS: SUCCESS\nListed at https://directory.example.com/vouch\n"
        url = "https://directory.example.com/vouch"
        self.assertEqual(d.distribution_status_from_result(text, url=url), "queued")
        self.assertEqual(d.distribution_status_from_result(text, url=url, verified_text="VERDICT: PASS\n"), "live")
        self.assertEqual(d.distribution_status_from_result(text, url=U % ("vouch", 1)), "queued")

    def test_morning_section_separates_reachable_from_functional(self):
        root, home, queue = make_env()
        self.folder_with_delivery(home, "T-1305")
        now = time.time()
        out = d.delivery_for_window(queue, now - 3600, now + 3600)
        self.assertEqual(out["reported"], 1)
        text = "\n".join(d.format_morning_section(out))
        self.assertIn("HTTP only", text)
        self.assertIn("4 Functionally verified", text)
        self.assertNotIn("Live feature verified", text)

    def test_morning_proof_report_includes_delivery_section(self):
        root, home, queue = make_env()
        self.folder_with_delivery(home, "T-1306")
        import datetime as dt
        end = dt.datetime.now() + dt.timedelta(hours=1)
        rep = cg.build_morning_proof(queue, window_start=end - dt.timedelta(hours=3), window_end=end, docs_fn=lambda *a, **k: {"rows": [], "ok": True})
        self.assertIsNotNone(rep.get("delivery"))
        self.assertIn("Functionally verified", cg.format_morning_proof(rep))

    def test_unevidenced_pr_tasks_are_counted_apart_never_as_verified(self):
        root, home, queue = make_env()
        make_task(home, "T-1310", slug="noevidence", result=f"STATUS: SUCCESS\nMerged {U % ('vouch', 141)}. Live and working.\n")
        self.folder_with_delivery(home, "T-1311")
        now = time.time()
        out = d.delivery_for_window(queue, now - 3600, now + 3600)
        self.assertEqual((out["reported"], out["unevidenced"]), (1, 1))
        self.assertEqual(out["five"]["states"]["merged"]["verified"], 1)
        self.assertIn("no verifier evidence collected yet: 1", "\n".join(d.format_morning_section(out)))

    def test_backfill_collects_each_pr_once_and_writes_delivery_json(self):
        root, home, queue = make_env()
        for tid in ("T-1320", "T-1321"):
            make_task(home, tid, slug="same-pr", result=f"STATUS: SUCCESS\n{U % ('vouch', 141)}\n")
        calls = []

        def collector(repo, num, task_md):
            calls.append((repo, num))
            return pr_ev(U % ("vouch", 141), files=["README.md"])

        now = time.time()
        res = d.backfill(queue, now - 3600, now + 3600, workers=2, collector=collector)
        self.assertEqual(res, {"tasks": 2, "unique_prs": 1})
        self.assertEqual(calls, [("rodneyg/vouch", 141)])
        self.assertTrue((home / "T-1320-same-pr" / "DELIVERY.json").exists())
        self.assertEqual(d.delivery_for_window(queue, now - 3600, now + 3600)["reported"], 2)

    def test_board_result_text_carries_five_states(self):
        root, home, queue = make_env()
        folder = self.folder_with_delivery(home, "T-1307")
        res = bd.task_result(folder)
        self.assertIsNotNone(res)
        self.assertIn("functional=yes", res[2])


class CollectorWithFakes(unittest.TestCase):
    """collect_pr_evidence reads gh, Vercel and HTTP through injectable functions."""

    def fakes(self, files, merged=True, ci="success", body="<html>Vouch for communities</html>"):
        def gh_json(path):
            if "/pulls/7/files" in path:
                return [{"filename": f, "patch": "+added line of text here"} for f in files]
            if "/pulls/7" in path:
                return {"html_url": U % ("vouch", 7), "merged": merged, "merge_commit_sha": "abc123def456", "title": "t", "body": "",
                        "base": {"ref": "main"}}
            if "/compare/" in path:
                return {"status": "ahead"}
            if "/actions/runs" in path:
                return {"workflow_runs": [{"name": "CI", "status": "completed", "conclusion": ci, "html_url": "https://ci.example/1"}]}
            return {"default_branch": "main"}
        def run(args, timeout=40):
            if args[0] == "vercel":
                return json.dumps({"deployments": [{"meta": {"githubCommitSha": "fedcba987654"}}]})
            return "added line of text here"
        def http(url, timeout=15, method="GET", body_=None):
            return 200, body
        return dict(gh_json=gh_json, run=run, http=http)

    def test_ui_pr_is_verified_only_by_dom_check_against_task_criteria(self):
        import tempfile
        q = Path(tempfile.mkdtemp())
        task = "Acceptance criteria:\n- homepage shows `Vouch for communities`\n"
        e = d.collect_pr_evidence("rodneyg/vouch", 7, task, queue=q, **self.fakes(["src/web/public-pages.ts"]))
        fs = d.five_states("x", e, e["files"], task)
        self.assertEqual((fs["merged"]["status"], fs["deployed"]["status"], fs["functional"]["status"]), ("verified",) * 3)
        # same commit and criteria: the verified check is reused, not repeated
        again = d.collect_pr_evidence("rodneyg/vouch", 7, task, queue=q, **self.fakes(["src/web/public-pages.ts"], body="nothing"))
        self.assertTrue(again["functional"].get("cached"))
        e = d.collect_pr_evidence("rodneyg/vouch", 7, task, queue=Path(tempfile.mkdtemp()), **self.fakes(["src/web/public-pages.ts"], body="<html>nothing</html>"))
        self.assertEqual(d.five_states("x", e, e["files"], task)["functional"]["status"], "unverified")

    def test_workflow_only_change_uses_ci_and_unverified_results_are_not_cached(self):
        import tempfile
        q = Path(tempfile.mkdtemp())
        e = d.collect_pr_evidence("rodneyg/vouch", 7, "", queue=q, **self.fakes([".github/workflows/ci.yml"]))
        self.assertEqual(d.five_states("x", e, e["files"])["functional"]["status"], "verified")
        q2 = Path(tempfile.mkdtemp())
        e = d.collect_pr_evidence("rodneyg/vouch", 7, "", queue=q2, **self.fakes(["lib/a.test.ts"], ci="failure"))
        self.assertEqual(d.five_states("x", e, e["files"])["functional"]["status"], "unverified")
        self.assertFalse((q2 / "state" / "delivery_verify_cache.json").exists())

    def test_declared_category_and_page_in_task_md(self):
        import tempfile
        q = Path(tempfile.mkdtemp())
        task = "Category: ui\nPage: /docs\nAcceptance criteria:\n- panel `embed-snippet`\n"
        e = d.collect_pr_evidence("rodneyg/vouch", 7, task, queue=q, **self.fakes(["server/product-events.ts"], body="embed-snippet"))
        self.assertEqual(e["category"], "ui")
        self.assertTrue(e["functional"]["link"].endswith("/docs"))


if __name__ == "__main__":
    unittest.main()
