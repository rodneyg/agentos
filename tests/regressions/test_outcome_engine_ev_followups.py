"""Incident (t1102u, Nov 21 2026): execution history showed work that could not produce outcomes kept
getting slots: 11 identical `seed-6-route-the-lever-and-captcha-rows-of-hand` tickets were BLOCKED in
24 h (headless cannot reach Dots), signed-out distribution tickets hit the same sign-in wall, blocked PR
tickets with pending checks or conflicts got no follow-up, and Gemini review findings were never
consumed (13 of 307 fed a later ticket). Dispatch order ignored measured outcomes.
Fix: tools/outcome_engine.py (learn -> dispatch/ev-stats.json, EV sort adjust via value_tier.rank,
blocker-loop demotion, deterministic deduped follow-ups, explicit-packet-only Rodney asks) and a
throttled hook at the end of dispatch_pass.dispatch().
"""
import datetime as dt
import json
import os
import time
from pathlib import Path
from _rt import Base, dispatch_harness, make_task, run
import outcome_engine as oe
import value_tier

HDR = "task_id\tkey\tattempt\tlane\tstarted\tfinished\trun_result\tverify_method\tverify_result\tstage\tcause\tfolder\trecorded\n"


def iso(ago_min):
    return dt.datetime.fromtimestamp(time.time() - ago_min * 60).astimezone().isoformat(timespec="seconds")



def _prio(entry):
    """t1166u: rank() = base_rank - 0.5 for economic work before any EV adjustment."""
    return value_tier.base_rank(entry) - (0.5 if value_tier.is_economic(entry) else 0.0)


class Fix(Base):
    def add(self, tid, slug, stage, result, lane="headless", ago=30, extra=None):
        d = make_task(self.home, tid, slug, lane=lane, result=result, extra=extra or {})
        run_res = {"VERIFIED": "RUN_OK", "BLOCKED": "BLOCKED"}.get(stage, "RUN_FAILED")
        with (self.queue / "dispatch" / "attempts.tsv").open("a") as fh:
            if fh.tell() == 0:
                fh.write(HDR)
            fh.write("\t".join([tid, tid, "1", lane, iso(ago + 5), iso(ago), run_res, "script",
                                "PASS" if stage == "VERIFIED" else "FAIL", stage, "", str(d), iso(ago - 1)]) + "\n")
        return d

    def history(self):
        for i in range(4):
            self.add(f"T-70{i}0", "seed-6-route-the-lever-and-captcha-rows-of-hand", "BLOCKED",
                     "STATUS: BLOCKED\n\nThe documented Dots delivery channels require Messages. This headless run excludes both.\n")
        for i, ch in enumerate(("medium", "bluesky", "g2")):
            self.add(f"T-71{i}0", f"dist-vouch-{ch}-submit", "BLOCKED",
                     "STATUS: BLOCKED\n\nChecked 1 channel. It requires a signed-in account to publish. 0 submissions.\n")
        self.add("T-7200", "dist-vouch-awesome-list-pr", "VERIFIED", "STATUS: SUCCESS\n\nPR opened.\n")
        self.add("T-7300", "merge-green-prs-safedose", "BLOCKED",
                 "STATUS: BLOCKED\n\n[SafeDose PR #581](https://github.com/rodneyg/SafeDose/pull/581) checks pending; 2 queued.\n")
        self.add("T-7310", "merge-green-prs-vouch", "BLOCKED",
                 "STATUS: BLOCKED\n\nhttps://github.com/rodneyg/vouch/pull/142 conflicts with main in package.json.\n")
        self.add("T-7400", "gemini-review-safedose-pr-diffs", "VERIFIED",
                 "STATUS: SUCCESS\nReviewed 6 of 6 supplied PR diffs. Found 2 actionable issues; 4 diffs clean.\n", lane="gemini")
        for i in range(3):
            self.add(f"T-750{i}", f"reply-recruiter-thread-acme-{i}", "VERIFIED", "STATUS: SUCCESS\n\nDrafted reply.\n")

    def test_learn_finds_duplicate_and_signin_loops_and_ranks_by_ev(self):
        self.history()
        stats = oe.learn(self.queue)
        self.assertTrue((self.queue / "dispatch" / "ev-stats.json").is_file())
        sigs = {(lp["signature"], lp.get("slug", lp["family"])) for lp in stats["loops"]}
        self.assertIn(("duplicate_slug", "seed-6-route-the-lever-and-captcha-rows-of-hand"), sigs)
        self.assertIn(("needs_signin", "distribution"), sigs)
        self.assertIn("medium", stats["signin_channels"])
        self.assertEqual(stats["ev_order"][0], "reply_in_thread", stats["ev_order"])
        # ready tickets: a doomed duplicate and a signed-out channel go after a normal C ticket
        dup = make_task(self.queue / "ready", "T-7601", "seed-6-route-the-lever-and-captcha-rows-of-hand")
        med = make_task(self.queue / "ready", "T-7602", "dist-screenhawk-medium-post")
        ok = make_task(self.queue / "ready", "T-7603", "dist-screenhawk-awesome-list")
        self.assertGreater(value_tier.rank(dup), value_tier.rank(ok) + 4)
        self.assertGreater(value_tier.rank(med), value_tier.rank(ok) + 4)
        os.environ["VALUE_TIER_NO_EV"] = "1"
        try:
            self.assertEqual(value_tier.rank(dup), _prio(dup))
        finally:
            del os.environ["VALUE_TIER_NO_EV"]
        # a screen-lane ticket for the same channel is not penalized
        scr = make_task(self.queue / "ready", "T-7604", "dist-screenhawk-medium-post-screen", lane="screen")
        self.assertLess(value_tier.rank(scr), value_tier.rank(ok) + 2)

    def test_followup_prefix_is_not_a_recruiter_reply(self):
        self.assertEqual(oe.family("T-10146-followup-pr-recheck-safedose-604"), "pr_merge")
        self.assertEqual(oe.family("T-10147-followup-pr-refresh-vouch-139"), "pr_refresh")
        self.assertEqual(oe.family("T-1333-reply-linkedin-person-06"), "reply_in_thread")

    def test_no_stats_or_broken_stats_is_neutral(self):
        t = make_task(self.queue / "ready", "T-7700", "dist-vouch-medium")
        self.assertEqual(value_tier.rank(t), _prio(t))
        (self.queue / "dispatch" / "ev-stats.json").write_text("{not json")
        oe._CACHE.update(path=None, mtime=None, data=None)
        self.assertEqual(value_tier.rank(t), _prio(t))
        self.assertEqual(oe.after_pass(self.queue).get("error"), None)

    def test_followups_are_deterministic_and_deduped(self):
        self.history()
        oe.learn(self.queue)
        specs = oe.plan_followups(self.queue, since=time.time() - 3600, pr_state_fn=lambda u: "OPEN")
        keys = {s["key"] for s in specs}
        self.assertNotIn("pr-recheck|https://github.com/rodneyg/SafeDose/pull/581", keys, "merge sweeps recheck pending checks")
        self.assertIn("pr-refresh|https://github.com/rodneyg/vouch/pull/142", keys)
        self.assertTrue(any(k.startswith("gemini-fix|") for k in keys))
        self.assertTrue(any(k.startswith("instinct-batch|") for k in keys))
        self.assertFalse(any(k.startswith("pivot|handoff") for k in keys), "duplicate/lane loops are demoted, not pivoted")
        inst = [s for s in specs if s["key"].startswith("instinct-batch|")][0]
        self.assertIn("Do NOT send", inst["body"])
        staged_calls = []

        def stage_fn(q, sp, want_minutes, log, dry_run, max_jobs):
            out = []
            for i, s in enumerate(sp):
                f = Path(q) / "next-queue" / f"T-78{i:02d}-{s['slug']}"
                f.mkdir(parents=True)
                out.append({"id": f"T-78{i:02d}", "folder": f, "slug": s["slug"]})
            staged_calls.append(len(sp))
            return out
        staged = oe.stage_followups(self.queue, specs, stage_fn=stage_fn, promote_fn=lambda q, log=None: {})
        self.assertEqual(len(staged), len(specs))
        refresh = [x for x in staged if "pr-refresh" in x["slug"]][0]
        self.assertIn("generator=outcome_engine.py", (refresh["folder"] / "PROVENANCE").read_text())
        self.assertEqual((refresh["folder"] / "PLAYBOOK").read_text().strip(), "pr-refresh")
        again = oe.plan_followups(self.queue, since=time.time() - 3600, pr_state_fn=lambda u: "OPEN")
        self.assertEqual([s for s in again if s["key"] in keys], [], "a follow-up is never staged twice")
        # a PR already named by a queued ticket gets no extra follow-up
        (Path(self.root) / "seen").write_text("")
        (self.queue / "dispatch" / "followups-seen.tsv").write_text("")
        make_task(self.queue / "ready", "T-7890", "merge-vouch", extra={"TASK.md": "# T-7890 x\nBoard row: T-7890\nhttps://github.com/rodneyg/vouch/pull/142\n"})
        third = {s["key"] for s in oe.plan_followups(self.queue, since=time.time() - 3600, pr_state_fn=lambda u: "OPEN")}
        self.assertNotIn("pr-refresh|https://github.com/rodneyg/vouch/pull/142", third)
        for s in specs:
            self.assertNotIn("—", s["body"] + s["title"])
            self.assertNotIn("–", s["body"] + s["title"])

    def test_merged_pr_gets_no_refresh(self):
        self.add("T-7311", "merge-green-prs-safedose-x", "BLOCKED",
                 "STATUS: BLOCKED\n\nhttps://github.com/rodneyg/SafeDose/pull/900 conflicts with main.\n")
        keys = {s["key"] for s in oe.plan_followups(self.queue, since=time.time() - 3600, pr_state_fn=lambda u: "MERGED")}
        self.assertNotIn("pr-refresh|https://github.com/rodneyg/SafeDose/pull/900", keys)
        keys = {s["key"] for s in oe.plan_followups(self.queue, since=time.time() - 3600, pr_state_fn=lambda u: "OPEN")}
        self.assertNotIn("pr-refresh|https://github.com/rodneyg/SafeDose/pull/900", keys, "remembered as done")
        # an unknown state (gh error) still stages: never silently drop work
        self.add("T-7312", "merge-green-prs-safedose-y", "BLOCKED",
                 "STATUS: BLOCKED\n\nhttps://github.com/rodneyg/SafeDose/pull/901 conflicts with main.\n")
        keys = {s["key"] for s in oe.plan_followups(self.queue, since=time.time() - 3600, pr_state_fn=lambda u: "")}
        self.assertIn("pr-refresh|https://github.com/rodneyg/SafeDose/pull/901", keys)

    def test_rodney_asks_need_explicit_packet_and_are_once_only(self):
        for i in range(3):
            self.add(f"T-790{i}", f"apply-wave-{i}", "BLOCKED", "STATUS: BLOCKED\n\nRequired legal name field: cannot be known.\n")
        oe.learn(self.queue)
        calls = []
        ask = lambda q, context="", task="", agent="", queue=None: calls.append(q) or {"status": "open"}
        self.assertEqual(oe.rodney_triggers(self.queue, ask_fn=ask), [], "prose alone never reaches Rodney")
        d = Path(self.home) / "T-7900-apply-wave-0"
        (d / "RODNEY_ASK.json").write_text(json.dumps({"category": "fact only Rodney knows",
            "question": "Which legal middle name should applications use?", "context": "3 forms ask",
            "evidence_url": "https://docs.google.com/spreadsheets/d/x"}))
        self.assertEqual(len(oe.rodney_triggers(self.queue, ask_fn=ask)), 1)
        self.assertEqual(oe.rodney_triggers(self.queue, ask_fn=ask), [])
        self.assertEqual(len(calls), 1)
        (d / "RODNEY_ASK.json").write_text(json.dumps({"category": "trivia", "question": "q", "context": "c",
            "evidence_url": "https://x"}))
        self.assertEqual(oe.plan_rodney_triggers(self.queue), [])

    def test_model_route_only_for_model_auto(self):
        stats = {"models": {"gpt-6.1-terra|discovery": {"n": 20, "p_verified": .9},
                            "gpt-6.2-sol|discovery": {"n": 20, "p_verified": .95}}}
        auto = make_task(self.queue / "ready", "T-7950", "pipeline-ahead-jobs", extra={"MODEL": "gpt-6.2-sol\n", "MODEL_AUTO": "1\n"})
        fixed = make_task(self.queue / "ready", "T-7951", "pipeline-ahead-dist", extra={"MODEL": "gpt-6.2-sol\n"})
        out = oe.route_ready(self.queue, stats)
        self.assertEqual([o["task"] for o in out], [auto.name])
        self.assertEqual((auto / "MODEL").read_text().strip(), "gpt-6.1-terra")
        self.assertEqual((fixed / "MODEL").read_text().strip(), "gpt-6.2-sol")

    def test_dispatch_launches_doomed_duplicate_last_and_hook_runs(self):
        self.history()
        oe.learn(self.queue)
        make_task(self.queue / "ready", "T-7001", "seed-6-route-the-lever-and-captcha-rows-of-hand")
        make_task(self.queue / "ready", "T-7999", "pipeline-ahead-jobs-1121")
        mod, events, launched, _ = dispatch_harness(self.queue, self.home)
        q = self.queue / "CODEX_QUOTA.txt"
        if q.exists():
            q.unlink()
        hooked = []
        mod._run_outcome_engine = lambda: hooked.append(1)
        mod.dispatch()
        names = [l[1] for l in launched]
        self.assertEqual(names[0], "T-7999-pipeline-ahead-jobs-1121", names)
        self.assertIn("T-7001-seed-6-route-the-lever-and-captcha-rows-of-hand", names, "still runs: never idle")
        self.assertEqual(hooked, [1])

    def test_job_applications_are_never_retiered(self):
        """Rodney t1103u: do not change how jobs are applied based on measured reply rates."""
        # Plenty of blocked apply and jobs-src attempts, plus a fake stop/diminishing stats file
        for i in range(6):
            self.add(f"T-80{i}0", f"apply-src-greenhouse-wave-{i}", "BLOCKED",
                     "STATUS: BLOCKED\n\nThe board returned 404. 0 applications submitted.\n")
            self.add(f"T-81{i}0", f"apply-t2159-wave-{i}", "BLOCKED",
                     "STATUS: BLOCKED\n\n0 applications submitted. Target not met.\n")
            self.add(f"T-82{i}0", f"jobs-src-builtin-mobile-{i}", "BLOCKED",
                     "STATUS: BLOCKED\n\nThe listing returned 404.\n")
        stats = oe.learn(self.queue)
        for fam in ("apply", "apply_sourcing", "apply_preflight"):
            if fam in stats["families"]:
                self.assertEqual(stats["families"][fam]["state"], "exempt", fam)
        self.assertFalse(any(oe.is_job_app(f) for f in stats["ev_order"]), stats["ev_order"])
        self.assertFalse(any(oe.is_job_app(lp.get("family")) or oe.is_job_app(lp.get("slug") or "")
                             for lp in stats["loops"]))

        apply_t = make_task(self.queue / "ready", "T-8300", "apply-greenhouse-acme")
        src_t = make_task(self.queue / "ready", "T-8301", "apply-src-ashby-batch")
        jobs_t = make_task(self.queue / "ready", "T-8302", "jobs-src-workday-mobile")
        pre_t = make_task(self.queue / "ready", "T-8303", "apply-screen-backlog-preflight")
        other = make_task(self.queue / "ready", "T-8304", "pipeline-ahead-product")
        auto = make_task(self.queue / "ready", "T-8305", "apply-fresh-wave-99",
                         extra={"MODEL": "gpt-6.2-sol\n", "MODEL_AUTO": "1\n"})
        # even if ev-stats were hand-edited to stop+loop, rank stays at the original tier
        poison = {
            "generated_epoch": time.time(),
            "ev_order": ["reply_in_thread", "outreach"],
            "families": {fam: {"state": "stop", "ev_per_min": 0.0, "n": 20} for fam in
                         ("apply", "apply_sourcing", "apply_preflight")},
            "loops": [{"family": "apply_sourcing", "signature": "not_found", "count": 8, "tasks": ["x"],
                       "transient": False},
                      {"family": "apply", "signature": "duplicate_slug", "slug": "apply-greenhouse-acme",
                       "count": 5, "tasks": [], "transient": False}],
            "models": {"gpt-6.1-terra|apply": {"n": 20, "p_verified": .95},
                       "gpt-6.2-sol|apply": {"n": 20, "p_verified": .7}},
        }
        (self.queue / "dispatch" / "ev-stats.json").write_text(json.dumps(poison))
        oe._CACHE.update(path=None, mtime=None, data=None)
        for ticket in (apply_t, src_t, jobs_t, pre_t):
            self.assertEqual(oe.sort_adjust(ticket), 0.0, ticket.name)
            self.assertEqual(value_tier.rank(ticket), _prio(ticket), ticket.name)
            self.assertEqual(oe.loop_match(ticket, poison), "")
        self.assertGreater(value_tier.rank(other), value_tier.base_rank(other) - 0.01)
        self.assertEqual(oe.family(apply_t.name), "apply")
        self.assertEqual(oe.family(src_t.name), "apply_sourcing")
        self.assertTrue(oe.is_job_app(jobs_t.name))
        pivots = [s for s in oe.plan_followups(self.queue, since=time.time() - 3600, pr_state_fn=lambda u: "OPEN")
                  if s["key"].startswith("pivot|") and ("apply" in s["key"] or "jobs" in s["key"])]
        self.assertEqual(pivots, [], [s["key"] for s in pivots])
        routed = oe.route_ready(self.queue, poison)
        self.assertFalse(any("apply" in r["task"] or "jobs-src" in r["task"] for r in routed), routed)
        self.assertEqual((auto / "MODEL").read_text().strip(), "gpt-6.2-sol")



if __name__ == "__main__":
    run()
