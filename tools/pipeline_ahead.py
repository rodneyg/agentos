#!/usr/bin/env python3
"""Start the next batch for a workstream the moment a batch is dispatched.

Rodney (Nov 20 2026, t1069u): the system must be proactive, not reactive.
Right after work is queued off to the Mini, hunt for the next batch so
work is already waiting before the current queue runs dry. This is how
every workstream should behave: jobs, revenue, distribution, product,
and opportunity discovery.

The low-watermark refill in capacity_guardian.py is only a safety net.

Depth target: staged-ahead minutes >= 1.5 times the expected runtime of
in-flight work in that workstream (from ESTIMATE_MIN or history).

Tickets staged here never apply, send in Rodney's name, purchase, or do
interview prep. Active-interview and no-go companies stay excluded.
"""
from __future__ import annotations

import time
import datetime as dt
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ET = dt.timezone(dt.timedelta(hours=-5))
TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

DEPTH_FACTOR = 1.5
DEFAULT_EST = 30
COOLDOWN_SEC = 20 * 60
SHORTFALL_COOLDOWN_SEC = 10 * 60   # hunt again sooner while staged depth is short
RUNWAY_H = 1.0                      # staged-ahead floor: 1 h of measured consumption
RUNWAY_CAP_MIN = 300
MIN_TICKETS_PER_HUNT = 6
MAX_TICKETS_PER_HUNT = 20
MAX_DISCOVERY_PER_STREAM = 1
MAX_FOLLOWONS_PER_TICK = 3
# Funnel feedback (t1099u): conversion rates from tools/funnels.py scale hunt size.
FUNNEL_WEIGHTS_REL = "dispatch/funnel-weights.json"
FUNNEL_MAX_AGE_H = 48
FUNNEL_FAIR_FLOOR = 3          # a down-weighted stream still gets new angles (fairness rule)

# Stronger signals first. "apply a patch" alone is not a jobs ticket.
STREAM_KEYWORDS = {
    "jobs": (
        "apply-fresh", "job posting", "job-discovery", "job discovery",
        "who's hiring", "whos-hiring", "greenhouse", "ashby", "wellfound",
        "lever.co", "careers page", "recruiter", "hiring board",
        "easy apply", "job-scout", "jobs-batch", "sourcing wave",
    ),
    "revenue": (
        "revenue", "buyer-evidence", "buyer evidence", "payment path",
        "stripe", "pricing", "customer lead", "offer site", "invoice",
        "conversion", "$1k", "1k/day",
    ),
    "distribution": (
        "distribution", "product hunt", "community post", "launch kit",
        "distribution log", "outreach queue", "seo ", "indie hacker",
    ),
    "product": (
        "safedose", "screenhawk", "seenclearly", "vouch", "phantom",
        "bugfix", "bug fix", "pull request", "verify.sh", "unit test",
        "regression", "product fix", "live quality",
    ),
    "opportunity": (
        "opportunity", "flywheel", "scout", "new source", "compounding",
        "research brief", "untapped",
    ),
}
STREAMS = ("jobs", "revenue", "distribution", "product", "opportunity")

EXCLUDED = (
    "Company-11", "Company-01", "Company-02", "Company-03", "Company-07", "Company-04", "Company-08",
    "FormerCo", "PartnerCo", "Person-01", "Person-02", "Company-05", "Company-06",
)


def now_et(when=None) -> dt.datetime:
    if when is None:
        return dt.datetime.now(tz=ET)
    if when.tzinfo is None:
        return when.replace(tzinfo=ET)
    return when.astimezone(ET)


def stamp_et(when=None) -> str:
    return now_et(when).strftime("%Y-%m-%d %H:%M:%S ET")


def _log(log, task, event, detail):
    if log:
        log(task, event, detail)


def _text_of(folder: Path) -> str:
    parts = [folder.name]
    for name in ("TITLE", "TASK.md", "PURPOSE.md"):
        path = folder / name
        if path.is_file():
            try:
                parts.append(path.read_text(encoding="utf-8", errors="replace")[:2000])
            except OSError:
                pass
    return " ".join(parts)


def classify(text: str, default: str = "product") -> str:
    blob = (text or "").lower()
    # Explicit workstream tag or hunt slug wins, so a jobs hunt is not
    # tagged "distribution" just because its TASK mentions the Distribution Log.
    tagged = re.search(
        r"workstream:\s*(jobs|revenue|distribution|product|opportunity)", blob
    )
    if tagged:
        return tagged.group(1)
    for stream in STREAMS:
        if f"pipeline-ahead-{stream}" in blob:
            return stream
    # Jobs first so an "apply-fresh" ticket is never tagged product.
    for stream in STREAMS:
        for kw in STREAM_KEYWORDS[stream]:
            if kw.lower() in blob:
                return stream
    return default


def classify_folder(folder: Path, default: str = "product") -> str:
    return classify(_text_of(folder), default=default)


def estimate_of(folder: Path) -> int:
    path = folder / "ESTIMATE_CALIBRATED" if (folder / "ESTIMATE_CALIBRATED").is_file() else folder / "ESTIMATE_MIN"
    if path.is_file():
        try:
            return max(5, int(path.read_text(encoding="utf-8").strip().split()[0]))
        except (OSError, ValueError, IndexError):
            pass
    return DEFAULT_EST


def _measured(queue: Path, home: Path, stream: str) -> tuple[float, float]:
    """(ratio actual/estimate, measured machine-min per hour) for a stream."""
    try:
        import measured_throughput as mt
        data = mt.load(queue, home=home)
        ratio = (data.get("ratio_by_stream") or {}).get(stream) or data.get("overall_ratio") or 1.0
        rate = float(((data.get("consumption_6h") or {}).get(stream) or {}).get("machine_min_per_h") or 0.0)
        return float(ratio), rate
    except Exception:  # noqa: BLE001
        return 1.0, 0.0


def funnel_info(queue: Path, now=None) -> dict:
    """dispatch/funnel-weights.json if fresh, else {} (neutral). Never raises."""
    path = Path(queue) / FUNNEL_WEIGHTS_REL
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    gen = str(data.get("generated") or "").replace(" ET", "")
    try:
        when = dt.datetime.strptime(gen, "%Y-%m-%d %H:%M").replace(tzinfo=ET)
    except ValueError:
        return {}
    if (now_et(now) - when).total_seconds() > FUNNEL_MAX_AGE_H * 3600:
        return {}
    return data


def stream_weight(queue: Path, stream: str, now=None) -> float:
    try:
        w = float((funnel_info(queue, now).get("weights") or {}).get(stream, 1.0))
    except (TypeError, ValueError):
        w = 1.0
    return max(0.5, min(2.0, w))


def stream_guidance(queue: Path, stream: str, now=None) -> list[str]:
    g = (funnel_info(queue, now).get("guidance") or {}).get(stream) or []
    return [str(x) for x in g][:4]


def weighted_tickets(n: int, weight: float) -> int:
    """More tickets for streams with real downstream outcomes, fewer (never below the fairness floor) for dead ones."""
    if weight >= 1.0:
        return min(int(MAX_TICKETS_PER_HUNT * 1.5), max(n, int(round(n * weight))))
    return max(FUNNEL_FAIR_FLOOR, int(round(n * weight)))


def _iter_task_dirs(root: Path):
    if not root.is_dir():
        return
    for entry in root.iterdir():
        if entry.is_dir() and entry.name.startswith("T-") and entry.name != "dropped":
            yield entry


def _known_ids(queue: Path, home: Path | None = None) -> set[str]:
    ids: set[str] = set()
    for sub in ("ready", "next-queue", "running", "done", "cancelled", "parked", "held"):
        folder = queue / sub
        if not folder.is_dir():
            continue
        for entry in _iter_task_dirs(folder):
            ids.add(entry.name)
    tsv = queue / "TASKS.tsv"
    if tsv.is_file():
        try:
            for line in tsv.read_text(encoding="utf-8", errors="replace").splitlines():
                col = line.split("\t")[0].strip()
                if col.startswith("T-"):
                    ids.add(col)
        except OSError:
            pass
    if home and home.is_dir():
        for entry in home.iterdir():
            if entry.is_dir() and entry.name.startswith("T-"):
                ids.add(entry.name)
    return ids


def workstream_depth(queue: Path, stream: str, home: Path | None = None,
                     launched: list[str] | None = None) -> dict:
    """Minutes in flight vs staged ahead for one workstream."""
    queue = Path(queue)
    home = Path(home) if home else Path.home()
    inflight = []
    staged = []
    launched = list(launched or [])
    # Running home folders plus just-launched keys.
    seen = set()
    if home.is_dir():
        for entry in home.iterdir():
            if not entry.is_dir() or not entry.name.startswith("T-"):
                continue
            if (entry / "RESULT.md").is_file():
                continue
            if classify_folder(entry) != stream:
                continue
            inflight.append((entry.name, estimate_of(entry)))
            seen.add(entry.name)
    for key in launched:
        if key in seen:
            continue
        # Just dispatched; count as in flight even if the folder moved.
        inflight.append((key, DEFAULT_EST))
        seen.add(key)
    for sub in ("ready", "next-queue"):
        for entry in _iter_task_dirs(queue / sub):
            if entry.name in seen:
                continue
            if classify_folder(entry) != stream:
                continue
            if (entry / "RESULT.md").is_file():
                continue
            staged.append((entry.name, estimate_of(entry)))
    # Measured sizing (t1085u): minutes are ESTIMATE_MIN scaled by the measured
    # actual/estimate ratio for this stream, so depth reflects real runtime.
    ratio, rate = _measured(queue, home, stream)
    in_min = int(round(sum(m for _, m in inflight) * ratio))
    st_min = int(round(sum(m for _, m in staged) * ratio))
    target = int(round(in_min * DEPTH_FACTOR))
    # At least RUNWAY_H hours of this stream's measured consumption stay staged,
    # so a hunt (about 35 est min) lands before the lane runs dry.
    target = max(target, int(min(RUNWAY_CAP_MIN, rate * RUNWAY_H)))
    # Funnel weight only raises the measured target (COS-26 depth stays the floor).
    fw = stream_weight(queue, stream)
    if target and fw > 1.0:
        target = int(round(target * fw))
    return {
        "funnel_weight": fw,
        "ratio": round(ratio, 3),
        "consume_min_per_h": round(rate, 1),
        "stream": stream,
        "inflight": [n for n, _ in inflight],
        "inflight_min": in_min,
        "staged": [n for n, _ in staged],
        "staged_min": st_min,
        "target_min": target,
        "shortfall_min": max(0, target - st_min),
        "ok": st_min >= target if (in_min or target) else st_min > 0 or not launched,
    }


def _state_path(queue: Path) -> Path:
    return Path(queue) / "dispatch" / "pipeline-ahead-state.json"


def _load_state(queue: Path) -> dict:
    path = _state_path(queue)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"streams": {}}


def _save_state(queue: Path, state: dict, dry_run: bool) -> None:
    if dry_run:
        return
    path = _state_path(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def _append_ahead_log(queue: Path, line: str, dry_run: bool) -> None:
    if dry_run:
        return
    path = Path(queue) / "dispatch" / "pipeline-ahead.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line if line.endswith("\n") else line + "\n")


STALE_HUNT_SEC = 3 * 3600  # a hunt runs about 35 min; a home folder untouched this long is not running


def _discovery_running(queue: Path, stream: str, home: Path) -> bool:
    """True only when a hunt for this stream is actually in progress or queued to run.

    HOLD or RESULT folders must not block the next hunt. Overnight, a stale
    reseed left T-9163-pipeline-ahead-revenue on HOLD in ready/ and every later
    revenue hunt was skipped (pipeline-ahead-skip).
    """
    needle = f"pipeline-ahead-{stream}"
    roots = [home, queue / "ready", queue / "next-queue", queue / "running"]
    for root in roots:
        if not root.is_dir():
            continue
        for entry in _iter_task_dirs(root):
            if needle not in entry.name:
                continue
            if (entry / "RESULT.md").is_file() or (entry / "HOLD").is_file():
                continue
            # 1123-2100: T-11978 (VERIFIED.md + NEEDS_ATTENTION, no RESULT.md, 30 h old) and T-12487 (timed out)
            # counted as "hunt already running" all evening; jobs shortfall 41 min and hunt=none on every pass.
            if (entry / "VERIFIED.md").is_file() or (entry / "NEEDS_ATTENTION").is_file():
                continue
            try:
                if time.time() - entry.stat().st_mtime > STALE_HUNT_SEC and root == home:
                    continue
            except OSError:
                continue
            return True
    return False


def tickets_for_shortfall(shortfall_min: int, ratio: float) -> int:
    """Tickets a hunt should stage: cover the measured shortfall, within bounds."""
    per_ticket = max(1.0, DEFAULT_EST * max(ratio, 0.05))
    need = int(-(-max(0, shortfall_min) // per_ticket)) if shortfall_min > 0 else 0
    return max(MIN_TICKETS_PER_HUNT, min(MAX_TICKETS_PER_HUNT, need))



DEFAULT_GEMINI_TYPES = frozenset({"research", "review", "analysis", "test-writing", "read"})


def gemini_types_from_capabilities(queue: Path) -> set[str]:
    """Task types Gemini may run: defaults, verified TSV rows, and stale/untried skills.

    A stale failure is never a hard no (Rodney, Nov 24 2026). capabilities.json wins
    when present: any Gemini skill that is not a fresh failure stays eligible.
    """
    types = set(DEFAULT_GEMINI_TYPES)
    path = Path(queue) / "CAPABILITIES.tsv"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines[1:]:
        cols = line.split("	")
        if len(cols) < 5:
            continue
        if cols[0].strip().lower() != "gemini":
            continue
        last = cols[4].strip().lower()
        kind = cols[1].strip().lower()
        if kind and last in {"verified", "success"}:
            types.add(kind)
    new_map = Path(queue) / "agents" / "capabilities.json"
    if new_map.is_file():
        try:
            import json
            import capabilities as cap
            data = json.loads(new_map.read_text(encoding="utf-8"))
            skill_labels = getattr(cap, "SKILL_LABELS", {})
            gem = (data.get("agents") or {}).get("Gemini") or {}
            for skill, sk in (gem.get("skills") or {}).items():
                if cap.can_route(data, "Gemini", skill):
                    types.add(skill)
                    label = skill_labels.get(skill, "").lower()
                    if label:
                        types.add(label)
        except Exception:
            pass
    return types



def choose_lane(queue: Path, task_type: str, default_lane: str = "headless",
                default_model: str = "gpt-6.2-sol") -> tuple[str, str]:
    """Route matching work to LANE=gemini when quota is clear (t1075u).

    Fail over to headless / gpt-6.1-terra when GEMINI_QUOTA.txt is still in
    the future. Code and other non-matching types stay on the default lane.
    """
    kind = (task_type or "").strip().lower()
    if kind not in gemini_types_from_capabilities(queue):
        return default_lane, default_model
    blocked = False
    try:
        import gemini_quota
        blocked, _, _ = gemini_quota.is_blocked(Path(queue))
    except Exception:
        blocked = False
    if blocked:
        return "headless", "gpt-6.1-terra"
    return "gemini", ""


def apply_gemini_lane(queue: Path, spec: dict) -> dict:
    """Set spec lane/model from CAPABILITIES + quota. Returns the same dict."""
    task_type = spec.get("category") or spec.get("task_type") or spec.get("kind") or ""
    lane, model = choose_lane(queue, str(task_type))
    if lane == "gemini" or (lane == "headless" and model == "gpt-6.1-terra"):
        spec["lane"] = lane
        if model:
            spec["model"] = model
        elif "model" in spec and lane == "gemini":
            spec["model"] = ""
    return spec


# ---------------------------------------------------------------------------
# Nov 22 2026 (t1140u): yield-aware hunts. Overnight 115 of 300 launches were
# pipeline-ahead hunts and 109 of them staged nothing, because every stream
# re-hunted the same narrow angle every 5 to 10 minutes. Now each finished hunt
# is scored (tickets it staged), recorded as a strategy run in
# funnels/opportunity-yield.tsv (family "hunt", stable DS-HUNT-* ids, zero
# runs included), a stream backs off exponentially after consecutive
# zero-staged hunts (never permanently), and the next hunt rotates to a
# materially different angle across employment, consulting, products,
# distribution and partnerships.
# ---------------------------------------------------------------------------
ZERO_BACKOFF_AFTER = 2                # consecutive zero-yield hunts before backoff
ZERO_BACKOFF_BASE_SEC = 20 * 60
ZERO_BACKOFF_MAX_SEC = 4 * 3600       # cap: a stream still hunts at least every 4 h
HUNT_LOOKBACK = 12
MAX_PLAUSIBLE_ITEMS = 200            # a hunt never stages or lists more than this
HUNT_ZERO_WINDOW_SEC = 24 * 3600      # zeros older than this do not count (no permanent blacklist)
YIELD_REL = "funnels/opportunity-yield.tsv"
YIELD_HEADER = "when_et\tepoch\tfamily\tarm\tfetched\tnew\tqualified\tsecs\terror\tstrategy\tdup\treasons\n"

# (key, economic category, angle text). Keys are stable: strategy id = DS-HUNT-<STREAM>-<KEY>.
HUNT_ANGLES = {
    "jobs": (
        ("ats-vertical", "employment",
         "Public Greenhouse, Lever and Ashby board APIs for one vertical not searched in the last day "
         "(rotate fintech, health, devtools, consumer, climate, education)."),
        ("salary-boards", "employment",
         "Remote boards that publish pay (Remotive, RemoteOK, We Work Remotely, Jobicy, Himalayas, "
         "Working Nomads): US remote, listed pay at least $170K when shown."),
        ("funded-startups", "employment",
         "Companies that announced seed to Series C funding in the last 60 days, then each company's own "
         "careers board (YC Work at a Startup and Wellfound for discovery only)."),
        ("other-ats", "employment",
         "Non-Greenhouse ATS feeds: Workable, SmartRecruiters, Recruitee, Rippling, BambooHR, Teamtailor."),
        ("contract", "consulting",
         "Contract and 1099 engineering roles (iOS, React Native, AI) on public company boards and "
         "HN 'Freelancer? Seeking freelancer' posts with a named client and a budget."),
    ),
    "revenue": (
        ("buyer-posts", "consulting",
         "Public posts where a named business asks for paid help with a stated budget (HN, Indie Hackers, "
         "product forums). No budget signal, no item."),
        ("agency-subcontract", "partnerships",
         "Agencies and studios publicly looking for iOS, React Native or AI subcontractors."),
        ("public-rfp", "consulting",
         "Open public RFPs for small software builds (municipal and state procurement portals, nonprofit RFP boards)."),
        ("product-upsell", "products",
         "Engaged users of Rodney's products (Stripe receipts, Vouch installs, repo stars) who could pay for a "
         "paid tier or setup service. Drafts only."),
    ),
    "distribution": (
        ("directories", "distribution",
         "Launch directories and curated app lists not yet in the Distribution Log."),
        ("newsletters", "distribution",
         "Newsletters and podcasts in each product's niche that accept submissions or tips."),
        ("communities", "distribution",
         "Threads where a product's users ask the exact question it answers (answer drafts only)."),
        ("integration-marketplaces", "partnerships",
         "Integration marketplaces and partner directories (Vercel, Supabase, Raycast, Slack, Shopify) "
         "a product could be listed in."),
    ),
    "product": (
        ("own-repos", "products",
         "Open issues, failing CI and docs drift in Rodney's repos."),
        ("competitor-reviews", "products",
         "Public app store and forum reviews of competing apps that name a missing feature one of Rodney's "
         "products could ship."),
        ("live-e2e", "products",
         "End-to-end checks of every production product URL and its signup or payment path."),
        ("deps-security", "products",
         "Dependency, security advisory and platform deprecation notices affecting Rodney's repos."),
    ),
    "opportunity": (
        ("partnerships", "partnerships",
         "Companies whose public docs invite partners or integrations that match Rodney's products."),
        ("grants-credits", "partnerships",
         "Open grants, accelerators and cloud or AI credit programs Rodney's products qualify for."),
        ("fractional", "consulting",
         "Public fractional or advisory engineering roles (fractional CTO, mobile lead, AI advisor)."),
        ("pain-to-product", "products",
         "Repeated public complaints that a small product or template could solve, with evidence of demand."),
    ),
}
_WORDNUM = {"zero": "0", "no": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
            "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10"}
_ITEM_WORDS = r"(?:items?|leads?|roles?|targets?|opportunit(?:y|ies)|candidates?|requisitions?|issues?|postings?)"
_STAGED_RES = (
    re.compile(r"tickets?\s+staged\s*[:=]\s*(\d+)", re.I),
    # Hunts may not write next-queue (task isolation); discover_expand.src_hunt_evidence harvests the
    # new items they list, so new items found count as yield too.
    re.compile(r"\bnew\s+(?:[a-z-]+\s+){0,2}" + _ITEM_WORDS + r"\s*(?:found\s*)?[:=]\s*(\d+)", re.I),
    re.compile(r"\b(\d+)\s+new\b(?:[,\s]+[a-z-]+){0,3}\s+" + _ITEM_WORDS, re.I),
    re.compile(r"\b(\d+)\s+(?:[a-z-]+\s+){0,3}tickets?\s+(?:were\s+|was\s+)?staged", re.I),
    re.compile(r"\bstaged\s+(\d+)\s+(?:[a-z-]+\s+){0,3}tickets?", re.I),
)
_EMPTY_RE = re.compile(r"(empty search|nothing staged|no new[, ].{0,40}(item|lead|role|target)|"
                       r"found 0\b|0 (?:new|clean|qualified|vetted))", re.I)


def hunt_angle_key(name: str, stream: str) -> str:
    low = name.lower()
    for key, _cat, _txt in HUNT_ANGLES.get(stream, ()):
        if f"pipeline-ahead-{stream}-{key}" in low:
            return key
    return "general"


def hunt_strategy_id(stream: str, key: str) -> str:
    return f"DS-HUNT-{stream.upper()}-{key.upper()}"


def hunt_category(stream: str, key: str) -> str:
    for k, cat, _txt in HUNT_ANGLES.get(stream, ()):
        if k == key:
            return cat
    return {"jobs": "employment", "revenue": "consulting", "distribution": "distribution",
            "product": "products", "opportunity": "partnerships"}.get(stream, "research")


def staged_count(text: str, hunt_num: int = 0):
    """Tickets a finished hunt staged, from its RESULT.md and evidence. None when unreadable."""
    low = re.sub(r"\b(zero|no|one|two|three|four|five|six|seven|eight|nine|ten)\b(?=\s+(?:[a-z-]+\s+){0,3}tickets?\b)",
                 lambda m: _WORDNUM[m.group(1).lower()], text or "", flags=re.I)
    low = re.sub(r"\b(zero|one|two|three|four|five|six|seven|eight|nine|ten)\b(?=\s+new\b)",
                 lambda m: _WORDNUM[m.group(1).lower()], low, flags=re.I)
    low = re.sub(r"(staged\s+)(zero|no|one|two|three|four|five|six)\b",
                 lambda m: m.group(1) + _WORDNUM[m.group(2).lower()], low, flags=re.I)
    nums = []
    for rx in _STAGED_RES:
        nums += [int(n) for n in rx.findall(low)]
    nums = [n for n in nums if n <= MAX_PLAUSIBLE_ITEMS]   # ignore requisition ids and URL digits
    if nums:
        return max(nums)
    if re.search(r"no\s+(?:[a-z-]+\s+){0,3}tickets?\s+(?:were\s+)?staged", text or "", re.I):
        return 0
    if hunt_num:
        later = {int(n) for n in re.findall(r"\bT-(\d{3,6})\b", text or "") if int(n) > hunt_num}
        if later and re.search(r"\bstaged\b", text or "", re.I):
            return len(later)
    if _EMPTY_RE.search(text or ""):
        return 0
    return None


def hunt_results(queue: Path, stream: str, home: Path, limit: int = HUNT_LOOKBACK) -> list[dict]:
    """Most recent finished hunts for a stream, newest first."""
    needle = f"pipeline-ahead-{stream}"
    found = {}
    for root in (home, queue / "done", queue / "ready"):
        if not Path(root).is_dir():
            continue
        for entry in _iter_task_dirs(root):
            if needle not in entry.name or entry.name in found:
                continue
            res = entry / "RESULT.md"
            if not res.is_file():
                continue
            m = re.match(r"T-(\d+)", entry.name)
            num = int(m.group(1)) if m else 0
            text = res.read_text(encoding="utf-8", errors="replace")[:6000]
            nb = entry / "evidence" / "next-batch.md"
            if nb.is_file():
                text += "\n" + nb.read_text(encoding="utf-8", errors="replace")[:6000]
            n = staged_count(text, num)
            status = (re.search(r"STATUS:\s*(\w+)", text) or [None, ""])[1].upper()
            if n is None and status and status != "SUCCESS":
                n = 0
            key = hunt_angle_key(entry.name, stream)
            found[entry.name] = {"id": entry.name, "num": num, "staged": n, "status": status,
                                 "angle": key, "strategy": hunt_strategy_id(stream, key),
                                 "epoch": res.stat().st_mtime}
    rows = sorted(found.values(), key=lambda r: (r["num"], r["epoch"]), reverse=True)
    return rows[:limit]


def consecutive_zero(results: list[dict], now_epoch: float) -> int:
    n = 0
    for r in results:
        if r["epoch"] < now_epoch - HUNT_ZERO_WINDOW_SEC:
            break
        if r["staged"] is None:
            continue
        if r["staged"] > 0:
            break
        n += 1
    return n


def zero_backoff_sec(zeros: int) -> int:
    if zeros < ZERO_BACKOFF_AFTER:
        return 0
    return int(min(ZERO_BACKOFF_MAX_SEC, ZERO_BACKOFF_BASE_SEC * (2 ** (zeros - ZERO_BACKOFF_AFTER))))


def hunt_backoff(queue: Path, stream: str, home: Path, now_epoch: float) -> dict:
    """{'zeros', 'wait_sec', 'remaining_sec'} for the stream's zero-yield backoff."""
    res = hunt_results(queue, stream, home)
    zeros = consecutive_zero(res, now_epoch)
    wait = zero_backoff_sec(zeros)
    last = res[0]["epoch"] if res else 0.0
    remaining = max(0, int(last + wait - now_epoch)) if wait else 0
    return {"zeros": zeros, "wait_sec": wait, "remaining_sec": remaining, "results": res}


def choose_angle(stream: str, results: list[dict], now_epoch: float) -> tuple[str, str, str]:
    """Keep an angle that just staged work; after a zero, rotate to the angle least recently tried,
    preferring angles with no zero in the last 24 h. Every angle stays eligible (no permanent blacklist)."""
    angles = HUNT_ANGLES.get(stream) or (("general", hunt_category(stream, "general"), ""),)
    recent = [r for r in results if r["epoch"] >= now_epoch - HUNT_ZERO_WINDOW_SEC]
    if recent and (recent[0]["staged"] or 0) > 0 and recent[0]["angle"] != "general":
        for a in angles:
            if a[0] == recent[0]["angle"]:
                return a
    last_used = {}
    zero_recent = {}
    for r in recent:
        last_used.setdefault(r["angle"], r["epoch"])
        if r["staged"] == 0:
            zero_recent[r["angle"]] = zero_recent.get(r["angle"], 0) + 1
    ranked = sorted(angles, key=lambda a: (zero_recent.get(a[0], 0), last_used.get(a[0], 0.0), angles.index(a)))
    return ranked[0]


def record_hunt_yield(queue: Path, home: Path, stream: str, results: list[dict] | None = None,
                      dry_run: bool = False) -> int:
    """Append each newly finished hunt to funnels/opportunity-yield.tsv once (zero runs included)."""
    if dry_run:
        return 0
    path = Path(queue) / YIELD_REL
    results = results if results is not None else hunt_results(queue, stream, home)
    try:
        existing = path.read_text(encoding="utf-8")
    except OSError:
        existing = ""
    added = 0
    lines = []
    for r in sorted(results, key=lambda x: x["num"]):
        arm = f"hunt|{r['id']}"
        if f"\t{arm}\t" in existing or r["staged"] is None:
            continue
        when = dt.datetime.fromtimestamp(r["epoch"], ET)
        n = int(r["staged"])
        reasons = "" if n else "hunt found nothing new:1"
        lines.append(f"{when.strftime('%Y-%m-%d %H:%M')} ET\t{int(r['epoch'])}\thunt\t{arm}\t0\t{n}\t{n}\t0\t\t"
                     f"{r['strategy']}\t0\t{reasons}\n")
        added += 1
    if lines:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            if not existing:
                fh.write(YIELD_HEADER)
            fh.writelines(lines)
    return added


def _discovery_spec(stream: str, launched: list[str], max_tickets: int = MIN_TICKETS_PER_HUNT,
                    guidance: list[str] | None = None, angle: tuple | None = None,
                    avoid: list[str] | None = None) -> dict:
    import overnight_topup as ot
    launched_s = ", ".join(launched[:12]) or "none"
    exclude = ", ".join(EXCLUDED)
    titles = {
        "jobs": "Hunt the next jobs batch (source only, do not apply)",
        "revenue": "Hunt the next revenue and customer-lead batch",
        "distribution": "Hunt the next distribution targets",
        "product": "Hunt the next product test and fix batch",
        "opportunity": "Hunt the next compounding opportunity batch",
    }
    purpose = (
        f"A {stream} batch was just dispatched ({launched_s}). Start the next "
        f"{stream} hunt immediately so work is already staged before that batch finishes."
    )
    outcome = (
        f"evidence/next-batch.md lists new, deduped {stream} work with sources, "
        "why it is valuable, and any tickets already staged into next-queue. "
        "No applications, sends, purchases, or interview prep."
    )
    verify = (
        "evidence/next-batch.md exists, names at least one new item or an explicit "
        "empty-search note with sources checked, and does not describe a submitted "
        "application or a sent message."
    )
    extra = (
        f"Workstream: {stream}. Exclude {exclude}. Stage at "
        f"most {max_tickets} lint-clean headless tickets with VERIFY.sh into next-queue, each "
        "APPROVED for sourcing, drafting, fixing, or research only. Do not apply. "
        "Do not send in Rodney's name. Do not purchase."
        "\n\nDedupe (required, PM-489): write every candidate name, domain or URL one per line "
        f"in names.txt, then run once with a 600000 ms command timeout: {dedupe_command()}\n"
        "It checks TASKS.tsv, the Distribution Log, demand/actions.jsonl and every task folder "
        "(ready/, next-queue/, done/, cancelled/, archive/) in one pass. Exit 0 means complete. "
        "On any other exit, never treat an 'unknown' row as new. Do not grep -r, rg per name, "
        "or os.walk the queue or task folders."
    )
    key = angle[0] if angle else "general"
    if angle and angle[2]:
        extra += (
            f"\n\nStrategy: {hunt_strategy_id(stream, key)} (category: {angle[1]}). Angle for this hunt: {angle[2]} "
            "Use this angle, not the sources earlier hunts already exhausted."
        )
        if avoid:
            extra += " Earlier hunts that staged nothing used: " + "; ".join(avoid[:4]) + "."
    extra += ("\n\nFirst line after STATUS in RESULT.md must read 'Tickets staged: N' (N may be 0). "
              "An empty result is fine; never stage filler.")
    if guidance:
        extra += (
            "\n\nWhat the funnels say (Proof Sheet Funnels tab, tools/funnels.py). Weight new tickets toward what "
            "converts; keep a few tries on new angles:\n- " + "\n- ".join(guidance)
        )
    # Unique slug and goal per wave (Nov 20 9:58 PM ET): the gemini duplicate guard
    # (gemini_quota.is_duplicate) keys on slug and title, so a repeat hunt with the
    # same slug was parked forever, still counted as "hunt already open", and stopped
    # discovery for the stream. The needle "pipeline-ahead-<stream>" still matches.
    wave = now_et().strftime("%H%M")
    slug_mid = f"{stream}-{key}" if key != "general" else stream
    angle_note = f" ({key.replace('-', ' ')})" if key != "general" else ""
    return ot._spec(
        slug=f"pipeline-ahead-{slug_mid}-{wave}",
        title=f"{titles[stream]}{angle_note} [{wave} ET wave]",
        purpose=purpose,
        outcome=outcome,
        verify=verify,
        estimate=35,
        keys=["public-web"],
        source="pipeline_ahead.after_dispatch",
        extra=extra,
        category="analysis",
        lane="headless",
        model="gpt-6.2-sol",
        area="System",
        value="A",
        score=3.0,
        kind="system",
    )


def stage_discovery(queue: Path, stream: str, launched: list[str], log,
                    dry_run: bool, when=None, home: Path | None = None,
                    max_tickets: int = MIN_TICKETS_PER_HUNT) -> list[dict]:
    import overnight_topup as ot
    queue = Path(queue)
    home = Path(home) if home else Path.home()
    try:  # Nov 26 2026 review: discovery waits while its pathway backlog exceeds 2 business days of execution
        import supply_gate as _sg
        _pw = {"jobs": "jobs", "revenue": "consulting", "opportunity": "consulting"}.get(stream)
        _closed, _why = _sg.closed(queue, _pw) if _pw else (False, "")
        if _closed:
            _log(log, "watchdog", "supply-gate-skip", f"pipeline-ahead-{stream}: {_why}")
            return []
    except Exception:  # noqa: BLE001
        pass
    now_epoch = now_et(when).timestamp()
    bo = hunt_backoff(queue, stream, home, now_epoch)
    try:
        record_hunt_yield(queue, home, stream, bo["results"], dry_run)
    except OSError as error:
        _log(log, "watchdog", "pipeline-ahead-yield-error", f"{stream}: {error}")
    if bo["remaining_sec"] > 0:
        _log(log, "watchdog", "pipeline-ahead-backoff",
             f"{stream}: {bo['zeros']} consecutive zero-yield hunts; next hunt in "
             f"{bo['remaining_sec'] // 60} min (backoff {bo['wait_sec'] // 60} min)")
        return []
    angle = choose_angle(stream, bo["results"], now_epoch)
    avoid = []
    for r in bo["results"]:
        if r["staged"] == 0 and r["angle"] != angle[0] and r["angle"] not in avoid:
            avoid.append(r["angle"])
    spec = _discovery_spec(stream, launched, max_tickets=max_tickets,
                           guidance=stream_guidance(queue, stream, when), angle=angle,
                           avoid=[a.replace("-", " ") for a in avoid])
    apply_gemini_lane(queue, spec)
    # t1725u: money research/scouting stages nothing unless it feeds a binding constraint.
    try:
        import specialist_objectives as _so
        if not _so.generator_may_stage(queue, spec):
            _log(log, "watchdog", "constraint-throttle", f"pipeline-ahead-{stream}: no binding constraint")
            return []
    except Exception:
        pass
    # Skip if an identical slug is already queued or running.
    needle = f"pipeline-ahead-{stream}"
    for name in _known_ids(queue, home):
        if needle in name and not name.endswith(".stale"):
            # Allow a new hunt if the last one already finished (in done/).
            done = queue / "done"
            finished = done.is_dir() and any(needle in p.name for p in done.iterdir() if p.is_dir())
            # 1123-2100: same stale-folder rule as _discovery_running (VERIFIED/NEEDS_ATTENTION/old home dirs are not open)
            still_open = _discovery_running(queue, stream, home)
            if still_open:
                _log(log, "watchdog", "pipeline-ahead-skip", f"{stream}: hunt already open")
                return []
            break
    staged = ot.stage_specs(
        queue, [spec], want_minutes=int(spec["estimate"]),
        log=log, dry_run=dry_run, when=when, max_jobs=1,
    )
    return staged


def promote_if_needed(queue: Path, log, dry_run: bool) -> dict:
    if dry_run:
        return {"promoted": 0}
    try:
        import promote_next_queue
        return promote_next_queue.promote(queue, log=log) or {"promoted": 0}
    except Exception as error:  # noqa: BLE001
        _log(log, "watchdog", "pipeline-ahead-promote-error", f"{type(error).__name__}: {error}")
        return {"promoted": 0, "error": f"{type(error).__name__}: {error}"}


def learning_loop(queue: Path, log, dry_run: bool = False, now=None,
                  home: Path | None = None, max_items: int = MAX_FOLLOWONS_PER_TICK) -> list[dict]:
    """Turn recent completed or failed work into at most a few follow-on tickets."""
    import overnight_topup as ot
    queue = Path(queue)
    home = Path(home) if home else Path.home()
    when = now_et(now)
    state = _load_state(queue)
    last = float(state.get("learning_epoch") or 0)
    if last and (when.timestamp() - last) < COOLDOWN_SEC and not dry_run:
        return []
    try:
        specs = []
        specs.extend(ot.fetch_day_failures(queue, home, when, window_hours=18) or [])
        specs.extend(ot.fetch_day_followons(queue, home, when, window_hours=18) or [])
    except Exception as error:  # noqa: BLE001
        _log(log, "watchdog", "pipeline-ahead-learn-error", f"{type(error).__name__}: {error}")
        return []
    # One retry per root-cause slug.
    seen_slugs = set()
    unique = []
    for spec in specs:
        slug = spec.get("slug") or spec.get("title") or ""
        if slug in seen_slugs:
            continue
        seen_slugs.add(slug)
        unique.append(spec)
        if len(unique) >= max_items:
            break
    if not unique:
        return []
    for spec in unique:
        apply_gemini_lane(queue, spec)
    want = sum(int(s.get("estimate") or DEFAULT_EST) for s in unique)
    staged = ot.stage_specs(
        queue, unique, want_minutes=want, log=log, dry_run=dry_run, when=when,
        max_jobs=max_items,
    )
    if staged and not dry_run:
        state["learning_epoch"] = when.timestamp()
        _save_state(queue, state, dry_run)
        _append_ahead_log(
            queue,
            f"{stamp_et(when)}\tlearn\tstaged={len(staged)}\tids={','.join(s['id'] for s in staged)}",
            dry_run,
        )
    return staged


def after_dispatch(queue: Path, launched_keys: list[str], log=None,
                   dry_run: bool = False, now=None, home: Path | None = None) -> dict:
    """Call this as soon as dispatch_pass launches one or more jobs."""
    queue = Path(queue)
    home = Path(home) if home else Path.home()
    when = now_et(now)
    result = {
        "action": "none",
        "launched": list(launched_keys or []),
        "by_stream": {},
        "staged": [],
        "promoted": 0,
        "learned": [],
    }
    if not launched_keys:
        return result
    # Classify launched keys from the home folder, ready leftovers, or the name.
    groups: dict[str, list[str]] = {s: [] for s in STREAMS}
    for key in launched_keys:
        folder = None
        for root in (home, queue / "ready", queue / "running"):
            if not root.is_dir():
                continue
            for entry in root.iterdir():
                if entry.is_dir() and (entry.name == key or entry.name.startswith(key + "-")):
                    folder = entry
                    break
            if folder:
                break
        stream = classify_folder(folder) if folder else classify(key)
        groups[stream].append(key)

    state = _load_state(queue)
    streams_state = state.setdefault("streams", {})
    staged_all = []
    for stream, keys in groups.items():
        if not keys:
            continue
        depth = workstream_depth(queue, stream, home=home, launched=keys)
        result["by_stream"][stream] = depth
        last = float((streams_state.get(stream) or {}).get("last_hunt_epoch") or 0)
        cool_sec = SHORTFALL_COOLDOWN_SEC if depth["shortfall_min"] > 0 else COOLDOWN_SEC
        cooling = last and (when.timestamp() - last) < cool_sec
        already = _discovery_running(queue, stream, home)
        staged = []
        why_none = "none"
        if already:
            why_none = "none(open-hunt)"  # 1125-2100: say why, so a queued/running hunt is not read as a dead hook
            _log(log, "watchdog", "pipeline-ahead-skip", f"{stream}: hunt already running")
        elif cooling:
            why_none = f"none(cooldown-{int((when.timestamp()-last)//60)}m)"
            _log(log, "watchdog", "pipeline-ahead-cooldown", f"{stream}: last hunt {int((when.timestamp()-last)//60)} min ago")
        else:
            why_none = "none(stage-refused-or-backoff)"
            staged = stage_discovery(
                queue, stream, keys, log, dry_run, when=when, home=home,
                max_tickets=weighted_tickets(
                    tickets_for_shortfall(depth["shortfall_min"], depth.get("ratio", 1.0)),
                    float(depth.get("funnel_weight") or 1.0),
                ),
            )
            if staged and not dry_run:
                streams_state[stream] = {
                    "last_hunt_epoch": when.timestamp(),
                    "last_hunt_ids": [s["id"] for s in staged],
                    "trigger": keys,
                }
        depth_after_note = (
            f"inflight_min={depth['inflight_min']} staged_min={depth['staged_min']} "
            f"target={depth['target_min']} shortfall={depth['shortfall_min']} "
            f"measured_ratio={depth.get('ratio')} consume_min_per_h={depth.get('consume_min_per_h')}"
        )
        _log(
            log, "watchdog", "pipeline-ahead",
            f"{stream}: dispatched={','.join(keys)} hunt={[s['id'] for s in staged] or why_none} {depth_after_note}",
        )
        _append_ahead_log(
            queue,
            f"{stamp_et(when)}\t{stream}\tdispatched={','.join(keys)}\t"
            f"hunt={','.join(s['id'] for s in staged) or why_none}\t{depth_after_note}",
            dry_run,
        )
        staged_all.extend(staged)

    # Grok-free discovery expansion right after every dispatch (t1099u): runs in the
    # background with its own cooldown, only when a stream is below its measured depth.
    if not dry_run:
        try:
            import discover_expand
            note = discover_expand.spawn_after_dispatch(queue, result["by_stream"], now=when)
        except Exception as error:  # noqa: BLE001
            note = f"error {type(error).__name__}: {error}"
        result["expand"] = note
        _log(log, "watchdog", "discover-expand", note)

    if staged_all and not dry_run:
        promo = promote_if_needed(queue, log, dry_run)
        result["promoted"] = int(promo.get("promoted") or 0)
        _save_state(queue, state, dry_run)

    learned = learning_loop(queue, log, dry_run=dry_run, now=when, home=home)
    if learned and not dry_run and result["promoted"] == 0:
        promo = promote_if_needed(queue, log, dry_run)
        result["promoted"] = int(promo.get("promoted") or 0)

    result["staged"] = [s["id"] for s in staged_all]
    result["learned"] = [s["id"] for s in learned]
    result["action"] = "hunted" if staged_all else ("learned" if learned else "logged")
    return result


def overnight_cover_gap(queue: Path, when=None, home: Path | None = None) -> dict:
    """Measured coverage vs the 3h floor, at all hours.

    Overnight, the target is the larger of the 3h floor and the hours left until
    7 AM ET. During the day the 3h floor still applies so discovery does not
    stop when the overnight window closes and the eligible pile is already thin.
    """
    import overnight_topup as ot
    when = now_et(when)
    cap = ot.lane_capacity(queue, None)
    have_min, have_n = ot.staged_minutes(queue, when, home=home)
    cov = ot.coverage_hours(have_min, cap)
    target = float(ot.COVER_FLOOR_H)
    if ot.in_window(when):
        target = max(target, float(ot.target_hours(when)))
    gap_min = max(0, int(round((target - cov) * cap * 60))) if target else 0
    return {
        "coverage_h": cov,
        "target_h": target,
        "have_min": have_min,
        "jobs": have_n,
        "cap": cap,
        "gap_min": gap_min,
    }


def hunt_short_streams(queue: Path, log=None, dry_run: bool = False, now=None,
                       home: Path | None = None) -> dict:
    """Start a discovery hunt for every stream whose staged depth is below its measured target.

    after_dispatch only fires when something launches, so a quiet queue would never
    discover. The guardian calls this from the measured low-watermark so discovery
    keeps running through an idle stretch. Same cooldown and one-hunt-per-stream rules.

    Overnight (t1100u): if measured coverage is still below the 3h floor, or below
    the hours left until 7 AM, keep hunting even when every stream already meets
    its own depth target. Per-stream depth-ok used to return hunt=none and leave
    the ready pile short of the overnight floor. The 36h candidate dedupe is unchanged.
    """
    queue = Path(queue)
    home = Path(home) if home else Path.home()
    when = now_et(now)
    state = _load_state(queue)
    streams_state = state.setdefault("streams", {})
    out = {"hunted": [], "skipped": {}, "cover": overnight_cover_gap(queue, when, home=home)}
    cover = out["cover"]
    n_streams = max(1, len(STREAMS))
    for stream in STREAMS:
        depth = workstream_depth(queue, stream, home=home)
        shortfall = int(depth["shortfall_min"] or 0)
        trigger = "watermark"
        if shortfall <= 0:
            if cover["gap_min"] <= 0:
                out["skipped"][stream] = "depth ok"
                continue
            shortfall = max(30, cover["gap_min"] // n_streams)
            trigger = "overnight-coverage"
        last = float((streams_state.get(stream) or {}).get("last_hunt_epoch") or 0)
        cool = 5 * 60 if cover["gap_min"] > 0 else SHORTFALL_COOLDOWN_SEC
        if last and (when.timestamp() - last) < cool:
            out["skipped"][stream] = "cooldown"
            continue
        if _discovery_running(queue, stream, home):
            out["skipped"][stream] = "hunt running"
            continue
        tickets = tickets_for_shortfall(shortfall, depth.get("ratio", 1.0))
        if cover["gap_min"] > 0:
            tickets = max(tickets, min(MAX_TICKETS_PER_HUNT, tickets * 2))
        staged = stage_discovery(
            queue, stream, [trigger], log, dry_run, when=when, home=home,
            max_tickets=tickets,
        )
        if staged:
            out["hunted"].extend(s["id"] for s in staged)
            if not dry_run:
                streams_state[stream] = {
                    "last_hunt_epoch": when.timestamp(),
                    "last_hunt_ids": [s["id"] for s in staged],
                    "trigger": [trigger],
                }
                _append_ahead_log(
                    queue,
                    f"{stamp_et(when)}\t{stream}\t{trigger}-hunt\thunt={','.join(s['id'] for s in staged)}\t"
                    f"staged_min={depth['staged_min']} target={depth['target_min']} "
                    f"shortfall={depth['shortfall_min']} cover={cover['coverage_h']:.2f}h "
                    f"cover_target={cover['target_h']:.2f}h",
                    dry_run,
                )
    if out["hunted"] and not dry_run:
        _save_state(queue, state, dry_run)
        promote_if_needed(queue, log, dry_run)
    return out


def format_depths(queue: Path, home: Path | None = None) -> str:
    lines = []
    for stream in STREAMS:
        d = workstream_depth(queue, stream, home=home)
        lines.append(
            f"{stream}: inflight {d['inflight_min']} min ({len(d['inflight'])} jobs) "
            f"staged-ahead {d['staged_min']} min ({len(d['staged'])} jobs) "
            f"target {d['target_min']} min ok={d['ok']}"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------- hunt dedupe (PM-489)
# Hunts kept deduping with one recursive grep or os.walk per candidate name and overran
# the 600 s command limit. This is the one shared pass: bounded record folders only (never
# worktrees or repo clones), every term matched in a single read of each file, a hard time
# budget, and zero hits reported as "new" only when the scan is complete.
DEDUPE_QUEUE_DIRS = ("ready", "next-queue", "completed", "done", "failed", "parked", "held",
                     "cancelled", "canceled", "superseded", "archive")
DEDUPE_FOLDER_PREFIXES = ("T-", "OS-", "LL-", "BTO-")
DEDUPE_FIXED_GLOBS = ("*.tsv", "demand/*.jsonl", "demand/*.tsv", "state/*.tsv", "docs/TASK_INDEX.tsv")
DEDUPE_EXT = (".md", ".tsv", ".csv", ".txt")
DEDUPE_JSON_EXT = (".json", ".jsonl")
DEDUPE_JSON_MAX = 1_000_000
DEDUPE_MAX_FILE = 8_000_000
DEDUPE_MAX_SECONDS = 480      # stays under the 600 s command limit
DEDUPE_THREADS = 8
DEDUPE_SAMPLES = 5


def dedupe_command() -> str:
    return ("python3 ~/agent-queue/tools/pipeline_ahead.py dedupe --terms-file names.txt "
            "--out evidence/dedupe.tsv")


def dedupe_folders(queue: Path, home: Path) -> list[str]:
    """Task record folders in home and the queue lifecycle dirs. Descends at most 3
    levels through grouping folders (archive/...) and never into a task folder."""
    found: list[str] = []

    def visit(path: str, depth: int) -> None:
        try:
            entries = list(os.scandir(path))
        except FileNotFoundError:
            return
        for e in entries:
            if not e.is_dir(follow_symlinks=False):
                continue
            if e.name.startswith(DEDUPE_FOLDER_PREFIXES):
                found.append(e.path)
            elif depth > 0:
                visit(e.path, depth - 1)

    visit(str(home), 0)
    for name in DEDUPE_QUEUE_DIRS:
        visit(str(Path(queue) / name), 3)
    return found


def _dedupe_folder_files(folder: str, include_json: bool, errors: list[str]):
    """(path, size) for record files: folder root, evidence/, and retry attempt outputs."""
    pending = [(folder, "root")]
    while pending:
        path, kind = pending.pop()
        try:
            entries = list(os.scandir(path))
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as error:
            errors.append(f"{path}: {error.strerror}")
            continue
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    if e.name == "evidence" and kind != "evidence":
                        pending.append((e.path, "evidence"))
                    elif kind == "root" and e.name.startswith("attempt-"):
                        pending.append((e.path, "attempt"))
                    elif kind == "attempt" and e.name == "run":
                        pending.append((e.path, "attempt-run"))
                    continue
                is_json = e.name.endswith(DEDUPE_JSON_EXT)
                if not (e.name.endswith(DEDUPE_EXT) or (include_json and is_json)):
                    continue
                if not e.is_file(follow_symlinks=False):
                    continue
                size = e.stat(follow_symlinks=False).st_size
                if is_json and size > DEDUPE_JSON_MAX:
                    continue
                yield e.path, size
            except FileNotFoundError:
                continue
            except OSError as error:
                errors.append(f"{e.path}: {error.strerror}")


def hunt_dedupe(terms: list[str], queue: Path, home: Path | None = None, exclude: list[str] | None = None,
                max_seconds: float = DEDUPE_MAX_SECONDS, include_json: bool = False) -> dict:
    """Match every term (case-insensitive fixed string) against all prior records in one pass."""
    queue = Path(queue)
    home = Path(home) if home else Path.home()
    needles = [(t, t.encode("utf-8").lower()) for t in dict.fromkeys(x.strip() for x in terms) if t]
    skip = [os.path.realpath(x) for x in (exclude or [])]
    start = time.monotonic()
    deadline = start + max_seconds

    def skipped(path: str) -> bool:
        real = os.path.realpath(path)
        return any(real == s or real.startswith(s + os.sep) for s in skip)

    def scan(job) -> tuple[int, int, list, list, bool]:
        kind, path = job
        read = big = 0
        hits: list = []
        errors: list[str] = []
        if time.monotonic() >= deadline:
            return 0, 0, hits, errors, True
        if skip and skipped(path):
            return 0, 0, hits, errors, False
        if kind == "file":
            try:
                files = [(path, os.path.getsize(path))]
            except FileNotFoundError:
                files = []
        else:
            files = _dedupe_folder_files(path, include_json, errors)
        for name, size in files:
            if time.monotonic() >= deadline:
                return read, big, hits, errors, True
            # Fixed queue tables (action ledger, task index) are always read, whatever their size.
            if kind != "file" and size > DEDUPE_MAX_FILE:
                big += 1
                continue
            try:
                with open(name, "rb") as handle:
                    data = handle.read().lower()
            except FileNotFoundError:   # moved by a sibling job mid-scan
                continue
            except OSError as error:
                errors.append(f"{name}: {error.strerror}")
                continue
            read += 1
            hits.extend((term, name) for term, needle in needles if needle in data)
        return read, big, hits, errors, False

    errors: list[str] = []
    fixed = sorted({str(p) for pattern in DEDUPE_FIXED_GLOBS for p in queue.glob(pattern) if p.is_file()})
    try:
        folders = sorted(dedupe_folders(queue, home), key=os.path.basename, reverse=True)
    except OSError as error:
        folders = []
        errors.append(f"folder listing: {error}")
    jobs = [("file", p) for p in fixed] + [("folder", p) for p in folders]
    found: dict[str, list[str]] = {t: [] for t, _ in needles}
    read = big = 0
    timed_out = False
    with ThreadPoolExecutor(DEDUPE_THREADS) as pool:
        for n_read, n_big, hits, errs, late in pool.map(scan, jobs):
            read += n_read
            big += n_big
            errors.extend(errs)
            timed_out = timed_out or late
            for term, path in hits:
                found[term].append(path)
    return {"complete": not timed_out and not errors and read > 0, "timed_out": timed_out,
            "files": read, "folders": len(folders), "skipped_big": big, "errors": errors,
            "seconds": round(time.monotonic() - start, 1), "hits": found}


def dedupe_main(argv: list[str]) -> int:
    """Exit 0 complete, 3 incomplete (do not call anything new), 4 unusable run."""
    import argparse
    ap = argparse.ArgumentParser(prog="pipeline_ahead.py dedupe",
                                 description="One-pass dedupe of hunt candidates against prior records")
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--home", default=str(Path.home()))
    ap.add_argument("--terms-file", help="one name, domain or URL per line")
    ap.add_argument("--term", action="append", default=[])
    ap.add_argument("--control", action="append", default=[], help="a string known to be in the records")
    ap.add_argument("--exclude", action="append", default=[], help="folder or file to ignore")
    ap.add_argument("--out", help="write term, status, hit count and sample paths as TSV")
    ap.add_argument("--max-seconds", type=float, default=DEDUPE_MAX_SECONDS)
    ap.add_argument("--include-json", action="store_true", help="also read task json files up to 1 MB")
    args = ap.parse_args(argv)
    terms = list(args.term)
    exclude = list(args.exclude)
    if args.terms_file:
        try:
            terms += Path(args.terms_file).read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError) as error:
            print(f"dedupe: cannot read terms file: {error}", file=sys.stderr)
            return 4
        exclude.append(args.terms_file)
    terms = list(dict.fromkeys(t.strip() for t in terms if t.strip()))
    short = [t for t in terms if len(t) < 3]
    if not terms or short:
        print(f"dedupe: need terms of 3+ characters (got {len(terms)}, too short: {short[:5]})", file=sys.stderr)
        return 4
    # The running hunt's own folder would match every candidate it just wrote.
    here = Path.cwd()
    for folder in (here, *here.parents):
        if folder.name.startswith(DEDUPE_FOLDER_PREFIXES):
            exclude.append(str(folder))
            break
    if args.out:
        exclude.append(args.out)
    controls = [c.strip() for c in args.control if c.strip()]
    res = hunt_dedupe(terms + controls, Path(args.queue).expanduser(), Path(args.home).expanduser(),
                      exclude=exclude, max_seconds=args.max_seconds, include_json=args.include_json)
    lines = ["term\tstatus\thit_files\tsample_paths"]
    counts = {"seen": 0, "new": 0, "unknown": 0}
    for term in terms:
        paths = res["hits"].get(term, [])
        status = "seen" if paths else ("new" if res["complete"] else "unknown")
        counts[status] += 1
        lines.append(f"{term}\t{status}\t{len(paths)}\t{' | '.join(paths[:DEDUPE_SAMPLES])}")
    missed = [c for c in controls if not res["hits"].get(c)]
    if missed or not res["files"]:
        lines = [line.replace("\tnew\t", "\tunknown\t") for line in lines]
        counts["unknown"] += counts["new"]
        counts["new"] = 0
    table = "\n".join(lines) + "\n"
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(table, encoding="utf-8")
    else:
        print(table, end="")
    print(f"dedupe complete={'yes' if res['complete'] and not missed else 'no'} terms={len(terms)} "
          f"seen={counts['seen']} new={counts['new']} unknown={counts['unknown']} files={res['files']} "
          f"folders={res['folders']} skipped_over_8mb={res['skipped_big']} errors={len(res['errors'])} "
          f"seconds={res['seconds']}")
    for error in res["errors"][:5]:
        print(f"dedupe: read error {error}", file=sys.stderr)
    if not res["timed_out"] and (missed or not res["files"]):
        print(f"dedupe: unusable run (control missed: {missed[:3]}, files={res['files']})", file=sys.stderr)
        return 4
    return 0 if res["complete"] else 3


def main(argv=None) -> int:
    import argparse
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["dedupe"]:
        return dedupe_main(argv[1:])
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--launched", default="", help="Comma-separated task ids just dispatched")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--learn", action="store_true")
    args = ap.parse_args(argv)
    queue = Path(args.queue).expanduser()

    def log(task, event, detail):
        print(f"{task}\t{event}\t{detail}", flush=True)

    if args.status:
        print(format_depths(queue))
        return 0
    if args.learn:
        staged = learning_loop(queue, log, dry_run=args.dry_run)
        print("learned=" + ",".join(s["id"] for s in staged) or "none")
        return 0
    keys = [k.strip() for k in args.launched.split(",") if k.strip()]
    result = after_dispatch(queue, keys, log=log, dry_run=args.dry_run)
    print(
        f"action={result['action']} staged={result['staged']} "
        f"promoted={result['promoted']} learned={result['learned']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
