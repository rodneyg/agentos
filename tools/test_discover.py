#!/usr/bin/env python3
"""Tests for tools/discover.py (Rodney Nov 20 2026 4:36 PM ET standing goal).

A mocked dry queue must produce scored, deduped candidates with Purpose, Outcome,
and VERIFY lines. A blocked category (send, signed-in apply, purchase) must not
be auto-queued. Empty discovery must write ALERT-DISCOVERY via the existing
alert path. Lane routing sends reading to gemini and code to Codex.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["HG_SELFTEST"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent))

import discover as d  # noqa: E402
import headless_guard as hg  # noqa: E402

FAILS = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def sig(**kwargs):
    defaults = dict(
        source="github",
        title="ScreenHawk: fix or implement GitHub issue #6 (easy form fill)",
        purpose="Close a real open ScreenHawk issue so the product moves.",
        outcome="One open PR for issue #6, or pr.tsv already-done.",
        verify="gh pr view shows the new PR or pr.tsv already-done, and checks are not failing.",
        kind="pr",
        area="ScreenHawk",
        repo="rodneyg/ScreenHawk",
        product="screenhawk",
        keys=["issue:screenhawk:6"],
        category="code",
        impact=4.2,
        likelihood=0.7,
        cost=2.0,
    )
    defaults.update(kwargs)
    return d.Signal(**defaults)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="discover-test-"))
    home = tmp / "home"
    queue = home / "agent-queue"
    for sub in ("ready", "next-queue", "held", "parked", "completed", "superseded",
                "handoffs/discover-inbox", "dispatch"):
        (queue / sub).mkdir(parents=True)
    home.mkdir(exist_ok=True)

    # Failed history: issue #8 already failed, must not repeat.
    failed = home / "T-1464-screenhawk-issue-8-make-it-the-button"
    failed.mkdir()
    (failed / "RESULT.md").write_text("STATUS: FAILED\nissue:screenhawk:8 collided\n", encoding="utf-8")

    github = [
        sig(),  # issue 6: should auto-queue, code -> headless / sol
        sig(
            title="ScreenHawk: fix or implement GitHub issue #8 (glass button)",
            keys=["issue:screenhawk:8"],
            purpose="Would repeat a failed issue.",
            outcome="Should be deduped.",
            verify="Should not appear.",
        ),
        sig(
            title="Vouch: fix failing checks on PR #84 (ci red)",
            keys=["pr:vouch:84"],
            product="vouch",
            area="Vouch",
            repo="rodneyg/vouch",
            purpose="Turn an already-opened Vouch PR green.",
            outcome="PR #84 checks are green and the PR is not merged.",
            verify="gh pr checks 84 -R rodneyg/vouch shows no failing checks.",
            impact=4.4,
            likelihood=0.75,
        ),
    ]
    analysis = [
        sig(
            source="handoff",
            title="Revenue: summarize buyer evidence for the $299 offer",
            purpose="A revenue finding should become cheap analysis, not a recycled audit.",
            outcome="evidence/report.md lists buyers, proof of spend, and one next experiment.",
            verify="evidence/report.md has at least three sourced rows and no send or purchase.",
            kind="system",
            area="Revenue",
            keys=["handoff:revenue-299-buyers"],
            category="analysis",
            impact=3.8,
            likelihood=0.6,
            cost=1.0,
        ),
    ]
    replies = [
        sig(
            source="replies",
            title="Draft a reply to Alex at ExampleCo re Staff Engineer",
            purpose="A real unanswered recruiter thread is waiting.",
            outcome="evidence/draft.md written, not sent.",
            verify="evidence/draft.md exists and RESULT.md says the draft was not sent.",
            kind="system",
            area="Relationships",
            keys=["reply:alex-exampleco"],
            category="draft",
            impact=4.8,
            likelihood=0.8,
            cost=1.0,
        ),
    ]
    blocked = [
        sig(
            source="replies",
            title="Send a follow-up email to a recruiter",
            purpose="Would send in Rodney's name.",
            outcome="Must not be auto-queued.",
            verify="n/a",
            keys=["send:recruiter-followup"],
            category="send",
            impact=5.0,
            likelihood=0.9,
            cost=1.0,
        ),
        sig(
            source="jobs",
            title="Apply on a signed-in Greenhouse session",
            purpose="Would use Rodney's Chrome.",
            outcome="Must not be auto-queued.",
            verify="n/a",
            keys=["apply:signed-in-greenhouse"],
            category="apply-signed-in",
        ),
        sig(
            source="ops",
            title="Buy the Seeed Studio cases",
            purpose="A purchase needs an order card.",
            outcome="Must not be auto-queued.",
            verify="n/a",
            keys=["purchase:seeed-cases"],
            category="purchase",
        ),
        sig(
            source="replies",
            title="Draft a reply to Karin at Company-01",
            purpose="Company-01 is an active-interview exclusion.",
            outcome="Must not be auto-queued.",
            verify="n/a",
            keys=["reply:karin-company-01"],
            category="draft",
            impact=4.8,
        ),
        sig(
            source="replies",
            title="Draft a reply to Person-01",
            purpose="Person-01 (FormerCo, PartnerCo) is on the no-go list.",
            outcome="Must not be auto-queued.",
            verify="n/a",
            keys=["reply:person-01"],
            category="draft",
            impact=4.8,
        ),
    ]
    fetchers = {
        "github": lambda: (github, "github: injected"),
        "linear": lambda: ([], "linear: injected empty"),
        "replies": lambda: (replies + [blocked[0], blocked[3], blocked[4]], "replies: injected"),
        "jobs": lambda: ([blocked[1]], "jobs: injected"),
        "followons": lambda: ([], "followons: injected empty"),
        "launch": lambda: ([], "launch: injected empty"),
        "handoffs": lambda: (analysis + [blocked[2]], "handoffs: injected"),
    }

    report = d.discover(queue=queue, home=home, index={"titles": set(), "slugs": set(), "keys": set(), "ids": set()}, fetchers=fetchers)
    auto = report.auto
    slugs = {c.slug for c in auto}
    keys = {k for c in auto for k in c.keys}

    check(len(auto) >= 3, f"dry queue produced {len(auto)} auto candidates (need >= 3)")
    check("issue:screenhawk:6" in keys, "open issue #6 is queued")
    check("issue:screenhawk:8" not in keys, "failed issue #8 was deduped")
    check(any("issue-8" in s for s in report.skipped) or any("issue:screenhawk:8" in s for s in report.skipped),
          f"dedupe recorded for #8: {report.skipped[:4]}")
    check(all(c.purpose and c.outcome and c.verify for c in auto), "every auto candidate has purpose, outcome, VERIFY")
    check(all("VERIFY:" in c.to_spec()["body"] and "Purpose:" in c.to_spec()["body"] for c in auto),
          "spec body includes Purpose and VERIFY lines")
    check(all(c.score > 0 for c in auto), "every auto candidate has a positive score")
    scores = [c.score for c in auto]
    check(scores == sorted(scores, reverse=True), "candidates are sorted by score descending")

    # Lane routing
    issue = next((c for c in auto if "issue:screenhawk:6" in c.keys), None)
    check(issue is not None and issue.lane == "headless" and issue.model == "gpt-6.2-sol",
          f"code issue routes to Codex headless/sol (got {getattr(issue, 'lane', None)}/{getattr(issue, 'model', None)})")
    analy = next((c for c in auto if "handoff:revenue-299-buyers" in c.keys), None)
    check(analy is not None and analy.lane == "gemini",
          f"analysis routes to gemini (got {getattr(analy, 'lane', None)})")
    draft = next((c for c in auto if "reply:alex-exampleco" in c.keys), None)
    check(draft is not None and draft.lane == "gemini" and draft.value == "A",
          f"recruiter draft is gemini / value A (got {getattr(draft, 'lane', None)}/{getattr(draft, 'value', None)})")

    # Blocked categories are not auto-queued
    blocked_keys = {k for c in report.blocked for k in c.keys}
    auto_keys = keys
    for key, label in [
        ("send:recruiter-followup", "send"),
        ("apply:signed-in-greenhouse", "apply-signed-in"),
        ("purchase:seeed-cases", "purchase"),
        ("reply:karin-company-01", "Company-01 exclusion"),
        ("reply:person-01", "Person-01 no-go"),
    ]:
        check(key in blocked_keys, f"{label} is in blocked list")
        check(key not in auto_keys, f"{label} is not auto-queued")

    # Empty discovery alerts via existing path (no imsg)
    empty = d.discover(
        queue=queue, home=home,
        fetchers={name: (lambda n=name: ([], f"{n}: empty")) for name in
                  ("github", "linear", "replies", "jobs", "followons", "launch", "handoffs")},
    )
    check(len(empty.auto) == 0, "empty sources produce 0 auto candidates")
    check(empty.why.startswith("Discovery found nothing"), f"empty report explains why: {empty.why[:120]}")

    def log(task, event, detail):
        pass

    wrote = d.alert_empty(queue, empty, log, dry_run=False)
    check(wrote, "alert_empty wrote the alert")
    check((queue / "ALERT-DISCOVERY.flag").is_file(), "ALERT-DISCOVERY.flag exists")
    check((queue / "ALERT-DISCOVERY.txt").is_file(), "ALERT-DISCOVERY.txt exists")
    txt = (queue / "ALERT-DISCOVERY.txt").read_text(encoding="utf-8")
    check("ALERT DISCOVERY" in txt and "nothing" in txt.lower(), "alert text names the kind and the why")
    # cooldown
    again = d.alert_empty(queue, empty, log, dry_run=False)
    check(again is False, "alert cooldown prevents a second flag write")

    # Recovery clears the flag
    d.clear_alert_if_found(queue, report, log, dry_run=False)
    check(not (queue / "ALERT-DISCOVERY.flag").exists(), "flag clears when discovery finds work")
    check((queue / "ALERT-DISCOVERY.flag.cleared").exists(), "cleared flag is retained")

    # Follow-on miner (Nov 20 2026 6:25 PM ET): real RESULT.md files use "## Follow-up" headings
    # and inline "Follow-up:" lines, never "## Next steps". 982 results gave 0 next steps.
    fo_home = tmp / "fo-home"; fo_q = fo_home / "agent-queue"; (fo_q / "completed").mkdir(parents=True)
    def mk(name, body):
        f = fo_home / name; f.mkdir(); (f / "RESULT.md").write_text("STATUS: SUCCESS\n\n" + body, encoding="utf-8")
    mk("T-9001-heading", "## How we verified\nran it\n\n## Follow-up\nAdd a regression test for the empty history screen on the dose log page.\n")
    mk("T-9002-inline", "Done.\n- Follow-up: rerun the ScreenHawk cross-tab E2E suite on Node 22 and fix the flaky tab activation gate.\n")
    mk("T-9003-merge", "Follow-up: after both GitHub jobs turn green on the same head, squash-merge PR #56 and verify the deploy.\n")
    mk("T-9004-none", "## How we verified\nall good, no follow-up section here at all in this file.\n")
    mk("T-9005-cirecheck", "Follow-up: recheck the two GitHub Actions jobs on PR #110 after they finish running.\n")
    mk("T-9006-apply", "Follow-up: check the two requisitions for receipts without resubmitting the application form.\n")
    sigs, note = d.fetch_followons(fo_q, fo_home)
    names = sorted(s.keys[0] for s in sigs)
    check(len(sigs) == 4, f"followons finds ## Follow-up heading and inline Follow-up lines ({note}; {names})")
    merge = [s for s in sigs if "t-9003" in s.keys[0]]
    check(bool(merge) and merge[0].category == "merge", "merge follow-on is categorized merge")
    check(bool(merge) and d.build_candidate(merge[0]).auto_queue is True, "merge follow-on is auto-queued (system merges green PRs)")
    check(d.block_reason("merge") == "", "merging a green PR does not need Rodney")
    check("PR merges and closes need Rodney" not in Path(d.__file__).read_text(encoding="utf-8"), "discover.py no longer says PR merges need Rodney")
    code = [s for s in sigs if "t-9001" in s.keys[0]]
    check(bool(code) and d.build_candidate(code[0]).auto_queue is True, "code follow-on is auto-queueable")
    check(bool(code) and "T-9001" in code[0].title, "follow-on title names the parent task id")
    check(not any("t-9005" in s.keys[0] for s in sigs), "CI-recheck-only follow-on is skipped (standing triage covers it)")
    ap = [s for s in sigs if "t-9006" in s.keys[0]]
    check(bool(ap) and d.build_candidate(ap[0]).auto_queue is False, "application receipt follow-on is not auto-queued headless")

    # Green vs failing vs draft PRs (system merges green PRs; drafts and reserved stay skipped)
    check(d.classify_pr({"number": 10, "title": "Fix", "mergeable": "MERGEABLE",
                         "statusCheckRollup": [{"conclusion": "SUCCESS"}]}) == "merge",
          "green mergeable PR is classified merge")
    check(d.classify_pr({"number": 11, "title": "Fix", "mergeable": "MERGEABLE",
                         "statusCheckRollup": [{"conclusion": "FAILURE", "name": "CI"}]}) == "fix",
          "failing PR is classified fix")
    check(d.classify_pr({"number": 12, "title": "Fix", "isDraft": True, "mergeable": "MERGEABLE"}) == "skip",
          "draft PR is not auto-merged")
    check(d.classify_pr({"number": 474, "title": "Reserved", "mergeable": "MERGEABLE"}, "safedose") == "skip",
          "reserved SafeDose PR is skipped")

    # Route helpers
    check(d.route_lane("analysis") == ("gemini", ""), "route_lane analysis -> gemini")
    check(d.route_lane("code") == ("headless", "gpt-6.2-sol"), "route_lane code -> sol")
    check(d.route_lane("apply") == ("headless", "gpt-6.1-terra"), "route_lane apply -> terra")
    check(d.score_value(4.0, 0.5, 2.0) == 1.0, "score is impact * likelihood / cost")

    # Job sources recur daily (Nov 21 2026 idle incident): old static keys matched the all-history
    # index forever. A source sourced >20h ago with an old same-name folder must be proposed again,
    # a source touched in the last 20h must not, and keys[1] must appear in the staged folder slug.
    import os as _os, time as _t
    jt = Path(tempfile.mkdtemp(prefix="disc-jobs-"))
    jq = jt / "agent-queue"; (jq / "ready").mkdir(parents=True); (jq / "next-queue").mkdir()
    old_home = d.HOME_DEFAULT
    d.HOME_DEFAULT = jt
    try:
        old = jt / "T-1354-apply-src-weworkremotely-remoteok"; old.mkdir()
        _os.utime(old, (_t.time() - 3 * 86400, _t.time() - 3 * 86400))
        (jt / "T-99999-job-discovery-yc-workatastartup-1121").mkdir()
        sigs, _ = d.fetch_jobs(jq, None)
        slugs = [s.keys[0] for s in sigs]
        check(not any("workatastartup" in k for k in slugs), "job source touched in last 20h is not re-proposed")
        check(any("weworkremotely" in k for k in slugs), "job source last run 3 days ago is proposed again")
        idx = {"keys": {"src:src-weworkremotely-remoteok", "src-weworkremotely-remoteok"},
               "slugs": {"T-1354-apply-src-weworkremotely-remoteok"}, "titles": set()}
        wwr = [s for s in sigs if "weworkremotely" in s.keys[0]][0]
        check(d.is_duplicate(wwr, idx, set(), set(), set(), set()) == "", "old all-history src index entry does not block today's source")
        cand = d.build_candidate(wwr)
        check(wwr.keys[1] in cand.slug, "keys[1] is a substring of the staged folder slug (same-day dedupe)")
        idx2 = {"keys": set(), "slugs": {f"T-12345-{cand.slug}"}, "titles": set()}
        check(d.is_duplicate(wwr, idx2, set(), set(), set(), set()) != "", "same-day staged source is a duplicate")
    finally:
        d.HOME_DEFAULT = old_home

    if FAILS:
        print(f"\n{len(FAILS)} FAILED")
        for item in FAILS:
            print(" -", item)
        return 1
    print("\nALL PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
