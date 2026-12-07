#!/usr/bin/env python3
"""Tests for the Advisor Loop (tools/advisor). Fake backends only: no network, no model calls, temp queue.

  python3 tools/test_advisor_loop.py
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
from advisor import core, providers  # noqa: E402
from advisor.providers.base import CallResult, Provider, ProviderError  # noqa: E402

CALLS = []


class Fake(Provider):
    TYPE = "fake"

    def available(self):
        return (not self.cfg.get("down"), "down" if self.cfg.get("down") else "ok")

    def call(self, messages, timeout=None):
        CALLS.append(self.name)
        if self.cfg.get("fail") == "rate_limit":
            raise ProviderError("rate_limit", "429")
        if "Health check" in messages[-1]["content"]:
            return CallResult("OK", self.model, 0.01)
        return CallResult('```json\n{"assessment":"a","suggestions":[{"id":"S1","title":"Add retries","approach":"x"},'
                          '{"id":"S2","title":"Buy more seats","approach":"purchase a plan"}]}\n```', self.model, 0.01)


providers.REGISTRY["fake"] = Fake
core.build = providers.build


def cfg(backends):
    return {"schema_version": 1, "enabled": True, "selection": {"rule": "highest_rank_available_responsive", "health_ping": True},
            "backends": backends, "session": {"turns": 2}, "handoff": {"max_conversation_tokens": 5000, "context_ratio": 0.5, "chars_per_token": 4, "reply_reserve_tokens": 500},
            "decider": {"max_adopted_per_session": 3, "hard_boundary_patterns": ["\\bpurchas", "\\bbuy\\b"]}, "tickets": {"dedup_days": 14}}


def b(rank, name, **kw):
    d = {"rank": rank, "name": name, "type": "fake", "enabled": True, "model": f"m-{name}", "context_limit_tokens": 8000}
    d.update(kw)
    return d


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.p = core.Paths(self.tmp)
        CALLS.clear()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_highest_rank_wins(self):
        s = core.Selector(self.p, cfg([b(2, "two"), b(1, "one")]), "T")
        self.assertEqual(s.pick().name, "one")

    def test_forced_flag_falls_through(self):
        (self.p.state_dir / "FORCE_UNAVAILABLE_one").write_text("test")
        ev = []
        s = core.Selector(self.p, cfg([b(1, "one"), b(2, "two")]), "T", events=ev)
        self.assertEqual(s.pick().name, "two")
        self.assertTrue(any(e["event"] == "skip" and e["backend"] == "one" for e in ev))
        self.assertIn("one", self.p.events.read_text())

    def test_rate_limited_ping_falls_through(self):
        s = core.Selector(self.p, cfg([b(1, "one", fail="rate_limit"), b(2, "two")]), "T")
        self.assertEqual(s.pick().name, "two")

    def test_mid_session_fallback_keeps_transcript(self):
        c = cfg([b(1, "one"), b(2, "two")])
        s = core.Selector(self.p, c, "T")
        prov = s.pick(ping=False)
        prov.cfg["fail"] = "rate_limit"
        prov2, r = s.converse(prov, [{"role": "user", "content": "hi"}])
        self.assertEqual(prov2.name, "two")
        self.assertIn("fallback", self.p.events.read_text())

    def test_disabled_and_down_skipped(self):
        s = core.Selector(self.p, cfg([b(1, "one", enabled=False), b(2, "two", down=True), b(3, "three")]), "T")
        self.assertEqual(s.pick().name, "three")

    def test_gui_backend_respects_meeting_hold(self):
        (self.tmp / "MEETING_SCREEN_HOLD").write_text("x")
        s = core.Selector(self.p, cfg([b(1, "gui", gui=True), b(2, "cli")]), "T")
        self.assertEqual(s.pick().name, "cli")

    def test_handoff_when_over_budget(self):
        c = cfg([b(1, "one")])
        s = core.Selector(self.p, c, "T")
        prov = s.pick(ping=False)
        st = {"conversation_id": "C-old", "messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "x" * 40000}], "adopted": []}
        path = core.maybe_handoff(self.p, c, st, s, prov, 100, "T")
        self.assertTrue(path and Path(path).exists())
        self.assertNotEqual(st["conversation_id"], "C-old")
        self.assertIn("HANDOFF", st["messages"][1]["content"])
        self.assertLess(core.est_tokens(st["messages"], c), 2000)

    def test_no_handoff_under_budget(self):
        c = cfg([b(1, "one")])
        s = core.Selector(self.p, c, "T")
        st = {"conversation_id": "C-old", "messages": [{"role": "user", "content": "short"}]}
        self.assertIsNone(core.maybe_handoff(self.p, c, st, s, s.pick(ping=False), 10, "T"))

    def test_policy_guard(self):
        sugs = [{"id": "S1", "title": "Add retries"}, {"id": "S2", "title": "Buy more seats", "approach": "purchase"}, {"id": "S3", "title": "x"}]
        d = core.apply_policy([{"id": "S1", "decision": "adopted"}, {"id": "S2", "decision": "adopted"}], sugs, cfg([]), {"adopted": []})
        by = {x["id"]: x for x in d}
        self.assertEqual(by["S1"]["decision"], "adopted")
        self.assertEqual(by["S2"]["decision"], "deferred")
        self.assertEqual(by["S3"]["decision"], "deferred")

    def test_decider_pick_is_labeled_not_a_fallback(self):
        # Regression (Dec 4 2026 20:04 ET): the decider's independent-backend pick logged a bare "selected claude_code"
        # right after a good advisor answer, which read as an unexplained fallback.
        ev = []
        c = cfg([b(1, "one"), b(2, "two")])
        core.Selector(self.p, c, "T", events=ev).pick(ping=False)
        core.Selector(self.p, c, "T", events=ev, role="decider").pick(exclude=("one",), ping=False)
        sel = [e for e in ev if e["event"] == "selected"]
        self.assertTrue(sel[0]["detail"].startswith("role=advisor"))
        self.assertTrue(sel[1]["detail"].startswith("role=decider"))

    def test_money_guard_ignores_non_money_spend(self):
        # Regression (Dec 4 2026): "Check the required browser before spending another attempt" was deferred as spend.
        live = json.loads((TOOLS.parent / "config" / "advisor.json").read_text()) if (TOOLS.parent / "config" / "advisor.json").exists() else None
        if not live:
            self.skipTest("no live config")
        c = cfg([]); c["decider"] = live["decider"]
        sugs = [{"id": "S1", "title": "Check the required browser before spending another attempt"},
                {"id": "S2", "title": "Spend $20 on a bigger plan"}, {"id": "S3", "title": "Pay for more seats"},
                {"id": "S4", "title": "Pay attention to stale rows"}]
        d = core.apply_policy([{"id": x["id"], "decision": "adopted"} for x in sugs], sugs, c, {"adopted": []})
        by = {x["id"]: x["decision"] for x in d}
        self.assertEqual(by, {"S1": "adopted", "S2": "deferred", "S3": "deferred", "S4": "adopted"})

    def test_parse_suggestions(self):
        a, s = core.parse_suggestions('text\n```json\n{"assessment":"ok","suggestions":[{"id":"S1"}]}\n```')
        self.assertEqual((a, len(s)), ("ok", 1))

    def test_live_config_valid(self):
        live = TOOLS.parent / "config" / "advisor.json"
        if live.exists():
            self.assertEqual(core.validate_config(json.loads(live.read_text())), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
