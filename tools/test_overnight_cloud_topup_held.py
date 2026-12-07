#!/usr/bin/env python3
"""Cloud TOPUP items must still stage when Codex is held (COS-86 L1346: 13 cloud items dropped)."""
import datetime as dt
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import overnight_topup as ot  # noqa: E402


def test_cloud_specs_stage_when_codex_is_held():
    with tempfile.TemporaryDirectory() as td:
        q = Path(td)
        (q / "state").mkdir()
        # Force the held flag the same way a real Codex hold does, if write_flag exists;
        # otherwise patch _codex_held.
        orig = ot._codex_held
        ot._codex_held = lambda queue: True
        try:
            specs = [
                ot._spec(slug="topup-review-safedose-pr-671", title="Review SafeDose PR 671",
                         purpose="p", outcome="o", verify="v", estimate=25, keys=["k1"],
                         source="topup", extra="", category="review", lane="cloud",
                         model="m", area="SafeDose", value="B", score=3, kind="system"),
                ot._spec(slug="topup-discover-x", title="Headless discovery",
                         purpose="p", outcome="o", verify="v", estimate=20, keys=["k2"],
                         source="s", extra="", category="discovery", lane="headless",
                         model="m", area="a", value="C", score=1, kind="system"),
            ]
            logs = []
            out = ot.stage_specs(q, specs, want_minutes=10 ** 6, log=lambda *a: logs.append(a),
                                 dry_run=True, alloc_fn=lambda n: list(range(9000, 9000 + n)))
            slugs = [x.get("slug") for x in out]
            assert "topup-review-safedose-pr-671" in slugs, slugs
            assert "topup-discover-x" not in slugs, slugs
            assert any("codex-held-skip" in str(a) for a in logs), logs
        finally:
            ot._codex_held = orig


def test_codex_free_spec_treats_cloud_as_runnable():
    assert ot._codex_free_spec({"lane": "cloud", "slug": "topup-review-x"}) is True
    assert ot._codex_free_spec({"lane": "headless", "slug": "topup-discover-x"}) is False
    assert ot._codex_free_spec({"lane": "headless", "slug": "ada-outreach-send-1124"}) is True


if __name__ == "__main__":
    test_cloud_specs_stage_when_codex_is_held()
    test_codex_free_spec_treats_cloud_as_runnable()
    print("PASS 2 tests")
