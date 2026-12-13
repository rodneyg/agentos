#!/usr/bin/env python3
"""Ranked, budget-capped bank of real 20-60 min work. No filler, no sends, no deletes.

Used by work_feeder (4 min) and no_idle (after 10 min of idle). Dec 6 2026 RCA F1.
"""
from __future__ import annotations
import csv, datetime as dt, json, os, sys, time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
QUEUE = Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")
BANK_REL = "playbooks/work-bank.tsv"
STATE_REL = "state/work-bank-state.json"
ET = dt.timezone(dt.timedelta(hours=-5))
# Daily token/review budget: at most 12 hours of estimates per calendar day, 4 tickets per pull.
DAY_BUDGET_MIN = 12 * 60
# Dec 6 2026 regress RCA: one shared 12 h budget (680 of 720 min spent by 11:38 AM ET) plus 8-18 h per-row cooldowns made
# every later pull return []. Budgets are now per lane so the Codex Cloud lane (its own quota) is not starved by
# headless and Gemini spend. Raise or lower here; every value is minutes of estimated work per ET day.
LANE_DAY_BUDGET_MIN = {"cloud": 24 * 60, "headless": 12 * 60, "gemini": 12 * 60, "claude": 12 * 60}
LANES = ("cloud", "headless", "gemini", "claude")
# Dec 7 2026 intake (Rodney t2440u): rows whose kind ends in "-rotate" are standing source sweeps (fresh leads, fresh X
# posts, bounty issues). They are the generator of last resort when a lane is idle with 0 eligible work: no same-goal
# next-day lock, a ROTATE_COOLDOWN_MIN repeat timer, and dedupe on returned URLs (state/research-seen-urls.tsv).
ROTATE_COOLDOWN_MIN = 45
SEEN_URLS_REL = "state/research-seen-urls.tsv"
# New-PR rows on these non-store repos stop while 3+ PRs are already open there (no draft-PR spam).
GUARDED_REPOS = {"rodneyg/rodney-gainous-site", "rodneyg/rodneybot"}
GUARDED_OPEN_PR_MAX = 3
PULL_MAX = 4
# Dec 6 2026 t2424u unstall: every_hours (8-18 h) was a fixed per-row repeat timer, so once all 30 cloud rows were pulled
# by 3:56 PM the lane sat idle until 11:29 PM and Gemini until 7:31 PM with quota and budget left. Cooldowns are now minutes:
# a row is re-pullable 15 min after its last run finished OK; after N consecutive failed runs it waits min(15, 2**N) min
# (2, 4, 8, 15); a row whose last pull has no finished attempt yet is in flight and not re-pulled (max 3 h, then freed).
# Per row only, so one bad row never locks a lane. The per-lane daily minute budget still caps total spend.
MAX_COOLDOWN_MIN = 15
OK_COOLDOWN_MIN = 15
INFLIGHT_MAX_S = 3 * 3600
_TERMINAL_OK = {"PASS", "PR_OPEN_UNVERIFIED", "VERIFIED"}
_TERMINAL_FAIL = {"FAIL"}


def _attempts_by_key(q: Path) -> dict:
    """{bank key: [(finished_epoch, verify_result, run_result, cause), ...]} oldest first, from dispatch/attempts.tsv."""
    import re
    out: dict = {}
    path = Path(q) / "dispatch" / "attempts.tsv"
    lines = _attempt_lines(path, 4000)
    rx = re.compile(r"^T-\d+-bank-(.+?)-\d{8}(?:-\d{4})?$")
    for ln in lines:
        f = ln.split("\t")
        if len(f) < 12:
            continue
        m = rx.match(Path(f[11]).name)
        if not m:
            continue
        try:
            fin = dt.datetime.fromisoformat(f[5]).timestamp()
        except ValueError:
            continue
        out.setdefault(m.group(1), []).append((fin, f[8], f[6], f[10] if len(f) > 10 else ""))
    for v in out.values():
        v.sort()
    return out


def _attempt_lines(path: Path, limit: int) -> list[str]:
    """Read recent attempt history, allowing a fresh queue but surfacing broken reads."""
    try:
        return path.read_text(errors="replace").splitlines()[-limit:]
    except FileNotFoundError:
        return []
    except OSError as error:
        raise RuntimeError(f"cannot read work bank attempt history from {path}: {error}") from error


def row_due(row: dict, last_pull: float, hist: list, now: float) -> tuple[float, str]:
    """(epoch when this row may be pulled again, reason). Minutes-scale, per row."""
    if not last_pull:
        return 0.0, "never pulled"
    if str(row.get("kind") or "").endswith("-rotate"):
        after = [h for h in hist if h[0] >= last_pull - 60]
        if not after:
            if now - last_pull < INFLIGHT_MAX_S:
                return last_pull + INFLIGHT_MAX_S, "in flight (no finished attempt since last pull)"
            return last_pull + ROTATE_COOLDOWN_MIN * 60, "stale in-flight freed after 3 h"
        return after[-1][0] + ROTATE_COOLDOWN_MIN * 60, f"rotate: {ROTATE_COOLDOWN_MIN} min after last run"
    cap_min = min(MAX_COOLDOWN_MIN, float(row.get("every_hours") or 12) * 60)
    if (row.get("lane") or "").strip() == "gemini":
        today0 = dt.datetime.fromtimestamp(now, ET).replace(hour=0, minute=0, second=0, microsecond=0)
        if any(h[1] in _TERMINAL_OK and h[0] >= today0.timestamp() for h in hist):
            # gemini_quota.is_duplicate drops a same-goal Gemini ticket that already finished today (re-pulls were moved
            # to superseded/ at 19:25 ET Dec 6). Do not spend budget on a copy that cannot launch: next ET day instead.
            return (today0 + dt.timedelta(days=1)).timestamp(), "gemini: same-goal ticket finished today (dedupe); next ET day"
    after = [h for h in hist if h[0] >= last_pull - 60 and (h[1] in _TERMINAL_OK or h[1] in _TERMINAL_FAIL)]
    if not after:
        if now - last_pull < INFLIGHT_MAX_S:
            return last_pull + INFLIGHT_MAX_S, "in flight (no finished attempt since last pull)"
        return last_pull + cap_min * 60, "stale in-flight freed after 3 h"
    fin = after[-1][0]
    if (row.get("lane") or "").strip() == "gemini" and after[-1][1] in _TERMINAL_OK:
        # gemini_quota.is_duplicate drops a same-goal Gemini ticket that already finished today (4 re-pulls were moved
        # to superseded/ at 19:25 ET Dec 6). Do not spend budget on a copy that cannot launch: next ET day instead.
        d0 = dt.datetime.fromtimestamp(fin, ET)
        nxt_day = (d0 + dt.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return nxt_day.timestamp(), "gemini: same-goal ticket already finished today (dedupe); next ET day"
    streak = 0
    for h in reversed(hist):
        if h[1] in _TERMINAL_FAIL:
            streak += 1
        elif h[1] in _TERMINAL_OK:
            break
    if streak:
        mins = min(cap_min, float(2 ** streak))
        return fin + mins * 60, f"backoff {mins:g} min after {streak} failed run(s): {after[-1][3] or after[-1][2]}"
    return fin + min(cap_min, OK_COOLDOWN_MIN) * 60, f"{min(cap_min, OK_COOLDOWN_MIN):g} min after last OK run"
OVERNIGHT_MIN = 12 * 60

LIMITS = (
    "Hard limits: draft PRs only, never merge, no deploys, no store submissions, no secrets or auth changes, "
    "no outward sends of any kind, no spending.\n"
)
CLOUD_VERIFY = r'''#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
test -f RESULT.md
head -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$'
grep -Fxq '## How we verified' RESULT.md
head -1 RESULT.md | grep -q '^STATUS: SUCCESS$'
ok=0
for f in evidence/*; do [ -s "$f" ] && ok=1 && break; done
[ "$ok" = 1 ] || [ -s fix.tsv ] || { echo "no evidence"; exit 1; }
exit 0
'''
RESEARCH_VERIFY = r'''#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
test -f RESULT.md && head -1 RESULT.md | grep -qE '^STATUS: SUCCESS$'
grep -Fxq '## How we verified' RESULT.md
if test -s evidence/proposal.md; then
  test "$(wc -l < evidence/proposal.md | tr -d ' ')" -ge 80
  exit 0
fi
f=evidence/prospects.tsv
test -s "$f"
head -1 "$f" | grep -q $'source_url\tcontact\tsignal\twhy'
n=$(tail -n +2 "$f" | awk -F'\t' 'NF>=4 && $1 ~ "^https?://" {c++} END{print c+0}')
test "$n" -ge 10
exit 0
'''


ROTATE_VERIFY = r'''#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
test -f RESULT.md && head -1 RESULT.md | grep -qE '^STATUS: SUCCESS$'
grep -Fxq '## How we verified' RESULT.md
f=evidence/prospects.tsv
test -s "$f"
head -1 "$f" | grep -q $'source_url\tcontact\tsignal\twhy'
seen="$HOME/agent-queue/state/research-seen-urls.tsv"
touch "$seen"
new=$(tail -n +2 "$f" | awk -F'\t' 'NF>=4 && $1 ~ "^https?://" {print $1}' | sort -u | grep -vxF -f "$seen" || true)
n=$(printf '%s\n' "$new" | grep -c '^http' || true)
test "$n" -ge 5 || { echo "only $n URLs not seen before (need 5)"; exit 1; }
printf '%s\n' "$new" | grep '^http' >> "$seen"
exit 0
'''


def _guard_hold(q: Path, row: dict) -> str | None:
    repo = (row.get("repo") or "").strip()
    if repo.lower() not in {r.lower() for r in GUARDED_REPOS} or (row.get("kind") or "") == "pr-finish":
        return None
    try:
        import store_cap
        n = store_cap._open_prs(repo)
    except Exception as error:  # noqa: BLE001 - fail closed
        return f"open PR check failed ({type(error).__name__})"
    if n is None:
        return f"cannot read open PRs on {repo}"
    return f"{n} open PRs on {repo} (max {GUARDED_OPEN_PR_MAX})" if n >= GUARDED_OPEN_PR_MAX else None


def _store_hold(q: Path, repo: str) -> str | None:
    if not repo or repo == "revenue":
        return None
    try:
        import store_cap
        return store_cap.repo_hold(q, repo)
    except Exception as error:  # noqa: BLE001 - fail closed
        return f"store cap check failed ({type(error).__name__})"


def now_et():
    return dt.datetime.now(ET)


def load_state(q: Path) -> dict:
    p = q / STATE_REL
    try:
        state = json.loads(p.read_text())
    except FileNotFoundError:
        return {"used_min": {}, "last": {}, "overnight_day": ""}
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"cannot load work bank state from {p}: {error}") from error
    if not isinstance(state, dict):
        raise RuntimeError(f"cannot load work bank state from {p}: expected an object")
    return state


def save_state(q: Path, st: dict) -> None:
    p = q / STATE_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(st, indent=2) + "\n")


def items(q: Path) -> list[dict]:
    path = q / BANK_REL
    try:
        with path.open() as fh:
            return list(csv.DictReader(fh, delimiter="\t"))
    except (OSError, csv.Error) as error:
        raise RuntimeError(f"cannot read work bank source from {path}: {error}") from error


def _day_used(st: dict, day: str, lane: str | None = None) -> int:
    """Estimated minutes pulled today. lane=None is the all-lane total (legacy key); lane=... is that lane only."""
    if lane is None:
        return int(st.get("used_min", {}).get(day, 0))
    return int(st.get("used_min_lane", {}).get(f"{day}:{lane}", 0))


def lane_budget(lane: str) -> int:
    return int(LANE_DAY_BUDGET_MIN.get(lane, DAY_BUDGET_MIN))


# Dec 7 2026 refill RCA: the daily budget was charged in ESTIMATED minutes (40 per pull) and never settled against the
# real run time. 15 headless bank tickets ran 81 real min but were charged 600, so headless showed "budget spent (720 of
# 720 min)" at 03:31 ET and Gemini (36 tickets, 151 real min) at 01:46 ET; every pull after that returned [] while the
# lanes sat idle with quota left. Finished pulls are now settled at max(real minutes, MIN_CHARGE_MIN): still a cap
# (720 / 15 = 48 pulls per lane per day) but one that tracks work done. In-flight pulls stay charged at the estimate.
MIN_CHARGE_MIN = 15


def settled_refund(q: Path, day: str, lane: str) -> int:
    """Minutes to give back today for finished bank tickets of this lane (estimate minus max(real, MIN_CHARGE_MIN))."""
    import re
    est = {}
    for r in items(q):
        if (r.get("lane") or "headless").strip() == lane:
            try:
                est[r["key"]] = int(r.get("estimate_min") or 40)
            except ValueError:
                continue
    if not est:
        return 0
    path = Path(q) / "dispatch" / "attempts.tsv"
    lines = _attempt_lines(path, 6000)
    rx = re.compile(r"^T-\d+-bank-(.+?)-(\d{8})(?:-\d{4})?$")
    per_folder: dict = {}
    for ln in lines:
        f = ln.split("\t")
        if len(f) < 12 or not f[4].startswith(day):
            continue
        m = rx.match(Path(f[11]).name)
        if not m or m.group(1) not in est or f[6] in ("", "run_result"):
            continue
        try:
            mins = (dt.datetime.fromisoformat(f[5]) - dt.datetime.fromisoformat(f[4])).total_seconds() / 60
        except ValueError:
            continue
        key = f[11]
        cur = per_folder.get(key, (m.group(1), 0.0))
        per_folder[key] = (cur[0], cur[1] + max(0.0, mins))
    refund = 0
    # A pull the dispatcher dropped as a same-goal duplicate (events.log dispatch-gemini-dropped, folder moved to
    # superseded/) never ran, so its whole estimate comes back.
    sup = Path(q) / "superseded"
    if sup.is_dir():
        ymd = day.replace("-", "")
        for d in sup.glob(f"T-*-bank-*-{ymd}*"):
            m = rx.match(d.name)
            if m and m.group(1) in est:
                refund += est[m.group(1)]
    for k, mins in per_folder.values():
        refund += max(0, est[k] - int(round(max(mins, MIN_CHARGE_MIN))))
    return refund


def _lane_spent(q: Path, st: dict, day: str, lane: str) -> int:
    """Budget minutes charged today for this lane after settling finished tickets (never below zero)."""
    return max(0, _day_used(st, day, lane) - settled_refund(q, day, lane))


def supply_status(q: Path, want: dict | None = None, now: float | None = None) -> dict:
    """Why a pull would return nothing, per lane: rows available now, rows cooling (with the next ready time) and
    the lane budget left. Read only. Used by no_idle and lane_watchdog so 'bank pulled 0' always carries a reason."""
    q = Path(q)
    now = now or time.time()
    st = load_state(q)
    day = now_et().strftime("%Y-%m-%d")
    last = st.get("last", {})
    out = {}
    for lane in LANES:
        rows = [r for r in items(q) if (r.get("lane") or "headless").strip() == lane]
        left = lane_budget(lane) - _lane_spent(q, st, day, lane)
        ready, cooling, nxt, capped = 0, 0, None, 0
        hist = _attempts_by_key(q)
        for r in rows:
            est = int(r.get("estimate_min") or 40)
            if est < 20 or est > 60:
                continue
            if (lane in ("cloud", "headless") and _store_hold(q, r.get("repo") or "")) or _guard_hold(q, r):
                capped += 1
                continue
            due, _why = row_due(r, float(last.get(r["key"], 0)), hist.get(r["key"], []), now)
            if due <= now:
                ready += 1
            else:
                cooling += 1
                nxt = due if nxt is None else min(nxt, due)
        why = "ok"
        if not rows:
            why = "no bank rows for this lane"
        elif left < 20:
            why = f"{lane} daily budget spent ({lane_budget(lane) - left} of {lane_budget(lane)} min)"
        elif ready == 0 and capped and not cooling:
            why = f"all {capped} {lane} bank rows target merge-capped store repos (store_cap.py)"
        elif ready == 0:
            why = (f"all {cooling} {lane} bank rows cooling down; next ready "
                   f"{dt.datetime.fromtimestamp(nxt, ET).strftime('%H:%M ET')}") if nxt else f"no usable {lane} rows"
        out[lane] = {"rows": len(rows), "ready": ready, "cooling": cooling, "store_capped": capped, "budget_left_min": left,
                     "next_ready": (dt.datetime.fromtimestamp(nxt, ET).strftime("%Y-%m-%d %H:%M ET") if nxt else ""),
                     "why": why}
    return out


def pull(q: Path, want: dict, dry: bool = False, reason: str = "feeder") -> list[dict]:
    """Stage up to PULL_MAX tickets filling want={lane: count}, under the daily minute budget."""
    import overnight_topup as ot
    import work_feeder as wf
    q = Path(q)
    st = load_state(q)
    day = now_et().strftime("%Y-%m-%d")
    used = _day_used(st, day)
    lane_used = {ln: _day_used(st, day, ln) for ln in LANES}
    lane_refund = {ln: settled_refund(q, day, ln) for ln in lane_used}   # Dec 7 refill RCA: raw totals are saved, the refund is applied at check time
    created = []
    if sum(want.values()) <= 0:
        return created
    last = st.setdefault("last", {})
    now = time.time()
    specs = []
    picked = []
    # Dec 6 2026 regress: the limit was recomputed from the shrinking `want`, so want 4 staged only 2 and want 2 only 1.
    pull_limit = min(PULL_MAX, sum(v for v in want.values() if v > 0))
    hist = _attempts_by_key(q)
    # Dec 6 2026 t2424u: rows were taken in file order, so 30 cloud rows ahead of the 6 gemini rows used the whole
    # PULL_MAX=4 at 19:20 and gemini got 0 with want 5. Interleave lanes round-robin so every wanted lane gets a turn.
    by_lane: dict = {}
    for row in items(q):
        by_lane.setdefault((row.get("lane") or "headless").strip(), []).append(row)
    ordered = []
    while any(by_lane.values()):
        for ln in list(by_lane):
            if by_lane[ln]:
                ordered.append(by_lane[ln].pop(0))
    for row in ordered:
        if len(specs) >= pull_limit:
            break
        lane = (row.get("lane") or "headless").strip()
        if want.get(lane, 0) <= 0:
            continue
        due, _why = row_due(row, float(last.get(row["key"], 0)), hist.get(row["key"], []), now)
        if now < due:
            continue
        est = int(row.get("estimate_min") or 40)
        if est < 20 or est > 60:
            continue
        if lane_used.get(lane, 0) - lane_refund.get(lane, 0) + est > lane_budget(lane):
            continue
        # Dec 6 2026 (Rodney t2427u): no new PR work on a store repo at its 3/day merge cap or with 3+ open PRs.
        if lane in ("cloud", "headless") and _store_hold(q, row.get("repo") or ""):
            continue
        if _guard_hold(q, row):
            continue
        rotate = str(row.get("kind") or "").endswith("-rotate")
        daykey = now_et().strftime("%Y%m%d")
        slug = f"bank-{row['key']}-{daykey}"
        if rotate or float(last.get(row["key"], 0)) >= now_et().replace(hour=0, minute=0, second=0).timestamp():
            slug += now_et().strftime("-%H%M")   # second+ run of this row today: unique slug, no folder clash
        repo = row.get("repo") or ""
        if repo == "revenue":
            repo = ""
        extra = (f"Work bank ({reason}). Repo {repo or 'n/a'}. " + LIMITS)
        if lane == "gemini":
            extra += (
                "Public sources only. Do not send, post, comment, submit or draft in any app. "
                "Write evidence/prospects.tsv (header source_url, contact, signal, why; 10+ http rows; no guessed contacts; "
                "dedupe against send-queue.tsv, sent-ledger.tsv, approved-bodies.jsonl and state/waves/*.json) "
                "or evidence/proposal.md (80+ lines, Price section) for a contract brief.\n"
            )
        spec = ot._spec(
            slug=slug, title=row["title"][:110], purpose=f"Work bank item {row['key']}: real 20-60 min {row.get('kind') or 'work'}.",
            outcome=row["outcome"], verify="RESULT.md STATUS SUCCESS, How we verified, and evidence/ or fix.tsv.",
            estimate=est, keys=[f"work-bank:{row['key']}:{daykey}" + (now_et().strftime("-%H%M") if rotate else "")], source=f"work_bank.py {reason}",
            extra=extra, category="code" if lane == "cloud" else "analysis", lane=lane,
            model="gpt-6.2-sol" if lane != "gemini" else "", area=(repo.split("/")[-1] if repo else "revenue"),
            value="B", score=2.6, kind="pr" if lane in ("cloud", "headless") else "system", repo=repo,
        )
        has_repo = bool(repo)
        spec["verify"] = (CLOUD_VERIFY if has_repo else ROTATE_VERIFY if rotate else RESEARCH_VERIFY)
        if rotate:
            spec["dedupe"] = "url"
            spec["body"] = (spec.get("body") or "") + (
                "\nFresh targets only: before writing a row, skip any source_url already listed in "
                f"~/agent-queue/{SEEN_URLS_REL} (one URL per line). Dedupe is by URL, not title. Drafts only: never post, "
                "reply, send, apply or submit anything.\n")
        spec["_key"] = row["key"]
        spec["_est"] = est
        specs.append(spec)
        picked.append(row)
        want[lane] -= 1
        used += est
        lane_used[lane] = lane_used.get(lane, 0) + est
    if not specs:
        return created
    staged = ot.stage_specs(q, specs, want_minutes=10**6, dry_run=dry, max_jobs=len(specs),
                            log=lambda *a: None)
    if not dry:
        by_slug = {sp["slug"]: sp for sp in specs}
        for s_ in staged:
            if (by_slug.get(s_.get("slug")) or {}).get("dedupe") == "url":
                try:
                    fp = Path(str(s_.get("folder")))
                    fp = fp if fp.is_absolute() else q / fp
                    if fp.is_dir():
                        (fp / "DEDUPE").write_text("url\n")
                except OSError:
                    pass
    if not dry:
        ot.promote_staged(q, lambda *a: None, dry, staged)
    by = {s["slug"]: s for s in specs}
    for s in staged:
        src = by.get(s["slug"]) or {}
        tool = "Codex Cloud" if s.get("lane") == "cloud" else ("Gemini (agy) lane" if s.get("lane") == "gemini" else "Codex headless")
        did = wf.deleg_add(q, f"Work bank {s['id']}: {s['title']}", tool, f"ready/{Path(str(s['folder'])).name}; {reason}", dry=dry)
        created.append({"id": s["id"], "title": s["title"], "lane": s.get("lane"), "did": did, "estimate": src.get("_est")})
        if not dry and src.get("_key"):
            last[src["_key"]] = time.time()
    if not dry:
        st.setdefault("used_min", {})[day] = used
        for ln, v in lane_used.items():
            st.setdefault("used_min_lane", {})[f"{day}:{ln}"] = v
        save_state(q, st)
    return created


def maybe_overnight(q: Path, dry: bool = False) -> dict:
    """At or after 20:00 ET, fill remaining daily budget toward ~12h of real work once per day."""
    now = now_et()
    out = {"when": now.strftime("%Y-%m-%d %H:%M ET"), "action": "skip", "created": []}
    if now.hour < 20:
        out["reason"] = "before 20:00 ET"
        return out
    st = load_state(q)
    day = now.strftime("%Y-%m-%d")
    if st.get("overnight_day") == day:
        out["reason"] = "already staged today"
        return out
    used = _day_used(st, day)
    remain = max(0, OVERNIGHT_MIN + (LANE_DAY_BUDGET_MIN["cloud"] - DAY_BUDGET_MIN) - used)
    if remain < 20:
        out["reason"] = "daily budget full"
        return out
    want = {"cloud": 8, "gemini": 4, "headless": 4}
    # pull in a loop until budget or want is exhausted (each pull max 4)
    created = []
    for _ in range(8):
        got = pull(q, want, dry=dry, reason="overnight-bank")
        if not got:
            break
        created.extend(got)
    if not dry:
        st = load_state(q)
        st["overnight_day"] = day
        save_state(q, st)
    out["action"] = "staged" if created else "dry"
    out["created"] = created
    return out
