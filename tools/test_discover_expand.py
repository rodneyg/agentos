#!/usr/bin/env python3
"""Tests for tools/discover_expand.py (Grok-free discovery expansion)."""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import discover_expand as de  # noqa: E402
import funnels  # noqa: E402

ET = dt.timezone(dt.timedelta(hours=-5))
NOW = dt.datetime(2026, 11, 20, 23, 30, tzinfo=ET)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _alloc_from(start):
    state = {"n": start}

    def alloc(n):
        out = list(range(state["n"], state["n"] + n))
        state["n"] += n
        return out
    return alloc


def role(i, company="Acme"):
    return de.cand("hn-hiring", "role", f"{company}{i}: Senior iOS Engineer",
                   f"https://news.ycombinator.com/item?id={1000 + i}", "REMOTE (US)", f"{company}{i}", "jobs")


class NormUrl(unittest.TestCase):
    def test_keeps_ids_drops_tracking(self):
        # Regression (Nov 20 21:44 ET): stripping every query collapsed all 81 HN posts into one URL.
        a = de.norm_url("https://news.ycombinator.com/item?id=1")
        b = de.norm_url("https://news.ycombinator.com/item?id=2")
        self.assertNotEqual(a, b)
        self.assertEqual(de.norm_url("https://x.com/a?utm_source=z#frag"), "https://x.com/a")


class Dedupe(unittest.TestCase):
    def test_seen_history_and_exclusions(self):
        cands = [role(1), role(2), role(3, "Company-01"), role(1)]
        seen = {de.norm_url(cands[1]["url"])}
        out = de.dedupe(cands, seen, history="")
        self.assertEqual([c["url"] for c in out], [cands[0]["url"]])

    def test_company_already_in_jobs_sheet(self):
        c = role(7, "Globex")
        out = de.dedupe([c], set(), history="company,role\nglobex7,staff engineer,https://x\n")
        self.assertEqual(out, [])


class SourceHealth(unittest.TestCase):
    def test_exhaustion_after_three_empty_runs_then_rest(self):
        with tempfile.TemporaryDirectory() as td:
            q, home = Path(td), Path(td) / "home"
            home.mkdir()
            calls = {"n": 0}

            def empty(_q):
                calls["n"] += 1
                return []
            src = {"dry": ("jobs", empty)}
            for i in range(3):
                _, health = de.gather(q, home, sources=src, now=NOW + dt.timedelta(minutes=i))
                de.save_health(q, health)
            self.assertEqual(health["dry"]["status"], "exhausted")
            _, health = de.gather(q, home, sources=src, now=NOW + dt.timedelta(minutes=10))
            self.assertEqual(calls["n"], 3, "a resting source is not fetched again")
            self.assertIn("resting", health["dry"]["status"])
            de.save_health(q, health)
            _, health = de.gather(q, home, sources=src, now=NOW + dt.timedelta(hours=7))
            self.assertEqual(calls["n"], 4, "rest period ends")

    def test_static_feed_parks_seven_days_until_inputs_or_rules_change(self):
        with tempfile.TemporaryDirectory() as td:
            q, home = Path(td), Path(td) / "home"
            home.mkdir()
            calls = {"n": 0}

            def empty(_q):
                calls["n"] += 1
                return []

            src = {"remotive": ("jobs", empty)}
            health = {
                "remotive": {
                    "stream": "jobs",
                    "consecutive_empty": 10,
                    "last_run_epoch": NOW.timestamp(),
                    "status": "exhausted",
                },
                "rules_version": de.EXPAND_RULES_VERSION,
            }
            de.save_health(q, health)
            _, health = de.gather(q, home, sources=src, now=NOW + dt.timedelta(days=2))
            self.assertEqual(calls["n"], 0, "static feed with 10 empty runs must not wake before 7 days")
            self.assertIn("resting", health["remotive"]["status"])
            _, health = de.gather(q, home, sources=src, now=NOW + dt.timedelta(days=7, hours=1))
            self.assertEqual(calls["n"], 1, "static feed may wake once per 7 days")
            health["rules_version"] = de.EXPAND_RULES_VERSION - 1
            de.save_health(q, health)
            _, health = de.gather(q, home, sources=src, now=NOW + dt.timedelta(days=7, hours=2))
            self.assertEqual(calls["n"], 2, "RULES_VERSION bump unparks a static feed")
            self.assertEqual(health.get("rules_version"), de.EXPAND_RULES_VERSION)


    def test_reddit_block_rests_for_24_hours_then_recovers(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            calls = []
            blocked = True

            def get_raw(url, _accept):
                calls.append(url)
                if blocked:
                    raise OSError("HTTP 429")
                return b"<feed></feed>"

            src = {"reddit-buying": ("revenue", lambda _q: de.src_reddit_buying(get_raw))}
            result = de.run(q, home=q, sources=src, now=NOW, limit=1)
            health = result["health"]["reddit-buying"]
            self.assertEqual(result["fresh"], 0)
            self.assertEqual(health["status"], "resting")
            self.assertEqual(health["reason"], "reddit-blocked")
            self.assertEqual(health["error"], "")
            self.assertIn("reddit-blocked", de.audit_lines(de.load_health(q))[0])
            self.assertEqual(len(calls), len(de.REDDIT_SUBS))

            blocked = False
            one_day = dt.timedelta(days=1)
            before_expiry = NOW + one_day - dt.timedelta(seconds=1)
            waiting = de.run(q, home=q, sources=src, now=before_expiry, limit=1)
            self.assertEqual(waiting["health"]["reddit-buying"], health)
            self.assertEqual(len(calls), len(de.REDDIT_SUBS))

            recovered = de.run(q, home=q, sources=src, now=NOW + one_day, limit=1)
            health = recovered["health"]["reddit-buying"]
            self.assertEqual(len(calls), 2 * len(de.REDDIT_SUBS))
            self.assertEqual(health["status"], "ok")
            self.assertNotIn("reason", health)
            self.assertNotIn("reddit-blocked", de.audit_lines(de.load_health(q))[0])

    def test_reddit_partial_failure_does_not_rest_source(self):
        def get_raw(url, _accept):
            if "/forhire/" in url:
                raise OSError("HTTP 404")
            return b"<feed></feed>"

        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            src = {"reddit-buying": ("revenue", lambda _q: de.src_reddit_buying(get_raw))}
            _, health = de.gather(q, q, sources=src, now=NOW)
            self.assertEqual(health["reddit-buying"]["status"], "ok")
            self.assertEqual(health["reddit-buying"]["consecutive_empty"], 1)

    def test_error_is_reported_not_counted_as_new(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)

            def boom(_q):
                raise RuntimeError("reddit blocked")
            fresh, health = de.gather(q, q, sources={"r": ("revenue", boom)}, now=NOW)
            self.assertEqual(fresh, [])
            self.assertEqual(health["r"]["status"], "error")
            self.assertIn("reddit blocked", health["r"]["error"])


class VouchPause(unittest.TestCase):
    def test_flag_overrides_exhaustion_and_removal_resumes_fetching(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            flag = q / "state" / "VERCEL_PAUSED.flag"
            _write(flag, "billing pause")
            de.save_health(q, {"vouch-usage": {"consecutive_empty": 5, "last_run_epoch": NOW.timestamp(),
                                               "error": "old API error"}})
            with patch.object(funnels, "vouch_stats", return_value=({"events": {}}, "")) as fetch:
                _, health = de.gather(q, q, sources={"vouch-usage": de.SOURCES["vouch-usage"]}, now=NOW)
                fetch.assert_not_called()
                self.assert_resting(health)
                de.save_health(q, health)
                flag.unlink()
                _, health = de.gather(q, q, sources={"vouch-usage": de.SOURCES["vouch-usage"]}, now=NOW)
                fetch.assert_called_once()
                self.assertEqual(health["vouch-usage"]["status"], "ok")
                self.assertNotIn("reason", health["vouch-usage"])

    def test_http_402_and_deployment_disabled_rest_but_unrelated_errors_surface(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            _write(q / ".config/vouch/stats_token", "test-token")
            sources = {"vouch-usage": de.SOURCES["vouch-usage"]}
            for code, headers, body, paused in (
                (402, {}, b"", True),
                (503, {"X-Vercel-Error": "DEPLOYMENT_DISABLED"}, b"", True),
                (503, {}, b"DEPLOYMENT_DISABLED", True),
                (503, {}, b"generic outage", False),
            ):
                with self.subTest(code=code, headers=headers, body=body):
                    error = HTTPError("https://fixture.invalid", code, "fixture", headers, io.BytesIO(body))
                    with patch.object(Path, "home", return_value=q), patch.object(
                        funnels.urllib.request, "urlopen", side_effect=error
                    ):
                        fresh, health = de.gather(q, q, sources=sources, now=NOW)
                    self.assertEqual(fresh, [])
                    if paused:
                        self.assert_resting(health)
                    else:
                        self.assertEqual(health["vouch-usage"]["status"], "error")
                        self.assertIn("Vouch stats API error", health["vouch-usage"]["error"])

    def assert_resting(self, health):
        source = health["vouch-usage"]
        self.assertEqual(source["status"], "resting")
        self.assertEqual(source["reason"], "vercel-paused")
        self.assertEqual(source["error"], "")
        self.assertEqual(source["consecutive_empty"], 0)
        self.assertTrue(de.audit_lines(health)[0].endswith("\tvercel-paused"))

    def test_shell_flag_http_errors_and_recovery(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            curl = q / "bin" / "curl"
            _write(curl, """#!/bin/bash
set -eu
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dump-header) printf '%s' "$FIXTURE_HEADERS" > "$2"; shift ;;
    --output) printf '%s' "$FIXTURE_BODY" > "$2"; shift ;;
  esac
  shift
done
printf '%s' "$FIXTURE_STATUS"
""")
            curl.chmod(0o755)
            env = dict(os.environ, HOME=td, AGENT_QUEUE=td, PATH=f"{curl.parent}:{os.environ['PATH']}")
            flag = q / "state" / "VERCEL_PAUSED.flag"
            _write(flag, "billing pause")
            command = ["bash", str(TOOLS / "vouch_stats.sh")]
            flagged = subprocess.run(command, env=env, text=True, capture_output=True)
            self.assertEqual((flagged.returncode, flagged.stdout), (0, "Vouch stats resting: vercel-paused\n"))
            flag.unlink()
            _write(q / ".config/vouch/stats_token", "test-token")
            for status, headers, body, exit_code, expected in (
                ("402", "", "", 0, "resting: vercel-paused"),
                ("503", "X-Vercel-Error: DEPLOYMENT_DISABLED", "", 0, "resting: vercel-paused"),
                ("503", "", "DEPLOYMENT_DISABLED", 0, "resting: vercel-paused"),
                ("503", "", "", 22, "Vouch stats API error HTTP 503"),
                ("200", "", '{"asOf":"fixture","events":{}}', 0, "As of fixture"),
            ):
                with self.subTest(status=status, headers=headers, body=body):
                    result = subprocess.run(command, env=dict(env, FIXTURE_STATUS=status, FIXTURE_HEADERS=headers,
                                         FIXTURE_BODY=body), text=True, capture_output=True)
                    self.assertEqual(result.returncode, exit_code, result.stderr)
                    self.assertIn(expected, result.stdout + result.stderr)


class Tickets(unittest.TestCase):
    def test_specs_are_small_verified_and_balanced(self):
        cands = [role(i) for i in range(8)] + [
            de.cand("launch-list", "distribution", f"Vouch on d{i}.com", f"https://d{i}.com", "", f"d{i}.com",
                    "distribution", 0.9) for i in range(6)] + [
            de.cand("hn-buying", "buying", "need a developer to fix my app, budget $500",
                    "https://news.ycombinator.com/item?id=55", "need a developer", "", "revenue", 1.2)]
        specs = de.build_specs(cands, {"distribution": 1.9}, limit=5)
        streams = [s["stream"] for s in specs]
        self.assertIn("jobs", streams)
        self.assertIn("revenue", streams)
        self.assertLessEqual(streams.count("distribution"), 2, "one stream cannot take every slot")
        for s in specs:
            self.assertGreaterEqual(int(s["estimate"]), 15)
            self.assertLessEqual(int(s["estimate"]), 30)
            with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as fh:
                fh.write(s["verify"])
            self.assertEqual(subprocess.run(["bash", "-n", fh.name]).returncode, 0)
            body = s["body"].lower()
            self.assertNotIn("interview prep:", body)

    def test_roles_verify_script_passes_and_fails(self):
        urls = ["https://a.com/1", "https://b.com/2"]
        script = de._verify_roles(urls)
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            _write(d / "VERIFY.sh", script)
            _write(d / "RESULT.md", "STATUS: SUCCESS\n")
            _write(d / "evidence" / "roles.tsv", "url\tdecision\treason\nhttps://a.com/1\tfit\tUS remote iOS\n")
            self.assertNotEqual(subprocess.run(["bash", "VERIFY.sh"], cwd=d, capture_output=True).returncode, 0)
            _write(d / "evidence" / "roles.tsv",
                   "url\tdecision\treason\nhttps://a.com/1\tfit\tUS remote iOS\nhttps://b.com/2\tskip\tonsite only\n")
            self.assertEqual(subprocess.run(["bash", "VERIFY.sh"], cwd=d, capture_output=True).returncode, 0)

    def test_draft_verify_rejects_dashes(self):
        url = "https://news.ycombinator.com/item?id=9"
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            _write(d / "VERIFY.sh", de._verify_draft(url))
            _write(d / "RESULT.md", "STATUS: SUCCESS\n")
            _write(d / "evidence" / "draft.md", f"{url}\nDecision: reply\nHappy to help \u2014 here is a fix.\n")
            self.assertNotEqual(subprocess.run(["bash", "VERIFY.sh"], cwd=d, capture_output=True).returncode, 0)
            _write(d / "evidence" / "draft.md", f"{url}\nDecision: reply\nHappy to help, here is a fix.\n")
            self.assertEqual(subprocess.run(["bash", "VERIFY.sh"], cwd=d, capture_output=True).returncode, 0)


class RunAndDedupeHistory(unittest.TestCase):
    def test_run_stages_and_never_restages(self):
        with tempfile.TemporaryDirectory() as td:
            q, home = Path(td) / "q", Path(td) / "home"
            q.mkdir()
            home.mkdir()
            src = {"hn-hiring": ("jobs", lambda _q: [role(i) for i in range(3)])}
            r1 = de.run(q, home=home, sources=src, now=NOW, alloc_fn=_alloc_from(90001))
            self.assertEqual(len(r1["staged"]), 1)
            folder = next((q / "next-queue").glob("T-90001-*"))
            self.assertTrue((folder / "VERIFY.sh").is_file())
            self.assertTrue((folder / "APPROVED").is_file())
            r2 = de.run(q, home=home, sources=src, now=NOW + dt.timedelta(minutes=30), alloc_fn=_alloc_from(90010))
            self.assertEqual(r2["staged"], [], "seen ledger prevents duplicate submissions")


class AfterDispatch(unittest.TestCase):
    def test_gates(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            short = {"jobs": {"shortfall_min": 30}}
            ok, why = de.should_run(q, short, NOW)
            self.assertFalse(ok)
            self.assertIn("dispatch is off", why)
            _write(q / "DISPATCH_ON", "on\n")
            self.assertFalse(de.should_run(q, {"jobs": {"shortfall_min": 0}}, NOW)[0])
            spawned = []
            note = de.spawn_after_dispatch(q, short, now=NOW, popen=spawned.append)
            self.assertTrue(note.startswith("spawned"), note)
            self.assertEqual(len(spawned), 1)
            note = de.spawn_after_dispatch(q, short, now=NOW + dt.timedelta(minutes=5), popen=spawned.append)
            self.assertIn("cooldown", note)
            self.assertEqual(len(spawned), 1, "no retry loop inside the cooldown")



class SlugTrailingHyphenTest(unittest.TestCase):
    """Nov 21 2026: slugs cut at 40 chars ended in '-' and dispatch_pass skipped the folders."""

    def test_slug_never_ends_with_hyphen(self):
        for text in ("expand-buying-github-bounty-wave-4-10-2-fix", "expand-product-did-tiktok-get-banned-no-way"):
            slug = de._slug(text)
            self.assertFalse(slug.endswith("-"), slug)
            self.assertLessEqual(len(slug), 40)

    def test_dispatch_task_name_matches_generated_and_legacy_folders(self):
        import re
        src = (TOOLS.parent / "dispatch_pass.py").read_text(encoding="utf-8")
        pat = re.search(r'TASK_NAME = re.compile\(r"([^"]+)"\)', src)[1]
        rx = re.compile(pat)
        for name in ("T-10781-expand-buying-github-bounty-wave-4-10-2-",
                     "T-10093-" + de._slug("expand-product-did-tiktok-get-banned-no-way"),
                     "T-1319-safedose-pr-media-capture"):
            m = rx.fullmatch(name)
            self.assertIsNotNone(m, name)
            self.assertEqual(m[1], name.split("-")[0] + "-" + name.split("-")[1])

if __name__ == "__main__":
    unittest.main()


class BuyingQuality(unittest.TestCase):
    def test_real_offers_pass(self):
        self.assertTrue(de.is_real_buying_signal("Looking to hire a developer for a Swift app, I will pay $2k"))
        self.assertTrue(de.is_real_buying_signal("need a developer to fix my app, budget $500"))
        self.assertTrue(de.is_real_buying_signal("[hiring] paid gig, will pay for a TypeScript review"))

    def test_rhetorical_hn_comments_fail(self):
        for text in (
            "and they will pay the price Correction, we already did",
            "The fact that nobody will pay for them is not a reason",
            "I never said he needs to hire a tutor",
            "The down votes are probably because you did not",
            "If you want the world to convert to EVs, they have to",
            "The insurer's operating costs do not vanish",
            "And after it turns it into low-paid gig work, it will just remove it",
            "turned software into low paid gig work",
        ):
            self.assertFalse(de.is_real_buying_signal(text), text)

    def test_bounty_farm_rejected_real_reward_kept(self):
        self.assertFalse(de.is_real_bounty("[Bounty] Answer the 2 linked question(s)", "", "Ikalus1988/MisakaNet"))
        self.assertTrue(de.is_real_bounty("Fix login crash", "Paid bounty $250 via Polar.sh", "acme/app"))
