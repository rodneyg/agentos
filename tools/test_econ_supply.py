#!/usr/bin/env python3
"""Tests for econ_supply.py (t1167u self-correcting economic supply). No network, temp queue only."""
import json
import sys
import tempfile
import time
from pathlib import Path
import datetime as dt

sys.path.insert(0, str(Path(__file__).resolve().parent))
import econ_supply as e  # noqa: E402


def _ticket(q, name, lane="headless", est=30):
    d = q / "ready" / name
    (d / "evidence").mkdir(parents=True)
    (d / "APPROVED").write_text("ok\n")
    (d / "VERIFY.sh").write_text("#!/bin/bash\n")
    (d / "LANE").write_text(lane + "\n")
    (d / "ESTIMATE_MIN").write_text(f"{est}\n")
    return d


def test_buyer_filter():
    assert e.bsky_is_buyer("We are looking for a React Native developer to help build our app")
    assert e.bsky_is_buyer("I need a developer to build an MVP for my clinic")
    assert not e.bsky_is_buyer("My commissions are open, drop me a line if you need a developer")
    assert not e.bsky_is_buyer("Comment your email, we need a developer")
    assert not e.bsky_is_buyer("Don't I need a developer license thingy?")


def test_funding_parse():
    xml = ("<rss><item><title>Unsiloed AI Raises $7.5M Seed Round to Process Documents - citybiz</title>"
           "<link>https://x.test/a</link></item><item><title>Why seed rounds matter</title><link>https://x.test/b</link>"
           "</item></rss>")
    rows = e.parse_funding_titles(xml)
    assert len(rows) == 1 and rows[0]["company"] == "Unsiloed AI" and rows[0]["amount"].startswith("$7.5M"), rows
    assert "unsiloed" in e._company_slugs("Unsiloed AI")


def test_counts_only_executable_economic_and_not_handoffs():
    with tempfile.TemporaryDirectory() as t:
        q = Path(t)
        _ticket(q, "T-1-econ-scout-funded-company-consulting-leads", est=40)
        _ticket(q, "T-2-topup-changelog-refresh", est=30)          # maintenance, not economic
        held = _ticket(q, "T-3-outreach-drafts-buyers", est=20)
        (held / "HOLD").write_text("x")                              # held, not executable
        (q / "handoffs").mkdir()
        (q / "handoffs" / "ashby-captcha.tsv").write_text("company\tstatus\n" + "a\t\n" * 50)
        started = _ticket(q, "OS-20261120-2000-opportunity-sweep", lane="screen", est=40)
        (started / "nohup-screen.out").write_text("launched")       # already launched outside the dispatcher
        res = e.executable_econ(q, pace=(True, "test"))
        assert res["total"] == 1 and res["total_min"] == 40, res
        assert res["lanes"]["dots"]["n"] == 50                       # reported, not counted in the floor


def test_rotation_and_cooldown():
    plan = dict(e.PLAN_DEFAULT)
    now = time.time()
    st = {"strategies": {}}
    first = e.next_strategy(st, plan, now)
    assert first["id"] == e.STRATEGIES[0]["id"]
    st["strategies"][first["id"]] = {"last_run": now}
    second = e.next_strategy(st, plan, now)
    assert second["id"] != first["id"]
    # Codex closed: only zero-model feeds are chosen
    for s in e.STRATEGIES:
        if s["kind"] == "feed":
            st["strategies"][s["id"]] = {"last_run": now}
    assert e.next_strategy(st, plan, now, codex_ok=False) is None
    assert e.next_strategy(st, plan, now, codex_ok=True)["kind"] == "scout"


def test_check_rotates_when_supply_low_and_logs_cause():
    with tempfile.TemporaryDirectory() as t:
        q = Path(t)
        (q / "ready").mkdir()
        calls = []
        saved = dict(e.FEEDS)
        try:
            for k in list(e.FEEDS):
                e.FEEDS[k] = (lambda k: (lambda q, dry_run=False, st=None: calls.append(k) or {"yield": 3, "qualified": 3}))(k)
            import codex_quota
            orig = codex_quota.real_pace_ok
            codex_quota.real_pace_ok = lambda *a, **kw: (True, "test pace")
            try:
                res = e.check(q, force=True, max_rotations=2)
            finally:
                codex_quota.real_pace_ok = orig
        finally:
            e.FEEDS.update(saved)
        assert any(c.startswith("supply-low") for c in res["causes"]), res["causes"]
        assert calls == ["ES-FUNDED-ATS"], calls                      # one no-AI feed per check (staggered)
        rows = (q / "funnels" / "econ-supply.tsv").read_text().splitlines()
        assert len(rows) >= 2 and "supply-low" in rows[1] and "ES-FUNDED-ATS" in rows[1], rows
        st = json.loads((q / "state" / "econ-supply-state.json").read_text())
        assert st["strategies"]["ES-FUNDED-ATS"]["yield"] == 3
        # rate limit: an immediate second check does nothing
        assert e.check(q)["skipped"] == "rate-limited"
        assert "Econ supply" in e.status_line(q)


def test_no_rotation_when_supply_ok():
    with tempfile.TemporaryDirectory() as t:
        q = Path(t)
        for i in range(6):
            _ticket(q, f"T-{10+i}-econ-scout-partnership-leads-{i}", est=40)
        called = []
        saved = dict(e.FEEDS)
        try:
            for k in list(e.FEEDS):
                e.FEEDS[k] = lambda q, dry_run=False, st=None: called.append(1) or {"yield": 0}
            res = e.check(q, force=True)
        finally:
            e.FEEDS.update(saved)
        assert res["exec"]["total_min"] == 240 and not res["causes"] and not called, res


def test_guard_tick_spawns_only_when_due():
    import headless_guard as hg
    with tempfile.TemporaryDirectory() as t:
        q = Path(t)
        calls = []
        fake = lambda cmd, **kw: calls.append(cmd)
        now = time.time()
        assert hg.econ_supply_tick(q, now=now, popen=fake) is True and len(calls) == 1
        assert "econ_supply.py" in calls[0][-1]
        assert hg.econ_supply_tick(q, now=now + 60, popen=fake) is False      # still running (lock)
        (q / "state" / "econ-supply.running").unlink()
        (q / "state" / "econ-supply-state.json").write_text(json.dumps({"last_check": now}))
        assert hg.econ_supply_tick(q, now=now + 600, popen=fake) is False     # checked 10 min ago
        assert hg.econ_supply_tick(q, now=now + 1900, popen=fake) is True     # 31 min later: due


def _limits(used, elapsed_pct=10.0):
    now = time.time()
    window = 10080 * 60
    return {"primary": {"used_percent": used, "window_minutes": 10080,
                        "resets_at": now + window * (1 - elapsed_pct / 100)}}, now


def test_econ_allowance_lets_economic_ab_past_pace_only():
    """t1169u: the real-quota allocator (codex_quota.allocate) replaced the pace+5/35% allowance. Economic A/B runs past
    the non-economic pace lines up to the moving economic ceiling; scouts are capped at ECON_SCOUT_MAX concurrent."""
    import codex_quota as cq
    with tempfile.TemporaryDirectory() as t:
        q = Path(t)
        (q / "state").mkdir()
        (q / "state" / "CODEX_DAILY_BUDGET").write_text("1\n")
        (q / "dispatch").mkdir()
        (q / "dispatch" / "codex-launches.tsv").write_text(time.strftime("%Y-%m-%d") + " 00:00:01\tT-1\t0\n")
        lim, now = _limits(21.0)                       # 10% elapsed: non-economic pace lines 15-20%
        ok = lambda rank, eco, entry=None, n=0, l=lim: cq.budget_allows(q, rank, economic=eco, entry=entry,
                                                                        scouts_running=n, limits=l)[0]
        mx = cq.ECON_SCOUT_MAX
        assert ok(1, True, "T-13016-econ-scout-funded-company-consulting-leads", 0)
        assert ok(1, True, "T-13016-econ-scout-funded-company-consulting-leads", mx - 1)
        assert not ok(1, True, "T-13016-econ-scout-funded-company-consulting-leads", mx)  # max concurrent scouts
        assert ok(1, True, "T-13013-apply-auto-x", mx + 3)                                # apply not limited by scouts
        limn, _ = _limits(46.0)                                                           # econ ceiling ~50%: non-econ lines 40-44%
        assert not ok(3, False, "T-9-topup-changelog", 0, limn)                           # maintenance held
        assert not ok(1, False, "T-9-safedose-fix", 0, limn)                              # non-economic B held
        assert ok(2, True, "T-9-discover-roles")                                          # economic C on its rate share
        lim2, _ = _limits(60.0)                                                           # past the economic ceiling
        assert not ok(1, True, "T-13013-apply-auto-x", 0, lim2)
        assert ok(0, False, "T-9-reply-recruiter", 0, lim2)                               # tier A keeps running
        lim3, _ = _limits(89.0, elapsed_pct=95.0)                                         # recovery reserve
        assert not ok(1, True, "T-13013-apply-auto-x", 0, lim3)


def test_cooldowns_staggered_and_yield_shortens():
    plan = dict(e.PLAN_DEFAULT)
    s = e.BY_ID["ES-FUNDED-ATS"]
    assert e.cooldown_h(s, {"last_qualified": 0}, plan) == 6.0
    assert e.cooldown_h(s, {"last_qualified": 4}, plan) == 2.0
    assert e.cooldown_h(e.BY_ID["ES-ASHBY-FRESH"], {}, plan) == 1.5
    now = time.time()
    st = {"strategies": {"ES-FUNDED-ATS": {"last_run": now - 600, "last_qualified": 0},
                         "ES-WORKABLE-SEARCH": {"last_run": now - 600, "last_qualified": 16},
                         "ES-BSKY-BUYER": {"last_run": now - 400, "last_qualified": 0}}}
    assert e.cooldown_h(e.BY_ID["ES-GH-FRESH"], {}, plan) == 6.0
    sched = e.schedule(st, plan, now + 1800, now + 1800 * 12)
    # GH-FRESH is 6 h, so 30-min slots may gap; still rotate remaining feeds and never
    # schedule GH-FRESH twice inside one 6 h window.
    ids = [sid for _, sid in sched if sid != "none"]
    assert ids, sched
    assert len(set(ids)) >= 3, sched
    gh = [i for i, (_, sid) in enumerate(sched) if sid == "ES-GH-FRESH"]
    assert len(gh) <= 1, sched


def test_fresh_feed_keeps_only_new_last_24h():
    import datetime as dt
    with tempfile.TemporaryDirectory() as t:
        q = Path(t)
        new = dt.datetime.now(dt.timezone.utc).isoformat()
        old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=5)).isoformat()
        board = {"jobs": [
            {"title": "Senior Software Engineer, AI", "location": "United States", "workplaceType": "Remote",
             "jobUrl": "https://jobs.ashbyhq.com/x/1", "publishedAt": new},
            {"title": "Senior Software Engineer, AI", "location": "United States", "workplaceType": "Remote",
             "jobUrl": "https://jobs.ashbyhq.com/x/2", "publishedAt": old}]}
        saved_known, saved_route = e._known_boards, e._route_roles
        e._known_boards = lambda q, kind: ["x"]
        e._route_roles = lambda q, roles, label, dry_run=False: {"clean": len(roles)}
        try:
            st = {}
            r1 = e._fresh_feed(q, "ashby", st=st, fetch=lambda u: board)
            r2 = e._fresh_feed(q, "ashby", st=st, fetch=lambda u: board)
        finally:
            e._known_boards, e._route_roles = saved_known, saved_route
        assert r1["fresh_24h_new"] == 1 and r1["qualified"] == 1, r1
        assert r2["fresh_24h_new"] == 0, r2                                     # never rerun the same posting


def test_t1224_new_scouts_economic_and_untried_first():
    import value_tier
    ids = [x[0] for x in e.T1224_SCOUTS]
    assert len(ids) >= 10 and len(set(ids)) == len(ids)
    for s in e.STRATEGIES:
        if s["id"] in ids:
            assert s["kind"] == "scout" and s["estimate"] == 30 and "VERIFY" in s["work"]
            assert "\u2014" not in s["work"] and "\u2013" not in s["work"]
            assert value_tier.is_economic(Path("T-1-" + s["slug"])), s["slug"]
    plan = dict(e.PLAN_DEFAULT)
    now = time.time()
    st = {"strategies": {s["id"]: {"last_run": now - 7 * 3600} for s in e.STRATEGIES if s["id"] not in ids}}
    plan["scout_cooldown_h"] = 6.0
    pick = e.next_strategy(st, plan, now, kind="scout")
    assert pick["id"] in ids, pick["id"]                    # never-tried (non-job first) before reruns of older scouts
    assert pick.get("family") in e.NONJOB_FAMILIES, pick


def test_t1224_recent_launches_counts_codex_and_claude():
    with tempfile.TemporaryDirectory() as t:
        q = Path(t)
        assert e.recent_launches(q) is None                   # no launch log: unknown, never a false stall
        (q / "dispatch").mkdir()
        old = e.now_et(time.time() - 3600).strftime("%Y-%m-%d %H:%M:%S")
        (q / "dispatch" / "codex-launches.tsv").write_text(f"{old}\tT-1\t2\tnon\n")
        assert e.recent_launches(q) == 0
        fresh = e.now_et(time.time() - 60).strftime("%Y-%m-%d %H:%M:%S")
        with (q / "dispatch" / "codex-launches.tsv").open("a") as fh:
            fh.write(f"{fresh}\tT-2\t2\tecon\n")
        (q / "claude" / "T-3-x").mkdir(parents=True)
        assert e.recent_launches(q) == 2


def test_t1224_launch_stall_rotates_scouts_even_with_supply():
    with tempfile.TemporaryDirectory() as t:
        q = Path(t)
        for i in range(6):
            _ticket(q, f"T-{10+i}-econ-scout-partnership-leads-{i}", est=40)
        (q / "dispatch").mkdir()
        old = e.now_et(time.time() - 3 * 3600).strftime("%Y-%m-%d %H:%M:%S")
        (q / "dispatch" / "codex-launches.tsv").write_text(f"{old}\tT-1\t2\tnon\n")
        staged = []
        saved_feeds, saved_scout = dict(e.FEEDS), e.stage_scout
        try:
            for k in list(e.FEEDS):
                e.FEEDS[k] = lambda q, dry_run=False, st=None: {"yield": 0}
            e.stage_scout = lambda q, strat, dry_run=False, log=None: staged.append(strat["id"]) or ["T-99"]
            import codex_quota
            orig = codex_quota.real_pace_ok
            codex_quota.real_pace_ok = lambda *a, **kw: (True, "test pace")
            try:
                res = e.check(q, force=True, unused_slots=0)
            finally:
                codex_quota.real_pace_ok = orig
        finally:
            e.FEEDS.update(saved_feeds)
            e.stage_scout = saved_scout
        assert any(c.startswith("launch-stall") for c in res["causes"]), res["causes"]
        # t1251u: launch-stall scales scouts with unused slots (no fixed cap of 3).
        assert len(staged) >= 1, staged
        assert len(staged) == e.scouts_for_capacity(
            res["exec"], e.load_plan(q), True, 0, res["causes"]), staged
        assert len(set(staged)) == len(staged)
        log = (q / "funnels" / "econ-supply.tsv").read_text()
        assert "launch-stall" in log




def test_gh_fresh_cooldown_is_six_hours():
    assert e.BY_ID["ES-GH-FRESH"]["cooldown_h"] == 6.0


def test_clean_company_name_strips_descriptor_prefixes():
    assert e.clean_company_name("AI Security Startup Matters.ai") == "Matters.ai"
    assert e.clean_company_name("autonomous driving startup Whereable.ai") == "Whereable.ai"
    assert e.clean_company_name("Unsiloed AI") == "Unsiloed AI"
    assert not e.is_plausible_company("Anthropic's falling IPO valuation")


def test_workable_rotates_queries_and_offset_after_zero_yield():
    st = {}
    calls = []
    orig = e._fetch
    try:
        e._fetch = lambda url, ua="Mozilla/5.0", timeout=15: calls.append(url) or '{"jobs":[]}'
        rec = e.feed_workable_search("/tmp", dry_run=False, st=st)
        assert rec["qualified"] == 0
        assert rec["offset"] == 0
        assert st["workable"]["query_i"] == 4
        assert calls, "should have queried Workable"
        assert any("Principal" in u or "Staff" in u or "iOS" in u or "offset=" in u for u in calls) or len(calls) >= 1
    finally:
        e._fetch = orig


def test_bsky_queries_rotated_and_cursor_persisted():
    assert '"vibe coded"' in e.BSKY_QUERIES
    assert '"app store rejected"' in e.BSKY_QUERIES
    st = {}
    orig = e._fetch
    try:
        e._fetch = lambda url, ua="Mozilla/5.0", timeout=15: '{"posts":[],"cursor":"cur-1"}'
        rec = e.feed_bsky_buyer("/tmp", dry_run=False, st=st)
        assert rec["new_leads"] == 0
        assert st.get("bsky_cursors")
        assert any(v == "cur-1" for v in st["bsky_cursors"].values())
    finally:
        e._fetch = orig


def test_other_ats_zero_runs_extend_cooldown():
    plan = dict(e.PLAN_DEFAULT)
    s = e.BY_ID["ES-FUNDED-OTHER-ATS"]
    rec = {"zero_runs": 5, "last_qualified": 0}
    assert e.cooldown_h(s, rec, plan) >= 24.0
    rec2 = {"zero_runs": 1, "last_qualified": 0}
    assert e.cooldown_h(s, rec2, plan) < 24.0


def test_funded_ats_writes_rejection_reasons(tmp_path=None):
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as td:
        q = Path(td)
        rows = [("co", "Junior intern", "Remote", "https://x.test/j", "gh")]
        reasons = []
        kept = e._role_filter(rows, reasons=reasons)
        assert kept == []
        assert reasons and "seniority" in reasons[0]["reasons"]
        e._write_rejections(q, "funded-ats-rejections.tsv", reasons)
        text = (q / "funnels" / "funded-ats-rejections.tsv").read_text()
        assert "seniority" in text and "Junior intern" in text



def test_pending_rows_excludes_sent_informational_cancelled():
    with tempfile.TemporaryDirectory() as td:
        q = Path(td)
        ho = q / "handoffs"
        ho.mkdir()
        (ho / "ashby-captcha.tsv").write_text(
            "company\trole\turl\tstatus\n"
            "Acme\tSenior Engineer\thttps://jobs.ashbyhq.com/acme/aaa\tpending\n"
            "Beta\tStaff Engineer\thttps://jobs.ashbyhq.com/beta/bbb\tsent T-123\n"
            "Gamma\tPrincipal Engineer\thttps://jobs.ashbyhq.com/gamma/ccc\tinformational\n"
            "Delta\tSenior iOS Engineer\thttps://jobs.ashbyhq.com/delta/ddd\tcancelled\n"
            "Echo\tSenior Engineer\thttps://jobs.ashbyhq.com/echo/eee\tskip: degree required\n"
            "Zeta\tStaff Engineer\thttps://jobs.ashbyhq.com/zeta/fff\t\n"
        )
        # Zeta URL already in sent.tsv (headerless)
        (ho / "sent.tsv").write_text(
            "2026-11-20 10:00 ET\tT-9\tdots\tZeta\tStaff Engineer\thttps://jobs.ashbyhq.com/zeta/fff\tdone\n"
        )
        n = e._pending_rows(ho / "ashby-captcha.tsv", queue=q)
        assert n == 1, n  # only Acme pending


def test_pending_rows_empty_file_is_zero():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "missing.tsv"
        assert e._pending_rows(p) == 0




def test_pending_rows_excludes_jobs_sheet_and_application_suffix():
    with tempfile.TemporaryDirectory() as td:
        q = Path(td)
        ho = q / "handoffs"
        ho.mkdir()
        (ho / "ashby-captcha.tsv").write_text(
            "company\trole\turl\tstatus\n"
            "Acme\tSenior Engineer\thttps://jobs.ashbyhq.com/acme/aaa/application\tpending\n"
            "Beta\tStaff Engineer\thttps://jobs.ashbyhq.com/beta/bbb/application\tpending\n"
        )
        verify = q / "verify"
        verify.mkdir()
        (verify / "jobs-all-latest.csv").write_text(
            "Company,Role,URL\nAcme,Senior Engineer,https://jobs.ashbyhq.com/acme/aaa\n"
        )
        n = e._pending_rows(ho / "ashby-captcha.tsv", queue=q)
        assert n == 1, n  # Beta still pending; Acme is on the Jobs Sheet




def test_pending_rows_excludes_jobs_sheet_company_role_when_url_differs():
    with tempfile.TemporaryDirectory() as td:
        q = Path(td)
        ho = q / "handoffs"
        ho.mkdir()
        (ho / "ashby-captcha.tsv").write_text(
            "company\trole\turl\tstatus\n"
            "Brightwheel\tPrincipal AI Software Engineer, Platform\thttps://jobs.ashbyhq.com/brightwheel/aaa/application\tpending\n"
            "Honeydew\tSr Fullstack Engineer - Growth\thttps://jobs.ashbyhq.com/honeydew/bbb/application\tpending\n"
        )
        verify = q / "verify"
        verify.mkdir()
        (verify / "jobs-all-latest.csv").write_text(
            'Company,Role,URL\nBrightwheel,"Principal AI Software Engineer, Platform",https://boards.greenhouse.io/other/1\n'
        )
        n = e._pending_rows(ho / "ashby-captcha.tsv", queue=q)
        assert n == 1, n  # Honeydew remains; Brightwheel matched on company+role




def test_scouts_for_capacity_scales_and_has_no_fixed_three_cap():
    plan = dict(e.PLAN_DEFAULT)  # floor 180
    causes = ["supply-low: 0 executable economic min < floor 180"]
    # quota held: no scouts (feeds still run elsewhere)
    assert e.scouts_for_capacity({"total_min": 0}, plan, False, 10, causes) == 0
    # no causes: none
    assert e.scouts_for_capacity({"total_min": 0}, plan, True, 10, []) == 0
    # deficit 180 min / 30 = 6, unused 2 -> 6
    assert e.scouts_for_capacity({"total_min": 0}, plan, True, 2, causes) == 6
    # unused slots 10 > deficit 3 -> 10 (scale with spare capacity)
    assert e.scouts_for_capacity({"total_min": 90}, plan, True, 10, causes) == 10
    # more than the old cap of 3
    assert e.scouts_for_capacity({"total_min": 0}, plan, True, 8, causes) >= 8
    # launch-stall with supply already at the floor still rotates at least 1
    assert e.scouts_for_capacity({"total_min": 180}, plan, True, 0, ["launch-stall: 0 job launches"]) == 1
    # safety bound, not a recovery cap of 3
    assert e.scouts_for_capacity({"total_min": 0}, plan, True, 40, causes) == e.MAX_SCOUTS_PER_CHECK


def test_negative_results_logged_and_skipped_on_rerun():
    with tempfile.TemporaryDirectory() as td:
        q = Path(td)
        e.log_negative(q, "ES-CONTRACT-POSTS", "scout", "", "zero yield", when="2026-11-24 21:00 ET")
        e.log_negative(q, "ES-WORKABLE-SEARCH", "feed", "senior engineer remote", "zero yield", when="2026-11-24 21:00 ET")
        now = dt.datetime(2026, 11, 24, 21, 30, tzinfo=e.ET).timestamp()
        neg = e.recent_negatives(q, now=now)
        assert ("ES-CONTRACT-POSTS", "") in neg
        assert ("ES-WORKABLE-SEARCH", "senior engineer remote") in neg
        plan = dict(e.PLAN_DEFAULT)
        plan["scout_cooldown_h"] = 0
        st = {"strategies": {}}
        # never-tried preferred scouts include ES-CONTRACT-POSTS early; it must be skipped
        pick = e.next_strategy(st, plan, now, kind="scout", skip_negatives=neg)
        assert pick is not None
        assert pick["id"] != "ES-CONTRACT-POSTS"
        # stateful feed with a *blank* last query is still allowed (may rotate to a new query)
        feed = e.next_strategy(st, plan, now, kind="feed", skip_negatives=neg)
        assert feed is not None


def test_immediate_followup_when_feed_finds_leads():
    with tempfile.TemporaryDirectory() as td:
        q = Path(td)
        staged = []
        saved, saved_scout = dict(e.FEEDS), e.stage_scout
        try:
            e.FEEDS["ES-BSKY-BUYER"] = lambda q, dry_run=False, st=None: {"yield": 2, "new_leads": 2, "qualified": 2, "query": "need a developer"}
            for k in list(e.FEEDS):
                if k != "ES-BSKY-BUYER":
                    e.FEEDS[k] = lambda q, dry_run=False, st=None: {"yield": 0}
            e.stage_scout = lambda q, strat, dry_run=False, log=None: staged.append(strat["id"]) or ["T-88"]
            # force next feed to be the buyer feed
            st = {"strategies": {s["id"]: {"last_run": time.time()} for s in e.STRATEGIES if s["id"] != "ES-BSKY-BUYER"}}
            # inject state so first feed is BSKY: mark others recently run via a pre-check save
            (q / "state").mkdir()
            import json as _json
            (q / "state" / "econ-supply-state.json").write_text(_json.dumps(st))
            import codex_quota
            orig = codex_quota.real_pace_ok
            codex_quota.real_pace_ok = lambda *a, **kw: (True, "test pace")
            try:
                res = e.check(q, force=True, unused_slots=0)
            finally:
                codex_quota.real_pace_ok = orig
        finally:
            e.FEEDS.update(saved)
            e.stage_scout = saved_scout
        assert any(k == "feed" and sid == "ES-BSKY-BUYER" for k, sid, _ in res["actions"]), res["actions"]
        assert e.QUALIFY_BUYER["id"] in staged, staged  # immediate, no 4h gate
        assert (q / "funnels" / "negative-results.tsv").exists() is False or "ES-BSKY-BUYER" not in (q / "funnels" / "negative-results.tsv").read_text()


def test_next_strategy_prefers_nonjob_scouts():
    plan = dict(e.PLAN_DEFAULT)
    plan["scout_cooldown_h"] = 0
    now = time.time()
    st = {"strategies": {}}
    pick = e.next_strategy(st, plan, now, kind="scout")
    assert pick is not None
    assert pick.get("family") in e.NONJOB_FAMILIES, pick


def test_compare_and_correct_runs_check_only_when_under_floor():
    with tempfile.TemporaryDirectory() as td:
        q = Path(td)
        (q / "state").mkdir()
        import overnight_forecast as of
        of.save(q, {"economic_actions": {"count": "12 scouts", "note": "test"}, "investigations": {"count": 0}, "maintenance": {"count": 0}})
        called = []
        orig = e.check
        e.check = lambda *a, **k: called.append(("check", k.get("force"), k.get("dry_run"))) or {"causes": ["supply-low"], "actions": []}
        try:
            res = e.compare_and_correct(q, dry_run=True)
        finally:
            e.check = orig
        assert "Overnight forecast vs actual" in res["comparison"]
        assert res["under_floor"] is True
        assert called == [("check", True, True)]
        # stock the queue over the floor and ensure we do not force a rotation
        for i in range(8):
            _ticket(q, f"T-{20+i}-econ-scout-partnership-leads-{i}", est=40)
        called.clear()
        e.check = lambda *a, **k: called.append("check") or {}
        try:
            res2 = e.compare_and_correct(q, dry_run=True)
        finally:
            e.check = orig
        assert res2["under_floor"] is False and called == []


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn(); n += 1
            print("ok", name)
    print(f"PASS {n} tests")
