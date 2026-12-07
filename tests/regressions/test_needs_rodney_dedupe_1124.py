"""Incident Nov 24 2026 (T-15408): append_ask must not add a second open row for the same decision.

As of Nov 27, ordinary "approve sending this" partner-application asks are
classified leave_as_draft and never open a needs-Rodney row, so the original
Vercel/Supabase wording no longer reaches dedupe. This test keeps the same
duplicate rules (same URL, same question text, resolved rows, different URLs)
on asks that still ALLOW-write: founder/investor send decisions.
"""
import importlib.util
import sys
from pathlib import Path
from _rt import Base, TOOLS, run

Q1 = "Investor catch-up: approve sending the Q4 note to Acme Ventures."
C1 = "Draft is ready. Fit 5. Link: https://acme.example/partners/q4-update"
Q2 = "Investor catch-up: approve sending the quarterly note to Acme Ventures."
C2 = "Program https://acme.example/partners/q4-update/. Nothing submitted. Details https://github.com/none."


def load():
    spec = importlib.util.spec_from_file_location("nrg_dedupe_1124", TOOLS / "needs_rodney_guard.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class Dedupe(Base):
    def rows(self, g):
        return g.read_rows(self.queue)

    def test_same_url_different_wording_is_duplicate(self):
        g = load()
        first = g.append_ask(Q1, C1, task="T-13809", agent="Claude", queue=self.queue, stage=False)
        self.assertTrue(first["wrote"], first)
        second = g.append_ask(Q2, C2, task="T-15204", agent="Claude headless", queue=self.queue, stage=False)
        self.assertEqual(second.get("action"), "duplicate", second)
        self.assertFalse(second["wrote"])
        self.assertEqual(second["duplicate_of"]["task"], "T-13809")
        self.assertTrue(second["duplicate_of"]["asked_at_et"])
        self.assertEqual(len(self.rows(g)), 1)

    def test_resolved_row_does_not_block(self):
        g = load()
        g.append_ask(Q1, C1, task="T-13809", queue=self.queue, stage=False)
        rows = self.rows(g)
        rows[0]["status"] = "resolved 2026-11-24 23:00 ET by Rodney: approved"
        g._write_rows(g.tsv_path(self.queue), rows)
        again = g.append_ask(Q2, C2, task="T-15204", queue=self.queue, stage=False)
        self.assertTrue(again["wrote"], again)
        self.assertNotEqual(again.get("action"), "duplicate")
        self.assertEqual(len(self.rows(g)), 2)

    def test_different_urls_are_not_duplicates(self):
        g = load()
        g.append_ask(Q1, C1, task="T-13809", queue=self.queue, stage=False)
        other = g.append_ask(
            "Investor catch-up: approve sending the note to Birch Capital.",
            "Program https://birch.example/partners/intro. Nothing submitted. Details https://github.com/none.",
            task="T-15204", queue=self.queue, stage=False)
        self.assertTrue(other["wrote"], other)
        self.assertEqual(len(self.rows(g)), 2)

    def test_same_question_text_is_duplicate(self):
        g = load()
        g.append_ask(Q2, "Context one, with link https://acme.example/partners/q4-update.", task="T-1", queue=self.queue, stage=False)
        dup = g.append_ask("  " + Q2.upper() + " ", "Other context, with link https://acme.example/partners/q4-update.", task="T-2", queue=self.queue, stage=False)
        self.assertEqual(dup.get("action"), "duplicate", dup)

    def test_partner_approve_sending_is_leave_as_draft(self):
        # Documents the Nov 27 classify change that retired the original fixtures.
        g = load()
        got = g.classify(
            "Approve sending the free Vercel Partner application in Rodney's name, Solution or Technology.",
            "Application is submitted in his name. Fit 5. Link: https://vercel.com/partners",
        )
        self.assertEqual(got.action, "REJECT")
        self.assertEqual(got.reason, "leave_as_draft")


if __name__ == "__main__":
    run()
