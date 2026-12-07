#!/usr/bin/env python3
"""Durable bottleneck and post-mortem log for the Mac Mini agent queue.

Append-only JSONL at state/postmortems.jsonl. Updates to an existing id
append a new line; readers use the last line per id.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import datetime as dt
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
QUEUE_DEFAULT = Path(os.environ.get("AQ_ROOT", str(Path.home() / "agent-queue")))
LOG_REL = Path("state") / "postmortems.jsonl"
HOOK_REL = Path("state") / "postmortem-hook.json"
SUSTAIN_CLEAR_SECONDS = int(os.environ.get("PM_SUSTAIN_CLEAR", str(15 * 60)))
GREP = "/usr/bin/grep"

# Event tag -> component name. Keep keys lowercase for matching.
BOTTLENECK_TAGS = {
    "capacity-refill-empty": "auto-refill/capacity watchdog",
    "claude-feed-exhausted": "claude-feed",
    "cloud-fill-empty": "cloud-fill",
    "dispatch-low-disk": "disk/capacity",
    "disk-throttle": "disk/capacity",
    "alert-capacity": "capacity",
    "alert-idle": "idle-safeguard",
    "alert-gsync": "google-sync",
    "headless-guard-generate-empty-pile": "headless-guard",
}

FIELDS = [
    "id",
    "opened_at",
    "status",
    "component",
    "symptom",
    "prediction",
    "attempts",
    "actual",
    "root_cause",
    "fix",
    "guard_test",
    "lesson",
    "tags",
    "resolved_at",
    "evidence",
    # Permanent learning (Rodney t1392u, Nov 25 2026)
    "signature",
    "prior_pm_ids",
    "recurrence_count",
    "fixed_at",
    "soak_until",
    "why_original_fix_failed",
]

# open -> fixed_pending_soak (resolve) -> resolved (promote_soaked, after the soak window AND a passing
# guard test). A matching failure on a fixed or resolved PM moves it to reopened, and a reopened PM
# cannot be fixed again without why_original_fix_failed. Symptoms going quiet never resolve anything.
VALID_STATUS = {"open", "resolved", "fixed_pending_soak", "reopened"}

# Organizational learning (Rodney t1774u, Nov 30 2026). Optional fields on any PM entry; an entry with a
# generalized_rule is a LESSON that pre-action code retrieves (retrieve()) before routing, escalating,
# retrying or declaring a blocker. Kept only when set, so ordinary PMs are unchanged.
#   working_path       the execution path that demonstrably worked (agent, lane, tool, exact method)
#   failed_approach    what was tried and failed (do not repeat it)
#   recovery_method    how the failure was recovered (reused by retro_unblock)
#   capability_proven  "<agent/lane>: <capability>" proven by the evidence
#   rodney_correction  Rodney's correction, quoted with its turn id
#   generalized_rule   the broader decision rule (not a task-specific instruction)
#   scope / exceptions human-readable limits, so one exception never becomes a blanket rule
#   applies_to         regex over the situation text that makes this lesson relevant
#   exceptions_rx      regex; a match means the lesson does NOT apply (e.g. IACET no_auto_release)
#   actions            subset of LESSON_ACTIONS where the lesson is consulted
#   prefer_agent / prefer_lane   the demonstrated working agent / lane to route to
#   failure_signature  regex over held/blocked work that this recovery can resume (retro_unblock)
#   resume_action      lift_hold | resolve_ask | note  (what retro_unblock may do automatically)
LEARN_FIELDS = ("working_path", "failed_approach", "recovery_method", "capability_proven", "rodney_correction",
                "generalized_rule", "scope", "exceptions", "applies_to", "exceptions_rx", "actions",
                "prefer_agent", "prefer_lane", "failure_signature", "resume_action")
# Recovery-loop learning (Rodney t1795u, Dec 1 2026). Counts and last-outcome fields live on the same
# lesson row and are merged by loop_key so repeats update counts instead of spamming duplicate ids.
LOOP_FIELDS = ("loop_key", "route", "tool", "agent", "browser", "last_outcome", "last_evidence",
               "last_at", "success_count", "failure_count")
LOOP_TAG = "recovery-loop"
# Reflexion evaluator counters and consolidation markers (t1807u). Kept on the lesson row.
REFLEXION_FIELDS = ("applied_success", "applied_failure", "last_applied_at", "retired", "superseded_by", "retired_reason")
LOOP_OUTCOMES = {"succeeded", "failed"}
LESSON_ACTIONS = {"route", "escalate", "retry", "blocker", "send", "dedupe", "board", "scout"}
METRIC_NAMES = ("repeated_mistakes", "unnecessary_escalations", "autonomous_recoveries", "prevented_recurrences",
                # Reflexion loop (Rodney t1807u, Dec 1 2026): behavior, not lesson counts.
                "lessons_retrieved", "lessons_applied_succeeded", "repeat_failures_after_lesson",
                "missed_discovered", "strategy_changes", "identical_retries_blocked",
                # t1809u: learned initial routing, Gmail-contradicted send records, self-diagnosed learning gaps
                "learned_routes", "sends_unverified", "learning_gaps_found")
# Never resumed or re-routed automatically by a lesson, whatever it says: money, signatures, legal terms.
HARD_HUMAN_RE = re.compile(r"\b(purchas\w*|buy\w*|pay(?:ment|ing)?\b|invoice\w*|signatur\w*|e-?sign\w*|docusign|"
                           r"\bnda\b|non-?disclosure|terms of service|legally binding|contract)", re.I)
LIVE_STATUS = {"open", "reopened"}
SOAK_HOURS = float(os.environ.get("PM_SOAK_HOURS", "24"))
SOAK_CYCLES = int(os.environ.get("PM_SOAK_CYCLES", "2"))
REFILL_CYCLE_EVENTS = ("capacity-refilled", "overnight-topup-promoted")
_STOP = {"the", "and", "for", "with", "was", "were", "are", "not", "but", "from", "that", "this", "into", "then",
         "when", "after", "before", "same", "one", "all", "its", "has", "had", "have", "did", "does", "while",
         "than", "only", "still", "out", "per", "via", "each", "any", "our", "who", "got", "too", "let"}


def _sig_tokens(text: str) -> list[str]:
    t = (text or "").lower()
    t = re.sub(r"https?://\S+|(?:~|/)[\w./-]+|[\w.+-]+@[\w.-]+|\bt-\d+\S*|\bpm-\d+|\bt\d+u\b|\br\d+\b|\d+", " ", t)
    return [w for w in re.findall(r"[a-z][a-z-]{2,}", t) if w not in _STOP]


def _comp_slug(component: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (component or "").lower()).strip("-")[:48]


def signature(component: str, symptom: str, tags=None) -> str:
    """Normalized failure fingerprint: component slug plus the bottleneck tag, or a hash of the symptom's
    salient words with ids, numbers, paths and addresses stripped."""
    import hashlib
    comp = _comp_slug(component)
    for t in tags or []:
        t = str(t).strip().lower()
        if t in BOTTLENECK_TAGS:
            return f"{comp}:{t}"
    toks = sorted(set(_sig_tokens(symptom)))
    return f"{comp}:" + hashlib.sha1(" ".join(toks).encode()).hexdigest()[:10]


def _jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def signature_match(a: dict, b: dict) -> bool:
    """Same fingerprint, or same component with >= 50% shared symptom words, or >= 70% shared words."""
    sa = a.get("signature") or signature(a.get("component", ""), a.get("symptom", ""), a.get("tags"))
    sb = b.get("signature") or signature(b.get("component", ""), b.get("symptom", ""), b.get("tags"))
    if sa == sb:
        return True
    ta = set(_sig_tokens(f"{a.get('symptom', '')}"))
    tb = set(_sig_tokens(f"{b.get('symptom', '')}"))
    j = _jaccard(ta, tb)
    if _comp_slug(a.get("component", "")) == _comp_slug(b.get("component", "")) and j >= 0.5:
        return True
    return j >= 0.7 and min(len(ta), len(tb)) >= 4


def now_et(when: datetime | None = None) -> datetime:
    if when is None:
        return datetime.now(ET)
    if when.tzinfo is None:
        return when.replace(tzinfo=ET)
    return when.astimezone(ET)


def iso_et(when: datetime | None = None) -> str:
    return now_et(when).isoformat(timespec="seconds")


def queue_root(queue: Path | str | None = None) -> Path:
    return Path(queue) if queue else QUEUE_DEFAULT


def log_path(queue: Path | str | None = None) -> Path:
    override = os.environ.get("PM_PATH")
    if override:
        return Path(override)
    return queue_root(queue) / LOG_REL


def hook_path(queue: Path | str | None = None) -> Path:
    return queue_root(queue) / HOOK_REL


def _lock_file(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_suffix(path.suffix + ".lock")
    fh = lock.open("a+")
    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
    return fh


def _read_lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8").splitlines()


_LOAD_ALL_CACHE: dict = {}


def load_all(queue: Path | str | None = None, shared: bool = False) -> list[dict]:
    """Return every JSON object in file order (includes superseded lines)."""
    path = log_path(queue)
    # Dec 6 2026 guardian hang: observe_queue calls find_open per events line, and each call re-parsed the
    # whole 43 MB log (over 600s per tick, guardian killed every 10 min). Cache parsed entries on the
    # file's mtime and size; hand back copies so callers can still mutate what they get.
    try:
        st = path.stat()
        sig = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        sig = None
    cached = _LOAD_ALL_CACHE.get("v") if sig else None
    if cached is not None and cached[0] == sig:
        return cached[1] if shared else [dict(o) for o in cached[1]]
    entries: list[dict] = []
    for line in _read_lines(path):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            entries.append(obj)
    if sig:
        _LOAD_ALL_CACHE["v"] = (sig, entries)
        return entries if shared else [dict(o) for o in entries]
    return entries


def load_latest(queue: Path | str | None = None, shared: bool = False) -> list[dict]:
    """Last line wins per id, stable first-seen order. shared=True returns the cached objects (read only)."""
    latest: dict[str, dict] = {}
    order: list[str] = []
    for obj in load_all(queue, shared=shared):
        pid = str(obj.get("id") or "").strip()
        if not pid:
            continue
        if pid not in latest:
            order.append(pid)
        latest[pid] = obj
    return [latest[i] for i in order]


def _next_id(existing: list[dict]) -> str:
    n = 0
    for obj in existing:
        m = re.match(r"^PM-(\d+)$", str(obj.get("id") or ""))
        if m:
            n = max(n, int(m.group(1)))
    return f"PM-{n + 1:03d}"


def _normalize(data: dict, *, existing: list[dict], opened_at: str | None = None) -> dict:
    obj: dict[str, Any] = {k: data.get(k) for k in FIELDS}
    pid = str(obj.get("id") or "").strip() or _next_id(existing)
    if not re.match(r"^PM-\d+$", pid):
        raise ValueError(f"invalid id: {pid}")
    obj["id"] = pid
    obj["opened_at"] = obj.get("opened_at") or opened_at or iso_et()
    status = str(obj.get("status") or "open").strip().lower()
    if status not in VALID_STATUS:
        raise ValueError(f"invalid status: {status}")
    obj["status"] = status
    obj["component"] = str(obj.get("component") or "").strip()
    obj["symptom"] = str(obj.get("symptom") or "").strip()
    obj["prediction"] = obj.get("prediction") or ""
    attempts = obj.get("attempts") or []
    if isinstance(attempts, str):
        attempts = [a.strip() for a in attempts.split("\n") if a.strip()]
    obj["attempts"] = list(attempts)
    obj["actual"] = obj.get("actual") or ""
    obj["root_cause"] = obj.get("root_cause") or ""
    obj["fix"] = obj.get("fix") or ""
    obj["guard_test"] = obj.get("guard_test") or ""
    obj["lesson"] = obj.get("lesson") or ""
    tags = obj.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    obj["tags"] = list(tags)
    obj["resolved_at"] = obj.get("resolved_at") or (iso_et() if status == "resolved" else "")
    evidence = obj.get("evidence") or []
    if isinstance(evidence, str):
        evidence = [evidence] if evidence else []
    obj["evidence"] = list(evidence)
    # Optional provenance field, kept when present.
    if data.get("source"):
        obj["source"] = data["source"]
    obj["signature"] = obj.get("signature") or signature(obj["component"], obj["symptom"], obj["tags"])
    prior = obj.get("prior_pm_ids") or []
    if isinstance(prior, str):
        prior = [p.strip() for p in prior.split(",") if p.strip()]
    obj["prior_pm_ids"] = list(dict.fromkeys(prior))
    try:
        obj["recurrence_count"] = int(obj.get("recurrence_count") or 0)
    except (TypeError, ValueError):
        obj["recurrence_count"] = 0
    obj["fixed_at"] = obj.get("fixed_at") or ""
    obj["soak_until"] = obj.get("soak_until") or ""
    obj["why_original_fix_failed"] = obj.get("why_original_fix_failed") or ""
    for extra in ("recurred_as", "reopened_at", "quiet_since", "soak_note") + LEARN_FIELDS + LOOP_FIELDS + REFLEXION_FIELDS:
        if extra in ("success_count", "failure_count"):
            if extra in data or obj.get(extra) is not None:
                try:
                    obj[extra] = int(data.get(extra) or 0)
                except (TypeError, ValueError):
                    obj[extra] = 0
            continue
        if data.get(extra) not in (None, ""):
            obj[extra] = data[extra]
    if status == "resolved" and not data.get("_soak_passed"):
        # Nothing becomes resolved by assertion: it soaks first (promote_soaked decides).
        obj["status"] = "fixed_pending_soak"
        obj["resolved_at"] = ""
    if obj["status"] == "fixed_pending_soak":
        obj["fixed_at"] = obj["fixed_at"] or iso_et()
        if not obj["soak_until"]:
            obj["soak_until"] = iso_et(datetime.fromisoformat(obj["fixed_at"]) + timedelta(hours=SOAK_HOURS))
    if obj["status"] in ("fixed_pending_soak", "resolved") and data.get("_was_reopened") and not obj["why_original_fix_failed"]:
        raise ValueError(f"{pid} was reopened: record why_original_fix_failed before fixing it again")
    return obj


def _append(path: Path, obj: dict) -> dict:
    lock = _lock_file(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return obj
    finally:
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        lock.close()


def _was_reopened(pid: str, queue) -> bool:
    return any(o.get("id") == pid and o.get("status") == "reopened" for o in load_all(queue))


_pending_metrics: list = []


def add(data: dict, queue: Path | str | None = None, *, link_similar: bool = True) -> dict:
    """Append an entry (or a new version of an id). Re-reads the log under the lock, so concurrent
    writers never clobber each other. A NEW entry whose signature matches an earlier PM links to it
    (prior_pm_ids, recurrence_count); a matching PM that was fixed or resolved is reopened.
    link_similar=False skips that linking (used by record_recovery_loop, which merges on loop_key)."""
    path = log_path(queue)
    lock = _lock_file(path)
    try:
        existing = load_latest(queue)
        data = dict(data)
        pid = str(data.get("id") or "").strip()
        is_new = not pid or not any(o.get("id") == pid for o in existing)
        if pid and not is_new and str(data.get("status") or "").lower() in ("resolved", "fixed_pending_soak"):
            data["_was_reopened"] = _was_reopened(pid, queue)
        obj = _normalize(data, existing=existing)
        reopen: list[dict] = []
        if is_new and link_similar:
            matches = [o for o in existing if o.get("id") != obj["id"] and signature_match(o, obj)]
            if matches:
                _pending_metrics.append(("repeated_mistakes", obj["id"], f"{obj['component'][:60]} recurs {[m['id'] for m in matches][:3]}"))
                obj["prior_pm_ids"] = list(dict.fromkeys(obj["prior_pm_ids"] + [m["id"] for m in matches]))
                obj["recurrence_count"] = 1 + max(int(m.get("recurrence_count") or 0) for m in matches)
                for m in matches:
                    if m.get("status") in ("resolved", "fixed_pending_soak"):
                        r = dict(m)
                        r["status"] = "reopened"
                        r["recurrence_count"] = int(m.get("recurrence_count") or 0) + 1
                        r["recurred_as"] = obj["id"]
                        r["reopened_at"] = iso_et()
                        r["resolved_at"] = ""
                        r["soak_until"] = ""
                        r["fixed_at"] = ""
                        r["why_original_fix_failed"] = ""  # a fresh explanation is required for this recurrence
                        r["signature"] = m.get("signature") or signature(m.get("component", ""), m.get("symptom", ""), m.get("tags"))
                        reopen.append(r)
        with path.open("a", encoding="utf-8") as fh:
            for r in reopen:
                fh.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
            fh.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
    finally:
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        lock.close()
    while _pending_metrics:
        name, key, detail = _pending_metrics.pop(0)
        bump_metric(name, key=f"{name}:{key}", detail=detail, queue=queue)
    # t1774u behavior 6: a newly recorded working recovery is applied retroactively to blocked work.
    if is_new and obj.get("generalized_rule") and obj.get("failure_signature") and obj.get("resume_action"):
        try:
            retro_unblock(queue, lesson_ids=[obj["id"]])
        except Exception:  # noqa: BLE001 - retro scan must never break recording
            pass
    return obj


def get(pid: str, queue: Path | str | None = None) -> dict | None:
    for obj in reversed(load_all(queue)):
        if obj.get("id") == pid:
            return obj
    return None


def find_open(component: str, tag: str, queue: Path | str | None = None) -> dict | None:
    comp = (component or "").strip().lower()
    tag = (tag or "").strip().lower()
    for obj in load_latest(queue, shared=True):
        if str(obj.get("status") or "") not in LIVE_STATUS:
            continue
        if str(obj.get("component") or "").strip().lower() != comp:
            continue
        tags = [str(t).strip().lower() for t in (obj.get("tags") or [])]
        if tag and tag in tags:
            return dict(obj)
        if not tag:
            return dict(obj)
    return None


def similar_exists(component: str, symptom: str, queue: Path | str | None = None) -> dict | None:
    """Used when merging external notes: skip if component+symptom already logged."""
    comp = (component or "").strip().lower()
    sym = (symptom or "").strip().lower()
    if not comp or not sym:
        return None
    for obj in load_latest(queue):
        if str(obj.get("component") or "").strip().lower() != comp:
            continue
        if str(obj.get("symptom") or "").strip().lower() == sym:
            return obj
    return None


def compact(obj: dict) -> str:
    status = (obj.get("status") or "?").ljust(8)
    comp = obj.get("component") or "?"
    symptom = (obj.get("symptom") or "").replace("\n", " ")
    if len(symptom) > 120:
        symptom = symptom[:117] + "..."
    return f"{obj.get('id')}\t{status}\t{comp}\t{symptom}"


def search(terms: list[str], queue: Path | str | None = None) -> list[dict]:
    """Grep the JSONL across fields. All terms must match (AND)."""
    path = log_path(queue)
    if not path.exists() or not terms:
        return []
    cmd = [GREP, "-i", "-F", "--", terms[0], str(path)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True)
    except OSError:
        proc = None
    if proc is None or (proc.returncode not in (0, 1) and not proc.stdout):
        # Fallback if grep is missing; still filter in Python.
        lines = _read_lines(path)
    else:
        lines = proc.stdout.splitlines()
    for term in terms[1:]:
        keep = []
        for line in lines:
            if term.lower() in line.lower():
                keep.append(line)
        lines = keep
    seen: set[str] = set()
    out: list[dict] = []
    # Last matching line per id, then order by first match.
    latest: dict[str, dict] = {}
    order: list[str] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        pid = str(obj.get("id") or "")
        if not pid:
            continue
        if pid not in latest:
            order.append(pid)
        latest[pid] = obj
    # Overlay with true latest version of that id from the log, so a later
    # resolve is visible even if the search hit an older line.
    current = {o["id"]: o for o in load_latest(queue)}
    for pid in order:
        obj = current.get(pid, latest[pid])
        if pid not in seen:
            seen.add(pid)
            out.append(obj)
    return out


def resolve(
    pid: str,
    *,
    fix: str = "",
    guard_test: str = "",
    actual: str = "",
    root_cause: str = "",
    lesson: str = "",
    resolved_at: str | None = None,
    queue: Path | str | None = None,
    why_original_fix_failed: str = "",
) -> dict:
    """Record a fix. The entry becomes fixed_pending_soak; promote_soaked() resolves it only after the
    soak window (SOAK_HOURS and SOAK_CYCLES refill cycles, whichever is longer) with zero matching
    failures and a passing guard test."""
    current = get(pid, queue)
    if not current:
        raise KeyError(f"no such entry: {pid}")
    updated = dict(current)
    if why_original_fix_failed:
        updated["why_original_fix_failed"] = why_original_fix_failed
    updated["status"] = "resolved"
    updated["soak_until"] = "" if current.get("status") != "fixed_pending_soak" else current.get("soak_until", "")
    updated["fixed_at"] = "" if current.get("status") != "fixed_pending_soak" else current.get("fixed_at", "")
    if fix:
        updated["fix"] = fix
    if guard_test:
        updated["guard_test"] = guard_test
    if actual:
        updated["actual"] = actual
    if root_cause:
        updated["root_cause"] = root_cause
    if lesson:
        updated["lesson"] = lesson
    updated["resolved_at"] = resolved_at or iso_et()
    return add(updated, queue=queue)


def list_open(queue: Path | str | None = None) -> list[dict]:
    return [o for o in load_latest(queue) if o.get("status") in LIVE_STATUS]


def _refill_cycles_since(queue, since: datetime, until: datetime) -> int:
    ev = queue_root(queue) / "events.log"
    if not ev.exists():
        return 0
    pat = "\t(" + "|".join(REFILL_CYCLE_EVENTS) + ")\t"
    try:
        out = subprocess.run([GREP, "-E", pat, str(ev)], capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired):
        return 0
    n = 0
    for line in out.splitlines():
        when, _t, _e, _d = _parse_event_line(line)
        if when and since <= when <= until:
            n += 1
    return n


def _guard_test_path(guard_test: str, queue) -> Path | None:
    m = re.search(r"((?:tests|tools)/[\w./-]+\.(?:py|sh))", guard_test or "")
    if not m:
        return None
    for root in (Path(__file__).resolve().parent.parent, queue_root(queue)):
        p = root / m.group(1)
        if p.is_file():
            return p
    return None


def run_guard_test(guard_test: str, queue=None, timeout: int = 240) -> tuple[bool, str]:
    p = _guard_test_path(guard_test, queue)
    if p is None:
        return False, "no runnable guard test named"
    cmd = ["/bin/bash", str(p)] if p.suffix == ".sh" else ["/usr/bin/python3", str(p)]
    env = dict(os.environ, AQ_ROOT=str(Path(__file__).resolve().parent.parent), PYTHONDONTWRITEBYTECODE="1")
    try:
        r = subprocess.run(cmd, cwd=str(p.parent), capture_output=True, text=True, timeout=timeout, env=env,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return False, f"guard test timed out after {timeout}s"
    return r.returncode == 0, f"{p.name} exit {r.returncode}"


def soak_status(obj: dict, queue=None, now: datetime | None = None) -> tuple[bool, str]:
    """Whether a fixed_pending_soak entry has finished soaking (time and refill cycles). No test run."""
    now = now_et(now)
    if obj.get("status") != "fixed_pending_soak":
        return False, "not pending soak"
    try:
        fixed = now_et(datetime.fromisoformat(obj.get("fixed_at") or obj.get("opened_at")))
        until = now_et(datetime.fromisoformat(obj.get("soak_until"))) if obj.get("soak_until") else fixed + timedelta(hours=SOAK_HOURS)
    except (TypeError, ValueError):
        return False, "bad fixed_at or soak_until"
    if now < until:
        return False, f"soaking until {until.isoformat(timespec='minutes')}"
    cycles = _refill_cycles_since(queue, fixed, now)
    if cycles < SOAK_CYCLES:
        return False, f"{cycles} of {SOAK_CYCLES} refill cycles since the fix"
    return True, f"soaked {SOAK_HOURS:g}h and {cycles} refill cycles with no matching failure"


def promote_soaked(queue=None, now: datetime | None = None, run_test=run_guard_test, limit: int = 5) -> dict:
    """fixed_pending_soak -> resolved when the soak finished AND the guard test passes. A matching failure
    during the soak would already have moved the entry to reopened (add() links by signature)."""
    now = now_et(now)
    promoted, waiting, failed = [], [], []
    for obj in load_latest(queue):
        if obj.get("status") != "fixed_pending_soak":
            continue
        ok, why = soak_status(obj, queue, now)
        if not ok:
            waiting.append((obj["id"], why))
            continue
        if len(promoted) + len(failed) >= limit:
            waiting.append((obj["id"], "promotion limit this pass"))
            continue
        passed, detail = run_test(obj.get("guard_test") or "", queue)
        if not passed:
            failed.append((obj["id"], detail))
            continue
        upd = dict(obj)
        upd["status"] = "resolved"
        upd["resolved_at"] = iso_et(now)
        upd["soak_note"] = f"{why}; guard test passed ({detail})"
        upd["_soak_passed"] = True
        add(upd, queue=queue)
        promoted.append(obj["id"])
    return {"promoted": promoted, "waiting": waiting, "failed": failed}


def backfill_signatures(queue=None) -> int:
    """Append one version per PM that lacks a signature (append-only; under the lock, re-reading first)."""
    path = log_path(queue)
    lock = _lock_file(path)
    n = 0
    try:
        latest = load_latest(queue)
        with path.open("a", encoding="utf-8") as fh:
            for obj in latest:
                if obj.get("signature"):
                    continue
                upd = dict(obj)
                upd["signature"] = signature(obj.get("component", ""), obj.get("symptom", ""), obj.get("tags"))
                upd.setdefault("prior_pm_ids", [])
                upd.setdefault("recurrence_count", 0)
                upd.setdefault("fixed_at", "")
                upd.setdefault("soak_until", "")
                upd.setdefault("why_original_fix_failed", "")
                earlier = [o for o in latest if o["id"] < obj["id"] and signature_match(o, upd)]
                if earlier:
                    upd["prior_pm_ids"] = [o["id"] for o in earlier]
                    upd["recurrence_count"] = len(earlier)
                fh.write(json.dumps(upd, ensure_ascii=False, separators=(",", ":")) + "\n")
                n += 1
            fh.flush()
            os.fsync(fh.fileno())
    finally:
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        lock.close()
    return n


def _parse_event_line(line: str) -> tuple[datetime | None, str, str, str]:
    """Return (when, task, event, detail) from an events.log line."""
    parts = line.rstrip("\n").split("\t")
    if len(parts) < 3:
        return None, "", "", ""
    when = None
    stamp = parts[0].strip()
    stamp = re.sub(r"\s+ET$", "", stamp)
    try:
        when = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET)
    except ValueError:
        try:
            when = datetime.strptime(stamp, "%Y-%m-%d %H:%M").replace(tzinfo=ET)
        except ValueError:
            when = None
    task = parts[1] if len(parts) > 1 else ""
    event = parts[2] if len(parts) > 2 else ""
    detail = parts[3] if len(parts) > 3 else "\t".join(parts[3:])
    return when, task, event, detail


def _load_hook_state(queue: Path | str | None = None) -> dict:
    path = hook_path(queue)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_hook_state(state: dict, queue: Path | str | None = None) -> None:
    path = hook_path(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = _lock_file(path)
    try:
        # t1774u: learning metrics are owned by bump_metric(); keep the on-disk copy, never a stale one.
        cur = _load_hook_state(queue)
        if "learning" in cur:
            state = dict(state, learning=cur["learning"])
        tmp = path.with_name(".postmortem-hook.tmp")
        tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    finally:
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        lock.close()


def _tag_key(event: str) -> str | None:
    ev = (event or "").strip().lower()
    if ev in BOTTLENECK_TAGS:
        return ev
    return None


def _auto_entry(tag: str, when: datetime | None, detail: str, task: str, line: str) -> dict:
    component = BOTTLENECK_TAGS[tag]
    stamp = iso_et(when) if when else iso_et()
    return {
        "opened_at": stamp,
        "status": "open",
        "component": component,
        "symptom": detail or tag,
        "prediction": "",
        "attempts": [],
        "actual": detail or tag,
        "root_cause": "",
        "fix": "",
        "guard_test": "pending",
        "lesson": "",
        "tags": [tag],
        "resolved_at": "",
        "evidence": [line.strip()] if line.strip() else [f"{task}\t{tag}\t{detail}"],
        "source": "auto-hook",
    }


def observe_queue(
    queue: Path | str | None = None,
    now: datetime | None = None,
    sustain_clear_seconds: int | None = None,
    events_path: Path | None = None,
) -> dict:
    """Scan new events.log lines, open a PM for a new bottleneck tag, and
    resolve an open entry when its tag has been absent for a sustained period.

    Dedupes by component+tag while an entry is open.
    """
    queue = queue_root(queue)
    now = now_et(now)
    sustain = int(
        sustain_clear_seconds
        if sustain_clear_seconds is not None
        else SUSTAIN_CLEAR_SECONDS
    )
    ev_path = Path(events_path) if events_path else queue / "events.log"
    state = _load_hook_state(queue)
    last_offset = int(state.get("events_offset") or 0)
    last_seen: dict[str, str] = dict(state.get("last_seen") or {})
    opened: list[str] = []
    resolved: list[str] = []
    skipped: list[str] = []

    size = ev_path.stat().st_size if ev_path.exists() else 0
    # File was rotated or truncated.
    if last_offset > size:
        last_offset = 0

    new_lines: list[str] = []
    if ev_path.exists():
        with ev_path.open("r", encoding="utf-8", errors="replace") as fh:
            if last_offset:
                fh.seek(last_offset)
            # First run: do not ingest the entire history. Seed last_seen from
            # a short tail and start the cursor at EOF so older events are not
            # auto-opened (those are backfilled by hand). Still record last_seen
            # so we do not immediately auto-resolve seeded open entries.
            if last_offset == 0 and not state.get("initialized"):
                try:
                    fh.seek(0, os.SEEK_END)
                    end = fh.tell()
                    # Read up to the last ~256 KiB for last_seen only.
                    fh.seek(max(0, end - 256 * 1024))
                    tail = fh.read()
                    if tail and not tail.startswith("\n") and max(0, end - 256 * 1024) > 0:
                        tail = tail.split("\n", 1)[-1]
                    for line in tail.splitlines():
                        when, _task, event, _detail = _parse_event_line(line)
                        tag = _tag_key(event)
                        if tag and when:
                            last_seen[tag] = iso_et(when)
                    last_offset = end
                except OSError:
                    last_offset = size
                state["initialized"] = True
            else:
                new_lines = fh.read().splitlines()
                last_offset = fh.tell()

    for line in new_lines:
        when, task, event, detail = _parse_event_line(line)
        tag = _tag_key(event)
        if not tag:
            continue
        if when:
            last_seen[tag] = iso_et(when)
        component = BOTTLENECK_TAGS[tag]
        existing = find_open(component, tag, queue=queue)
        if not existing:
            # t1392u: the same failure after a fix reopens the old PM instead of starting a fresh one.
            prior = [dict(o) for o in load_latest(queue, shared=True) if o.get("status") in ("resolved", "fixed_pending_soak")
                     and str(o.get("component") or "").strip().lower() == component.lower()
                     and tag in [str(t).strip().lower() for t in (o.get("tags") or [])]]
            if prior:
                old = prior[-1]
                r = dict(old)
                r["status"] = "reopened"
                r["recurrence_count"] = int(old.get("recurrence_count") or 0) + 1
                r["reopened_at"] = iso_et(when) if when else iso_et()
                r["resolved_at"] = ""
                r["soak_until"] = ""
                r["fixed_at"] = ""
                r["why_original_fix_failed"] = ""
                ev = list(old.get("evidence") or [])
                if line.strip() and len(ev) < 12:
                    ev.append(line.strip())
                r["evidence"] = ev
                add(r, queue=queue)
                opened.append(old["id"])
                continue
        if existing:
            skipped.append(existing["id"])
            # Enrich evidence with a later occurrence, lightly.
            ev = list(existing.get("evidence") or [])
            stamp_line = line.strip()
            if stamp_line and stamp_line not in ev and len(ev) < 8:
                ev.append(stamp_line)
                updated = dict(existing)
                updated["evidence"] = ev
                add(updated, queue=queue)
            continue
        obj = add(_auto_entry(tag, when, detail, task, line), queue=queue)
        opened.append(obj["id"])

    # Auto-resolve open entries whose tag has been absent long enough.
    for obj in list_open(queue):
        tags = [str(t).strip().lower() for t in (obj.get("tags") or [])]
        bottleneck = [t for t in tags if t in BOTTLENECK_TAGS]
        if not bottleneck:
            continue
        tag = bottleneck[0]
        seen = last_seen.get(tag)
        if not seen:
            # Never observed since hook start; do not resolve.
            continue
        try:
            seen_dt = datetime.fromisoformat(seen)
        except ValueError:
            continue
        if now_et(seen_dt) + timedelta(seconds=sustain) <= now:
            # Rodney t1392u: a symptom going quiet is NOT a resolution. With a real fix and guard test the
            # entry moves to fixed_pending_soak (promote_soaked resolves it later); otherwise it stays open
            # with a one-time quiet_since note.
            real_fix = bool(obj.get("fix")) and str(obj.get("guard_test") or "").strip().lower() not in ("", "pending")
            if not real_fix:
                if not obj.get("quiet_since"):
                    upd = dict(obj)
                    upd["quiet_since"] = seen
                    add(upd, queue=queue)
                continue
            if obj.get("status") == "reopened" and not obj.get("why_original_fix_failed"):
                continue
            resolved_obj = resolve(
                obj["id"],
                actual=obj.get("actual")
                or f"tag {tag} not observed for {sustain} seconds",
                guard_test=obj.get("guard_test") or "pending",
                resolved_at=iso_et(now),
                queue=queue,
            )
            # If actual was empty, write the clearance note.
            if not obj.get("actual"):
                pass
            # Always record clearance in actual if we are auto-resolving and
            # the entry was hook-opened with only the symptom.
            if obj.get("source") == "auto-hook" or not obj.get("fix"):
                note = (
                    f"Condition clear: '{tag}' not seen for "
                    f"{sustain} seconds (last seen {seen})."
                )
                if obj.get("actual") and note not in str(obj.get("actual")):
                    resolve(
                        obj["id"],
                        actual=f"{obj.get('actual')} {note}".strip(),
                        resolved_at=iso_et(now),
                        queue=queue,
                    )
                elif not obj.get("actual"):
                    resolve(
                        obj["id"],
                        actual=note,
                        resolved_at=iso_et(now),
                        queue=queue,
                    )
            resolved.append(resolved_obj["id"])

    state["events_offset"] = last_offset
    state["last_seen"] = last_seen
    state["last_run"] = iso_et(now)
    state["initialized"] = True
    _save_hook_state(state, queue=queue)
    return {
        "opened": opened,
        "resolved": resolved,
        "skipped": skipped,
        "last_seen": last_seen,
    }


def observe_from_tick(
    queue: Path | str | None = None,
    now: datetime | None = None,
    dry_run: bool = False,
) -> dict:
    """Called from capacity_guardian.tick(). Never raises to the caller."""
    if dry_run:
        return {"skipped": ["dry-run"]}
    try:
        result = observe_queue(queue=queue, now=now)
    except Exception as error:  # noqa: BLE001 - hook must not break capacity
        return {"error": f"{type(error).__name__}: {error}"}
    try:  # t1392u: soak promotion (runs guard tests) in its own detached process at most hourly
        state = _load_hook_state(queue)
        last = state.get("soak_spawned_at")
        cur = now_et(now)
        if not last or cur - datetime.fromisoformat(last) >= timedelta(hours=1):
            state["soak_spawned_at"] = iso_et(cur)
            _save_hook_state(state, queue=queue)
            if os.environ.get("AQ_TEST_NO_IMSG") != "1":
                subprocess.Popen(["/usr/bin/python3", str(Path(__file__).resolve()), "--queue", str(queue_root(queue)), "soak"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
                result["soak"] = "spawned"
    except Exception as error:  # noqa: BLE001
        result["soak_error"] = f"{type(error).__name__}: {error}"
    return result


# --- Organizational learning layer (Rodney t1774u, Nov 30 2026) -----------
# Lessons are ordinary PM entries that carry a generalized_rule (see LEARN_FIELDS). Nothing here is a new
# store: lessons live in state/postmortems.jsonl (shared by every agent and coordinator on the Mini), learning
# metrics live in state/postmortem-hook.json under "learning". Zero model calls.

_LESSON_CACHE: dict = {}
_STATUS_WEIGHT = {"resolved": 3, "fixed_pending_soak": 2, "open": 1, "reopened": 0}


def lessons(queue: Path | str | None = None) -> list[dict]:
    """Latest version of every entry with a generalized_rule. Cached on the log's mtime and size."""
    path = log_path(queue)
    try:
        st = path.stat()
    except OSError:
        return []
    key = (str(path), st.st_mtime_ns, st.st_size)
    if key in _LESSON_CACHE:
        return _LESSON_CACHE[key]
    lines: list[str] = []
    try:
        proc = subprocess.run([GREP, "-F", '"generalized_rule"', str(path)], capture_output=True, text=True, timeout=30)
        lines = proc.stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        lines = [l for l in _read_lines(path) if '"generalized_rule"' in l]
    latest: dict[str, dict] = {}
    for line in lines:
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("id") and obj.get("generalized_rule"):
            latest[str(obj["id"])] = obj
    out = [o for o in latest.values() if not o.get("retired")]
    _LESSON_CACHE.clear()
    _LESSON_CACHE[key] = out
    return out


def _rx(pattern: str):
    # COS-271 (Dec 4 2026): lessons use "(?=.*\\bA\\b)(?=.*\\bB\\b).+" scopes. Under search() the engine retried every
    # start offset (quadratic on a 4 KB task text, ~30 s per launch, serializing the dispatcher). The lookaheads
    # see the rest of the text, so only offset 0 can ever match first; anchoring with \\A is equivalent and linear.
    try:
        if pattern and pattern.startswith("(?=.*"):
            pattern = "\\A" + pattern
        return re.compile(pattern, re.I | re.S) if pattern else None
    except re.error:
        return None


def lesson_applies(lesson: dict, text: str, action: str | None = None) -> bool:
    acts = lesson.get("actions") or []
    if isinstance(acts, str):
        acts = [a.strip() for a in acts.split(",") if a.strip()]
    if action and acts and action not in acts:
        return False
    inc = _rx(str(lesson.get("applies_to") or ""))
    if inc is None or not inc.search(text or ""):
        return False
    exc = _rx(str(lesson.get("exceptions_rx") or ""))
    if exc is not None and exc.search(text or ""):
        return False  # explicit scope exception: the lesson does not apply here
    return True


def retrieve(text: str, action: str | None = None, queue: Path | str | None = None, limit: int = 3) -> list[dict]:
    """Behavior 3: lessons relevant to a situation, demonstrated working paths first.

    Called by capability_routes.match (agent selection / blocker), needs_rodney_guard.classify (escalation),
    attempts.requeue (retry) and send/board/scout guards. Never raises."""
    try:
        hits = []
        for les in lessons(queue):
            if not lesson_applies(les, text, action):
                continue
            score = _STATUS_WEIGHT.get(str(les.get("status")), 1) * 2
            score += 2 if les.get("working_path") else 0
            score += round(4 * (reliability(les) - 0.5), 2)  # t1807u: evaluator counts reweight memory
            score += 1 if les.get("evidence") else 0
            score += 1 if les.get("guard_test") else 0
            hits.append((score, str(les.get("id")), les))
        hits.sort(key=lambda h: (-h[0], h[1]))
        keys = ("id", "status", "generalized_rule", "scope", "exceptions", "working_path", "failed_approach",
                "recovery_method", "capability_proven", "prefer_agent", "prefer_lane", "guard_test", "evidence",
                "success_count", "failure_count", "last_outcome", "route")
        return [dict({k: les.get(k) for k in keys}, score=score, reliability=round(reliability(les), 2),
                     proven=bool(les.get("working_path")) and les.get("status") != "reopened" and _still_works(les))
                for score, _pid, les in hits[:limit]]
    except Exception:  # noqa: BLE001
        return []


def proven_path(text: str, action: str | None = None, queue: Path | str | None = None) -> dict | None:
    """The best demonstrated working path for this situation, or None. Money, signatures and legal terms
    never get one: those stay with Rodney whatever a lesson says."""
    if HARD_HUMAN_RE.search(text or ""):
        return None
    for hit in retrieve(text, action=action, queue=queue):
        if hit.get("proven") and (hit.get("prefer_agent") or hit.get("working_path")):
            return hit
    return None


def lesson_hint(hit: dict) -> str:
    wp = str(hit.get('working_path') or '')[:300]
    parts = [f"Proven path ({hit.get('id')}): {wp}" if wp else f"Lesson ({hit.get('id')})"]
    if hit.get("failed_approach"):
        parts.append(f"Do not repeat: {str(hit['failed_approach'])[:200]}")
    if hit.get("generalized_rule"):
        parts.append(f"Rule: {str(hit['generalized_rule'])[:240]}")
    if hit.get("exceptions"):
        parts.append(f"Not when: {str(hit['exceptions'])[:160]}")
    return " | ".join(parts)


# --- Reflexion loop (Rodney t1807u, Dec 1 2026; Shinn et al. 2023, arXiv 2303.11366) ----------------
# Actor = the lane runner (Codex/Claude/Gemini/screen/Instinct). Evaluator = verify_gate + the external
# verifiers (calendar_invite_guard read-back, Gmail Sent index, board_reconcile, completeness recheck,
# receipts), never the runner's own RESULT.md. Self-reflection = the lesson row (what worked, what failed,
# why, applicable conditions) in this same log. Memory = this log, bounded at retrieval time to the top 3
# (the paper's Omega of 1-3 reflections), weighted by success/failure counts. Improved action = the
# retrieved lessons are written into the next actor's TASK.md before launch and enforced at the route,
# retry, escalation and completion decision points.

def reliability(les: dict) -> float:
    """Laplace-smoothed success rate from evaluator counts. A lesson with no counts is 0.5 (unknown)."""
    try:
        s = int(les.get("success_count") or 0) + int(les.get("applied_success") or 0)
        f = int(les.get("failure_count") or 0) + int(les.get("applied_failure") or 0)
    except (TypeError, ValueError):
        return 0.5
    return (s + 1) / (s + f + 2)


def _still_works(les: dict) -> bool:
    """A working path stops being 'proven' when its latest evaluated outcome failed and failures now
    outnumber successes. Prevents a once-good route from being repeated after it stopped working."""
    if str(les.get("last_outcome") or "") == "failed" and reliability(les) < 0.5:
        return False
    return True


def failed_routes(text: str, action: str | None = None, queue: Path | str | None = None) -> list[str]:
    """Routes/lanes that already failed for this situation with no evidence they work since (Reflexion:
    do not repeat a failed trajectory under the same conditions). Lowercase route/lane/agent names."""
    out: list[str] = []
    try:
        for les in lessons(queue):
            if not lesson_applies(les, text, action):
                continue
            if str(les.get("last_outcome") or "") != "failed" and not (les.get("failed_approach") and not les.get("working_path")):
                continue
            if int(les.get("success_count") or 0) > int(les.get("failure_count") or 0):
                continue
            for k in ("route", "browser", "agent"):
                v = str(les.get(k) or "").strip().lower()
                if v and v not in out and v not in ("attempts", "unknown"):
                    out.append(v)
    except Exception:  # noqa: BLE001
        return out
    return out


PREACTION_FILE = "LESSONS_RETRIEVED.json"
PREACTION_HEADER = "## Prior experience (automatic, Reflexion t1807u)"


def _task_text(folder: Path, n: int = 4000) -> str:
    try:
        body = (folder / "TASK.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        body = ""
    body = body.split("\n" + PREACTION_HEADER)[0]
    # t1809u: an automatic retry brief is boilerplate ("already completed (sent, applied ...)") plus other lessons'
    # text; matching on it retrieved unrelated reply/duplicate lessons for every retry. Keep the original task
    # and only the verify output (the actual failure) from the brief.
    parts = re.split(r"\n+## (?:CI fix follow-up|Attempt \d+ retry brief|Deferred relaunch brief)", body, maxsplit=1)
    if len(parts) == 2:
        fails = re.findall(r"Verify output from attempt \d+:\s*```(.*?)```", parts[1], re.S)
        body = parts[0].rstrip() + ("\n\nFailure: " + fails[-1].strip() if fails else "")
    lane = ""
    try:
        lane = (folder / "LANE").read_text(errors="replace").strip()
    except OSError:
        pass
    return f"{folder.name} lane={lane} {body[:n]}"


def preaction(folder: Path | str, queue: Path | str | None = None, limit: int = 3) -> list[dict]:
    """Actor context before launch: retrieve the top lessons for this ticket, write them into TASK.md
    (idempotent section) and LESSONS_RETRIEVED.json so the evaluator can later score whether they helped.
    Never raises; never blocks a launch."""
    try:
        folder = Path(folder)
        text = _task_text(folder)
        hits: list[dict] = []
        seen: set = set()
        for act in ("route", "retry", "blocker"):
            for h in retrieve(text, action=act, queue=queue, limit=limit):
                if h.get("id") not in seen:
                    seen.add(h.get("id"))
                    hits.append(h)
        hits.sort(key=lambda h: -float(h.get("score") or 0))
        hits = hits[:limit]
        avoid = failed_routes(text, queue=queue)
        if not hits and not avoid:
            return []
        lines = [PREACTION_HEADER,
                 "Retrieved from state/postmortems.jsonl before this run. Prefer a proven path; do not repeat a failed "
                 "approach under the same conditions. If you deviate, say why in RESULT.md under `## Lessons applied`."]
        for h in hits:
            lines.append(f"- {lesson_hint(h)} (reliability {h.get('reliability')}, "
                         f"{int(h.get('success_count') or 0)} ok / {int(h.get('failure_count') or 0)} failed)")
        if avoid:
            lines.append("- Failed before for this situation, do not repeat unchanged: " + ", ".join(avoid[:5]))
        task = folder / "TASK.md"
        if task.is_file():
            body = task.read_text(encoding="utf-8", errors="replace").split("\n" + PREACTION_HEADER)[0].rstrip()
            task.write_text(body + "\n\n" + "\n".join(lines) + "\n", encoding="utf-8")
        rec = {"at": iso_et(), "ids": [h.get("id") for h in hits], "avoid": avoid[:5]}
        (folder / PREACTION_FILE).write_text(json.dumps(rec) + "\n", encoding="utf-8")
        for h in hits:
            bump_metric("lessons_retrieved", key=f"{folder.name.split('.')[0]}:{h.get('id')}",
                        detail=f"{h.get('id')} -> {folder.name[:60]}", queue=queue)
        return hits
    except Exception:  # noqa: BLE001
        return []


def _bump_lesson(pid: str, field: str, queue) -> None:
    """Append a new version of a lesson with one evaluator counter incremented."""
    cur = current_lesson(pid, queue)
    if not cur:
        return
    new = dict(cur)
    new[field] = int(cur.get(field) or 0) + 1
    new["last_applied_at"] = iso_et()
    _readd(new, queue)


def current_lesson(pid: str, queue=None) -> dict | None:
    """Latest version of a lesson with its rule fields. A later status-only row for the same id carries no
    generalized_rule, and a counter update built from it would be dropped by lessons() (t1809u)."""
    cur = get(pid, queue)
    if cur and cur.get("generalized_rule"):
        return cur
    les = next((l for l in lessons(queue) if l.get("id") == pid), None)
    if les is None:
        return cur
    merged = dict(les)
    merged.update({k: v for k, v in (cur or {}).items() if v not in ("", None, [], {})})
    return merged


def _readd(new: dict, queue) -> None:
    """Append a new version of an existing lesson without changing its lifecycle status."""
    if str(new.get("status")) == "resolved":
        new["_soak_passed"] = True
    if new.get("status") in ("fixed_pending_soak", "resolved") and not new.get("why_original_fix_failed"):
        new["why_original_fix_failed"] = "n/a (evaluator counter update, t1807u)" if _was_reopened(str(new.get("id")), queue) else ""
    add(new, queue=queue, link_similar=False)


def evaluate_trial(folder: Path | str, stage: str, queue: Path | str | None = None, *, lane: str = "",
                   attempt: int = 1, minutes: float | None = None) -> dict:
    """Evaluator -> memory for every finished dispatcher attempt. `stage` comes from verify_gate via
    attempts.stage_for (independent of the runner's claim). Scores the lessons that were retrieved before
    the run, and keeps per (work type, lane) approach stats used for routing and the behavior metrics.
    Never raises."""
    out = {"applied": [], "repeat_failures": []}
    try:
        folder = Path(folder)
        ok = stage == "VERIFIED"
        failed = stage in ("VERIFY_FAILED", "RUN_FAILED", "EMPTY")
        rec = {}
        try:
            rec = json.loads((folder / PREACTION_FILE).read_text())
        except (OSError, ValueError):
            rec = {}
        base = folder.name.split(".")[0]
        for pid in rec.get("ids") or []:
            if ok:
                if bump_metric("lessons_applied_succeeded", key=f"{base}:{pid}", detail=f"{pid} applied -> VERIFIED {base[:50]}", queue=queue):
                    _bump_lesson(pid, "applied_success", queue)
                out["applied"].append(pid)
            elif failed:
                if bump_metric("repeat_failures_after_lesson", key=f"{base}:{pid}:{attempt}", detail=f"{pid} retrieved but {stage} {base[:50]}", queue=queue):
                    _bump_lesson(pid, "applied_failure", queue)
                out["repeat_failures"].append(pid)
        if ok or failed:
            _approach_stat(queue, folder, lane, ok, attempt, minutes)
    except Exception:  # noqa: BLE001
        pass
    return out


def _work_type(folder: Path) -> str:
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import verify_gate
        return verify_gate.work_type(folder)
    except Exception:  # noqa: BLE001
        return "generic"


def _approach_stat(queue, folder: Path, lane: str, ok: bool, attempt: int, minutes) -> None:
    path = hook_path(queue)
    if os.environ.get("AQ_TEST_NO_IMSG"):
        import pwd
        live = Path(pwd.getpwuid(os.getuid()).pw_dir) / "agent-queue"
        try:
            if path.resolve().is_relative_to(live.resolve()):
                return
        except (OSError, ValueError):
            pass
    lock = _lock_file(path)
    try:
        st = _load_hook_state(queue)
        A = st.setdefault("learning", {}).setdefault("approach_stats", {})
        k = f"{_work_type(folder)}|{lane or 'unknown'}"
        row = A.setdefault(k, {"ok": 0, "fail": 0, "attempts_to_verified": [], "minutes_to_verified": []})
        row["ok" if ok else "fail"] += 1
        # t1809u: task-similarity key (work type + slug family) with timestamped outcomes for recency weighting
        fam = task_family(folder)
        if fam:
            frow = A.setdefault(f"{_work_type(folder)}|{fam}|{lane or 'unknown'}", {"recent": []})
            frow["recent"] = (frow.get("recent", []) + [[iso_et(), 1 if ok else 0]])[-40:]
            frow["updated"] = iso_et()
        if ok:
            row["attempts_to_verified"] = (row["attempts_to_verified"] + [int(attempt)])[-50:]
            if minutes is not None:
                row["minutes_to_verified"] = (row["minutes_to_verified"] + [round(float(minutes), 1)])[-50:]
        row["updated"] = iso_et()
        tmp = path.with_name(".postmortem-hook.approach.tmp")
        tmp.write_text(json.dumps(st, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    finally:
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        lock.close()


def best_lane(work_type: str, lanes, queue: Path | str | None = None, min_n: int = 5) -> str | None:
    """Strategic routing input: among candidate lanes, the one with the best smoothed verified rate for
    this work type (needs min_n evaluated trials). None when there is not enough evidence."""
    try:
        A = (_load_hook_state(queue).get("learning") or {}).get("approach_stats") or {}
        best, score = None, -1.0
        for lane in lanes:
            r = A.get(f"{work_type}|{lane}") or {}
            n = int(r.get("ok", 0)) + int(r.get("fail", 0))
            if n < min_n:
                continue
            rate = (int(r.get("ok", 0)) + 1) / (n + 2)
            if rate > score:
                best, score = lane, rate
        return best
    except Exception:  # noqa: BLE001
        return None


# --- t1809u: learned lane selection (initial routing and recovery) ---------------------------------------
# Evidence starts at the t1807u fix (Dec 1 2026 ~12:00 ET); earlier success capture was broken (VERIFIED was
# dropped), so older counts are not used for routing. Only interchangeable runner lanes are ever swapped.
INTERCHANGEABLE_LANES = ("headless", "claude")
ROUTE_EVIDENCE_SINCE = "2026-12-01T12:00"
ROUTE_HALF_LIFE_DAYS = 7.0
ROUTE_MIN_N = 5          # initial routing: effective (recency-weighted) trials needed on the candidate lane
ROUTE_MIN_LB = 0.6       # initial routing: Wilson lower bound of the candidate's verified rate
ROUTE_MARGIN = 0.15      # initial routing: candidate must beat the current lane's rate by this much
_FAMILY_STOP = {"t", "the", "and", "for", "with", "fix", "retry", "topup", "followon", "auto", "new", "a", "d", "of"}


def task_family(folder) -> str:
    """Task similarity key: the first two meaningful slug words (ids, dates, numbers dropped).
    'T-123-github-pr-vouch-304-merge-vouch' -> 'github-pr'; 'T-9-econ-scout-himalayas-...' -> 'econ-scout'."""
    name = Path(str(folder)).name
    name = re.sub(r"^(T|BTO|OS|MON|COS)-[\w.]*?\d[\w.]*?-", "", name, flags=re.I)
    toks = [t for t in re.split(r"[^a-z]+", name.lower()) if t and t not in _FAMILY_STOP and not t.isdigit() and len(t) > 1]
    return "-".join(toks[:2])


def _wilson_lb(ok: float, n: float, z: float = 1.64) -> float:
    if n <= 0:
        return 0.0
    p = ok / n
    den = 1 + z * z / n
    centre = p + z * z / (2 * n)
    margin = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5)
    return max(0.0, (centre - margin) / den)


def lane_evidence(folder, lane: str, queue=None, now: dt.datetime | None = None) -> dict:
    """Recency-weighted verified outcomes for this task family on one lane (evidence since the fix only)."""
    A = (_load_hook_state(queue).get("learning") or {}).get("approach_stats") or {}
    key = f"{_work_type(Path(str(folder)))}|{task_family(folder)}|{lane}"
    now = now or now_et()
    ok = n = 0.0
    raw_ok = raw_n = 0
    for ts, good in (A.get(key) or {}).get("recent", []):
        if str(ts) < ROUTE_EVIDENCE_SINCE:
            continue
        try:
            age = max(0.0, (now - dt.datetime.fromisoformat(str(ts))).total_seconds() / 86400)
        except ValueError:
            continue
        w = 0.5 ** (age / ROUTE_HALF_LIFE_DAYS)
        n += w
        ok += w * (1 if good else 0)
        raw_n += 1
        raw_ok += 1 if good else 0
    return {"key": key, "n": round(n, 2), "ok": round(ok, 2), "raw_n": raw_n, "raw_ok": raw_ok,
            "rate": round((ok + 1) / (n + 2), 3), "lb": round(_wilson_lb(ok, n), 3)}


def _proven_lane_lesson(folder, lanes, queue=None) -> dict | None:
    try:
        text = Path(folder, "TASK.md").read_text(encoding="utf-8", errors="replace")[:4000]
    except OSError:
        text = ""
    text = f"{Path(str(folder)).name.replace('-', ' ')} {text}"
    for hit in retrieve(text, action="route", queue=queue, limit=5):
        lane = str(hit.get("prefer_lane") or "").strip().lower()
        if hit.get("proven") and lane in lanes and float(hit.get("reliability") or 0) >= 0.6:
            return hit
    return None


def route_lane(folder, current: str, queue=None, mode: str = "initial", lanes=INTERCHANGEABLE_LANES,
               avoid=()) -> dict | None:
    """Learned lane choice. Returns {"lane", "why", "evidence"} or None (keep the current lane).

    initial:  before attempt 1. A proven lesson naming a lane for this situation wins; otherwise the
              candidate needs ROUTE_MIN_N recency-weighted verified trials on this task family, a Wilson lower
              bound >= ROUTE_MIN_LB, and must beat the current lane's rate by ROUTE_MARGIN. Sparse data never routes.
    recovery: after the same failure twice on `current`. Any interchangeable lane with at least one verified
              success on this task family and a better rate than the failing lane is preferred to stopping."""
    try:
        current = (current or "").strip().lower()
        if current not in lanes:
            return None
        cands = [l for l in lanes if l != current and l not in set(avoid)]
        if not cands:
            return None
        hit = _proven_lane_lesson(folder, cands, queue)
        if hit:
            return {"lane": str(hit["prefer_lane"]).lower(), "why": f"proven lesson {hit['id']} (reliability {hit.get('reliability')})",
                    "evidence": {"lesson": hit["id"]}}
        cur = lane_evidence(folder, current, queue)
        best, best_ev = None, None
        for lane in cands:
            ev = lane_evidence(folder, lane, queue)
            if best_ev is None or ev["lb"] > best_ev["lb"]:
                best, best_ev = lane, ev
        if not best_ev:
            return None
        if mode == "recovery":
            if best_ev["raw_ok"] >= 1 and best_ev["rate"] > cur["rate"]:
                return {"lane": best, "why": f"{best_ev['raw_ok']}/{best_ev['raw_n']} verified on {best_ev['key']} vs {cur['raw_ok']}/{cur['raw_n']} on {current}",
                        "evidence": {"candidate": best_ev, "current": cur}}
            return None
        if best_ev["n"] >= ROUTE_MIN_N and best_ev["lb"] >= ROUTE_MIN_LB and best_ev["lb"] >= cur["rate"] + ROUTE_MARGIN:
            return {"lane": best, "why": f"{best_ev['raw_ok']}/{best_ev['raw_n']} verified on {best_ev['key']} (lower bound {best_ev['lb']}) vs rate {cur['rate']} on {current}",
                    "evidence": {"candidate": best_ev, "current": cur}}
        return None
    except Exception:  # noqa: BLE001 - routing advice must never break dispatch
        return None


def _norm_rule(text: str) -> str:
    return " ".join(sorted(set(_sig_tokens(text or ""))))


def _lesson_complete(les: dict) -> int:
    """How usable a lesson row is: a malformed row (blank component/symptom) never supersedes a whole one."""
    return sum(1 for k in ("component", "symptom", "generalized_rule", "applies_to", "working_path") if str(les.get(k) or "").strip())


def consolidate(queue: Path | str | None = None, dry_run: bool = False) -> dict:
    """Keep memory small and non-contradictory: retire lessons whose generalized rule duplicates a better
    one (same normalized rule words and same scope), keeping the newest highest-status one. Retired rows
    stay in the log (append-only) with superseded_by, and lessons() never returns them."""
    out = {"retired": [], "kept": 0}
    try:
        groups: dict = {}
        for les in lessons(queue):
            rule = _norm_rule(les.get("generalized_rule"))
            if not rule:
                continue   # t1809u: no rule, nothing to compare (empty rules all grouped together before)
            key = (rule, str(les.get("applies_to") or ""))
            groups.setdefault(key, []).append(les)
        for key, rows in groups.items():
            if len(rows) < 2:
                out["kept"] += 1
                continue
            rows.sort(key=lambda x: (_lesson_complete(x), _STATUS_WEIGHT.get(str(x.get("status")), 1), reliability(x),
                                     str(x.get("opened_at") or "")), reverse=True)
            keep = rows[0]
            out["kept"] += 1
            for dup in rows[1:]:
                out["retired"].append((dup.get("id"), keep.get("id")))
                if not dry_run:
                    new = dict(dup)
                    new["retired"] = True
                    new["superseded_by"] = keep.get("id")
                    new["retired_reason"] = "consolidated duplicate rule (t1807u)"
                    _readd(new, queue)
        if out["retired"] and not dry_run:
            refresh_lessons_digest(queue)
    except Exception as exc:  # noqa: BLE001
        out["error"] = type(exc).__name__
    return out


# --- learning metrics (behavior 7) ---------------------------------------

def _today() -> str:
    return now_et().strftime("%Y-%m-%d")


def bump_metric(name: str, n: int = 1, *, key: str = "", detail: str = "", queue: Path | str | None = None) -> bool:
    """Increment one learning metric in state/postmortem-hook.json["learning"]. A repeated key is ignored,
    so a sweep that re-sees the same intercepted ask does not inflate the count. Never raises."""
    if name not in METRIC_NAMES or os.environ.get("PM_LEARNING_METRICS") == "0":
        return False
    try:
        path = hook_path(queue)
        if os.environ.get("AQ_TEST_NO_IMSG"):
            # Test sandboxes never write the live metrics (a unit test classifying a sample ask is not learning).
            import pwd
            live = Path(pwd.getpwuid(os.getuid()).pw_dir) / "agent-queue"
            try:
                if path.resolve().is_relative_to(live.resolve()):
                    return False
            except (OSError, ValueError):
                pass
        lock = _lock_file(path)
        try:
            st = _load_hook_state(queue)
            L = st.setdefault("learning", {})
            seen = L.setdefault("seen_keys", {})
            key = f"{name}|{key}" if key else ""
            if key and key in seen:
                return False
            day = _today()
            tot = L.setdefault("totals", {m: 0 for m in METRIC_NAMES})
            tot[name] = int(tot.get(name, 0)) + int(n)
            by_day = L.setdefault("by_day", {})
            d = by_day.setdefault(day, {m: 0 for m in METRIC_NAMES})
            d[name] = int(d.get(name, 0)) + int(n)
            for old in sorted(by_day)[:-30]:
                by_day.pop(old, None)
            if key:
                seen[key] = iso_et()
                if len(seen) > 3000:
                    for k in sorted(seen, key=seen.get)[: len(seen) - 3000]:
                        seen.pop(k, None)
            rec = L.setdefault("recent", [])
            rec.append({"at": iso_et(), "metric": name, "key": key[:120], "detail": str(detail)[:200]})
            del rec[:-40]
            L["updated"] = iso_et()
            tmp = path.with_name(".postmortem-hook.learning.tmp")
            tmp.write_text(json.dumps(st, indent=2) + "\n", encoding="utf-8")
            tmp.replace(path)
            return True
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            lock.close()
    except Exception:  # noqa: BLE001
        return False


def learning_metrics(queue: Path | str | None = None) -> dict:
    L = _load_hook_state(queue).get("learning") or {}
    by_day = L.get("by_day") or {}
    today = by_day.get(_today()) or {m: 0 for m in METRIC_NAMES}
    les = lessons(queue)
    tot = {m: int((L.get("totals") or {}).get(m, 0)) for m in METRIC_NAMES}
    loops = [x for x in les if x.get("loop_key")]
    ls, lf = sum(int(x.get("success_count") or 0) for x in loops), sum(int(x.get("failure_count") or 0) for x in loops)
    A = L.get("approach_stats") or {}
    atv = sorted(a for r in A.values() for a in (r.get("attempts_to_verified") or []))
    mtv = sorted(a for r in A.values() for a in (r.get("minutes_to_verified") or []))
    evald = tot["lessons_applied_succeeded"] + tot["repeat_failures_after_lesson"]
    behavior = {  # t1807u: measure behavior, not the number of lessons saved
        "repeat_failure_rate_after_lesson": round(tot["repeat_failures_after_lesson"] / evald, 3) if evald else None,
        "lesson_applied_success_rate": round(tot["lessons_applied_succeeded"] / evald, 3) if evald else None,
        "autonomous_recovery_success_rate": round(ls / (ls + lf), 3) if (ls + lf) else None,
        "unnecessary_escalations_prevented": tot["prevented_recurrences"],
        "unnecessary_escalations_reached_rodney": tot["unnecessary_escalations"],
        "missed_responsibilities_discovered": tot["missed_discovered"],
        "median_attempts_to_verified": atv[len(atv) // 2] if atv else None,
        "median_minutes_to_verified": mtv[len(mtv) // 2] if mtv else None,
        "identical_retries_blocked": tot["identical_retries_blocked"],
        "strategy_changes": tot["strategy_changes"],
        "learned_initial_routes": tot["learned_routes"],
        "send_records_contradicted_by_gmail": tot["sends_unverified"],
        "learning_gaps_self_detected": tot["learning_gaps_found"],
    }
    return {"totals": tot, "behavior": behavior, "today": today,
            "by_day": by_day, "lessons": len(les),
            "lessons_with_guard_test": sum(1 for x in les if x.get("guard_test")),
            "lessons_reopened": sum(1 for x in les if x.get("status") == "reopened"),
            "recent": (L.get("recent") or [])[-10:], "updated": L.get("updated", "")}


# --- retroactive unblocking (behavior 6) ----------------------------------

_SKIP_HOLD_RE = re.compile(r"no_auto_release|manual-release|do not launch|superseded|cancelled|chief of staff review", re.I)


def _read_head(p: Path, n: int = 2000) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")[:n]
    except OSError:
        return ""


def retro_unblock(queue: Path | str | None = None, lesson_ids=None, dry_run: bool = False, now: datetime | None = None) -> dict:
    """Apply recorded recoveries to work that is blocked right now.

    For each lesson with failure_signature + resume_action, scan open needs-rodney.tsv asks and ready/ and
    held/ HOLD folders. A match (and no exceptions_rx / money / signature / legal / manual-release text)
    is resumed: resolve_ask returns the ask to execution; lift_hold renames ready/<T>/HOLD and appends the
    proven path to TASK.md (held/ folders are only annotated). Each (lesson, target) is applied once."""
    q = queue_root(queue)
    out: dict = {"asks_returned": [], "holds_lifted": [], "candidates": [], "skipped": [], "dry_run": dry_run}
    les = [x for x in lessons(queue) if x.get("failure_signature") and x.get("resume_action")]
    if lesson_ids:
        les = [x for x in les if x.get("id") in set(lesson_ids)]
    les = [x for x in les if x.get("status") != "reopened"]  # a recovery whose fix failed is not reused
    if not les:
        return out
    applied = (_load_hook_state(queue).get("learning") or {}).get("retro_applied") or {}
    new_applied: dict = {}
    stamp = (now or now_et()).strftime("%Y-%m-%d %H:%M ET")

    def _sig_hit(lesson: dict, text: str) -> bool:
        sig = _rx(str(lesson.get("failure_signature") or ""))
        if sig is None or not sig.search(text):
            return False
        exc = _rx(str(lesson.get("exceptions_rx") or ""))
        return not (exc is not None and exc.search(text))

    # a) open Needs Rodney asks that a proven recovery makes unnecessary
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import needs_rodney_guard as nrg
        rows = nrg.read_rows(q)
        changed = False
        for row in rows:
            if not nrg.is_open_status(row.get("status") or ""):
                continue
            text = " ".join(str(row.get(k) or "") for k in ("task", "agent", "question", "context"))
            for lesson in les:
                if lesson.get("resume_action") not in ("resolve_ask", "lift_hold") or not _sig_hit(lesson, text):
                    continue
                if HARD_HUMAN_RE.search(text):
                    out["skipped"].append(f"{row.get('task')}: money/signature/legal stays with Rodney")
                    break
                akey = f"ask:{lesson['id']}:{row.get('task')}:{(row.get('question') or '')[:60]}"
                if akey in applied:
                    break
                out["asks_returned"].append(f"{row.get('task')} via {lesson['id']}")
                if not dry_run:
                    row["status"] = (f"returned to execution {stamp} by lesson {lesson['id']} (t1774u retro): "
                                     f"{str(lesson.get('recovery_method') or lesson.get('working_path'))[:220]}")[:500]
                    changed = True
                    new_applied[akey] = iso_et()
                    bump_metric("unnecessary_escalations", key=akey, detail=f"{row.get('task')} had a proven path", queue=queue)
                    bump_metric("autonomous_recoveries", key=akey, detail=f"ask returned via {lesson['id']}", queue=queue)
                break
        if changed:
            nrg._write_rows(nrg.tsv_path(q), rows)
    except Exception as exc:  # noqa: BLE001
        out["skipped"].append(f"needs-rodney scan error {type(exc).__name__}")

    # b) HOLD folders
    claimed = q / "dispatch" / "claimed"
    for where in ("ready", "held"):
        base = q / where
        if not base.is_dir():
            continue
        for hold in sorted(base.glob("*/HOLD")):
            d = hold.parent
            htext = _read_head(hold, 1500)
            # Match the hold REASON only: a task brief that merely mentions a solved obstacle is not blocked on it.
            text = f"{d.name}\n{htext}"
            for lesson in les:
                if not _sig_hit(lesson, text):
                    continue
                hkey = f"hold:{lesson['id']}:{d.name}"
                if hkey in applied:
                    break
                if _SKIP_HOLD_RE.search(htext) or HARD_HUMAN_RE.search(htext):
                    out["skipped"].append(f"{d.name}: hold text keeps it manual")
                    break
                if (claimed / d.name).exists():
                    out["skipped"].append(f"{d.name}: claimed/running")
                    break
                if where != "ready" or lesson.get("resume_action") != "lift_hold":
                    out["candidates"].append(f"{where}/{d.name} via {lesson['id']}")
                    if not dry_run:
                        with (d / "CHECKPOINT.md").open("a", encoding="utf-8") as fh:
                            fh.write(f"\n{stamp} t1774u retro: lesson {lesson['id']} matches this hold. {lesson_hint(lesson)}\n")
                        new_applied[hkey] = iso_et()
                    break
                out["holds_lifted"].append(f"{d.name} via {lesson['id']}")
                if not dry_run:
                    hold.rename(d / f"HOLD.lifted-t1774u-{lesson['id']}")
                    with (d / "TASK.md").open("a", encoding="utf-8") as fh:
                        fh.write(f"\n\n## Proven path (lesson {lesson['id']}, applied retroactively {stamp}, t1774u)\n"
                                 f"{lesson_hint(lesson)}\n")
                    with (d / "CHECKPOINT.md").open("a", encoding="utf-8") as fh:
                        fh.write(f"\n{stamp} HOLD lifted by postmortem.retro_unblock: lesson {lesson['id']} recovery applies.\n")
                    lane = str(lesson.get("prefer_lane") or "").strip()
                    if lane and (d / "LANE").is_file() and _read_head(d / "LANE").strip() != lane:
                        if not (d / "LANE.original").exists():
                            (d / "LANE.original").write_text(_read_head(d / "LANE"))
                        (d / "LANE").write_text(lane + "\n")
                    new_applied[hkey] = iso_et()
                    bump_metric("autonomous_recoveries", key=hkey, detail=f"{d.name} resumed via {lesson['id']}", queue=queue)
                break
    if new_applied and not dry_run:
        try:
            path = hook_path(queue)
            lock = _lock_file(path)
            try:
                st = _load_hook_state(queue)
                L = st.setdefault("learning", {})
                ra = L.setdefault("retro_applied", {})
                ra.update(new_applied)
                tmp = path.with_name(".postmortem-hook.learning.tmp")
                tmp.write_text(json.dumps(st, indent=2) + "\n", encoding="utf-8")
                tmp.replace(path)
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
                lock.close()
        except Exception:  # noqa: BLE001
            pass
    return out


def digest_lines(queue: Path | str | None = None, limit: int = 12) -> list[str]:
    """Shared-knowledge block for docs/LESSONS_DIGEST.md (read first by Codex, Claude, Gemini, Instinct
    handoffs and Grok specialists through AGENTS.md / CLAUDE.md / GEMINI.md)."""
    les = sorted(lessons(queue), key=lambda x: str(x.get("opened_at") or ""), reverse=True)[:limit]
    out = ["## Decision rules learned (t1774u; code retrieves these before route / escalate / retry / blocker)",
           "Prefer the demonstrated working path. Search more: `tools/postmortem.sh retrieve --action escalate <situation>`."]
    for x in les:
        out.append(f"- {x.get('id')} [{x.get('status')}] RULE: {str(x.get('generalized_rule'))[:220]} | WORKS: "
                   f"{str(x.get('working_path') or '-')[:180]} | NOT WHEN: {str(x.get('exceptions') or '-')[:120]} | "
                   f"TEST: {str(x.get('guard_test') or '-')[:80]}")
    if len(out) == 2:
        out.append("- none recorded yet")
    return out



# --- Recovery-loop learning (Rodney t1795u, Dec 1 2026) -------------------
# Every distinct recovery loop (success or failure) is recorded automatically so future routing
# learns from both working paths and failed dead ends. Merged by loop_key.


def recovery_loop_key(route: str, situation: str = "", component: str = "recovery-loop") -> str:
    """Stable fingerprint for one route + situation, used to update counts instead of duplicating rows."""
    import hashlib
    route_s = _comp_slug(route or "unknown") or "unknown"
    comp_s = _comp_slug(component or "recovery-loop") or "recovery-loop"
    toks = " ".join(sorted(set(_sig_tokens(situation))))
    sit = hashlib.sha1(toks.encode()).hexdigest()[:10] if toks else "generic"
    return f"recovery-loop:{comp_s}:{route_s}:{sit}"


def find_recovery_loop(key: str, queue: Path | str | None = None) -> dict | None:
    for obj in load_latest(queue):
        if str(obj.get("loop_key") or "") == key or str(obj.get("signature") or "") == key:
            return obj
    return None


def refresh_lessons_digest(queue: Path | str | None = None, limit: int = 12) -> Path | None:
    """Refresh the decision-rules block in docs/LESSONS_DIGEST.md from current lessons. Never raises."""
    try:
        q = queue_root(queue)
        path = q / "docs" / "LESSONS_DIGEST.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        block = "\n".join(digest_lines(q, limit=limit)) + "\n"
        header = "## Decision rules learned"
        if path.exists():
            text = path.read_text(encoding="utf-8")
            start = text.find(header)
            if start >= 0:
                rest = text[start + len(header):]
                # Next top-level markdown header after the block, or EOF.
                nxt = re.search(r"\n## (?!Decision rules learned)", rest)
                end = start + len(header) + (nxt.start() if nxt else len(rest))
                # Include from the actual header start (we searched the short prefix).
                # Re-find the full line start.
                line_start = text.rfind("\n", 0, start)
                line_start = 0 if line_start < 0 else line_start + 1
                text = text[:line_start] + block + ("" if text[end:].startswith("\n") else "\n") + text[end:]
            else:
                text = text.rstrip() + "\n\n" + block
            path.write_text(text, encoding="utf-8")
        else:
            path.write_text("# Lessons digest\n\n" + block, encoding="utf-8")
        return path
    except Exception:  # noqa: BLE001 - digest refresh must never break recording
        return None


def record_recovery_loop(
    *,
    route: str,
    outcome: str,
    evidence: str,
    situation: str = "",
    component: str = "recovery-loop",
    tool: str = "",
    agent: str = "",
    browser: str = "",
    queue: Path | str | None = None,
    refresh_digest: bool = True,
    prefer_agent: str = "",
    prefer_lane: str = "",
) -> dict | None:
    """Record one recovery loop (success or failure).

    Deduped/merged by loop_key: a later loop with the same route+situation updates
    success_count / failure_count, last_outcome, evidence and the lesson text on the
    existing id instead of appending a new row. Writes state/postmortems.jsonl and
    refreshes docs/LESSONS_DIGEST.md. Never raises.
    """
    try:
        outcome_raw = str(outcome or "").strip().lower()
        if outcome_raw in {"success", "ok", "passed", "pass", "recovered", "worked"}:
            outcome_raw = "succeeded"
        elif outcome_raw in {"fail", "failure", "error", "blocked"}:
            outcome_raw = "failed"
        if outcome_raw not in LOOP_OUTCOMES:
            return None
        route = str(route or "").strip() or "unknown"
        evidence = str(evidence or "").strip()
        situation = str(situation or "").strip()
        tool = str(tool or "").strip()
        agent = str(agent or "").strip()
        browser = str(browser or "").strip()
        component = str(component or "recovery-loop").strip() or "recovery-loop"
        key = recovery_loop_key(route, situation, component)
        existing = find_recovery_loop(key, queue)
        success_count = int((existing or {}).get("success_count") or 0)
        failure_count = int((existing or {}).get("failure_count") or 0)
        if outcome_raw == "succeeded":
            success_count += 1
        else:
            failure_count += 1
        ev_list = list((existing or {}).get("evidence") or [])
        if evidence and evidence not in ev_list:
            ev_list.append(evidence)
        ev_list = ev_list[-20:]
        attempts = list((existing or {}).get("attempts") or [])
        stamp = iso_et()
        attempts.append(f"{stamp} {outcome_raw} via {route}" + (f" ({evidence})" if evidence else ""))
        attempts = attempts[-30:]
        working_path = str((existing or {}).get("working_path") or "")
        failed_approach = str((existing or {}).get("failed_approach") or "")
        label = route
        if tool:
            label += f" / {tool}"
        if agent:
            label += f" / {agent}"
        if browser:
            label += f" / {browser}"
        if outcome_raw == "succeeded":
            working_path = label + (f" for: {situation[:200]}" if situation else "")
            rule = (
                f"When this situation recurs, use the demonstrated working path ({route}) before trying a new route. "
                "Record every recovery loop, success or failure."
            )
            status = "fixed_pending_soak"
        else:
            failed_approach = f"{label} failed" + (f": {evidence[:300]}" if evidence else "")
            rule = (
                f"A {route} recovery loop failed"
                + (f" ({evidence[:200]})" if evidence else "")
                + ". Do not stop after this one path; run the next distinct recovery loop "
                "(agent browser, regular Chrome, Instinct/Dots, connectors/CLI) and record the outcome."
            )
            status = "open"
        generic = _STOP | {
            "failed", "failure", "ended", "run", "stage", "attempt", "cause", "via", "loop",
            "recovery", "headless", "screen", "cloud", "verify", "result", "blocked", "success",
            "error", "unknown", "none", "task", "ticket",
        }
        sig_toks = [w for w in _sig_tokens(situation) if w not in generic and len(w) >= 4][:6]
        if len(sig_toks) >= 2:
            # Require several distinctive situation tokens (AND via lookaheads), never a loose
            # "foo|failed|run" OR-list that would match unrelated work.
            applies_to = "".join(f"(?=.*\\b{re.escape(w)}\\b)" for w in sig_toks[:4]) + r".+"
        elif sig_toks:
            applies_to = r"\b" + re.escape(sig_toks[0]) + r"\b.*" + re.escape(route)
        else:
            applies_to = r"(?!)"  # too generic to auto-route; still stored for search
        data = {
            "component": component,
            "symptom": f"{route} recovery loop" + (f": {situation[:240]}" if situation else ""),
            "status": status,
            "attempts": attempts,
            "actual": f"last_outcome={outcome_raw}; success_count={success_count}; failure_count={failure_count}",
            "evidence": ev_list,
            "tags": [LOOP_TAG, route, outcome_raw],
            "signature": key,
            "loop_key": key,
            "route": route,
            "tool": tool,
            "agent": agent,
            "browser": browser,
            "last_outcome": outcome_raw,
            "last_evidence": evidence,
            "last_at": stamp,
            "success_count": success_count,
            "failure_count": failure_count,
            "working_path": working_path,
            "failed_approach": failed_approach,
            "recovery_method": working_path or failed_approach,
            "generalized_rule": rule,
            "scope": "Recovery loops across tools, browsers, and agents (t1795u).",
            "exceptions": "Unapproved pay, spend, binding signature, and send stay with Rodney.",
            "applies_to": applies_to,
            "actions": ["route", "retry", "escalate", "blocker"],
            "lesson": rule,
            "source": "record_recovery_loop t1795u",
        }
        if outcome_raw == "succeeded":
            data["prefer_agent"] = prefer_agent or agent or route
            if prefer_lane or browser:
                data["prefer_lane"] = prefer_lane or browser
            data["capability_proven"] = f"{prefer_agent or agent or route}: {situation[:160] or route}"
            data["root_cause"] = "prior route blocked or failed; this path recovered"
            data["fix"] = working_path
        else:
            data["root_cause"] = evidence or f"{route} failed"
            if prefer_agent:
                data["prefer_agent"] = prefer_agent
        if existing:
            data["id"] = existing["id"]
            data["opened_at"] = existing.get("opened_at")
            if existing.get("fixed_at"):
                data["fixed_at"] = existing["fixed_at"]
            if existing.get("soak_until"):
                data["soak_until"] = existing["soak_until"]
            if existing.get("status") == "reopened" and outcome_raw == "succeeded":
                data["why_original_fix_failed"] = evidence or "recovery loop re-tried after reopen"
        obj = add(data, queue=queue, link_similar=False)
        if outcome_raw == "succeeded":
            bump_metric(
                "autonomous_recoveries",
                key=f"recovery:{obj['id']}:{success_count}",
                detail=f"{route} succeeded",
                queue=queue,
            )
        if refresh_digest:
            refresh_lessons_digest(queue)
        return obj
    except Exception:  # noqa: BLE001 - learning must never break the caller
        return None


# --- CLI -----------------------------------------------------------------


def _parse_add(ns: argparse.Namespace) -> dict:
    if ns.json:
        raw = ns.json
        if raw == "-":
            raw = sys.stdin.read()
        elif raw.startswith("@"):
            raw = Path(raw[1:]).read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("JSON must be an object")
        return data
    def _list(val: list[str] | None) -> list[str]:
        out: list[str] = []
        for item in val or []:
            out.extend([p.strip() for p in item.split(",") if p.strip()] if "," in item else [item])
        return out
    return {
        "id": ns.id or "",
        "opened_at": ns.opened_at or "",
        "status": ns.status or "open",
        "component": ns.component or "",
        "symptom": ns.symptom or "",
        "prediction": ns.prediction or "",
        "attempts": ns.attempt or [],
        "actual": ns.actual or "",
        "root_cause": ns.root_cause or "",
        "fix": ns.fix or "",
        "guard_test": ns.guard_test or "",
        "lesson": ns.lesson or "",
        "tags": _list(ns.tag),
        "resolved_at": ns.resolved_at or "",
        "evidence": ns.evidence or [],
        "source": ns.source or "",
    }


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Bottleneck and post-mortem log")
    ap.add_argument("--queue", default=None, help="agent-queue root (default: $AQ_ROOT or ~/agent-queue)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    add_p = sub.add_parser("add", help="append a new entry (or a new version of an id)")
    add_p.add_argument("--json", help="entry as a JSON object, @file, or - for stdin")
    add_p.add_argument("--id")
    add_p.add_argument("--opened-at")
    add_p.add_argument("--status", default="open")
    add_p.add_argument("--component")
    add_p.add_argument("--symptom")
    add_p.add_argument("--prediction")
    add_p.add_argument("--attempt", action="append", default=[], help="repeatable attempt line")
    add_p.add_argument("--actual")
    add_p.add_argument("--root-cause")
    add_p.add_argument("--fix")
    add_p.add_argument("--guard-test")
    add_p.add_argument("--lesson")
    add_p.add_argument("--tag", action="append", default=[])
    add_p.add_argument("--resolved-at")
    add_p.add_argument("--evidence", action="append", default=[])
    add_p.add_argument("--source")

    search_p = sub.add_parser("search", help="grep across fields; prints compact matches")
    search_p.add_argument("terms", nargs="+")

    res_p = sub.add_parser("resolve", help="mark an entry resolved and record fix/guard-test")
    res_p.add_argument("id")
    res_p.add_argument("--fix", default="")
    res_p.add_argument("--guard-test", default="", dest="guard_test")
    res_p.add_argument("--actual", default="")
    res_p.add_argument("--root-cause", default="", dest="root_cause")
    res_p.add_argument("--lesson", default="")
    res_p.add_argument("--why-original-fix-failed", default="", dest="why_original_fix_failed",
                       help="required when the entry was reopened by a recurrence")

    sub.add_parser("soak", help="promote fixed_pending_soak entries whose soak finished and guard test passes")
    sub.add_parser("backfill-signatures", help="append signature/recurrence fields for entries without them")
    sig_p = sub.add_parser("signature", help="print the fingerprint for a component and symptom")
    sig_p.add_argument("component")
    sig_p.add_argument("symptom")

    list_p = sub.add_parser("list", help="list entries")
    list_p.add_argument("--open", action="store_true")

    les_p = sub.add_parser("lessons", help="list lessons (entries with a generalized_rule)")
    les_p.add_argument("--json", action="store_true")
    ret_p = sub.add_parser("retrieve", help="lessons that apply to a situation before acting")
    ret_p.add_argument("--action", default=None, choices=sorted(LESSON_ACTIONS))
    ret_p.add_argument("text", nargs="+")
    retro_p = sub.add_parser("retro", help="apply recorded recoveries to currently blocked/held work")
    retro_p.add_argument("--dry-run", action="store_true")
    retro_p.add_argument("--lesson", action="append", default=[])
    sub.add_parser("metrics", help="learning metrics (repeated mistakes, unnecessary escalations, ...)")
    pre_p = sub.add_parser("preaction", help="retrieve lessons into a ticket folder before launch (Reflexion)")
    pre_p.add_argument("folder")
    con_p = sub.add_parser("consolidate", help="retire duplicate lessons (keeps the best one)")
    con_p.add_argument("--dry-run", action="store_true")
    loop_p = sub.add_parser("record-loop", help="record a recovery loop (success or failure); merges by signature")
    loop_p.add_argument("--route", required=True)
    loop_p.add_argument("--outcome", required=True, help="succeeded or failed")
    loop_p.add_argument("--evidence", default="")
    loop_p.add_argument("--situation", default="")
    loop_p.add_argument("--component", default="recovery-loop")
    loop_p.add_argument("--tool", default="")
    loop_p.add_argument("--agent", default="")
    loop_p.add_argument("--browser", default="")
    loop_p.add_argument("--no-digest", action="store_true")

    obs_p = sub.add_parser("observe", help="scan events.log and auto-append/resolve")
    obs_p.add_argument("--sustain-seconds", type=int, default=None)

    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    ns = ap.parse_args(argv)
    queue = ns.queue
    try:
        if ns.cmd == "add":
            obj = add(_parse_add(ns), queue=queue)
            print(json.dumps(obj, ensure_ascii=False))
            return 0
        if ns.cmd == "search":
            hits = search(ns.terms, queue=queue)
            for obj in hits:
                print(compact(obj))
            return 0 if hits else 1
        if ns.cmd == "resolve":
            obj = resolve(
                ns.id,
                fix=ns.fix,
                guard_test=ns.guard_test,
                actual=ns.actual,
                root_cause=ns.root_cause,
                lesson=ns.lesson,
                queue=queue,
                why_original_fix_failed=ns.why_original_fix_failed,
            )
            print(json.dumps(obj, ensure_ascii=False))
            return 0
        if ns.cmd == "soak":
            print(json.dumps(promote_soaked(queue=queue), ensure_ascii=False))
            return 0
        if ns.cmd == "backfill-signatures":
            print(json.dumps({"backfilled": backfill_signatures(queue=queue)}))
            return 0
        if ns.cmd == "signature":
            print(signature(ns.component, ns.symptom))
            return 0
        if ns.cmd == "list":
            rows = list_open(queue) if ns.open else load_latest(queue)
            for obj in rows:
                print(compact(obj))
            return 0
        if ns.cmd == "lessons":
            rows = lessons(queue)
            for obj in rows:
                print(json.dumps(obj, ensure_ascii=False) if ns.json else
                      f"{obj['id']}\t{obj.get('status')}\t{','.join(obj.get('actions') or [])}\t{obj.get('generalized_rule', '')[:140]}")
            return 0
        if ns.cmd == "retrieve":
            hits = retrieve(" ".join(ns.text), action=ns.action, queue=queue)
            print(json.dumps(hits, ensure_ascii=False, indent=1))
            return 0 if hits else 1
        if ns.cmd == "retro":
            print(json.dumps(retro_unblock(queue, lesson_ids=ns.lesson or None, dry_run=ns.dry_run), ensure_ascii=False, indent=1))
            return 0
        if ns.cmd == "record-loop":
            obj = record_recovery_loop(
                route=ns.route, outcome=ns.outcome, evidence=ns.evidence,
                situation=ns.situation, component=ns.component, tool=ns.tool,
                agent=ns.agent, browser=ns.browser, queue=queue,
                refresh_digest=not ns.no_digest,
            )
            print(json.dumps(obj or {"error": "record_recovery_loop failed"}, ensure_ascii=False))
            return 0 if obj else 1
        if ns.cmd == "preaction":
            print(json.dumps(preaction(ns.folder, queue=queue), ensure_ascii=False, indent=1))
            return 0
        if ns.cmd == "consolidate":
            print(json.dumps(consolidate(queue, dry_run=ns.dry_run), ensure_ascii=False))
            return 0
        if ns.cmd == "metrics":
            print(json.dumps(learning_metrics(queue), ensure_ascii=False, indent=1))
            return 0
        if ns.cmd == "observe":
            result = observe_queue(
                queue=queue,
                sustain_clear_seconds=ns.sustain_seconds,
            )
            print(json.dumps(result, ensure_ascii=False))
            return 0
    except (ValueError, KeyError) as error:
        print(f"postmortem: {error}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
