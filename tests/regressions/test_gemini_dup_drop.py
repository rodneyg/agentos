"""Follow-up to fault injection (Nov 21 2026): queued Gemini tickets for the same goal
used to linger in ready after the oldest one launched. They now drop themselves into
superseded/ with DROPPED.md once the oldest ticket is running or finished.
Queued peers behind an oldest ticket that has not yet run are left in place (no deadlock).
"""
from _rt import Base, dispatch_harness, make_task, events_named, run
import gemini_quota as gq


def _same_goal(folder, title="vouch test gap map"):
    tid = "-".join(folder.name.split("-")[:2])
    (folder / "TASK.md").write_text(
        f"# {tid} ftest {title}\n"
        f"- Board row: {tid}\n"
        f"- Lane: gemini\n"
    )


class GeminiDupDrop(Base):
    def test_queued_peers_are_not_dropped_before_the_oldest_runs(self):
        a = make_task(self.queue / "ready", "T-991250", "vouch-test-gap-map", lane="gemini")
        b = make_task(self.queue / "ready", "T-991251", "vouch-test-gap-map", lane="gemini")
        _same_goal(a)
        _same_goal(b)
        dup_a, _ = gq.is_duplicate(self.queue, folder=a, include_next=False)
        dup_b, why_b = gq.is_duplicate(self.queue, folder=b, include_next=False)
        self.assertFalse(dup_a, "oldest queued copy must be allowed to run")
        self.assertTrue(dup_b)
        self.assertFalse(gq.winner_already_ran(why_b))
        self.assertIsNone(gq.drop_ticket(self.queue, b, why_b) if gq.winner_already_ran(why_b) else None)
        self.assertTrue(b.is_dir())
        self.assertFalse((self.queue / "superseded" / b.name).exists())

    def test_drop_after_oldest_is_finished(self):
        winner = make_task(self.home, "T-991250", "vouch-test-gap-map", lane="gemini",
                           result="STATUS: SUCCESS\n")
        _same_goal(winner)
        b = make_task(self.queue / "ready", "T-991251", "vouch-test-gap-map", lane="gemini")
        c = make_task(self.queue / "next-queue", "T-991252", "vouch-test-gap-map", lane="gemini")
        _same_goal(b)
        _same_goal(c)
        dropped = gq.drop_queued_duplicates(self.queue, winner, home=self.home)
        self.assertEqual({p.name for p in dropped}, {"T-991251-vouch-test-gap-map", "T-991252-vouch-test-gap-map"})
        self.assertFalse(b.exists())
        self.assertFalse(c.exists())
        for name in ("T-991251-vouch-test-gap-map", "T-991252-vouch-test-gap-map"):
            dest = self.queue / "superseded" / name
            self.assertTrue(dest.is_dir(), name)
            text = (dest / "DROPPED.md").read_text()
            self.assertIn("already ran", text)
            self.assertIn("duplicate gemini target", text)
        self.assertTrue(winner.is_dir(), "the running ticket itself must not be dropped")

    def test_dispatch_drops_when_winner_already_ran(self):
        winner = make_task(self.home, "T-991250", "vouch-test-gap-map", lane="gemini",
                           result="STATUS: SUCCESS\n")
        _same_goal(winner)
        b = make_task(self.queue / "ready", "T-991251", "vouch-test-gap-map", lane="gemini")
        _same_goal(b)
        mod, events, launched, _ = dispatch_harness(self.queue, self.home)
        mod.dispatch()
        self.assertEqual(launched, [], "a remaining queued dup must not launch")
        self.assertTrue(events_named(events, "dispatch-gemini-dropped"))
        self.assertFalse(b.exists())
        dest = self.queue / "superseded" / "T-991251-vouch-test-gap-map"
        self.assertTrue((dest / "DROPPED.md").is_file())
        self.assertIn("already ran", (dest / "DROPPED.md").read_text())

    def test_dispatch_drops_siblings_when_oldest_launches(self):
        a = make_task(self.queue / "ready", "T-991250", "vouch-alpha-unique", lane="gemini")
        b = make_task(self.queue / "ready", "T-991251", "vouch-alpha-unique", lane="gemini")
        _same_goal(a, title="vouch alpha unique")
        _same_goal(b, title="vouch alpha unique")
        # Skip 180s spacing so the first launch is allowed in this isolated pass.
        (self.queue / "dispatch" / "gemini-last-launch").unlink(missing_ok=True)
        mod, events, launched, _ = dispatch_harness(self.queue, self.home)
        # Preflight spacing reads gemini-last-launch; also stub spacing_ok.
        if hasattr(mod, "gemini_quota") and mod.gemini_quota is not None:
            real_space = mod.gemini_quota.spacing_ok
            mod.gemini_quota.spacing_ok = lambda *a, **k: (True, "")
        mod.dispatch()
        self.assertEqual([row[0] for row in launched], ["T-991250"], launched)
        self.assertTrue(events_named(events, "dispatch-gemini-dropped"))
        self.assertFalse(b.exists())
        dest = self.queue / "superseded" / "T-991251-vouch-alpha-unique"
        self.assertTrue((dest / "DROPPED.md").is_file())
        self.assertIn("already ran", (dest / "DROPPED.md").read_text())


if __name__ == "__main__":
    run()
