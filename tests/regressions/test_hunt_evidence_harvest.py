"""Incident: Nov 21 2026 the pipeline-ahead hunts found 2 to 9 real items per run but their
task isolation rule forbids writing next-queue, so every hunt said 'Tickets staged: 0' and the
queue sat at 0.07h of coverage while discovery looked busy. Fix: discover_expand harvests the
finished hunts' evidence (and open product issues, failing or missing CI) into normal tickets,
Grok-free and deduped, never filler.
"""
import json
import os
import time
from pathlib import Path
from _rt import Base, run
import discover_expand as de

JOBS = """# T-1 Next jobs batch

1. [Doximity, Senior Software Engineer](https://job-boards.greenhouse.io/doximity/jobs/8395571) remote senior role, not in queue.
2. [Oura](https://job-boards.greenhouse.io/oura/jobs/4024438009) already in the distribution log under T-9794.
3. [Mozilla](https://job-boards.greenhouse.io/mozilla): the indexed role redirected and is no longer listed.
4. Checked the Jobicy feed https://jobicy.com/api/v2/remote-jobs?count=50 and it returned nothing new.
5. [Report](https://docs.google.com/document/d/abc/edit) the hunt write-up.
"""
DIST = """# Next distribution targets

1. [Show Up issue 17](https://github.com/MartinZikmund/show-up/issues/17): open request, zero comments.
2. [Awesome list](https://github.com/cheeaun/awesome-hacker-news) already lists Vouch.
"""


def make_hunt(home, name, text, status="STATUS: SUCCESS", age_h=1.0):
    d = Path(home) / name
    (d / "evidence").mkdir(parents=True)
    (d / "evidence" / "next-batch.md").write_text(text, encoding="utf-8")
    (d / "RESULT.md").write_text(status + "\n", encoding="utf-8")
    t = time.time() - age_h * 3600
    os.utime(d / "RESULT.md", (t, t))
    return d


class HuntHarvest(Base):
    def test_only_live_concrete_items_are_harvested(self):
        make_hunt(self.home, "T-1-pipeline-ahead-jobs-0841", JOBS)
        make_hunt(self.home, "T-2-pipeline-ahead-distribution-0841", DIST)
        got = de.src_hunt_evidence(self.queue, home=self.home)
        urls = sorted(c["url"] for c in got)
        self.assertEqual(urls, ["https://github.com/MartinZikmund/show-up/issues/17",
                                "https://job-boards.greenhouse.io/doximity/jobs/8395571"], urls)
        kinds = {c["kind"] for c in got}
        self.assertEqual(kinds, {"role", "helpful"})

    def test_blocked_or_stale_hunts_are_ignored(self):
        make_hunt(self.home, "T-3-pipeline-ahead-jobs-0100", JOBS, status="STATUS: BLOCKED")
        make_hunt(self.home, "T-4-pipeline-ahead-jobs-0200", JOBS, age_h=48)
        self.assertEqual(de.src_hunt_evidence(self.queue, home=self.home), [])

    def test_generic_titles_are_repaired_and_specs_build_with_verify(self):
        make_hunt(self.home, "T-5-pipeline-ahead-jobs-0300",
                  "- Source: https://job-boards.greenhouse.io/dscout/jobs/4397841009 remote staff engineer\n")
        got = de.src_hunt_evidence(self.queue, home=self.home)
        self.assertEqual(len(got), 1)
        self.assertNotRegex(got[0]["title"].lower(), r"^source")
        make_hunt(self.home, "T-6-pipeline-ahead-distribution-0300", DIST)
        specs = de.build_specs(de.src_hunt_evidence(self.queue, home=self.home), {}, limit=10)
        helpful = [s for s in specs if "helpful contribution" in s["title"]]
        self.assertEqual(len(helpful), 1)
        self.assertIn("Decision: (reply|skip)", helpful[0]["verify"])
        for s in specs:
            self.assertNotIn("\u2013", s["title"] + s["verify"])
            self.assertNotIn("\u2014", s["title"] + s["verify"])

    def test_dedupe_blocks_already_seen_url(self):
        make_hunt(self.home, "T-7-pipeline-ahead-jobs-0400", JOBS)
        got = de.src_hunt_evidence(self.queue, home=self.home)
        seen = {de.norm_url("https://job-boards.greenhouse.io/doximity/jobs/8395571")}
        self.assertEqual(de.dedupe(got, seen, ""), [])

    def test_own_issues_include_rodneys_own_and_skip_bots(self):
        (self.queue / "products.tsv").write_text(
            "key\tname\tkind\turl\taliases\trepo\tvercel\texpect\tforbid\tprobe\tloop\n"
            "p\tProd\tlive\thttps://x\t\trodneyg/Prod\t\t\t\t\tyes\n"
            "h\tOld\thistorical\thttps://y\t\trodneyg/Old\t\t\t\t\tno\n", encoding="utf-8")
        calls = []

        def runner(args):
            calls.append(args)
            return json.dumps([
                {"number": 3, "title": "Crash on save", "url": "https://github.com/rodneyg/Prod/issues/3", "author": {"login": "rodneyg"}},
                {"number": 4, "title": "bump", "url": "https://github.com/rodneyg/Prod/issues/4", "author": {"login": "dependabot[bot]"}}])

        got = de.src_own_issues(self.queue, runner=runner)
        self.assertEqual([c["url"] for c in got], ["https://github.com/rodneyg/Prod/issues/3"])
        self.assertTrue(all("rodneyg/Old" not in " ".join(c) for c in calls))

    def test_product_health_flags_failing_main_and_missing_ci_only(self):
        (self.queue / "products.tsv").write_text(
            "key\tname\tkind\turl\taliases\trepo\tvercel\texpect\tforbid\tprobe\tloop\n"
            "a\tFailing\tlive\thttps://a\t\trodneyg/A\t\t\t\t\tyes\n"
            "b\tNoCI\tlive\thttps://b\t\trodneyg/B\t\t\t\t\tyes\n"
            "c\tGreen\tlive\thttps://c\t\trodneyg/C\t\t\t\t\tyes\n", encoding="utf-8")

        def runner(args):
            repo = args[args.index("-R") + 1]
            if args[0] == "run":
                return json.dumps({"rodneyg/A": [{"conclusion": "failure", "databaseId": 9, "url": "https://github.com/rodneyg/A/actions/runs/9",
                                                  "displayTitle": "t", "workflowName": "CI"}],
                                   "rodneyg/B": [], "rodneyg/C": [{"conclusion": "success", "databaseId": 1}]}[repo])
            return json.dumps([] if repo == "rodneyg/B" else [{"name": "CI"}])

        got = de.src_product_health(self.queue, runner=runner)
        self.assertEqual(sorted(c["company"] for c in got), ["rodneyg/A", "rodneyg/B"])

    def test_sources_registered(self):
        for name in ("hunt-evidence", "own-issues", "product-health"):
            self.assertIn(name, de.SOURCES)


if __name__ == "__main__":
    run()
