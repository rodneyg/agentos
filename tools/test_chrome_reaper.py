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
LIGHTHOUSE_CHROME_CMD = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome "
    "--disable-features=Translate --headless --no-sandbox "
    "--user-data-dir=/var/folders/4r/t8b0nkw13nz9p0z5rt0lcrz00000gn/T/lighthouse.XXXXXXX.1GADJjoEKw "
    "--remote-debugging-port=0 about:blank"
)
PERSONAL_UDD_CHROME_CMD = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome "
    '--user-data-dir="/Users/exampleowner/Library/Application Support/Google/Chrome"'
)
RENDERER = (
    "/Applications/Google Chrome.app/Contents/Frameworks/Google Chrome Framework.framework"
    "/Helpers/Google Chrome Helper (Aperitif Renderer).app/Contents/MacOS/"
    "Google Chrome Helper (Aperitif Renderer) --type=renderer --renderer-client-id=12"
)


def proc(pid, ppid, rss_kb, cmd, etime="01:00"):
    return {"pid": pid, "ppid": ppid, "rss_kb": rss_kb, "etime": etime, "cmd": cmd}


def tab(origin, url, title="", window_id="1", window_index=1, tab_index=1, target_id="",
        active=False, audible=False, last_accessed=None):
    body = {
        "origin": origin,
        "url": url,
        "title": title or url,
        "window_id": window_id,
        "window_index": window_index,
        "tab_index": tab_index,
        "target_id": target_id,
        "active": bool(active),
        "audible": bool(audible),
    }
    if last_accessed is not None:
        body["last_accessed"] = last_accessed
    return body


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
        started = (
            "/Users/exampleowner/agent-queue/profiles/bin/Google Chrome for Testing.app"
            "/Contents/MacOS/Google Chrome for Testing "
            f"--user-data-dir={task}/profile "
            "--remote-debugging-port=9333"
        )
        procs = [
            proc(10, 1, 500_000, USER_CHROME_CMD),
            proc(30, 1, 32_000, CFT_SHARED_CMD),
            proc(77, 1, 40_000, started),
        ]
        self.run_reaper(procs, user_tabs=[], jobs=[], job_exit=task)
        self.assertIn(77, [p for p, _ in self.killed])
        self.assertNotIn(10, [p for p, _ in self.killed])
        self.assertNotIn(30, [p for p, _ in self.killed])

    def test_job_exit_kills_descendant_browser(self):
        task = self.queue / "T-2001-done"
        task.mkdir()
        procs = [
            proc(400, 1, 4000, f"bash /Users/exampleowner/agent-queue/headless.sh {task}"),
            proc(81, 400, 80_000, PLAYWRIGHT_CMD),
        ]
        jobs = [{"key": "T-2001-done", "dir": str(task), "pid": 400, "lane": "headless"}]
        self.run_reaper(procs, user_tabs=[], jobs=jobs, job_exit=task)
        self.assertIn(81, [p for p, _ in self.killed])

    def test_codex_prompt_is_not_an_automation_browser(self):
        flush = (
            "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex "
            "exec --skip-git-repo-check --ephemeral --disable computer_use -- "
            "Write rows mentioning Chromium, chromedriver, Google Chrome for Testing, "
            "and ticket T-10370-vouch-test-sweep-20261121"
        )
        self.assertFalse(cr.is_browser_root(flush))
        self.assertEqual(cr.classify_root(flush), "other")
        self.assertTrue(cr.is_browser_root(PLAYWRIGHT_CMD))
        self.assertEqual(cr.classify_root(PLAYWRIGHT_CMD), "automation")

    def test_job_exit_does_not_kill_google_outbox_flush(self):
        """Regression: job-exit SIGTERMed the Google outbox codex exec (exit -15)."""
        task = self.queue / "T-10370-vouch-test-sweep-20261121"
        task.mkdir()
        (task / ".chrome_procs_start").write_text("10\n", encoding="utf-8")
        flush_cmd = (
            "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex "
            "exec --skip-git-repo-check --ephemeral -- "
            "Apply sheet updates mentioning Chromium and T-10370-vouch-test-sweep-20261121"
        )
        python_cmd = (
            "/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/"
            "Versions/3.9/Resources/Python.app/Contents/MacOS/Python "
            "/Users/exampleowner/agent-queue/tools/google_outbox.py --queue "
            "/Users/exampleowner/agent-queue flush --force"
        )
        procs = [
            proc(10, 1, 500_000, USER_CHROME_CMD),
            proc(4464, 1, 800, python_cmd),
            proc(4479, 4464, 140_000, flush_cmd),
            proc(99, 1, 40_000, CFT_ORPHAN_CMD),
        ]
        self.run_reaper(procs, user_tabs=[], jobs=[], job_exit=task)
        killed = [p for p, _ in self.killed]
        self.assertNotIn(4464, killed)
        self.assertNotIn(4479, killed)
        self.assertNotIn(99, killed)
        self.assertNotIn(10, killed)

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
        # Nov 29 2026: leftover Lighthouse used Chrome.app + a /var/folders udd
        # and was misclassified as everyday Chrome, so the orphan reaper skipped it.
        self.assertEqual(cr.classify_root(LIGHTHOUSE_CHROME_CMD), "automation")
        self.assertEqual(cr.classify_root(PERSONAL_UDD_CHROME_CMD), "user-chrome")

    def test_kills_orphan_lighthouse_chrome_app(self):
        procs = [
            proc(10, 1, 500_000, USER_CHROME_CMD),
            proc(23979, 1, 65_000, LIGHTHOUSE_CHROME_CMD),
        ]
        result = self.run_reaper(procs, user_tabs=[], cft_tabs=[], jobs=[])
        pids = [p for p, _ in self.killed]
        self.assertIn(23979, pids)
        self.assertNotIn(10, pids)
        self.assertTrue(any(k["pid"] == 23979 and "orphan-job-dead" in (k.get("reason") or "") for k in result["killed"]))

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

    def test_closes_protected_duplicates_but_keeps_one(self):
        # The Nov 23 2026 failure: 31 identical Agent Task Board sheets were
        # all "protected" (docs.google.com /edit), so the reaper closed 0 and
        # chrome_heavy blocked every screen job.
        sheet = "https://docs.google.com/spreadsheets/d/abc/edit?gid=1#gid=1"
        personal = [
            tab("user-chrome", "https://mail.google.com/mail/u/0/#inbox", "Gmail", "1", 1, 1, active=True),
            tab("user-chrome", "https://calendar.google.com/calendar/u/0/r", "Calendar", "2", 2, 1, active=True),
            tab("user-chrome", "https://experts.usecompany-04.com/prep/swe-trial-defence.pdf", "SWE Trial", "3", 3, 1, active=True),
        ]
        agent = [
            tab("shared-cft", sheet, "Agent Task Board - Google Sheets", "cft", 1, i, target_id=f"sheet-{i}")
            for i in range(1, 32)
        ]
        agent.append(tab("shared-cft", "https://mail.google.com/mail/u/0/#inbox", "Inbox", "cft", 1, 32, target_id="gmail-1", active=True))
        # Mark the first sheet as the visible tab stand-in only if Gmail is not;
        # Gmail is active here, so first sheet copy is kept and 30 extras close.
        result = self.run_reaper(
            [proc(10, 1, 1000, USER_CHROME_CMD), proc(30, 1, 1000, CFT_SHARED_CMD)],
            personal, agent, jobs=[],
        )
        closed_ids = [c["tab"]["target_id"] for c in result["closed"]]
        self.assertEqual(len(closed_ids), 30)
        self.assertNotIn("gmail-1", closed_ids)
        self.assertNotIn("sheet-1", closed_ids)  # first copy is kept
        # One sheet copy remains, plus CFT gmail + 3 personal = 5.
        self.assertEqual(result["after"]["tabs"], 5)
        self.assertFalse(result["after"]["heavy"])
        self.assertFalse((result["alert"] or {}).get("alert"))
        # Unique personal tabs, including the Company-04 interview PDF, stay open.
        closed_urls = [c["tab"]["url"] for c in result["closed"]]
        self.assertFalse(any("usecompany-04.com" in u for u in closed_urls))
        self.assertFalse(any("calendar.google.com" in u for u in closed_urls))
        self.assertTrue(all(u == sheet for u in closed_urls))

    def test_protected_duplicate_keeps_active_and_unsaved(self):
        # If unsaved and active are different copies, both stay; only inert extras close.
        url = "https://docs.google.com/spreadsheets/d/xyz/edit"
        tabs = [
            tab("shared-cft", url, "Board", "cft", 1, 1, target_id="old", active=False),
            tab("shared-cft", url, "* unsaved board", "cft", 1, 2, target_id="unsaved", active=False),
            tab("shared-cft", url, "Board", "cft", 1, 3, target_id="visible", active=True),
        ]
        result = self.run_reaper([proc(30, 1, 1000, CFT_SHARED_CMD)], [], tabs, jobs=[])
        closed_ids = [c["tab"]["target_id"] for c in result["closed"]]
        self.assertEqual(closed_ids, ["old"])
        self.assertNotIn("visible", closed_ids)
        self.assertNotIn("unsaved", closed_ids)

    def test_never_closes_active_tab_even_when_over_cap(self):
        # 26 unique agent pages, first is active; cap 25 so one non-active closes.
        tabs = [
            tab("shared-cft", f"https://example.com/p/{i}", f"p{i}", "cft", 1, i,
                target_id=f"tid-{i}", active=(i == 1))
            for i in range(1, 27)
        ]
        result = self.run_reaper([proc(30, 1, 1000, CFT_SHARED_CMD)], [], tabs, jobs=[])
        closed_ids = [c["tab"]["target_id"] for c in result["closed"]]
        self.assertNotIn("tid-1", closed_ids)
        self.assertEqual(len(closed_ids), 1)
        self.assertEqual(result["after"]["tabs"], 25)

    def test_spares_recent_midtask_and_audio_idle_candidates(self):
        now = 1_000_000
        live = self.queue / "T-4000-live"
        live.mkdir()
        cr.write_owned(live, {
            "pids": [], "udds": [], "target_ids": ["mid-1"],
            "tabs": [{"url": "https://example.com/mid", "target_id": "mid-1"}],
        })
        jobs = [{"key": "T-4000-live", "dir": str(live), "pid": 9, "lane": "headless"}]
        # 28 CFT tabs: 1 mid-task, 1 audio, 1 recently used, 1 unique protected
        # Gmail, plus 24 stale idle pages = 28, cap 25 so 3 idle close.
        tabs = [
            tab("shared-cft", "https://example.com/mid", "mid", "cft", 1, 1, target_id="mid-1"),
            tab("shared-cft", "https://example.com/audio", "song", "cft", 1, 2, target_id="aud-1", audible=True),
            tab("shared-cft", "https://example.com/recent", "recent", "cft", 1, 3,
                target_id="rec-1", last_accessed=now - 30),
            tab("shared-cft", "https://mail.google.com/mail/u/0/#inbox", "Gmail", "cft", 1, 4, target_id="mail-1"),
        ]
        tabs.extend(
            tab("shared-cft", f"https://example.com/idle/{i}", f"idle {i}", "cft", 1, 5 + i,
                target_id=f"idle-{i}", last_accessed=now - 10_000)
            for i in range(24)
        )
        result = cr.run(
            self.queue, dry_run=False, force=True,
            procs=[proc(30, 1, 1000, CFT_SHARED_CMD)],
            user_tabs=[], cft_tabs=tabs, jobs=jobs,
            kill_fn=self.kill_fn, close_user_fn=self.close_user,
            close_cft_fn=self.close_cft, alert_fn=self.alert_fn, now=now,
        )
        closed_ids = [c["tab"]["target_id"] for c in result["closed"]]
        self.assertNotIn("mid-1", closed_ids)
        self.assertNotIn("aud-1", closed_ids)
        self.assertNotIn("rec-1", closed_ids)
        self.assertNotIn("mail-1", closed_ids)
        self.assertTrue(all(i.startswith("idle-") for i in closed_ids))
        self.assertEqual(len(closed_ids), 3)
        self.assertEqual(result["after"]["tabs"], 25)

    def test_relieve_if_heavy_cleans_then_clears_heavy(self):
        sheet = "https://docs.google.com/spreadsheets/d/abc/edit"
        tabs = [
            tab("shared-cft", sheet, "Board", "cft", 1, i, target_id=f"s-{i}")
            for i in range(1, 31)
        ]
        payload = cr.relieve_if_heavy(
            self.queue,
            procs=[proc(30, 1, 1000, CFT_SHARED_CMD)],
            user_tabs=[],
            cft_tabs=tabs,
            jobs=[],
            kill_fn=self.kill_fn,
            close_user_fn=self.close_user,
            close_cft_fn=self.close_cft,
            alert_fn=self.alert_fn,
            now=1_000_000,
        )
        self.assertTrue(payload["reaped"])
        self.assertTrue(payload["relieved"])
        self.assertFalse(payload["metrics"]["heavy"])
        self.assertEqual(payload["metrics"]["tabs"], 1)
        self.assertEqual(len(self.closed_cft), 29)

    def test_conflicting_active_flags_in_one_window_are_ignored(self):
        # Live CDP marked all 31 identical Sheets tabs active, which blocked
        # every close. Conflicting flags in one window must not prevent cleanup.
        sheet = "https://docs.google.com/spreadsheets/d/abc/edit"
        tabs = [
            tab("shared-cft", sheet, "Board", "1042", 1, i, target_id=f"s-{i}", active=True)
            for i in range(1, 32)
        ]
        result = self.run_reaper([proc(30, 1, 1000, CFT_SHARED_CMD)], [], tabs, jobs=[])
        self.assertEqual(len(result["closed"]), 30)
        self.assertEqual(result["after"]["tabs"], 1)
        self.assertFalse(result["after"]["heavy"])

    def test_relieve_if_heavy_noop_when_under_cap(self):
        tabs = [tab("shared-cft", "https://example.com/ok", "ok", "cft", 1, 1, target_id="t1")]
        payload = cr.relieve_if_heavy(
            self.queue,
            procs=[proc(30, 1, 1000, CFT_SHARED_CMD)],
            user_tabs=[],
            cft_tabs=tabs,
            jobs=[],
            kill_fn=self.kill_fn,
            close_user_fn=self.close_user,
            close_cft_fn=self.close_cft,
            alert_fn=self.alert_fn,
        )
        self.assertFalse(payload["reaped"])
        self.assertEqual(self.closed_cft, [])
        self.assertFalse(payload["metrics"]["heavy"])


def main() -> int:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ReaperTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
