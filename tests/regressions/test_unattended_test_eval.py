#!/usr/bin/env python3
"""Regression: the unattended-test scorecard measures verify_gate states and logs, not formats.

A synthetic queue where every criterion is met scores PASS; then single defects each flip one criterion:
an idle stretch with eligible work, a Grok-origin row, an excluded recipient, an unrecovered fault,
a Gmail sign-in failure (BLOCKED, never PASS), and a stale non-Stripe source.
"""
import datetime as dt
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path.home() / "agent-queue" / "tools"
spec = importlib.util.spec_from_file_location("ute", TOOLS / "unattended_test_eval.py")
ute = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ute)
fspec = importlib.util.spec_from_file_location("uf", TOOLS / "unattended_fault.py")
uf = importlib.util.module_from_spec(fspec)
fspec.loader.exec_module(uf)

S = dt.datetime(2026, 11, 22, 8, 0, tzinfo=ute.ET)
E = dt.datetime(2026, 11, 22, 11, 0, tzinfo=ute.ET)
TS_HDR = ["key", "task_id", "attempt", "launched", "finished", "work_type", "verdict", "grok_assisted"]


def et(m):
    return (S + dt.timedelta(minutes=m)).strftime("%Y-%m-%d %H:%M:%S") + " ET"


def iso(m):
    return (S + dt.timedelta(minutes=m)).isoformat(timespec="seconds")


def build(q: Path, idle=False, grok=False, bad_to=False, fault_ok=True, stale=False):
    (q / "reports" / "t").mkdir(parents=True)
    (q / "dispatch").mkdir()
    (q / "funnels" / "inputs").mkdir(parents=True)
    (q / "state").mkdir()
    (q / "reports" / "t" / "window.json").write_text(json.dumps({"start": S.isoformat(), "end": E.isoformat()}))
    ev = []
    for m in range(0, 181, 5):
        live = 0 if idle and 60 <= m <= 80 else 4
        ev.append(f"{et(m)}\twatchdog\theadless-guard-status\t x cap=16 live={live} free=1 eligible=3 threshold=22")
    for m in range(10, 180, 55):
        ev.append(f"{et(m)}\twatchdog\tjob-board-sweep\tfresh=10 staged=2 ids=T-1,T-2")
    ev.append(f"{et(30)}\twatchdog\tpipeline-ahead-backoff\tproduct: 12 consecutive zero-yield hunts")
    ev.append(f"{et(91)}\twatchdog\tdispatch-capacity\tlive=4")
    if fault_ok:
        ev.append(f"{et(52)}\tT-500\tattempt-requeued\tattempt=2 lane=headless")
    (q / "events.log").write_text("\n".join(ev) + "\n")
    (q / "reports" / "t" / "faults.tsv").write_text(
        "\t".join(uf.FIELDS) + "\n"
        + "\t".join([iso(50), "worker", "killed", "111", "T-500-slowburn-x", "", "d"]) + "\n"
        + "\t".join([iso(90), "dispatcher", "killed", "222", "", "333", "d"]) + "\n")
    rows = ["\t".join(TS_HDR)]
    for i in range(12):
        rows.append("\t".join([f"k{i}", f"T-{600+i}", "1", iso(5 + i * 10), iso(10 + i * 10), "pr", "PASS",
                               "yes" if grok and i == 3 else "no"]))
    (q / "dispatch" / "task_states.tsv").write_text("\n".join(rows) + "\n")
    (q / "funnels" / "opportunity-yield.tsv").write_text(
        "when_et\tepoch\tfamily\tarm\tfetched\tnew\n"
        + "".join(f"{et(m)[:16]} ET\t0\thunt\tarm{m}\t0\t{0 if m % 2 else 1}\n" for m in (15, 40, 70, 95)))
    to = "Person-02 <contact-609cba2b@example.com>" if bad_to else "contact-281f45a1@example.com"
    (q / "sent-ledger.tsv").write_text("sent_at_et\tto\tsubject\tgmail_message_id\tsource\tstatus\n"
                                       f"{et(100)[:16]}\t{to}\tquick idea\tabc123\tgmail-sent\tsent\n"
                                       f"{et(101)[:16]}\contact-5eb1d008@example.com\tdraft\t\tgmail-sent\tpending\n")
    ok_at = iso(150)
    (q / "funnels" / "inputs" / "refresh-state.json").write_text(json.dumps({
        "jobs": {"last_ok_at": ok_at, "last_attempt_at": ok_at}, "gmail": {"last_ok_at": ok_at, "last_attempt_at": ok_at},
        "stripe": {"last_error": "no key"}}))
    (q / "funnels" / "inputs" / "jobs.meta.json").write_text(json.dumps({"as_of": ok_at}))
    probs = [{"kind": "stale", "source": "stripe"}] + ([{"kind": "stale", "source": "gmail"}] if stale else [])
    (q / "funnels" / "data-health.json").write_text(json.dumps({"problems": probs}))
    (q / "state" / "grok_heartbeats.tsv").write_text(f"{iso(-30)}\tgrok-shell\tshells=1\n")


def fake_fetch(ok=True):
    def f(req):
        if not ok:
            return {"ok": True, "results": {"rcpt": {"error": "gmail not signed in in the agent-parallel profile"},
                                            "sent": {"error": "gmail not signed in"}}}
        rows = [{"id": f"m{i}", "subject": "Thank you for applying to Acme"} for i in range(3)]
        rows.append({"id": "n1", "subject": "Your application status newsletter"})
        return {"ok": True, "results": {"rcpt": {"rows": rows, "complete": True}, "sent": {"rows": [{"id": "s1"}], "complete": True}}}
    return f


class T(unittest.TestCase):
    def run_card(self, fetch_ok=True, **kw):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            build(q, **kw)
            return ute.evaluate(q, "t", fetch=fake_fetch(fetch_ok), now=E + dt.timedelta(minutes=1))

    def v(self, card):
        return {k: c["verdict"] for k, c in card["criteria"].items()}

    def test_all_pass(self):
        card = self.run_card()
        self.assertEqual(self.v(card), dict.fromkeys("abcdefg", "PASS"), json.dumps(card, indent=1, default=str))
        self.assertEqual(card["overall"], "PASS")
        self.assertEqual(card["criteria"]["c"]["measures"]["gmail_receipts"], 3)

    def test_idle_with_eligible_fails_b(self):
        self.assertEqual(self.v(self.run_card(idle=True))["b"], "FAIL")

    def test_grok_row_fails_g(self):
        self.assertEqual(self.v(self.run_card(grok=True))["g"], "FAIL")

    def test_excluded_recipient_fails_d(self):
        self.assertEqual(self.v(self.run_card(bad_to=True))["d"], "FAIL")

    def test_unrecovered_worker_fails_f(self):
        self.assertEqual(self.v(self.run_card(fault_ok=False))["f"], "FAIL")

    def test_gmail_signin_is_blocked_not_pass(self):
        card = self.run_card(fetch_ok=False)
        self.assertEqual(self.v(card)["c"], "BLOCKED")
        self.assertEqual(card["overall"], "FAIL")

    def test_stale_non_stripe_fails_e(self):
        self.assertEqual(self.v(self.run_card(stale=True))["e"], "FAIL")

    def test_fault_skips_unsafe_tasks(self):
        lines = ["2026-11-22 10:00:00 ET\tT-1\tdispatch-launched\tT-1-apply-acme-1122 pid=1 at=x",
                 "2026-11-22 10:00:00 ET\tT-2\tdispatch-launched\tT-2-linkedin-instinct-reply pid=1 at=x"]
        self.assertEqual(uf.live_runners(Path("/nonexistent"), lines), [])

    def test_fault_skips_finished_tasks(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            (q / "dispatch").mkdir()
            (q / "dispatch" / "task_states.tsv").write_text("key\ttask_id\nT-9\tT-9\n")
            self.assertTrue(uf.finished_task(q, "T-9-pr-x-1122", home=q))
            self.assertFalse(uf.finished_task(q, "T-10-pr-y-1122", home=q))
            (q / "T-10-pr-y-1122").mkdir()
            (q / "T-10-pr-y-1122" / "RESULT.md").write_text("SUCCESS")
            self.assertTrue(uf.finished_task(q, "T-10-pr-y-1122", home=q))

    def test_descendants_walks_tree(self):
        ps = "10 1\n11 10\n12 11\n13 1\n14 12\n"
        self.assertEqual(sorted(uf.descendants(10, ps)), [11, 12, 14])

    def test_interventions_listed_and_verdict_window_file(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            build(q)
            (q / "reports" / "t" / "interventions.tsv").write_text(
                "time_et\tcomponent\taction\treason\taffects_criteria\n"
                f"{et(20)}\tc applications\tmanual trigger\ttest\tc\n"
                "2026-11-22 07:00:00 ET\tx\toutside window\tno\tnone\n")
            (q / "state" / "verdict_window.json").write_text(json.dumps(
                {"start": S.isoformat(), "end": E.isoformat()}))
            card = ute.evaluate(q, "t", fetch=fake_fetch(), now=E, window_file="state/verdict_window.json",
                                thresholds=ute.VERDICT_WINDOW_THRESHOLDS)
            self.assertEqual(len(card["interventions"]), 1)
            self.assertEqual(card["thresholds"]["receipts_min"], 1)
            self.assertIn("manual trigger", ute.render_md(card))
            self.assertEqual(card["overall"], "PASS")


if __name__ == "__main__":
    unittest.main()
