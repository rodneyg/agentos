#!/usr/bin/env python3
"""Discovery stage: mine real signals when eligible work is below the floor.

An empty queue is a discovery failure, not proof that useful work does not exist
(Rodney, Nov 20 2026 4:36 PM ET). This module gathers candidates from GitHub,
Linear (if a key is present), unanswered threads, unexhausted job sources,
RESULT.md next steps, the launch list, and findings dropped into
~/agent-queue/handoffs/. Each candidate gets a value score
(impact * likelihood / cost), a Purpose, an Outcome, and a VERIFY line.

Nothing that sends in Rodney's name, applies on a signed-in session, or makes a
purchase is auto-queued. Those stay in the report as blocked. Reading and
analysis route to LANE=gemini; code to Codex (gpt-6.2-sol); applications to
terra; screen only when needed.

Used by headless_guard.generate and as `python3 tools/discover.py --stage`.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

QUEUE_DEFAULT = Path.home() / "agent-queue"
HOME_DEFAULT = Path.home()
BOARD = "1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90"
ALERT_KIND = "DISCOVERY"
ALERT_COOLDOWN_SEC = 30 * 60
FLOOR_DEFAULT = 8
STAGE_CAP = 12

CORE_REPOS = (
    ("rodneyg/SafeDose", "SafeDose", "safedose"),
    ("rodneyg/vouch", "Vouch", "vouch"),
    ("rodneyg/ScreenHawk", "ScreenHawk", "screenhawk"),
    ("rodneyg/Phantom", "Phantom", "phantom"),
    ("rodneyg/TempleToss", "TempleToss", "templetoss"),
)


def _build_repos():
    """Core five plus every loop product in ~/agent-queue/products.tsv (Nov 20 2026 6:56 PM ET:
    the Reddit analyzer, TikTok site and others were skipped because this list was hard-coded)."""
    repos = list(CORE_REPOS)
    try:
        import products_registry
        have = {r[0].lower() for r in repos}
        for repo, area, product in products_registry.repo_tuples():
            if repo.lower() not in have:
                have.add(repo.lower())
                repos.append((repo, area, product))
    except Exception:
        pass
    return tuple(repos)


REPOS = _build_repos()
RESERVED_SAFEDOSE_PRS = {474, 477, 478, 481, 483, 484, 485, 486, 487, 489, 493}
# Standing rule (Nov 26 2026): green-CI PRs merge without review in every repo,
# including Safe, SafeAPI and phantom-audio-lab. Spending and security changes
# still need Rodney's approval. Never use gh pr merge --auto.
NO_AUTO_MERGE_REPOS = set()
NO_AUTO_MERGE_PRODUCTS = set()
ACTIVE_INTERVIEW = {
    "company-11", "company-08", "company-08 health", "company-01", "company-02", "company-03", "company-07", "company-04",
    "Person-01", "person-01", "formerco", "partnerco",
}
SKIP_ISSUE = re.compile(
    r"jsdoc|documentation|roadmap|comprehensive product|SAFE_DOSE_REPORT|"
    r"personalized dosage recommendation|compliance planning",
    re.I,
)
BLOCKED_CATEGORIES = {"send", "apply-signed-in", "purchase", "interview-prep"}
JOB_SOURCES = [
    ("src-yc-workatastartup", "YC Work at a Startup", "https://www.workatastartup.com"),
    ("src-weworkremotely-remoteok", "We Work Remotely and Remote OK", "public remote job boards"),
    ("src-security-privacy-careers", "security and privacy career pages", "public ATS and career pages"),
    ("src-data-analytics-bi-careers", "data, analytics, and BI career pages", "public ATS and career pages"),
    ("src-healthtech-exclude-active", "health-tech ATS excluding active-interview companies", "public ATS boards"),
]
INBOX_DIRS = (
    "handoffs/discover-inbox",
    "handoffs/opportunity",
    "handoffs/revenue",
    "handoffs/system-fix",
)
SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(text: str, limit: int = 32) -> str:
    s = SLUG_RE.sub("-", (text or "").lower()).strip("-")
    return s[:limit].strip("-") or "item"


def normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def stamp_et() -> str:
    import datetime as dt
    return dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M ET")


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------
@dataclass
class Signal:
    source: str
    title: str
    purpose: str
    outcome: str
    verify: str
    kind: str = "system"
    area: str = "System"
    repo: str = ""
    product: str = ""
    keys: list = field(default_factory=list)
    category: str = "analysis"  # analysis, code, apply, draft, send, purchase, screen, apply-signed-in
    url: str = ""
    body_extra: str = ""
    estimate: int = 25
    impact: float = 3.0
    likelihood: float = 0.6
    cost: float = 2.0


@dataclass
class Candidate:
    slug: str
    title: str
    purpose: str
    outcome: str
    verify: str
    area: str
    kind: str
    keys: list
    source: str
    lane: str
    model: str
    score: float
    impact: float
    likelihood: float
    cost: float
    value: str
    auto_queue: bool
    block_reason: str = ""
    repo: str = ""
    product: str = ""
    estimate: int = 25
    category: str = "analysis"
    url: str = ""
    body_extra: str = ""

    def to_spec(self) -> dict:
        body = (
            f"Purpose: {self.purpose}\n"
            f"Outcome: {self.outcome}\n"
            f"VERIFY: {self.verify}\n"
            f"Score: {self.score:.2f} (impact {self.impact:.1f} x likelihood {self.likelihood:.2f} "
            f"/ cost {self.cost:.1f}). Source: {self.source}. Lane: {self.lane}"
            f"{' / ' + self.model if self.model else ''}.\n\n"
        )
        if self.url:
            body += f"Signal URL: {self.url}\n\n"
        body += (self.body_extra.rstrip() + "\n\n") if self.body_extra else ""
        body += (
            "Do not send anything in Rodney's name, apply on a signed-in session, or make a purchase. "
            "If this task is a draft, write evidence/draft.md and stop. No interview prep. No filler "
            "write-up beyond RESULT.md, evidence/, and the named Outcome. When a PR in this repo is green (checks passing, mergeable, not a draft), squash-merge it with `gh pr merge --squash` (never `--auto`, never ask Rodney to merge). If checks are red, fix them first. Never "
            "contact Person-02. Exclude Company-11, Company-01, Company-02, Company-03, Company-04, Company-08, FormerCo, PartnerCo, and Person-01. "
            + "Outreach voice (Rodney, t1415u, from the Person-33 anecdote): open with the concrete reason for writing, in Rodney's plain voice, short and specific, no compliments. Never open with 'your post on X caught my eye', 'I came across your', 'I was impressed by' or 'I hope this finds you well', never summarize the recipient's own content back to them, and never send a job ask to an individual engineer at a company Rodney applied to (recruiters and hiring managers for a stated open role only). Check each draft with python3 ~/agent-queue/tools/copy_gate.py spam --body-file FILE." + "\n"
        )
        return {
            "slug": self.slug,
            "title": self.title,
            "area": self.area,
            "repo": self.repo,
            "product": self.product,
            "kind": self.kind,
            "estimate": self.estimate,
            "model": self.model or "gpt-6.2-sol",
            "lane": self.lane,
            "keys": list(self.keys),
            "body": body,
            "value": self.value,
            "score": self.score,
            "purpose": self.purpose,
            "outcome": self.outcome,
            "verify_line": self.verify,
        }


@dataclass
class Report:
    candidates: list = field(default_factory=list)
    blocked: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    why: str = ""
    source_notes: list = field(default_factory=list)

    @property
    def auto(self) -> list:
        return [c for c in self.candidates if c.auto_queue]

    def top_summary(self, n: int = 5) -> str:
        rows = sorted(self.auto, key=lambda c: c.score, reverse=True)[:n]
        return "; ".join(f"{c.slug}={c.score:.2f}" for c in rows) or "none"


# ---------------------------------------------------------------------------
# Scoring, routing, gates
# ---------------------------------------------------------------------------
def score_value(impact: float, likelihood: float, cost: float) -> float:
    cost = cost if cost > 0 else 1.0
    return round((impact * likelihood) / cost, 2)


def value_letter(impact: float, category: str) -> str:
    if category in {"draft", "reply"} and impact >= 4.5:
        return "A"
    if impact >= 4.5:
        return "A"
    if impact >= 3.5 or category in {"code", "apply", "draft"}:
        return "B"
    if category in {"audit", "maintenance"} or impact <= 2.0:
        return "D"
    return "C"


def route_lane(category: str, kind: str = "") -> tuple[str, str]:
    """Cheapest proven lane that can verify this kind of work."""
    cat = (category or "").lower()
    kind = (kind or "").lower()
    if cat in BLOCKED_CATEGORIES:
        return "held", ""
    if cat in {"analysis", "read", "research", "synthesis", "log", "scout", "source"}:
        return "gemini", ""
    if cat in {"apply"} or kind == "apply":
        return "headless", "gpt-6.1-terra"
    if cat in {"screen", "signed-in"}:
        return "screen", ""
    if cat in {"code", "pr", "issue", "ci", "merge"} or kind in {"pr", "issue", "merge"}:
        return "headless", "gpt-6.2-sol"
    if cat in {"draft", "reply"}:
        return "gemini", ""
    return "headless", "gpt-6.2-sol"


def block_reason(category: str, title: str = "", company: str = "") -> str:
    cat = (category or "").lower()
    blob = f"{title} {company}".lower()
    if any(name in blob for name in ACTIVE_INTERVIEW):
        return "active-interview company is excluded"
    if "Person-02" in blob or re.search(r"\bcontact02\b", blob) and "person-02" in blob:
        return "Person-02 is never contacted"
    if cat == "send":
        return "sends in Rodney's name are not auto-queued"
    if cat == "apply-signed-in":
        return "signed-in session applies are not auto-queued"
    if cat == "purchase":
        return "purchases are not auto-queued (need an order card)"
    if cat == "interview-prep":
        return "interview prep is not allowed"
    if cat == "screen":
        return "screen or signed-in browser work is not auto-queued; hand to Instinct after approval"
    return ""


def build_candidate(sig: Signal) -> Candidate:
    reason = block_reason(sig.category, sig.title)
    lane, model = route_lane(sig.category, sig.kind)
    auto = reason == "" and lane not in {"held", "screen"}
    if not auto and not reason:
        reason = f"lane {lane} is not auto-queued"
        lane = lane or "held"
    sc = score_value(sig.impact, sig.likelihood, sig.cost)
    keys = list(sig.keys) or [f"{sig.source}:{normalize(sig.title)[:60]}"]
    keybit = slugify(keys[0], 28)
    slug = slugify(f"{sig.source}-{keybit}-{sig.title}", 48)
    return Candidate(
        slug=slug,
        title=sig.title,
        purpose=sig.purpose,
        outcome=sig.outcome,
        verify=sig.verify,
        area=sig.area,
        kind=sig.kind,
        keys=keys,
        source=sig.source,
        lane=lane if auto else (lane or "held"),
        model=model,
        score=sc,
        impact=sig.impact,
        likelihood=sig.likelihood,
        cost=sig.cost,
        value=value_letter(sig.impact, sig.category),
        auto_queue=auto,
        block_reason=reason,
        repo=sig.repo,
        product=sig.product,
        estimate=sig.estimate,
        category=sig.category,
        url=sig.url,
        body_extra=sig.body_extra,
    )


# ---------------------------------------------------------------------------
# History / dedupe
# ---------------------------------------------------------------------------
HISTORY_WINDOW_H = 36.0  # completed or failed issue/PR keys only block this long
FAILED_STATUS = re.compile(r"(?im)^STATUS:\s*(FAILED|BLOCKED)\b")
SUCCESS_STATUS = re.compile(r"(?im)^STATUS:\s*SUCCESS\b")


def failed_and_done_keys(queue: Path, home: Path, now=None, window_h: float = HISTORY_WINDOW_H) -> tuple[set, set, set]:
    """Return (done_keys, failed_keys, title_norms) from tickets and events.

    Keys still sitting in ready/, next-queue/, held/, parked/, or a live home
    folder always count as done (do not restage work that is already queued).
    Completed or failed history only blocks for `window_h` hours (default 36).
    Overnight, forever-done keys made 14 still-open SafeDose issues and failing
    PRs report as 0 auto-queueable even though the earlier tasks had finished.
    """
    import time as _time
    done: set[str] = set()
    failed: set[str] = set()
    titles: set[str] = set()
    now_ts = _time.time() if now is None else (now if isinstance(now, (int, float)) else now.timestamp())
    cutoff = now_ts - float(window_h) * 3600
    current_roots = [
        home,
        queue / "ready",
        queue / "next-queue",
        queue / "held",
        queue / "parked",
    ]
    history_roots = [
        queue / "completed",
        queue / "failed",
        queue / "superseded",
        queue / "next-queue" / "dropped",
    ]
    key_re = re.compile(r"(issue:[a-z0-9-]+:\d+|pr:[a-z0-9-]+:\d+|src:[a-z0-9-]+|handoff:[a-z0-9-]+)", re.I)

    def _mtime(path: Path) -> float:
        try:
            res = path / "RESULT.md" if path.is_dir() else path
            if res.is_file():
                return res.stat().st_mtime
            return path.stat().st_mtime
        except OSError:
            return now_ts

    def _ingest(path: Path, historical: bool) -> None:
        name = path.name
        if not (name.startswith("T-") or name.startswith("OS-")):
            return
        if historical and _mtime(path) < cutoff:
            return
        titles.add(normalize(name))
        res = path / "RESULT.md" if path.is_dir() else None
        body = ""
        is_failed = False
        if res is not None and res.is_file():
            try:
                body = res.read_text(encoding="utf-8", errors="replace")[:8000]
            except OSError:
                body = ""
            is_failed = bool(FAILED_STATUS.search(body))
            titles.add(normalize(body.splitlines()[0] if body else ""))
        target = failed if is_failed else done
        for m in key_re.finditer(name + " " + body[:2000]):
            target.add(m.group(1).lower())
        if not body:
            for m in key_re.finditer(name):
                done.add(m.group(1).lower())

    for root in current_roots:
        try:
            # list() forces the directory read inside the try: iterdir() is lazy, so a missing
            # root (for example next-queue/dropped on a fresh queue) raised FileNotFoundError
            # outside the handler and crashed the whole discovery pass (COS audit Nov 20 2026).
            iterator = list(root.iterdir())
        except OSError:
            continue
        for path in iterator:
            if not path.is_dir():
                continue
            # Home folders with RESULT.md are history, not live queue.
            hist = (root == home and (path / "RESULT.md").is_file())
            _ingest(path, historical=hist)

    for root in history_roots:
        try:
            iterator = list(root.iterdir())
        except OSError:
            continue
        for path in iterator:
            _ingest(path, historical=True)

    events = queue / "events.log"
    if events.is_file():
        try:
            lines = events.read_text(encoding="utf-8", errors="replace").splitlines()[-8000:]
        except OSError:
            lines = []
        for line in lines:
            if "RUN_FAILED" not in line and "verdict=FAIL" not in line:
                continue
            # "2026-11-20 20:01:16 ET\t..." — skip old failure events outside the window.
            stamp = line.split("\t", 1)[0].replace(" ET", "").strip()
            try:
                ev = dt.datetime.strptime(stamp[:19], "%Y-%m-%d %H:%M:%S").timestamp()
            except ValueError:
                ev = now_ts
            if ev < cutoff:
                continue
            for m in key_re.finditer(line):
                failed.add(m.group(1).lower())
    return done, failed, titles


def is_duplicate(sig: Signal, index: dict | None, done: set, failed: set, titles: set, used: set) -> str:
    keys = [k.lower() for k in (sig.keys or [])]
    for key in keys:
        if key in used:
            return f"dup key already chosen this pass: {key}"
        if key in failed:
            return f"dup failed history: {key}"
        if key in done:
            return f"dup done history: {key}"
        if index:
            if key in index.get("keys", set()) or key in index.get("slugs", set()):
                return f"dup queue index: {key}"
            slugs = index.get("slugs", set())
            tokens = [key]
            if key.startswith("issue:") and key.count(":") == 2:
                _, product, num = key.split(":")
                tokens.append(f"{product}-issue-{num}")
            if key.startswith("pr:") and key.count(":") == 2:
                _, product, num = key.split(":")
                tokens.extend([f"{product}-pr{num}", f"{product}-pr-{num}"])
            for token in tokens:
                if len(token) < 10:
                    continue
                for existing in slugs:
                    if token == existing or existing.endswith("-" + token) or f"-{token}-" in existing or f"-{token}" in existing:
                        return f"dup queue index slug: {token} in {existing}"
    norm = normalize(sig.title)
    if norm and len(norm) >= 40 and (norm in titles or (index and norm in index.get("titles", set()))):
        return "dup title"
    slug = slugify(f"{sig.source}-{sig.product or sig.area}-{sig.title}", 48)
    if index:
        slugs = index.get("slugs", set())
        if slug in slugs or any(s.endswith("-" + slug) or f"-{slug}-" in s for s in slugs):
            return f"dup slug: {slug}"
    return ""


# ---------------------------------------------------------------------------
# Source miners (each accepts an optional injected list)
# ---------------------------------------------------------------------------
def _run_cmd(args: list[str], timeout: int = 40) -> str:
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def _gh_json(args: list[str]):
    raw = _run_cmd(["gh"] + args)
    if not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else data


def classify_pr(item: dict, product: str = "", repo: str = "") -> str:
    """'fix' if checks failed or the PR conflicts, 'merge' if it is green and mergeable, else 'skip'.

    Drafts and reserved SafeDose PRs are skipped. Green PRs are system work: merge when CI is green,
    do not ask Rodney (standing rule, TASK_RULES.md).
    """
    number = int(item.get("number") or 0)
    if not number or not (item.get("title") or "").strip():
        return "skip"
    if product == "safedose" and number in RESERVED_SAFEDOSE_PRS:
        return "skip"
    if (product or "").lower() in NO_AUTO_MERGE_PRODUCTS or (repo or "").lower() in NO_AUTO_MERGE_REPOS:
        return "skip"
    if item.get("isDraft") or item.get("is_draft") or item.get("draft"):
        return "skip"
    fails = []
    for check in item.get("statusCheckRollup") or []:
        if not isinstance(check, dict):
            continue
        conclusion = (check.get("conclusion") or check.get("state") or "").upper()
        if conclusion in {"FAILURE", "FAILED", "ERROR"}:
            fails.append(check.get("name") or check.get("context") or "check")
    conflict = (item.get("mergeable") or "").upper() in {"CONFLICTING", "DIRTY"}
    if fails or conflict:
        return "fix"
    return "merge"


def _ship_hold(repo: str, pr: dict | None = None, fix: bool = False) -> str:
    """Dec 5 2026 (Rodney t2360u): do not generate merge/fix/issue-PR tickets whose merge would not ship.
    Uses pr_sweep's ship gate (config/pr_sweep_gate.json). Returns a reason or ''. Never raises."""
    try:
        tools = str(QUEUE_DEFAULT / "tools")
        if tools not in sys.path:
            sys.path.insert(0, tools)
        import pr_sweep
        if fix and not pr_sweep._gate_cfg(QUEUE_DEFAULT).get("fix_staging_enabled"):
            return "fix staging paused"
        return pr_sweep.ship_gate_reason(QUEUE_DEFAULT, repo, pr=pr) or ""
    except Exception:  # noqa: BLE001
        return ""


def fetch_github(injected=None) -> tuple[list[Signal], str]:
    if injected is not None:
        return list(injected), "github: injected"
    out: list[Signal] = []
    notes = []
    for repo, area, product in REPOS:
        issues = _gh_json([
            "issue", "list", "-R", repo, "--state", "open", "--limit", "30",
            "--json", "number,title",
        ])
        prs = _gh_json([
            "pr", "list", "-R", repo, "--state", "open", "--limit", "40",
            "--json", "number,title,body,mergeable,isDraft,statusCheckRollup,closingIssuesReferences",
        ])
        covered: set[int] = set()
        for pr in prs or []:
            for ref in pr.get("closingIssuesReferences") or []:
                try:
                    covered.add(int(ref.get("number")))
                except (TypeError, ValueError):
                    pass
            text = f"{pr.get('title') or ''} {(pr.get('body') or '')[:3000]}"
            for m in re.finditer(r"(?:#|issue[\s-]*)(\d{1,4})\b", text, re.I):
                covered.add(int(m.group(1)))
        for item in issues or []:
            number = int(item.get("number") or 0)
            title = (item.get("title") or "").strip()
            if not number or not title or SKIP_ISSUE.search(title) or number in covered:
                continue
            if _ship_hold(repo):
                continue
            out.append(Signal(
                source="github",
                title=f"{area}: fix or implement GitHub issue #{number} ({title})",
                purpose=f"Close a real open {area} issue so the product moves, not a recycled audit.",
                outcome=f"Either pr.tsv status already-done with the fixing commit, or a PR for {repo}#{number} that is green and squash-merged.",
                verify=f"gh issue view {number} -R {repo} still open only if pr.tsv says already-done; otherwise gh pr view shows the new PR and checks are not failing.",
                kind="pr",
                area=area,
                repo=repo,
                product=product,
                keys=[f"issue:{product}:{number}", f"{product}-issue-{number}"],
                category="code",
                url=f"https://github.com/{repo}/issues/{number}",
                body_extra=(
                    f"Repo {repo}. In a fresh clone under this folder, implement or confirm GitHub issue "
                    f"#{number}: {title}. Keep the diff small, add or update tests, run lint, typecheck, "
                    f"tests and web build. If already fixed on main, write pr.tsv status already-done. "
                    f"Otherwise open ONE PR with the mandatory 5-part body and run "
                    f"`python3 ~/agent-queue/tools/pr_body_check.py`. When checks are green, squash-merge with `gh pr merge --squash` (never `--auto`)."
                    f"{' Leave reserved SafeDose PRs #474 #477 #478 #481 #483 #484 #485 #486 #487 #489 #493 alone.' if product == 'safedose' else ''}"
                ),
                estimate=30,
                impact=4.6,
                likelihood=0.7,
                cost=1.5,
            ))
        fail_n = 0
        merge_n = 0
        for item in prs or []:
            number = int(item.get("number") or 0)
            title = (item.get("title") or "").strip()
            action = classify_pr(item, product, repo=repo)
            if action == "skip":
                continue
            if _ship_hold(repo, item, fix=(action != "merge")):
                continue
            if action == "merge":
                merge_n += 1
                out.append(Signal(
                    source="github",
                    title=f"{area}: squash-merge green PR #{number} ({title})",
                    purpose=f"CI is green on an open {area} PR; the system merges it (never ask Rodney to merge).",
                    outcome=f"PR {repo}#{number} squash-merged with `gh pr merge --squash` (never --auto).",
                    verify=f"gh pr view {number} -R {repo} --json state -q .state is MERGED.",
                    kind="pr",
                    area=area,
                    repo=repo,
                    product=product,
                    keys=[f"pr:{product}:{number}:merge", f"{product}-pr{number}-merge"],
                    category="merge",
                    url=f"https://github.com/{repo}/pull/{number}",
                    body_extra=(
                        f"Repo {repo}. PR #{number} has no failing checks and is not conflicting. "
                        f"Confirm `gh pr checks {number} -R {repo}` is green and the PR is not a draft, "
                        f"then `gh pr merge {number} -R {repo} --squash` (never `--auto`). "
                        f"If checks have gone red, fix them first, then merge."
                    ),
                    estimate=15,
                    impact=5.0,
                    likelihood=0.9,
                    cost=1.0,
                ))
                continue
            fail_n += 1
            fails = []
            for check in item.get("statusCheckRollup") or []:
                if not isinstance(check, dict):
                    continue
                conclusion = (check.get("conclusion") or check.get("state") or "").upper()
                if conclusion in {"FAILURE", "FAILED", "ERROR"}:
                    fails.append(check.get("name") or check.get("context") or "check")
            fail_list = ", ".join(fails[:8]) or "merge conflict"
            out.append(Signal(
                source="github",
                title=f"{area}: fix failing checks or conflicts on PR #{number} ({title})",
                purpose=f"Turn an already-opened {area} PR into a mergeable, green PR so prior work is not wasted.",
                outcome=f"PR {repo}#{number} is green (or already was) and squash-merged with `gh pr merge --squash`.",
                verify=f"gh pr checks {number} -R {repo} shows no failing checks, and mergeable is not CONFLICTING.",
                kind="pr",
                area=area,
                repo=repo,
                product=product,
                keys=[f"pr:{product}:{number}", f"{product}-pr{number}-fix-checks"],
                category="code",
                url=f"https://github.com/{repo}/pull/{number}",
                body_extra=(
                    f"Repo {repo}. PR #{number} is failing or conflicting: {fail_list}. Check out the "
                    f"PR branch in a fresh clone, fix with a small diff and tests, push, and when checks are green "
                    f"squash-merge with `gh pr merge --squash` (never `--auto`). Mandatory PR format if you edit the body."
                    f"{' Leave reserved SafeDose PRs alone.' if product == 'safedose' else ''}"
                ),
                estimate=25,
                impact=5.0,
                likelihood=0.8,
                cost=1.5,
            ))
        notes.append(f"{product}: {len(issues or [])} open issues, {len(prs or [])} open PRs, {fail_n} failing/conflict, {merge_n} green-to-merge")
    return out, "github: " + "; ".join(notes) if notes else "github: no data"


def fetch_linear(injected=None) -> tuple[list[Signal], str]:
    if injected is not None:
        return list(injected), "linear: injected"
    # Rodney, Nov 20 2026 9:17 PM ET: "don't use linear". Linear is a frozen archive and is
    # never a discovery source, even if a key shows up in the environment.
    return [], "linear: disabled (Rodney Nov 20 9:17 PM ET, do not use Linear)"
    key = os.environ.get("LINEAR_API_KEY") or os.environ.get("LINEAR_KEY") or ""
    if not key:
        return [], "linear: skipped (no LINEAR_API_KEY)"
    query = {
        "query": (
            "query { issues(filter: { state: { type: { in: [\"backlog\", \"unstarted\", \"started\"] } } }, "
            "first: 25) { nodes { id identifier title url description state { name type } } } }"
        )
    }
    try:
        proc = subprocess.run(
            ["curl", "-sS", "-X", "POST", "https://api.linear.app/graphql",
             "-H", "Content-Type: application/json",
             "-H", f"Authorization: {key}",
             "--data", json.dumps(query)],
            capture_output=True, text=True, timeout=25,
        )
        data = json.loads(proc.stdout or "{}")
    except Exception as error:  # noqa: BLE001
        return [], f"linear: error {type(error).__name__}"
    nodes = (((data.get("data") or {}).get("issues") or {}).get("nodes") or [])
    out = []
    for node in nodes:
        ident = node.get("identifier") or ""
        title = (node.get("title") or "").strip()
        if not ident or not title:
            continue
        if SKIP_ISSUE.search(title):
            continue
        low = title.lower()
        cat = "code" if any(w in low for w in ("fix", "pr", "bug", "implement", "build")) else "analysis"
        impact = 3.8 if cat == "code" else 3.0
        cost = 2.0 if cat == "code" else 1.0
        out.append(Signal(
            source="linear",
            title=f"Linear {ident}: {title}",
            purpose=f"Clear a real Linear backlog item ({ident}) that is already prioritized.",
            outcome=f"evidence/report.md states what was done for {ident} and either a PR URL, a draft, or a verified already-done reason.",
            verify=f"RESULT.md names {ident} and evidence/ contains a PR URL, already-done commit, or a concrete blocker with a source link.",
            kind="pr" if cat == "code" else "system",
            area="Linear",
            keys=[f"linear:{ident.lower()}"],
            category=cat,
            url=node.get("url") or "",
            body_extra=(
                f"Work Linear issue {ident}: {title}. Read the Linear description (url above) and do the "
                f"smallest verifiable slice. Do not close the Linear issue unless this TASK.md says to. "
                f"No sends, no purchases."
            ),
            estimate=25,
            impact=impact,
            likelihood=0.55,
            cost=cost,
        ))
    return out, f"linear: {len(nodes)} backlog nodes, {len(out)} candidates"



def is_linkedin_draft_skip(row: dict) -> bool:
    """Fallback if stage_linkedin_instinct_replies cannot be imported."""
    source = (row.get("source") or "") + " " + (row.get("link") or "")
    return "linkedin" in source.lower()


def fetch_replies(queue: Path, injected=None) -> tuple[list[Signal], str]:
    if injected is not None:
        return list(injected), "replies: injected"
    path = queue / "opportunities-seen.tsv"
    if not path.is_file():
        return [], "replies: no opportunities-seen.tsv"
    out = []
    try:
        with path.open(encoding="utf-8", errors="replace", newline="") as fh:
            rows = list(csv.DictReader(fh, delimiter="\t"))
    except OSError:
        return [], "replies: could not read opportunities-seen.tsv"
    pending = 0
    for row in rows:
        action = (row.get("action") or "").strip().lower()
        if action not in {"needs-rodney", "recorded", "open", "unanswered"}:
            continue
        if action == "recorded" and (row.get("task") or "").strip():
            # already captured by a task; only keep explicit needs-rodney / unanswered
            if action == "recorded":
                continue
        pending += 1
        person = (row.get("person") or "").strip()
        company = (row.get("company") or "").strip()
        role = (row.get("role") or "").strip()
        link = (row.get("link") or "").strip()
        source = (row.get("source") or "thread").strip()
        if block_reason("draft", f"{person} {company} {role}", company):
            continue
        if not person and not company:
            continue
        # Already handled: another opportunities-seen row for this person or link was sent.
        already_sent = False
        person_n = normalize(person)
        link_n = (link or "").strip()
        for other in rows:
            act = (other.get("action") or "").strip().lower()
            if act != "sent":
                continue
            if person_n and normalize(other.get("person") or "") == person_n:
                already_sent = True
                break
            if link_n and (other.get("link") or "").strip() == link_n:
                already_sent = True
                break
        if already_sent:
            continue
        # Also skip if a ticket already sent a LinkedIn or mail reply naming this person today-ish.
        if person_n and any(person_n and person_n in normalize(r.get("person") or "") and (r.get("action") or "").lower() == "sent" for r in rows):
            continue
        # Unanswered LinkedIn threads are not draft-only work. They are staged as
        # Instinct reply-and-book tasks (Rodney, Nov 20, 2026, 9:15 PM ET).
        try:
            from stage_linkedin_instinct_replies import should_skip_draft_signal
            if should_skip_draft_signal(row, rows):
                continue
        except Exception:
            if is_linkedin_draft_skip(row):
                continue
        # Non-LinkedIn unanswered threads stay draft only. Never send from discover.
        who = person or company or "unknown"
        out.append(Signal(
            source="replies",
            title=f"Draft a reply to {who}" + (f" at {company}" if company and person else "") + (f" re {role}" if role else ""),
            purpose="A real unanswered recruiter or customer thread is waiting; a ready draft lets Rodney approve a send quickly.",
            outcome=f"evidence/draft.md with a short reply to {who}, plus a one-line recommendation (send / hold / drop) and the thread URL. Do not send.",
            verify="evidence/draft.md exists, is non-empty, contains no send confirmation, and RESULT.md says the draft was not sent.",
            kind="system",
            area="Relationships",
            keys=[f"reply:{slugify(who + '-' + company, 40)}"],
            category="draft",
            url=link,
            body_extra=(
                f"Source: {source}. Thread: {link or 'see opportunities-seen.tsv'}. "
                f"Write a short draft only. Subject line style is Topic - Name if email. "
                f"Check recruiter replies with Rodney before any send. Do not send mail, LinkedIn, or iMessage."
            ),
            estimate=15,
            impact=4.8,
            likelihood=0.8,
            cost=1.0,
        ))
    return out, f"replies: {len(rows)} rows, {len(out)} draft candidates"


JOB_SOURCE_TOKENS = {
    "src-yc-workatastartup": "workatastartup",
    "src-weworkremotely-remoteok": "remoteok",
    "src-security-privacy-careers": "security-privacy",
    "src-data-analytics-bi-careers": "data-analytics",
    "src-healthtech-exclude-active": "healthtech",
}


def _recent_job_folder_names(queue: Path, hours: float = 20.0) -> set[str]:
    """Lowercased names of job sourcing/discovery folders touched in the last `hours`."""
    cutoff = time.time() - hours * 3600
    names: set[str] = set()
    for root in (HOME_DEFAULT, queue / "ready", queue / "next-queue"):
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for path in entries:
            low = path.name.lower()
            if not low.startswith("t-") or not ("job" in low or "src" in low or "discover" in low):
                continue
            try:
                if path.stat().st_mtime >= cutoff:
                    names.add(low)
            except OSError:
                continue
    return names


def fetch_jobs(queue: Path, index: dict | None, injected=None) -> tuple[list[Signal], str]:
    if injected is not None:
        return list(injected), "jobs: injected"
    out = []
    # Nov 21 2026 2:58 PM ET idle fix: job sources recur DAILY. The old static key/title
    # (src:<slug>) matched the guard's all-history index forever (T-1354, T-2378 from Nov 17-20),
    # so all 5 sources were "dup queue index slug"/"dup title" and the idle Mini got 0 candidates.
    # A dated key and title make each source eligible once per day; keys[1] is the exact keybit
    # build_candidate puts in the folder slug, so a same-day re-run still dedupes against it.
    day = dt.datetime.now().strftime("%m%d")
    day_label = dt.datetime.now().strftime("%b %d")
    recent = _recent_job_folder_names(queue)
    for slug, label, source in JOB_SOURCES:
        token = JOB_SOURCE_TOKENS.get(slug, slug.replace("src-", "", 1))
        if any(token in name for name in recent):
            continue  # same board already sourced in the last 20h (any generator or hand-staged)
        key = f"src:{day}-{slug}"
        keybit = slugify(key, 28)
        out.append(Signal(
            source="jobs",
            title=f"Source new US-remote mobile/AI/full-stack roles from {label} (list only, do not apply) [{day_label}]",
            purpose="Employment sourcing from a board that the generator has been skipping because headless apply is blocked.",
            outcome=(
                f"evidence/roles.tsv (company, role, url, remote, why_fit, already_applied, exclude_reason) "
                f"for live {label} roles, deduped against the newest jobs-all*.csv, apply.tsv, and Gmail receipts. "
                f"Zero clean roles after screening is SUCCESS with reasons. Do not apply."
            ),
            verify="evidence/roles.tsv exists with the header row and either >=1 live role or a documented zero with the pages checked.",
            kind="system",
            area="Jobs",
            keys=[key, keybit],
            category="source",
            body_extra=(
                f"Source: {source}. Hard exclusions: Company-11, Company-08, Company-01, Company-02, Company-03, Company-04, FormerCo, PartnerCo, Person-01, "
                f"plus playbooks/apply-exclusions.txt and past employers in candidate/base.txt. "
                f"Do not submit an application. Do not open Rodney's signed-in Chrome. Use curl, public APIs, "
                f"or a throwaway profile only. Append any signed-in-only role to "
                f"~/agent-queue/handoffs/screen-apply-backlog-1120.tsv under flock with reason "
                f"`needs signed-in apply` and leave it there."
            ),
            estimate=25,
            impact=4.0,
            likelihood=0.65,
            cost=1.0,
        ))
    return out, f"jobs: {len(out)} of {len(JOB_SOURCES)} unexhausted source tasks proposed (apply not auto-queued)"


def fetch_followons(queue: Path, home: Path, injected=None) -> tuple[list[Signal], str]:
    if injected is not None:
        return list(injected), "followons: injected"
    # Nov 20 2026 6:25 PM ET: 982 SUCCESS results gave 0 next steps because no RESULT.md uses
    # "## Next steps"; agents write "## Follow-up(s)" headings or inline "Follow-up:" / "Next step:" lines.
    heading = re.compile(r"(?i)^##\s*(next steps?|follow[- ]?ups?|recommended next steps?)\s*:?\s*$")
    inline = re.compile(r"(?i)^\s*(?:[-*]\s*)?\**\s*(next steps?|follow[- ]?ups?)\s*\**\s*:\s*\**\s*(.+)$")
    out = []
    checked = 0
    roots = [queue / "completed", home]
    cutoff = time.time() - 7 * 86400
    for root in roots:
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for path in entries:
            if not path.is_dir() or not (path.name.startswith("T-") or path.name.startswith("OS-")):
                continue
            try:
                if path.stat().st_mtime < cutoff:
                    continue
            except OSError:
                continue
            res = path / "RESULT.md"
            if not res.is_file():
                continue
            try:
                text = res.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if not SUCCESS_STATUS.search(text[:400]):
                continue
            checked += 1
            lines = text.splitlines()
            idx = next((i for i, ln in enumerate(lines) if heading.match(ln.strip())), None)
            body_lines = []
            if idx is not None:
                for ln in lines[idx + 1:]:
                    if ln.startswith("## "):
                        break
                    if ln.strip():
                        body_lines.append(ln.strip())
                    if len(body_lines) >= 4:
                        break
            else:
                hit = next((m for m in (inline.match(ln) for ln in lines) if m), None)
                if hit is None:
                    continue
                body_lines.append(hit.group(2).strip())
            nxt = " ".join(body_lines).strip()
            if len(nxt) < 40:
                continue
            low = nxt.lower()
            if any(w in low for w in ("nothing", "none.", "n/a", "no further", "no next")):
                continue
            # Application follow-ups (receipts, unconfirmed submits, requisitions) need the screen lane.
            if re.search(r"\b(requisitions?|receipts?|unconfirmed|resubmit|resubmitting|submission)\b", low):
                low = low + " signed-in"
            cat = "code"
            if re.search(r"\b(squash-merge|merge|merging|close the pr|close pr)\b", low) and "before merge" not in low:
                cat = "merge"
            elif any(w in low for w in ("send", "email", "imessage", "text them")):
                cat = "send"
            elif any(w in low for w in ("purchase", "buy ", "order card", "pay ")):
                cat = "purchase"
            elif any(w in low for w in ("apply", "signed-in", "chrome")):
                cat = "apply-signed-in" if "signed" in low or "chrome" in low else "source"
            elif any(w in low for w in ("draft", "reply")):
                cat = "draft"
            elif any(w in low for w in ("report", "analy", "summar", "map ")):
                cat = "analysis"
            # CI-recheck-only notes are covered by the standing open-pr-ci-triage sources; skip them.
            if cat in {"code", "analysis", "draft"} and re.search(
                    r"\b(github actions|actions (checks?|jobs?)|hosted (ci|checks?|jobs?)|ci|checks? (on|for)|pending|queued)\b", low) and not re.search(
                    r"\b(fix|add|update|remove|rewrite|correct|failed|failing|failures?|broken|absent|missing|stale)\b", low.replace("zero failures", "")):
                continue
            parent = "-".join(path.name.split("-")[:2]) if path.name.startswith("T-") else path.name
            out.append(Signal(
                source="followon",
                title=f"Follow-on from {parent}: {nxt[:90]}",
                purpose=f"A finished task ({path.name}) named a concrete next step that was never queued.",
                outcome=f"The next step is done or disproven, with evidence under evidence/. Parent: {path.name}.",
                verify="RESULT.md references the parent task id and evidence/ contains the artifact the next step named, or a verified reason it is already done.",
                kind="pr" if cat == "code" else "system",
                area="Follow-on",
                keys=[f"followon:{path.name.lower()[:60]}"],
                category=cat,
                body_extra=f"Parent RESULT.md is in {path}. Next step text: {nxt[:500]}. Do only this step.",
                estimate=20,
                impact=3.6,
                likelihood=0.6,
                cost=1.5 if cat == "analysis" else 2.0,
            ))
            if len(out) >= 15:
                break
        if len(out) >= 15:
            break
    return out, f"followons: scanned {checked} recent SUCCESS results, {len(out)} next steps"


def fetch_launch(queue: Path, injected=None) -> tuple[list[Signal], str]:
    if injected is not None:
        return list(injected), "launch: injected"
    path = queue / "distribution-channels-50.md"
    if not path.is_file():
        return [], "launch: distribution-channels-50.md missing"
    # Highest-fit unpaid draft work for Vouch (ready) and ScreenHawk. Draft only, never post.
    channels = [
        ("vouch", "Vouch", "https://news.ycombinator.com", "Show HN draft for Vouch, only if store/CI checks are clean"),
        ("vouch", "Vouch", "https://lobste.rs", "Lobsters draft for Vouch, following self-promo rules"),
        ("screenhawk", "ScreenHawk", "https://www.producthunt.com", "Product Hunt draft listing for ScreenHawk, not submitted"),
        ("screenhawk", "ScreenHawk", "https://news.ycombinator.com", "Show HN or Ask HN draft for ScreenHawk if a Loom or demo exists"),
    ]
    out = []
    for product, area, url, hook in channels:
        out.append(Signal(
            source="launch",
            title=f"Draft a {area} listing or post for {url} (do not publish)",
            purpose=f"Move {area} onto a high-fit launch channel from the 50-site list, as a draft Rodney can approve.",
            outcome=f"evidence/draft.md with the post or listing ready to paste, plus a fit check against distribution-channels-50.md ({hook}). Do not publish or submit.",
            verify="evidence/draft.md exists, names the channel URL, and RESULT.md states the draft was not published.",
            kind="system",
            area=area,
            product=product,
            keys=[f"launch:{product}:{slugify(url, 24)}"],
            category="draft",
            url=url,
            body_extra=(
                "SafeDose and Phantom stay off public launch channels until production verification passes. "
                "Respect the community's self-promotion rules. Show the draft; do not post."
            ),
            estimate=20,
            impact=3.8,
            likelihood=0.55,
            cost=1.0,
        ))
    return out, f"launch: {len(out)} draft-only channel tasks"


def _parse_inbox_file(path: Path, source_hint: str) -> list[Signal]:
    signals: list[Signal] = []
    if path.suffix.lower() in {".tsv", ".csv"}:
        delim = "\t" if path.suffix.lower() == ".tsv" else ","
        try:
            with path.open(encoding="utf-8", errors="replace", newline="") as fh:
                rows = list(csv.DictReader(fh, delimiter=delim))
        except OSError:
            return []
        for row in rows:
            title = (row.get("title") or "").strip()
            if not title:
                continue
            cat = (row.get("category") or row.get("lane") or "analysis").strip().lower()
            if cat in {"gemini", "read"}:
                cat = "analysis"
            signals.append(Signal(
                source=source_hint,
                title=title,
                purpose=(row.get("purpose") or f"Handoff finding from {path.name}").strip(),
                outcome=(row.get("outcome") or "evidence/report.md with the finding carried out or disproven").strip(),
                verify=(row.get("verify") or "RESULT.md matches the Outcome and evidence/ holds the artifact.").strip(),
                kind="pr" if cat == "code" else "system",
                area=(row.get("area") or source_hint.replace("handoff-", "").title()).strip(),
                repo=(row.get("repo") or "").strip(),
                keys=[f"handoff:{slugify(path.stem + '-' + title, 40)}"],
                category=cat,
                url=(row.get("url") or "").strip(),
                body_extra=f"Ingested from {path}. {(row.get('notes') or '')}".strip(),
                estimate=20,
                impact=float(row.get("impact") or 3.5),
                likelihood=float(row.get("likelihood") or 0.6),
                cost=float(row.get("cost") or (1.0 if cat == "analysis" else 2.0)),
            ))
        return signals
    if path.suffix.lower() not in {".md", ".txt"}:
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    # Simple field: value header at the top, or a ## Discover section with title lines.
    fields: dict[str, str] = {}
    for ln in text.splitlines()[:40]:
        if ":" in ln and not ln.startswith("#") and not ln.startswith("http"):
            k, _, v = ln.partition(":")
            key = k.strip().lower()
            if key in {"title", "purpose", "outcome", "verify", "lane", "category", "url", "area", "repo", "impact", "likelihood", "cost", "source"}:
                fields[key] = v.strip()
    title = fields.get("title") or ""
    if not title:
        for ln in text.splitlines():
            if ln.startswith("# "):
                title = ln[2:].strip()
                break
    if not title or len(title) < 8:
        return []
    cat = (fields.get("category") or fields.get("lane") or "analysis").lower()
    if cat in {"gemini", "read"}:
        cat = "analysis"
    return [Signal(
        source=source_hint,
        title=title,
        purpose=fields.get("purpose") or f"A finding dropped in {path} should become queued work.",
        outcome=fields.get("outcome") or "evidence/report.md shows the finding was executed or disproven.",
        verify=fields.get("verify") or "RESULT.md matches the Outcome and evidence/ holds the artifact.",
        kind="pr" if cat == "code" else "system",
        area=fields.get("area") or source_hint.replace("handoff-", "").title(),
        repo=fields.get("repo") or "",
        keys=[f"handoff:{slugify(path.stem, 40)}"],
        category=cat,
        url=fields.get("url") or "",
        body_extra=f"Ingested from {path}.",
        estimate=20,
        impact=float(fields.get("impact") or 3.5),
        likelihood=float(fields.get("likelihood") or 0.6),
        cost=float(fields.get("cost") or (1.0 if cat == "analysis" else 2.0)),
    )]


def fetch_handoffs(queue: Path, injected=None, ingested_dir: Path | None = None) -> tuple[list[Signal], str]:
    if injected is not None:
        return list(injected), "handoffs: injected"
    out: list[Signal] = []
    seen_files = 0
    for rel in INBOX_DIRS:
        folder = queue / rel
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if not path.is_file():
                continue
            if path.name.startswith(".") or path.name.lower() == "readme.md":
                continue
            if path.name.endswith(".ingested") or path.suffix == ".ingested":
                continue
            hint = "handoff-" + folder.name.replace("discover-inbox", "inbox")
            sigs = _parse_inbox_file(path, hint)
            if not sigs:
                continue
            seen_files += 1
            out.extend(sigs)
            if ingested_dir is not None:
                ingested_dir.mkdir(parents=True, exist_ok=True)
                dest = ingested_dir / (path.name + ".ingested")
                try:
                    path.replace(dest)
                except OSError:
                    try:
                        dest.write_text(path.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
                        path.rename(path.with_suffix(path.suffix + ".ingested"))
                    except OSError:
                        pass
    return out, f"handoffs: parsed {seen_files} files, {len(out)} candidates"


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------
def discover(
    queue: Path | None = None,
    home: Path | None = None,
    index: dict | None = None,
    fetchers: dict | None = None,
    ingest_handoffs: bool = False,
) -> Report:
    queue = queue or QUEUE_DEFAULT
    home = home or HOME_DEFAULT
    done, failed, titles = failed_and_done_keys(queue, home)
    report = Report()
    used: set[str] = set()
    fetchers = fetchers or {}

    miners = [
        ("github", lambda: fetchers["github"]() if "github" in fetchers else fetch_github()),
        ("linear", lambda: fetchers["linear"]() if "linear" in fetchers else fetch_linear()),
        ("replies", lambda: fetchers["replies"]() if "replies" in fetchers else fetch_replies(queue)),
        ("jobs", lambda: fetchers["jobs"]() if "jobs" in fetchers else fetch_jobs(queue, index)),
        ("followons", lambda: fetchers["followons"]() if "followons" in fetchers else fetch_followons(queue, home)),
        ("launch", lambda: fetchers["launch"]() if "launch" in fetchers else fetch_launch(queue)),
        ("handoffs", lambda: fetchers["handoffs"]() if "handoffs" in fetchers else fetch_handoffs(
            queue, ingested_dir=(queue / "handoffs" / "discover-ingested") if ingest_handoffs else None
        )),
    ]
    all_signals: list[Signal] = []
    for name, fn in miners:
        try:
            sigs, note = fn()
        except Exception as error:  # noqa: BLE001
            report.source_notes.append(f"{name}: error {type(error).__name__}: {error}")
            continue
        report.source_notes.append(note)
        all_signals.extend(sigs)

    for sig in all_signals:
        why = is_duplicate(sig, index, done, failed, titles, used)
        if why:
            report.skipped.append(f"{sig.title[:80]} ({why})")
            continue
        cand = build_candidate(sig)
        for k in cand.keys:
            used.add(k.lower())
        if not cand.purpose or not cand.outcome or not cand.verify:
            report.skipped.append(f"{cand.slug} (missing purpose/outcome/VERIFY)")
            continue
        if cand.auto_queue:
            report.candidates.append(cand)
        else:
            report.blocked.append(cand)

    report.candidates.sort(key=lambda c: c.score, reverse=True)
    if not report.auto:
        bits = []
        if not all_signals:
            bits.append("no signals from any source")
        else:
            bits.append(f"{len(all_signals)} signals, 0 auto-queueable")
        if report.blocked:
            bits.append(f"{len(report.blocked)} blocked (send/apply-signed-in/purchase/screen)")
        if report.skipped:
            bits.append(f"{len(report.skipped)} deduped or skipped")
        bits.extend(report.source_notes)
        report.why = "Discovery found nothing to auto-queue: " + "; ".join(bits)
    else:
        report.why = (
            f"Discovery found {len(report.auto)} auto-queueable candidates "
            f"({len(report.blocked)} blocked, {len(report.skipped)} skipped). "
            + "; ".join(report.source_notes)
        )
    return report


def alert_empty(queue: Path, report: Report, log, dry_run: bool = False) -> bool:
    """Write ALERT-DISCOVERY via the existing raise_alert path, with a 30 minute cooldown."""
    flag = queue / f"ALERT-{ALERT_KIND}.flag"
    if flag.is_file():
        try:
            age = time.time() - flag.stat().st_mtime
        except OSError:
            age = ALERT_COOLDOWN_SEC + 1
        if age < ALERT_COOLDOWN_SEC:
            if log:
                log("watchdog", "discover-alert-cooldown", f"{int(age)}s old")
            return False
    reason = report.why or "Discovery found no auto-queueable work and the eligible queue is below the floor."
    if log:
        log("watchdog", "discover-empty", reason)
    try:
        import headless_guard as hg
        hg.raise_alert(queue, ALERT_KIND, reason, log or (lambda *a: None), dry_run=dry_run)
        return not dry_run
    except Exception as error:  # noqa: BLE001
        if log:
            log("watchdog", "discover-alert-error", f"{type(error).__name__}: {error}")
        if dry_run:
            return False
        when = stamp_et()
        text = f"{when} ALERT {ALERT_KIND}\n{reason}\n"
        try:
            (queue / f"ALERT-{ALERT_KIND}.txt").write_text(text, encoding="utf-8")
            (queue / f"ALERT-{ALERT_KIND}.flag").write_text(f"{time.time():.0f}\t{when}\t{reason}\n", encoding="utf-8")
        except OSError:
            return False
        return True


def clear_alert_if_found(queue: Path, report: Report, log, dry_run: bool = False) -> None:
    if not report.auto:
        return
    try:
        import headless_guard as hg
        hg.clear_alert(queue, ALERT_KIND, log or (lambda *a: None), dry_run=dry_run)
    except Exception:
        flag = queue / f"ALERT-{ALERT_KIND}.flag"
        if flag.exists() and not dry_run:
            try:
                flag.rename(queue / f"ALERT-{ALERT_KIND}.flag.cleared")
            except OSError:
                pass


def run_for_guard(queue: Path, index: dict, snap: dict, log, dry_run: bool = False) -> tuple[list[dict], Report]:
    """Hook for headless_guard.generate. Returns stageable specs plus the report."""
    report = discover(queue=queue, home=getattr(__import__("headless_guard", fromlist=["HOME_ROOT"]), "HOME_ROOT", HOME_DEFAULT), index=index, ingest_handoffs=not dry_run)
    # Reply-watch / discovery used to stop at a draft. Unanswered LinkedIn
    # conversations now stage Instinct reply-and-book tasks, deduped by thread.
    try:
        from stage_linkedin_instinct_replies import stage_instinct_replies
        li = stage_instinct_replies(queue, dry_run=dry_run)
        if log:
            log(
                "watchdog",
                "linkedin-instinct-stage",
                f"staged={len(li.get('staged', []))} flagged={len(li.get('flagged', []))} skipped={len(li.get('skipped', []))}",
            )
    except Exception as error:  # noqa: BLE001
        if log:
            log("watchdog", "linkedin-instinct-stage-error", f"{type(error).__name__}: {error}")
    if report.auto:
        clear_alert_if_found(queue, report, log, dry_run)
        specs = [c.to_spec() for c in report.auto]
        return specs, report
    # Only alert when the floor is actually short; always log why.
    eligible = int(snap.get("eligible", 0)) + int(snap.get("gemini_eligible", 0))
    live = int(snap.get("live_total", snap.get("live", 0)))
    below = eligible + live < int(snap.get("floor", FLOOR_DEFAULT)) or snap.get("gap") or snap.get("eligible", 1) == 0
    if below:
        alert_empty(queue, report, log, dry_run)
    elif log:
        log("watchdog", "discover-empty", report.why)
    return [], report


def stage_report(queue: Path, report: Report, limit: int, log, dry_run: bool) -> list[str]:
    specs = [c.to_spec() for c in report.auto[:limit]]
    if not specs:
        return []
    import headless_guard as hg
    hg._QUEUE_ROOT = queue
    return hg._stage_specs(queue, specs, min(limit, len(specs)), log, dry_run)


def ensure_inbox(queue: Path) -> None:
    readme = (
        "# Discovery inbox\n\n"
        "Drop opportunity, revenue, or system-fix findings here (or in "
        "handoffs/opportunity, handoffs/revenue, handoffs/system-fix).\n\n"
        "Markdown: start with field lines `title:`, `purpose:`, `outcome:`, `verify:`, "
        "`category:` (analysis|code|draft|source|send|apply-signed-in|purchase|screen), "
        "optional `url:`, `impact:`, `likelihood:`, `cost:`.\n\n"
        "Or a TSV with those column names. Discover.py will ingest the file, score it, "
        "and queue it when eligible work is below the floor. Sends, signed-in applies, "
        "and purchases are recorded but never auto-queued.\n"
    )
    for rel in INBOX_DIRS:
        folder = queue / rel
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "README.md"
        if not path.exists():
            path.write_text(readme, encoding="utf-8")
    (queue / "handoffs" / "discover-ingested").mkdir(parents=True, exist_ok=True)


def main(argv: list[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Mine real work for the Mini queue")
    parser.add_argument("--stage", action="store_true", help="stage top candidates into next-queue")
    parser.add_argument("--limit", type=int, default=STAGE_CAP)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--queue", default=str(QUEUE_DEFAULT))
    args = parser.parse_args(argv)
    queue = Path(args.queue)
    ensure_inbox(queue)
    index = None
    try:
        import headless_guard as hg
        hg._QUEUE_ROOT = queue
        index = hg._used_index(queue)
    except Exception:
        index = {"titles": set(), "slugs": set(), "keys": set(), "ids": set()}
    report = discover(queue=queue, index=index, ingest_handoffs=args.stage and not args.dry_run)
    auto = report.auto
    print(report.why)
    print(f"auto={len(auto)} blocked={len(report.blocked)} skipped={len(report.skipped)}")
    print("top:")
    for cand in auto[:10]:
        print(f"  {cand.score:5.2f}  {cand.value}  {cand.lane:8}  {cand.slug}  {cand.title[:90]}")
    if report.blocked:
        print("blocked:")
        for cand in report.blocked[:10]:
            print(f"  {cand.block_reason}: {cand.title[:90]}")
    if args.json:
        print(json.dumps({
            "why": report.why,
            "auto": [asdict(c) for c in auto],
            "blocked": [asdict(c) for c in report.blocked],
            "skipped": report.skipped,
            "notes": report.source_notes,
        }, indent=2)[:20000])
    staged: list[str] = []
    if args.stage:
        def log(task, event, detail):
            print(f"{task}\t{event}\t{detail}")
        staged = stage_report(queue, report, args.limit, log, args.dry_run)
        print(f"staged={len(staged)} {', '.join(staged)}")
        if not auto:
            alert_empty(queue, report, log, args.dry_run)
        else:
            clear_alert_if_found(queue, report, log, args.dry_run)
    out = queue / "handoffs" / "discover-last.json"
    try:
        payload = {
            "when": stamp_et(),
            "why": report.why,
            "auto": [{"slug": c.slug, "score": c.score, "lane": c.lane, "title": c.title,
                      "purpose": c.purpose, "outcome": c.outcome, "verify": c.verify,
                      "value": c.value} for c in auto],
            "blocked": [{"slug": c.slug, "reason": c.block_reason, "title": c.title} for c in report.blocked],
            "skipped_count": len(report.skipped),
            "notes": report.source_notes,
            "staged": staged,
        }
        out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass
    return 0 if auto or args.dry_run or not args.stage else 2


if __name__ == "__main__":
    raise SystemExit(main())
