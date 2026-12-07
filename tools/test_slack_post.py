#!/usr/bin/env python3
"""Tests for tools/slack_post.py."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock
import sys
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parent))
import slack_post


class _FakeResp:
    def __init__(self, code=200, body=b"ok"):
        self._code = code
        self._body = body

    def getcode(self):
        return self._code

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class SanitizeTests(unittest.TestCase):
    def test_strips_home_path_email_and_phone(self):
        text = (
            "See ~/agent-queue/RESULT.md and "
            "contact-1adc806f@example.com or 555-010-0100"
        )
        out = slack_post.sanitize(text)
        self.assertNotIn("/Users/", out)
        self.assertNotIn("contact-1adc806f@example.com", out)
        self.assertNotIn("248", out)
        self.assertIn("[path]", out)
        self.assertIn("[email]", out)
        self.assertIn("[phone]", out)

    def test_leaves_https_and_ticket_ids(self):
        text = "SafeDose PR #678 failed on 2026-11-25. https://github.com/rodneyg/SafeDose/pull/678 T-18359"
        out = slack_post.sanitize(text)
        self.assertEqual(out, text)

    def test_does_not_strip_url_with_home_path(self):
        text = "See https://example.com/home/settings for the dashboard"
        out = slack_post.sanitize(text)
        self.assertEqual(out, text)


class PostTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = Path(self.tmp.name) / "slack-webhooks.env"
        self.env.write_text(
            "SLACK_WEBHOOK_NEEDS_RODNEY=https://hooks.slack.com/services/T000/B000/NR\n"
            "SLACK_WEBHOOK_ALERTS=https://hooks.slack.com/services/T000/B000/AL\n"
            "SLACK_WEBHOOK_CI=https://hooks.slack.com/services/T000/B000/CI\n",
            encoding="utf-8",
        )
        self.env.chmod(0o600)

    def tearDown(self):
        self.tmp.cleanup()

    def test_post_sends_sanitized_payload_and_returns_200(self):
        captured = {}

        def fake_urlopen(request, timeout=20):
            captured["url_end"] = request.full_url.endswith("/AL")
            captured["body"] = json.loads(request.data.decode("utf-8"))
            return _FakeResp(200, b"ok")

        with mock.patch("slack_post.urllib.request.urlopen", side_effect=fake_urlopen):
            code = slack_post.post(
                "alerts",
                "Bottleneck in ~/agent-queue/state/postmortems.jsonl",
                env_path=self.env,
            )
        self.assertEqual(code, 200)
        self.assertTrue(captured["url_end"])
        self.assertIn("[path]", captured["body"]["text"])
        self.assertNotIn("/Users/", captured["body"]["text"])

    def test_non_200_fails_loudly_without_url(self):
        def fake_urlopen(request, timeout=20):
            raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", hdrs=None, fp=io.BytesIO(b"no"))

        with mock.patch("slack_post.urllib.request.urlopen", side_effect=fake_urlopen):
            with self.assertRaises(slack_post.SlackPostError) as ctx:
                slack_post.post("ci-and-prs", "run failed", env_path=self.env)
        msg = str(ctx.exception)
        self.assertIn("HTTP 403", msg)
        self.assertIn("#ci-and-prs", msg)
        self.assertNotIn("hooks.slack.com", msg)
        self.assertNotIn("T000", msg)

    def test_unknown_channel_fails(self):
        with self.assertRaises(slack_post.SlackPostError):
            slack_post.post("random", "hi", env_path=self.env)

    def test_missing_webhook_fails_without_url(self):
        empty = Path(self.tmp.name) / "empty.env"
        empty.write_text("SLACK_WEBHOOK_ALERTS=\n", encoding="utf-8")
        with self.assertRaises(slack_post.SlackPostError) as ctx:
            slack_post.post("alerts", "hi", env_path=empty)
        self.assertNotIn("hooks.slack.com", str(ctx.exception))

    def test_cli_ok(self):
        with mock.patch("slack_post.post", return_value=200) as posted:
            rc = slack_post.main(["--channel", "needs-rodney", "--text", "hello", "--env", str(self.env), "--now"])
        self.assertEqual(rc, 0)
        posted.assert_called_once()


if __name__ == "__main__":
    unittest.main()
