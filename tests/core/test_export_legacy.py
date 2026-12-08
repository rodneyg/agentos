"""Golden-file test for core/export.py: .agentos/ state to the legacy Dashboard ledger shape.

Fixture state is fixed (fake tickets, fixed timestamps, example.com only). Regenerate the golden
files after an intended change with:  AGENTOS_UPDATE_GOLDEN=1 python3 -m unittest tests/core/test_export_legacy.py
"""
import ast
import csv
import json
import os
import subprocess
import sys
from pathlib import Path

from _base import ROOT, CoreCase
from core import export, util

GOLDEN = Path(__file__).resolve().parent / "golden" / "legacy_export"
STATE_TOKEN = "<STATE>"


def legacy_fields(rel: str, name: str) -> list:
    """Evaluate a module-level column list in a legacy writer without importing the module."""
    tree = ast.parse((ROOT / rel).read_text())
    ns: dict = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in (name, "STATE_NAMES")
                                                for t in node.targets):
            exec(compile(ast.Module(body=[node], type_ignores=[]), rel, "exec"), {}, ns)
    return list(ns[name])


def ticket(tid, kind, lane, state, launches, created, **extra):
    hist = [{"at": created, "state": "queued"}] + [{"at": a, "state": "running"} for a in launches]
    return {"id": tid, "title": "fixture " + tid, "kind": kind, "lane": lane, "prompt": "", "playbook": "",
            "state": state, "created": created, "updated": created, "attempts": len(launches),
            "history": hist, "meta": {}, **extra}


class LegacyExportTests(CoreCase):
    def setUp(self):
        super().setUp()
        sd = self.cfg.state_dir
        self.sd = sd
        tdir = sd / "tickets"
        tdir.mkdir(parents=True, exist_ok=True)
        tz = "-05:00"
        fixtures = [
            ticket("T-20261208-090000-aa01", "digest", "default", "done", ["2026-12-08T09:00:05" + tz],
                   "2026-12-08T09:00:00" + tz, verdict="PASS", workdir=str(sd / "work" / "T-20261208-090000-aa01")),
            ticket("T-20261208-091000-bb02", "outreach", "email", "failed",
                   ["2026-12-08T09:10:05" + tz, "2026-12-08T09:40:05" + tz], "2026-12-08T09:10:00" + tz,
                   verdict="FAIL", workdir=str(sd / "work" / "T-20261208-091000-bb02")),
            ticket("T-20261208-092000-cc03", "task", "default", "blocked", ["2026-12-08T09:20:05" + tz],
                   "2026-12-08T09:20:00" + tz, verdict="BLOCKED"),
            ticket("T-20261208-093000-dd04", "task", "default", "failed", ["2026-12-08T09:30:05" + tz],
                   "2026-12-08T09:30:00" + tz, verdict="EMPTY"),
            ticket("T-20261208-095000-ee05", "task", "default", "queued", [], "2026-12-08T09:50:00" + tz),
        ]
        for t in fixtures:
            util.write_json(tdir / ("%s.json" % t["id"]), t)
        outcomes = [
            {"at": "2026-12-08T09:02:00" + tz, "ticket": "T-20261208-090000-aa01", "lane": "default", "runner": "mock",
             "verdict": "PASS", "state": "awaiting_approval", "reasons": [], "outbound": [{"id": "O-1", "blocked": []}]},
            {"at": "2026-12-08T09:12:00" + tz, "ticket": "T-20261208-091000-bb02", "lane": "email", "runner": "mock",
             "verdict": "FAIL", "state": "failed", "reasons": ["runner error: claude CLI not found", "no RESULT.json"],
             "outbound": []},
            {"at": "2026-12-08T09:22:00" + tz, "ticket": "T-20261208-092000-cc03", "lane": "default", "runner": "mock",
             "verdict": "BLOCKED", "state": "blocked", "reasons": ["needs a sign-in\tcode"], "outbound": []},
            {"at": "2026-12-08T09:32:00" + tz, "ticket": "T-20261208-093000-dd04", "lane": "default", "runner": "mock",
             "verdict": "EMPTY", "state": "failed", "reasons": ["SUCCESS with nothing produced"], "outbound": []},
            {"at": "2026-12-08T09:42:00" + tz, "ticket": "T-20261208-091000-bb02", "lane": "email", "runner": "mock",
             "verdict": "FAIL", "state": "failed", "reasons": ["proof file missing or empty: out/a.md"], "outbound": []},
        ]
        lines = [json.dumps(o, sort_keys=True) for o in outcomes]
        # A duplicate line and a corrupt line: the duplicate is dropped, the corrupt one skipped.
        lines.insert(1, lines[0])
        lines.insert(3, "{not json")
        (sd / "outcomes.jsonl").write_text("\n".join(lines) + "\n")
        self.out = self.tmp / "legacy"

    def _normalized(self, name):
        text = (self.out / "dispatch" / name).read_text()
        return text.replace(str(self.sd.resolve()), STATE_TOKEN).replace(str(self.sd), STATE_TOKEN)

    def test_matches_golden_files(self):
        res = export.export_legacy(self.sd, self.out)
        self.assertEqual(res["task_states_rows"], 5)
        self.assertEqual(res["attempts_rows"], 5)
        for name in ("task_states.tsv", "attempts.tsv"):
            got = self._normalized(name)
            gp = GOLDEN / (name + ".golden")  # .golden because the repo ignores *.tsv
            if os.environ.get("AGENTOS_UPDATE_GOLDEN") == "1":
                gp.parent.mkdir(parents=True, exist_ok=True)
                gp.write_text(got)
            self.assertEqual(got, gp.read_text(), "%s drifted from the golden file" % name)

    def test_columns_match_legacy_writers(self):
        self.assertEqual(export.TASK_STATES_FIELDS, legacy_fields("tools/verify_gate.py", "LEDGER_FIELDS"))
        self.assertEqual(export.ATTEMPTS_FIELDS, legacy_fields("tools/attempts.py", "FIELDS"))

    def test_dashboard_style_reader_sees_rows(self):
        export.export_legacy(self.sd, self.out)
        with open(self.out / "dispatch" / "task_states.tsv", newline="") as f:
            rows = list(csv.DictReader(f, delimiter="\t"))
        latest = {}
        for r in rows:
            util.parse_iso(r["finished"])  # the Dashboard parses these with fromisoformat
            latest[r["task_id"]] = r
        self.assertEqual({k: v["verdict"] for k, v in latest.items()}, {
            "T-20261208-090000-aa01": "PASS", "T-20261208-091000-bb02": "FAIL",
            "T-20261208-092000-cc03": "BLOCKED", "T-20261208-093000-dd04": "EMPTY"})
        self.assertEqual(latest["T-20261208-091000-bb02"]["attempt"], "2")
        self.assertNotIn("yes", {r["independently_verified"] for r in rows})

    def test_export_is_deterministic(self):
        export.export_legacy(self.sd, self.out)
        first = [self._normalized(n) for n in ("task_states.tsv", "attempts.tsv")]
        export.export_legacy(self.sd, self.out)
        self.assertEqual(first, [self._normalized(n) for n in ("task_states.tsv", "attempts.tsv")])

    def test_refuses_to_overwrite_a_ledger_it_did_not_write(self):
        live = self.out / "dispatch" / "task_states.tsv"
        live.parent.mkdir(parents=True)
        live.write_text("key\ttask_id\nlive\trow\n")
        with self.assertRaises(export.ExportError):
            export.export_legacy(self.sd, self.out)
        self.assertEqual(live.read_text(), "key\ttask_id\nlive\trow\n")

    def test_refuses_export_inside_state_dir(self):
        with self.assertRaises(export.ExportError):
            export.export_legacy(self.sd, self.sd / "legacy")

    def test_empty_state_writes_headers_only(self):
        empty = self.tmp / "empty-state"
        empty.mkdir()
        res = export.export_legacy(empty, self.out)
        self.assertEqual((res["task_states_rows"], res["attempts_rows"]), (0, 0))
        text = (self.out / "dispatch" / "attempts.tsv").read_text()
        self.assertEqual(text, "\t".join(export.ATTEMPTS_FIELDS) + "\n")

    def test_unreadable_outcomes_is_an_error_not_empty(self):
        p = self.sd / "outcomes.jsonl"
        p.unlink()
        p.mkdir()  # reading a directory raises an OSError that is not FileNotFoundError
        with self.assertRaises(export.ExportError) as cm:
            export.export_legacy(self.sd, self.out)
        self.assertIn(str(p), str(cm.exception))
        self.assertIsInstance(cm.exception.__cause__, OSError)
        self.assertFalse((self.out / "dispatch" / "task_states.tsv").exists())

    def test_cli_export_legacy(self):
        p = subprocess.run([sys.executable, "-m", "core", "export-legacy", "--out", str(self.out)],
                           cwd=str(ROOT), capture_output=True, text=True, env=dict(os.environ), timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('"task_states_rows": 5', p.stdout)
        p2 = subprocess.run([sys.executable, "-m", "core", "export-legacy", "--out", str(self.sd / "x")],
                            cwd=str(ROOT), capture_output=True, text=True, env=dict(os.environ), timeout=60)
        self.assertEqual(p2.returncode, 2)
        self.assertIn("outside the core state dir", p2.stderr)


if __name__ == "__main__":
    import unittest
    unittest.main()
