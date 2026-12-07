#!/usr/bin/env python3
"""Tests for tools/chrome_reaper.py. All process and tab lists are mocked.

Run: python3 ~/agent-queue/tools/test_chrome_reaper.py
Exit 0 only if every check passes.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import chrome_reaper as cr  # noqa: E402


USER_CHROME_CMD = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
CFT_SHARED_CMD = (
    "/Users/exampleowner/agent-queue/profiles/bin/Google Chrome for Testing.app"
    "/Contents/MacOS/Google Chrome for Testing "
    "--user-data-dir=/Users/exampleowner/agent-queue/profiles/agent-parallel "
    "--remote-debugging-port=9460"
)
CFT_ORPHAN_CMD = (
    "/Users/exampleowner/agent-queue/profiles/bin/Google Chrome for Testing.app"
    "/Contents/MacOS/Google Chrome for Testing "
    "--user-data-dir=/tmp/playwright-T-9999-dead/profile "
    "--remote-debugging-port=9333"
)
PLAYWRIGHT_CMD = (
    "/Users/exampleowner/Library/Caches/ms-playwright/chromium-1255/chrome-mac/Chromium "
    "--user-data-dir=/tmp/playwright-T-1001-live "
    "--remote-debugging-port=9222"
)
RENDERER = (
    "/Applications/Google Chrome.app/Contents/Frameworks/Google Chrome Framework.framework"
    "/Helpers/Google Chrome Helper (Aperitif Renderer).app/Contents/MacOS/"
    "Google Chrome Helper (Aperitif Renderer) --type=renderer --renderer-client-id=12"
)


def proc(pid, ppid, rss_kb, cmd, etime="01:00"):
    return {"pid": pid, "ppid": ppid, "rss_kb": rss_kb, "etime": etime, "cmd": cmd}


def tab(origin, url, title="", window_id="1", window_index=1, tab_index=1, target_id=""):
    return {
        "origin": origin,
        "url": url,
        "title": title or url,
        "window_id": window_id,
        "window_index": window_index,
        "tab_index": tab_index,
        "target_id": target_id,
    }


class ReaperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.queue = Path(self.tmp.name)
        (self.queue / "handoffs").mkdir()
        (self.queue / "dispatch").mkdir()
        (self.queue / "windows").mkdir()
        (self.queue / "headless").mkdir()
        self.killed = []
        self.closed_user = []
        self.closed_cft = []
        self.alerts = []

    def tearDown(self):
        self.tmp.cleanup()

    def kill_fn(self, pid, sig=15):
        self.killed.append((int(pid), int(sig)))
        return True

    def close_user(self, window_id, tab_index):
        self.closed_user.append((str(window_id), int(tab_index)))
        return True

    def close_cft(self, target_id, port=9460):
        self.closed_cft.append(target_id)
        return True

    def alert_fn(self, action, reason):
        self.alerts.append((action, reason))
        return "mocked"

    def run_reaper(self, procs, user_tabs, cft_tabs=None, jobs=None, job_exit=None, force=True):
        return cr.run(
            self.queue,
            dry_run=False,
            force=force,
            job_exit=job_exit,
            procs=procs,
            user_tabs=user_tabs,
            cft_tabs=cft_tabs or [],
            jobs=jobs if jobs is not None else [],
            kill_fn=self.kill_fn,
            close_user_fn=self.close_user,
            close_cft_fn=self.close_cft,
            alert_fn=self.alert_fn,
            now=1_000_000,
        )

    def test_kills_orphan_automation_browser(self):
        procs = [
            proc(10, 1, 500_000, USER_CHROME_CMD),
            proc(20, 1, 30_000, CFT_ORPHAN_CMD),
        ]
        result = self.run_reaper(procs, user_tabs=[], cft_tabs=[], jobs=[])
        pids = [p for p, _ in self.killed]
        self.assertIn(20, pids)
        self.assertNotIn(10, pids)
        self.assertTrue(any(k["pid"] == 20 for k in result["killed"]))

    def test_spares_user_chrome_and_shared_cft(self):
        procs = [
            proc(10, 1, 500_000, USER_CHROME_CMD),
            proc(30, 1, 32_000, CFT_SHARED_CMD),
        ]
        self.run_reaper(procs, user_tabs=[tab("user-chrome", "https://mail.google.com")], jobs=[])
        pids = [p for p, _ in self.killed]
        self.assertEqual(pids, [])

    def test_spares_automation_owned_by_live_job(self):
        procs = [
            proc(400, 1, 4000, "bash /Users/exampleowner/agent-queue/headless.sh /Users/exampleowner/T-1001-live"),
            proc(50, 400, 80_000, PLAYWRIGHT_CMD),
        ]
        jobs = [{"key": "T-1001-live", "dir": "/Users/exampleowner/T-1001-live", "pid": 400, "lane": "headless"}]
        self.run_reaper(procs, user_tabs=[], jobs=jobs)
        self.assertEqual(self.killed, [])

    def test_kills_automation_when_job_is_dead(self):
        # Playwright leftover, parent is launchd, no live job.
        procs = [proc(50, 1, 80_000, PLAYWRIGHT_CMD)]
        self.run_reaper(procs, user_tabs=[], jobs=[])
        self.assertIn(50, [p for p, _ in self.killed])

    def test_job_exit_kills_browsers_started_during_job(self):
        task = self.queue / "T-2000-done"
        task.mkdir()
        (task / ".chrome_procs_start").write_text("10\n30\n", encoding="utf-8")
        procs = [
            proc(10, 1, 500_000, USER_CHROME_CMD),
            proc(30, 1, 32_000, CFT_SHARED_CMD),
            proc(77, 1, 40_000, CFT_ORPHAN_CMD),
        ]
        self.run_reaper(procs, user_tabs=[], jobs=[], job_exit=task)
        self.assertIn(77, [p for p, _ in self.killed])
        self.assertNotIn(10, [p for p, _ in self.killed])
        self.assertNotIn(30, [p for p, _ in self.killed])

    def test_closes_blank_and_duplicate_in_user_chrome_only(self):
        tabs = [
            tab("user-chrome", "https://mail.google.com/mail/u/0/#inbox", "Gmail", "11", 1, 1),
            tab("user-chrome", "https://x.com/home", "Home / X", "11", 1, 2),
            tab("user-chrome", "chrome://newtab/", "New Tab", "11", 1, 3),
            tab("user-chrome", "https://x.com/home", "Home / X", "12", 2, 1),
            tab("user-chrome", "https://calendar.google.com/calendar/u/0/r", "Calendar", "12", 2, 2),
        ]
        result = self.run_reaper([proc(10, 1, 1000, USER_CHROME_CMD)], tabs, jobs=[])
        closed_urls = [c["tab"]["url"] for c in result["closed"]]
        self.assertIn("chrome://newtab/", closed_urls)
        self.assertIn("https://x.com/home", closed_urls)
        # Only one of the two x.com tabs, and not Gmail or Calendar.
        self.assertEqual(closed_urls.count("https://x.com/home"), 1)
        self.assertNotIn("https://mail.google.com/mail/u/0/#inbox", closed_urls)
        self.assertNotIn("https://calendar.google.com/calendar/u/0/r", closed_urls)

    def test_does_not_close_oauth_or_editor_or_unsaved(self):
        tabs = [
            tab("user-chrome", "https://accounts.google.com/v3/signin/accountchooser?foo=1", "Sign in - Google Accounts", "1", 1, 1),
            tab("user-chrome", "https://github.com/login/oauth/authorize?client_id=abc", "Authorize application", "1", 1, 2),
            tab("user-chrome", "https://studio.youtube.com/video/3JFbudnWiB8/edit", "Video details - YouTube Studio", "1", 1, 3),
            tab("user-chrome", "https://example.com/draft", "* unsaved doc", "1", 1, 4),
            tab("user-chrome", "https://www.uneed.best/purchase-success?skip=true", "Uneed purchase", "1", 1, 5),
        ]
        result = self.run_reaper([proc(10, 1, 1000, USER_CHROME_CMD)], tabs, jobs=[])
        closed_urls = [c["tab"]["url"] for c in result["closed"]]
        self.assertEqual(closed_urls, [])

    def test_total_cap_closes_oldest_agent_tabs_first(self):
        # 28 tabs: 3 personal protected + 25 agent (CFT) over cap 25.
        personal = [
            tab("user-chrome", "https://mail.google.com/mail/u/0/#inbox", "Gmail", "1", 1, 1),
            tab("user-chrome", "https://calendar.google.com/", "Calendar", "1", 1, 2),
        ]
        agent = [
            tab("shared-cft", f"https://example.com/job/{i}", f"job {i}", "cft", 1, i, target_id=f"tid-{i}")
            for i in range(1, 27)
        ]
        result = self.run_reaper([proc(10, 1, 1000, USER_CHROME_CMD), proc(30, 1, 1000, CFT_SHARED_CMD)], personal, agent, jobs=[])
        # 2 personal + 26 agent = 28; cap 25 so 3 oldest agent tabs close.
        self.assertEqual(len(result["closed"]), 3)
        closed_ids = [c["tab"]["target_id"] for c in result["closed"]]
        self.assertEqual(sorted(closed_ids), ["tid-1", "tid-2", "tid-3"])
        self.assertEqual(result["after"]["tabs"], 25)
        # Personal tabs stay.
        self.assertFalse(any("mail.google.com" in (c["tab"]["url"] or "") for c in result["closed"]))
        # At cap, no alert.
        self.assertFalse((result["alert"] or {}).get("alert"))

    def test_per_job_cap_closes_extras(self):
        task = self.queue / "T-3000-many"
        task.mkdir()
        urls = [f"https://jobs.example.com/app/{i}" for i in range(8)]
        cr.write_owned(task, {"pids": [], "udds": [], "target_ids": [f"tid-{i}" for i in range(8)],
                              "tabs": [{"url": u, "target_id": f"tid-{i}"} for i, u in enumerate(urls)]})
        tabs = [
            tab("shared-cft", u, u, "cft", 1, i + 1, target_id=f"tid-{i}")
            for i, u in enumerate(urls)
        ]
        jobs = [{"key": "T-3000-many", "dir": str(task), "pid": 9, "lane": "headless"}]
        # Need a live pid so owning isn't required for tab cap; jobs list is enough.
        result = self.run_reaper([proc(30, 1, 1000, CFT_SHARED_CMD)], [], tabs, jobs=jobs)
        # 8 agent tabs, per-job cap 5 -> 3 extras (oldest first: tid-0.. are first, extras are after first 5)
        # plan_tab_closes keeps first per_job (items[per_job:]) so tid-5,6,7 close.
        closed_ids = [c["tab"]["target_id"] for c in result["closed"]]
        self.assertEqual(sorted(closed_ids), ["tid-5", "tid-6", "tid-7"])

    def test_alert_only_when_still_over_cap_after_reap(self):
        # 30 protected personal tabs (cannot close) -> still over cap -> alert.
        tabs = [
            tab("user-chrome", f"https://mail.google.com/mail/u/0/#inbox?n={i}", "Gmail", "1", 1, i)
            for i in range(1, 31)
        ]
        result = self.run_reaper([proc(10, 1, 1000, USER_CHROME_CMD)], tabs, jobs=[])
        self.assertEqual(result["closed"], [])
        self.assertEqual(result["after"]["tabs"], 30)
        self.assertTrue(result["alert"]["alert"])
        self.assertTrue(any(a[0] == "raise" for a in self.alerts))

        # Under cap after closing blanks/dupes: clear, no raise.
        self.alerts.clear()
        tabs2 = [
            tab("user-chrome", "https://mail.google.com/mail/u/0/#inbox", "Gmail", "1", 1, 1),
            tab("user-chrome", "about:blank", "blank", "1", 1, 2),
        ]
        result2 = self.run_reaper([proc(10, 1, 1000, USER_CHROME_CMD)], tabs2, jobs=[])
        self.assertEqual(len(result2["closed"]), 1)
        self.assertFalse(result2["alert"]["alert"])
        self.assertTrue(any(a[0] == "clear" for a in self.alerts))
        self.assertFalse(any(a[0] == "raise" for a in self.alerts))

    def test_heavy_from_tab_cap_and_from_rss(self):
        light = cr.inventory(
            procs=[proc(10, 1, 1000, USER_CHROME_CMD)],
            user_tabs=[tab("user-chrome", "https://x.com/home")],
            cft_tabs=[],
        )
        self.assertFalse(light["heavy"])
        self.assertEqual(light["tabs"], 1)

        many = cr.inventory(
            procs=[proc(10, 1, 1000, USER_CHROME_CMD)],
            user_tabs=[tab("user-chrome", f"https://mail.google.com/?n={i}", "Gmail", "1", 1, i) for i in range(26)],
            cft_tabs=[],
        )
        self.assertTrue(many["heavy"])
        self.assertEqual(many["tabs"], 26)

        fat = cr.inventory(
            procs=[proc(10, 1, (cr.RSS_HEAVY_MB + 10) * 1024, USER_CHROME_CMD)],
            user_tabs=[tab("user-chrome", "https://x.com/home")],
            cft_tabs=[],
        )
        self.assertTrue(fat["heavy"])
        self.assertGreaterEqual(fat["rss_mb"], cr.RSS_HEAVY_MB)

    def test_classify_roots(self):
        self.assertEqual(cr.classify_root(USER_CHROME_CMD), "user-chrome")
        self.assertEqual(cr.classify_root(CFT_SHARED_CMD), "shared-cft")
        self.assertEqual(cr.classify_root(CFT_ORPHAN_CMD), "automation")
        self.assertEqual(cr.classify_root(PLAYWRIGHT_CMD), "automation")
        self.assertEqual(cr.classify_root(RENDERER), "other")

    def test_does_not_reap_when_not_due(self):
        stamp = cr.stamp_path(self.queue)
        stamp.write_text("recent\n", encoding="utf-8")
        # mtime is now, so not due unless force.
        procs = [proc(50, 1, 80_000, PLAYWRIGHT_CMD)]
        result = self.run_reaper(procs, user_tabs=[], jobs=[], force=False)
        self.assertEqual(result.get("skipped"), "not-due")
        self.assertEqual(self.killed, [])

    def test_cleanup_log_records_closed_urls(self):
        tabs = [
            tab("user-chrome", "about:blank", "blank", "9", 1, 1),
            tab("user-chrome", "https://x.com/home", "X", "9", 1, 2),
        ]
        self.run_reaper([proc(10, 1, 1000, USER_CHROME_CMD)], tabs, jobs=[])
        log = (self.queue / "handoffs" / "chrome-cleanup-1120.log").read_text(encoding="utf-8")
        self.assertIn("about:blank", log)
        self.assertIn("CLOSED tab", log)

    def test_metrics_only_does_not_kill_or_close(self):
        procs = [proc(50, 1, 80_000, PLAYWRIGHT_CMD)]
        result = cr.run(
            self.queue,
            metrics_only=True,
            force=True,
            procs=procs,
            user_tabs=[tab("user-chrome", "about:blank")],
            cft_tabs=[],
            jobs=[],
            kill_fn=self.kill_fn,
            close_user_fn=self.close_user,
            close_cft_fn=self.close_cft,
            alert_fn=self.alert_fn,
        )
        self.assertEqual(self.killed, [])
        self.assertEqual(self.closed_user, [])
        self.assertFalse(result["reaped"])
        state = json.loads((self.queue / "dispatch" / "chrome.state").read_text())
        self.assertEqual(state["tabs"], 1)


def main() -> int:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ReaperTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
