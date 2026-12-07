import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import claude_window_supervisor as supervisor


class MergeRoutingTests(unittest.TestCase):
    def test_discover_leaves_merge_work_in_ready(self):
        with TemporaryDirectory(dir=os.environ.get("CLAUDE_TEST_TMPDIR")) as tmp:
            queue = Path(tmp)
            ready = queue / "ready"
            ready.mkdir()

            briefs = {
                "T-13770-github-pr-vouch-148-merge-vouch-squash-merge-gre":
                    "Outcome: PR rodneyg/vouch#148 squash-merged with `gh pr merge --squash`.\n",
                "T-9002-vouch-pr-49-merge":
                    "Outcome: Complete the GitHub action.\n",
                "T-9003-vouch-pr-50-fix-checks":
                    "Outcome: PR rodneyg/vouch#50 is green (or already was) and "
                    "squash-merged with `gh pr merge --squash`.\n",
                "T-9004-vouch-pr-51-ship":
                    "Outcome: Squash-merge PR #51.\n",
                "T-9005-vouch-fix-merge-conflict-test":
                    "Outcome: Draft PR with a regression test.\n",
                "T-9006-vouch-fix-loopback-test":
                    "Outcome: Draft PR with a regression test.\n\n"
                    "## Rules\nMerge green PRs with `gh pr merge --squash`.\n",
            }
            for name, brief in briefs.items():
                folder = ready / name
                folder.mkdir()
                (folder / "TASK.md").write_text(brief, encoding="utf-8")
                (folder / "LANE").write_text("headless\n", encoding="utf-8")

            with patch.object(supervisor, "HOME", queue / "running"):
                pool = supervisor.discover(queue, set())

            names = [folder.name for folder in pool]
            # Ordinary green-CI merges are now eligible. Phantom Audio Lab stays skipped.
            for name in briefs:
                if "phantom-audio-lab" in name:
                    self.assertNotIn(name, names)
                else:
                    self.assertIn(name, names)
            pal = ready / "T-9010-phantom-audio-lab-pr-merge"
            pal.mkdir()
            (pal / "TASK.md").write_text("Outcome: squash-merge the Phantom Audio Lab PR.\n", encoding="utf-8")
            (pal / "LANE").write_text("headless\n", encoding="utf-8")
            with patch.object(supervisor, "HOME", queue / "running"):
                pool2 = supervisor.discover(queue, set())
            self.assertNotIn(pal.name, [folder.name for folder in pool2])
            for name in list(briefs) + [pal.name]:
                folder = ready / name
                self.assertEqual((folder / "LANE").read_text().strip(), "headless")
                self.assertFalse((folder / "HOLD").exists())

    def test_discover_prefers_economic_and_skips_backlog(self):
        with TemporaryDirectory(dir=os.environ.get("CLAUDE_TEST_TMPDIR")) as tmp:
            queue = Path(tmp)
            ready = queue / "ready"
            ready.mkdir()
            older_econ = ready / "T-100-econ-scout-buyer-leads"
            newer_code = ready / "T-200-github-issue-phantom-73-fix"
            backlog = ready / "T-300-econ-scout-also-backlog"
            for folder, body, extra in (
                (older_econ, "Outcome: qualified leads with evidence.\n", None),
                (newer_code, "Outcome: Draft PR with a regression test.\n", None),
                (backlog, "Outcome: qualified leads with evidence.\n", "BACKLOG"),
            ):
                folder.mkdir()
                (folder / "TASK.md").write_text(body, encoding="utf-8")
                (folder / "LANE").write_text("headless\n", encoding="utf-8")
                if extra:
                    (folder / extra).write_text("board status Backlog\n")
            import time as _t
            _t.sleep(0.02)
            # make the code ticket newer so mtime-only order would pick it first
            (newer_code / "TASK.md").write_text(
                "Outcome: Draft PR with a regression test.\n", encoding="utf-8"
            )
            with patch.object(supervisor, "HOME", queue / "running"):
                pool = supervisor.discover(queue, set())
            names = [folder.name for folder in pool]
            self.assertEqual(names[0], older_econ.name, names)
            self.assertIn(newer_code.name, names)
            self.assertNotIn(backlog.name, names)
            # STATUS: Backlog is also skipped
            statused = ready / "T-400-github-issue-phantom-80"
            statused.mkdir()
            (statused / "TASK.md").write_text("Outcome: Draft PR.\n", encoding="utf-8")
            (statused / "LANE").write_text("headless\n")
            (statused / "STATUS").write_text("Backlog\n")
            with patch.object(supervisor, "HOME", queue / "running"):
                pool2 = supervisor.discover(queue, set())
            self.assertNotIn(statused.name, [f.name for f in pool2])


    def test_prepare_does_not_write_draft_pr_by_default(self):
        with TemporaryDirectory(dir=os.environ.get("CLAUDE_TEST_TMPDIR")) as tmp:
            queue = Path(tmp)
            src = queue / "ready" / "T-9100-vouch-fix-loopback-test"
            src.mkdir(parents=True)
            (src / "TASK.md").write_text("Outcome: Draft PR with a regression test.\n", encoding="utf-8")
            (src / "LANE").write_text("headless\n")
            dest_root = queue / "running"
            dest_root.mkdir()
            with patch.object(supervisor, "HOME", dest_root):
                dest = supervisor.prepare(src)
            self.assertIsNotNone(dest)
            self.assertFalse((dest / "DRAFT_PR").exists())
            self.assertEqual((dest / "LANE").read_text().strip(), "claude")


    def test_discover_skips_linear_tickets(self):
        with TemporaryDirectory(dir=os.environ.get("CLAUDE_TEST_TMPDIR")) as tmp:
            queue = Path(tmp)
            ready = queue / "ready"
            ready.mkdir()
            folder = ready / "T-13645-linear-comment-saf-183"
            folder.mkdir()
            (folder / "TASK.md").write_text("Post a comment on Linear issue SAF-183.\n", encoding="utf-8")
            (folder / "LANE").write_text("headless\n")
            with patch.object(supervisor, "HOME", queue / "running"):
                pool = supervisor.discover(queue, set())
            self.assertNotIn(folder.name, [f.name for f in pool])
            self.assertFalse((folder / "HOLD").exists())
            self.assertEqual((folder / "LANE").read_text().strip(), "headless")


class CleanEnvPath(unittest.TestCase):
    def test_clean_env_includes_homebrew_bin(self):
        import claude_window_supervisor as cws
        env = cws.clean_env(Path("/tmp"))
        parts = env["PATH"].split(":")
        self.assertIn("/opt/homebrew/bin", parts)
        self.assertLess(parts.index("/opt/homebrew/bin"), parts.index("/usr/bin"),
                        "homebrew must precede /usr/bin so gh and node resolve")
        self.assertNotIn("", parts)



if __name__ == "__main__":
    unittest.main()
