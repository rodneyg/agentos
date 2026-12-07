"""Guard for tools/night_watch.py (Rodney pt1402u 8:58 PM ET and t1405u 9:02 PM ET, Nov 25 2026).

Incident classes: disk filled toward the floor, a Codex quota hold outlived the real limit, the verifier stamped
running jobs as failed, parked work counted as supply, refill empty, finished PRs left open, a stale
waiting-on-Rodney list, duplicate or blackout sends. Also: pathway maturity must rise only when a previously
lower capability is shown consistently, never from raw activity.
"""
import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve()
QUEUE = Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")
sys.path.insert(0, str(QUEUE / "tools"))
import night_watch as nw  # noqa: E402

HDR = "task_id\tkey\tattempt\tlane\tstarted\tfinished\trun_result\tverify_method\tverify_result\tstage\tcause\tfolder\trecorded\n"


def mkfolder(root, name, evidence=True):
    f = root / name
    (f / "evidence").mkdir(parents=True, exist_ok=True)
    if evidence:
        (f / "evidence" / "out.tsv").write_text("row\n")
    return f


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.q = Path(self.tmp.name)
        for d in ("state", "dispatch", "funnels", "reports", "tools"):
            (self.q / d).mkdir()
        (self.q / "events.log").write_text("")

    def tearDown(self):
        self.tmp.cleanup()

    def attempts(self, rows):
        lines = [HDR]
        for key, folder, res, when, method in rows:
            ts = when.isoformat()
            lines.append(f"{key}\t{key}\t1\theadless\t{ts}\t{ts}\tRUN_OK\t{method}\t{res}\tX\t\t{folder}\t{ts}\n")
        (self.q / "dispatch" / "attempts.tsv").write_text("".join(lines))


class Classify(Base):
    def test_pathways_and_steps(self):
        self.assertEqual(nw.classify("/h/T-1-econ-decline-claude-job-discovery-20261125")[:2], ("jobs", "discover"))
        self.assertEqual(nw.classify("/h/T-2-handoff-dots-apply-1125")[:2], ("jobs", "execute"))
        self.assertEqual(nw.classify("/h/T-3-econ-scout-vouch-buyer-intent-leads")[:2], ("buyers", "discover"))
        self.assertEqual(nw.classify("/h/T-4-topup-consulting-leads-10-shopify")[0], "consulting")
        self.assertEqual(nw.classify("/h/T-5-github-pr-phantom-116-merge")[:2], (None, None))


class Maturity(Base):
    def test_levels_need_verified_evidence_and_spread(self):
        root = self.q / "home"
        t0 = nw.NIGHT_START + dt.timedelta(minutes=10)
        rows = []
        for i in range(3):  # 3 PASS in 3 distinct hours with evidence -> consistent
            f = mkfolder(root, f"T-{10+i}-econ-decline-claude-job-discovery-x")
            rows.append((f"T-{10+i}", str(f), "PASS", t0 + dt.timedelta(hours=i), "script"))
        for i in range(10):  # lots of activity, all in one hour, no evidence -> shown at most "not shown"
            f = mkfolder(root, f"T-{50+i}-econ-scout-vouch-buyer-intent-leads", evidence=False)
            rows.append((f"T-{50+i}", str(f), "PASS", t0, "script"))
        self.attempts(rows)
        m = nw.pathway_matrix(self.q, nw.NIGHT_START, nw.NIGHT_END)
        self.assertEqual(m["jobs"]["discover"]["level"], 3)
        self.assertEqual(m["buyers"]["discover"]["level"], 0)

    def test_rating_rises_only_to_consistent_from_lower_baseline(self):
        root = self.q / "home"
        t0 = nw.NIGHT_START + dt.timedelta(minutes=10)
        rows = [(f"T-{20+i}", str(mkfolder(root, f"T-{20+i}-handoff-dots-apply-x")), "PASS",
                 t0 + dt.timedelta(hours=i), "script") for i in range(4)]
        rows += [(f"T-{30+i}", str(mkfolder(root, f"T-{30+i}-econ-scout-vouch-buyer-intent-leads")), "PASS",
                  t0, "script") for i in range(5)]  # repeated but one hour only
        self.attempts(rows)
        st = nw.ensure_baseline(self.q)
        self.assertEqual(st["ratings"]["jobs"]["execute"]["rating"], 0)
        # Nov 26 2026 review: handoff sends alone are not execution; nothing rises without an outside confirmation
        self.assertNotIn("jobs/execute", nw.apply_raises(self.q, nw.pathway_matrix(self.q, nw.NIGHT_START, nw.NIGHT_END), "t"))
        (self.q / "state").mkdir(parents=True, exist_ok=True)
        (self.q / "state" / "external_confirmations.tsv").write_text(
            "confirmed_at\ttask\n" + "".join(f"2026-11-25 22:00\tT-{20+i}\n" for i in range(4)))
        raised = nw.apply_raises(self.q, nw.pathway_matrix(self.q, nw.NIGHT_START, nw.NIGHT_END), "t")
        self.assertIn("jobs/execute", raised)
        self.assertNotIn("buyers/discover", raised)
        again = nw.apply_raises(self.q, nw.pathway_matrix(self.q, nw.NIGHT_START, nw.NIGHT_END), "t2")
        self.assertEqual(again, [])  # never raised twice, never lowered


class Checks(Base):
    def test_verifier_stamp_while_runner_alive(self):
        f = "/Users/x/T-99-econ-job-discovery"
        when = nw.now_et() - dt.timedelta(minutes=5)
        self.attempts([("T-99", f, "MISSING", when, "none")])
        ctx = {"now": nw.now_et(), "prior": [], "last_at": None,
               "runners": [{"pid": 1, "runner": "claude", "folder": f, "start": when - dt.timedelta(minutes=3)}]}
        r = nw.check_verifier(self.q, False, ctx)
        self.assertFalse(r["ok"])
        ctx["runners"][0]["start"] = when + dt.timedelta(minutes=1)  # relaunch after the stamp is fine
        self.assertTrue(nw.check_verifier(self.q, False, ctx)["ok"])

    def test_duplicate_and_blackout_sends(self):
        hdr = "sent_at_et\tto_norm\tsubject_norm\tbody_hash\tto\tsubject\tgmail_message_id\tthread_id\tsource\ttask\tstatus\n"
        rows = [hdr,
                "2026-11-25 21:10\contact-a9bd6b6f@example.com\thello - x\th1\contact-a9bd6b6f@example.com\tHello\tm1\tt1\toutreach_sender\tT-1\tsent\n",
                "2026-11-25 21:40\contact-a9bd6b6f@example.com\thello - x\th1\contact-a9bd6b6f@example.com\tHello\tm2\tt2\toutreach_sender\tT-1\tsent\n",
                "2026-11-26 10:00\contact-8f74ae66@example.com\tpitch - y\th2\contact-8f74ae66@example.com\tPitch\tm3\tt3\tdirect_send\tT-2\tsent\n",
                "2026-11-26 11:00\contact-24ea02d4@example.com\tre: hi\th3\contact-24ea02d4@example.com\tRe: hi\tm4\tt4\tgmail-sent-backfill\t\tsent\n"]
        (self.q / "sent-ledger.tsv").write_text("".join(rows))
        self.attempts([])
        r = nw.check_duplicates(self.q, False, {"now": nw.now_et()})
        self.assertFalse(r["ok"])
        self.assertEqual(len(r["duplicate_sends"]), 1)
        self.assertEqual(r["blackout_tool_sends"], 1)

    def test_waiting_list_stale_is_flagged(self):
        old = (nw.now_et() - dt.timedelta(hours=2)).strftime("%Y-%m-%d %H:%M ET")
        (self.q / "state" / "waiting_on_rodney.json").write_text(json.dumps({"generated_at_et": old, "items": [1]}))
        r = nw.check_waiting(self.q, False, {"now": nw.now_et()})
        self.assertFalse(r["ok"])

    def test_codex_stale_hold_waits_one_grace_check_then_probes(self):
        import codex_quota as cq
        now = nw.now_et()
        cq.write_flag(self.q, now + dt.timedelta(days=4), "limit", source="t")
        orig = cq.real_rate_limits
        cq.real_rate_limits = lambda *a, **k: {"primary": {"used_percent": 0.0}, "rate_limit_reached_type": None,
                                               "_seen_mtime": (now + dt.timedelta(seconds=5)).timestamp()}
        try:
            ctx = {"now": now, "prior": [], "runners": [], "last_at": None}
            r1 = nw.check_codex(self.q, True, ctx)
            self.assertTrue(r1["stale_hold"])
            self.assertEqual(r1["fix"]["action"], "wait")
            later = now + dt.timedelta(minutes=30)
            ctx2 = {"now": later, "prior": [{"at": now.strftime("%Y-%m-%d %H:%M:%S ET"),
                                             "checks": {"codex_lockout": r1}}], "runners": [], "last_at": now}
            r2 = nw.check_codex(self.q, True, ctx2)
            self.assertTrue(r2.get("healed"))
            self.assertEqual(cq.launch_allowance(self.q, now=later)[0], 1)  # one probe, not a flood
        finally:
            cq.real_rate_limits = orig

    def test_report_written_with_all_classes(self):
        self.attempts([])
        (self.q / "state" / f"night_watch_{nw.NIGHT}.jsonl").write_text(json.dumps(
            {"at": "2026-11-25 21:30:00 ET", "checks": {"disk_free": {"ok": True, "free_gib": 92.0},
                                                        "waiting_on_rodney": {"ok": False, "healed": True}}, "pms": {}}) + "\n")
        p = nw.write_report(self.q, final=False)
        text = p.read_text()
        for cls in nw.CLASSES:
            self.assertIn(cls, text)
        self.assertIn("self-healed", text)
        self.assertNotIn("%", text.split("## Economic pathways")[1].split("| Pathway")[0].replace("80%+", ""))


class SupplyRace(Base):
    def test_folder_claimed_mid_scan_is_not_stale(self):
        import capacity_guardian as cg
        gone = self.q / "ready" / "T-1-econ-decline-claude-acquisition-research-x"
        orig = cg._eligible_ready
        cg._eligible_ready = lambda q, *a, **k: [gone]
        try:
            r = nw.check_supply(self.q, False, {"now": nw.now_et()})
        finally:
            cg._eligible_ready = orig
        self.assertTrue(r["ok"])


class FalsePositive(Base):
    def test_annotated_false_positive_is_excluded_and_named(self):
        checks = [{"at": "2026-11-25 21:11:38 ET", "checks": {"stale_supply": {"ok": False}}}]
        s = nw.summarize(checks, {"2026-11-25 21:11:38 ET|stale_supply": "PM-097 race"})
        self.assertTrue(s["stale_supply"]["verdict"].startswith("zero hits"))
        self.assertIn("PM-097", s["stale_supply"]["verdict"])
        self.assertEqual(nw.summarize(checks)["stale_supply"]["verdict"], "FAILED")


class Pm075AndPathwayTag(Base):
    def test_prestart_stamp_then_live_run_is_flagged(self):
        now = nw.now_et()
        (self.q / "events.log").write_text(
            (now - dt.timedelta(minutes=2)).strftime("%Y-%m-%d %H:%M:%S ET") + "\tT-7\tdispatch-runner-prestart-exit\tx\n")
        ctx = {"now": now, "last_at": now - dt.timedelta(minutes=30), "prior": [],
               "runners": [{"pid": 5, "runner": "claude", "folder": "/h/T-7-econ-lead-discovery",
                            "start": now - dt.timedelta(minutes=2) + dt.timedelta(seconds=1)}]}
        r = nw.check_claude_double(self.q, False, ctx)
        self.assertFalse(r["ok"])
        ctx["runners"][0]["start"] = now - dt.timedelta(minutes=20)
        self.assertTrue(nw.check_claude_double(self.q, False, ctx)["ok"])

    def test_pathway_file_overrides_slug(self):
        f = self.q / "T-9-learn-outreach-responses-1125"
        f.mkdir()
        (f / "PATHWAY").write_text("consulting\n")
        (f / "CATEGORY").write_text("learn\n")
        self.assertEqual(nw.classify(str(f))[:2], ("consulting", "learn"))


class Tracked(Base):
    def test_tracked_rows_show_latest_verdict_or_location(self):
        root = self.q / "home"
        f = mkfolder(root, "T-31-mon-buyers-next10-drafts-held")
        self.attempts([("T-31", str(f), "PASS", nw.NIGHT_START + dt.timedelta(hours=1), "script")])
        (self.q / "ready").mkdir()
        (self.q / "ready" / "T-32-fix-pr-x").mkdir()
        (self.q / "state" / f"night_watch_tracked_{nw.NIGHT}.json").write_text(json.dumps(
            [{"id": "T-31", "label": "drafts"}, {"id": "T-32", "label": "fix"}]))
        rows = {r["id"]: r["status"] for r in nw.tracked_status(self.q)}
        self.assertTrue(rows["T-31"].startswith("PASS"))
        self.assertIn("ready", rows["T-32"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
