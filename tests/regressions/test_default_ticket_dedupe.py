"""t1151u: a repeating alert staged 21 identical header-mismatch tickets and 10 stale-stripe tickets."""
import unittest
from _rt import Base


class DefaultTicketDedupe(Base):
    def test_same_question_different_numbers_is_one_ticket(self):
        import needs_rodney_guard as g
        q = self.queue
        (q / "ready" / "T-50001-missing-link-alert").mkdir(parents=True)
        (q / "ready" / "T-50001-missing-link-alert" / "TASK.md").write_text(
            "# T-50001\nrejected by tools/needs_rodney_guard.py (missing_link). Source task: ALERT.\n\n"
            "Original question: stale:stripe stripe snapshot is 41.4 h old\n")
        self.assertIsNotNone(g.open_default_ticket_for(q, "stale:stripe stripe snapshot is 55.2 h old", "missing_link"))
        self.assertIsNone(g.open_default_ticket_for(q, "header mismatch: missing ID", "missing_link"))
        out = g.stage_default_ticket(q, "stale:stripe stripe snapshot is 57.0 h old", "ctx", "do it", "missing_link", "ALERT")
        self.assertTrue(out and out.get("duplicate"))


if __name__ == "__main__":
    unittest.main()
