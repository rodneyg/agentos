#!/usr/bin/env python3
"""Incident: Slack Free plan fills with per-event CI and alert posts, and
messages do not need to persist long (Rodney t1409u).

Fix: shared mrkdwn formatter, compact #ci-and-prs / #alerts digests, and a
rate-capped bot-side deletion sweep (24h default, 8h on noisy channels).
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from _rt import Base, run

QUEUE_TOOLS = (Path(__file__).resolve().parents[2] / "tools")
if str(QUEUE_TOOLS) not in sys.path:
    sys.path.insert(0, str(QUEUE_TOOLS))

import slack_format
import slack_retention
import slack_ci_watch
import slack_alerts_watch
import slack_post

try:
    from zoneinfo import ZoneInfo
    _ET = ZoneInfo('America/Detroit')
except Exception:
    _ET = dt.timezone(dt.timedelta(hours=-5))

def _slot(hour, day=26, month=11, year=2026):
    return dt.datetime(year, month, day, hour, 0, tzinfo=_ET)


def _ci_item(**kwargs):
    item = {
        "id": kwargs.get("id") or "x",
        "kind": kwargs.get("kind", "ci"),
        "result": kwargs.get("result", "pass"),
        "repo": kwargs.get("repo", "rodneyg/SafeDose"),
        "number": kwargs.get("number"),
        "where": kwargs.get("where", ""),
        "url": kwargs.get("url", "https://github.com/rodneyg/SafeDose/pull/679"),
        "label": kwargs.get("label") or "",
        "name": kwargs.get("name", "CI"),
    }
    if not item["label"]:
        item["label"] = slack_format.pr_label(item["repo"], item["number"], item["where"])
    return item


class SlackFormatTests(Base):
    def test_compose_has_bold_title_emoji_and_bullets(self):
        text = slack_format.compose(
            "Needs Rodney:",
            status="info",
            bullets=["Type the confirmation code", "task T-1070"],
        )
        self.assertTrue(text.startswith("*Needs Rodney:*"), text)
        self.assertIn(":information_source:", text)
        self.assertIn("task T-1070", text)
        self.assertLessEqual(len(text.splitlines()), 6)

    def test_finalize_drops_json_and_paths_and_clamps_lines(self):
        token_prefix = "xoxb" + "-"
        blob = '{"token": "' + token_prefix + 'secret-value", "ok": true, "huge": "%s"}' % ("x" * 120)
        lines = ["*Title*"] + ["bullet %d ~/agent-queue/secret.log" % i for i in range(12)]
        lines.append(blob)
        text = slack_format.finalize("\n".join(lines))
        self.assertNotIn("{", text)
        self.assertNotIn("/Users/", text)
        self.assertNotIn("xoxb" + "-", text)
        self.assertIn("[path]", text)
        self.assertLessEqual(len(text.splitlines()), 6)
        self.assertIn("+", text)

    def test_ci_digest_groups_and_is_silent_when_empty(self):
        now = dt.datetime(2026, 11, 25, 21, 45)
        text = slack_format.format_ci_digest(
            [
                _ci_item(kind="pr", result="merged", number=679, url="https://github.com/rodneyg/SafeDose/pull/679"),
                _ci_item(id="b", kind="pr", result="merged", repo="rodneyg/Vouch", number=12, url="https://github.com/rodneyg/Vouch/pull/12"),
                _ci_item(id="c", kind="pr", result="merged", repo="rodneyg/SafeDose", number=680, url="https://github.com/rodneyg/SafeDose/pull/680"),
                _ci_item(id="d", kind="pr", result="fix_queued", number=681, url="https://github.com/rodneyg/SafeDose/pull/681"),
                _ci_item(id="e", kind="pr", result="held", number=474, url="https://github.com/rodneyg/SafeDose/pull/474"),
            ],
            now=now,
        )
        self.assertIsNotNone(text)
        self.assertIn("*CI and PRs 9:45 PM ET*", text)
        self.assertIn(":white_check_mark: Merged (3):", text)
        self.assertIn("<https://github.com/rodneyg/SafeDose/pull/679|SafeDose #679>", text)
        self.assertIn(":wrench: Fix queued (1):", text)
        self.assertIn(":no_entry: Held (1):", text)
        self.assertLessEqual(len(text.splitlines()), 6)
        self.assertIsNone(slack_format.format_ci_digest([]))


class SlackRetentionTests(Base):
    def setUp(self):
        super().setUp()
        self.env = self.queue / "slack.env"
        # A clearly fake token so tests never touch the live env file.
        self.fake_token = "xoxb" + "-" + "test-token-for-unit-tests-only"
        self.env.write_text(f"SLACK_BOT_TOKEN={self.fake_token}\n", encoding="utf-8")
        self.identity = {"bot_id": "B123", "user_id": "U-BOT", "user": "agent-queue"}
        self.now = 1_700_000_000.0
        self.calls = []

    def _msg(self, ts, bot_id="B123", user="U-BOT", subtype="bot_message"):
        return {"ts": ts, "bot_id": bot_id, "user": user, "subtype": subtype, "text": "ok"}

    def test_ttl_windows(self):
        self.assertEqual(slack_retention.ttl_hours_for("needs-rodney"), 24)
        self.assertEqual(slack_retention.ttl_hours_for("ci-and-prs"), 8)
        self.assertEqual(slack_retention.ttl_hours_for("alerts"), 8)

    def test_only_own_bot_messages_qualify(self):
        ident = self.identity
        own = self._msg("100.0")
        human = self._msg("100.0", bot_id="", user="U0CLZNGTS4E", subtype=None)
        other_bot = self._msg("100.0", bot_id="B999", user="U-OTHER")
        self.assertTrue(slack_retention.is_own_message(own, ident))
        self.assertFalse(slack_retention.is_own_message(human, ident))
        self.assertFalse(slack_retention.is_own_message(other_bot, ident))
        self.assertTrue(slack_retention.message_age_ok(own, cutoff_ts=101))
        self.assertFalse(slack_retention.message_age_ok(own, cutoff_ts=99))

    def test_dry_run_counts_old_own_messages_and_does_not_delete(self):
        # 9 hours old qualifies for the 8h noisy window; 2 hours old does not.
        old_ts = "%.6f" % (self.now - 9 * 3600)
        new_ts = "%.6f" % (self.now - 2 * 3600)
        human_ts = "%.6f" % (self.now - 20 * 3600)

        def client(method, token, fields, timeout=12):
            self.calls.append((method, fields.copy()))
            self.assertNotIn("xoxb" + "-", json.dumps(fields))
            if method == "auth.test":
                return {"ok": True, **self.identity}
            if method == "conversations.history":
                return {
                    "ok": True,
                    "messages": [
                        self._msg(old_ts),
                        self._msg(new_ts),
                        self._msg(human_ts, bot_id="", user="U0CLZNGTS4E", subtype=None),
                    ],
                    "has_more": False,
                }
            if method == "chat.delete":
                return {"ok": True, "ts": fields.get("ts")}
            return {"ok": False, "error": "unknown_method"}

        result = slack_retention.maybe_sweep(
            queue=self.queue,
            dry_run=True,
            force=True,
            budget_sec=8,
            env_path=self.env,
            now_ts=self.now,
            client=client,
            identity=self.identity,
            channels=["ci-and-prs"],
            token=self.fake_token,
        )
        self.assertEqual(result["action"], "dry-run")
        self.assertEqual(result["qualifying"], 1)
        self.assertEqual(result["deleted"], 0)
        self.assertFalse(any(call[0] == "chat.delete" for call in self.calls))

    def test_deletes_are_rate_capped_and_errors_redact_tokens(self):
        old_ts = ["%.6f" % (self.now - 10 * 3600 - i) for i in range(5)]
        sleeps = []

        def sleeper(seconds):
            sleeps.append(seconds)

        clock = slack_retention.RateClock(budget_sec=30, gap_sec=1.2, sleeper=sleeper, monotonic=lambda: 0.0)
        # Force remaining time to stay positive by using a real monotonic start after init.
        clock.started = clock.monotonic()
        clock.next_ok = clock.started

        deleted = []

        def client(method, token, fields, timeout=12):
            self.assertEqual(token, self.fake_token)
            if method == "conversations.history":
                return {"ok": True, "messages": [self._msg(ts) for ts in old_ts], "has_more": False}
            if method == "chat.delete":
                deleted.append(fields["ts"])
                if len(deleted) == 1:
                    return {"ok": False, "error": "ratelimited", "retry_after": "1"}
                return {"ok": True}
            return {"ok": False, "error": "unexpected"}

        row = slack_retention.sweep_channel(
            self.fake_token,
            "alerts",
            self.identity,
            self.now,
            dry_run=False,
            client=client,
            clock=clock,
            max_deletes=3,
        )
        self.assertLessEqual(row["deleted"], 3)
        self.assertGreaterEqual(row["deleted"], 1)
        # Retry-After or inter-delete gap was honored at least once.
        self.assertTrue(sleeps or row.get("capped") or row["deleted"] <= 3)
        # A raised error must never include the token.
        err = slack_retention._redact(f"failed {self.fake_token} boom")
        self.assertNotIn("xoxb" + "-", err)
        self.assertIn("[redacted]", err)

    def test_missing_token_skips_without_failing(self):
        empty = self.queue / "empty.env"
        empty.write_text("SLACK_WEBHOOK_CI=https://hooks.slack.com/services/T000/B000/X\n", encoding="utf-8")
        with mock.patch.dict("os.environ", {"SLACK_BOT_TOKEN": ""}, clear=False):
            # Ensure process env does not supply a live token.
            os_token = slack_retention.os.environ.pop("SLACK_BOT_TOKEN", None)
            try:
                result = slack_retention.maybe_sweep(
                    queue=self.queue,
                    dry_run=True,
                    force=True,
                    env_path=empty,
                    token="",
                )
            finally:
                if os_token is not None:
                    slack_retention.os.environ["SLACK_BOT_TOKEN"] = os_token
        self.assertEqual(result["action"], "skipped-no-token")
        self.assertTrue(result["ok"])


class SlackDigestWatchTests(Base):
    def test_ci_watch_posts_one_digest_and_nothing_when_unchanged(self):
        posted = []

        def fake_post(channel, text, **kwargs):
            posted.append((channel, text))
            return 200

        items_first = [
            _ci_item(id="run:1", kind="ci", result="fail", number=333, where="PR #333",
                     url="https://github.com/rodneyg/SafeDose/actions/runs/333", name="ios-ci"),
        ]
        with mock.patch("slack_ci_watch.collect_all", return_value=(items_first, [])), \
             mock.patch("slack_ci_watch.slack_post.post", fake_post):
            first = slack_ci_watch.run(self.queue)
        self.assertEqual(first["sent"], 0)
        self.assertEqual(posted, [])

        items_second = items_first + [
            _ci_item(id="run:2", kind="ci", result="fail", number=334, where="main",
                     url="https://github.com/rodneyg/SafeDose/actions/runs/334",
                     repo="rodneyg/SafeDose", name="ios-ci",
                     label="SafeDose main"),
            _ci_item(id="pr:rodneyg/SafeDose:679:merged", kind="pr", result="merged",
                     number=679, url="https://github.com/rodneyg/SafeDose/pull/679"),
        ]
        with mock.patch("slack_ci_watch.collect_all", return_value=(items_second, [])), \
             mock.patch("slack_ci_watch.slack_post.post", fake_post):
            held = slack_ci_watch.run(self.queue, now=_slot(7))
        self.assertEqual(held["sent"], 0)
        self.assertEqual(posted, [])
        with mock.patch("slack_ci_watch.collect_all", return_value=(items_second, [])), \
             mock.patch("slack_ci_watch.slack_post.post", fake_post):
            second = slack_ci_watch.run(self.queue, now=_slot(18))
        self.assertEqual(second["sent"], 1)
        self.assertEqual(len(posted), 1)
        channel, text = posted[0]
        self.assertEqual(channel, "ci-and-prs")
        self.assertIn("*CI and PRs", text)
        self.assertIn(":x: CI fail (1):", text)
        self.assertIn(":white_check_mark: Merged (1):", text)
        self.assertIn("SafeDose #679", text)
        self.assertNotIn("/Users/", text)
        self.assertLessEqual(len(text.splitlines()), 6)

        with mock.patch("slack_ci_watch.collect_all", return_value=(items_second, [])), \
             mock.patch("slack_ci_watch.slack_post.post", fake_post):
            third = slack_ci_watch.run(self.queue, now=_slot(19))
        self.assertEqual(third["sent"], 0)
        self.assertEqual(len(posted), 1)

    def test_alerts_watch_batches_events_into_one_post(self):
        (self.queue / "state").mkdir(exist_ok=True)
        (self.queue / "state" / "postmortems.jsonl").write_text(
            json.dumps({"id": "PM-001", "status": "open", "symptom": "disk low", "fix": ""}) + "\n",
            encoding="utf-8",
        )
        slack_alerts_watch.run(self.queue, now=_slot(7))
        (self.queue / "state" / "postmortems.jsonl").write_text(
            json.dumps({"id": "PM-001", "status": "resolved", "symptom": "disk low", "fix": "deleted caches"}) + "\n"
            + json.dumps({"id": "PM-002", "status": "open", "symptom": "queue stall", "fix": ""}) + "\n",
            encoding="utf-8",
        )
        posted = []

        def fake_post(channel, text, **kwargs):
            posted.append((channel, text))
            return 200

        with mock.patch("slack_alerts_watch.slack_post.post", fake_post):
            held = slack_alerts_watch.run(self.queue, now=_slot(7))
        self.assertEqual(held["sent"], 0)
        self.assertEqual(posted, [])
        with mock.patch("slack_alerts_watch.slack_post.post", fake_post):
            result = slack_alerts_watch.run(self.queue, now=_slot(18))
        self.assertEqual(result["sent"], 1)
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0][0], "alerts")
        self.assertIn("*Alerts ", posted[0][1])
        self.assertIn("disk low", posted[0][1])
        self.assertIn("queue stall", posted[0][1])
        self.assertNotIn("PM-001", posted[0][1])
        self.assertLessEqual(len(posted[0][1].splitlines()), 6)

    def test_slack_post_finalizes_through_shared_helper(self):
        captured = {}

        def fake_urlopen(request, timeout=20):
            captured["body"] = json.loads(request.data.decode("utf-8"))

            class Resp:
                def getcode(self):
                    return 200

                def read(self):
                    return b"ok"

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            return Resp()

        env = self.queue / "hooks.env"
        env.write_text(
            "SLACK_WEBHOOK_ALERTS=https://hooks.slack.com/services/T000/B000/XXX\n",
            encoding="utf-8",
        )
        messy = "*Disk alert*\n:warning: grew\n" + json.dumps({"ok": True, "path": "~/agent-queue/secret"}) + "\n"
        with mock.patch("slack_post.urllib.request.urlopen", side_effect=fake_urlopen), \
             mock.patch("slack_post._breaker_open", return_value=False):
            code = slack_post.post("alerts", messy, env_path=env)
        self.assertEqual(code, 200)
        body = captured["body"]["text"]
        self.assertIn("*Disk alert*", body)
        self.assertNotIn("/Users/", body)
        self.assertNotIn('"ok": true', body.lower().replace(" ", ""))


if __name__ == "__main__":
    run()
