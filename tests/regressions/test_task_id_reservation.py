"""Incident: Nov 20-21 overnight. task_ids.allocate_task_ids scanned used IDs but did not
reserve them, so the generator and stagers could be handed the same T- id before either
folder existed.
Fix: allocate_task_ids reserves IDs atomically under dispatch/task-ids.lock.
"""
from _rt import Base, run
import task_ids


class TaskIdReservation(Base):
    def test_two_allocations_without_folders_do_not_collide(self):
        first = task_ids.allocate_task_ids(3, home=self.home, queue=self.queue)
        second = task_ids.allocate_task_ids(3, home=self.home, queue=self.queue)
        self.assertEqual(len(first), 3)
        self.assertEqual(len(set(first) & set(second)), 0, (first, second))
        reserved = task_ids.load_reserved_ids(self.queue)
        for n in first + second:
            self.assertIn(n, reserved)

    def test_reserved_ids_are_skipped_even_when_used_is_passed(self):
        taken = task_ids.allocate_task_ids(2, home=self.home, queue=self.queue)
        more = task_ids.allocate_task_ids(2, used=set(), home=self.home, queue=self.queue)
        self.assertEqual(len(set(taken) & set(more)), 0, (taken, more))

    def test_memory_only_allocate_still_works(self):
        ids = task_ids.allocate_task_ids(2, used={10, 11}, floor=1, reserve=False)
        self.assertEqual(ids, [12, 13])


if __name__ == "__main__":
    run()
