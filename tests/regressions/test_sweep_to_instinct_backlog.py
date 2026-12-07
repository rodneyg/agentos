"""COS-44 (Nov 22 2026): the 21:30 ATS sweep found 20 clean roles but staged 0 batches because headless apply needs Codex (held).
Greenhouse and Lever roles now go to the Instinct backlog while Codex is held; Ashby stays with Dots; no duplicate rows."""
import csv
import tempfile
import unittest
from pathlib import Path
from _rt import Base

ROLES = [{"company": "Qventus", "title": "Sr. Software Engineer", "url": "https://boards.greenhouse.io/q/1", "source": "greenhouse public board API"},
         {"company": "Zippi", "title": "Senior Software Engineer", "url": "https://jobs.lever.co/z/2", "source": "lever public board API"},
         {"company": "Vetcove", "title": "Senior Software Engineer", "url": "https://jobs.ashbyhq.com/v/3", "source": "ashby public board API"}]


class SweepToInstinct(Base):
    def test_gh_and_lever_only_and_dedupe(self):
        import ats_board_sweep as sw
        p = Path(tempfile.mkdtemp()) / "b.tsv"
        self.assertEqual(sw.to_instinct_backlog(ROLES, path=p, held=True), 2)
        self.assertEqual(sw.to_instinct_backlog(ROLES, path=p, held=True), 0)
        urls = [r["url"] for r in csv.DictReader(open(p), delimiter="\t")]
        self.assertEqual(urls, ["https://boards.greenhouse.io/q/1", "https://jobs.lever.co/z/2"])

    def test_greenhouse_and_lever_go_to_instinct_even_when_codex_available(self):
        # Rodney Nov 23 7:34 AM ET: Greenhouse and Lever always go to Instinct, not only while Codex is held.
        import ats_board_sweep as sw
        p = Path(tempfile.mkdtemp()) / "b.tsv"
        self.assertEqual(sw.to_instinct_backlog(ROLES, path=p, held=False), 2)
        self.assertEqual(sw.to_instinct_backlog(ROLES, path=p, held=False), 0)   # and never twice


if __name__ == "__main__":
    unittest.main()
