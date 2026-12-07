"""t1151u: held tickets (waiting on Rodney) must not count as Instinct/Dots work waiting."""
import unittest
from _rt import Base


class HeldNotWaiting(Base):
    def test_held_instinct_tickets_not_pending(self):
        import capacity_guardian as cg
        h = self.queue / "held" / "T-10716-linkedin-inbox-sweep-instinct"
        h.mkdir(parents=True)
        (h / "TASK.md").write_text("# T-10716\n")
        (h / "OWNER").write_text("instinct\n")
        snap = cg.snapshot(self.queue)
        self.assertEqual(snap["lanes"]["instinct"]["eligible"], 0)


if __name__ == "__main__":
    unittest.main()
