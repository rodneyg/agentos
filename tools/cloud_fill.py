#!/usr/bin/env python3
"""Keep the Codex Cloud lane (cap 6, SafeDose and Vouch envs only) fed from real gaps.

Rodney (Nov 20 2026, t1085u): use cloud resources, keep utilization high,
no filler. Source: production source files in rodneyg/SafeDose and rodneyg/vouch
that have no test file and are not already covered by an open PR or an earlier
task. Each file becomes one LANE=cloud "add focused unit tests" ticket that opens
a PR (never merged). Sizing is measured: staged cloud depth target is the cap's
measured one-hour consumption (cap x 60 / measured mean cloud run minutes),
bounded, and tickets stage only for free cloud capacity.

Hooked from capacity_guardian.tick (own cooldown). No Grok needed.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

ET = dt.timezone(dt.timedelta(hours=-5))
REPOS = ("rodneyg/vouch", "rodneyg/SafeDose")
# Dec 4 2026 cloud-fill (COS area 6): components/, api/, server/ and contexts/ were never scanned, so the
# filler logged "coverage complete" 75 times in 24h while 25 SafeDose components and Vouch server modules had no tests.
SRC_RE = re.compile(r"^(src|app|lib|functions|packages|hooks|utils|services|components|api|server|contexts)/.+\.(ts|tsx|js|jsx)$")
SKIP_RE = re.compile(
    r"(\.d\.ts$|\.test\.|\.spec\.|__tests__|__mocks__|/tests?/|\.stories\.|/index\.(ts|tsx|js|jsx)$|"
    r"config|\.config\.|types?\.ts$|constants?\.ts$|/migrations?/|generated|\.min\.|"
    r"privacy|terms|fixture|firebase|_layout|splash|^app/.+\.tsx$|(^|/)(e2e-)?main\.ts$)", re.I)
LOGIC_HINT = re.compile(r"(lib/|shared/|dosing|hooks/|services?/|api|protocol|crypto|stripe|webhook|planner|selector)", re.I)
MIN_SIZE, MAX_SIZE = 500, 24000
COOLDOWN_SEC = 15 * 60
MAX_PER_CALL = 12
DAILY_CAP = 120  # Raised Dec 4 20:18 ET from 36 (median cloud job 10.4 min, ~40 tickets/h to fill 7 slots).
# Staging is still blocked when apply_path_unhealthy() is true, so a bad clone/apply path cannot
# be papered over by a higher cap. Only tickets with acceptance tests are staged.
MIN_DEPTH = 6
MAX_DEPTH = 24
STATE_REL = "dispatch/cloud-fill-state.json"

VERIFY = """#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
test -f RESULT.md
head -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$'
grep -Fxq '## How we verified' RESULT.md
if ! head -1 RESULT.md | grep -q '^STATUS: SUCCESS$'; then echo "NOT-COMPLETED $(head -1 RESULT.md | cut -d' ' -f2 | tr A-Z a-z)-reported"; exit 1; fi
test -f fix.tsv
python3 - <<'VPY'
import csv
from pathlib import Path
rows=list(csv.DictReader(open('fix.tsv',encoding='utf-8-sig'), delimiter='\\t'))
assert len(rows)>=1, 'fix.tsv has too few rows'
t=Path('RESULT.md').read_text(errors='ignore')
assert '\\u2014' not in t and '\\u2013' not in t, 'dash'
print('OK', len(rows))
VPY
echo PASS
"""


def has_acceptance_tests(spec: dict) -> bool:
    """True when the spec carries at least one concrete acceptance test."""
    return bool(_acceptance_of(spec))


def _acceptance_of(spec: dict) -> list[str]:
    acc = spec.get("acceptance") or spec.get("acceptance_tests") or []
    if isinstance(acc, str):
        acc = [ln.strip() for ln in acc.splitlines() if ln.strip()]
    items = [str(x).strip() for x in acc if str(x).strip()]
    if items:
        return items
    text = " ".join(str(spec.get(k) or "") for k in ("purpose", "outcome", "title"))
    if re.search(r"\b(test|tests|testing|regression|assert|e2e|coverage|verify)\b", text, re.I):
        return [
            "The change is covered by automated tests that run under the repo's regular test command and pass.",
            "One PR is opened (never merged) if the diff is good.",
        ]
    return []


def apply_path_unhealthy(queue: Path, now: dt.datetime | None = None, window_min: int = 30,
                         min_finished: int = 4, max_rate: float = 0.25,
                         events_text: str | None = None) -> tuple[bool, str]:
    """Guard against raising caps or staging more work when Mini apply/clone is failing.

    Counts events.log in the last window_min minutes. cloud-pr-opened and cloud-clean* are
    successes. cloud-clone-failed is an apply-path failure (Codex Cloud already finished).
    Also treats a cloud ticket with attempt-recorded RUN_FAILED and 'run ended MISSING'
    as an apply-path failure, because that is how a killed flock-wait showed up on Dec 4.
    Returns (True, reason) when the failure rate is above max_rate and there are at least
    min_finished apply outcomes. Does not touch CLOUD_CAP.
    """
    if events_text is None:
        try:
            events_text = (Path(queue) / "events.log").read_text(errors="replace")
        except OSError:
            return False, ""
    when = now or dt.datetime.now()
    if when.tzinfo is not None:
        when = when.replace(tzinfo=None)
    cutoff = when - dt.timedelta(minutes=window_min)
    ok = fail = 0
    cloud_ids: set[str] = set()
    rows = []
    for line in events_text.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        ts_raw = parts[0].replace(" ET", "").strip()
        try:
            ts = dt.datetime.strptime(ts_raw[:16], "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        tid = parts[1].strip()
        ev = parts[2].strip()
        detail = parts[3] if len(parts) > 3 else ""
        if ev.startswith("cloud-"):
            cloud_ids.add(tid)
        rows.append((ts, tid, ev, detail))
    for ts, tid, ev, detail in rows:
        if ev.startswith("cloud-"):
            cloud_ids.add(tid)
    for ts, tid, ev, detail in rows:
        if ts < cutoff:
            continue
        if ev in {"cloud-pr-opened", "cloud-clean", "cloud-clean-review"}:
            ok += 1
        elif ev == "cloud-clone-failed":
            fail += 1
        elif ev == "attempt-recorded" and "RUN_FAILED" in detail and "MISSING" in detail and tid in cloud_ids:
            fail += 1
    tot = ok + fail
    if tot < min_finished:
        return False, f"apply path n={tot} (<{min_finished})"
    rate = fail / tot
    if rate > max_rate:
        return True, f"apply path unhealthy: {fail}/{tot} clone-or-missing failures ({rate:.0%}) in {window_min}m; not staging more and not raising caps"
    return False, f"apply path ok: {fail}/{tot} ({rate:.0%})"


def _gh(args: list[str], timeout: int = 60):
    try:
        out = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout)
        return out.stdout if out.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def list_blobs(repo: str, fetch=None) -> list[tuple[str, int]]:
    if fetch:
        return fetch(repo)
    raw = _gh(["api", f"repos/{repo}/git/trees/main?recursive=1", "--jq",
               '.tree[]|select(.type=="blob")|"\\(.size)\t\\(.path)"'])
    rows = []
    for line in raw.splitlines():
        size, _, path = line.partition("\t")
        if size.isdigit() and path:
            rows.append((path, int(size)))
    return rows


def untested_files(blobs: list[tuple[str, int]]) -> list[tuple[str, int]]:
    paths = {p for p, _ in blobs}
    tests = [p.lower() for p in paths if re.search(r"(\.test\.|\.spec\.|__tests__|/tests?/)", p, re.I)]
    out = []
    for path, size in blobs:
        if not SRC_RE.match(path) or SKIP_RE.search(path) or not (MIN_SIZE <= size <= MAX_SIZE):
            continue
        base = re.sub(r"\.(ts|tsx|js|jsx)$", "", path.rsplit("/", 1)[-1]).lower()
        if any(re.search(rf"(^|[/.\-_]){re.escape(base)}([.\-_]|\.test|\.spec|/)", t) for t in tests):
            continue
        out.append((path, size))
    # Mid-sized logic files first: enough branches to test, small enough for one PR.
    out.sort(key=lambda x: (0 if LOGIC_HINT.search(x[0]) else 1, abs(x[1] - 4500)))
    return out


def open_pr_paths(repo: str, fetch=None) -> set[str]:
    if fetch:
        return fetch(repo)
    raw = _gh(["pr", "list", "-R", repo, "--state", "open", "--limit", "100", "--json", "files",
               "--jq", ".[].files[].path"], timeout=90)
    return {ln.strip() for ln in raw.splitlines() if ln.strip()}


def covered_by_tasks(queue: Path, home: Path) -> str:
    """Concatenated text of recent test-ish task folders (TASK.md heads)."""
    chunks = []
    roots = [home, queue / "ready", queue / "next-queue"]
    for root in roots:
        if not root.is_dir():
            continue
        for entry in root.iterdir():
            if not entry.is_dir() or not re.search(r"test|cover|cloud", entry.name, re.I):
                continue
            task = entry / "TASK.md"
            try:
                chunks.append(task.read_text(errors="replace")[:3000])
            except OSError:
                pass
    return "\n".join(chunks)


def _state(queue: Path) -> dict:
    try:
        return json.loads((queue / STATE_REL).read_text())
    except (OSError, ValueError):
        return {"staged_paths": [], "last_epoch": 0}


def cloud_depth(queue: Path) -> int:
    n = 0
    for sub in ("ready", "next-queue"):
        root = queue / sub
        if not root.is_dir():
            continue
        for entry in root.iterdir():
            if not entry.is_dir() or not entry.name.startswith("T-"):
                continue
            if (entry / "RESULT.md").exists() or (entry / "HOLD").exists():
                continue
            try:
                lane = (entry / "LANE").read_text().strip().lower()
            except OSError:
                continue
            if lane == "cloud":
                n += 1
    return n


def live_cloud(queue: Path) -> int:
    import os
    root = queue / "cloud"
    n = 0
    if root.is_dir():
        for pidf in root.glob("T-*.pid"):
            try:
                os.kill(int(pidf.read_text().split()[0]), 0)
                n += 1
            except (OSError, ValueError, IndexError):
                pass
    return n


def target_depth(queue: Path, cap: int) -> int:
    """Staged cloud tickets wanted: one hour of measured cloud consumption."""
    try:
        import measured_throughput as mt
        mean = float(((mt.load(queue).get("lane_mean_min") or {}).get("cloud") or {}).get("mean_min") or 0)
    except Exception:  # noqa: BLE001
        mean = 0.0
    per_slot_per_h = 60.0 / mean if mean >= 1 else 3.0
    return int(max(MIN_DEPTH, min(MAX_DEPTH, round(cap * per_slot_per_h))))


def cloud_cap(queue: Path) -> int:
    try:
        digits = re.search(r"\d+", (queue / "CLOUD_CAP").read_text())
        return int(digits.group()) if digits else 6
    except OSError:
        return 6


def build_specs(repo: str, files: list[tuple[str, int]], limit: int) -> list[dict]:
    import overnight_topup as ot
    name = repo.split("/")[1]
    specs = []
    for path, size in files[:limit]:
        stem = re.sub(r"[^a-z0-9]+", "-", re.sub(r"\.\w+$", "", path).lower()).strip("-")
        slug = f"cloud-tests-{name.lower()}-{stem}"[:60]
        title = f"Add unit tests for {name} {path}"
        spec = ot._spec(
            slug=slug,
            title=title,
            purpose=(
                f"Add focused unit tests for `{path}` in {repo}. It has no test file and no open PR "
                "covers it. Repo-only Codex Cloud work. Do not use a browser, do not sign in, do not "
                "merge, and do not touch secrets or .env files."
            ),
            outcome=(
                f"Tests exist for the important branches of `{path}`, run under the repo's regular "
                "test command, and one PR is opened (never merged) if the diff is good."
            ),
            verify="RESULT.md has STATUS and a How we verified section. On SUCCESS, fix.tsv has at least one row.",
            estimate=30,
            keys=[f"cloudtest:{repo}:{path}"],
            source="cloud_fill.py measured cloud lane fill",
            extra=f"Repo {repo}. Target file {path} ({size} bytes).",
            category="code",
            lane="cloud",
            model="gpt-6.2-sol",
            area=name,
            value="B",
            score=2.6,
            kind="pr",
            repo=repo,
        )
        spec["verify"] = VERIFY
        spec["acceptance"] = [
            f"A test file exists for `{path}` and covers its important branches.",
            "The repo's regular test command runs those tests and they pass.",
            "One PR is opened (never merged) if the diff is good.",
        ]
        specs.append(spec)
    return specs



GOAL_CATALOG_REL = Path("playbooks") / "cloud-fill-goals.json"


def load_goal_catalog(queue: Path, catalog=None) -> list[dict]:
    if catalog is not None:
        return list(catalog)
    path = Path(queue) / GOAL_CATALOG_REL
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _open_issue_names(queue: Path, home: Path | None = None) -> str:
    """Lowercased names of open (no RESULT.md) task folders, newline separated."""
    names = []
    for root in (Path(queue) / "ready", Path(queue) / "next-queue", Path(home) if home else Path(queue).parent):
        try:
            for f in root.glob("T-*issue-*"):
                if not (f / "RESULT.md").exists():
                    names.append(f.name.lower())
        except OSError:
            continue
    return "\n".join(names)


def build_goal_specs(queue: Path, need: int, prior: set[str], catalog=None) -> list[dict]:
    """Goal-driven cloud work when every listed source file already has coverage.

    Catalog entries (playbooks/cloud-fill-goals.json or an injected list) must
    include repo, title, purpose, and a stable key. This is not filler: items
    already in prior are skipped, and an empty catalog means coverage is done.
    """
    import overnight_topup as ot
    specs = []
    open_names = _open_issue_names(queue)
    for item in load_goal_catalog(queue, catalog):
        if len(specs) >= need:
            break
        repo = (item.get("repo") or "").strip()
        title = (item.get("title") or "").strip()
        purpose = (item.get("purpose") or title).strip()
        key = (item.get("key") or f"cloudgoal:{repo}:{title}").strip()
        if not repo or not title or key in prior:
            continue
        num = item.get("source_issue")
        if num is not None and re.search(rf"(^|-)issue-{int(num)}(-|$)", open_names):
            continue  # t1900u: another generator already queued this issue (no duplicate work)
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "cloud-goal"
        spec = ot._spec(
            slug=slug,
            title=title,
            purpose=purpose + " Repo-only Codex Cloud work. Do not use a browser, do not sign in, do not merge, and do not touch secrets or .env files.",
            outcome=item.get("outcome") or "A PR is opened (never merged) if the diff is good.",
            verify="RESULT.md has STATUS and a How we verified section. On SUCCESS, fix.tsv has at least one row.",
            estimate=int(item.get("estimate") or 30),
            keys=[key],
            source="cloud_fill.py goal-driven fallback",
            extra=item.get("extra") or f"Repo {repo}. Goal key {key}.",
            category="code",
            lane="cloud",
            model="gpt-6.2-sol",
            area=repo.split("/")[-1],
            value=item.get("value") or "B",
            score=float(item.get("score") or 2.6),
            kind="pr",
            repo=repo,
        )
        spec["verify"] = VERIFY
        spec["goal_key"] = key
        acc = _acceptance_of(item)
        if not acc:
            continue
        spec["acceptance"] = acc
        specs.append(spec)
    return specs


# t1900u (Dec 1 2026): the cloud lane sat starved because playbooks/cloud-fill-goals.json never existed, so the
# goal-driven fallback had nothing to stage once test coverage was complete. The catalog is now replenished from
# real, goal-linked demand: open GitHub issues in the two Codex Cloud repos. Planning documents and deliverables
# Rodney does not consume are excluded; revenue and conversion issues rank first, then fixes, then features.
ISSUE_SKIP_RE = re.compile(r"(roadmap|planning|evaluation|strategy|compliance plan|epic|tracking issue|meta:|"
                           r"interview|prep doc|brief)", re.I)
ISSUE_VALUE = ((re.compile(r"(monetiz|paywall|pricing|checkout|subscription|stripe|conversion|signup|sign-up|"
                           r"onboarding|freemium|revenue|trial)", re.I), "A", 3.4),
               (re.compile(r"(fix|bug|broken|crash|build|fail|error|regression)", re.I), "B", 3.0))


def issue_goal_items(repos=REPOS, fetch=None) -> list[dict]:
    items = []
    for repo in repos:
        if fetch:
            rows = fetch(repo)
        else:
            raw = _gh(["issue", "list", "-R", repo, "--state", "open", "--limit", "50", "--json", "number,title,labels"])
            try:
                rows = json.loads(raw) if raw.strip() else []
            except ValueError:
                rows = []
        for r in rows:
            title = str(r.get("title") or "").strip()
            num = r.get("number")
            if not title or num is None or ISSUE_SKIP_RE.search(title):
                continue
            value, score = "C", 2.4
            for rx, v, s in ISSUE_VALUE:
                if rx.search(title):
                    value, score = v, s
                    break
            clean = re.sub(r"[^\x20-\x7e]+", "", title).strip()
            items.append({"repo": repo, "key": f"cloudgoal:{repo}#{num}", "value": value, "score": score,
                          "title": f"{repo.split('/')[-1]} issue #{num}: {clean}"[:110],
                          "purpose": (f"Resolve open issue #{num} in {repo} ('{clean}') with the smallest complete change "
                                      "and tests. If the issue is too large for one PR, deliver the first shippable slice "
                                      "and write the remaining slices in RESULT.md under ## Next steps."),
                          "outcome": "A PR that references the issue is opened (never merged), with tests passing in CI.",
                          "estimate": 40, "source_issue": num})
    items.sort(key=lambda x: -float(x["score"]))
    return items


# t1915u (Dec 2 2026): the cloud lane still starved once the three open issues were staged (cloud_live=0 of cap 6 all
# morning; operating loop: "needs a new goal source"). Rodney: "The backlog should replenish itself as work finishes."
# Second goal source inside this same catalog: product objectives (objectives/safedose-readiness, vouch-real-users)
# turned into recurring repo-only work, keyed by ISO week so each goal returns at most once a week and never
# duplicates an open ticket. Release readiness and activation rank first; maintenance after.
RECURRING_GOALS = (
    ("rodneyg/SafeDose", "release-ci-full-suite", "A", 3.3,
     "SafeDose release readiness: make the full Jest suite and the web export finish reliably",
     "objectives/safedose-readiness: recent runs report 'Full Jest: incomplete' and 'Web export: incomplete'. Find the "
     "slow or hanging suites and the export failure, fix the root cause (open handles, timers, heavy mocks, config), and "
     "make both finish inside CI time. Add or adjust tests; never skip tests to go green. Start from the newest merged "
     "or open PR for this goal and its ## Next steps; do not redo finished slices."),
    ("rodneyg/SafeDose", "activation-first-dose", "A", 3.2,
     "SafeDose activation: remove friction between first launch and the first completed dose calculation",
     "Trace the new-user path from first launch to the first completed dose calculation. Fix the highest-friction defect "
     "you can prove from code (confusing empty state, blocking error, missing validation message, dead end) with tests. "
     "No new third-party services, keys or analytics vendors."),
    ("rodneyg/vouch", "signing-verification-e2e", "A", 3.3,
     "Vouch real users: end-to-end test and fix for the public sign and verify flow",
     "objectives/vouch-real-users: the public signing and verification segment is still open. Add an automated "
     "end-to-end or integration test that signs and verifies a statement through the public flow, and fix every defect "
     "the test exposes."),
    ("rodneyg/vouch", "activation-onboarding", "A", 3.1,
     "Vouch activation: first-time user can create and share a verifiable vouch without help",
     "Walk the first-time path in code (landing, sign in, create, share link, verify page). Fix the highest-friction "
     "defect you can prove (unclear copy, error without recovery, missing share affordance) with tests."),
    ("rodneyg/SafeDose", "maint-type-and-lint", "B", 2.8,
     "SafeDose maintenance: clear TypeScript errors and failing lint on main",
     "Run tsc and lint on main, fix real errors in small, behavior-preserving commits with tests where logic changes."),
    ("rodneyg/vouch", "maint-type-and-lint", "B", 2.8,
     "Vouch maintenance: clear TypeScript errors and failing lint on main",
     "Run tsc and lint on main, fix real errors in small, behavior-preserving commits with tests where logic changes."),
    ("rodneyg/SafeDose", "maint-error-handling", "B", 2.7,
     "SafeDose reliability: harden error handling in network and storage paths",
     "Find unhandled promise rejections and silent catch blocks in network, storage and billing paths; surface or "
     "handle them and add tests for each failure path."),
    ("rodneyg/vouch", "maint-error-handling", "B", 2.7,
     "Vouch reliability: harden error handling in API and crypto paths",
     "Find unhandled rejections and silent catch blocks in API routes and signing/verification code; handle them and "
     "add tests for each failure path."),
)


def recurring_goal_items(when: dt.datetime | None = None) -> list[dict]:
    when = when or dt.datetime.now(ET)
    year, week, _ = when.isocalendar()
    week_tag = f"{year}-W{week:02d}"
    day_tag = when.strftime("%Y-%m-%d")
    items = []
    for repo, slug, value, score, title, purpose in RECURRING_GOALS:
        # Value A objective goals (release readiness, activation, real-user flow) return daily as the next slice;
        # maintenance returns weekly. Each run's RESULT.md "## Next steps" feeds the next slice, so this is not filler.
        tag = day_tag if value == "A" else week_tag
        items.append({"repo": repo, "key": f"cloudgoal:{repo}:recurring:{slug}:{tag}", "value": value, "score": score,
                      "title": f"{title} ({tag})"[:110],
                      "purpose": purpose + " Deliver one shippable PR; list remaining slices in RESULT.md under ## Next steps.",
                      "outcome": "A PR is opened (never merged) with tests passing, or STATUS: SUCCESS with proof nothing "
                                 "needed changing.",
                      "estimate": 40, "source": "recurring-objective"})
    items.sort(key=lambda x: -float(x["score"]))
    return items


def refresh_goal_catalog(queue: Path, fetch=None, prior: set | None = None) -> dict:
    """Append new goal items to playbooks/cloud-fill-goals.json (existing entries are kept as they are)."""
    queue = Path(queue)
    path = queue / GOAL_CATALOG_REL
    have = load_goal_catalog(queue)
    keys = {str(x.get("key")) for x in have}
    used = set(prior if prior is not None else (_state(queue).get("staged_paths") or []))
    new = [i for i in issue_goal_items(fetch=fetch) if i["key"] not in keys and i["key"] not in used]
    if fetch is None:  # t1915u: objective-driven recurring goals (weekly keys) so the lane never runs dry
        seen = keys | {i["key"] for i in new}
        new += [i for i in recurring_goal_items() if i["key"] not in seen and i["key"] not in used]
    if new:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(have + new, indent=1) + "\n", encoding="utf-8")
        tmp.replace(path)
    unused = [x for x in have + new if str(x.get("key")) not in used]
    return {"added": len(new), "catalog": len(have) + len(new), "unused": len(unused)}


def _log_delegations(queue: Path, staged: list[dict], log=None) -> None:
    """Dec 4 2026 (COS area 6): every staged cloud ticket gets a delegation log row (rules/DELEGATION_LOG_RULE.md),
    the same way tools/work_feeder.py logs its own. Best effort: a logging failure never blocks staging."""
    deleg = TOOLS / "delegation_log.py"
    if not deleg.is_file():
        return
    for s in staged:
        tid, title = str(s.get("id") or ""), str(s.get("title") or s.get("slug") or "")
        task = f"Cloud fill ticket {tid}: {title}".replace("\u2014", ",").replace("\u2013", ",")[:400]
        cmd = [sys.executable, str(deleg), "add", "--task", task, "--task-type", "code-change", "--bot", "Codex Cloud",
               "--tool", "cloud.sh (codex cloud exec)", "--delegated-by", "Cloud fill (tools/cloud_fill.py)",
               "--evidence", str(s.get("folder") or tid)[:400]]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, cwd=str(queue))
            m = re.search(r"D-\d{4,}", (r.stdout or "") + (r.stderr or ""))
            if log:
                log(tid or "watchdog", "cloud-fill-delegation", m.group() if m else f"ERR {r.returncode}")
        except (OSError, subprocess.SubprocessError) as error:
            if log:
                log(tid or "watchdog", "cloud-fill-delegation-error", f"{type(error).__name__}: {error}")


def maybe_fill(queue: Path, log=None, dry_run: bool = False, now: dt.datetime | None = None,
               home: Path | None = None, fetch_blobs=None, fetch_prs=None, cap: int | None = None,
               live: int | None = None, force: bool = False, catalog=None) -> dict:
    import overnight_topup as ot
    queue = Path(queue)
    home = Path(home) if home else Path.home()
    when = ot.now_et(now)
    out = {"action": "skip", "reason": "", "staged": [], "depth": 0, "target": 0}
    if any((queue / f).exists() for f in ("PAUSED", "MEETING_PAUSE", "CUTOFF")):
        out["reason"] = "paused"
        return out
    unhealthy, why = apply_path_unhealthy(queue, now=when)
    if unhealthy and not force:
        out["reason"] = why
        return out
    st = _state(queue)
    if not force and st.get("last_epoch") and when.timestamp() - float(st["last_epoch"]) < COOLDOWN_SEC:
        out["reason"] = "cooldown"
        return out
    cap_v = cap if cap is not None else cloud_cap(queue)
    depth = cloud_depth(queue)
    target = target_depth(queue, cap_v)
    out["depth"], out["target"] = depth, target
    if depth >= target:
        out["action"] = "ok"
        out["reason"] = f"cloud staged depth {depth} >= target {target}"
        return out
    day = (when - dt.timedelta(hours=6)).strftime("%Y-%m-%d")  # 6 AM to 6 AM window
    done_today = int((st.get("by_day") or {}).get(day) or 0)
    if done_today >= DAILY_CAP and not force:
        out["action"] = "ok"
        out["reason"] = f"daily cap {DAILY_CAP} reached ({done_today} staged today)"
        return out
    need = min(MAX_PER_CALL, target - depth, DAILY_CAP - done_today if not force else MAX_PER_CALL)
    # Dec 4 2026 (Rodney 9:10 PM, zombie-loop fix): open cloud delegations stay below the measured cloud
    # concurrency and nothing stages above the global pending ceiling (tools/delegation_throttle.py). Applies to --force too.
    try:
        import delegation_throttle as dt_
        room, why_t = dt_.allowance(queue, "cloud")
    except Exception as error:  # noqa: BLE001 - fail closed: no throttle reading, no staging
        room, why_t = 0, f"throttle unavailable ({type(error).__name__})"
    out["throttle"] = why_t
    if room <= 0:
        out["action"] = "ok"
        out["reason"] = f"throttled: {why_t}"
        return out
    need = min(need, room)
    taken = covered_by_tasks(queue, home)
    prior = set(st.get("staged_paths") or [])
    picks: list[dict] = []
    # Dec 4 2026 (Rodney 9:01 PM directives + 9:10 PM "only verified revenue and product work"): while
    # CLOUD_FILL_GOALS_ONLY exists, untested-file coverage filler is not staged; only goal-driven items are.
    # Revert: rename the CLOUD_FILL_GOALS_ONLY file.
    goals_only = (queue / "CLOUD_FILL_GOALS_ONLY").exists() and fetch_blobs is None
    for repo in (() if goals_only else REPOS):
        blobs = list_blobs(repo, fetch=fetch_blobs)
        prs = open_pr_paths(repo, fetch=fetch_prs)
        cands = [
            (p, s) for p, s in untested_files(blobs)
            if p not in prs and f"{repo}:{p}" not in prior and p not in taken
        ]
        picks.append({"repo": repo, "files": cands})
    # Round-robin across repos so both envs stay busy.
    chosen: list[tuple[str, tuple[str, int]]] = []
    i = 0
    while len(chosen) < need and any(i < len(p["files"]) for p in picks):
        for p in picks:
            if i < len(p["files"]) and len(chosen) < need:
                chosen.append((p["repo"], p["files"][i]))
        i += 1
    if not chosen:
        # Coverage of listed source files is complete: this is not a bottleneck.
        # Fall back to any remaining goal-driven cloud work, or log a quiet covered event.
        goal_specs = build_goal_specs(queue, need, prior, catalog=catalog)
        if not goal_specs and catalog is None and fetch_blobs is None:
            # t1900u: an exhausted catalog is refilled from open goal-linked issues before the lane goes idle.
            try:
                refreshed = refresh_goal_catalog(queue, prior=prior)
                if log and refreshed.get("added"):
                    log("watchdog", "cloud-fill-catalog", f"added {refreshed['added']} goal items from open issues")
                goal_specs = build_goal_specs(queue, need, prior)
            except Exception as error:  # noqa: BLE001
                if log:
                    log("watchdog", "cloud-fill-catalog-error", f"{type(error).__name__}: {error}")
        if goal_specs:
            goal_specs = [s for s in goal_specs if has_acceptance_tests(s)]
            staged = ot.stage_specs(queue, goal_specs, want_minutes=10 ** 6, log=log, dry_run=dry_run,
                                    when=when, max_jobs=need)
            out["staged"] = [s["id"] for s in staged]
            out["action"] = "fallback" if staged else "covered"
            out["reason"] = "source coverage complete; " + (
                f"staged {len(staged)} goal-driven cloud tickets" if staged else "no unused goal-driven cloud work"
            )
            if staged and not dry_run:
                _log_delegations(queue, staged, log)
                st["staged_paths"] = sorted(prior | {s.get("goal_key") or s.get("id") for s in goal_specs})
                st["last_epoch"] = when.timestamp()
                by_day = st.setdefault("by_day", {})
                by_day[day] = int(by_day.get(day) or 0) + len(staged)
                (queue / STATE_REL).parent.mkdir(parents=True, exist_ok=True)
                (queue / STATE_REL).write_text(json.dumps(st, indent=2) + "\n")
            if log:
                log("watchdog", "cloud-fill-fallback" if staged else "cloud-fill-covered", out["reason"])
            return out
        out["action"] = "ok"
        out["reason"] = "all listed source files already have tests or coverage tickets"
        if not dry_run and fetch_blobs is None:
            # t1909u: the covered path never stamped last_epoch, so the 15-min cooldown never applied and every
            # guardian tick (~3 min) re-listed both repo trees, PRs and issues through gh for the same answer.
            st["last_epoch"] = when.timestamp()
            try:
                (queue / STATE_REL).parent.mkdir(parents=True, exist_ok=True)
                (queue / STATE_REL).write_text(json.dumps(st, indent=2) + "\n")
            except OSError:
                pass
        if log:
            log("watchdog", "cloud-fill-covered", out["reason"])
        return out
    specs = []
    for repo in REPOS:
        files = [f for r, f in chosen if r == repo]
        specs.extend(build_specs(repo, files, len(files)))
    specs = [s for s in specs if has_acceptance_tests(s)]
    staged = ot.stage_specs(queue, specs, want_minutes=10 ** 6, log=log, dry_run=dry_run,
                            when=when, max_jobs=need)
    out["staged"] = [s["id"] for s in staged]
    out["action"] = "staged" if staged else "none"
    out["reason"] = f"cloud depth {depth} < target {target}; staged {len(staged)}"
    if staged and not dry_run:
        _log_delegations(queue, staged, log)
        st["staged_paths"] = sorted(prior | {f"{r}:{f[0]}" for r, f in chosen})
        st["last_epoch"] = when.timestamp()
        by_day = st.setdefault("by_day", {})
        by_day[day] = int(by_day.get(day) or 0) + len(staged)
        (queue / STATE_REL).parent.mkdir(parents=True, exist_ok=True)
        (queue / STATE_REL).write_text(json.dumps(st, indent=2) + "\n")
        try:
            import promote_next_queue
            promote_next_queue.promote(queue, log=log)
        except Exception as error:  # noqa: BLE001
            if log:
                log("watchdog", "cloud-fill-promote-error", f"{type(error).__name__}: {error}")
    if log:
        log("watchdog", "cloud-fill", out["reason"] + f" ids={','.join(out['staged'])}")
    return out


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)

    def log(task, event, detail):
        print(f"{task}\t{event}\t{detail}", flush=True)

    res = maybe_fill(Path(args.queue), log=log, dry_run=args.dry_run, force=args.force)
    print(json.dumps({k: v for k, v in res.items()}, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
