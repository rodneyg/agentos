"""Path guard for exploration state and explicitly supplied test temp roots."""
from pathlib import Path

class IsolationError(PermissionError):
    pass


def assert_write_path(path, exploration_root, test_temp_roots=()):
    target = Path(path).resolve()
    roots = [Path(exploration_root).resolve(), *(Path(p).resolve() for p in test_temp_roots)]
    if not any(target == root or root in target.parents for root in roots):
        raise IsolationError("write rejected outside exploration and test temp roots")
    return target
