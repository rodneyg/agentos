#!/usr/bin/env python3
"""Funnel feedback in pipeline_ahead: conversion rates change hunt size and guidance."""
from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import pipeline_ahead as pa  # noqa: E402

ET = dt.timezone(dt.timedelta(hours=-5))
NOW = dt.datetime(2026, 11, 20, 23, 0, tzinfo=ET)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")


def _weights(q: Path, weights: dict, generated="2026-11-20 22:30 ET", guidance=None):
    _write(q / "dispatch" / "funnel-weights.json",
           json.dumps({"generated": generated, "weights": weights, "guidance": guidance or {}}))


class FunnelWeights(unittest.TestCase):
    def test_fresh_weights_and_stale_neutral(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            self.assertEqual(pa.stream_weight(q, "jobs", NOW), 1.0)
            _weights(q, {"jobs": 1.6, "revenue": 0.2, "product": 9})
            self.assertEqual(pa.stream_weight(q, "jobs", NOW), 1.6)
            self.assertEqual(pa.stream_weight(q, "revenue", NOW), 0.5, "clamped to the fairness floor")
            self.assertEqual(pa.stream_weight(q, "product", NOW), 2.0)
            _weights(q, {"jobs": 1.6}, generated="2026-11-17 22:30 ET")
            self.assertEqual(pa.stream_weight(q, "jobs", NOW), 1.0, "stale weights are ignored")

    def test_weighted_tickets(self):
        self.assertEqual(pa.weighted_tickets(10, 1.5), 15)
        self.assertEqual(pa.weighted_tickets(20, 2.0), int(pa.MAX_TICKETS_PER_HUNT * 1.5))
        self.assertEqual(pa.weighted_tickets(6, 0.5), pa.FUNNEL_FAIR_FLOOR)
        self.assertEqual(pa.weighted_tickets(10, 0.5), 5)

    def test_depth_target_raised_never_lowered(self):
        with tempfile.TemporaryDirectory() as td:
            q, home = Path(td) / "q", Path(td) / "home"
            (home / "T-1-apply-fresh-wave").mkdir(parents=True)
            _write(home / "T-1-apply-fresh-wave" / "TITLE", "apply-fresh greenhouse posting")
            _write(home / "T-1-apply-fresh-wave" / "ESTIMATE_MIN", "40")
            q.mkdir()
            with mock.patch.object(pa, "_measured", return_value=(1.0, 0.0)):
                base = pa.workstream_depth(q, "jobs", home=home)["target_min"]
                _weights(q, {"jobs": 1.5}, generated=pa.now_et().strftime("%Y-%m-%d %H:%M ET"))
                up = pa.workstream_depth(q, "jobs", home=home)["target_min"]
                _weights(q, {"jobs": 0.5}, generated=pa.now_et().strftime("%Y-%m-%d %H:%M ET"))
                down = pa.workstream_depth(q, "jobs", home=home)["target_min"]
            self.assertEqual(up, int(round(base * 1.5)))
            self.assertEqual(down, base, "measured depth stays the floor")

    def test_guidance_reaches_hunt_ticket(self):
        spec = pa._discovery_spec("jobs", ["T-1"], guidance=["Do more: role:mobile (4.9% replies on 61)"])
        self.assertIn("role:mobile", spec["body"])

    def test_after_dispatch_sizes_hunt_and_spawns_discovery(self):
        with tempfile.TemporaryDirectory() as td:
            q, home = Path(td) / "q", Path(td) / "home"
            q.mkdir()
            home.mkdir()
            _weights(q, {"jobs": 0.5}, generated=pa.now_et().strftime("%Y-%m-%d %H:%M ET"))
            seen = {}

            def fake_stage(queue, stream, keys, log, dry_run, when=None, home=None, max_tickets=0):
                seen["max_tickets"] = max_tickets
                return []
            spawned = []
            import discover_expand
            with mock.patch.object(pa, "stage_discovery", side_effect=fake_stage), \
                    mock.patch.object(pa, "learning_loop", return_value=[]), \
                    mock.patch.object(pa, "_measured", return_value=(1.0, 600.0)), \
                    mock.patch.object(discover_expand, "spawn_after_dispatch",
                                      side_effect=lambda queue, depths, now=None: spawned.append(depths) or "spawned"):
                res = pa.after_dispatch(q, ["T-5-apply-fresh-greenhouse"], home=home)
            depth = res["by_stream"]["jobs"]
            unweighted = pa.tickets_for_shortfall(depth["shortfall_min"], depth["ratio"])
            self.assertEqual(seen["max_tickets"], pa.weighted_tickets(unweighted, 0.5))
            self.assertLess(seen["max_tickets"], unweighted, "a low-converting stream gets fewer new tickets")
            self.assertEqual(len(spawned), 1, "discovery runs right after the dispatch")
            self.assertEqual(res.get("expand"), "spawned")


if __name__ == "__main__":
    unittest.main()
