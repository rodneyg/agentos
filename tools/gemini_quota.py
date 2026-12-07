#!/usr/bin/env python3
"""Gemini/Antigravity quota flag and RESULT fallback (Nov 20 2026 4:46 PM ET).

When agy hits RESOURCE_EXHAUSTED / individual quota, gemini.sh was still
continuing the main run, then exiting under set -e without RESULT.md.
Dispatch recorded status=MISSING and kept launching more gemini jobs.

This module parses the reset time, writes ~/agent-queue/GEMINI_QUOTA.txt,
and lets dispatch skip (or callers write a BLOCKED RESULT) until the reset.

Also enforces the Nov 20 2026 5:54 PM ET hard rules: cap 3 concurrent
LANE=gemini jobs, at least 3 minutes between gemini.sh launches, dedupe
by target (repo+PR, file, source, goal) against ready/, running, and
today's finished tickets, read GEMINI_QUOTA.txt before any new launch,
and never run a per-job sign-in probe or retry loop while blocked.
"""
from __future__ import annotations

import argparse
import json
import os
import datetime as dt
import re
from pathlib import Path

ET = dt.timezone(dt.timedelta(hours=-5))
FLAG_NAME = "GEMINI_QUOTA.txt"
# Match a real Antigravity runner error, not a report that talks about one.
# T-2454 (Nov 20 2026 9:07 PM ET) finished STATUS: SUCCESS, but its gemini.log
# discussed earlier "RESOURCE_EXHAUSTED 429" failures and the loose pattern
# treated that as a live quota hit, blocking the lane until 2:07 AM ET.
QUOTA_RE = re.compile(
    r"AGY_ERROR|"
    r"RESOURCE_EXHAUSTED\s*[:(]|"
    r'"status"\s*:\s*"RESOURCE_EXHAUSTED"|'
    r'(?:error:\s*|"error"\s*:\s*")Individual quota reached|'
    r'"error_code"\s*:\s*429|'
    r"error_code\s*:\s*429",
    re.I,
)
RESET_RE = re.compile(
    r"Resets in\s+(?:(?P<h>\d+)h)?(?:(?P<m>\d+)m)?(?:(?P<s>\d+)s)?",
    re.I,
)
RESET_ET_RE = re.compile(r"^RESET_ET=(.+)$", re.M)


def now_et(now=None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(tz=ET)
    if now.tzinfo is None:
        return now.replace(tzinfo=ET)
    return now.astimezone(ET)


def stamp(now=None) -> str:
    return now_et(now).strftime("%Y-%m-%d %H:%M:%S ET")


def text_hits_quota(text: str) -> bool:
    return bool(text and QUOTA_RE.search(text))


def parse_reset(text: str, now=None) -> dt.datetime | None:
    """Return the ET instant when quota resets, or None if not parseable."""
    now = now_et(now)
    m = RESET_RE.search(text or "")
    if not m:
        return None
    hours = int(m.group("h") or 0)
    minutes = int(m.group("m") or 0)
    seconds = int(m.group("s") or 0)
    if hours == minutes == seconds == 0:
        return None
    return now + dt.timedelta(hours=hours, minutes=minutes, seconds=seconds)


def flag_path(queue: Path) -> Path:
    return Path(queue) / FLAG_NAME


def write_flag(queue: Path, reset_at: dt.datetime, reason: str, source: str = "", now=None) -> Path:
    reset_at = now_et(reset_at)
    body = (
        f"RESET_ET={reset_at.strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"WRITTEN={stamp(now)}\n"
        f"REASON={reason.strip().replace(chr(10), ' ')}\n"
        f"SOURCE={source}\n"
    )
    path = flag_path(queue)
    path.write_text(body, encoding="utf-8")
    return path


def read_reset(queue: Path) -> dt.datetime | None:
    path = flag_path(queue)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    m = RESET_ET_RE.search(text)
    if not m:
        return None
    raw = m.group(1).strip().replace(" ET", "")
    try:
        parsed = dt.datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        try:
            parsed = dt.datetime.strptime(raw, "%Y-%m-%d %H:%M")
        except ValueError:
            return None
    return parsed.replace(tzinfo=ET)


def is_blocked(queue: Path, now=None) -> tuple[bool, dt.datetime | None, str]:
    """True if GEMINI_QUOTA.txt exists and reset is still in the future, or the Antigravity sign-in expired.

    t1909u (Dec 2 2026): state/AGY_AUTH_EXPIRED (sign-in expired since Nov 22) was honored only by gemini.sh,
    capacity_view and morning_report_doc. Every other reader of this function (headless_guard staging,
    overnight_topup coverage, dispatch_pass, capacity_guardian, idle_cause, pipeline_ahead) treated the dead
    lane as live, kept staging gemini tickets and counted them as coverage. One definition here fixes them all."""
    if (Path(queue) / "state" / "AGY_AUTH_EXPIRED").exists():
        return True, None, "Antigravity sign-in expired (state/AGY_AUTH_EXPIRED); needs Rodney to sign in"
    reset_at = read_reset(queue)
    if reset_at is None:
        return False, None, ""
    now = now_et(now)
    if now < reset_at:
        return True, reset_at, f"gemini quota exhausted until {reset_at.strftime('%Y-%m-%d %H:%M:%S ET')}"
    return False, reset_at, "quota reset passed"


def write_blocked_result(task_dir: Path, reason: str, reset_at: dt.datetime | None = None) -> Path:
    """Write RESULT.md only if missing. Status BLOCKED so dispatch can verify the fail-closed path."""
    dest = Path(task_dir) / "RESULT.md"
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    reset_line = ""
    if reset_at is not None:
        reset_line = f" Retry after {now_et(reset_at).strftime('%Y-%m-%d %H:%M:%S ET')}."
    dest.write_text(
        "STATUS: BLOCKED\n\n"
        f"{reason.strip()}{reset_line}\n\n"
        "## How we verified\n"
        "- Wrapper read GEMINI_QUOTA.txt and/or gemini.log for RESOURCE_EXHAUSTED or a missing RESULT.md\n"
        "- A GEMINI_QUOTA.txt flag is written at the queue root so dispatch will not launch more gemini jobs until reset\n",
        encoding="utf-8",
    )
    return dest


def write_failed_result(task_dir: Path, reason: str) -> Path:
    dest = Path(task_dir) / "RESULT.md"
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    dest.write_text(
        "STATUS: FAILED\n\n"
        f"{reason.strip()}\n\n"
        "## How we verified\n"
        "- Wrapper checked RESULT.md after the main run and any continuation pass\n"
        "- RESULT.md was still missing, so the wrapper wrote this status before exit\n",
        encoding="utf-8",
    )
    return dest



def _notify_quota(queue: Path, reset_at: dt.datetime, reason: str, source: str = "", now=None) -> None:
    """Refresh ALERT-GEMINI-QUOTA so a new exhaustion is not left on a stale flag.

    iMessage is skipped when GEMINI_LANE_TEST or HG_SELFTEST is set, so unit tests
    never text Rodney. In production, raise_alert still writes the flag during
    overnight quiet hours and skips the iMessage until morning.
    """
    if os.environ.get("GEMINI_LANE_TEST") or os.environ.get("HG_SELFTEST") == "1":
        # Tests still get a flag file they can assert on, without iMessage.
        try:
            import raise_alert
            reset = now_et(reset_at).strftime("%Y-%m-%d %H:%M:%S ET")
            raise_alert.raise_alert(
                Path(queue),
                "GEMINI-QUOTA",
                f"{reason} Exhausted until {reset}. Source: {source}",
                send_imsg=False,
                now=now,
            )
        except Exception:
            return
        return
    try:
        import raise_alert
        reset = now_et(reset_at).strftime("%Y-%m-%d %H:%M:%S ET")
        raise_alert.raise_alert(
            Path(queue),
            "GEMINI-QUOTA",
            f"{reason} Exhausted until {reset}. Source: {source}",
            send_imsg=True,
            now=now,
        )
    except Exception:
        return


def record_from_logs(queue: Path, task_dir: Path, logs: list[Path], now=None) -> tuple[bool, dt.datetime | None]:
    """If any log hits quota, write the flag (and a BLOCKED RESULT if needed). Returns (hit, reset_at)."""
    now = now_et(now)
    chunks = []
    used = None
    for path in logs:
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if text_hits_quota(text):
            chunks.append(text)
            used = path
    if not chunks:
        return False, None
    blob = "\n".join(chunks)
    reset_at = parse_reset(blob, now=now) or (now + dt.timedelta(hours=5))
    reason = "Antigravity CLI individual quota reached (RESOURCE_EXHAUSTED 429)."
    write_flag(queue, reset_at, reason, source=str(used or ""), now=now)
    write_blocked_result(task_dir, reason, reset_at=reset_at)
    _notify_quota(queue, reset_at, reason, source=str(used or ""), now=now)
    return True, reset_at



# ---------------------------------------------------------------------------
# Cap, spacing, dedupe, preflight (Rodney, Nov 20 2026 5:54 PM ET)
# ---------------------------------------------------------------------------
GEMINI_CAP_DEFAULT = 3
MIN_LAUNCH_GAP_SEC = 180
LAST_LAUNCH_REL = "dispatch/gemini-last-launch"
DATE_SUFFIX_RE = re.compile(r"-\d{4}-\d{4}$")
PR_RE = re.compile(r"(?:pr[#\s-]*|#)(\d{1,4})\b", re.I)
ISSUE_RE = re.compile(r"(?:issue[#\s-]*|#)(\d{2,4})\b", re.I)
SLUG_RE = re.compile(r"[^a-z0-9]+")
ID_RE = re.compile(r"^(T-\d+|OS-\d+)(?:-|$)")


def read_cap(queue: Path) -> int:
    path = Path(queue) / "GEMINI_CAP"
    try:
        digits = "".join(ch for ch in path.read_text().splitlines()[0] if ch.isdigit())
        return int(digits) if digits else GEMINI_CAP_DEFAULT
    except (OSError, IndexError, ValueError):
        return GEMINI_CAP_DEFAULT


def last_launch_path(queue: Path) -> Path:
    return Path(queue) / LAST_LAUNCH_REL


def last_launch_at(queue: Path) -> dt.datetime | None:
    path = last_launch_path(queue)
    try:
        raw = path.read_text(encoding="utf-8").splitlines()[0].strip()
    except (OSError, IndexError):
        return None
    raw = raw.replace(" ET", "")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%s"):
        try:
            if fmt == "%s":
                return dt.datetime.fromtimestamp(float(raw), tz=ET)
            return dt.datetime.strptime(raw, fmt).replace(tzinfo=ET)
        except ValueError:
            continue
    return None


def record_launch(queue: Path, now=None) -> Path:
    when = now_et(now)
    path = last_launch_path(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{when.strftime('%Y-%m-%d %H:%M:%S')} ET\n", encoding="utf-8")
    return path


def spacing_ok(queue: Path, now=None, gap_sec: int = MIN_LAUNCH_GAP_SEC) -> tuple[bool, str]:
    when = now_et(now)
    last = last_launch_at(queue)
    if last is None:
        return True, ""
    elapsed = (when - last).total_seconds()
    if elapsed >= gap_sec:
        return True, ""
    wait = int(gap_sec - elapsed)
    return False, f"gemini launch spacing: last launch {int(elapsed)}s ago, need {gap_sec}s ({wait}s left)"


def _slug(text: str) -> str:
    return SLUG_RE.sub("-", (text or "").lower()).strip("-")


def _base_slug(slug: str) -> str:
    return DATE_SUFFIX_RE.sub("", _slug(slug) or "")


def target_keys(repo: str = "", title: str = "", slug: str = "", keys=None, path: str = "") -> set[str]:
    """Comparable target strings. A match on any key is a duplicate."""
    out: set[str] = set()
    base = _base_slug(slug or title)
    if base:
        out.add(f"slug:{base}")
    repo_n = (repo or "").lower().strip().rstrip("/")
    if "github.com/" in repo_n:
        m = re.search(r"github\.com/([^/]+/[^/]+)", repo_n)
        if m:
            repo_n = m.group(1)
    repo_n = repo_n.replace(".git", "")
    blob = f"{title} {slug}"
    pr = PR_RE.search(blob)
    issue = ISSUE_RE.search(blob)
    if repo_n and pr:
        out.add(f"pr:{repo_n}:{pr.group(1)}")
    if repo_n and issue:
        out.add(f"issue:{repo_n}:{issue.group(1)}")
    if path:
        out.add(f"file:{Path(path).as_posix().lower()}")
    for k in keys or []:
        if k:
            out.add(f"key:{_base_slug(str(k))}")
    goal = re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()
    if goal:
        out.add(f"goal:{goal[:80]}")
    return {k for k in out if k}


def _read(path: Path, limit: int = 4000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:limit]
    except OSError:
        return ""


def target_keys_from_folder(folder: Path) -> set[str]:
    folder = Path(folder)
    name = folder.name
    slug = name
    if ID_RE.match(name):
        slug = name.split("-", 2)[-1] if name.count("-") >= 2 else name
    title = ""
    task = _read(folder / "TASK.md", 1500)
    m = re.search(r"^#\s+(.+)$", task, re.M)
    if m:
        title = m.group(1).strip()
        title = re.sub(r"^T-\d+\s+", "", title)
    # Nov 30 2026: an empty REPO/TARGET file (a worker truncated it) crashed headless_guard with IndexError.
    repo = (_read(folder / "REPO", 200).splitlines() or [""])[0].strip() if (folder / "REPO").is_file() else ""
    keys = []
    if (folder / "KEYS").is_file():
        keys = [ln.strip() for ln in _read(folder / "KEYS", 500).splitlines() if ln.strip()]
    path = ""
    if (folder / "TARGET").is_file():
        path = (_read(folder / "TARGET", 200).splitlines() or [""])[0].strip()
    return target_keys(repo=repo, title=title, slug=slug, keys=keys, path=path)


def target_keys_from_spec(spec: dict) -> set[str]:
    return target_keys(
        repo=spec.get("repo") or "",
        title=spec.get("title") or "",
        slug=spec.get("slug") or "",
        keys=spec.get("keys") or [],
        path=spec.get("path") or spec.get("file") or "",
    )


def _pid_alive(pid_text: str) -> bool:
    try:
        pid = int(str(pid_text).strip())
    except (TypeError, ValueError):
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _iter_existing_tickets(queue: Path, now=None, include_next: bool = True, home: Path | None = None):
    """Yield (where, folder) for ready, running, today's finished, and optionally next-queue."""
    queue = Path(queue)
    home = Path(home) if home else Path.home()
    when = now_et(now)
    today = when.date()
    seen: set[str] = set()

    def take(where: str, folder: Path):
        try:
            key = str(folder.resolve())
        except OSError:
            key = str(folder)
        if key in seen or not folder.is_dir():
            return
        seen.add(key)
        yield where, folder

    for sub in ("ready",):
        root = queue / sub
        if root.is_dir():
            for folder in root.iterdir():
                if folder.is_dir() and ID_RE.match(folder.name):
                    yield from take(f"ready/{folder.name}", folder)
    if include_next:
        root = queue / "next-queue"
        if root.is_dir():
            for folder in root.iterdir():
                if folder.is_dir() and ID_RE.match(folder.name):
                    yield from take(f"next-queue/{folder.name}", folder)
    # Running gemini pids
    gem = queue / "gemini"
    if gem.is_dir():
        for pidf in gem.glob("*.pid"):
            try:
                if not _pid_alive(pidf.read_text()):
                    continue
            except OSError:
                continue
            name = pidf.name[:-4]  # strip .pid; may be T-123-slug
            for cand in (home / name, queue / "ready" / name, Path(f"/tmp/{name}")):
                if cand.is_dir():
                    yield from take(f"running/{name}", cand)
                    break
            else:
                # Synthesize a stub folder-less target from the pid name
                yield from take(f"running/{name}", pidf)
    # Today's finished tickets
    roots = [queue / "completed", queue / "superseded", home]
    for root in roots:
        if not root.is_dir():
            continue
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for folder in entries:
            if not folder.is_dir() or not ID_RE.match(folder.name):
                continue
            res = folder / "RESULT.md"
            if not res.is_file():
                continue
            try:
                mtime = dt.datetime.fromtimestamp(res.stat().st_mtime, tz=ET)
            except OSError:
                continue
            if mtime.date() == today:
                yield from take(f"finished/{folder.name}", folder)


def _id_num(name: str) -> int | None:
    m = re.match(r"^T-(\d+)", name or "")
    return int(m.group(1)) if m else None


def existing_target_index(queue: Path, now=None, include_next: bool = True, ignore: Path | None = None,
                          home: Path | None = None, yield_to_id: int | None = None) -> dict[str, str]:
    """Map each target key to the first ticket where it was seen.

    yield_to_id (fault test gemini-dup-deadlock, Nov 20 2026): waiting ready/next-queue peers
    with a higher task id than the ticket being checked are ignored, so among queued
    duplicates the oldest runs. Before, every queued copy saw the others and none launched.
    """
    index: dict[str, str] = {}
    ignore_res = None
    if ignore is not None:
        try:
            ignore_res = Path(ignore).resolve()
        except OSError:
            ignore_res = Path(ignore)
    for where, folder in _iter_existing_tickets(queue, now=now, include_next=include_next, home=home):
        try:
            if ignore_res is not None and folder.exists() and folder.resolve() == ignore_res:
                continue
        except OSError:
            pass
        if yield_to_id is not None and where.startswith(("ready/", "next-queue/")):
            other = _id_num(folder.name)
            if other is not None and other > yield_to_id:
                continue
        if folder.suffix == ".pid" or folder.name.endswith(".pid"):
            name = folder.name[: -4] if folder.name.endswith(".pid") else folder.name
            keys = target_keys(slug=name, title=name)
        else:
            keys = target_keys_from_folder(folder)
        for key in keys:
            index.setdefault(key, where)
    return index


def is_duplicate(queue: Path, folder: Path | None = None, spec: dict | None = None,
                 now=None, include_next: bool = True, home: Path | None = None) -> tuple[bool, str]:
    keys = set()
    ignore = None
    if folder is not None:
        keys |= target_keys_from_folder(folder)
        ignore = Path(folder)
    if spec is not None:
        keys |= target_keys_from_spec(spec)
    if not keys:
        return False, ""
    index = existing_target_index(queue, now=now, include_next=include_next, ignore=ignore, home=home,
                                  yield_to_id=_id_num(Path(folder).name) if folder is not None else None)
    hits = [f"{k} in {index[k]}" for k in sorted(keys) if k in index]
    if hits:
        return True, "duplicate gemini target: " + "; ".join(hits[:4])
    return False, ""


def winner_already_ran(why: str) -> bool:
    """True when a duplicate hit is a running or finished ticket, not just a queued peer."""
    return " in running/" in (why or "") or " in finished/" in (why or "")


def drop_ticket(queue: Path, folder: Path, why: str, log=None) -> Path | None:
    """Move a queued duplicate to superseded/ and write DROPPED.md with the reason."""
    folder = Path(folder)
    if not folder.is_dir():
        return None
    dest_root = Path(queue) / "superseded"
    dest_root.mkdir(parents=True, exist_ok=True)
    dest = dest_root / folder.name
    if dest.exists():
        dest = dest_root / (folder.name + ".dropped-" + dt.datetime.now().strftime("%H%M%S"))
    reason = (
        f"Dropped: {why}. The oldest same-goal Gemini ticket already ran; "
        "this queued copy will not launch.\n"
    )
    try:
        (folder / "DROPPED.md").write_text(reason, encoding="utf-8")
        folder.rename(dest)
    except OSError:
        return None
    if log:
        key = folder.name
        m = re.match(r"(T-\d+)", key)
        log(m.group(1) if m else key, "dispatch-gemini-dropped", reason.strip())
    return dest


def drop_queued_duplicates(queue: Path, winner: Path, log=None, home: Path | None = None) -> list[Path]:
    """After the oldest same-goal ticket starts, drop other queued copies (ready and next-queue)."""
    winner = Path(winner)
    keys = target_keys_from_folder(winner)
    if not keys:
        return []
    dropped: list[Path] = []
    try:
        winner_res = winner.resolve()
    except OSError:
        winner_res = winner
    for root, label in ((Path(queue) / "ready", "ready"), (Path(queue) / "next-queue", "next-queue")):
        if not root.is_dir():
            continue
        for folder in list(root.iterdir()):
            if not folder.is_dir() or folder.name == "dropped" or not ID_RE.match(folder.name):
                continue
            try:
                if folder.resolve() == winner_res:
                    continue
            except OSError:
                continue
            other = target_keys_from_folder(folder)
            if not (keys & other):
                continue
            why = (f"duplicate gemini target: {sorted(keys & other)[0]} in running/{winner.name}")
            dest = drop_ticket(queue, folder, why, log=log)
            if dest is not None:
                dropped.append(dest)
    return dropped


def preflight(queue: Path, task_dir: Path | None = None, now=None,
              live: int | None = None, check_spacing: bool = False,
              check_dup: bool = False) -> dict:
    """Return whether a new Gemini launch may start. Never calls agy."""
    queue = Path(queue)
    blocked, reset_at, reason = is_blocked(queue, now=now)
    if blocked:
        if task_dir:
            write_blocked_result(Path(task_dir), reason, reset_at=reset_at)
        return {"ok": False, "code": 6, "reason": reason, "kind": "quota", "reset_at": reset_at}
    cap = read_cap(queue)
    if live is not None and live >= cap:
        return {"ok": False, "code": 7, "reason": f"gemini cap {cap} already live ({live})", "kind": "cap"}
    if check_spacing:
        ok, why = spacing_ok(queue, now=now)
        if not ok:
            return {"ok": False, "code": 8, "reason": why, "kind": "spacing"}
    if check_dup and (task_dir or False):
        dup, why = is_duplicate(queue, folder=Path(task_dir) if task_dir else None, now=now)
        if dup:
            return {"ok": False, "code": 9, "reason": why, "kind": "duplicate"}
    return {"ok": True, "code": 0, "reason": "clear", "kind": "", "cap": cap}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", required=True)
    ap.add_argument("--task", default="")
    ap.add_argument("--check-logs", nargs="*", default=[])
    ap.add_argument("--blocked", action="store_true", help="exit 0 if blocked, 1 otherwise; print reason")
    ap.add_argument("--write-failed", default="", help="write STATUS: FAILED RESULT.md if missing")
    ap.add_argument("--write-blocked", default="", help="write STATUS: BLOCKED RESULT.md if missing")
    ap.add_argument("--preflight", action="store_true",
                    help="exit 0 if a Gemini launch may start; 6 if quota-blocked. Never calls agy.")
    ap.add_argument("--record-launch", action="store_true", help="write dispatch/gemini-last-launch")
    args = ap.parse_args(argv)
    queue = Path(args.queue)
    if args.preflight:
        task = Path(args.task) if args.task else None
        result = preflight(queue, task_dir=task)
        print(result.get("reason") or "clear")
        return 0 if result.get("ok") else int(result.get("code") or 6)
    if args.record_launch:
        path = record_launch(queue)
        print(str(path))
        return 0
    if args.blocked:
        blocked, reset_at, reason = is_blocked(queue)
        print(reason or "gemini quota not blocked")
        return 0 if blocked else 1
    if args.write_failed:
        if not args.task:
            print("need --task", file=__import__("sys").stderr)
            return 2
        write_failed_result(Path(args.task), args.write_failed)
        print("wrote FAILED RESULT")
        return 0
    if args.write_blocked:
        if not args.task:
            print("need --task", file=__import__("sys").stderr)
            return 2
        reset_at = read_reset(queue)
        write_blocked_result(Path(args.task), args.write_blocked, reset_at=reset_at)
        print("wrote BLOCKED RESULT")
        return 0
    if args.check_logs:
        task = Path(args.task) if args.task else queue
        hit, reset_at = record_from_logs(queue, task, [Path(p) for p in args.check_logs])
        if hit:
            print(f"quota hit until {reset_at.strftime('%Y-%m-%d %H:%M:%S ET') if reset_at else '?'}")
            return 0
        print("no quota hit")
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
