#!/usr/bin/env python3
"""Incident: Slack was still spammed after the t1409u per-tick digest
(Rodney t1485u): CI and alert watchers posted every few minutes, and
#needs-rodney posted one message per ask, often with task ids and walls
of text.

Fix: hold routine updates for a morning (8:00 AM ET) and evening
(6:00 PM ET) digest, at most two per channel per day; post immediately
only for genuine exceptions; keep messages to a bold headline plus at
most five short bullets, in the second person, with no em/en dashes or
internal ids.
"""
from __future__ import annotations

import datetime as dt
import sys
import unittest
from pathlib import Path
from unittest import mock

from _rt import Base, run

QUEUE_TOOLS = Path(__file__).resolve().parents[2] / "tools"
if str(QUEUE_TOOLS) not in sys.path:
    sys.path.insert(0, str(QUEUE_TOOLS))

import slack_format
import slack_rate
import slack_ci_watch
import slack_alerts_watch
import needs_rodney_guard as guard

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/Detroit")
except Exception:
    ET = dt.timezone(dt.timedelta(hours=-5))


def slot(hour, day=26, month=11, year=2026):
    return dt.datetime(year, month, day, hour, 0, tzinfo=ET)


def _ci_item(**kwargs):
    item = {
        "id": kwargs.get("id") or "x",
        "kind": kwargs.get("kind", "ci"),
        "result": kwargs.get("result", "pass"),
        "repo": kwargs.get("repo", "rodneyg/SafeDose"),
        "number": kwargs.get("number"),
        "where": kwargs.get("where", "main"),
        "url": kwargs.get("url", "https://github.com/rodneyg/SafeDose/actions/runs/1"),
        "label": kwargs.get("label") or "",
        "name": kwargs.get("name", "CI"),
    }
    if not item["label"]:
        item["label"] = slack_format.pr_label(item["repo"], item["number"], item["where"])
    return item


BEFORE_CI = """SafeDose main: CI pass (Deploy pending changelog) https://github.com/rodneyg/SafeDose/actions/runs/45742577975
SafeDose main: CI pass (Push on main) https://github.com/rodneyg/SafeDose/actions/runs/45742597207
SafeDose PR #684: deploy pass https://safe-dose-b0qeqv17k-rodneygs-projects.vercel.app
SafeDose PR #685: deploy pass https://safe-dose-87kv40v6p-rodneygs-projects.vercel.app
SafeDose PR #683: CI pass (Accuracy) https://github.com/rodneyg/SafeDose/actions/runs/45741932642
SafeDose main: CI pass (Web preview smoke) https://github.com/rodneyg/SafeDose/actions/runs/45742091030
Vouch main: deploy pass https://vouch-72won5ile-rodneygs-projects.vercel.app
Vouch main: CI pass (Check Vouch) https://github.com/rodneyg/vouch/actions/runs/45740371097
"""

BEFORE_NEEDS = """*Needs Rodney:*
:information_source: Would you like to pursue the Mercor short-term AI research contract despite its posted –150/hour rate? Link: <https://mail.google.com/mail/u/?authuser=owner%40example.com#all/1a0000000000000b>
• task OS-20261126-1613
• agent Codex opportunity sweep
"""


class SlackRateCapTests(Base):
    def test_rate_cap_holds_then_posts_at_most_two_digests_a_day(self):
        posted = []

        def fake_post(channel, text, **kwargs):
            posted.append((channel, text, kwargs.get("now")))
            return 200

        items = [
            _ci_item(id="run:%d" % i, result="pass" if i % 3 else "fail",
                     number=700 + i, where=("PR #%d" % (700 + i)),
                     url="https://github.com/rodneyg/SafeDose/actions/runs/%d" % (100 + i))
            for i in range(12)
        ]
        # Seed silently.
        with mock.patch("slack_ci_watch.collect_all", return_value=(items[:3], [])), \
             mock.patch("slack_ci_watch.slack_post.post", fake_post):
            seed = slack_ci_watch.run(self.queue, now=slot(7))
        self.assertEqual(seed["sent"], 0)
        self.assertEqual(posted, [])

        # 7:59 AM: still before the morning slot, so hold.
        with mock.patch("slack_ci_watch.collect_all", return_value=(items[:5], [])), \
             mock.patch("slack_ci_watch.slack_post.post", fake_post):
            early = slack_ci_watch.run(self.queue, now=slot(7))
        self.assertEqual(early["sent"], 0)
        self.assertEqual(posted, [])

        # 8:00 AM: one compact digest for everything held.
        with mock.patch("slack_ci_watch.collect_all", return_value=(items[:5], [])), \
             mock.patch("slack_ci_watch.slack_post.post", fake_post):
            morning = slack_ci_watch.run(self.queue, now=slot(8))
        self.assertEqual(morning["sent"], 1)
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0][0], "ci-and-prs")
        morning_text = posted[0][1]
        self.assertTrue(morning_text.startswith("*CI and PRs "), morning_text)
        self.assertLessEqual(len(morning_text.splitlines()), 6)
        self.assertLessEqual(sum(1 for line in morning_text.splitlines() if line.startswith(":") or line.startswith("•")), 5)
        self.assertNotIn("\u2013", morning_text)
        self.assertNotIn("\u2014", morning_text)

        # Noon: new events wait for evening.
        with mock.patch("slack_ci_watch.collect_all", return_value=(items[:9], [])), \
             mock.patch("slack_ci_watch.slack_post.post", fake_post):
            noon = slack_ci_watch.run(self.queue, now=slot(12))
        self.assertEqual(noon["sent"], 0)
        self.assertEqual(len(posted), 1)

        # 6:00 PM: second digest, still one message.
        with mock.patch("slack_ci_watch.collect_all", return_value=(items[:9], [])), \
             mock.patch("slack_ci_watch.slack_post.post", fake_post):
            evening = slack_ci_watch.run(self.queue, now=slot(18))
        self.assertEqual(evening["sent"], 1)
        self.assertEqual(len(posted), 2)

        # 7:00 PM: daily cap, more events wait until tomorrow.
        with mock.patch("slack_ci_watch.collect_all", return_value=(items, [])), \
             mock.patch("slack_ci_watch.slack_post.post", fake_post):
            night = slack_ci_watch.run(self.queue, now=slot(19))
        self.assertEqual(night["sent"], 0)
        self.assertEqual(len(posted), 2)

        # Next morning: third digest is allowed on the new day.
        with mock.patch("slack_ci_watch.collect_all", return_value=(items, [])), \
             mock.patch("slack_ci_watch.slack_post.post", fake_post):
            next_morning = slack_ci_watch.run(self.queue, now=slot(8, day=27))
        self.assertEqual(next_morning["sent"], 1)
        self.assertEqual(len(posted), 3)

        # Unchanged: nothing to say, so stay silent.
        with mock.patch("slack_ci_watch.collect_all", return_value=(items, [])), \
             mock.patch("slack_ci_watch.slack_post.post", fake_post):
            unchanged = slack_ci_watch.run(self.queue, now=slot(18, day=27))
        self.assertEqual(unchanged["sent"], 0)
        self.assertEqual(len(posted), 3)

    def test_duplicates_and_empty_payloads_are_suppressed(self):
        item = _ci_item(id="run:dup", result="fail", number=1)
        slack_rate.enqueue_items(self.queue, "ci-and-prs", [item], now=slot(8))
        added = slack_rate.enqueue_items(self.queue, "ci-and-prs", [item], now=slot(8))
        self.assertEqual(added, 0)
        self.assertEqual(len(slack_rate.pending_items(self.queue, "ci-and-prs")), 1)
        self.assertIsNone(slack_rate.format_pending("ci-and-prs", [], now=slot(8)))
        self.assertIsNone(slack_rate.preview_flush(self.queue, "alerts", now=slot(8)))

    def test_exception_posts_immediately_and_routine_asks_wait(self):
        self.assertTrue(slack_rate.is_exception("Complete the LaunchDarkly Greenhouse email verification security check"))
        self.assertTrue(slack_rate.is_exception("The minimum payment is due today"))
        self.assertFalse(slack_rate.is_exception("Would you like to apply to the RevenueCat partner program?"))

        posted = []

        def fake_post(channel, text, **kwargs):
            posted.append((channel, text))
            return 200

        os = __import__("os")
        prev = os.environ.get("AQ_SLACK_NOTIFY")
        os.environ["AQ_SLACK_NOTIFY"] = "1"
        try:
            with mock.patch("slack_post.post", fake_post):
                urgent = guard.notify_needs_rodney_slack(
                    {"asked_at_et": "2026-11-26 07:00 ET", "task": "T-20112", "agent": "Codex",
                     "question": "Complete the LaunchDarkly Greenhouse email verification security check"},
                    self.queue,
                    exact_ask="Complete the LaunchDarkly Greenhouse email verification security check",
                    now=slot(7),
                )
                routine = guard.notify_needs_rodney_slack(
                    {"asked_at_et": "2026-11-26 07:01 ET", "task": "T-16896", "agent": "Claude",
                     "question": "Do you approve disclosure of personal info to Gumloop?"},
                    self.queue,
                    exact_ask="Do you approve disclosure of personal info to Gumloop?",
                    now=slot(7),
                )
        finally:
            if prev is None:
                os.environ.pop("AQ_SLACK_NOTIFY", None)
            else:
                os.environ["AQ_SLACK_NOTIFY"] = prev
        self.assertEqual(urgent["status"], "posted-exception")
        self.assertTrue(urgent["posted"])
        self.assertEqual(routine["status"], "queued")
        self.assertFalse(routine["posted"])
        self.assertEqual(len(posted), 1)
        self.assertIn("Needs you now", posted[0][1])
        self.assertIn("LaunchDarkly", posted[0][1])
        self.assertNotIn("T-20112", posted[0][1])
        self.assertNotIn("Codex", posted[0][1])

        with mock.patch("slack_post.post", fake_post):
            flushed = slack_rate.flush_due(self.queue, now=slot(18), poster=fake_post, channels=["needs-rodney"])
        self.assertIn("needs-rodney", flushed)
        self.assertEqual(len(posted), 2)
        digest = posted[1][1]
        self.assertIn("Waiting on you", digest)
        self.assertIn("Gumloop", digest)
        self.assertNotIn("T-16896", digest)
        self.assertLessEqual(len(digest.splitlines()), 6)


class SlackFormatCapTests(Base):
    def test_format_rules_and_before_after_examples(self):
        self.assertLessEqual(slack_format.MAX_LINES, 6)
        self.assertEqual(slack_format.MAX_BULLETS, 5)
        # Unicode dashes become ASCII hyphens; no raw JSON; clamped to 6 lines.
        messy = "*Title*\nitem 1 with an en dash: 150\u201350\nitem 2 with an em dash \u2014 wait\n"
        messy += "\n".join("bullet %d" % i for i in range(8))
        text = slack_format.finalize(messy)
        self.assertNotIn("\u2013", text)
        self.assertNotIn("\u2014", text)
        self.assertIn("-", text)
        self.assertLessEqual(len(text.splitlines()), 6)

        after_ci = slack_format.format_ci_digest(
            [
                _ci_item(id="a", kind="ci", result="fail", number=702, where="PR #702",
                         url="https://github.com/rodneyg/SafeDose/actions/runs/45902520983"),
                _ci_item(id="b", kind="ci", result="pass", where="main",
                         url="https://github.com/rodneyg/SafeDose/actions/runs/45742577975",
                         label="SafeDose main"),
                _ci_item(id="c", kind="deploy", result="pass", number=684, where="PR #684",
                         url="https://safe-dose-b0qeqv17k-rodneygs-projects.vercel.app"),
                _ci_item(id="d", kind="pr", result="merged", number=136, repo="rodneyg/Phantom",
                         url="https://github.com/rodneyg/Phantom/pull/136"),
            ],
            now=slot(18),
        )
        self.assertIsNotNone(after_ci)
        self.assertTrue(after_ci.startswith("*CI and PRs 6:00 PM ET*"), after_ci)
        self.assertLessEqual(len(after_ci.splitlines()), 6)
        self.assertIn("<https://github.com/rodneyg/SafeDose/actions/runs/45902520983|SafeDose #702>", after_ci)
        self.assertNotIn("/Users/", after_ci)
        # Example contrast used in the dry-run writeup.
        self.assertGreater(len(BEFORE_CI.splitlines()), 6)
        self.assertLessEqual(len(after_ci.splitlines()), 6)

        after_needs = slack_format.format_needs_digest(
            [
                "Would you like to pursue the Mercor short-term AI research contract despite its posted \u2013150/hour rate? Link: https://mail.google.com/mail/u/example",
                "task OS-20261126-1613",
                "agent Codex opportunity sweep",
                "Do you approve disclosure of personal info to RevenueCat?",
                "Do you approve disclosure of personal info to Gumloop?",
                "Do you approve disclosure of personal info to AssemblyAI?",
                "Do you approve disclosure of personal info to Dify?",
                "Review the Netlify partner program agreement.",
            ],
            now=slot(18),
        )
        self.assertIn("*Waiting on you 6:00 PM ET*", after_needs)
        self.assertNotIn("\u2013", after_needs)
        self.assertNotIn("OS-20261126-1613", after_needs)
        self.assertNotIn("Codex", after_needs)
        self.assertIn("+", after_needs)  # more than five asks collapse
        self.assertLessEqual(len(after_needs.splitlines()), 6)
        self.assertNotIn("Rodney", after_needs)
        # Keep the before example as a contrast; it is the old per-ask post.
        self.assertIn("task OS-20261126-1613", BEFORE_NEEDS)
        self.assertIn("\u2013", BEFORE_NEEDS)

        you = slack_format.second_person("Should Rodney purchase a DevHunt launch week?")
        self.assertIn("Would you like to purchase", you)
        self.assertNotIn("Rodney", you)


class AlertsRateCapTests(Base):
    def test_alerts_batch_into_one_slot_digest(self):
        (self.queue / "state").mkdir(exist_ok=True)
        (self.queue / "state" / "postmortems.jsonl").write_text(
            '{"id": "PM-001", "status": "open", "symptom": "disk low", "fix": ""}\n',
            encoding="utf-8",
        )
        slack_alerts_watch.run(self.queue, now=slot(7))
        (self.queue / "state" / "postmortems.jsonl").write_text(
            '{"id": "PM-001", "status": "resolved", "symptom": "disk low", "fix": "deleted caches"}\n'
            '{"id": "PM-002", "status": "open", "symptom": "queue stall", "fix": ""}\n',
            encoding="utf-8",
        )
        posted = []

        def fake_post(channel, text, **kwargs):
            posted.append((channel, text))
            return 200

        with mock.patch("slack_alerts_watch.slack_post.post", fake_post):
            held = slack_alerts_watch.run(self.queue, now=slot(7))
        self.assertEqual(held["sent"], 0)
        with mock.patch("slack_alerts_watch.slack_post.post", fake_post):
            result = slack_alerts_watch.run(self.queue, now=slot(18))
        self.assertEqual(result["sent"], 1)
        self.assertEqual(len(posted), 1)
        body = posted[0][1]
        self.assertIn("*Alerts 6:00 PM ET*", body)
        self.assertIn("disk low", body)
        self.assertIn("queue stall", body)
        self.assertNotIn("PM-001", body)
        self.assertLessEqual(len(body.splitlines()), 6)


if __name__ == "__main__":
    run()
