import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pr_standard as ps

GOOD = """## Purpose
Keep the repo README current without anyone remembering.

## Alignment
Serves the standardize-everything rule.

## Problem
READMEs drifted from the code.

## Before
Nobody updated the README on merge.

## Now
Every PR adds a dated entry.

## Reasoning
Reasoning as of 2026-12-04 20:30 ET. A required check beats a reminder because it cannot be forgotten.

Proof: ran the unit tests and saw 12 pass.
README: updated
"""

def readme(entries):
    return "# X\n\n## Status\n\n%s\nx\n%s\n\n## What's new\n\n%s\n%s\n%s\n" % (ps.ST_START, ps.ST_END, ps.WN_START, "\n".join(entries), ps.WN_END)

class T(unittest.TestCase):
    def test_title(self):
        self.assertEqual(ps.check_title("feat(mcp): add vercel adapter"), [])
        self.assertEqual(ps.check_title("feat(mcp)!: drop the old tool names"), [])
        for bad in ("update stuff", "Feat(mcp): add vercel", "feat: no scope here", "feat(mcp): add.", "fix(a): fix", "feat(mcp): a \u2014 b long enough"):
            self.assertTrue(ps.check_title(bad), bad)

    def test_body_good(self):
        self.assertEqual(ps.check_body(GOOD, ["src/a.py"]), [])

    def test_body_empty_and_comment_only(self):
        self.assertTrue(ps.check_body(""))
        b = GOOD.replace("Keep the repo README current without anyone remembering.", "<!-- fill me -->")
        self.assertTrue(any("Purpose" in e for e in ps.check_body(b)))

    def test_body_missing_stamp_proof_readme(self):
        self.assertTrue(any("stamp" in e for e in ps.check_body(GOOD.replace("Reasoning as of 2026-12-04 20:30 ET. ", ""))))
        self.assertTrue(any("Proof" in e for e in ps.check_body(GOOD.replace("Proof: ran the unit tests and saw 12 pass.", "Proof:"))))
        self.assertTrue(any("README" in e for e in ps.check_body(GOOD.replace("README: updated\n", ""))))
        self.assertTrue(any("README" in e for e in ps.check_body(GOOD.replace("README: updated", "README: nope"))))

    def test_sentence_limit(self):
        b = GOOD.replace("Serves the standardize-everything rule.", "One thing. Two things. Three things.")
        self.assertTrue(any("Alignment" in e and "sentences" in e for e in ps.check_body(b)))
        ok = GOOD.replace("Serves the standardize-everything rule.", "See README.md and e.g. the rules file v1.2 for details. Done.")
        self.assertEqual(ps.check_body(ok), [])

    def test_order(self):
        b = GOOD.replace("## Purpose", "## Zed").replace("## Alignment", "## Purpose").replace("## Zed", "## Alignment")
        self.assertTrue(any("order" in e for e in ps.check_body(b)))

    def test_extra_sections_allowed(self):
        self.assertEqual(ps.check_body(GOOD + "\n## Changelog\nNot applicable: internal\n"), [])

    def test_ui_needs_screenshots(self):
        self.assertTrue(any("Screenshots" in e for e in ps.check_body(GOOD, ["app/Home.tsx"])))
        self.assertEqual(ps.check_body(GOOD + "\nScreenshots: Not applicable: no visual change\nRecordings: Not applicable: no flow change\n", ["app/Home.tsx"]), [])

    def test_readme_rules(self):
        base, head = readme(["- 2026-12-01 old"]), readme(["- 2026-12-04 new", "- 2026-12-01 old"])
        self.assertEqual(ps.check_readme(base, head, ["src/a.py"], GOOD, []), [])
        self.assertTrue(ps.check_readme(base, base, ["src/a.py"], GOOD, []))
        self.assertEqual(ps.check_readme(base, base, ["docs/a.md", "README.md"], GOOD, []), [])
        exempt = GOOD.replace("README: updated", "README: not needed, generated export only")
        self.assertEqual(ps.check_readme(base, base, ["src/a.py"], exempt, ["no-readme"]), [])
        self.assertTrue(ps.check_readme(base, base, ["src/a.py"], exempt, []))
        self.assertTrue(ps.check_readme(base, base, ["src/a.py"], GOOD.replace("README: updated", "README: not needed, x"), ["no-readme"]))
        self.assertTrue(ps.check_readme("", "# no markers\n", ["src/a.py"], GOOD, []))

    def test_insert_idempotent_and_order(self):
        t = ps.ensure_readme_blocks("# R\n\nhello\n")
        a = ps.insert_whats_new(t, "- 2026-12-01 first")
        b = ps.insert_whats_new(a, "- 2026-12-04 second")
        self.assertEqual(ps.insert_whats_new(b, "- 2026-12-04 second"), b)
        blk = ps.block(b, ps.WN_START, ps.WN_END).splitlines()
        self.assertEqual(blk, ["- 2026-12-04 second", "- 2026-12-01 first"])
        self.assertEqual(ps.ensure_readme_blocks(b), b)

    def test_duplicate_headings_not_created(self):
        t = ps.ensure_readme_blocks("# R\n\n## Status\nold prose\n\n## What's new\nold\n")
        self.assertIn("## PR status", t)
        self.assertIn("## What's new (log)", t)

    def test_branch(self):
        self.assertEqual(ps.branch_warnings("feat/mcp-vercel-adapter"), [])
        self.assertTrue(ps.branch_warnings("staging-1204"))
        self.assertEqual(ps.branch_warnings("dependabot/npm_and_yarn/x"), [])

    def test_test_only_pr_not_ui_and_no_readme_entry(self):
        # SafeDose #874 shape: one .test.tsx file, README: not needed line, no What's new entry.
        body = GOOD.replace("README: updated", "README: not needed, internal test change with no user-visible effect")
        files = ["components/PostDoseFeedbackScreen.test.tsx"]
        self.assertEqual(ps.check_body(body, files), [])
        self.assertEqual(ps.check_readme(readme(["- 2026-12-01 x"]), readme(["- 2026-12-01 x"]), files, body, []), [])
        # Still enforced: a real UI file needs screenshots, and a test-only PR still needs the README line.
        self.assertTrue(ps.check_body(body, ["components/PostDoseFeedbackScreen.tsx"]))
        self.assertTrue(ps.check_readme("", "", files, GOOD.replace("README: updated", ""), []))
        self.assertTrue(ps.check_readme("", "", files + ["components/Foo.tsx"], body, []))

if __name__ == "__main__":
    unittest.main()
