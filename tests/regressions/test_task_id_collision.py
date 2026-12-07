"""Incident: T-1323 was allocated twice (two folders, two Board rows) because the allocator did not
see every place an ID lives. Drill tasks T-9101/T-9102 in ready/ also pushed new IDs to T-9103+.
Guard: task_ids.used_task_ids scans ready/, next-queue/ and HOME task folders; allocation skips them.
"""
from _rt import Base, make_task, run
import task_ids


class TaskIdCollision(Base):
    def test_allocator_skips_ids_in_every_location(self):
        make_task(self.queue / "ready", "T-1323", "first")
        make_task(self.queue / "next-queue", "T-1324", "staged")
        make_task(self.home, "T-1325", "running")
        used = task_ids.used_task_ids(home=self.home, queue=self.queue)
        for n in (1323, 1324, 1325):
            self.assertIn(n, used)
        new = task_ids.allocate_task_ids(3, used=used, home=self.home, queue=self.queue)
        self.assertFalse({1323, 1324, 1325} & set(new))
        self.assertEqual(len(set(new)), 3)

    def test_self_test(self):
        task_ids.self_test()


if __name__ == "__main__":
    run()
