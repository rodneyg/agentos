#!/usr/bin/env python3
"""Evening overnight top-up for the Mini queue.

Standing rule (Rodney, Nov 20, 2026, 5:44 PM ET; amended 5:45 PM ET):
every day, the last batch of the day automatically triggers a large
overnight batch sized for 8 to 9 hours of unattended work. It never
requires permission or approval: jobs are staged with APPROVED set and
promoted for dispatch. Content comes from that day's results (success
follow-ons, failed fix-and-retry, new ideas in RESULT.md, LESSONS.md,
TASKS.tsv, and Open Items), plus live pipeline work and unconsumed
seeds in next-queue/SEEDS.md, never filler.

Hard limits still apply: no sends in Rodney's name, purchases,
signatures, or interview prep. No-go: Person-01, FormerCo,
PartnerCo, and the active-interview list. Disk floor 10 GiB.
Browser and screen jobs are not staged (Chrome tab caps, LinkedIn pause).

If the 8-hour coverage target cannot be met, tools/raise_alert.py
notifies Rodney and the Chief of Staff (never log-only).

Hooked from headless_guard.run after generate. Also:
  python3 tools/overnight_topup.py [--queue Q] [--dry-run] [--force] [--status]
  python3 tools/overnight_topup.py --now "2026-11-20 21:30" --dry-run
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

QUEUE_DEFAULT = Path.home() / "agent-queue"
ET = dt.timezone(dt.timedelta(hours=-5))
TRIGGER_TIME = dt.time(21, 30)
END_TIME = dt.time(7, 0)
TARGET_MIN_H = 8.0
TARGET_MAX_H = 9.0
# Guardian measured-watermark floor. Overnight hunts keep running while
# measured coverage is below this, even when per-stream depth is already met.
COVER_FLOOR_H = 3.0
MIN_FREE_GIB = 10.0
# Proven sustainable overnight concurrency (Rodney, Nov 20 2026, 6:06 PM ET).
# Do not use HEADLESS_CAP (16) or CAP_MAX (20) for coverage math. Evidence from
# today's load.csv on the 12-core Mini:
# - swap was already about 7.4-8 GiB for most of the day (median 7.9 GiB)
# - when 1-min load reached 24, median live jobs was 9
# - decide_cap already steps to CAP_STRAINED=8 under load or low memory
# - the headless idle floor is 8
# - 8 AM live=16 pushed 1-min load to 45 and swap to 16 GiB, so 16 is not sustainable
# Gemini may run up to GEMINI_CAP (3) jobs in a separate lane, but quota exhausted
# today at 4:24 PM ET and is not reliable overnight, so coverage uses 8 headless
# slots only. When GEMINI_QUOTA.txt is still in the future, gemini-lane tickets
# are not runnable, so they are excluded from the coverage sum. They never raise
# the denominator.
OVERNIGHT_CONCURRENCY = 8
OVERNIGHT_CONCURRENCY_REL = "dispatch/overnight-concurrency"
DEFAULT_CAP = OVERNIGHT_CONCURRENCY
ALERT_KIND = "OVERNIGHT"
HEADLESS_LANES = {"headless", "gemini", "cloud", ""}
BLOCKED_LANES = {"screen", "browser-parallel", "browser", "held"}
BLOCKED_CATEGORIES = {"send", "apply-signed-in", "purchase", "interview-prep", "signature"}
APPROVED_BY = (
    "Example Owner (voice, Nov 20, 2026, 5:44-5:45 PM ET: last batch of the day "
    "automatically stages 8-9 hours of overnight work with no approval gate)"
)
SEED_ITEM_RE = re.compile(r"(?ms)^\s*(\d+)\.\s+(.+?)(?=\n\s*\d+\.\s+|\n##\s+|\Z)")
SLUG_RE = re.compile(r"[^a-z0-9]+")
SUCCESS_STATUS = re.compile(r"(?im)^STATUS:\s*SUCCESS\b")
FAILED_STATUS = re.compile(r"(?im)^STATUS:\s*(FAILED|VERIFY_FAILED)\b")
STRUCTURAL_FAIL = re.compile(
    r"captcha|file picker|login wall|security verification|HTTP 429|"
    r"do not repeat|must not be retried|permission denied|Full Disk Access",
    re.I,
)
CLOSED_TSV = {"DONE", "CANCELLED", "CANCELED", "SUCCESS", "FAILED", "DEAD", "SKIPPED"}
TSV_OK_TYPES = {"research", "retest", "writing", "code", "analysis", "system"}


def slugify(text: str, limit: int = 40) -> str:
    s = SLUG_RE.sub("-", (text or "").lower()).strip("-")
    return s[:limit].strip("-") or "item"


def now_et(when: dt.datetime | None = None) -> dt.datetime:
    if when is None:
        return dt.datetime.now().astimezone()
    if when.tzinfo is None:
        return when.replace(tzinfo=dt.datetime.now().astimezone().tzinfo)
    return when


def stamp_et(when: dt.datetime | None = None) -> str:
    return now_et(when).strftime("%Y-%m-%d %H:%M ET")


def stamp_approved(when: dt.datetime | None = None) -> str:
    return now_et(when).strftime("%Y-%m-%d %H:%M")


def parse_now(value: str | dt.datetime | None) -> dt.datetime:
    if value is None or isinstance(value, dt.datetime):
        return now_et(value)
    text = value.strip().replace("T", " ")
    text = re.sub(r"\s+E[DS]?T$", "", text)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return now_et(dt.datetime.strptime(text, fmt))
        except ValueError:
            continue
    raise ValueError(f"unrecognized --now value: {value}")


def in_window(when: dt.datetime) -> bool:
    t = now_et(when).timetz().replace(tzinfo=None) if False else now_et(when).time()
    return t >= TRIGGER_TIME or t < END_TIME


def hours_until_7am(when: dt.datetime) -> float:
    when = now_et(when)
    local = when.replace(tzinfo=None)
    end = dt.datetime.combine(local.date(), END_TIME)
    if local.time() >= END_TIME:
        end = end + dt.timedelta(days=1)
    return max(0.0, (end - local).total_seconds() / 3600.0)


def target_hours(when: dt.datetime) -> float:
    remaining = hours_until_7am(when)
    if remaining <= 0:
        return 0.0
    if remaining < TARGET_MIN_H:
        return remaining
    return min(TARGET_MAX_H, remaining)


def topup_day(when: dt.datetime) -> str:
    """Calendar date the overnight marker belongs to.

    The 9:30 PM to 7:00 AM window crosses midnight. A run at 12:01 AM would
    otherwise write overnight-topup-YYYY-MM-DD.marker for the new calendar
    day and skip the real 9:30 PM top-up that evening. Times before 7:00 AM
    belong to the previous evening's batch date.
    """
    when = now_et(when)
    local = when.replace(tzinfo=None)
    if local.time() < END_TIME:
        local = local - dt.timedelta(days=1)
    return local.strftime("%Y-%m-%d")


def marker_path(queue: Path, when: dt.datetime) -> Path:
    return Path(queue) / "dispatch" / f"overnight-topup-{topup_day(when)}.marker"


def already_ran(queue: Path, when: dt.datetime) -> bool:
    return marker_path(queue, when).is_file()


def write_marker(queue: Path, when: dt.datetime, payload: dict, dry_run: bool) -> None:
    if dry_run:
        return
    path = marker_path(queue, when)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = dict(payload)
    data["when"] = stamp_et(when)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def free_gib(queue: Path | None = None, simulate: float | None = None) -> float:
    if simulate is not None:
        return float(simulate)
    env = os.environ.get("DISK_GUARD_SIMULATE_FREE_GIB")
    if env:
        try:
            return float(env)
        except ValueError:
            pass
    try:
        import disk_guard
        return float(disk_guard.free_gib())
    except Exception:
        root = Path(queue) if queue else Path.home()
        return shutil.disk_usage(str(root)).free / (1024 ** 3)


def overnight_concurrency(queue: Path, cap: float | None = None) -> float:
    """Return the sustainable overnight concurrency used for coverage math.

    An explicit cap wins. Otherwise read dispatch/overnight-concurrency when
    present. Never fall back to HEADLESS_CAP in capacity.state: that value is
    a short-term launch ceiling, not proven sustained overnight capacity.
    """
    if cap is not None:
        return max(1.0, float(cap))
    path = Path(queue) / OVERNIGHT_CONCURRENCY_REL
    if path.is_file():
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
            match = re.search(r"\d+(?:\.\d+)?", raw)
            if match:
                return max(1.0, float(match.group()))
        except (OSError, ValueError):
            pass
    return float(OVERNIGHT_CONCURRENCY)


def lane_capacity(queue: Path, cap: float | None = None) -> float:
    return overnight_concurrency(queue, cap)


def estimate_min(folder: Path, default: int = 30) -> int:
    path = folder / "ESTIMATE_CALIBRATED" if (folder / "ESTIMATE_CALIBRATED").is_file() else folder / "ESTIMATE_MIN"
    if not path.is_file():
        return default
    try:
        match = re.search(r"\d+", path.read_text(encoding="utf-8", errors="replace"))
        return int(match.group()) if match else default
    except OSError:
        return default


def _lane_of(folder: Path) -> str:
    path = folder / "LANE"
    if not path.is_file():
        return "headless"
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip().lower()
    except OSError:
        return "headless"


def _not_before_ok(folder: Path, when: dt.datetime, end: dt.datetime) -> bool:
    path = folder / "NOT_BEFORE"
    if not path.is_file():
        return True
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
        match = re.search(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d", text)
        if not match:
            return True
        start = dt.datetime.fromisoformat(match.group().replace("T", " "))
    except (OSError, ValueError):
        return True
    local = now_et(when).replace(tzinfo=None)
    return start < end and start < (end)


def _running_task_folders(queue: Path, home: Path | None = None) -> list[Path]:
    """Task folders with a live lane pid and no RESULT.md.

    Historical dispatch/claimed entries are ignored. Only a live pid counts,
    so abandoned home folders do not inflate overnight coverage.
    """
    import os
    queue = Path(queue)
    home = Path(home) if home else Path.home()
    folders: list[Path] = []
    seen: set[Path] = set()
    for lane in ("headless", "gemini", "cloud"):
        root = queue / lane
        if not root.is_dir():
            continue
        try:
            pid_files = list(root.glob("T-*.pid")) + list(root.glob("OS-*.pid"))
        except OSError:
            continue
        for pidf in pid_files:
            try:
                pid = int(pidf.read_text(encoding="utf-8", errors="replace").strip().split()[0])
                os.kill(pid, 0)
            except (OSError, ValueError):
                continue
            name = pidf.name[:-4] if pidf.name.endswith(".pid") else pidf.name
            folder = home / name
            if not folder.is_dir():
                continue
            if (folder / "RESULT.md").exists() or (folder / "HOLD").exists():
                continue
            resolved = folder.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            folders.append(folder)
    return folders


def gemini_quota_blocked(queue: Path, when: dt.datetime | None = None) -> bool:
    """True when GEMINI_QUOTA.txt exists and the reset is still in the future."""
    try:
        import gemini_quota
        blocked, _, _ = gemini_quota.is_blocked(Path(queue), now=when)
        return bool(blocked)
    except Exception:
        return False


def staged_minutes(queue: Path, when: dt.datetime | None = None,
                   home: Path | None = None, measured: bool = True) -> tuple[int, int]:
    """Sum expected minutes and count of queued plus still-running headless-eligible work.

    measured=True (default) scales each ESTIMATE_MIN by the measured actual/estimate
    ratio for its workstream (tools/measured_throughput.py). With no history the
    ratio is 1.0, so a fresh queue behaves exactly like the old estimate sum.

    Running work is included so a mid-evening dispatch does not look like a
    coverage hole at 9:30 PM ET.
    """
    when = now_et(when)
    local = when.replace(tzinfo=None)
    end = dt.datetime.combine(local.date(), END_TIME)
    if local.time() >= END_TIME:
        end = end + dt.timedelta(days=1)
    total = 0
    count = 0
    seen: set[str] = set()
    roots = [Path(queue) / "ready", Path(queue) / "next-queue"]
    folders = []
    for root in roots:
        if not root.is_dir():
            continue
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for folder in entries:
            if folder.is_dir() and folder.name.startswith(("T-", "OS-")):
                folders.append(folder)
    folders.extend(_running_task_folders(queue, home=home))
    for folder in folders:
        key = folder.name
        if key in seen:
            continue
        if not folder.is_dir() or not folder.name.startswith(("T-", "OS-")):
            continue
        if (folder / "RESULT.md").exists() or (folder / "HOLD").exists():
            continue
        if _lane_of(folder) in BLOCKED_LANES:
            continue
        if gemini_quota_blocked(queue, when) and (_lane_of(folder) or "").strip().lower() == "gemini":
            continue
        if not _not_before_ok(folder, when, end):
            continue
        seen.add(key)
        if measured:
            try:
                import measured_throughput as mt
                total += mt.measured_minutes(queue, folder, home=home)
            except Exception:  # noqa: BLE001
                total += estimate_min(folder)
        else:
            total += estimate_min(folder)
        count += 1
    return int(round(total)), count


def coverage_hours(minutes: int, cap: float) -> float:
    cap = max(1.0, float(cap))
    return (minutes / 60.0) / cap


# ---------------------------------------------------------------------------
# Safety filters
# ---------------------------------------------------------------------------
def _discover():
    import discover
    return discover


def _name_only_in_exclusion_context(focus: str, name: str) -> bool:
    """True when every mention of name is in an exclude / do-not-contact clause."""
    pattern = re.compile(r"(?:^|[^a-z])" + re.escape(name) + r"(?:[^a-z]|$)")
    hits = list(pattern.finditer(focus))
    if not hits:
        return True
    for match in hits:
        window = focus[max(0, match.start() - 96):match.start()]
        if not re.search(
            r"\b(exclud(?:e|es|ed|ing)|do not contact|never contact|do not touch|"
            r"do not (?:draft|queue|send|email)|no-go)\b",
            window,
        ):
            return False
    return True


def is_blocked(title: str = "", category: str = "", body: str = "", company: str = "",
               slug: str = "", purpose: str = "") -> str:
    """Block no-go targets and hard-safety work.

    Only title, company, slug, purpose, and category are scanned. The standard
    TASK.md footer that lists excluded companies or says "do not send" must
    not make a safe job look blocked. Constraint language such as
    "Exclude Company-01..." or "LinkedIn is paused. Do not apply." is also ignored.
    """
    cat = (category or "").lower()
    focus = " ".join(p for p in (title, company, slug, purpose) if p).lower()
    try:
        reason = _discover().block_reason(cat or "analysis", title, company)
        if reason:
            return reason
    except Exception:
        pass
    names = (
        "Person-01", "person-01", "formerco", "partnerco",
        "company-11", "company-01", "company-02", "company-03", "company-07", "company-04", "company-08 health",
    )
    for name in names:
        if re.search(r"(?:^|[^a-z])" + re.escape(name) + r"(?:[^a-z]|$)", focus):
            if not _name_only_in_exclusion_context(focus, name):
                return "no-go or active-interview exclusion"
    if "Person-02" in focus and not _name_only_in_exclusion_context(focus, "Person-02"):
        return "Person-02 is never contacted"
    if cat in BLOCKED_CATEGORIES:
        return (
            "sends in Rodney's name are not auto-queued" if cat == "send"
            else "purchases are not auto-queued (need an order card)" if cat == "purchase"
            else "interview prep is not allowed" if cat == "interview-prep"
            else "signatures are not auto-queued" if cat == "signature"
            else "signed-in session applies are not auto-queued"
        )
    if re.search(r"\b(send a follow-up email|send the email|buy the |purchase the |interview prep|sign the nda)\b", focus):
        return "hard safety block (send, purchase, signature, or interview prep)"
    if cat in {"screen", "apply-signed-in"}:
        return "screen or signed-in browser work is not auto-staged (Chrome caps, LinkedIn pause)"
    if re.search(r"(^|[^a-z])(apply|easy-apply|linkedin|sign-agent|recruiter-connects)([^a-z]|$)", focus):
        if not re.search(
            r"sign-?out|quota|tab hygiene|job-liveness|"
            r"linkedin is paused|do not apply|no applications",
            focus,
        ):
            return "apply, LinkedIn, or signed-in browser work is not auto-staged"
    try:
        from distribution_exclusions import reason_for as _dist_excl
        dist = _dist_excl(
            title=title,
            purpose=purpose,
            slug=slug,
            category=category,
        )
        if dist:
            return dist
    except Exception:
        pass
    try:  # t1900u: deliverables Rodney does not consume (interview prep, company briefs, STAR stories, prep docs)
        import operating_loop as _ol
        why = _ol.unconsumed_reason(" ".join(p for p in (title, slug) if p))
        if why:
            return why
    except Exception:
        pass
    return ""


# ---------------------------------------------------------------------------
# SEEDS.md
# ---------------------------------------------------------------------------
def seed_slug_for(n: int, text: str) -> str:
    low = text.lower()
    if any(w in low for w in ("tab hygiene", "chrome tabs", "dying jobs", "job-liveness", "job liveness")):
        return "tab-hygiene-job-liveness"
    if any(w in low for w in ("quota", "429", "sign-out", "sign out", "signout")):
        return "quota-signout-detection"
    if any(w in low for w in ("top-up list", "topup.md", "top-up", "12-hour pace", "12 hour pace")):
        return "topup-list-maintenance"
    return slugify(f"seed-{n}-{text}", 48)


def parse_seeds(text: str) -> list[dict]:
    items = []
    for match in SEED_ITEM_RE.finditer(text or ""):
        n = int(match.group(1))
        body = " ".join(match.group(2).split())
        if len(body) < 20:
            continue
        items.append({
            "n": n,
            "slug": seed_slug_for(n, body),
            "text": body,
            "title": body[:110],
        })
    return items


def consumed_path(queue: Path) -> Path:
    return Path(queue) / "next-queue" / "SEEDS-consumed.tsv"


def load_consumed(queue: Path) -> set[str]:
    path = consumed_path(queue)
    slugs: set[str] = set()
    if not path.is_file():
        return slugs
    try:
        with path.open(encoding="utf-8", errors="replace", newline="") as fh:
            reader = csv.DictReader(fh, delimiter="\t")
            for row in reader:
                slug = (row.get("slug") or "").strip()
                if slug:
                    slugs.add(slug)
                key = (row.get("n") or "").strip()
                if key:
                    slugs.add(f"n:{key}")
    except OSError:
        return slugs
    return slugs


def mark_seed_consumed(queue: Path, seed: dict, task_id: str, when: dt.datetime, dry_run: bool) -> None:
    if dry_run:
        return
    path = consumed_path(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    new_file = not path.is_file()
    with path.open("a", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh, fieldnames=["n", "slug", "task_id", "consumed_at", "title"], delimiter="\t"
        )
        if new_file:
            writer.writeheader()
        writer.writerow({
            "n": seed.get("n", ""),
            "slug": seed["slug"],
            "task_id": task_id,
            "consumed_at": stamp_et(when),
            "title": (seed.get("title") or "")[:120],
        })


def unconsumed_seeds(queue: Path, text: str | None = None) -> list[dict]:
    if text is None:
        path = Path(queue) / "next-queue" / "SEEDS.md"
        if not path.is_file():
            return []
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
    taken = load_consumed(queue)
    out = []
    for seed in parse_seeds(text):
        if seed["slug"] in taken or f"n:{seed['n']}" in taken:
            continue
        out.append(seed)
    return out


def _seed_spec(seed: dict) -> dict:
    slug = seed["slug"]
    text = seed["text"]
    if slug == "tab-hygiene-job-liveness":
        title = "Tab hygiene and job-liveness checks (ongoing)"
        purpose = (
            "The Mini bottleneck is Chrome tabs and dying jobs, not raw job count. "
            "Cleanup dropped load from about 12 to 8."
        )
        outcome = (
            "chrome_reaper caps, job-exit traps, and renderer leak checks are verified, "
            "and watchdog liveness is accurate for held iMessage handoffs (no false ALERT-DEAD)."
        )
        verify = (
            "tools/test_chrome_reaper.py and the watchdog held-handoff test pass; "
            "RESULT.md cites tab cap 25 / 5 per job and a held-handoff case that is not marked DEAD."
        )
        estimate, kind, lane, model = 90, "system", "headless", "gpt-6.2-sol"
        extra = (
            "Tighten or extend tools/chrome_reaper.py and watchdog liveness so leaked "
            "tabs and dead jobs are caught, and held/ tickets with HOLD plus SENT.txt or "
            "message.txt stay alive until a reply or the deadline. Add or update tests. "
            "Do not kill Rodney's everyday Chrome. Do not close unsaved-form or auth tabs."
        )
    elif slug == "quota-signout-detection":
        title = "Detect Gemini quota/429 and LinkedIn/Google/job-board sign-outs"
        purpose = (
            "Quota exhaustion and sign-out events can silently kill lanes mid-day."
        )
        outcome = (
            "A detector flags Gemini quota/429 and LinkedIn, Google, Dice, Otta, Indeed, "
            "or ZipRecruiter sign-outs, and tools/raise_alert.py notifies Rodney and the "
            "Chief of Staff (never log-only). Tests cover the detection cases."
        )
        verify = (
            "A new or updated test fails if a quota 429 or a sign-out event does not call "
            "raise_alert; RESULT.md names the test file and shows it passed."
        )
        estimate, kind, lane, model = 90, "system", "headless", "gpt-6.2-sol"
        extra = (
            "Wire detection into an existing wrapper or a small tools/ script, hook it "
            "from a frequent path (gemini.sh, screen/browser wrappers, or the guard), "
            "and reuse tools/raise_alert.py. Do not sign back in, do not touch passwords, "
            "and do not send anything in Rodney's name. LinkedIn pause still applies: "
            "detection only, no LinkedIn Easy Apply or signed-in browsing."
        )
    elif slug == "topup-list-maintenance":
        title = "Maintain next-queue/TOPUP.md of real pace top-up work"
        purpose = (
            "The 12-hour pace needs a deliberate list of real work, not only the generator."
        )
        outcome = (
            "next-queue/TOPUP.md lists real pipeline items (SafeDose, ScreenHawk, Product "
            "Hunt, BuildHybridAI, investor intel, job discovery, Open Items) with estimates, "
            "ready to add when a pace check projects a shortfall."
        )
        verify = (
            "next-queue/TOPUP.md exists, has a checked-today stamp, and contains at least "
            "three concrete items with ESTIMATE_MIN, none of which are filler or no-go."
        )
        estimate, kind, lane, model = 45, "system", "headless", "gpt-6.2-sol"
        extra = (
            "Create or refresh ~/agent-queue/next-queue/TOPUP.md from live pipeline work "
            "and today's RESULT.md / LESSONS.md / TASKS.tsv. No sends, purchases, "
            "signatures, or interview prep. Exclude Person-01, FormerCo, PartnerCo, "
            "and active-interview companies."
        )
    else:
        title = seed.get("title") or text[:110]
        purpose = "A seed from next-queue/SEEDS.md should become a concrete overnight job."
        outcome = "The seed is carried out or disproven, with evidence under evidence/."
        verify = "RESULT.md explains what was done and evidence/ holds the artifact, or a verified reason it is already done."
        estimate, kind, lane, model = 40, "system", "headless", "gpt-6.2-sol"
        extra = f"Seed text: {text}"
    body = (
        f"Purpose: {purpose}\n"
        f"Outcome: {outcome}\n"
        f"VERIFY: {verify}\n"
        f"Source: next-queue/SEEDS.md item {seed.get('n')}. Overnight top-up, no approval gate.\n\n"
        f"{extra}\n\n"
        "Do not send anything in Rodney's name, apply on a signed-in session, make a "
        "purchase, or do interview prep. Stage nothing into held/ or needs-approval."
    )
    return {
        "slug": slug,
        "title": title,
        "area": "System",
        "repo": "",
        "product": "",
        "kind": kind,
        "estimate": estimate,
        "model": model,
        "lane": lane,
        "keys": [f"seed:{slug}"],
        "body": body,
        "value": "B",
        "score": 4.0,
        "purpose": purpose,
        "outcome": outcome,
        "verify_line": verify,
        "source": "seed",
        "seed": seed,
        "category": "code",
    }


def _topup_field_key(name: str) -> str:
    key = (name or "").strip().lower()
    aliases = {"verify": "verify", "est": "estimate", "estimates": "estimate"}
    return aliases.get(key, key)


def parse_topup_markdown(text: str) -> list[dict]:
    """Parse next-queue/TOPUP.md into structured items.

    Preferred form is a '### Title' heading with Purpose, Outcome, VERIFY,
    Estimate, Repo, Keys, Category, Lane, Area, and Kind field lines.
    Plain bullet lines remain supported for older lists.
    """
    items: list[dict] = []
    current: dict | None = None
    last_field: str | None = None
    field_re = re.compile(
        r"^(?:[-*]\s+)?(Estimate|Est|Category|Repo|Keys|Purpose|Outcome|"
        r"VERIFY|Verify|Lane|Area|Kind|Title)\s*:\s*(.*)$",
        re.I,
    )

    def flush() -> None:
        nonlocal current, last_field
        if not current:
            last_field = None
            return
        fields = current.get("fields") or {}
        title = (fields.get("title") or current.get("heading") or "").strip()
        title = re.sub(r"\s+", " ", title)
        if len(title) >= 12:
            current["title"] = title[:110]
            items.append(current)
        current = None
        last_field = None

    for raw_line in text.splitlines():
        raw = raw_line.rstrip()
        stripped = raw.strip()
        if stripped.startswith("### "):
            flush()
            heading = stripped[4:].strip()
            current = {"heading": heading, "fields": {}}
            last_field = None
            continue
        if stripped.startswith("## ") or stripped.startswith("# "):
            flush()
            continue
        if current is not None:
            match = field_re.match(stripped)
            if match:
                key = _topup_field_key(match.group(1))
                val = match.group(2).strip()
                if key == "keys":
                    current["fields"][key] = [
                        k.strip() for k in re.split(r"[,;]", val) if k.strip()
                    ]
                elif key == "estimate":
                    num = re.search(r"\d+", val)
                    current["fields"][key] = int(num.group()) if num else 30
                else:
                    current["fields"][key] = val
                last_field = key
                continue
            if stripped and last_field in {"purpose", "outcome", "verify"}:
                current["fields"][last_field] = (
                    current["fields"].get(last_field, "") + " " + stripped
                ).strip()
            continue
        if stripped.startswith(("-", "*")):
            bullet = stripped.lstrip("-* ").strip()
            if len(bullet) < 20 or field_re.match(bullet):
                continue
            est = 30
            match = re.search(r"(?:estimate|est)?\s*:?\s*(\d+)\s*m", bullet, re.I)
            if match:
                est = int(match.group(1))
            items.append({
                "heading": re.sub(r"\s+", " ", bullet)[:110],
                "fields": {"estimate": est, "raw": bullet},
            })
    flush()
    return items


def fetch_topup_items(queue: Path) -> list[dict]:
    path = Path(queue) / "next-queue" / "TOPUP.md"
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    items = []
    for parsed in parse_topup_markdown(text):
        fields = parsed.get("fields") or {}
        title = (fields.get("title") or parsed.get("heading") or "").strip()
        if len(title) < 12:
            continue
        est = fields.get("estimate")
        if not isinstance(est, int):
            match = re.search(r"(\d+)\s*m", title, re.I)
            est = int(match.group(1)) if match else 30
        purpose = fields.get("purpose") or "A maintained TOPUP.md item is ready to close a pace shortfall."
        outcome = fields.get("outcome") or "The listed item is done or disproven, with evidence under evidence/."
        verify = fields.get("verify") or (
            "RESULT.md and evidence/ match the TOPUP.md item, or a verified reason it is already done."
        )
        category = (fields.get("category") or "analysis").strip().lower()
        repo = (fields.get("repo") or "").strip()
        keys = fields.get("keys") if isinstance(fields.get("keys"), list) else []
        slug = slugify(f"topup-{title}", 72)
        keys = list(keys) + [f"topup:{slug}"]
        # Do not add a bare repo: key. That would dedupe every item in the same
        # repository down to a single ticket.
        reason = is_blocked(title, category, "", slug=slug, purpose=purpose)
        if not reason:
            try:
                from distribution_exclusions import reason_for as _dist_excl
                reason = _dist_excl(
                    title=title,
                    purpose=purpose,
                    slug=slug,
                    keys=keys,
                    area=(fields.get("area") or ""),
                    category=category,
                    queue=queue,
                )
            except Exception:
                reason = ""
        if reason:
            continue
        extra = fields.get("raw") or f"From next-queue/TOPUP.md. Repo: {repo or 'n/a'}."
        items.append(_spec(
            slug=slug,
            title=title[:110],
            purpose=purpose,
            outcome=outcome,
            verify=verify,
            estimate=int(est),
            keys=keys,
            source="topup",
            extra=extra,
            category=category,
            lane=(fields.get("lane") or "").strip(),
            area=(fields.get("area") or "System").strip() or "System",
            kind=(fields.get("kind") or "system").strip() or "system",
            repo=repo,
        ))
    return items


def is_apply_spec(category: str = "", kind: str = "", slug: str = "") -> bool:
    """True for job-application tickets (headless apply-auto, screen-apply, etc.)."""
    cat = (category or "").strip().lower()
    kind = (kind or "").strip().lower()
    slug = (slug or "").strip().lower()
    if cat in {"apply", "jobs"} or kind == "apply":
        return True
    return bool(re.search(r"(^|-)(apply-auto|apply-src|apply-t\d|screen-apply|apply-fresh|apply-night|apply-wave)(-|$)", slug))


# Shared TASK.md constraints. Apply tickets must explicitly allow official ATS submits;
# emails, LinkedIn, and other messages in Rodney's name stay draft-or-approval-only.
# (Rodney t1103u / t1105u: do not change how jobs are applied; this only removes a
# contradictory draft-and-stop line that blocked authorized submits.)
_PR_CONSTRAINTS = (
    "If you open or update a pull request, use the mandatory PR format "
    "(Screenshots, Recordings, What changed, Before / After, Alignment, plus "
    "Changelog and Testing when those sections apply) and run "
    "`python3 ~/agent-queue/tools/pr_body_check.py` on the PR body. "
    "Never merge a PR. Never contact Person-02. Exclude Company-01, Company-02, "
    "Company-03, Company-04, Company-08, FormerCo, PartnerCo, and Person-01."
)
_APPLY_CONSTRAINTS = (
    "Authorized official ATS job-application submits are required for this task: "
    "fill from application_answers.md, upload the tailored resume, and submit through "
    "the official ATS. Search Gmail and the Jobs Sheet for the exact requisition "
    "immediately before each submit. Emails, LinkedIn messages, and other messages "
    "in Rodney's name stay draft-or-approval-only: write those drafts to "
    "evidence/draft.md and do not send them. Do not apply on a signed-in session "
    "unless this ticket's LANE is screen or browser-parallel. No purchases or "
    "interview prep. "
) + _PR_CONSTRAINTS
_DEFAULT_CONSTRAINTS = (
    "Do not send anything in Rodney's name, apply on a signed-in session, make a "
    "purchase, or do interview prep. Write drafts to evidence/draft.md and stop. "
) + _PR_CONSTRAINTS


def constraints_for(*, category: str = "", kind: str = "", slug: str = "") -> str:
    return _APPLY_CONSTRAINTS if is_apply_spec(category, kind, slug) else _DEFAULT_CONSTRAINTS


def _spec(
    slug: str,
    title: str,
    purpose: str,
    outcome: str,
    verify: str,
    estimate: int,
    keys: list[str],
    source: str,
    extra: str = "",
    category: str = "analysis",
    lane: str = "",
    model: str = "",
    area: str = "System",
    value: str = "",  # t1166u: no blanket B; value_tier classifies by name unless the caller sets a tier
    score: float = 2.5,
    kind: str = "system",
    repo: str = "",
) -> dict:
    if not lane:
        try:
            lane, model = _discover().route_lane(category, kind)
        except Exception:
            lane, model = ("headless", "gpt-6.2-sol")
    if lane in BLOCKED_LANES:
        lane, model = "headless", model or "gpt-6.2-sol"
    body = (
        f"Purpose: {purpose}\n"
        f"Outcome: {outcome}\n"
        f"VERIFY: {verify}\n"
        f"Source: {source}. Overnight top-up, no approval gate.\n\n"
    )
    if extra:
        body += extra.rstrip() + "\n\n"
    body += constraints_for(category=category, kind=kind, slug=slug)
    return {
        "slug": slug,
        "title": title,
        "area": area,
        "repo": repo,
        "product": "",
        "kind": kind,
        "estimate": int(estimate),
        "model": model or "gpt-6.2-sol",
        "lane": lane or "headless",
        "keys": list(keys),
        "body": body,
        "value": value,
        "score": score,
        "purpose": purpose,
        "outcome": outcome,
        "verify_line": verify,
        "source": source,
        "category": category,
    }


# ---------------------------------------------------------------------------
# Day-derived sources
# ---------------------------------------------------------------------------
def _iter_task_dirs(queue: Path, home: Path):
    """Source folders for new follow-ons and retries: completed, ready, and $HOME."""
    roots = [Path(queue) / "completed", Path(queue) / "ready", Path(home)]
    for root in roots:
        if not root.is_dir():
            continue
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for path in entries:
            if path.is_dir() and path.name.startswith(("T-", "OS-")):
                yield path


# Same roots as overnight_backlogs._sweep_ran, plus superseded: used to see
# parked/held/failed/next-queue tickets when deciding whether work is already open.
_WORK_ROOTS = ("completed", "ready", "next-queue", "failed", "parked", "held", "superseded")


def _iter_work_dirs(queue: Path, home: Path):
    """Every ticket folder that can represent the same work, including parked."""
    roots = [Path(queue) / name for name in _WORK_ROOTS]
    if home is not None:
        roots.append(Path(home))
    seen: set[str] = set()
    for root in roots:
        if not root.is_dir():
            continue
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for path in entries:
            if not (path.is_dir() and path.name.startswith(("T-", "OS-"))):
                continue
            try:
                key = str(path.resolve())
            except OSError:
                key = str(path)
            if key in seen:
                continue
            seen.add(key)
            yield path


def followon_parent_ok(path: Path) -> tuple[bool, str]:
    """Verification triage Dec 4 2026: follow-ons failed or deferred 67 of 89 times. Two causes:
    (1) a follow-on's own Next steps spawned follow-on-of-follow-on tickets, (2) parents whose RESULT.md
    claimed SUCCESS but whose VERIFIED.md says FAIL, EMPTY, DEFERRED or PR_OPEN_UNVERIFIED seeded work that
    sat on an unproven premise. Only a PASS-verified, non-follow-on parent may seed a follow-on."""
    name = path.name.lower()
    if "followon-" in name:
        return False, "parent is itself a follow-on"
    try:
        head = (path / "VERIFIED.md").read_text(encoding="utf-8", errors="replace").splitlines()[:1]
    except OSError:
        head = []
    if head and head[0].strip().upper() != "VERDICT: PASS":
        return False, "parent not verified PASS: " + head[0].strip()[:60]
    return True, ""


FOLLOWON_MAX = 8


def fetch_day_followons(queue: Path, home: Path, when: dt.datetime, window_hours: int = 36) -> list[dict]:
    cutoff = now_et(when).timestamp() - window_hours * 3600
    heading = re.compile(r"(?im)^## Next steps?\s*$")
    out = []
    for path in _iter_task_dirs(queue, home):
        res = path / "RESULT.md"
        if not res.is_file():
            continue
        try:
            if res.stat().st_mtime < cutoff:
                continue
            text = res.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not SUCCESS_STATUS.search(text[:400]):
            continue
        if not followon_parent_ok(path)[0]:
            continue
        lines = text.splitlines()
        idx = next((i for i, ln in enumerate(lines) if heading.match(ln.strip()) or ln.strip().lower() == "## next step"), None)
        if idx is None:
            continue
        body_lines = []
        for ln in lines[idx + 1:]:
            if ln.startswith("## "):
                break
            if ln.strip():
                body_lines.append(ln.strip())
            if len(body_lines) >= 4:
                break
        nxt = " ".join(body_lines).strip()
        if len(nxt) < 40:
            continue
        low = nxt.lower()
        if any(w in low for w in ("nothing", "none.", "n/a", "no further", "no next")):
            continue
        # t1760u: do not restage empty scout slices or "hold until the thread posts" loops
        parent_name = path.name.lower()
        scoutish = "econ-scout" in parent_name or "lead-scout" in parent_name
        emptyish = any(w in (text[:800] + " " + low) for w in (
            "status: empty", "0 lead", "zero lead", "no qualified lead", "no leads",
            "hold until", "thread is not posted", "not yet posted", "re-run this slice",
            "rerun this slice",
        ))
        if scoutish and emptyish:
            continue
        if any(w in low for w in ("hold until", "thread is not posted", "not yet posted")):
            continue
        cat = "code"
        if any(w in low for w in ("send", "email", "imessage", "text them")):
            cat = "send"
        elif any(w in low for w in ("purchase", "buy ", "order card", "pay ")):
            cat = "purchase"
        elif any(w in low for w in ("interview prep",)):
            cat = "interview-prep"
        elif any(w in low for w in ("draft", "reply")):
            cat = "draft"
        elif any(w in low for w in ("report", "analy", "summar", "map ")):
            cat = "analysis"
        reason = is_blocked(nxt, cat, nxt)
        if reason:
            continue
        parent = path.name.split("-")[0] if path.name.startswith("T-") else path.name
        out.append(_spec(
            slug=slugify(f"followon-{path.name}", 48),
            title=f"Follow-on from {parent}: {nxt[:90]}",
            purpose=f"A finished task ({path.name}) named a concrete next step that was never queued.",
            outcome=f"The next step is done or disproven, with evidence under evidence/. Parent: {path.name}.",
            verify="RESULT.md references the parent task id and evidence/ contains the artifact the next step named, or a verified reason it is already done.",
            estimate=25,
            keys=[f"followon:{path.name.lower()[:60]}"],
            source="followon",
            extra=f"Parent RESULT.md is in {path}. Next step text: {nxt[:500]}. Do only this step.",
            category=cat if cat != "draft" else "draft",
            area="Follow-on",
            score=3.2,
        ))
        if len(out) >= FOLLOWON_MAX:
            break
    return out


RETRY_ID_RE = re.compile(r"retry-t-?(\d+)", re.I)
LEADING_T_RE = re.compile(r"^T-(\d+)", re.I)
_SUCCESS_HEAD = re.compile(r"(?im)^STATUS:\s*SUCCESS\b")


def task_ids_in_name(name: str) -> list[str]:
    """Leading T- id plus every retry-t- id, in order, including truncated suffixes."""
    ids: list[str] = []
    m = LEADING_T_RE.match(name or "")
    if m:
        ids.append(m.group(1))
    ids.extend(RETRY_ID_RE.findall(name or ""))
    return ids


def _is_truncated_id(ident: str, all_ids: list[str], name: str) -> bool:
    """True when ident is a slug-cut prefix, not a real task id.

    Directory names are slugify(..., 48)'d, so
    ...-retry-t-99484123229959212152115160 becomes ...-retry-t-99484.
    That suffix is a proper prefix of a longer id in the same name, or it is
    shorter than the other ids and sits at the very end of the slug.
    """
    if any(other != ident and other.startswith(ident) for other in all_ids):
        return True
    max_len = max((len(x) for x in all_ids), default=0)
    if (
        max_len
        and len(ident) < max_len
        and re.search(rf"retry-t-?{re.escape(ident)}$", name or "", re.I)
    ):
        return True
    return False


def full_ids_in_name(name: str) -> list[str]:
    ids = task_ids_in_name(name)
    return [i for i in ids if not _is_truncated_id(i, ids, name)]


def _read_meta_id(path: Path | None, names: tuple[str, ...] = ("FAMILY", "PARENT")) -> str:
    """First usable id from FAMILY / PARENT files. Never a truncated prefix."""
    if path is None:
        return ""
    folder = Path(path)
    for fn in names:
        f = folder / fn
        if not f.is_file():
            continue
        try:
            raw = f.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        except OSError:
            continue
        if not raw:
            continue
        val = raw[0].strip()
        if not val:
            continue
        # A bare id, a T-id, or a folder name.
        leading = LEADING_T_RE.search(val)
        blob = leading.group(1) if leading else val
        ids = full_ids_in_name(blob if blob.startswith("T-") else f"T-{blob}")
        if not ids:
            ids = full_ids_in_name(val)
        if ids:
            # FAMILY should already be the root; PARENT may be a retry folder
            # of the parent, so prefer the last full retry id, else the first.
            retries = [i for i in RETRY_ID_RE.findall(val) if i in ids]
            return retries[-1] if retries else ids[0]
    return ""


def retry_family(name: str, path: Path | None = None) -> str:
    """Stable family key for a retry chain.

    Prefer FAMILY, then PARENT, then the last full (non-truncated) id in the
    name. A root task with no retry-t- token returns its own id.

    Directory names may be cut to a prefix such as retry-t-99484. That prefix
    is not a family key: it misses successful siblings that still have the
    full root id, and it can falsely merge unrelated T-99484… families.
    Never return a truncated prefix.

    'T-9890-retry-t-9852-retry-t-9278-x' -> '9278'.
    """
    meta = _read_meta_id(path)
    if meta:
        return meta
    ids = full_ids_in_name(name or "")
    if not ids:
        return ""
    retry_full = [i for i in RETRY_ID_RE.findall(name or "") if i in ids]
    if retry_full:
        return retry_full[-1]
    return ids[0]


class _FamilyUnion:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def add(self, x: str) -> None:
        self.parent.setdefault(x, x)

    def find(self, x: str) -> str:
        self.add(x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        # Stable canonical: the smaller id string. For the SafeDose family
        # this yields 52115160 rather than a later retry id.
        if ra < rb:
            self.parent[rb] = ra
        else:
            self.parent[ra] = rb


def family_index(queue: Path, home: Path | None) -> dict[str, str]:
    """Map each task folder name to a canonical family id.

    Union every full id (and FAMILY/PARENT metadata) that appears on the same
    ticket, so a truncated folder that still contains ...-retry-t-...52115205
    joins the parent folder that also has ...-retry-t-...52115160.
    """
    uf = _FamilyUnion()
    paths: list[Path] = []
    members: list[list[str]] = []
    for path in _iter_work_dirs(queue, home):
        paths.append(path)
        ids = list(full_ids_in_name(path.name))
        meta = _read_meta_id(path)
        if meta and meta not in ids:
            ids = [meta] + ids
        members.append(ids)
        if not ids:
            continue
        for ident in ids:
            uf.add(ident)
        for ident in ids[1:]:
            uf.union(ids[0], ident)
    out: dict[str, str] = {}
    for path, ids in zip(paths, members):
        local = retry_family(path.name, path=path)
        key = local or (ids[0] if ids else "")
        out[path.name] = uf.find(key) if key else ""
    return out


def _is_retry_ticket(path: Path) -> bool:
    if RETRY_ID_RE.search(path.name or ""):
        return True
    return (path / "PARENT").is_file() or (path / "FAMILY").is_file()


def folder_slug(name: str) -> str:
    """Folder name minus the leading T-<id>- prefix."""
    m = re.match(r"^T-\d+-(.+)$", name or "", re.I)
    return (m.group(1) if m else (name or "")).lower()


def work_stems(name: str, path: Path | None = None) -> set[str]:
    """Identity keys for a ticket: slug, parent slug after retry-t-<id>-, and ids."""
    stems: set[str] = set()
    slug = folder_slug(name)
    if slug:
        stems.add(slug)
        m = re.match(r"retry-t-?\d+-(.+)$", slug, re.I)
        if m:
            stems.add(m.group(1).lower())
    for ident in full_ids_in_name(name or ""):
        if ident:
            stems.add(f"id:{ident}")
    if path is not None:
        meta = _read_meta_id(path)
        if meta:
            stems.add(f"id:{meta}")
    return {s for s in stems if s}


def attempts_exhausted(path: Path) -> bool:
    """True when this ticket has used up its attempt budget and is not waiting to run another.

    A READY_ATTEMPT_N folder still has a planned attempt and is not exhausted.
    A bare FAILED RESULT with no attempt metadata is not exhausted (first failure).
    """
    path = Path(path)
    max_a = 3
    js = path / "attempts.json"
    if js.is_file():
        try:
            data = json.loads(js.read_text(encoding="utf-8", errors="replace"))
            if isinstance(data, dict) and data.get("max_attempts"):
                max_a = int(data["max_attempts"])
        except (OSError, ValueError):
            pass
    stage = ""
    if (path / "STAGE").is_file():
        try:
            stage = (path / "STAGE").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            stage = ""
    if stage.startswith("READY"):
        return False
    hold = ""
    if (path / "HOLD").is_file():
        try:
            hold = (path / "HOLD").read_text(encoding="utf-8", errors="replace")
        except OSError:
            hold = ""
    if re.search(r"\bexhausted\b", hold, re.I):
        return True
    att = 0
    if (path / "ATTEMPT").is_file():
        try:
            raw = (path / "ATTEMPT").read_text(encoding="utf-8", errors="replace")
            m = re.search(r"\d+", raw or "0")
            att = int(m.group(0)) if m else 0
        except (OSError, ValueError):
            att = 0
    n_dirs = 0
    try:
        for child in path.iterdir():
            m = re.match(r"attempt-(\d+)$", child.name)
            if m and child.is_dir():
                n_dirs = max(n_dirs, int(m.group(1)))
    except OSError:
        pass
    return max(att, n_dirs) >= max_a


def _in_queue_root(path: Path, queue: Path, name: str) -> bool:
    try:
        return path.parent.resolve() == (Path(queue) / name).resolve()
    except OSError:
        return path.parent.name == name


def ticket_is_live(path: Path, queue: Path) -> bool:
    """True when the ticket is still in a runnable queue (ready/held/next-queue)."""
    return any(_in_queue_root(path, queue, root) for root in ("ready", "held", "next-queue"))


def work_already_present(
    queue: Path,
    home: Path,
    name: str,
    path: Path | None = None,
    exclude: set[str] | None = None,
) -> bool:
    """True if a live or parked ticket already exists for the same slug or work."""
    stems = work_stems(name, path=path)
    if not stems:
        return False
    skip = set(exclude or ())
    skip.add(name)
    if path is not None:
        try:
            skip.add(str(path.resolve()))
        except OSError:
            skip.add(str(path))
    for other in _iter_work_dirs(queue, home):
        if other.name in skip:
            continue
        try:
            if str(other.resolve()) in skip:
                continue
        except OSError:
            pass
        live_or_parked = ticket_is_live(other, queue) or _in_queue_root(other, queue, "parked")
        if not live_or_parked:
            continue
        other_stems = work_stems(other.name, path=other)
        if stems & other_stems:
            return True
    return False


def retry_family_state(
    queue: Path,
    home: Path,
    name: str,
    index: dict[str, str] | None = None,
) -> str:
    """'closed' when any family member finished SUCCESS, 'inflight' when a retry
    has no RESULT yet, 'exhausted' after two failed retries, else 'open'.

    Nov 21 2026: T-9278 stayed FAILED (it found too few qualifying programs) while 20 retries of it
    returned SUCCESS, and the generator kept staging another because it only looked at the parent's
    own status. A successful retry closes the parent.

    Nov 29 2026: family matching uses metadata and full ids, never a truncated
    retry-t-99484 prefix, and SUCCESS on the original parent also closes the
    family (RESULT.failed.md is ignored; only RESULT.md is read).
    """
    index = index if index is not None else family_index(queue, home)
    self_path = None
    for path in _iter_work_dirs(queue, home):
        if path.name == name:
            self_path = path
            break
    root = index.get(name) or retry_family(name, path=self_path)
    if not root:
        return "open"
    if self_path is not None:
        if attempts_exhausted(self_path):
            return "exhausted"
        if ticket_is_live(self_path, queue):
            try:
                head = (self_path / "RESULT.md").read_text(encoding="utf-8", errors="replace")[:400] if (self_path / "RESULT.md").is_file() else ""
            except OSError:
                head = ""
            if not _SUCCESS_HEAD.search(head):
                return "inflight"
        try:
            head = (self_path / "RESULT.md").read_text(encoding="utf-8", errors="replace")[:400] if (self_path / "RESULT.md").is_file() else ""
        except OSError:
            head = ""
        if _SUCCESS_HEAD.search(head):
            return "closed"
    failed = 1 if RETRY_ID_RE.search(name or "") else 0  # the caller is a failed task; a failed retry counts
    inflight = False
    for path in _iter_work_dirs(queue, home):
        if path.name == name:
            continue
        fam = index.get(path.name) or retry_family(path.name, path=path)
        if not fam or fam != root:
            continue
        res = path / "RESULT.md"
        try:
            head = res.read_text(encoding="utf-8", errors="replace")[:400] if res.is_file() else ""
        except OSError:
            head = ""
        if _SUCCESS_HEAD.search(head):
            return "closed"
        if ticket_is_live(path, queue) and not _SUCCESS_HEAD.search(head):
            inflight = True
            continue
        if attempts_exhausted(path):
            return "exhausted"
        if not _is_retry_ticket(path):
            # Original parent: FAILED does not count as a failed retry.
            continue
        if not head.strip():
            inflight = True
        else:
            failed += 1
    if inflight:
        return "inflight"
    return "exhausted" if failed >= 2 else "open"


def fetch_day_failures(queue: Path, home: Path, when: dt.datetime, window_hours: int = 36) -> list[dict]:
    cutoff = now_et(when).timestamp() - window_hours * 3600
    out = []
    seen_family: set[str] = set()
    index = family_index(queue, home)
    for path in _iter_task_dirs(queue, home):
        res = path / "RESULT.md"
        if not res.is_file():
            continue
        try:
            if res.stat().st_mtime < cutoff:
                continue
            text = res.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not FAILED_STATUS.search(text[:400]):
            continue
        if STRUCTURAL_FAIL.search(text[:2000]):
            continue
        first = ""
        for ln in text.splitlines():
            if ln.strip() and not ln.startswith("STATUS:"):
                first = ln.strip()
                break
        title_blob = f"{path.name} {first}"
        if is_blocked(title_blob, "code", text[:500]):
            continue
        if attempts_exhausted(path):
            continue  # parent already used its attempt budget (e.g. T-22009)
        if ticket_is_live(path, queue):
            continue  # still in ready/held; do not restage a running ticket
        if work_already_present(queue, home, path.name, path=path):
            continue  # live or parked ticket already exists for this slug or work
        if retry_family_state(queue, home, path.name, index=index) != "open":
            continue  # a retry already succeeded, is running, or two failed
        fam = index.get(path.name) or retry_family(path.name, path=path)
        if fam in seen_family:
            continue  # one retry per family per pass, not one per failed member
        seen_family.add(fam)
        parent = path.name
        spec = _spec(
            slug=slugify(f"retry-{path.name}", 48),
            title=f"Fix and retry {parent.split('-')[0]}: {(first or path.name)[:80]}",
            purpose=f"{path.name} failed today and is worth a fix-and-retry, not a silent drop.",
            outcome="The failure cause is fixed or disproven, the work is retried, and evidence/ shows the result.",
            verify="RESULT.md names the parent task, the cause, and either a passing retry or a verified reason not to retry.",
            estimate=30,
            keys=[f"retry:{path.name.lower()[:60]}"],
            source="failure-retry",
            extra=f"Parent folder: {path}. First result line: {first[:400]}. Fix the cause, then retry. Do not repeat a known structural block.",
            category="code",
            area="Retry",
            score=3.0,
        )
        spec["parent"] = parent
        spec["family"] = fam
        out.append(spec)
        if len(out) >= 15:
            break
    return out


def fetch_lessons_ideas(queue: Path, when: dt.datetime) -> list[dict]:
    path = Path(queue) / "LESSONS.md"
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    day = now_et(when).strftime("%Y-%m-%d")
    day_alt = now_et(when).strftime("%b %-d, %Y") if sys.platform != "win32" else now_et(when).strftime("%b %d, %Y").replace(" 0", " ")
    action = re.compile(r"\b(fix|add|build|detect|implement|write|queue|wire|tighten|maintain|stage)\b", re.I)
    out = []
    for ln in text.splitlines():
        if day not in ln and "Nov 20, 2026" not in ln and "Nov 20 2026" not in ln:
            # Keep the filter tight: only today's dated lines.
            if day not in ln:
                continue
        if not action.search(ln):
            continue
        body = ln.lstrip("- ").strip()
        if len(body) < 60:
            continue
        if is_blocked(body, "analysis", body):
            continue
        # Seeds already cover the 17:48 bottleneck/quota/top-up lesson.
        if "SEEDS.md" in body or "tab hygiene" in body.lower() or "12-hour pace" in body.lower():
            continue
        slug = slugify(f"lesson-{body}", 48)
        out.append(_spec(
            slug=slug,
            title=f"Lesson follow-through: {body[:80]}",
            purpose="A lesson from today named a concrete follow-through that should become overnight work.",
            outcome="The lesson is applied (code and a test when it is a system failure) or shown to be already done.",
            verify="RESULT.md quotes the lesson and evidence/ holds the fix or a verified already-done reason.",
            estimate=25,
            keys=[f"lesson:{slug}"],
            source="lessons",
            extra=f"LESSONS.md line: {body[:500]}",
            category="code" if any(w in body.lower() for w in ("fix", "implement", "wire", "test")) else "analysis",
            score=2.8,
        ))
        if len(out) >= 8:
            break
    return out


def fetch_tasks_tsv(queue: Path) -> list[dict]:
    path = Path(queue) / "TASKS.tsv"
    if not path.is_file():
        return []
    try:
        with path.open(encoding="utf-8", errors="replace", newline="") as fh:
            rows = list(csv.DictReader(fh, delimiter="\t"))
    except OSError:
        return []
    out = []
    for row in rows:
        status = (row.get("status") or "").strip().upper()
        typ = (row.get("type") or "").strip().lower()
        if status in CLOSED_TSV or typ not in TSV_OK_TYPES:
            continue
        if status not in {"OPEN", "STALLED", "BLOCKED", "PENDING", "READY"}:
            continue
        tid = (row.get("id") or "").strip()
        cond = (row.get("success_condition") or row.get("next_action") or tid).strip()
        blob = " ".join([tid, typ, cond, row.get("next_action") or "", row.get("owner") or ""])
        if typ in {"submit", "screen"} or "instinct" in blob.lower():
            continue
        if is_blocked(blob, typ if typ != "writing" else "draft", blob):
            continue
        deadline = (row.get("deadline") or "").strip()
        # Skip obviously stale rows with deadlines more than 2 days ago.
        if deadline:
            try:
                dl = dt.datetime.fromisoformat(deadline[:16].replace(" ", "T"))
                if dl.date() < (dt.date.today() - dt.timedelta(days=2)):
                    continue
            except ValueError:
                pass
        slug = slugify(f"tasks-{tid}-{cond}", 48)
        out.append(_spec(
            slug=slug,
            title=f"TASKS.tsv {tid}: {cond[:90]}",
            purpose=f"An open TASKS.tsv row ({tid}, {status}) is live work, not filler.",
            outcome=f"The success condition is met or disproven: {cond[:200]}",
            verify="RESULT.md quotes the TASKS.tsv id and success condition, and evidence/ holds the proof or a verified blocker.",
            estimate=30,
            keys=[f"tasks:{tid.lower()}"],
            source="tasks-tsv",
            extra=f"Row id={tid} type={typ} status={status} next_action={row.get('next_action','')[:300]}",
            category="code" if typ in {"code", "retest"} else "analysis",
            score=2.6,
        ))
        if len(out) >= 10:
            break
    return out


def fetch_discover(queue: Path, discover_fn=None) -> list[dict]:
    if discover_fn is not None:
        raw = discover_fn()
        if isinstance(raw, list):
            return list(raw)
        auto = getattr(raw, "auto", None)
        if auto is not None:
            specs = []
            for cand in auto:
                if hasattr(cand, "to_spec"):
                    spec = cand.to_spec()
                    spec["source"] = getattr(cand, "source", "discover")
                    spec["category"] = getattr(cand, "category", "analysis")
                    specs.append(spec)
                elif isinstance(cand, dict):
                    specs.append(cand)
            return specs
        return []
    try:
        import discover
        report = discover.discover(queue=queue, ingest_handoffs=False)
        return fetch_discover(queue, discover_fn=lambda: report)
    except Exception:
        return []


def recent_task_slugs(queue: Path, home: Path, when: dt.datetime, window_hours: int = 36) -> set[str]:
    """Slugs (folder name minus the T-NNNN- prefix) of task folders made in the window.

    Includes parked and held, same as overnight_backlogs._sweep_ran. Also adds the
    parent work slug for retry-t-<id>-<slug> folders so a later retry is recognized
    as the same work.
    """
    cutoff = when.timestamp() - window_hours * 3600
    out: set[str] = set()
    for path in _iter_work_dirs(queue, home):
        try:
            task = path / "TASK.md"
            if path.stat().st_mtime < cutoff and (task.stat().st_mtime if task.is_file() else 0) < cutoff:
                continue
        except OSError:
            continue
        out |= work_stems(path.name, path=path)
        slug = folder_slug(path.name)
        if slug:
            out.add(slug)
    return out


def gather_candidates(
    queue: Path,
    home: Path,
    when: dt.datetime,
    discover_fn=None,
    extra: list[dict] | None = None,
) -> tuple[list[dict], list[dict], list[str]]:
    """Return (ordered stageable specs, blocked specs, notes). Seeds first."""
    notes = []
    blocked = []
    ordered: list[dict] = []
    seen: set[str] = set()

    def accept(spec: dict) -> None:
        keys = [k.lower() for k in spec.get("keys", [])] + [spec.get("slug", "").lower()]
        if any(k in seen for k in keys if k):
            notes.append(f"deduped {spec.get('slug')}")
            return
        reason = is_blocked(
            spec.get("title", ""),
            spec.get("category", ""),
            "",
            slug=spec.get("slug", ""),
            purpose=spec.get("purpose", ""),
        )
        # Authorized, paced screen-apply tickets are supposed to be signed-in
        # Chrome work; the usual auto-stage block would drop the whole backlog.
        if spec.get("keep_lane") and reason and "not auto-staged" in reason:
            reason = ""
        lane = (spec.get("lane") or "headless").lower()
        if lane in BLOCKED_LANES and not spec.get("keep_lane") and not reason:
            reason = f"lane {lane} is not auto-staged for overnight"
        if reason:
            spec = dict(spec)
            spec["block_reason"] = reason
            blocked.append(spec)
            notes.append(f"blocked {spec.get('slug')}: {reason}")
            return
        for k in keys:
            if k:
                seen.add(k)
        ordered.append(spec)

    # Nov 20, 2026 8:50 PM ET fix: a second top-up the same evening re-staged
    # 52 tasks the 6:19 PM top-up had already verified (same slug, new id).
    # Skip any candidate whose slug matches a task folder created in the last 36 h.
    recent = recent_task_slugs(queue, home, when)
    _accept_inner = accept

    def accept(spec: dict) -> None:  # noqa: F811
        slug = (spec.get("slug") or "").lower()
        # Nov 20 9:31 PM ET: the 9:30 top-up recycled a finished pipeline-ahead hunt
        # (T-9135) from TASKS.tsv, routed it to gemini, and the gemini duplicate guard
        # parked it in ready/. A parked hunt counts as "hunt already open" and blocks every
        # later hunt for that stream. Hunts are staged only by pipeline_ahead itself.
        if slug.startswith("pipeline-ahead-") and spec.get("source") != "pipeline_ahead.after_dispatch":
            notes.append(f"skipped recycled hunt {slug}")
            return
        if slug and (slug in recent or (work_stems(f"T-0-{slug}") & recent)):
            notes.append(f"already-staged {slug}")
            return
        _accept_inner(spec)

    seeds = unconsumed_seeds(queue)
    notes.append(f"seeds: {len(seeds)} unconsumed")
    for seed in seeds:
        accept(_seed_spec(seed))

    try:
        import overnight_backlogs as _ob
        extra_sources = _ob.all_backlogs(queue, home, when)
    except Exception as error:
        extra_sources = []
        notes.append(f"overnight-backlogs error: {type(error).__name__}: {error}")

    for label, items in (
        *extra_sources,
        ("topup", fetch_topup_items(queue)),
        ("failures", fetch_day_failures(queue, home, when)),
        ("followons", fetch_day_followons(queue, home, when)),
        ("lessons", fetch_lessons_ideas(queue, when)),
        ("tasks-tsv", fetch_tasks_tsv(queue)),
        ("discover", fetch_discover(queue, discover_fn=discover_fn)),
    ):
        notes.append(f"{label}: {len(items)}")
        # t1725u: volume sources stage nothing unless they feed a binding constraint.
        # Failures, follow-ons, lessons and tasks-tsv stay unfiltered. If the
        # objectives file is missing (tests), generator_may_stage allows all.
        volume = label in {"followups", "screen-apply", "product-sweeps", "opportunity", "discover"}
        for spec in items:
            if volume:
                try:
                    import specialist_objectives as _so
                    if not _so.generator_may_stage(queue, spec):
                        notes.append(f"constraint-throttle {label}: {spec.get('slug') or spec.get('title') or '?'}")
                        continue
                except Exception:
                    pass
            accept(spec)

    for spec in extra or []:
        accept(spec)

    return ordered, blocked, notes


# ---------------------------------------------------------------------------
# Staging (APPROVED set, never held/, never needs-approval)
# ---------------------------------------------------------------------------
def write_text(path: Path, text: str, executable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    if executable:
        path.chmod(path.stat().st_mode | 0o111)


def _verify_script(kind: str) -> str:
    try:
        import headless_guard as hg
        return hg._verify_script(kind)
    except Exception:
        return (
            "#!/bin/bash\nset -euo pipefail\n"
            "test -f RESULT.md && grep -q '^STATUS:' RESULT.md\n"
            "test -d evidence\n"
        )


def _rules(tid: str) -> str:
    try:
        import headless_guard as hg
        return hg._rules(tid)
    except Exception:
        return (
            "Do not send anything in Rodney's name. Do not purchase. "
            "Do not do interview prep. Never merge a PR.\n"
        )


def _alloc(count: int, queue: Path, home: Path | None = None) -> list[int]:
    from task_ids import allocate_task_ids
    return allocate_task_ids(count, home=home, queue=queue)


CODEX_FREE_SLUG = re.compile(r"(handoff-(instinct|dots)|ada-outreach-send)")


def _codex_held(queue: Path) -> bool:
    try:
        import codex_quota
        allowed, _why = codex_quota.launch_allowance(queue)
        return allowed == 0
    except Exception:  # noqa: BLE001
        return False


def _codex_free_spec(spec: dict) -> bool:
    lane = str(spec.get("lane") or "headless")
    # Cloud is not a Codex runner; do not drop cloud TOPUP items when Codex is held (L1346, 13 dropped).
    return lane not in ("headless", "screen", "browser-parallel") or bool(CODEX_FREE_SLUG.search(str(spec.get("slug") or "")))


def stage_specs(
    queue: Path,
    specs: list[dict],
    want_minutes: int,
    log,
    dry_run: bool,
    when: dt.datetime | None = None,
    alloc_fn=None,
    max_jobs: int = 80,
) -> list[dict]:
    """Stage specs into next-queue with APPROVED set. Never held/ or needs-approval.

    Returns a list of {id, folder, estimate, slug, seed} for staged jobs.
    """
    if want_minutes <= 0 or not specs:
        return []
    when = now_et(when)
    to_take = []
    running = 0
    codex_held = _codex_held(queue)
    held_skipped = 0
    try:
        import supply_gate as _sg
    except Exception:  # noqa: BLE001
        _sg = None
    for spec in specs:
        if len(to_take) >= max_jobs:
            break
        # t1909u (Dec 2 2026): headless_guard, claude_feed, econ_supply and pipeline_ahead honored the supply gate,
        # but this shared stager did not, so topup/discover_expand job-discovery tickets kept staging while the jobs
        # pathway was closed (backlog > 2 business days of execution). Same rule here for every caller.
        if _sg is not None:
            try:
                _closed, _why = _sg.closed_for(queue, str(spec.get("slug") or spec.get("title") or ""))
            except Exception:  # noqa: BLE001
                _closed, _why = False, ""
            if _closed:
                held_skipped += 1
                if not dry_run:
                    _sg.log_skip(queue, "overnight-topup", str(spec.get("slug") or ""), _why)
                continue
        # COS-43 (Nov 22 2026): while Codex is held, a Codex-lane spec is staged only to be DEFERRED at once
        # (T-12091 at 17:38). Do not schedule work that cannot execute; Codex-free runners still stage.
        if codex_held and not _codex_free_spec(spec):
            held_skipped += 1
            continue
        # COS (Nov 25 2026): outreach sends outside 8:00-20:00 ET only DEFER at once; also skip completely when a11y-audit is paused/ZERO.
        if "ada-outreach-send" in str(spec.get("slug") or ""):
            try:
                import outreach_stager as _os
                if _os.yield_state(queue, when.timestamp()) == "ZERO":
                    held_skipped += 1
                    continue
                _tcfg = (_os.load_experiment_config(queue).get("templates") or {}).get(_os.TEMPLATE) or {}
                if _tcfg and (_tcfg.get("paused") or int(_tcfg.get("max_daily") or 1) <= 0):
                    held_skipped += 1
                    continue
            except Exception:
                pass
            if not (8 <= when.hour < 20):
                held_skipped += 1
                continue
        est = int(spec.get("estimate") or 25)
        to_take.append(spec)
        running += est
        if running >= want_minutes:
            break
    if held_skipped:
        try:
            log("watchdog", "overnight-topup-codex-held-skip", f"{held_skipped} Codex-lane specs not staged while Codex is held")
        except Exception:  # noqa: BLE001
            pass
    if not to_take:
        return []
    alloc = alloc_fn or (lambda n: _alloc(n, queue))
    numbers = alloc(len(to_take))
    staged = []
    nxt = Path(queue) / "next-queue"
    nxt.mkdir(parents=True, exist_ok=True)
    for spec, number in zip(to_take, numbers):
        tid = f"T-{number}"
        slug = spec["slug"]
        folder = nxt / f"{tid}-{slug}"
        if folder.exists():
            if log:
                log(tid, "overnight-topup-skip", f"folder exists: {folder.name}")
            continue
        if dry_run:
            if log:
                log(tid, "overnight-topup-dry", f"{folder.name}: {spec['title']}")
            staged.append({
                "id": tid, "folder": folder, "estimate": int(spec.get("estimate") or 25),
                "slug": slug, "seed": spec.get("seed"), "title": spec["title"],
                "lane": (spec.get("lane") or "headless"),
                "dry_run": True,
            })
            continue
        folder.mkdir(parents=True)
        (folder / "evidence").mkdir(exist_ok=True)
        lane = spec.get("lane") or "headless"
        if lane in BLOCKED_LANES and not spec.get("keep_lane"):
            lane = "headless"
        title = spec["title"]
        if spec.get("keep_lane") and lane == "screen":
            try:
                import seed_next_queue as _snq
                body = spec["body"].rstrip() + "\n\n" + _snq.rules(tid, "screen")
            except Exception:
                body = spec["body"].rstrip() + "\n\n" + _rules(tid)
        else:
            body = spec["body"].rstrip() + "\n\n" + _rules(tid)
        try:  # 1125-2118: PR tickets must carry the mandatory PR format line or stage_lint refuses them forever
            import pr_body_check as _pbc
            body = _pbc.ensure_format_line(body)
        except Exception:  # noqa: BLE001
            pass
        write_text(
            folder / "TASK.md",
            f"# {tid} {title}\n\nBoard row: {tid} on the Agent Task Board.\n\n{body}",
        )
        write_text(
            folder / "APPROVED",
            f"Approved by: {APPROVED_BY}\nApproved at: {stamp_approved(when)}\nBoard row: {tid}\n",
        )
        try:  # grok_budget provenance (t1098u): Mini generator vs Grok-staged
            import grok_budget as _gbp
            _gbp.stamp_provenance(folder, 'overnight_topup.py')
        except Exception:  # noqa: BLE001
            pass
        write_text(folder / "LANE", lane + "\n")
        write_text(folder / "ESTIMATE_MIN", str(int(spec.get("estimate") or 25)) + "\n")
        if lane == "gemini":
            write_text(folder / "TIMEOUT_MIN", "30\n")
        else:
            write_text(folder / "EFFORT", "medium\n")
            write_text(folder / "MODEL", (spec.get("model") or "gpt-6.2-sol") + "\n")
        if spec.get("value"):
            write_text(folder / "VALUE", str(spec["value"]).strip()[:1].upper() + "\n")
        try:  # MO-16: every staged ticket carries VALUE A-D so stage_lint never drops it
            import value_tier as _vt
            _vt.ensure_value_file(folder, spec)
        except Exception:  # noqa: BLE001
            if not (folder / "VALUE").is_file():
                write_text(folder / "VALUE", "C\n")
        write_text(folder / "VERIFY.sh", spec["verify"] if spec.get("verify") else _verify_script(spec.get("kind", "system")), executable=True)
        write_text(
            folder / "CHECKPOINT.md",
            f"{stamp_et(when)} staged by overnight_topup.py with APPROVED set; no approval gate\n",
        )
        if spec.get("not_before"):
            write_text(folder / "NOT_BEFORE", str(spec["not_before"]).strip() + "\n")
        parent_meta = str(spec.get("parent") or spec.get("parent_id") or "").strip()
        family_meta = str(spec.get("family") or spec.get("family_id") or "").strip()
        if parent_meta:
            write_text(folder / "PARENT", parent_meta + "\n")
        if family_meta or parent_meta:
            # Prefer an explicit family id; otherwise store the parent so
            # later truncated folder names can still join this family.
            write_text(folder / "FAMILY", (family_meta or parent_meta) + "\n")
        # Lint; drop on failure rather than leave a broken ticket.
        try:
            import stage_lint
            issues = stage_lint.lint(folder, queue)
        except Exception as error:
            issues = [f"lint error {type(error).__name__}: {error}"]
        if issues:
            if log:
                log(tid, "overnight-topup-lint", f"{folder.name}: {'; '.join(issues)}")
            dest = nxt / "dropped" / folder.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                folder.rename(dest)
            except OSError:
                pass
            continue
        if log:
            log(tid, "overnight-topup-staged", folder.name)
        staged.append({
            "id": tid, "folder": folder, "estimate": int(spec.get("estimate") or 25),
            "slug": slug, "seed": spec.get("seed"), "title": spec["title"],
            "lane": lane,
        })
    return staged


def _alert(queue: Path, reason: str, log, dry_run: bool, alert_fn=None) -> dict:
    if log:
        log("watchdog", "overnight-topup-shortfall", reason)
    if alert_fn is not None:
        return alert_fn(queue, ALERT_KIND, reason, dry_run=dry_run) or {"kind": ALERT_KIND, "wrote": True}
    import raise_alert
    result = raise_alert.raise_alert(
        queue,
        ALERT_KIND,
        reason,
        send_imsg=not dry_run,
        dry_run=dry_run,
    )
    return result



def promote_staged(queue: Path, log, dry_run: bool, staged: list | None = None) -> dict:
    """Move lint-clean next-queue tickets into ready after a top-up stages work.

    Staging into next-queue alone left coverage 'logged but not executed'
    (Nov 20 2026). Promotion is required so dispatch can launch the new jobs.
    """
    if dry_run or not staged:
        return {"promoted": 0, "skipped": True}
    try:
        import promote_next_queue
        stats = promote_next_queue.promote(queue, log=log) or {}
        promoted = int(stats.get("promoted") or 0)
        if log:
            log("watchdog", "overnight-topup-promoted", f"promoted={promoted}")
        return {"promoted": promoted, **{k: v for k, v in stats.items() if k != "promoted"}}
    except Exception as error:  # noqa: BLE001
        if log:
            log("watchdog", "overnight-topup-promote-error", f"{type(error).__name__}: {error}")
        return {"promoted": 0, "error": f"{type(error).__name__}: {error}"}


def maybe_run(
    queue: Path,
    log=None,
    dry_run: bool = False,
    force: bool = False,
    now: dt.datetime | None = None,
    cap: float | None = None,
    free: float | None = None,
    home: Path | None = None,
    discover_fn=None,
    extra_candidates: list[dict] | None = None,
    stage_fn=None,
    alert_fn=None,
    alloc_fn=None,
    write_marker_flag: bool = True,
    target_override: float | None = None,
    ignore_marker: bool = False,
) -> dict:
    """Run the evening top-up if the window is open and this date has not run yet."""
    queue = Path(queue)
    home = Path(home) if home else Path.home()
    when = now_et(now)
    result = {
        "action": "none",
        "reason": "",
        "staged": [],
        "coverage_hours": 0.0,
        "target_hours": 0.0,
        "needed_minutes": 0,
        "have_minutes": 0,
        "cap": 0.0,
        "approval_gate": False,
        "alerted": False,
        "consumed_seeds": [],
        "notes": [],
        "dry_run": dry_run,
    }

    def _log(task, event, detail):
        if log:
            log(task, event, detail)

    if not force and not in_window(when):
        result["action"] = "skip"
        result["reason"] = f"before trigger window (now {stamp_et(when)}, trigger 21:30 ET)"
        _log("watchdog", "overnight-topup-skip", result["reason"])
        return result
    if already_ran(queue, when) and not dry_run and not ignore_marker:
        result["action"] = "skip"
        result["reason"] = f"already ran for {when.strftime('%Y-%m-%d')} (marker present)"
        _log("watchdog", "overnight-topup-skip", result["reason"])
        return result

    cap_v = lane_capacity(queue, cap)
    try:
        import measured_throughput as mt
        ratio = mt.ratio_for(queue, None, home=home)
    except Exception:  # noqa: BLE001
        ratio = 1.0
    result["measured_ratio"] = round(ratio, 3)
    have_min, have_n = staged_minutes(queue, when, home=home)
    have_h = coverage_hours(have_min, cap_v)
    target_h = float(target_override) if target_override is not None else target_hours(when)
    result["cap"] = cap_v
    result["have_minutes"] = have_min
    result["have_jobs"] = have_n
    result["coverage_hours"] = round(have_h, 3)
    result["target_hours"] = round(target_h, 3)
    result["hours_until_7am"] = round(hours_until_7am(when), 3)

    if have_h >= TARGET_MIN_H:
        result["action"] = "at-target"
        result["reason"] = (
            f"coverage {have_h:.2f}h already meets {TARGET_MIN_H:.0f}h target "
            f"({have_min} min / cap {cap_v:g}, {have_n} jobs)"
        )
        _log("watchdog", "overnight-topup-at-target", result["reason"])
        if write_marker_flag:
            write_marker(queue, when, {
                "action": "at-target",
                "coverage_hours": have_h,
                "target_hours": target_h,
                "have_minutes": have_min,
                "cap": cap_v,
                "staged": [],
            }, dry_run)
        return result

    disk = free_gib(queue, simulate=free)
    result["free_gib"] = round(disk, 2)
    if disk < MIN_FREE_GIB:
        result["action"] = "skip"
        result["reason"] = f"disk {disk:.1f} GiB is under the {MIN_FREE_GIB:.0f} GiB floor; not staging"
        _log("watchdog", "overnight-topup-disk", result["reason"])
        alerted = _alert(queue, result["reason"], _log, dry_run, alert_fn=alert_fn)
        result["alerted"] = bool(alerted)
        if write_marker_flag:
            write_marker(queue, when, {
                "action": "disk-low",
                "coverage_hours": have_h,
                "reason": result["reason"],
            }, dry_run)
        return result

    # Coverage hours = sum(ESTIMATE_MIN) / 60 / cap. Need target_h, fill up to TARGET_MAX_H.
    need_h = min(TARGET_MAX_H, max(target_h, TARGET_MIN_H)) - have_h
    if hours_until_7am(when) < TARGET_MIN_H:
        need_h = max(0.0, target_h - have_h)
    need_min = int(round(max(0.0, need_h) * 60 * cap_v))  # measured machine-minutes
    result["needed_minutes"] = need_min
    need_est_min = int(round(need_min / max(ratio, 0.05)))  # ESTIMATE_MIN to stage

    specs, blocked, notes = gather_candidates(
        queue, home, when, discover_fn=discover_fn, extra=extra_candidates,
    )
    result["notes"] = notes
    result["pool"] = pool_stats(notes, len(specs), len(blocked))
    result["blocked"] = [
        {"slug": b.get("slug"), "reason": b.get("block_reason"), "title": b.get("title")}
        for b in blocked
    ]
    if not specs:
        result["action"] = "shortfall" if have_h < COVER_FLOOR_H else "topup"
        result["reason"] = (
            f"no safe real-pipeline candidates; coverage {have_h:.2f}h "
            + (f"< {COVER_FLOOR_H:.0f}h floor. Real sources are dry; not filling with filler. "
               if have_h < COVER_FLOOR_H else
               f"meets the {COVER_FLOOR_H:.0f}h floor. Not filling with filler. ")
            + pool_reason(result["pool"])
        )
        alerted = _alert(queue, result["reason"], _log, dry_run, alert_fn=alert_fn) if have_h < COVER_FLOOR_H else {}
        result["alerted"] = bool(alerted)
        if write_marker_flag:
            write_marker(queue, when, {
                "action": "shortfall",
                "coverage_hours": have_h,
                "needed_minutes": need_min,
                "reason": result["reason"],
                "staged": [],
            }, dry_run)
        return result

    stager = stage_fn or (lambda qs, sp, wm: stage_specs(
        qs, sp, wm, _log, dry_run, when=when, alloc_fn=alloc_fn,
    ))
    staged = stager(queue, specs, need_est_min)
    staged_ids = [s["id"] for s in staged]
    added = int(round(sum(int(s.get("estimate") or 0) for s in staged
                          if (s.get("lane") or "headless") not in BLOCKED_LANES) * ratio))
    new_h = coverage_hours(have_min + added, cap_v)
    result["staged"] = staged_ids
    result["staged_detail"] = [
        {"id": s["id"], "slug": s.get("slug"), "estimate": s.get("estimate"), "title": s.get("title")}
        for s in staged
    ]
    result["added_minutes"] = added
    result["coverage_hours"] = round(new_h, 3)
    result["approval_gate"] = False

    consumed = []
    if not dry_run:
        for item in staged:
            seed = item.get("seed")
            if seed:
                mark_seed_consumed(queue, seed, item["id"], when, dry_run=False)
                consumed.append(seed.get("slug"))
    else:
        # Dry-run still reports which seeds would be consumed, but does not write.
        consumed = [s["seed"]["slug"] for s in staged if s.get("seed")]
    result["consumed_seeds"] = consumed

    if new_h + 1e-9 < COVER_FLOOR_H and hours_until_7am(when) >= COVER_FLOOR_H:
        result["action"] = "shortfall"
        result["reason"] = (
            f"staged {len(staged)} real jobs (+{added} min) but coverage {new_h:.2f}h "
            f"is still under the {COVER_FLOOR_H:.0f}h floor (had {have_h:.2f}h, cap {cap_v:g}). "
            "Real sources are dry; not filling with filler. " + pool_reason(result["pool"])
        )
        alerted = _alert(queue, result["reason"], _log, dry_run, alert_fn=alert_fn)
        result["alerted"] = bool(alerted)
        result["floor_shortfall"] = True
    elif new_h + 1e-9 < TARGET_MIN_H:
        result["action"] = "topup"
        result["floor_shortfall"] = False
        result["reason"] = (
            f"staged {len(staged)} jobs (+{added} min); coverage {have_h:.2f}h -> {new_h:.2f}h "
            f"meets the {COVER_FLOOR_H:.0f}h floor, still under the {TARGET_MIN_H:.0f}h stretch "
            f"target, cap {cap_v:g}. Not alerting, not filling with filler."
        )
        _log("watchdog", "overnight-topup", result["reason"])
    else:
        result["action"] = "topup"
        result["reason"] = (
            f"staged {len(staged)} jobs (+{added} min); coverage {have_h:.2f}h -> {new_h:.2f}h "
            f"vs {target_h:.2f}h target, cap {cap_v:g}, seeds consumed={consumed or 'none'}"
        )
        _log("watchdog", "overnight-topup", result["reason"])

    if write_marker_flag:
        write_marker(queue, when, {
            "action": result["action"],
            "coverage_hours": new_h,
            "target_hours": target_h,
            "have_minutes": have_min,
            "added_minutes": added,
            "cap": cap_v,
            "staged": staged_ids,
            "consumed_seeds": consumed,
            "reason": result["reason"],
            "approval_gate": False,
        }, dry_run)
    promo = promote_staged(queue, _log, dry_run, staged)
    result["promoted"] = int(promo.get("promoted") or 0)
    if promo.get("error"):
        result["promote_error"] = promo["error"]
    if result["promoted"]:
        result["reason"] = (result.get("reason") or "") + f"; promoted {result['promoted']} to ready"
    return result


def pool_stats(notes: list[str], n_specs: int, n_blocked: int) -> dict:
    """Why the candidate pool was (in)adequate: counts parsed from gather_candidates notes.

    Nov 20, 2026 9:55 PM ET: the 9:30 PM top-up alert said only "staged 1 job, 0.41h of 8h".
    The real cause was supply: ~110 pipeline candidates were all deduped as already-staged
    (every item had been staged and finished earlier the same day), and measured throughput
    (ratio ~0.16) turned the 8h target into ~4100 measured minutes, i.e. hundreds of jobs.
    """
    already = sum(1 for n in notes if n.startswith("already-staged "))
    deduped = sum(1 for n in notes if n.startswith("deduped "))
    recycled = sum(1 for n in notes if n.startswith("skipped recycled hunt"))
    return {"stageable": n_specs, "blocked": n_blocked, "already_staged": already,
            "deduped": deduped, "recycled_hunts_skipped": recycled}


def pool_reason(stats: dict) -> str:
    return (f"pool: {stats['stageable']} stageable, {stats['already_staged']} skipped as already staged "
            f"in the last 36h, {stats['deduped']} duplicate keys, {stats['blocked']} blocked. "
            "Supply, not the 8h formula, is the limit: add fresh items to next-queue/TOPUP.md or SEEDS.md "
            "or run discover_expand; do not loosen the 36h dedupe")


def format_report(result: dict) -> str:
    parts = [
        f"action={result.get('action')}",
        f"coverage={result.get('coverage_hours')}h",
        f"target={result.get('target_hours')}h",
        f"until_7am={result.get('hours_until_7am', '?')}h",
        f"have_min={result.get('have_minutes')}",
        f"need_min={result.get('needed_minutes')}",
        f"cap={result.get('cap')}",
        f"staged={len(result.get('staged') or [])}",
        f"alerted={result.get('alerted')}",
        f"approval_gate={result.get('approval_gate')}",
    ]
    line = " ".join(str(p) for p in parts)
    if result.get("reason"):
        line += "\n" + result["reason"]
    if result.get("staged"):
        line += "\njobs: " + ", ".join(result["staged"])
    if result.get("consumed_seeds"):
        line += "\nseeds: " + ", ".join(result["consumed_seeds"])
    return line


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", default=str(QUEUE_DEFAULT))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true", help="Ignore the 9:30 PM ET window")
    parser.add_argument("--no-marker", action="store_true", help="Stage without writing the daily marker")
    parser.add_argument("--status", action="store_true", help="Print coverage only; do not stage")
    parser.add_argument("--now", default="", help="Override local time, e.g. '2026-11-20 21:30'")
    parser.add_argument("--cap", type=float, default=None)
    args = parser.parse_args(argv)
    queue = Path(args.queue).expanduser().resolve()
    when = parse_now(args.now) if args.now else now_et()
    if args.status:
        cap_v = lane_capacity(queue, args.cap)
        have_min, have_n = staged_minutes(queue, when, home=Path.home())
        have_h = coverage_hours(have_min, cap_v)
        print(
            f"when={stamp_et(when)} window={in_window(when)} "
            f"coverage={have_h:.2f}h target={target_hours(when):.2f}h "
            f"until_7am={hours_until_7am(when):.2f}h have_min={have_min} jobs={have_n} "
            f"cap={cap_v:g} marker={already_ran(queue, when)} "
            f"free_gib={free_gib(queue):.1f}"
        )
        return 0

    def log(task, event, detail):
        print(f"{task}\t{event}\t{detail}", flush=True)

    result = maybe_run(
        queue,
        log=log,
        dry_run=args.dry_run,
        force=args.force,
        now=when,
        cap=args.cap,
        write_marker_flag=not args.no_marker,
    )
    print(format_report(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
