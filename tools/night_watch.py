#!/usr/bin/env python3
"""Overnight watcher for the Nov 25 to 26 2026 unattended night (Rodney pt1402u, 8:58 PM ET; t1405u 9:02 PM ET).

Lightweight: reads what the Mini already records and reuses existing tools for fixes. Not a new manager.
Every 30 minutes (launchd com.exampleowner.agentqueue.night-watch) `check`:
  1. disk_free          free space stays >= 50 GiB             fix: disk_hygiene.py sweep + retention (flocked)
  2. codex_lockout      quota hold clears or work is rerouted  fix: stale hold (provider says not limited, seen on
                                                                two checks >= 25 min apart) -> probe mode via
                                                                codex_quota.write_flag (one probe; clean finish clears)
  3. verifier_running   no FAIL/MISSING/EMPTY stamp while that folder's runner is still alive   (detect + PM)
  4. stale_supply       capacity_guardian eligible supply holds no stale/parked/already-run folders (detect + PM)
  5. refill_empty       no capacity-refill-empty while lanes idle   fix: econ_supply.py (zero model, never sends)
  6. pr_finished        no non-draft green CLEAN PR left > 60 min (Phantom Audio Lab and Safe excluded) (detect + PM)
  7. waiting_on_rodney  state/waiting_on_rodney.json <= 60 min old   fix: refresh_waiting_on_rodney.py
  8. duplicate_external no duplicate sends; no non-reply tool send inside the Thanksgiving blackout (detect + PM)
  plus guards: browser_single (<= 1 live browser/screen runner), econ_flowing (economic attempts in the last hour,
  fix econ_supply.py), meeting pause (fixes that start work are skipped while MEETING_PAUSE/PAUSED exist).
Each check appends one JSON line to state/night_watch_2026-11-25.jsonl, rewrites the morning report, and opens or
reopens one post-mortem per failure class per night (search first via postmortem.similar_exists, then add).

Economic pathway maturity (t1405u): for jobs, consulting/contracts, independent buyers and content, each of the six
steps (discover, qualify, execute, verify, follow through, learn) is scored from verified attempts only
(dispatch/attempts.tsv verify_result PASS with non-empty evidence). Levels are labels, never percentages:
  0 not shown, 1 shown once, 2 repeated (>= 3 verified across >= 2 hours), 3 consistent (>= 3 distinct hours and
  >= 80% of that step's attempts verified). A stored rating (state/pathway_maturity.json) rises only at the final
  morning run, only to "consistent", and only when the prior-24h baseline was below it. Never lowered automatically.

Never sends, applies, posts, buys, merges or touches Chrome. GitHub reads only (gh search/view).
  night_watch.py check [--no-fix] [--queue Q]
  night_watch.py report [--final]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

NIGHT = "2026-11-25"
NIGHT_START = dt.datetime(2026, 11, 25, 21, 0, tzinfo=ET)
NIGHT_END = dt.datetime(2026, 11, 26, 7, 0, tzinfo=ET)
BASE_START = NIGHT_START - dt.timedelta(hours=24)
DISK_TARGET_GIB = 50.0
BLACKOUT_START = dt.datetime(2026, 11, 26, 0, 0, tzinfo=ET)
BLACKOUT_END = dt.datetime(2026, 11, 30, 9, 0, tzinfo=ET)
PR_EXCLUDE = {"rodneyg/phantom-audio-lab", "rodneyg/safe"}
PR_IDLE_MIN = 60
WAITING_MAX_MIN = 60
CODEX_GRACE_MIN = 25
PY = "/usr/bin/python3"
PATHWAYS = ("jobs", "consulting", "buyers", "content")
STEPS = ("discover", "qualify", "execute", "verify", "follow_through", "learn")
LEVEL_LABEL = {0: "not shown", 1: "shown once", 2: "repeated", 3: "consistent"}
CLASSES = ("disk_free", "codex_lockout", "verifier_running", "stale_supply", "refill_empty",
           "pr_finished", "waiting_on_rodney", "duplicate_external", "browser_single", "econ_flowing",
           "claude_double_launch")
PM_COMPONENT = {
    "disk_free": "night-watch disk free under 50 GiB target",
    "codex_lockout": "night-watch codex quota lockout not cleared",
    "verifier_running": "night-watch verifier stamped a running job",
    "stale_supply": "night-watch stale or parked work counted as supply",
    "refill_empty": "night-watch refill came back empty with idle lanes",
    "pr_finished": "night-watch finished PR left unmerged",
    "waiting_on_rodney": "night-watch waiting-on-Rodney list stale",
    "duplicate_external": "night-watch duplicate or blackout external action",
    "browser_single": "night-watch more than one browser task at once",
    "econ_flowing": "night-watch no economic work in the last hour",
    "claude_double_launch": "claude-lane",
}


def now_et() -> dt.datetime:
    return dt.datetime.now(ET)


def qroot(q=None) -> Path:
    return Path(q or os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")


def log_path(q: Path) -> Path:
    return q / "state" / f"night_watch_{NIGHT}.jsonl"


def report_dir(q: Path) -> Path:
    return q / "reports" / f"night-{NIGHT}"


def parse_ts(raw: str):
    raw = (raw or "").strip()
    if not raw:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S ET", "%Y-%m-%d %H:%M ET", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return dt.datetime.strptime(raw, fmt).replace(tzinfo=ET)
        except ValueError:
            pass
    try:
        d = dt.datetime.fromisoformat(raw)
        return d.astimezone(ET) if d.tzinfo else d.replace(tzinfo=ET)
    except ValueError:
        return None


def read_events(q: Path, since: dt.datetime, tags=None) -> list:
    out = []
    path = q / "events.log"
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            fh.seek(max(0, size - 60_000_000))
            data = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return out
    for line in data.splitlines():
        parts = line.split("\t", 3)
        if len(parts) < 3:
            continue
        if tags and parts[2] not in tags:
            continue
        when = parse_ts(parts[0])
        if when and when >= since:
            out.append((when, parts[1], parts[2], parts[3] if len(parts) > 3 else ""))
    return out


def run(cmd, timeout=600, cwd=None, full=False) -> tuple:
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout if full else (p.stdout + p.stderr)[-1500:])
    except (OSError, subprocess.SubprocessError) as e:
        return 99, f"{type(e).__name__}: {e}"


def paused(q: Path) -> str:
    for name in ("MEETING_PAUSE", "PAUSED"):
        if (q / name).exists():
            return name
    return ""


def prior_checks(q: Path) -> list:
    out = []
    try:
        for line in log_path(q).read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    except OSError:
        pass
    return out


# ---------------------------------------------------------------- checks
def check_disk(q: Path, fix: bool, ctx: dict) -> dict:
    free = shutil.disk_usage(str(Path.home())).free / 2**30
    r = {"ok": free >= DISK_TARGET_GIB, "free_gib": round(free, 2), "target_gib": DISK_TARGET_GIB}
    if not r["ok"] and fix:
        rc1, o1 = run([PY, str(q / "tools/disk_hygiene.py"), "sweep"], timeout=900)
        rc2, o2 = run([PY, str(q / "tools/disk_hygiene.py"), "retention"], timeout=600)
        after = shutil.disk_usage(str(Path.home())).free / 2**30
        r["fix"] = {"action": "disk_hygiene sweep+retention", "rc": [rc1, rc2], "free_after_gib": round(after, 2)}
        r["healed"] = after >= DISK_TARGET_GIB
    return r


def check_codex(q: Path, fix: bool, ctx: dict) -> dict:
    import codex_quota as cq
    blocked, reset_at, why = cq.is_blocked(q)
    held = read_events(q, ctx["now"] - dt.timedelta(minutes=35), {"dispatch-codex-quota-deferred"})
    reroutes = read_events(q, NIGHT_START, {"dispatch-gemini-rerouted", "codex-quota-cleared", "dispatch-codex-rerouted"})
    real = None
    try:
        real = cq.real_rate_limits()
    except Exception:  # noqa: BLE001
        real = None
    used = None
    reached = None
    if real:
        used = (real.get("primary") or {}).get("used_percent")
        reached = real.get("rate_limit_reached_type")
    flag = q / "CODEX_QUOTA.txt"
    seen = (real or {}).get("_seen_mtime") or 0
    stale = bool(blocked and real and not reached and used is not None and used < 90
                 and flag.exists() and seen > flag.stat().st_mtime)
    r = {"blocked": blocked, "reset_at": reset_at.strftime("%Y-%m-%d %H:%M ET") if reset_at else None,
         "provider_used_percent": used, "provider_reached": reached, "stale_hold": stale,
         "held_tasks_last_event": held[-1][3][:120] if held else "", "reroute_or_clear_events": len(reroutes)}
    r["ok"] = not blocked
    if stale:
        earlier = [c for c in ctx["prior"] if (c.get("checks", {}).get("codex_lockout") or {}).get("stale_hold")]
        first = parse_ts(earlier[0]["at"]) if earlier else None
        r["stale_since"] = earlier[0]["at"] if earlier else ctx["now"].strftime("%Y-%m-%d %H:%M:%S ET")
        if fix and first and (ctx["now"] - first).total_seconds() >= CODEX_GRACE_MIN * 60 and not paused(q):
            cq.write_flag(q, ctx["now"] - dt.timedelta(minutes=1),
                          f"night_watch: provider reports {used}% used and not limited (plan upgraded t1398u); probe mode",
                          source="tools/night_watch.py")
            allow, why2 = cq.launch_allowance(q, now=ctx["now"])
            r["fix"] = {"action": "codex_quota.write_flag probe mode", "launch_allowance": [allow, why2]}
            r["healed"] = allow == 1
        elif fix:
            r["fix"] = {"action": "wait", "why": "grace: stale hold must be seen on two checks 25+ min apart (COS-122 may be releasing it)"}
    if blocked and reroutes:
        r["rerouted"] = True
    return r


def live_runners() -> list:
    rc, out = 0, ""
    try:
        out = subprocess.run(["/bin/ps", "-axo", "pid=,lstart=,command="], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in out.splitlines():
        m = re.match(r"\s*(\d+)\s+(\w{3} \w{3}\s+\d+ \d\d:\d\d:\d\d \d{4})\s+(.*)$", line)
        if not m:
            continue
        cmd = m.group(3)
        mm = re.search(r"agent-queue/(claude|headless|screen|browser|browser-parallel|cloud|gemini|handoff_runner|handoff)\.sh\s+(\S+)", cmd)
        if not mm:
            continue
        try:
            start = dt.datetime.strptime(re.sub(r"\s+", " ", m.group(2)), "%a %b %d %H:%M:%S %Y").replace(tzinfo=ET)
        except ValueError:
            continue
        rows.append({"pid": int(m.group(1)), "runner": mm.group(1), "folder": mm.group(2).rstrip("/"), "start": start})
    return rows


def read_attempts(q: Path, since: dt.datetime, until=None) -> list:
    rows = []
    try:
        lines = (q / "dispatch" / "attempts.tsv").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return rows
    if not lines:
        return rows
    hdr = lines[0].split("\t")
    for line in lines[1:]:
        parts = line.split("\t")
        if len(parts) < len(hdr) - 1:
            continue
        d = dict(zip(hdr, parts))
        when = parse_ts(d.get("recorded") or d.get("finished") or "")
        if not when or when < since or (until and when >= until):
            continue
        d["_when"] = when
        rows.append(d)
    return rows


def check_verifier(q: Path, fix: bool, ctx: dict) -> dict:
    since = max(NIGHT_START - dt.timedelta(minutes=30), ctx["now"] - dt.timedelta(minutes=45))
    bad = [a for a in read_attempts(q, since) if a.get("verify_result") in ("FAIL", "MISSING", "EMPTY")]
    hits = []
    for a in bad:
        folder = (a.get("folder") or "").rstrip("/")
        for r in ctx["runners"]:
            if folder and r["folder"] == folder and r["start"] < a["_when"] - dt.timedelta(seconds=5):
                hits.append({"key": a.get("key"), "stamped": a["_when"].strftime("%H:%M:%S"),
                             "verdict": a.get("verify_result"), "runner_pid": r["pid"],
                             "runner_started": r["start"].strftime("%H:%M:%S")})
    return {"ok": not hits, "failed_stamps_checked": len(bad), "stamped_while_running": hits[:20]}


STALE_MARKERS = ("PARKED", "HELD", "SUPERSEDED", "STALE", "RESULT.cloud.md", "VERIFIED.md", "INFRA_FAIL")


def check_supply(q: Path, fix: bool, ctx: dict) -> dict:
    try:
        import capacity_guardian as cg
        elig = cg._eligible_ready(q)
    except Exception as e:  # noqa: BLE001
        return {"ok": None, "error": f"{type(e).__name__}: {e}"}
    stale = []
    cutoff = ctx["now"].timestamp() - 72 * 3600
    for f in elig:
        why = [m for m in STALE_MARKERS if (f / m).exists()]
        try:
            if (f / "TASK.md").stat().st_mtime < cutoff:
                why.append("task-older-than-72h")
        except OSError:
            why.append("no-TASK.md")
        if any((f / n).is_file() and (f / n).stat().st_size > 0 for n in ("nohup-screen.out", "screen.log", "codex.log")):
            why.append("already-ran")
        if why and not (f.is_dir() and (q / "ready" / f.name).is_dir()):
            continue  # claimed or moved while we scanned (first check 21:11 false positive, PM-097)
        if why:
            stale.append({"folder": f.name, "why": why})
    return {"ok": not stale, "eligible_supply": len(elig), "stale_or_parked_counted": len(stale), "examples": stale[:8]}


def check_refill(q: Path, fix: bool, ctx: dict) -> dict:
    since = ctx["last_at"] or (ctx["now"] - dt.timedelta(minutes=30))
    empties = read_events(q, since, {"capacity-refill-empty", "cloud-fill-empty"})
    refilled = read_events(q, since, {"capacity-refilled", "overnight-topup-promoted", "dispatch-promoted", "claude-feed"})
    ticks = read_events(q, since, {"capacity-tick"})
    idle = [t for t in ticks if re.search(r"idle_long=(?!none|-)\S+", t[3])]
    hard_empty = bool(empties) and not refilled
    r = {"ok": not hard_empty, "empty_events": len(empties), "refill_events": len(refilled),
         "idle_ticks": len(idle), "window_since": since.strftime("%H:%M:%S")}
    if hard_empty and fix and not paused(q):
        rc, out = run([PY, str(q / "tools/econ_supply.py"), "--queue", str(q)], timeout=600)
        r["fix"] = {"action": "econ_supply.py rotate (zero model, never sends)", "rc": rc, "tail": out[-300:]}
        r["healed"] = rc == 0
    return r


def check_prs(q: Path, fix: bool, ctx: dict) -> dict:
    rc, out = run(["gh", "search", "prs", "--owner", "rodneyg", "--state", "open", "--limit", "100",
                   "--json", "repository,number,isDraft,updatedAt"], timeout=90, full=True)
    if rc != 0:
        return {"ok": None, "error": out[-300:]}
    try:
        prs = json.loads(out[out.find("["):]) if "[" in out else []
    except ValueError:
        return {"ok": None, "error": "gh json parse"}
    finished, checked = [], 0
    for p in prs:
        repo = p["repository"]["nameWithOwner"]
        if p.get("isDraft") or repo.lower() in PR_EXCLUDE:
            continue
        checked += 1
        rc2, o2 = run(["gh", "pr", "view", str(p["number"]), "-R", repo, "--json",
                       "mergeStateStatus,mergeable,statusCheckRollup,updatedAt,url"], timeout=60, full=True)
        if rc2 != 0:
            continue
        try:
            v = json.loads(o2[o2.find("{"):])
        except ValueError:
            continue
        checks = v.get("statusCheckRollup") or []
        concl = [(c.get("conclusion") or c.get("state") or "").upper() for c in checks]
        green = bool(checks) and all(x in ("SUCCESS", "SKIPPED", "NEUTRAL") for x in concl)
        upd = parse_ts(v.get("updatedAt", ""))
        idle_min = (ctx["now"] - upd).total_seconds() / 60 if upd else 0
        if green and v.get("mergeStateStatus") == "CLEAN" and idle_min >= PR_IDLE_MIN:
            finished.append({"pr": v.get("url"), "idle_min": int(idle_min)})
    return {"ok": not finished, "open_prs": len(prs), "non_draft_checked": checked, "finished_unmerged": finished[:20],
            "note": "detect only: merges stay with the PR lane (COS-123 / github-pr-*-merge tickets)"}


def check_waiting(q: Path, fix: bool, ctx: dict) -> dict:
    path = q / "state" / "waiting_on_rodney.json"

    def age():
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            g = parse_ts(d.get("generated_at_et", ""))
            return ((ctx["now"] - g).total_seconds() / 60 if g else 9999), len(d.get("items") or [])
        except (OSError, ValueError):
            return 9999, None
    a, n = age()
    r = {"ok": a <= WAITING_MAX_MIN, "age_min": int(a), "items": n}
    if not r["ok"] and fix:
        rc, out = run([PY, str(q / "tools/refresh_waiting_on_rodney.py")], timeout=240, cwd=str(q))
        a2, n2 = age()
        r["fix"] = {"action": "refresh_waiting_on_rodney.py", "rc": rc, "age_after_min": int(a2), "items_after": n2,
                    "tail": out[-200:] if rc else ""}
        r["healed"] = a2 <= WAITING_MAX_MIN
    return r


def check_duplicates(q: Path, fix: bool, ctx: dict) -> dict:
    rows = []
    try:
        lines = (q / "sent-ledger.tsv").read_text(encoding="utf-8", errors="replace").splitlines()
        hdr = lines[0].split("\t")
        for line in lines[1:]:
            d = dict(zip(hdr, line.split("\t")))
            d["_when"] = parse_ts(d.get("sent_at_et", ""))
            if d["_when"]:
                rows.append(d)
    except (OSError, IndexError):
        return {"ok": None, "error": "sent-ledger unreadable"}
    window = [d for d in rows if d["_when"] >= NIGHT_START - dt.timedelta(hours=72)]
    groups = defaultdict(list)
    for d in window:
        key = (d.get("to_norm", ""), d.get("body_hash") or d.get("subject_norm", ""))
        if key[0]:
            groups[key].append(d)
    dups = []
    for (to, _h), g in groups.items():
        ids = {x.get("gmail_message_id") or x.get("thread_id") for x in g}
        if len(g) > 1 and len(ids) > 1 and any(x["_when"] >= NIGHT_START for x in g):
            dups.append({"to_domain": to.split("@")[-1], "count": len(g)})
    blackout = [d for d in rows if BLACKOUT_START <= d["_when"] < BLACKOUT_END
                and d.get("source", "") not in ("gmail-sent-backfill",)
                and not (d.get("subject_norm", "").startswith("re:"))]
    apply_dups = []
    seen = defaultdict(int)
    for a in read_attempts(q, NIGHT_START):
        if a.get("verify_result") == "PASS" and re.search(r"apply", a.get("folder", "")) and "prep" not in a.get("folder", ""):
            seen[re.sub(r"(?:\.[ady]\d+)+$", "", a.get("task_id", ""))] += 1
    apply_dups = [k for k, n in seen.items() if n > 1]
    return {"ok": not dups and not blackout and not apply_dups, "night_sends": sum(1 for d in rows if d["_when"] >= NIGHT_START),
            "duplicate_sends": dups[:10], "blackout_tool_sends": len(blackout), "duplicate_apply_passes": apply_dups[:10]}


def check_claude_double(q: Path, fix: bool, ctx: dict) -> dict:
    """PM-075 evidence: a dispatcher prestart-exit stamp followed within 120 s by a live claude.sh for the same
    task, or two live claude.sh runners on one folder. Detect and record only; the root cause is not proven."""
    since = ctx["last_at"] or (ctx["now"] - dt.timedelta(minutes=30))
    claude = [r for r in ctx["runners"] if r["runner"] == "claude"]
    by_folder = defaultdict(list)
    for r in claude:
        by_folder[r["folder"]].append(r["pid"])
    doubles = [{"folder": Path(f).name, "pids": p} for f, p in by_folder.items() if len(p) > 1]
    relaunch = []
    for when, key, _tag, _d in read_events(q, since, {"dispatch-runner-prestart-exit"}):
        for r in claude:
            if Path(r["folder"]).name.startswith(key + "-") and dt.timedelta(0) <= r["start"] - when <= dt.timedelta(seconds=120):
                relaunch.append({"key": key, "stamped": when.strftime("%H:%M:%S"), "live_pid": r["pid"],
                                 "live_started": r["start"].strftime("%H:%M:%S")})
    return {"ok": not doubles and not relaunch, "two_runners_one_folder": doubles[:10],
            "prestart_stamp_then_live_run": relaunch[:10], "live_claude": len(claude)}


def check_browser(q: Path, fix: bool, ctx: dict) -> dict:
    b = [r for r in ctx["runners"] if r["runner"] in ("screen", "browser", "browser-parallel")]
    return {"ok": len(b) <= 1, "live_browser_tasks": len(b), "folders": [Path(r["folder"]).name for r in b][:5]}


# ---------------------------------------------------------------- pathways
PATHWAY_RULES = (
    ("consulting", r"consult|lead-discovery|rfp|bid-board|contract|fractional|wcag|\bada\b|accessib|funded-no-mobile|no-mobile-app"),
    ("content", r"content|sponsor|podcast|newsletter|seo|distribution|launch|blog|reels|video|social-post|post-draft"),
    ("buyers", r"buyer|vouch|checkout|conversion|acquisition|offer|partnership|affiliate|pricing|customer"),
    ("jobs", r"job|apply|role|careers|recruit|ats-|greenhouse|ashby|workday|lever|instinct|dots|funding-news"),
)
STEP_RULES = (
    ("learn", r"learn|postmortem|analysis|reply|response|feedback|outcome|retro|odds|bounce|negative"),
    ("follow_through", r"follow|nudge|advance|recheck|reconcile"),
    ("verify", r"verif|confirm|audit"),
    ("qualify", r"qualif|screen(?!-apply)|\bfit\b|triage|vet|score|rank"),
    ("execute", r"apply|prep|draft|submit|stage|pitch|proposal|handoff|queue|outreach"),
    ("discover", r"discover|scout|hunt|source|expand|pipeline-ahead|lead|news|search|feed|sweep|research"),
)


def slug_of(folder: str) -> str:
    name = Path(folder).name.lower()
    return re.sub(r"^t-\d+(\.a\d+)?-", "", name)


ENGINEERING_RX = r"(^|-)(pr|ci|merge|deps|e2e|build|firmware|regression|readme|lint|test)(-|$)"
ECON_RX = r"consult|buyer|apply|job|lead|role|sponsor|offer|checkout|partnership"


def _marker(folder: str, name: str) -> str:
    try:
        return (Path(folder) / name).read_text(encoding="utf-8").strip().splitlines()[0].strip().lower()
    except (OSError, IndexError):
        return ""


def classify(folder: str):
    s = slug_of(folder)
    tagged = _marker(folder, "PATHWAY")
    if tagged in PATHWAYS:  # staged tickets that name their pathway and step (drain bridge, t1405u)
        step = _marker(folder, "CATEGORY")
        return tagged, (step if step in STEPS else next((st for st, rx in STEP_RULES if re.search(rx, s)), None)), s
    if re.search(ENGINEERING_RX, s) and not re.search(ECON_RX, s):
        return None, None, s  # product engineering is not an economic pathway step
    path = next((p for p, rx in PATHWAY_RULES if re.search(rx, s)), None)
    step = next((st for st, rx in STEP_RULES if re.search(rx, s)), None)
    return path, step, s


def evidence_ok(folder: str) -> bool:
    f = Path(folder)
    ev = f / "evidence"
    try:
        if ev.is_dir() and any(p.is_file() and p.stat().st_size > 0 for p in ev.rglob("*")):
            return True
        return any((f / n).is_file() and (f / n).stat().st_size > 200 for n in ("RESULT.md", "RESULT.cloud.md"))
    except OSError:
        return False


def external_confirmed(q: Path) -> set:
    """Nov 26 2026 review: task ids with an outside confirmation (ATS confirmation mail matched by
    tools/handoff_reconcile.py into state/external_confirmations.tsv, or an EXTERNAL_CONFIRMATION file)."""
    out = set()
    try:
        for line in (q / "state" / "external_confirmations.tsv").read_text(encoding="utf-8", errors="replace").splitlines()[1:]:
            parts = line.split("\t")
            if len(parts) > 1 and parts[1]:
                out.add(parts[1].strip())
    except OSError:
        pass
    return out


def _execute_confirmed(folder: str, key: str, confirmed: set) -> bool:
    base = re.sub(r"(?:\.[ady]\d+)+$", "", key or "")
    if base and base in confirmed:
        return True
    try:
        f = Path(folder) / "EXTERNAL_CONFIRMATION"
        return f.is_file() and f.stat().st_size > 0
    except OSError:
        return False


def pathway_matrix(q: Path, since: dt.datetime, until: dt.datetime) -> dict:
    m = {p: {s: {"verified": 0, "attempts": 0, "hours": set(), "examples": []} for s in STEPS} for p in PATHWAYS}

    def add(p, s, ok, when, ex):
        c = m[p][s]
        c["attempts"] += 1
        if ok:
            c["verified"] += 1
            c["hours"].add(when.strftime("%m-%d %H"))
            if len(c["examples"]) < 4:
                c["examples"].append(ex)

    confirmed = external_confirmed(q)
    for a in read_attempts(q, since, until):
        res = a.get("verify_result", "")
        if res in ("DEFERRED", "DEFERRED_QUOTA", ""):
            continue
        p, s, slug = classify(a.get("folder", ""))
        if not p or not s:
            continue
        ok = res == "PASS" and evidence_ok(a.get("folder", ""))
        if s == "execute":  # Nov 26 2026 review: a handoff send or a staged draft is not execution; only an outside confirmation is
            ok = ok and _execute_confirmed(a.get("folder", ""), a.get("key", ""), confirmed)
        ex = f"{a.get('key')} {slug[:60]}"
        add(p, s, ok, a["_when"], ex)
        # step 4: every executed action independently verified with evidence also demonstrates verification
        if s == "execute" and a.get("verify_method") in ("script", "independent", "cloud", "gate"):
            add(p, "verify", ok, a["_when"], ex + " (independent VERIFY)")
        # step 5: a retry or a system-generated follow-on that succeeds without a human reminder
        if s != "follow_through" and (re.search(r"\.a\d+(?=\.|$)", a.get("key", "")) or re.match(r"(topup-|econ-advance|econ-decline-)", slug)):
            add(p, "follow_through", ok, a["_when"], ex + " (auto follow-on/retry)")
    # step 6 from outside responses: negative results and bounce/reply learning rows
    try:
        for line in (q / "funnels" / "negative-results.tsv").read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split("\t")
            when = parse_ts(parts[0]) if parts else None
            if not when or not (since <= when < until):
                continue
            if not re.search(r"repl|reject|bounce|declin|unsubscrib|no response|ghost", line, re.I):
                continue  # step 6 needs an outside response, not a zero-yield source
            p, _s, _ = classify("x-" + " ".join(parts[1:4]).lower().replace(" ", "-"))
            if p:
                add(p, "learn", True, when, "negative-results " + parts[1][:40])
    except OSError:
        pass
    out = {}
    for p in PATHWAYS:
        out[p] = {}
        for s in STEPS:
            c = m[p][s]
            rel = (c["verified"] / c["attempts"]) if c["attempts"] else None
            lvl = 0
            if c["verified"] >= 1:
                lvl = 1
            if c["verified"] >= 3 and len(c["hours"]) >= 2:
                lvl = 2
            if c["verified"] >= 3 and len(c["hours"]) >= 3 and rel is not None and rel >= 0.8:
                lvl = 3
            out[p][s] = {"level": lvl, "label": LEVEL_LABEL[lvl], "verified": c["verified"], "attempts": c["attempts"],
                         "distinct_hours": len(c["hours"]), "examples": c["examples"]}
    return out


def maturity_state(q: Path) -> Path:
    return q / "state" / "pathway_maturity.json"


def load_ratings(q: Path) -> dict:
    try:
        return json.loads(maturity_state(q).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def ensure_baseline(q: Path) -> dict:
    st = load_ratings(q)
    if st.get("ratings"):
        return st
    base = pathway_matrix(q, BASE_START, NIGHT_START)
    st = {"schema": 1, "rule": "rating rises only to 'consistent' when a previously lower capability is shown "
          "consistently; never from raw activity; never lowered automatically",
          "baseline_window": f"{BASE_START:%Y-%m-%d %H:%M} to {NIGHT_START:%Y-%m-%d %H:%M} ET",
          "ratings": {p: {s: {"rating": base[p][s]["level"], "label": base[p][s]["label"], "since": "baseline",
                              "history": []} for s in STEPS} for p in PATHWAYS},
          "baseline": base}
    _write_json(maturity_state(q), st)
    return st


def apply_raises(q: Path, night: dict, at: str) -> list:
    st = ensure_baseline(q)
    raised = []
    for p in PATHWAYS:
        for s in STEPS:
            cur = st["ratings"][p][s]
            lvl = night[p][s]["level"]
            if lvl >= 3 and cur["rating"] < 3:
                cur["history"].append({"at": at, "from": cur["rating"], "to": 3,
                                       "evidence": night[p][s]["examples"], "verified": night[p][s]["verified"],
                                       "distinct_hours": night[p][s]["distinct_hours"]})
                cur.update({"rating": 3, "label": LEVEL_LABEL[3], "since": at})
                raised.append(f"{p}/{s}")
    _write_json(maturity_state(q), st)
    return raised


def check_econ(q: Path, fix: bool, ctx: dict) -> dict:
    recent = [a for a in read_attempts(q, ctx["now"] - dt.timedelta(hours=1)) if classify(a.get("folder", ""))[0]]
    live = [r for r in ctx["runners"] if classify(r["folder"])[0]]
    r = {"ok": bool(recent or live), "econ_attempts_last_hour": len(recent), "econ_runners_live": len(live)}
    if not r["ok"] and fix and not paused(q):
        rc, out = run([PY, str(q / "tools/econ_supply.py"), "--queue", str(q)], timeout=600)
        r["fix"] = {"action": "econ_supply.py rotate (zero model, never sends)", "rc": rc}
        r["healed"] = rc == 0
    return r


# ---------------------------------------------------------------- post-mortems
def pm_for(q: Path, cls: str, result: dict, at: str) -> str:
    """Search first, then append: one open/reopen per class per night."""
    import postmortem as pm
    flag = q / "state" / f"night_watch_pm_{NIGHT}.json"
    try:
        done = json.loads(flag.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        done = {}
    if cls in done:
        cur = pm.get(done[cls], q) or {}
        if str(cur.get("status") or "") in ("open", "reopened", "investigating"):
            return done[cls]  # already live tonight: one PM line per class, no spam
        # it was fixed or resolved earlier tonight and came back: reopen it below
    comp = PM_COMPONENT[cls]
    symptom = f"{comp} during the {NIGHT} unattended night"
    detail = json.dumps({k: v for k, v in result.items() if k not in ("ok",)}, default=str)[:600]
    prior = None
    try:
        prior = pm.similar_exists(comp, symptom, q)
    except Exception:  # noqa: BLE001
        prior = None
    if cls == "disk_free":
        prior = prior or pm.get("PM-005", q)
    if cls == "refill_empty":
        prior = prior or pm.get("PM-004", q)
    if cls == "claude_double_launch":
        prior = pm.get("PM-075", q) or prior
    if prior:
        entry = dict(prior)
        live = str(entry.get("status") or "") in ("open", "reopened", "investigating")
        entry["status"] = entry.get("status") if live else "reopened"
        entry["attempts"] = list(entry.get("attempts") or []) + [f"night_watch {at}: recurred: {detail}"]
        obj = pm.add(entry, q)
    else:
        obj = pm.add({"status": "open", "component": comp, "symptom": symptom, "attempts": [f"night_watch {at}: {detail}"],
                      "prediction": "night_watch detects and, where a known safe fix exists, heals within 30 minutes",
                      "source": "tools/night_watch.py", "tags": ["night-watch", cls]}, q)
    done[cls] = obj.get("id", "?")
    _write_json(flag, done)
    return done[cls]


# ---------------------------------------------------------------- driver
def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, default=str), encoding="utf-8")
    tmp.replace(path)


CHECKS = (("disk_free", check_disk), ("codex_lockout", check_codex), ("verifier_running", check_verifier),
          ("stale_supply", check_supply), ("refill_empty", check_refill), ("pr_finished", check_prs),
          ("waiting_on_rodney", check_waiting), ("duplicate_external", check_duplicates),
          ("browser_single", check_browser), ("econ_flowing", check_econ),
          ("claude_double_launch", check_claude_double))


def do_check(q: Path, fix: bool = True, now=None) -> dict:
    now = now or now_et()
    prior = prior_checks(q)
    ctx = {"now": now, "prior": prior, "runners": live_runners(),
           "last_at": parse_ts(prior[-1]["at"]) if prior else None}
    rec = {"at": now.strftime("%Y-%m-%d %H:%M:%S ET"), "paused": paused(q), "fix_enabled": fix, "checks": {}, "pms": {}}
    for name, fn in CHECKS:
        try:
            rec["checks"][name] = fn(q, fix, ctx)
        except Exception as e:  # noqa: BLE001
            rec["checks"][name] = {"ok": None, "error": f"{type(e).__name__}: {e}"}
    for name, r in rec["checks"].items():
        if r.get("ok") is False and not r.get("healed"):
            try:
                rec["pms"][name] = pm_for(q, name, r, rec["at"])
            except Exception as e:  # noqa: BLE001
                rec["pms"][name] = f"pm-error {type(e).__name__}: {e}"
    ensure_baseline(q)
    rec["pathways_so_far"] = {p: {s: v["level"] for s, v in d.items()}
                              for p, d in pathway_matrix(q, NIGHT_START, min(now, NIGHT_END)).items()}
    log_path(q).parent.mkdir(parents=True, exist_ok=True)
    with log_path(q).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, default=str) + "\n")
    write_report(q, final=False, now=now)
    return rec


def annotations(q: Path) -> dict:
    """state/night_watch_annotations_<night>.json: {"<check at>|<class>": "note"} for proven watcher false positives."""
    try:
        return json.loads((q / "state" / f"night_watch_annotations_{NIGHT}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def summarize(checks: list, notes=None) -> dict:
    notes = notes or {}
    out = {}
    for cls in CLASSES:
        rs = [c["checks"].get(cls) or {} for c in checks]
        fps = [c["at"] for c, r in zip(checks, rs) if r.get("ok") is False and f"{c['at']}|{cls}" in notes]
        hits = [c["at"] for c, r in zip(checks, rs) if r.get("ok") is False and c["at"] not in fps]
        healed = [c["at"] for c, r in zip(checks, rs) if r.get("ok") is False and r.get("healed") and c["at"] not in fps]
        unknown = [c["at"] for c, r in zip(checks, rs) if r.get("ok") is None]
        if not hits:
            verdict = "zero hits" if not unknown else "zero hits (some checks could not read)"
        elif len(hits) == len(healed):
            verdict = "self-healed"
        else:
            verdict = "FAILED"
        if fps and verdict == "zero hits":
            verdict = "zero hits (watcher false positive excluded: " + "; ".join(notes[f"{a}|{cls}"] for a in fps) + ")"
        out[cls] = {"verdict": verdict, "hits": hits, "healed": healed, "unknown": unknown, "checks": len(rs),
                    "false_positives": fps}
    return out


def tracked_status(q: Path) -> list:
    """state/night_watch_tracked_<night>.json: [{"id": "T-1", "label": "..."}]. Latest attempt verdict wins."""
    try:
        items = json.loads((q / "state" / f"night_watch_tracked_{NIGHT}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    latest = {}
    for a in read_attempts(q, NIGHT_START - dt.timedelta(hours=12)):
        base = re.sub(r"(?:\.[ady]\d+)+$", "", a.get("key", ""))
        latest[base] = a
    out = []
    for it in items:
        tid = it.get("id", "")
        a = latest.get(tid)
        if a:
            st = f"{a.get('verify_result')} at {a['_when']:%H:%M} (attempt {a.get('attempt')}, {a.get('stage')})"
        elif any((q / "ready").glob(tid + "-*")):
            st = "still in ready/ (not started)"
        elif (q / "dispatch" / "claimed" / tid).exists():
            st = "claimed / running"
        else:
            st = "no attempt recorded"
        out.append({"id": tid, "label": it.get("label", ""), "status": st})
    return out


def _final_exists(q: Path) -> bool:
    try:
        return bool(json.loads((report_dir(q) / "night_report.json").read_text(encoding="utf-8")).get("final"))
    except (OSError, ValueError, AttributeError):
        return False


def write_report(q: Path, final: bool, now=None) -> Path:
    now = now or now_et()
    if not final and _final_exists(q):
        # Nov 26 2026: the 07:15 check rewrote the 07:00 final report as "(in progress)" with final=false.
        return report_dir(q) / "NIGHT_REPORT.md"
    checks = prior_checks(q)
    summ = summarize(checks, annotations(q))
    night = pathway_matrix(q, NIGHT_START, min(now, NIGHT_END))
    st = ensure_baseline(q)
    raised = apply_raises(q, night, now.strftime("%Y-%m-%d %H:%M ET")) if final else []
    st = load_ratings(q)
    disk_vals = [(c["checks"].get("disk_free") or {}).get("free_gib") for c in checks]
    disk_vals = [v for v in disk_vals if isinstance(v, (int, float))]
    pms = sorted({f"{k}: {v}" for c in checks for k, v in (c.get("pms") or {}).items()})
    lines = [f"# Night report: {NIGHT} 21:00 to 2026-11-26 07:00 ET" + ("" if final else " (in progress)"),
             "", f"Generated {now:%Y-%m-%d %H:%M} ET from {len(checks)} watcher checks "
             f"(state/night_watch_{NIGHT}.jsonl). Every line below cites a check time or a task id.", "",
             "## Recurring failure classes", "", "| Class | Verdict | Hits | Healed | Checks |", "|---|---|---|---|---|"]
    for cls in CLASSES:
        s = summ[cls]
        lines.append(f"| {cls} | {s['verdict']} | {', '.join(h[11:16] for h in s['hits']) or '-'} | "
                     f"{', '.join(h[11:16] for h in s['healed']) or '-'} | {s['checks']} |")
    if disk_vals:
        lines += ["", f"Disk free: min {min(disk_vals)} GiB, max {max(disk_vals)} GiB (target 50 GiB)."]
    lines += ["", "Post-mortems opened or reopened: " + ("; ".join(pms) if pms else "none"), "",
              "## Economic pathways (process maturity, verified evidence only)", "",
              "Levels: 0 not shown, 1 shown once, 2 repeated (3+ verified across 2+ hours), "
              "3 consistent (3+ distinct hours and 80%+ of the step's attempts verified). No percentages; "
              "raw activity does not count, only attempts that passed independent verification with evidence.", "",
              "| Pathway | Step | Tonight | Verified/attempts | Hours | Stored rating | Baseline (prior 24h) |",
              "|---|---|---|---|---|---|---|"]
    for p in PATHWAYS:
        for s in STEPS:
            n = night[p][s]
            r = st["ratings"][p][s]
            b = st.get("baseline", {}).get(p, {}).get(s, {})
            lines.append(f"| {p} | {s} | {n['label']} | {n['verified']}/{n['attempts']} | {n['distinct_hours']} | "
                         f"{r['label']} | {b.get('label', '-')} |")
    lines += ["", "Rating changes this night: " + (", ".join(raised) if raised else ("none" if final else "decided at the 07:00 final run")), "",
              "Evidence examples (task ids):"]
    for p in PATHWAYS:
        for s in STEPS:
            if night[p][s]["examples"]:
                lines.append(f"- {p}/{s}: " + "; ".join(night[p][s]["examples"][:3]))
    tracked = tracked_status(q)
    if tracked:
        lines += ["", "## Tracked overnight work (drain bridge, fix PRs, product checks)", "",
                  "| Task | What | Status |", "|---|---|---|"]
        lines += [f"| {t['id']} | {t['label']} | {t['status']} |" for t in tracked]
    lines += ["", "Notes: the Thanksgiving outbound blackout (Nov 26 00:00 to Nov 30 09:00 ET) means execute steps "
              "for outreach stage drafts for Monday instead of sending, and outside responses arrive slowly over the "
              "holiday, so a quiet learn step is a maturation delay, not a failure."]
    rd = report_dir(q)
    rd.mkdir(parents=True, exist_ok=True)
    path = rd / "NIGHT_REPORT.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _write_json(rd / "night_report.json", {"final": final, "generated": now.isoformat(), "classes": summ,
                                            "pathways_tonight": night, "ratings": st["ratings"], "raised": raised,
                                            "postmortems": pms, "checks": len(checks), "tracked": tracked})
    return path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--no-fix", action="store_true")
    r = sub.add_parser("report")
    r.add_argument("--final", action="store_true")
    a = ap.parse_args(argv)
    q = qroot(a.queue)
    if a.cmd == "check":
        rec = do_check(q, fix=not a.no_fix)
        bad = {k: v for k, v in rec["checks"].items() if v.get("ok") is not True}
        print(json.dumps({"at": rec["at"], "not_ok": bad, "pms": rec["pms"]}, default=str)[:4000])
    else:
        print(write_report(q, final=a.final))
    return 0


if __name__ == "__main__":
    sys.exit(main())
