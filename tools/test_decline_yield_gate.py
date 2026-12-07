#!/usr/bin/env python3
"""PM-098 guard test: exhausted supply-decline themes stop being minted; healthy themes keep flowing."""
import datetime as dt
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import decline_yield_gate as dyg  # noqa: E402
import claude_feed as cf  # noqa: E402
import headless_guard as hg  # noqa: E402

HDR = "task_id\tkey\tattempt\tlane\tstarted\tfinished\trun_result\tverify_method\tverify_result\tstage\tcause\tfolder\trecorded\n"


def make_queue(root: Path) -> Path:
    q = root / "q"
    (q / "dispatch").mkdir(parents=True)
    (q / "ready").mkdir()
    (q / "next-queue").mkdir()
    now = dt.datetime.now().astimezone()
    rows = []
    for i in range(12):
        st = (now - dt.timedelta(hours=2, minutes=i)).isoformat(timespec="seconds")
        stage = "VERIFIED" if i == 0 else "EMPTY"
        rows.append(f"T-{900+i}\tT-{900+i}\t1\theadless\t{st}\t{st}\tRUN_OK\tscript\t{stage}\t{stage}\t\t/x/T-{900+i}-econ-decline-claude-job-discovery-20261125-r{i:02d}\t{st}\n")
    for i in range(12):
        st = (now - dt.timedelta(hours=3, minutes=i)).isoformat(timespec="seconds")
        rows.append(f"T-{950+i}\tT-{950+i}\t1\theadless\t{st}\t{st}\tRUN_OK\tscript\tPASS\tVERIFIED\t\t/x/T-{950+i}-econ-decline-claude-funding-news-careers-20261125-r{i:02d}\t{st}\n")
    # stale zeros older than the window must not count
    old = (now - dt.timedelta(hours=40)).isoformat(timespec="seconds")
    for i in range(20):
        rows.append(f"T-{990+i}\tT-{990+i}\t1\theadless\t{old}\t{old}\tRUN_OK\tscript\tEMPTY\tEMPTY\t\t/x/T-{990+i}-econ-decline-claude-lead-discovery-20261124-r{i:02d}\t{old}\n")
    (q / "dispatch" / "attempts.tsv").write_text(HDR + "".join(rows))
    return q


def main():
    with tempfile.TemporaryDirectory() as tmp:
        q = make_queue(Path(tmp))
        keys = [k for k, _t, _g in cf.DECLINE_THEMES]
        zero = dyg.zero_yield_keys(q, keys)
        assert zero == {"job-discovery"}, zero
        assert dyg.gated("qualifying-job-discovery", zero)
        assert not dyg.gated("funding-news-careers", zero)
        # claude_feed: gated theme is not minted, others still are
        items = cf._supply_decline_catalog(set(), 600, queue=q)
        slugs = [i["slug"] for i in items]
        assert slugs and not any("-job-discovery-" in s for s in slugs), slugs
        assert any("funding-news-careers" in s for s in slugs), slugs
        # without a queue (legacy callers/tests) nothing is gated
        legacy = cf._supply_decline_catalog(set(), 600)
        assert any("-job-discovery-" in i["slug"] for i in legacy)
        # headless_guard: the qualifying-job-discovery template is dropped, others kept
        snap = dict(live=0, cap=16, free=16, eligible=0, deficit=12, gap=True)
        home = Path(tmp) / "home"
        home.mkdir()
        cands = hg._supply_decline_candidates(q, {"by_slug": {}}, snap, want=12, home=home)
        kinds = {c["decline_kind"] for c in cands}
        assert cands and "qualifying-job-discovery" not in kinds, kinds
        assert "funding-news-careers" in kinds, kinds
        # kill switch
        import os
        os.environ["DECLINE_YIELD_GATE"] = "0"
        assert dyg.zero_yield_keys(q, keys) == set()
        del os.environ["DECLINE_YIELD_GATE"]
        # never gate more than half the themes
        many = dyg.zero_yield_keys(q, ["job-discovery", "funding-news-careers"], max_ok_rate=1.0)
        assert len(many) <= 1, many

        # t1760u: econ-scout empty slices are gated after 2 terminal attempts
        now = dt.datetime.now().astimezone()
        scout_rows = []
        for i in range(3):
            st = (now - dt.timedelta(hours=1, minutes=i)).isoformat(timespec="seconds")
            scout_rows.append(
                f"T-{800+i}\tT-{800+i}\t1\theadless\t{st}\t{st}\tRUN_OK\tscript\tEMPTY\tEMPTY\t\t"
                f"/x/T-{800+i}-econ-scout-jobicy-fractional-consult-leads-slice-20261130-s{i:02d}\t{st}\n"
            )
        # a healthy scout theme still mints
        for i in range(3):
            st = (now - dt.timedelta(hours=1, minutes=10+i)).isoformat(timespec="seconds")
            scout_rows.append(
                f"T-{810+i}\tT-{810+i}\t1\theadless\t{st}\t{st}\tRUN_OK\tscript\tPASS\tVERIFIED\t\t"
                f"/x/T-{810+i}-econ-scout-ask-hn-buyer-consult-leads-slice-20261130-s{i:02d}\t{st}\n"
            )
        att = q / "dispatch" / "attempts.tsv"
        att.write_text(att.read_text() + "".join(scout_rows))
        themes = [k for k, _t in cf.GENERATOR_THEMES]
        szero = dyg.scout_zero_yield_keys(q, themes)
        assert "jobicy-fractional" in szero, szero
        assert "ask-hn-buyer" not in szero, szero
        minted = cf.mint_slices(set(), 600, queue=q)
        slugs = [i["slug"] for i in minted]
        assert slugs, slugs
        assert not any("jobicy-fractional" in s for s in slugs), slugs
        assert any("ask-hn-buyer" in s for s in slugs), slugs
    print("test_decline_yield_gate: OK")


if __name__ == "__main__":
    main()
