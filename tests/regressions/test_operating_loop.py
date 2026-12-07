"""t1460u: the autonomous operating loop detects, responds, acts and verifies without Rodney.

One test per failure scenario Rodney named, plus the watchdog, learning, dispatch and discovery hooks.
Every test runs in a temp queue: subprocess actuators go through a recording runner, nothing is sent.
"""
import datetime as dt
import json
import os
import sys
import time
import types
import unittest

from _rt import Base

import operating_loop as ol

ET = ol.ET


def _st(t):
    return dt.datetime.fromtimestamp(t, ET).strftime("%Y-%m-%d %H:%M:%S")


class OLBase(Base):
    def setUp(self):
        super().setUp()
        os.environ["HOME"] = str(self.home)
        self.q = self.queue
        (self.q / "state").mkdir(exist_ok=True)
        (self.q / "config").mkdir(exist_ok=True)
        (self.q / "dispatch").mkdir(exist_ok=True)
        (self.q / "funnels").mkdir(exist_ok=True)
        # no live blackout leaks into a test unless the test writes one
        (self.q / "config" / "policy_rules.json").write_text(json.dumps({"blackout_windows": []}))
        self.T0 = time.time()
        self.cmds = []
        self.n = 1000
        os.environ["OPLOOP_LOADAVG"] = "4.0,12"  # the real Mini is often saturated; tests choose their own load
        self.addCleanup(os.environ.pop, "OPLOOP_LOADAVG", None)

    def runner(self, cmd):
        self.cmds.append(" ".join(map(str, cmd)))
        return "rc=0 recorded"

    def capacity(self, live, cap=8, t=None, dispatcher_age_min=1):
        t = self.T0 if t is None else t
        with (self.q / "events.log").open("a") as fh:
            fh.write(f"{_st(t - dispatcher_age_min * 60)} ET\twatchdog\tlaunchd-pass\tmode=dispatch\n")
            fh.write(f"{_st(t)} ET\twatchdog\tdispatch-capacity\tlive={live} cap={cap} state=healthy eligible_ready=0\n")

    def ticket(self, slug, sub="ready", value=None):
        self.n += 1
        f = self.q / sub / f"T-{self.n}-{slug}"
        f.mkdir(parents=True)
        (f / "TASK.md").write_text(f"# T-{self.n} {slug}\n")
        (f / "APPROVED").write_text("Approved by: Example Owner\n")
        (f / "VERIFY.sh").write_text("#!/bin/bash\nexit 0\n")
        if value:
            (f / "VALUE").write_text(value + "\n")
        return f

    def launched(self, name, t):
        with (self.q / "dispatch" / "launched.tsv").open("a") as fh:
            key = name.split("-")[0] + "-" + name.split("-")[1]
            fh.write(f"{key}\t{self.home / name}\t{dt.datetime.fromtimestamp(t, ET).isoformat()}\t1\n")
        return key

    def outcome(self, key, t, ok=True):
        with (self.q / "dispatch" / "outcomes.tsv").open("a") as fh:
            s = dt.datetime.fromtimestamp(t - 300, ET).isoformat()
            e = dt.datetime.fromtimestamp(t, ET).isoformat()
            fh.write(f"{key}\t{s}\t{e}\tSUCCESS\tscript\t5\t{'PASS' if ok else 'FAIL'}\n")

    def _state(self, st):
        p = self.q / "state/operating-loop"
        p.mkdir(parents=True, exist_ok=True)
        (p / "state.json").write_text(json.dumps(st))

    def tick(self, minutes=0):
        return ol.tick(self.q, now=self.T0 + minutes * 60, runner=self.runner)

    def acted(self, rec, det):
        return [d for d in rec["acted"] if d["detector"] == det]

    def verified(self, rec, det):
        return [d for d in rec["verified"] if d["detector"] == det]

    def staged(self, pattern):
        return sorted((self.q / "next-queue").glob(f"T-*-{pattern}*"))


class QueueRunsOut(OLBase):
    def test_a_useful_queue_runs_out_refills_then_explores(self):
        self._state({"last_explore": self.T0, "last_review_day": ol.now_et(self.T0).strftime("%Y%m%d"),
                     "daily": {ol.now_et(self.T0).strftime("%Y%m%d"): {"lane": 99, "multiply": 99, "exp": 99}}})  # isolate the ladder from the separate explore-budget detector
        self.capacity(live=6)
        for i in range(30):  # only low-yield templates left in ready
            self.ticket(f"econ-decline-claude-conversion-analysis-20261126-r{i}")
        rec = self.tick(0)
        a = self.acted(rec, "queue_exhausted")
        self.assertEqual(a[0]["response"], "refill_existing", rec["acted"])
        self.assertTrue(any("econ_supply.py" in c for c in self.cmds))
        # template flood is handled in the same tick: excess templates are parked, reversibly
        self.assertEqual(self.acted(rec, "template_flood")[0]["response"], "park_templates")
        self.assertLessEqual(len(list((self.q / "ready").glob("T-*"))), 12)
        self.assertGreaterEqual(len(list((self.q / "parked").glob("T-*/PARKED.md"))), 18)
        # nothing new appeared: at the deadline the response fails and the ladder escalates to exploration
        self.capacity(live=6, t=self.T0 + 41 * 60)
        rec2 = self.tick(41)
        self.assertEqual(self.verified(rec2, "queue_exhausted")[0]["status"], "failed")
        self.assertEqual(self.verified(rec2, "template_flood")[0]["status"], "verified")
        a2 = self.acted(rec2, "queue_exhausted")
        self.assertEqual(a2[0]["response"], "explore_stage")
        staged = self.staged("oploop-explore-")
        self.assertTrue(staged, rec2["acted"])
        self.assertIn("t1460u", (staged[0] / "APPROVED").read_text())
        self.assertTrue((staged[0] / "VERIFY.sh").exists())
        # the staged work counts: next tick verifies the exploration response
        rec3 = self.tick(51)
        self.assertEqual(self.verified(rec3, "queue_exhausted")[0]["status"], "verified")
        rows = [json.loads(l) for l in (self.q / "state/operating-loop/decisions.jsonl").read_text().splitlines()]
        self.assertTrue(any(r["status"] == "failed" for r in rows) and any(r["status"] == "verified" for r in rows))


class HandoffsStop(OLBase):
    def _reconcile(self, agent, hours_ago):
        lines = ["batch\tagent\tsent_at\troles\tconfirmed\tratio\tverdict\tchecked_at\tsubmitted\tskipped"]
        for i, h in enumerate(hours_ago):
            t = dt.datetime.fromtimestamp(self.T0 - h * 3600, ET).strftime("%Y-%m-%d %H:%M")
            lines.append(f"T-2{i:04d}\t{agent}\t{t}\t3\t0\t0.0\tlow\t{t}\t\t")
        (self.q / "state" / "handoff-reconcile.tsv").write_text("\n".join(lines) + "\n")
        (self.q / "state" / "stall-detector.json").write_text(json.dumps({"nudged": [f"T-2{i:04d}" for i in range(len(hours_ago))]}))

    def test_b_agent_stops_completing_handoffs(self):
        self.capacity(live=4)
        for i in range(8):
            self.ticket(f"safedose-fix-{i}")
        self._reconcile("dots", [8, 7, 6, 5])
        rec = self.tick(0)
        a = self.acted(rec, "handoff_stall")
        self.assertEqual([x["response"] for x in a], ["confirm_nudge"])
        self.assertIn("nudged 4 of 4", a[0]["result"])
        self.assertIn("never paused", a[0]["result"])
        # still silent two hours later: the loop reallocates capacity (the channel stays open)
        self.capacity(live=4, t=self.T0 + 121 * 60)
        rec2 = self.tick(121)
        self.assertEqual(self.verified(rec2, "handoff_stall")[0]["status"], "failed")
        self.assertEqual(self.acted(rec2, "handoff_stall")[0]["response"], "reallocate_from_agent")
        alloc = json.loads((self.q / "state/operating-loop/allocation.json").read_text())
        self.assertIn("dots", alloc["degraded_agents"])
        rec3 = self.tick(131)
        self.assertEqual(self.verified(rec3, "handoff_stall")[0]["status"], "verified")
        # it recovers: a completion arrives, the agent is restored
        lines = (self.q / "state/handoff-reconcile.tsv").read_text().splitlines()
        t = dt.datetime.fromtimestamp(self.T0 + 130 * 60, ET).strftime("%Y-%m-%d %H:%M")
        lines.append(f"T-29999\tdots\t{t}\t2\t2\t1.0\tok\t{t}\t2\t")
        (self.q / "state/handoff-reconcile.tsv").write_text("\n".join(lines) + "\n")
        self.tick(141)
        alloc = json.loads((self.q / "state/operating-loop/allocation.json").read_text())
        self.assertNotIn("dots", alloc["degraded_agents"])

    def test_b2_dead_agent_becomes_one_batched_exception(self):
        self.capacity(live=0)
        self._reconcile("instinct", [9, 8, 7])
        st = {"ladder": {"handoff_stall:instinct": {"rung": 2}}}
        (self.q / "state/operating-loop").mkdir(parents=True, exist_ok=True)
        (self.q / "state/operating-loop/state.json").write_text(json.dumps(st))
        rec = self.tick(0)
        a = self.acted(rec, "handoff_stall")
        self.assertEqual(a[0]["response"], "escalate_agent")
        self.assertIn("queued for the next 8:30 PM", a[0]["result"])
        asks = []
        sys.modules["needs_rodney_guard"] = types.SimpleNamespace(
            append_ask=lambda question, **k: asks.append(question) or {"ok": True})
        try:
            ol.flush_escalations(self.q, self.T0, ol.load_config(self.q), force=True)
        finally:
            sys.modules.pop("needs_rodney_guard", None)
        self.assertLessEqual(len(asks), 1)
        if asks:
            self.assertIn("Instinct has not completed", asks[0])
        else:
            flushed = list((self.q / "state/operating-loop").glob("escalations-flushed-*.jsonl"))
            self.assertTrue(flushed, "guard rejected the ask, but the exception should be recorded as flushed")
            self.assertIn("Instinct has not completed", "\n".join(p.read_text() for p in flushed))


class LowFitDiscovery(OLBase):
    def test_c_low_fit_strategy_is_retired_and_replaced(self):
        self.capacity(live=7)
        for i in range(8):
            self.ticket(f"vouch-fix-{i}")
        head = "fp\tfirst_seen_et\tlast_seen_epoch\tsource\tkind\tstate\tscore\ttask\turl\ttitle\treason\tstrategy"
        rows = [head]
        for i in range(40):
            rows.append(f"f{i}\tx\t{self.T0 - 3600}\tgh\tbounty\trejected\t0.1\t\tu\tt\tnot a fit\tDS-GH-BOUNTY")
        rows.append(f"g1\tx\t{self.T0 - 3600}\tgh\tbounty\tstaged\t0.9\t\tu\tt\t\tDS-GH-BOUNTY")
        for i in range(10):
            rows.append(f"h{i}\tx\t{self.T0 - 3600}\tats\tjob\tstaged\t0.9\t\tu\tt\t\tDS-ATS-FIT")
        (self.q / "funnels/opportunity-ledger.tsv").write_text("\n".join(rows) + "\n")
        rec = self.tick(0)
        a = self.acted(rec, "low_fit_strategy")
        self.assertEqual([x["key"] for x in a], ["low_fit:DS-GH-BOUNTY"])
        self.assertEqual(a[0]["response"], "retire_strategy")
        self.assertIn("replacement exploration", a[0]["result"])
        self.assertTrue(self.staged("oploop-explore-"))
        self.assertIn("DS-GH-BOUNTY", ol.retired_strategies(self.q))
        # the discovery engine honors the retirement
        import opportunity_engine as oe
        st = {"arms": {"gh-bounty|x": {"family": "gh-bounty", "strategy": "DS-GH-BOUNTY", "next_due": 0},
                       "ats|fit:acme": {"family": "ats", "origin": "fit", "next_due": 0}}}
        picked = oe.pick_arms(st, self.T0, 10, {}, retired=ol.retired_strategies(self.q))
        self.assertEqual(picked, ["ats|fit:acme"])
        self.assertEqual(len(oe.pick_arms(st, self.T0, 10, {})), 2)  # no allocation: unchanged behavior
        rec2 = self.tick(181)
        self.assertEqual(self.verified(rec2, "low_fit_strategy")[0]["status"], "verified")
        self.assertFalse(self.acted(rec2, "low_fit_strategy"))  # not re-decided while retired


class QuotaHit(OLBase):
    def test_d_model_quota_reroutes_to_codex_free_work(self):
        import codex_quota
        codex_quota.write_flag(self.q, dt.datetime.fromtimestamp(time.time() + 86400, ET), "usage limit (test)")
        self.capacity(live=0)
        for i in range(8):
            self.ticket(f"screenhawk-fix-{i}")
        rec = self.tick(0)
        a = self.acted(rec, "quota_hit")
        self.assertEqual(a[0]["key"], "quota:codex")
        self.assertEqual(a[0]["response"], "quota_reroute")
        self.assertTrue(any("apply_stager.py" in c for c in self.cmds), self.cmds)
        alloc = json.loads((self.q / "state/operating-loop/allocation.json").read_text())
        self.assertTrue(alloc["codex_held"])
        ok, why = ol._llm_ok({"now": self.T0, "quotas": {"codex": {"held": True}}}, {}, ol.load_config(self.q))
        self.assertFalse(ok)  # no LLM calls while the model is held
        self.ticket("handoff-dots-apply-batch", sub="next-queue")  # the Codex-free stager produced work
        rec2 = self.tick(10)
        self.assertEqual(self.verified(rec2, "quota_hit")[0]["status"], "verified")


class ProductFinishes(OLBase):
    def test_e_finished_product_gets_a_follow_on(self):
        (self.q / "products.tsv").write_text("key\tname\tkind\turl\nvouch\tVouch\tlive\thttps://vouch.example\n"
                                             "seenclearly\tSeenClearly\tlive\thttps://s.example\n")
        (self.q / "dispatch/funnel-weights.json").write_text(json.dumps(
            {"guidance": {"product": ["No usage measurement yet (wire analytics before more feature work): seenclearly"]}}))
        self.capacity(live=7)
        for i in range(8):
            self.ticket(f"safedose-fix-{i}")
        for name in ("T-501-vouch-ph-launch-fix", "T-502-seenclearly-readme-fix"):
            self.outcome(self.launched(name, self.T0 - 3600), self.T0 - 1800)
        rec = self.tick(0)
        keys = sorted(x["key"] for x in self.acted(rec, "product_done"))
        self.assertEqual(keys, ["product_done:seenclearly", "product_done:vouch"])
        self.assertTrue(self.staged("oploop-distribution-vouch-next-channel"))
        self.assertTrue(self.staged("oploop-products-seenclearly-usage-measurement"))
        rec2 = self.tick(10)
        self.assertEqual({v["status"] for v in self.verified(rec2, "product_done")}, {"verified"})
        self.assertFalse(self.acted(rec2, "product_done"))  # one follow-on per product per 72 h


class HighValueAppears(OLBase):
    def test_f_high_value_opportunity_is_advanced_first(self):
        self.capacity(live=7)
        for i in range(8):
            self.ticket(f"vouch-fix-{i}")
        (self.q / "state/econ-stage-ledger.tsv").write_text(
            "opp_id\tname\tkind\tfit\temail\temail_source\turl\tsource_task\tstage\tnext_action\towner\tdue_et\tevidence\n"
            "abc123\tAcme Health\tconsulting\t5\t\t\thttps://acme.example\tT-1\treplied\tsend proposal outline\tCOS\t\t\n")
        rec = self.tick(0)
        a = self.acted(rec, "high_value")
        self.assertEqual(a[0]["response"], "hv_advance")
        self.assertEqual(rec["acted"][0]["detector"], "high_value")  # highest score this tick
        got = self.staged("oploop-consulting-advance-opp-abc123")
        self.assertTrue(got)
        self.assertEqual((got[0] / "VALUE").read_text().strip(), "A")
        self.assertLess(ol.rank_bias(got[0]), -0.5)
        rec2 = self.tick(10)
        self.assertEqual(self.verified(rec2, "high_value")[0]["status"], "verified")
        self.assertFalse(self.acted(rec2, "high_value"))

    def test_f2_binding_decision_escalates_immediately(self):
        self.capacity(live=7)
        (self.q / "state/operating-loop").mkdir(parents=True, exist_ok=True)
        (self.q / "state/operating-loop/inbox-high-value.json").write_text(json.dumps(
            [{"id": "offer-x", "name": "Contract offer X", "pathway": "consulting", "stage": "offer",
              "next_action": "accept or counter the rate", "needs_rodney": True}]))
        asks = []
        sys.modules["needs_rodney_guard"] = types.SimpleNamespace(
            append_ask=lambda question, **k: asks.append(question) or {"ok": True})
        try:
            rec = self.tick(0)
        finally:
            sys.modules.pop("needs_rodney_guard", None)
        self.assertTrue(self.acted(rec, "high_value"))
        self.assertEqual(len(asks), 1)
        self.assertIn("needs your decision", asks[0])


class ActivityProhibited(OLBase):
    def test_g_prohibited_activity_is_skipped_and_capacity_reallocated(self):
        (self.q / "config/policy_rules.json").write_text(json.dumps({"blackout_windows": [{
            "name": "Holiday outbound blackout", "start": _st(self.T0 - 3600).replace(" ", "T") + "-05:00",
            "end": _st(self.T0 + 86400).replace(" ", "T") + "-05:00", "kinds": ["contact", "public"]}]}))
        self.capacity(live=7)
        send = self.ticket("ada-outreach-send-batch-1")
        fix = self.ticket("ada-audit-draft-1")
        for i in range(6):
            self.ticket(f"vouch-fix-{i}")
        base = ol.compute_allocation({"now": self.T0, "prohibitions": [], "mix": {}, "queue": {}}, {}, ol.load_config(self.q))
        rec = self.tick(0)
        a = self.acted(rec, "prohibited")
        self.assertEqual(a[0]["response"], "prohibit_reallocate")
        alloc = json.loads((self.q / "state/operating-loop/allocation.json").read_text())
        self.assertTrue(alloc["contact_blackout"])
        self.assertLess(alloc["targets"]["consulting"], base["targets"]["consulting"])
        self.assertGreater(alloc["targets"]["jobs"], base["targets"]["jobs"])
        self.assertGreaterEqual(ol.rank_bias(send) - ol.rank_bias(fix), 0.9)
        self.launched(fix.name, self.T0 + 300)  # capacity went to permitted work
        rec2 = self.tick(10)
        self.assertEqual(self.verified(rec2, "prohibited")[0]["status"], "verified")
        self.assertFalse(self.acted(rec2, "prohibited"))  # detected once per window, not every tick
        # the loop never stages contact work during the window
        self.assertFalse([p for p in (self.q / "next-queue").glob("T-*") if ol.prohibited_match(p.name, alloc["prohibited"])])


class IdleWithWork(OLBase):
    def test_h_idle_agents_with_work_get_diagnosed_then_the_dispatcher_kicked(self):
        for i in range(6):
            self.ticket(f"safedose-fix-{i}")
        self.capacity(live=0, dispatcher_age_min=30)
        rec1 = self.tick(0)
        self.assertFalse(self.acted(rec1, "idle_with_work"))  # one low tick is not a pattern
        self.capacity(live=0, t=self.T0 + 600, dispatcher_age_min=40)
        rec2 = self.tick(10)
        a = self.acted(rec2, "idle_with_work")
        self.assertEqual(a[0]["response"], "idle_diagnose")
        self.assertTrue(any("idle_cause.py" in c and "--act" in c for c in self.cmds), self.cmds)
        self.capacity(live=0, t=self.T0 + 36 * 60, dispatcher_age_min=66)
        rec3 = self.tick(36)
        self.assertEqual(self.verified(rec3, "idle_with_work")[0]["status"], "failed")
        self.assertEqual(self.acted(rec3, "idle_with_work")[0]["response"], "kick_dispatcher")
        self.assertTrue(any("launchctl kickstart" in c and "agentqueue.dispatcher" in c for c in self.cmds), self.cmds)
        self.capacity(live=5, t=self.T0 + 46 * 60)
        rec4 = self.tick(46)
        self.assertEqual(self.verified(rec4, "idle_with_work")[0]["status"], "verified")

    def test_h2_paused_queue_is_respected(self):
        (self.q / "PAUSED").write_text("meeting\n")
        for i in range(6):
            self.ticket(f"safedose-fix-{i}")
        self.capacity(live=0)
        rec = self.tick(0)
        self.assertEqual({d["detector"] for d in rec["acted"]}, {"prohibited"})  # pause noted, nothing else acts
        rec2 = self.tick(10)
        self.assertEqual(rec2["acted"], [])
        self.assertFalse([c for c in self.cmds if 'capacity_view.py' not in c])
        self.assertFalse(list((self.q / "next-queue").glob("T-*")))


class Watchdog(OLBase):
    def test_watchdog_alerts_and_kickstarts_a_stopped_loop(self):
        alerts = []
        out = ol.watchdog(self.q, now=self.T0, runner=self.runner, alert=lambda k, r, i: alerts.append((k, i)))
        self.assertEqual(alerts, [("OPLOOP-DOWN", True)])
        self.assertTrue(any("operating-loop" in c and "kickstart" in c for c in self.cmds))
        self.capacity(live=7)
        self.tick(0)
        alerts.clear()
        ol.watchdog(self.q, now=self.T0 + 600, runner=self.runner, alert=lambda k, r, i: alerts.append((k, i)))
        self.assertEqual(alerts, [])
        self.assertIsNotNone(out)

    def test_watchdog_flags_no_value_outside_blackouts_only(self):
        p = self.q / "state/operating-loop"
        p.mkdir(parents=True, exist_ok=True)
        (p / "heartbeat.json").write_text(json.dumps({"epoch": self.T0}))
        with (p / "history.jsonl").open("w") as fh:
            for h in range(0, 50, 2):
                fh.write(json.dumps({"t": self.T0 - (49 - h) * 3600, "points": {"jobs": 10.0}}) + "\n")
        alerts = []
        ol.watchdog(self.q, now=self.T0, runner=self.runner, alert=lambda k, r, i: alerts.append((k, i)))
        self.assertIn(("OPLOOP-NO-VALUE", False), alerts)
        (self.q / "config/policy_rules.json").write_text(json.dumps({"blackout_windows": [{
            "name": "x", "start": _st(self.T0 - 3600).replace(" ", "T") + "-05:00",
            "end": _st(self.T0 + 3600).replace(" ", "T") + "-05:00"}]}))
        alerts.clear()
        ol.watchdog(self.q, now=self.T0, runner=self.runner, alert=lambda k, r, i: alerts.append((k, i)))
        self.assertNotIn(("OPLOOP-NO-VALUE", False), alerts)

    def test_watchdog_survives_malformed_decision_and_history_rows(self):
        p = self.q / "state/operating-loop"
        p.mkdir(parents=True, exist_ok=True)
        (p / "heartbeat.json").write_text(json.dumps({"epoch": self.T0}))
        good = [{"ts": self.T0 - 60, "status": "verified"}, {"ts": self.T0 - 30, "status": "failed"}]
        with (p / "decisions.jsonl").open("w") as fh:
            fh.write(json.dumps(good[0]) + "\n")
            fh.write("null\n[1, 2]\n")
            fh.write(json.dumps({"ts": "2026-12-07T08:00:00-05:00", "status": "failed"}) + "\n")
            fh.write(json.dumps({"ts": None, "status": "failed"}) + "\n")
            fh.write(json.dumps(good[1]) + "\n")
        with (p / "history.jsonl").open("w") as fh:
            fh.write("7\n" + json.dumps({"points": {"jobs": 1.0}}) + "\n")
            fh.write(json.dumps({"t": "yesterday", "points": {"jobs": 1.0}}) + "\n")
            fh.write(json.dumps({"t": self.T0 - 60, "points": {"jobs": 3.0}}) + "\n")
        self.assertEqual(ol._decisions_since(self.q, 0), good)
        out = ol.watchdog(self.q, now=self.T0, runner=self.runner, alert=lambda *a: None)
        self.assertEqual(out["verify_rate_24h"], 0.5)
        self.assertTrue((p / "watchdog.json").exists())


    def test_off_switch_stops_tick_and_quiets_watchdog(self):
        (self.q / "state/operating-loop").mkdir(parents=True, exist_ok=True)
        (self.q / "state/operating-loop/OFF").write_text("off\n")
        self.assertIn("skip", ol.tick(self.q, now=self.T0, runner=self.runner))
        out = ol.watchdog(self.q, now=self.T0 + 3 * 3600, runner=self.runner, alert=lambda *a: None)
        self.assertEqual(out["alerts"], [])
        self.assertFalse([c for c in self.cmds if 'capacity_view.py' not in c])


class CpuSaturation(OLBase):
    def test_saturated_cpu_caps_free_slots_and_staging(self):
        os.environ["OPLOOP_LOADAVG"] = "31.0,12"
        for i in range(6):
            self.ticket(f"safedose-fix-{i}")
        self.capacity(live=2)  # 6 slots free by count, but the CPU has no headroom
        self._state({"idle_ticks": 5, "last_explore": self.T0, "last_review_day": ol.now_et(self.T0).strftime("%Y%m%d")})
        rec = self.tick(0)
        cap = ol.observe(self.q, self.T0)["capacity"]
        self.assertTrue(cap["cpu_saturated"])
        self.assertEqual(cap["free"], 0)
        self.assertEqual(cap["slot_free"], 6)
        self.assertFalse(self.acted(rec, "idle_with_work"))  # not "idle": the CPU is the bottleneck
        self.assertFalse(any("kickstart" in c for c in self.cmds))
        alloc = json.loads((self.q / "state/operating-loop/allocation.json").read_text())
        self.assertTrue(alloc["cpu"]["cpu_saturated"])

    def test_headroom_restores_free_slots(self):
        os.environ["OPLOOP_LOADAVG"] = "6.0,12"
        self.capacity(live=2)
        cap = ol.observe(self.q, self.T0)["capacity"]
        self.assertFalse(cap["cpu_saturated"])
        self.assertEqual(cap["free"], 6)


class Workstreams(OLBase):
    def _ws(self, name, rows):
        d = self.q / "state" / "workstreams"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def test_evidence_moves_allocation_and_underperformer_changes_approach(self):
        h = 3600
        self._ws("agent-services", [{"ts": self.T0 - 80 * h, "kind": "evidence", "count": 4}] +
                 [{"ts": self.T0 - (80 - i) * h, "kind": "action", "note": f"buyer research {i}"} for i in range(6)] +
                 [{"ts": self.T0 - 2 * h, "kind": "learning", "note": "agencies ignore cold scope offers"}])
        self._ws("network-activation", [{"ts": self.T0 - 30 * h, "actions": 3, "responses": 1, "qualified": 1}])
        self._ws("demand-discovery", [{"ts": self.T0 - 5 * h, "evidence": 7}])
        self.capacity(live=6)
        self._state({"last_explore": self.T0, "last_review_day": ol.now_et(self.T0).strftime("%Y%m%d")})
        rec = self.tick(0)
        alloc = json.loads((self.q / "state/operating-loop/allocation.json").read_text())
        ws = alloc["workstreams"]
        self.assertEqual(ws["agent-services"]["verdict"], "less")
        self.assertEqual(ws["network-activation"]["verdict"], "more")
        self.assertEqual(ws["demand-discovery"]["verdict"], "hold")
        self.assertGreater(alloc["targets"]["partnerships"], alloc["targets"]["consulting"])
        back = json.loads((self.q / "state/workstreams/allocation.json").read_text())
        self.assertEqual(back["workstreams"]["agent-services"]["verdict"], "less")
        self.assertEqual(self.acted(rec, "workstream_underperform")[0]["response"], "ws_rebalance")
        # a day later still nothing qualified: the ladder changes approach instead of repeating it
        self.capacity(live=6, t=self.T0 + 1441 * 60)
        rec2 = self.tick(1441)
        self.assertEqual(self.verified(rec2, "workstream_underperform")[0]["status"], "failed")
        self.assertEqual(self.acted(rec2, "workstream_underperform")[0]["response"], "ws_alternative")
        got = self.staged("oploop-explore-ws-agent-services-alternative")
        self.assertTrue(got)
        self.assertIn("Do NOT repeat", (got[0] / "TASK.md").read_text())

    def test_blackout_pauses_the_less_verdict_for_reply_dependent_work(self):
        obs = {"now": self.T0, "prohibitions": [{"activity": "contact", "pathways": ["consulting", "partnerships"]}],
               "workstreams": {"agent-services": {"pathway": "consulting", "first": self.T0 - 100 * 3600, "last": self.T0,
                                                  "7d": {"evidence": 0, "qualified": 0, "actions": 9, "responses": 0, "progress": 0},
                                                  "72h": {"evidence": 0, "qualified": 0, "actions": 9, "responses": 0, "progress": 0}}}}
        v = ol.ws_verdicts(obs, ol.load_config(self.q))
        self.assertEqual(v["agent-services"]["verdict"], "hold")
        self.assertIn("blackout", v["agent-services"]["why"])


class CapacityView(OLBase):
    def test_tick_refreshes_a_stale_capacity_view(self):
        self.capacity(live=6)
        p = self.q / "state" / "capacity-view.json"
        p.write_text(json.dumps({"when": "2026-11-26 14:35 ET", "agents": [{"agent": "codex", "provider": "out: stale"}]}))
        os.utime(p, (self.T0 - 3 * 3600, self.T0 - 3 * 3600))
        self.tick(0)
        self.assertTrue(any("capacity_view.py" in c for c in self.cmds))
        self.cmds.clear()
        os.utime(p, (self.T0, self.T0))
        self.tick(10)
        self.assertFalse(any("capacity_view.py" in c for c in self.cmds))


class Growth(OLBase):
    """t1484u multiplication, assets, handoffs, experiments; t1486u scorer and acquisition removal; t1487u/t1488u lanes."""

    def _today(self):
        return {"last_explore": self.T0, "last_review_day": ol.now_et(self.T0).strftime("%Y%m%d")}

    def _network(self):
        d = self.q / "state" / "workstreams"
        d.mkdir(parents=True, exist_ok=True)
        (d / "network.jsonl").write_text(json.dumps({"ts": ol.stamp(self.T0 - 3600)[:16] + " ET", "workstream": "network",
            "qualified": [{"id": "COMPANY-22-POSITRON", "who": "Person-39 (COMPANY-22)", "path": "employment intro",
                           "why_now": "call Mon; https://jobs.ashbyhq.com/positron/1"}]}) + "\n")

    def test_multiply_dedupes_rejects_speculative_and_records_lineage(self):
        self._network()
        (self.q / "send-queue.tsv").write_text("id\tto\tsubject\n1\tops@knownco.com\tKnownCo intro\n")
        self.capacity(live=6)
        self._state(self._today())
        rec = self.tick(0)
        self.assertEqual(self.acted(rec, "multiply")[0]["response"], "multiply_stage")
        got = self.staged("oploop-explore-multiply-")
        self.assertTrue(got)
        self.assertIn("COMPANY-22-POSITRON", (got[0] / "TASK.md").read_text().upper())
        done = self.home / "T-9001-oploop-explore-multiply-done"
        (done / "evidence").mkdir(parents=True)
        (done / "RESULT.md").write_text("STATUS: SUCCESS\n")
        pid = "network:company-22-positron"
        items = [
            {"parent_id": pid, "kind": "introduction", "name": "Founder of COMPANY-22 portfolio co Acme Robotics",
             "evidence_url": "https://acmerobotics.example/careers", "why": "hiring a mobile lead; Mark can intro",
             "next_action": "ask Mark on Monday's call", "needs_rodney": True, "usefulness": 4, "reach": 2},
            {"parent_id": pid, "kind": "introduction", "name": "KnownCo", "evidence_url": "https://knownco.com/team",
             "why": "x", "next_action": "y"},
            {"parent_id": pid, "kind": "introduction", "name": "Vague idea", "evidence_url": "", "why": "maybe", "next_action": "z"},
            {"parent_id": pid, "kind": "introduction", "name": "Buy an existing SaaS from the portfolio",
             "evidence_url": "https://flippa.example/x", "why": "cheap", "next_action": "make offer"},
            {"parent_id": pid, "kind": "introduction", "name": "Company-10 platform team", "evidence_url": "https://company-10.example",
             "why": "w", "next_action": "n"},
            {"parent_id": pid, "kind": "lookalike_buyer", "name": "Wrong kind", "evidence_url": "https://w.example", "why": "w", "next_action": "n"},
        ]
        (done / "evidence" / "children.json").write_text(json.dumps({"items": items}))
        rec2 = self.tick(10)
        rows = [json.loads(l) for l in (self.q / "state/operating-loop/lineage.jsonl").read_text().splitlines()]
        st = {r["name"]: r["status"] for r in rows}
        self.assertEqual(st["Founder of COMPANY-22 portfolio co Acme Robotics"], "accepted")
        self.assertEqual(st["KnownCo"], "rejected_duplicate")
        self.assertEqual(st["Vague idea"], "rejected_speculative")
        self.assertEqual(st["Buy an existing SaaS from the portfolio"], "rejected_acquisition")
        self.assertEqual(st["Company-10 platform team"], "rejected_excluded")
        self.assertEqual(st["Wrong kind"], "rejected_wrong_kind")
        acc = [r for r in rows if r["status"] == "accepted"][0]
        self.assertEqual(acc["parent"], pid)
        self.assertIn("score", acc["value"])
        self.assertTrue((self.q / "state/workstreams/multiplied.jsonl").exists())
        # the accepted child needs Rodney: a handoff packet is a normal stage, routed to the batched report
        self.assertTrue(self.acted(rec2, "handoff") or self.acted(self.tick(20), "handoff"))
        packets = list((self.q / "state/operating-loop/handoffs").glob("*.md"))
        self.assertTrue(packets)
        text = packets[0].read_text()
        for sec in ("## Context", "## Value", "## Exact next action", "## Materials"):
            self.assertIn(sec, text)
        escalation_dir = self.q / "state/operating-loop"
        recorded = [p.read_text(errors="replace") for p in escalation_dir.glob("escalations-*.jsonl")]
        self.assertIn("handoff:", "\n".join(recorded),
                      "handoff should remain in a pending or flushed report record")
        rec4 = self.tick(40)
        self.assertTrue(any(r["status"] == "verified" for r in self.verified(rec4, "handoff")) or
                        "verified" in (self.q / "state/operating-loop/decisions.jsonl").read_text())
        # a second tick never re-adds the same child or the same packet
        self.tick(50)
        rows2 = (self.q / "state/operating-loop/lineage.jsonl").read_text().splitlines()
        self.assertEqual(len(rows2), len(rows))
        self.assertEqual(len(list((self.q / "state/operating-loop/handoffs").glob("*.md"))), len(packets))

    def test_value_scorer_puts_usefulness_reach_ability_compounding_over_revenue(self):
        assets = [{"id": "ios", "tags": ["ios", "swift"]}, {"id": "agent-queue", "tags": ["workflow automation"]}]
        useful = {"name": "Swift package fix for broken iOS push setup", "why": "hundreds of developers report the "
                  "manual workaround wastes hours; reusable integration", "evidence_url": "https://github.com/x/y/issues/1",
                  "people": 5000}
        money = {"name": "One-off paid gig", "why": "$500 budget", "people": 1}
        a, b = ol.value_score(useful, assets), ol.value_score(money, assets)
        self.assertGreater(a["score"], b["score"] * 3)
        self.assertGreater(a["ability"], b["ability"])
        self.assertEqual(b["revenue_signal"], 1.1)  # revenue is a small downstream bonus, not the gate
        self.assertGreater(ol.value_score(dict(money, usefulness=5, reach=5, ability=5, compounding=5))["score"], a["score"])

    def test_acquisitions_removed_and_customer_acquisition_kept(self):
        self.assertTrue(ol.is_business_acquisition("Buy an existing SaaS on Flippa"))
        self.assertTrue(ol.is_business_acquisition("acquisition marketplace scout"))
        self.assertFalse(ol.is_business_acquisition("competitive pricing and acquisition prep for Vouch and ScreenHawk"))
        self.assertFalse(ol.is_business_acquisition("user acquisition channels for ScreenHawk"))
        for c in ol.DEFAULTS["explore_candidates"]:
            self.assertFalse(ol.is_business_acquisition(c["slug"] + " " + c["idea"]), c)
        pro = ol.obs_prohibitions(self.q, self.T0, ol.load_config(self.q))
        acq = [p for p in pro if p["activity"] == "business_acquisition"]
        self.assertTrue(acq)
        import re as _re
        self.assertTrue(_re.search(acq[0]["match"], "t-1-flippa-listing-scout"))
        self.assertFalse(_re.search(acq[0]["match"], "econ-decline-claude-acquisition-research-20261126-r01"))

    def test_experiments_seeded_expand_tune_and_replace(self):
        self.capacity(live=6)
        self._state(self._today())
        self.tick(0)
        reg = json.loads((self.q / "state/operating-loop/experiments.json").read_text())
        ids = {e["id"] for e in reg["experiments"]}
        for need in ("EXP-WS-AGENT-SERVICES", "EXP-JOBFILTER-3MO", "EXP-FW-1", "EXP-FW-2", "EXP-FW-3", "EXP-MULTIPLY",
                     "EXP-LANE-OSS", "EXP-LANE-UTILITY", "EXP-LANE-INTEGRATIONS", "EXP-LANE-REDELIVER"):
            self.assertIn(need, ids)
        self.assertIn("expand", reg["rules"])
        # age them: a winner, a protected loser and an unprotected loser
        old = self.T0 - 100 * 3600
        for e in reg["experiments"]:
            e["started"] = old
            if e["id"] == "EXP-FW-1":
                e["source"] = {"type": "workstream", "name": "fw1"}
                e["protect"] = "channel"
            if e["id"] == "EXP-WS-DEMAND-DISCOVERY":
                e["source"] = {"type": "workstream", "name": "dd"}
        (self.q / "state/operating-loop/experiments.json").write_text(json.dumps(reg))
        d = self.q / "state" / "workstreams"
        d.mkdir(parents=True, exist_ok=True)
        (d / "fw1.jsonl").write_text(json.dumps({"ts": self.T0 - 90 * 3600, "actions": 9}) + "\n")
        (d / "dd.jsonl").write_text(json.dumps({"ts": self.T0 - 90 * 3600, "actions": 9}) + "\n")
        (d / "network.jsonl").write_text(json.dumps({"ts": self.T0 - 2 * 3600, "qualified": 4, "evidence": 6,
                                                     "responses": {"replies": 1}}) + "\n")
        self.cmds.clear()
        rec = self.tick(10)
        acts = {d["key"]: d["response"] for d in rec["acted"] if d["detector"].startswith("experiment_")}
        self.assertEqual(acts.get("exp:EXP-WS-NETWORK"), "exp_expand")
        self.assertEqual(acts.get("exp:EXP-FW-1"), "exp_tune")  # job channels are tuned, never cut
        reg2 = json.loads((self.q / "state/operating-loop/experiments.json").read_text())
        by = {e["id"]: e for e in reg2["experiments"]}
        self.assertEqual(by["EXP-WS-NETWORK"]["status"], "expanding")
        self.assertEqual(by["EXP-FW-1"]["status"], "active")
        if acts.get("exp:EXP-WS-DEMAND-DISCOVERY"):
            self.assertEqual(acts["exp:EXP-WS-DEMAND-DISCOVERY"], "exp_replace")
            self.assertEqual(by["EXP-WS-DEMAND-DISCOVERY"]["status"], "retired")
            self.assertTrue(any(e.get("replaces") == "EXP-WS-DEMAND-DISCOVERY" for e in reg2["experiments"]))

    def test_lanes_use_idle_capacity_only_and_never_publish(self):
        os.environ["OPLOOP_LOADAVG"] = "31.0,12"
        self.capacity(live=2)
        self._state(self._today())
        rec = self.tick(0)
        self.assertFalse(self.acted(rec, "problem_lane"))  # saturated CPU: no lane work
        os.environ["OPLOOP_LOADAVG"] = "3.0,12"
        self.capacity(live=2, t=self.T0 + 600)
        rec2 = self.tick(10)
        self.assertEqual(self.acted(rec2, "problem_lane")[0]["response"], "lane_stage")
        got = self.staged("oploop-explore-lane-")
        self.assertTrue(got)
        body = (got[0] / "TASK.md").read_text()
        self.assertIn("do NOT do it", body)
        self.assertIn("existing solution", body.lower())
        # a lane row with a ready public step becomes one handoff packet, never a public action
        d = self.q / "state" / "workstreams"
        d.mkdir(parents=True, exist_ok=True)
        (d / "problems-oss.jsonl").write_text(json.dumps({"ts": self.T0, "problem": "fix flaky date parsing in libfoo",
            "evidence_url": "https://github.com/foo/libfoo/issues/12", "status": "verified", "needs_rodney": True,
            "intervention": "PR with tested fix", "reusable": True}) + "\n")
        rec3 = self.tick(20)
        self.assertTrue(self.acted(rec3, "handoff"))
        self.assertFalse([c for c in self.cmds if "gh " in c or "git push" in c])
        m = ol._lane_metrics(self.q, "oss", self.T0 + 1200)
        self.assertEqual(m["problems_solved"], 1)
        self.assertEqual(m["reusable_created"], 1)

    def test_asset_leverage_scores_reuse(self):
        (self.q / "config" / "assets.json").write_text(json.dumps({"assets": [
            {"id": "rfp-matrix", "kind": "internal_tool", "tags": ["rfp", "bid"]},
            {"id": "phantom", "kind": "product", "tags": ["audio"]}]}))
        d = self.q / "state" / "workstreams"
        d.mkdir(parents=True, exist_ok=True)
        (d / "agent-services.jsonl").write_text(json.dumps({"ts": self.T0, "opportunities_qualified": [
            {"offer": "RFP bid desk for small public-sector web vendors", "status": "QUALIFIED"}]}) + "\n")
        self.capacity(live=6)
        self._state(self._today())
        rec = self.tick(0)
        al = json.loads((self.q / "state/operating-loop/asset-leverage.json").read_text())
        by = {a["id"]: a for a in al["assets"]}
        self.assertGreater(by["rfp-matrix"]["score"], 0)
        self.assertTrue(by["phantom"]["unused"])
        self.assertIn("phantom", self.acted(rec, "asset_review")[0]["situation"])


class Learning(OLBase):
    def test_weights_follow_value_and_ladders_follow_success(self):
        st = {"response_stats": {"queue_exhausted|explore_stage": {"n": 6, "ok": 6},
                                 "queue_exhausted|refill_existing": {"n": 6, "ok": 0}}}
        self.assertEqual(ol._ladder(st, "queue_exhausted")[0], "explore_stage")
        self.assertEqual(ol._ladder(st, "queue_exhausted")[-1], "investigate")
        obs = {"now": self.T0, "value": {"points": {"partnerships": 500.0, "jobs": 50.0, "consulting": 5.0}},
               "outcomes": {"machine_min_7d": {"partnerships": 600, "jobs": 6000, "consulting": 3000}}}
        st2 = {}
        ol.learn(self.q, obs, st2, ol.load_config(self.q))
        self.assertGreater(st2["weights"]["partnerships"], st2["weights"]["jobs"])
        self.assertGreater(st2["weights"]["jobs"], st2["weights"]["consulting"])
        alloc = ol.compute_allocation({"now": self.T0, "prohibitions": [], "mix": {}, "queue": {}}, st2, ol.load_config(self.q))
        t = alloc["targets"]
        self.assertAlmostEqual(sum(t.values()), 1.0, places=2)
        self.assertAlmostEqual(t["explore"], 0.2, places=3)
        self.assertTrue(all(0.05 - 1e-6 <= v <= 0.40 + 1e-6 for k, v in t.items() if k != "explore"))

    def test_exhausted_ladder_writes_one_postmortem(self):
        for i in range(6):
            self.ticket(f"safedose-fix-{i}")
        self.capacity(live=0)
        self._state({"idle_ticks": 5, "last_explore": self.T0, "ladder": {"idle_with_work": {"rung": 2}}})
        rec = self.tick(0)  # rung 2 = investigate with the strong model, LLM budget allows it
        self.assertEqual(self.acted(rec, "idle_with_work")[0]["response"], "investigate")
        got = self.staged("oploop-explore-investigate-idle-with-work")
        self.assertTrue(got)
        self.assertEqual((got[0] / "MODEL_TIER").read_text().strip(), "high")
        self.capacity(live=0, t=self.T0 + 26 * 60)
        self.tick(26)
        pm = (self.q / "state" / "postmortems.jsonl").read_text()
        self.assertEqual(pm.count("operating_loop idle_with_work"), 1)
        self.capacity(live=0, t=self.T0 + 60 * 60)
        self.tick(60)  # exhausted ladders wait 6 h and never duplicate the postmortem
        self.assertEqual((self.q / "state" / "postmortems.jsonl").read_text().count("operating_loop idle_with_work"), 1)


class DispatchHook(OLBase):
    def setUp(self):
        super().setUp()
        self._mods = dict(sys.modules)

    def tearDown(self):
        for k in list(sys.modules):
            if k not in self._mods:
                sys.modules.pop(k, None)
        sys.modules.update(self._mods)
        super().tearDown()

    def test_dispatch_rank_uses_loop_bias_inside_a_class_only(self):
        from _rt import dispatch_harness
        mod, _events, _launched, _real = dispatch_harness(self.q, self.home)
        send = self.ticket("ada-outreach-send-batch-2")
        other = self.ticket("ada-outreach-send-batch-3")
        tmpl = self.ticket("econ-decline-claude-job-discovery-20261126-r1")
        base_send, base_other = mod._dispatch_rank(send), mod._dispatch_rank(other)
        self.assertEqual(base_send, base_other)
        p = self.q / "state/operating-loop"
        p.mkdir(parents=True, exist_ok=True)
        (p / "allocation.json").write_text(json.dumps({"epoch": time.time(), "bias": {}, "prohibited": [],
                                                       "folder_bias": {other.name: -1.0}}))
        ol._ALLOC_CACHE.clear()
        self.assertLess(mod._dispatch_rank(other), mod._dispatch_rank(send))
        self.assertEqual(mod._dispatch_rank(other)[0], mod._dispatch_rank(send)[0])  # class unchanged
        self.assertGreater(mod._dispatch_rank(tmpl)[0], mod._dispatch_rank(other)[0])  # templates still last


if __name__ == "__main__":
    unittest.main()
