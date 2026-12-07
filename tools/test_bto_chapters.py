#!/usr/bin/env python3
"""Tests for bto_chapters.py."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import bto_chapters as bc


def write(tmp: Path, name: str, content: str) -> Path:
    path = tmp / name
    path.write_text(content, encoding="utf-8")
    return path


def timed_lines(blocks: list[tuple[str, str]]) -> str:
    """blocks: list of (clock, sentence)."""
    lines = []
    for clock, sentence in blocks:
        lines.append(f"{clock} {sentence}")
    return "\n".join(lines) + "\n"


# Three distinct 5+ minute topics so YouTube's 3-chapter / 10s rules pass easily.
FAKE_EPISODE = timed_lines(
    [
        ("0:05", "Welcome back to Beat The Odds happy Wednesday everybody."),
        ("0:20", "We are catching up and talking through the week quickly."),
        ("1:00", "Still in the opening and saying hello to everyone here."),
        ("5:00", "Now let's jump straight into NVIDIA and Jensen Huang news today."),
        ("5:15", "NVIDIA earnings came out and Jensen is leaving the company."),
        ("6:00", "Jensen and NVIDIA board decisions keep coming up in this stretch."),
        ("7:30", "More NVIDIA talk about chips earnings and Jensen's future."),
        ("9:00", "The NVIDIA story still has more details about Jensen and the board."),
        ("12:00", "Let's also talk about the Anthropic IPO and the S1 filing."),
        ("12:20", "The IPO is tomorrow and Anthropic filed an S1 for the offering."),
        ("13:00", "Anthropic IPO capital would fund data centers and a chip team."),
        ("14:30", "More IPO talk about Anthropic going public and the S1 details."),
        ("16:00", "The IPO discussion continues with Anthropic and public markets."),
        ("20:00", "Let's turn to cybersecurity outages and infrastructure threats."),
        ("20:20", "These outages at Microsoft point to a cybersecurity threat."),
        ("21:00", "Cybersecurity infrastructure outages keep hitting critical systems."),
        ("22:30", "More outages and cybersecurity talk about protecting infrastructure."),
        ("24:00", "The cybersecurity outages topic continues through the close."),
        ("26:00", "Final thoughts on cybersecurity outages and infrastructure."),
    ]
)


class FormatAndValidateTests(unittest.TestCase):
    def test_format_mmss_and_hmmss(self):
        self.assertEqual(bc.format_ts(0), "0:00")
        self.assertEqual(bc.format_ts(75), "1:15")
        self.assertEqual(bc.format_ts(3600), "1:00:00")
        self.assertEqual(bc.format_ts(4698), "1:18:18")

    def test_validate_accepts_legal_block(self):
        chapters = [(0.0, "Opening"), (75.0, "NVIDIA After Jensen"), (200.0, "Anthropic IPO")]
        words = [(0.0, "hi"), (75.0, "nvidia"), (200.0, "ipo"), (400.0, "end")]
        self.assertEqual(bc.validate_chapters(chapters, 400.0, words), [])

    def test_validate_rejects_missing_zero_and_dashes(self):
        chapters = [(12.0, "Opening"), (80.0, "NVIDIA - Jensen"), (200.0, "IPO")]
        errors = bc.validate_chapters(chapters, 400.0)
        joined = " ".join(errors)
        self.assertIn("0:00", joined)
        self.assertTrue(any("dash" in e for e in errors))

    def test_validate_rejects_invented_timestamp(self):
        chapters = [(0.0, "Opening"), (75.0, "NVIDIA"), (200.0, "IPO")]
        words = [(0.0, "hi"), (80.0, "nvidia"), (200.0, "ipo"), (400.0, "end")]
        errors = bc.validate_chapters(chapters, 400.0, words)
        self.assertTrue(any("invented" in e for e in errors))

    def test_validate_rejects_short_chapter(self):
        chapters = [(0.0, "Opening"), (5.0, "Too Close"), (200.0, "Later")]
        errors = bc.validate_chapters(chapters, 400.0)
        self.assertTrue(any("only" in e for e in errors))


class MergeTests(unittest.TestCase):
    def test_inserts_before_patreon_and_keeps_body(self):
        desc = (
            "Rodney, Brylan, and Dre break down the news.\n\n"
            "Support Beat The Odds on Patreon: https://www.patreon.com/BeatTheOddsPod\n"
        )
        block = "0:00 Opening\n17:08 NVIDIA After Jensen\n57:10 Anthropic's IPO Question"
        out = bc.merge_into_description(desc, block)
        self.assertIn("Rodney, Brylan, and Dre break down the news.", out)
        self.assertIn("Timestamps:\n0:00 Opening\n17:08 NVIDIA After Jensen", out)
        self.assertTrue(out.index("Timestamps:") < out.index("Support Beat The Odds on Patreon:"))
        self.assertNotIn(bc.EM_DASH, out.split("Timestamps:")[1].split("Support")[0])
        self.assertNotIn(bc.EN_DASH, out.split("Timestamps:")[1].split("Support")[0])

    def test_replaces_existing_timestamps_section(self):
        desc = "Body stays.\n\nTimestamps:\n0:00 Old\n1:00 Also old\n\nSupport Beat The Odds on Patreon: https://x"
        out = bc.merge_into_description(desc, "0:00 Opening\n10:00 New topic\n20:00 Third")
        self.assertIn("Body stays.", out)
        self.assertIn("0:00 Opening", out)
        self.assertNotIn("Also old", out)
        self.assertEqual(out.count("Timestamps:"), 1)


class ParserTests(unittest.TestCase):
    def test_json3_word_times(self):
        data = {
            "wireMagic": "pb3",
            "events": [
                {"tStartMs": 0, "dDurationMs": 5000, "id": 1},
                {
                    "tStartMs": 1500,
                    "dDurationMs": 2000,
                    "segs": [
                        {"utf8": "Hello"},
                        {"utf8": " NVIDIA", "tOffsetMs": 400},
                    ],
                },
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            path = write(Path(td), "ep.json3", json.dumps(data))
            words = bc.load_transcript(path)
        self.assertEqual(words[0][1], "Hello")
        self.assertAlmostEqual(words[0][0], 1.5)
        self.assertEqual(words[1][1], "NVIDIA")
        self.assertAlmostEqual(words[1][0], 1.9)

    def test_whisper_json_and_timed_text(self):
        whisper = {
            "segments": [
                {"start": 0.0, "text": "Welcome back everybody"},
                {"start": 70.0, "text": "NVIDIA earnings today"},
            ]
        }
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wpath = write(root, "w.json", json.dumps(whisper))
            tpath = write(root, "t.txt", "0:00 Welcome back everybody\n1:10 NVIDIA earnings today\n")
            w = bc.load_transcript(wpath)
            t = bc.load_transcript(tpath)
        self.assertEqual(w[0][1], "Welcome")
        self.assertEqual(t[0][1], "Welcome")
        self.assertAlmostEqual(t[-1][0], 70.0)


class GeneratorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = write(Path(self.tmp.name), "ep.txt", FAKE_EPISODE)

    def tearDown(self):
        self.tmp.cleanup()

    def test_builds_legal_chapters_from_timed_transcript(self):
        title = "Anthropic's IPO Question, NVIDIA After Jensen & The Cybersecurity Infrastructure Threat"
        chapters = bc.chapters_from_transcript(self.path, title=title, duration=26 * 60)
        lines = bc.format_chapters(chapters).splitlines()
        self.assertGreaterEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith("0:00 "))
        times = [c[0] for c in chapters]
        self.assertEqual(times, sorted(times))
        self.assertEqual(len(times), len(set(times)))
        for i in range(1, len(times)):
            self.assertGreaterEqual(times[i] - times[i - 1], 10)
        # Topic starts must come from real transcript times, not invented.
        words = bc.load_transcript(self.path)
        cue_times = [w[0] for w in words]
        for t, name in chapters[1:]:
            self.assertTrue(any(abs(t - c) <= 0.51 for c in cue_times), f"{t} {name}")
        joined = " ".join(name.lower() for _, name in chapters)
        self.assertIn("nvidia", joined)
        self.assertTrue("ipo" in joined or "anthropic" in joined)
        self.assertTrue("cyber" in joined or "outage" in joined)
        for _, name in chapters:
            self.assertNotIn(bc.EM_DASH, name)
            self.assertNotIn(bc.EN_DASH, name)
            self.assertNotIn(" - ", name)

    def test_refuses_untimed_or_too_short_transcript(self):
        short = write(Path(self.tmp.name), "short.txt", "0:00 hello only one line\n0:04 still the same topic\n")
        with self.assertRaises(bc.TranscriptError):
            bc.chapters_from_transcript(short, duration=8)
        untimed = write(Path(self.tmp.name), "plain.txt", "This is just a paragraph with no times at all.\n")
        with self.assertRaises(bc.TranscriptError):
            bc.chapters_from_transcript(untimed)

    def test_cli_merges_description(self):
        desc = write(
            Path(self.tmp.name),
            "desc.txt",
            "Existing blurb stays here.\n\nSupport Beat The Odds on Patreon: https://www.patreon.com/BeatTheOddsPod\n",
        )
        out = Path(self.tmp.name) / "out.txt"
        rc = bc.main(
            [
                "--transcript",
                str(self.path),
                "--title",
                "Anthropic's IPO Question, NVIDIA After Jensen & The Cybersecurity Infrastructure Threat",
                "--description",
                str(desc),
                "--duration",
                "1560",
                "--out",
                str(out),
            ]
        )
        self.assertEqual(rc, 0)
        text = out.read_text(encoding="utf-8")
        self.assertIn("Existing blurb stays here.", text)
        self.assertIn("Timestamps:", text)
        self.assertIn("0:00 ", text)
        self.assertTrue(text.index("Timestamps:") < text.index("Support Beat The Odds on Patreon:"))


if __name__ == "__main__":
    unittest.main()
