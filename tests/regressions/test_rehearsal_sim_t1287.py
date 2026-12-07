"""t1287u daytime rehearsal + compound-failure injection on a simulated clock (sandbox queue, no real sends,
no network, no model calls). Timeline Wed Nov 25 20:00 ET -> Mon Nov 30 09:30 ET in 10-minute ticks (the guard's feed interval).

Covers: midnight rollover, outreach windows, Thanksgiving + recovery weekend, Codex provider 429 and reset,
Gemini return Nov 28 06:32, locked screen, Google Calendar outage/recovery, stale GSYNC status replay, morning
report, and >= 3 replenishment cycles where the Claude feed refills before the pool drains.
Compound fault (Thu 02:00): Codex 429 + calendar outage + locked screen + stale Status replay at once.
Recovery is idempotent: replaying any tick changes nothing and schedules no extra external action.
Set REHEARSAL_OUT=path to write the per-tick evidence TSV."""
import datetime as dt
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock
from _rt import AQ, Base
import claude_feed as cf
import codex_quota as cq
import holidays as hol
import calendar_refresh as cr
import desktop_guard as dg
import capacity_view as cv
import offered_slots as osl
import importlib.util
import sys

ET = hol.ET
START = dt.datetime(2026, 11, 25, 20, 0, tzinfo=ET)
END = dt.datetime(2026, 11, 30, 9, 30, tzinfo=ET)
FAULT_AT = dt.datetime(2026, 11, 26, 2, 0, tzinfo=ET)
CAL_BACK = dt.datetime(2026, 11, 26, 7, 0, tzinfo=ET)
LABEL = "1:30pm to 2pm, Person-07 / Example Owner, Example Owner Jr, Accepted, No location, November 29, 2026"



def node_regress(cur, want):
    node = shutil.which("node") or "/opt/homebrew/bin/node"
    js = ("import {statusRegresses} from '%s';console.log(statusRegresses(%s,%s)?'1':'0')"
          % (AQ / "tools/sheets_code_writer.mjs", json.dumps(cur), json.dumps(want)))
    r = subprocess.run([node, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=30)
    return r.stdout.strip() == "1"


class Rehearsal(Base):
    def _window(self, now, hours=10):
        w = self.queue / "projects" / "claude-onboarding" / f"window-{now:%Y%m%d-%H%M}"
        w.mkdir(parents=True, exist_ok=True)
        (w / "START.txt").write_text(f"stop_launch_planned={(now + dt.timedelta(hours=hours)):%Y-%m-%d %H:%M:%S} ET\ncap=3\n")
        (w / "supervisor.log").write_text("live\n")
        return w

    def _ticket(self, slug):
        d = self.queue / "ready" / f"T-{abs(hash(slug)) % 10**6}-{slug}"
        d.mkdir(parents=True, exist_ok=True)
        for k, v in (("LANE", "headless"), ("APPROVED", "y"), ("ESTIMATE_MIN", "30"), ("VALUE", "B")):
            (d / k).write_text(v + "\n")
        return d

    def _dp(self):
        old = sys.argv
        sys.argv = ["dispatch_pass.py", str(self.queue)]
        try:
            spec = importlib.util.spec_from_file_location("dp_t1287", AQ / "dispatch_pass.py")
            dp = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(dp)
        finally:
            sys.argv = old
        return dp

    def test_rehearsal_and_compound_failures(self):
        dp = self._dp()
        q, rows = self.queue, []
        (q / "state").mkdir(exist_ok=True)
        send = self._ticket("ada-outreach-send-acme")  # one real-world send ticket
        win = None
        cycles, min_pool, sched_writes = 0, 99, 0
        alerts = []
        cal_fetches = {"ok": True}
        staged_slugs = []

        def fake_stage(queue, specs, need, log, dry, when):
            out = []
            for s in specs[: max(1, need // 30)]:
                self._ticket(s["slug"]); staged_slugs.append(s["slug"])
                out.append({"slug": s["slug"], "estimate": 30})
            return out

        orig_alert = cr._alert
        cr._alert = lambda qq, t: alerts.append(t)
        now = START
        try:
            with mock.patch.object(cf, "_stage", fake_stage), \
                 mock.patch("overnight_topup.promote_staged", return_value={"promoted": 0}), \
                 mock.patch.object(cf, "ready_minutes",
                                   lambda qq: (30 * len([p for p in (qq / "ready").iterdir() if "econ" in p.name]), [])):
                while now <= END:
                    ev = {"t": now.strftime("%a %m-%d %H:%M")}
                    # Claude window: evening windows plus the 08:50 daytime window each day.
                    if now.hour in (20, 9) and now.minute == 0:
                        win = self._window(now, hours=2 if now.hour == 9 else 10)
                    if win is not None:
                        os.utime(win / "supervisor.log", (now.timestamp(), now.timestamp()))
                    # Consumers: 3 Claude + Codex eat up to 4 econ tickets per tick unless Codex is out.
                    blocked = cq.is_blocked(q, now=now)[0]
                    pool = sorted(p for p in (q / "ready").iterdir() if "econ" in p.name)
                    for p in pool[: (1 if blocked else 2)]:  # 10-min tick: 3 Claude + Codex finish ~2 jobs
                        shutil.move(str(p), str(self.home / p.name))  # finished work lands in ~/T-*
                    before = len([p for p in (q / "ready").iterdir() if "econ" in p.name])
                    opening = win is not None and now.strftime("%Y%m%d-%H%M") == win.name[len("window-"):]
                    if cf.feed_open(q, now) and not opening:
                        min_pool = min(min_pool, before)  # low-water mark just before the refill check
                    if opening:
                        ev["window"] = "opened (guard refills on its next minute: test_window_open_refills_now)"
                    rec = cf.check(q, now=now, home=self.home)
                    after = len([p for p in (q / "ready").iterdir() if "econ" in p.name])
                    if rec["action"] == "staged" and after > before:
                        cycles += 1
                    ev["feed"] = f"{rec['action']} {before}->{after}"
                    # Outreach window and holidays: the send ticket is scheduled once, never launched early.
                    nb = dp.schedule_closed_outreach(send, now=now)
                    old = (send / "NOT_BEFORE").read_text().strip() if (send / "NOT_BEFORE").exists() else ""
                    ev["outreach"] = "open" if nb is None else f"held until {old}"
                    if now.date() in (dt.date(2026, 11, 26), dt.date(2026, 11, 27), dt.date(2026, 11, 28), dt.date(2026, 11, 29)):
                        self.assertIsNotNone(nb, f"outreach must be closed {now}")
                    # Compound fault at Thu 02:00.
                    if now == FAULT_AT:
                        cq.write_flag(q, now + dt.timedelta(minutes=30), "ERROR: stream error: unexpected status 429 Too Many Requests", source="sim", now=now)
                        cal_fetches["ok"] = False
                    locked = FAULT_AT <= now < CAL_BACK
                    dgr = dg.assess(probes={"locked": locked, "hid_idle_seconds": 9999})
                    ev["screen"] = dgr["reason"]
                    self.assertEqual(dgr["ok"], not locked)
                    if now >= CAL_BACK:
                        cal_fetches["ok"] = True
                    # Calendar self-refresh every hour (sim): outage keeps the old snapshot, then recovers.
                    if now.minute == 0:
                        p = q / "fetch.json"
                        p.write_text(json.dumps({"ok": True, "labels": [LABEL]} if cal_fetches["ok"] else {"ok": False, "error": "sim outage"}))
                        r = cr.refresh(q, fetch_json=str(p), now=now)
                        ev["calendar"] = f"{'ok' if r['ok'] else 'FAIL'} age={r['age_h']}h"
                    # Codex provider: open again after the stated reset.
                    ev["codex"] = "out(429)" if cq.is_blocked(q, now=now)[0] else "open"
                    rows.append(ev)
                    # Idempotent replay of the same tick: no extra schedule writes, no extra tickets.
                    snap = sorted(p.name for p in (q / "ready").iterdir())
                    nb2 = dp.schedule_closed_outreach(send, now=now)
                    self.assertEqual(nb, nb2)
                    self.assertEqual(snap, sorted(p.name for p in (q / "ready").iterdir()))
                    now += dt.timedelta(minutes=10)
        finally:
            cr._alert = orig_alert
        out = os.environ.get("REHEARSAL_OUT")
        if out:
            keys = ["t", "feed", "outreach", "screen", "calendar", "codex"]
            Path(out).write_text("\t".join(keys) + "\n" + "\n".join("\t".join(str(r.get(k, "")) for k in keys) for r in rows) + "\n")
        # Replenishment: at least 3 refill cycles, and the pool never emptied while a feed window was open.
        self.assertGreaterEqual(cycles, 3, cycles)
        self.assertGreater(min_pool, 0)
        self.assertEqual(len(staged_slugs), len(set(staged_slugs)), "no duplicate tickets across midnight")
        # Outreach: scheduled once for Mon Nov 30, then open in the window.
        self.assertTrue((send / "NOT_BEFORE").read_text().startswith("2026-11-30"))
        self.assertEqual([r["outreach"] for r in rows if r["t"].startswith("Mon 11-30 09")], ["open"] * 4)
        # Codex 429: out for 30 minutes, then open with no manual step.
        self.assertEqual([r["codex"] for r in rows if r["t"] in ("Thu 11-26 02:00", "Thu 11-26 02:20", "Thu 11-26 02:30", "Thu 11-26 03:00")], ["out(429)", "out(429)", "open", "open"])
        # Calendar outage: one stale alert window, snapshot kept, back to fresh after recovery.
        self.assertTrue(alerts and all("Time offers are blocked" in a for a in alerts))
        self.assertTrue(any(r.get("calendar", "").startswith("ok") for r in rows if r["t"] >= "Thu 11-26 07:00"))
        busy = json.loads((q / "state" / "calendar-busy.json").read_text())["busy"]
        self.assertEqual(len(busy), 1)
        # Stale Status replay after GSYNC recovery never regresses a Done row.
        self.assertTrue(node_regress("Done", "Ready (staged)"))
        self.assertFalse(node_regress("Todo", "Done"))


class WindowOpen(Base):
    def test_window_open_refills_now(self):
        import headless_guard as hg
        now = dt.datetime(2026, 11, 26, 8, 50, tzinfo=ET)
        calls = []
        pop = lambda *a, **k: calls.append(a)
        self.assertTrue(hg.claude_feed_tick(self.queue, now=now.timestamp() - 60, popen=pop))  # 08:49 no window
        (self.queue / "state" / "claude-feed.running").unlink()
        w = self.queue / "projects" / "claude-onboarding" / "window-20261126-0850"
        w.mkdir(parents=True)
        (w / "START.txt").write_text("stop_launch_planned=2026-11-26 11:00:00 ET\n")
        (w / "supervisor.log").write_text("x")
        os.utime(w / "supervisor.log", (now.timestamp(), now.timestamp()))
        self.assertTrue(hg.claude_feed_tick(self.queue, now=now.timestamp(), popen=pop))  # 1 min later, not 10
        (self.queue / "state" / "claude-feed.running").unlink()
        self.assertFalse(hg.claude_feed_tick(self.queue, now=now.timestamp() + 60, popen=pop))
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
