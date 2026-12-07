#!/usr/bin/env python3
"""Continuous work feeder (Rodney, voice, Dec 4 2026 7:25 PM ET; rule: rules/WORK_FEEDER_RULE.md).

Every 4 minutes (launchd com.exampleowner.agentqueue.work-feeder) it reads LIVE ceilings
(*_CAP files plus the dispatcher's effective caps in dispatch/capacity.state) and per-lane
live/eligible counts (tools/capacity_view.py). When a lane's ready depth is below its
ceiling it stages real backlog tickets through the existing stager (overnight_topup.stage_specs
+ promote_next_queue), after first letting the existing cloud_fill.py try.

Sources, in order: failing default-branch CI, open GitHub issues, unchecked ROADMAP items,
TODO/FIXME files, then playbooks/feeder-standing-work.tsv. Dedup against feeder state, ready/,
next-queue/, cloud/, home task dirs, the Task Board snapshot (read only), open PRs and the last
7 days of the delegation log. Caps per run / hour / day. PR-only tickets: never merge, no store
submissions, no signing, no sends, no spending. Never stages screen work. Kill switch: FEEDER_OFF.

  work_feeder.py [--queue Q] [--dry-run] [--simulate-low] [--status]
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
QUEUE = Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")
ET = dt.timezone(dt.timedelta(hours=-5))

REPOS = ("rodneyg/SafeDose", "rodneyg/vouch", "rodneyg/Safe", "rodneyg/Phantom",
         "rodneyg/ScreenHawk", "rodneyg/rodneybot")
CLOUD_REPOS = ("rodneyg/SafeDose", "rodneyg/vouch")  # Codex Cloud envs exist only for these
PER_RUN_MAX = 4
CLOUD_BUFFER = 2
# Dec 6 2026 11:10 ET: keep a minimum of live+ready work on cloud and gemini even after a quiet stretch.
# Revert: cp tools/work_feeder.py.bak-20261206-supply-floor tools/work_feeder.py
CLOUD_FLOOR = 6
GEMINI_FLOOR = None  # default: GEMINI_CAP
PER_HOUR_MAX = 8
PER_DAY_MAX = 60
CATALOG_TTL_SEC = 30 * 60
LOAD_PER_CORE_BACKOFF = 6.0  # headless lane only; cloud work runs remotely
STATE_REL = "state/work-feeder-state.json"
CATALOG_REL = "state/work-feeder-catalog.json"
LOG_REL = "logs/work_feeder.log"
STANDING_REL = "playbooks/feeder-standing-work.tsv"
GEMINI_WORK_REL = "playbooks/feeder-gemini-work.json"  # Dec 6 2026: nothing fed the gemini lane, it sat at 0
BOARD_SNAPSHOT_REL = "state/taskboard/board-snapshot.csv"
DELEG = TOOLS / "delegation_log.py"

# Titles that imply an outward, irreversible, signing, spending or secrets action are never fed.
UNSAFE_RE = re.compile(
    r"\b(submit|submission|app ?store|play store|testflight|web store|amo|sign(ing|ed)?|certificate|provision"
    r"|notar|release|publish|deploy|purchase|buy|pay(ment)?|billing|stripe|send|email|outreach|post(ing)?|tweet"
    r"|launch|merge|secret|api key|token|credential|password|auth|oauth|login|sign ?in|hardware|physical)\b", re.I)
# SafeDose is trust and reliability only (Rodney Nov 29 2026): no feature work.
SAFEDOSE_OK_RE = re.compile(r"\b(fix|bug|crash|broken|build|test|flaky|a11y|accessib|regression|error|reliab)", re.I)
SKIP_LABELS = {"needs hardware", "needs-rodney", "needs rodney", "wontfix", "blocked", "question", "duplicate"}
STOP = set("a an the and or of for to in on with by is be from into at as this that it its add fix make use".split())


def now_et() -> dt.datetime:
    return dt.datetime.now(ET)


def stamp() -> str:
    return now_et().strftime("%Y-%m-%d %H:%M ET")


def log_line(q: Path, msg: str) -> None:
    p = q / LOG_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as fh:
        fh.write(f"{stamp()} {msg}\n")
    print(msg, flush=True)


def load_json(p: Path, default):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return default


def save_json(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, default=str) + "\n")
    os.replace(tmp, p)


def gh(args: list[str], timeout: int = 60):
    try:
        r = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout)
    except Exception:  # noqa: BLE001
        return None
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout or "null")
    except ValueError:
        return r.stdout


def norm_tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(t) > 2 and t not in STOP}


def similar(a: str, b: str, thresh: float = 0.6) -> bool:
    ta, tb = norm_tokens(a), norm_tokens(b)
    if len(ta) < 2 or len(tb) < 2:
        return False
    return len(ta & tb) / max(1, min(len(ta), len(tb))) >= thresh


# ---------------------------------------------------------------- ceilings and utilization
def _int_file(q: Path, name: str) -> int | None:
    try:
        m = re.search(r"\d+", (q / name).read_text().splitlines()[0])
        return int(m.group()) if m else None
    except (OSError, IndexError):
        return None


def dispatcher_state(q: Path) -> dict:
    out = {}
    try:
        for line in (q / "dispatch" / "capacity.state").read_text().splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def ceilings(q: Path) -> dict:
    ds = dispatcher_state(q)
    try:  # read, never import: dispatch_pass.py is the live dispatcher
        m = re.search(r"^CAP = (\d+)", (q / "dispatch_pass.py").read_text(errors="replace"), re.M)
        codex_cfg = int(m.group(1)) if m else 16
    except OSError:
        codex_cfg = 16
    def _ds_int(k):
        try:
            return int(re.search(r"\d+", ds.get(k, "")).group())
        except Exception:  # noqa: BLE001
            return None
    return {
        "codex_configured": codex_cfg,
        "codex_effective": _ds_int("HEADLESS_CAP") or codex_cfg,
        "headless_state": ds.get("HEADLESS_STATE", ""),
        "cloud": _ds_int("CLOUD_CAP") or _int_file(q, "CLOUD_CAP") or 6,
        "cloud_file": _int_file(q, "CLOUD_CAP"),
        "claude": _int_file(q, "CLAUDE_CAP") or 3,
        "gemini": _int_file(q, "GEMINI_CAP"),
        "bp": _int_file(q, "BP_CAP"),
        "bp_effective": _ds_int("BP_EFFECTIVE_CAP"),
        "bp_state": ds.get("BP_STATE", ""),
        "meeting": _int_file(q, "MEETING_CAP"),
        "pressure_level": _ds_int("PRESSURE_LEVEL") or 0,
        "dispatcher_updated": ds.get("UPDATED", ""),
    }


def utilization(q: Path) -> dict:
    import capacity_view as cv
    v = cv.view(q)
    agents = {a["agent"]: a for a in v.get("agents", []) if isinstance(a, dict)}
    try:
        load1 = os.getloadavg()[0]
    except OSError:
        load1 = 0.0
    cpus = os.cpu_count() or 12
    try:
        top = subprocess.run(["top", "-l", "1", "-n", "0"], capture_output=True, text=True, timeout=20).stdout
        m = re.search(r"CPU usage: ([\d.]+)% user, ([\d.]+)% sys, ([\d.]+)% idle", top)
        cpu_busy = round(float(m.group(1)) + float(m.group(2)), 1) if m else None
    except Exception:  # noqa: BLE001
        cpu_busy = None
    try:
        codex_procs = len([l for l in subprocess.run(["pgrep", "-fl", "codex"], capture_output=True, text=True,
                                                     timeout=10).stdout.splitlines() if "pgrep" not in l])
    except Exception:  # noqa: BLE001
        codex_procs = None
    def g(name, key):
        return (agents.get(name) or {}).get(key)
    return {
        "when": stamp(), "load1": round(load1, 1), "cpus": cpus, "load_per_core": round(load1 / cpus, 2),
        "cpu_busy_pct": cpu_busy, "codex_procs": codex_procs,
        "codex_live": g("codex", "live"), "codex_slots": g("codex", "slots"), "codex_eligible": g("codex", "eligible_now"),
        "claude_provider": g("claude-window", "provider"), "claude_live": g("claude-window", "live"),
        "cloud_live": g("cloud", "live"), "cloud_slots": g("cloud", "slots"), "cloud_eligible": g("cloud", "eligible_now"),
        "gemini_live": g("gemini", "live"), "ready_dirs": len([p for p in (q / "ready").iterdir() if p.is_dir()]),
    }


def pause_state(q: Path) -> dict:
    flags = {f: (q / f).exists() for f in ("PAUSED", "MEETING_PAUSE", "CUTOFF", "STOP_LAUNCH")}
    return {"paused": any(flags.values()), **flags}


# ---------------------------------------------------------------- candidate sources
def _issue_candidates(repo: str) -> list[dict]:
    data = gh(["issue", "list", "-R", repo, "--state", "open", "--limit", "50",
               "--json", "number,title,labels,body,url"]) or []
    out = []
    for it in data if isinstance(data, list) else []:
        labels = {l.get("name", "").lower() for l in it.get("labels", [])}
        title = it.get("title", "")
        out.append({"key": f"issue:{repo}#{it['number']}", "repo": repo, "kind": "issue", "ref": f"{repo}#{it['number']}",
                    "number": it["number"], "title": title, "labels": sorted(labels), "url": it.get("url", ""),
                    "detail": (it.get("body") or "")[:1500]})
    return out


def _ci_candidates(repo: str) -> list[dict]:
    meta = gh(["repo", "view", repo, "--json", "defaultBranchRef"]) or {}
    branch = ((meta or {}).get("defaultBranchRef") or {}).get("name") or "main"
    runs = gh(["run", "list", "-R", repo, "--branch", branch, "--limit", "30",
               "--json", "workflowName,conclusion,status,url,createdAt,databaseId"]) or []
    latest: dict[str, dict] = {}
    for r in runs if isinstance(runs, list) else []:
        if r.get("status") != "completed" or r.get("conclusion") in ("skipped", "cancelled", None, ""):
            continue
        latest.setdefault(r["workflowName"], r)
    out = []
    for wf, r in latest.items():
        if r.get("conclusion") == "failure":
            out.append({"key": f"ci:{repo}:{wf}:{r.get('databaseId')}", "repo": repo, "kind": "ci",
                        "ref": f"{repo} workflow {wf}", "title": f"Fix failing {wf} workflow on {branch}",
                        "url": r.get("url", ""), "detail": f"Latest completed {wf} run on {branch} failed: {r.get('url','')}"})
    return out


def _roadmap_candidates(repo: str) -> list[dict]:
    out = []
    for path in ("ROADMAP.md", "docs/ROADMAP.md", "TODO.md"):
        raw = gh(["api", f"repos/{repo}/contents/{path}", "-H", "Accept: application/vnd.github.raw"], timeout=30)
        if not isinstance(raw, str):
            continue
        for line in raw.splitlines():
            m = re.match(r"\s*[-*] \[ \] (.{12,160})", line)
            if m:
                item = re.sub(r"[`*_]", "", m.group(1)).strip()
                out.append({"key": f"roadmap:{repo}:{path}:{item[:80].lower()}", "repo": repo, "kind": "roadmap",
                            "ref": f"{repo}/{path}", "title": item, "url": "", "detail": f"Unchecked item in {path}: {item}"})
    return out[:10]


def _todo_candidates(repo: str) -> list[dict]:
    data = []
    for word in ("TODO", "FIXME"):
        got = gh(["search", "code", word, "--repo", repo, "--limit", "20", "--json", "path"], timeout=40)
        data += got if isinstance(got, list) else []
    out, seen = [], set()
    for it in data:
        p = it.get("path", "")
        if not p or p in seen or not re.search(r"\.(ts|tsx|js|jsx|py|swift|kt|go|rs)$", p) \
                or re.search(r"(node_modules|vendor|dist/|build/|\.min\.|evidence|fixture|__mocks__)", p):
            continue
        seen.add(p)
        out.append({"key": f"todo:{repo}:{p}", "repo": repo, "kind": "todo", "ref": f"{repo}:{p}",
                    "title": f"Resolve TODO and FIXME comments in {p}", "url": "", "detail": f"File {p} contains TODO or FIXME markers."})
    return out[:4]


def _standing_candidates(q: Path, st: dict) -> list[dict]:
    out = []
    try:
        rows = list(csv.DictReader((q / STANDING_REL).open(), delimiter="\t"))
    except OSError:
        return out
    last = st.get("standing_last", {})
    for r in rows:
        key = f"standing:{r['repo']}:{r['key']}"
        every = float(r.get("every_days") or 7) * 86400
        if time.time() - float(last.get(key, 0)) < every:
            continue
        out.append({"key": key, "repo": r["repo"], "kind": "standing", "ref": r["repo"], "title": r["title"],
                    "url": "", "detail": r.get("outcome", ""), "outcome": r.get("outcome", ""), "lane_hint": r.get("lane", "")})
    return out


def catalog(q: Path, st: dict, refresh: bool = False) -> list[dict]:
    path = q / CATALOG_REL
    cat = load_json(path, {})
    if not refresh and cat.get("epoch") and time.time() - cat["epoch"] < CATALOG_TTL_SEC:
        items = cat.get("items", [])
    else:
        items = []
        for repo in REPOS:
            items += _ci_candidates(repo)
            items += _issue_candidates(repo)
            items += _roadmap_candidates(repo)
            items += _todo_candidates(repo)
        save_json(path, {"epoch": time.time(), "when": stamp(), "items": items})
    items = items + _standing_candidates(q, st)
    # CI failures first, then round-robin across repos so one repo cannot take every slot.
    order = {"ci": 0, "issue": 1, "roadmap": 2, "todo": 3, "standing": 4}
    items.sort(key=lambda c: order.get(c["kind"], 9))
    buckets: dict[str, list] = {}
    for c in items:
        buckets.setdefault(c["repo"], []).append(c)
    rr = []
    while any(buckets.values()):
        for repo in list(buckets):
            if buckets[repo]:
                rr.append(buckets[repo].pop(0))
    return rr


def safety_reason(c: dict) -> str:
    title = c.get("title", "")
    if c["kind"] == "issue":
        bad = SKIP_LABELS & set(c.get("labels", []))
        if bad:
            return f"label {sorted(bad)[0]}"
        if re.search(r"(roadmap|comprehensive|planning|epic)", title, re.I):
            return "planning epic, no single verifiable outcome"
    if c["kind"] in ("issue", "roadmap") and UNSAFE_RE.search(title + " " + c.get("detail", "")[:300]):
        return "outward, signing, spending, auth or hardware scope"
    if c["kind"] == "standing" and UNSAFE_RE.search(title):
        return "outward, signing, spending, auth or hardware scope"
    if c["repo"] == "rodneyg/SafeDose" and c["kind"] in ("issue", "roadmap") and not SAFEDOSE_OK_RE.search(title):
        return "SafeDose is reliability only, no feature work"
    return ""


# ---------------------------------------------------------------- dedup corpus
def dedup_corpus(q: Path) -> dict:
    home = Path.home()
    names, texts = [], []
    cutoff = time.time() - 7 * 86400
    for sub in ("ready", "next-queue", "cloud", "held", "parked"):
        root = q / sub
        if root.is_dir():
            for p in root.iterdir():
                names.append(p.name)
                tm = p / "TASK.md"
                if tm.is_file():
                    try:
                        texts.append(tm.read_text(errors="replace")[:3000])
                    except OSError:
                        pass
    for p in home.glob("T-*"):
        try:
            if p.stat().st_mtime >= cutoff:
                names.append(p.name)
                tm = p / "TASK.md"
                if tm.is_file():
                    texts.append(tm.read_text(errors="replace")[:3000])
        except OSError:
            pass
    board = []
    snap = q / BOARD_SNAPSHOT_REL
    try:
        with snap.open(newline="", errors="replace") as fh:
            for row in csv.DictReader(fh):
                status = (row.get("Status") or "").lower()
                if status in ("canceled", "cancelled", "duplicate"):
                    continue
                board.append((row.get("Title") or "") + " | " + (row.get("Result / PR link") or "") + " | "
                             + (row.get("Description / acceptance criteria") or "")[:400])
    except OSError:
        pass
    deleg = []
    try:
        with (q / "state" / "delegation_log.tsv").open(newline="", errors="replace") as fh:
            for row in csv.DictReader(fh, delimiter="\t"):
                try:
                    d = dt.datetime.strptime(row.get("date_et", "")[:10], "%Y-%m-%d").replace(tzinfo=ET)
                except ValueError:
                    continue
                if d.timestamp() >= cutoff:
                    deleg.append((row.get("task") or "") + " " + (row.get("evidence") or ""))
    except OSError:
        pass
    prs = []
    for repo in REPOS:
        data = gh(["pr", "list", "-R", repo, "--state", "open", "--limit", "100",
                   "--json", "number,title,body,headRefName"]) or []
        for pr in data if isinstance(data, list) else []:
            prs.append((repo, (pr.get("title") or "") + " " + (pr.get("headRefName") or ""), (pr.get("body") or "")[:4000]))
    return {"names": names, "texts": texts, "board": board, "deleg": deleg, "prs": prs, "snapshot_ok": bool(board)}


def dup_reason(c: dict, corpus: dict, st: dict) -> str:
    if c["key"] in st.get("seen", {}):
        return "already fed by work_feeder"
    title = c["title"]
    refs = []
    if c["kind"] == "issue":
        short = c["repo"].split("/")[1]
        refs = [f"{c['repo']}#{c['number']}", f"{short}#{c['number']}", f"/{c['repo']}/issues/{c['number']}",
                f"issue {c['number']}", f"issue #{c['number']}"]
    if c["kind"] == "todo":
        refs = [c["ref"].split(":", 1)[1]] if False else []
    blob_l = [s.lower() for s in corpus["texts"]]
    for r in refs:
        rl = r.lower()
        if any(rl in s for s in blob_l):
            return f"existing ticket references {r}"
        if any(rl in s.lower() for s in corpus["board"]):
            return f"Task Board row references {r}"
        if any(rl in s.lower() for s in corpus["deleg"]):
            return f"delegation log (7d) references {r}"
    for repo, head, body in corpus["prs"]:
        if repo != c["repo"]:
            continue
        if c["kind"] == "issue" and re.search(rf"(#|issues/){c['number']}\b", body + " " + head):
            return f"open PR references #{c['number']}"
        if similar(title, head):
            return "open PR with a matching title"
    short = c["repo"].split("/")[1].lower()
    for n in corpus["names"]:
        if short in n.lower() and similar(title, n.replace("-", " ")):
            return f"existing ticket {n[:60]}"
    for b in corpus["board"]:
        if short in b.lower() and similar(title, b.split(" | ")[0], 0.75):
            return "matching Task Board row"
    for d in corpus["deleg"]:
        if short in d.lower() and similar(title, d, 0.75):
            return "matching delegation log row (7d)"
    return ""


# ---------------------------------------------------------------- spec building
def build_spec(c: dict, lane: str) -> dict:
    import overnight_topup as ot
    import cloud_fill as cf
    repo = c["repo"]
    name = repo.split("/")[1]
    if c["kind"] == "issue":
        title = f"{name} issue #{c['number']}: {c['title']}"[:110]
        outcome = (f"One PR against {repo} that resolves issue #{c['number']} ({c['url']}), links the issue, "
                   "and passes the repo's existing checks; or RESULT.md STATUS BLOCKED with the concrete blocker.")
    elif c["kind"] == "ci":
        title = f"{name}: {c['title']}"[:110]
        outcome = f"One PR that makes the failing workflow pass on a fresh run, with the root cause stated. Run: {c['url']}"
    elif c["kind"] == "roadmap":
        title = f"{name} roadmap: {c['title']}"[:110]
        outcome = f"One PR implementing this unchecked roadmap item with tests, and the checkbox ticked in the same PR."
    elif c["kind"] == "todo":
        title = f"{name}: {c['title']}"[:110]
        outcome = "One PR that resolves or converts to tracked issues every TODO and FIXME in the file, with checks passing."
    else:
        title = c["title"][:110]
        outcome = c.get("outcome") or c.get("detail")
    slug = re.sub(r"[^a-z0-9]+", "-", f"feed-{name}-{c['title']}".lower()).strip("-")[:56]
    purpose = (f"Work feeder ticket from the {c['kind']} backlog of {repo}. Repo PR only. {c.get('detail','')[:900]}")
    extra = (
        f"Repo {repo}. Source {c['kind']}: {c.get('ref','')} {c.get('url','')}\n\n"
        "## Feeder hard limits\n"
        "- Repo pull request only. Open the PR as a draft and do not merge it. This TASK.md says not to merge.\n"
        "- No App Store, Play Store, Chrome Web Store, AMO or TestFlight submissions. No signing, certificate, "
        "provisioning profile or entitlement changes. No deploys.\n"
        "- No outward sends (email, Slack, iMessage, social posts, issue comments to third parties). No spending, "
        "no purchases, no paid plan changes. Do not touch secrets, .env files or auth configuration.\n"
        "- If the work would need any of the above, stop and write RESULT.md with STATUS: BLOCKED and the reason.\n"
        "- On SUCCESS write fix.tsv (tab separated, header repo\tpr_url\tsummary) with one row per PR.\n"
    )
    spec = ot._spec(slug=slug, title=title, purpose=purpose, outcome=outcome,
                    verify="RESULT.md first line STATUS; a How we verified section; on SUCCESS fix.tsv has at least one PR row.",
                    estimate=40, keys=[f"feeder:{c['key']}"], source="work_feeder.py backlog feed", extra=extra,
                    category="code", lane=lane, model="gpt-6.2-sol", area=name, value="B", score=2.6, kind="pr", repo=repo)
    spec["verify"] = cf.VERIFY
    spec["feeder_key"] = c["key"]
    return spec


def lane_for(c: dict, want: dict) -> str | None:
    hint = c.get("lane_hint")
    can_cloud = c["repo"] in CLOUD_REPOS and hint != "headless"
    if can_cloud and want.get("cloud", 0) > 0:
        return "cloud"
    if hint == "cloud" and not want.get("cloud"):
        return None
    if want.get("headless", 0) > 0:
        return "headless"
    return None


# ---------------------------------------------------------------- delegation log
def deleg_add(q: Path, task: str, tool: str, evidence: str, learned: str = "", dry: bool = False) -> str:
    if dry:
        return "D-DRY"
    task = task.replace("\u2014", ",").replace("\u2013", ",")
    cmd = [sys.executable, str(DELEG), "add", "--task", task[:400], "--task-type", "code-change", "--bot", "Feeder",
           "--tool", tool, "--delegated-by", "Feeder (tools/work_feeder.py)", "--evidence", evidence[:400]]
    if learned:
        cmd += ["--learned", learned[:300]]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, cwd=str(q))
    m = re.search(r"D-\d{4,}", r.stdout + r.stderr)
    return m.group() if m else f"ERR {r.returncode}: {(r.stderr or r.stdout).strip()[:200]}"


def deleg_update(q: Path, did: str, outcome: str, reason: str = "", learned: str = "", evidence: str = "") -> None:
    cmd = [sys.executable, str(DELEG), "update", did, "--outcome", outcome, "--no-notify"]
    if reason:
        cmd += ["--failure-reason", reason[:300]]
    if learned:
        cmd += ["--learned", learned[:300]]
    if evidence:
        cmd += ["--evidence", evidence[:400]]
    subprocess.run(cmd, capture_output=True, text=True, timeout=60, cwd=str(q))


def log_skip(q: Path, st: dict, reason: str, dry: bool) -> None:
    """Skips go to logs/work_feeder.log only. Dec 4 2026 (zombie-loop fix): a skipped pass delegates nothing, so it
    no longer writes a pending-then-cancelled delegation row pair (those pairs were most of the raw 'pending' lines)."""
    log_line(q, f"SKIP {reason}")
    st["last_skip"] = {"reason": reason, "epoch": time.time()}


def reconcile(q: Path, st: dict, dry: bool) -> int:
    """Close the delegation rows for feeder tickets that have finished."""
    n = 0
    home = Path.home()
    for key, rec in list(st.get("seen", {}).items()):
        if rec.get("closed") or not str(rec.get("did", "")).startswith("D-"):
            continue
        tid = rec.get("id")
        hits = list(home.glob(f"{tid}-*")) + list((q / "completed").glob(f"{tid}-*")) + list((q / "failed").glob(f"{tid}-*"))
        for h in hits:
            res = h / "RESULT.md"
            if not res.is_file():
                continue
            lines = [l.strip() for l in res.read_text(errors="replace").splitlines() if l.strip()]
            status = lines[0].split(":", 1)[1].strip().upper() if lines and ":" in lines[0] else ""
            why = (lines[1] if len(lines) > 1 else "")[:250].replace("\u2014", ",").replace("\u2013", ",")
            outcome = {"SUCCESS": "success", "BLOCKED": "failed", "FAILED": "failed"}.get(status)
            if outcome and not dry:
                learned = ("Cloud lane treats an empty diff as FAILED, so no-op-allowed outcomes go to the headless lane."
                           if "no code changes" in why else "")
                deleg_update(q, rec["did"], outcome, reason="" if outcome == "success" else f"ticket {status}: {why}",
                             learned=learned, evidence=str(h))
                rec["closed"] = outcome
                n += 1
            break
    return n


# ---------------------------------------------------------------- main pass
# ---------------------------------------------------------------- gemini lane supply (Dec 6 2026)
# Verified cause of the idle Gemini lane: no feeder ever staged LANE=gemini tickets (lane healthy, auth and quota clear).
# This block keeps live + ready gemini tickets at GEMINI_CAP with research-only revenue work (no sends, public sources).
GEMINI_COMMON = (
    "Public sources only (web search, public pages, public APIs, gh api for public GitHub data). Do not open Rodney's signed-in Chrome. "
    "Do NOT send, post, comment, DM or draft anything in any app. This ticket only produces a research table in this task folder. "
    "Never guess a contact: the contact must appear literally on the cited public page or in the public GitHub profile email field; if there is no public contact write the word none. "
    "Dedupe against ~/agent-queue/send-queue.tsv, sent-ledger.tsv, approved-bodies.jsonl and state/waves/*.json (grep the contact and the handle) and drop anything already there. "
    "Output evidence/prospects.tsv, tab separated, header exactly: source_url<TAB>contact<TAB>signal<TAB>why. At least 10 rows, one per person or team, each source_url a live https page you opened. "
    "Plain short writing, no em dashes or en dashes. Never print secrets.\n")


def gemini_verify_script() -> str:
    return """#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
test -f RESULT.md && head -1 RESULT.md | grep -qE '^STATUS: SUCCESS$'
grep -Fxq '## How we verified' RESULT.md
f=evidence/prospects.tsv
test -s "$f"
head -1 "$f" | grep -q $'source_url\tcontact\tsignal\twhy'
n=$(tail -n +2 "$f" | awk -F'\t' 'NF>=4 && $1 ~ /^https?:\\/\\//' | wc -l | tr -d ' ')
test "$n" -ge 10
Q="$HOME/agent-queue"
tail -n +2 "$f" | awk -F'\t' '{print tolower($2)}' | while read -r c; do
  [ -z "$c" ] && continue; [ "$c" = none ] && continue
  if grep -qiF -- "$c" "$Q/send-queue.tsv" "$Q/sent-ledger.tsv" "$Q/approved-bodies.jsonl" "$Q"/state/waves/*.json 2>/dev/null; then echo "DUPLICATE contact $c"; exit 1; fi
done
exit 0
"""


def feed_gemini(q: Path, st: dict, dry: bool, caps: dict, util: dict) -> list:
    """Stage research-only revenue tickets for the gemini lane up to GEMINI_CAP. Returns created rows. Never raises."""
    out = []
    try:
        cap = int(caps.get("gemini") or 0)
        if cap <= 0:
            return out
        try:
            import gemini_quota
            blocked, _reset, why = gemini_quota.is_blocked(q)
            if blocked:
                log_skip(q, st, f"gemini quota blocked: {why}", dry)
                return out
        except Exception:  # noqa: BLE001
            pass
        import capacity_view as cv
        agents = {a["agent"]: a for a in cv.view(q).get("agents", []) if isinstance(a, dict)}
        g = agents.get("gemini") or {}
        occupied = int(g.get("live") or 0) + int(g.get("eligible_now") or 0)
        room = cap - occupied
        if room <= 0:
            return out
        items = load_json(q / GEMINI_WORK_REL, [])
        last = st.setdefault("gemini_last", {})
        now = time.time()
        import overnight_topup as ot
        day = now_et().strftime("%Y%m%d")
        specs = []
        for it in items:
            if len(specs) >= room:
                break
            if now - float(last.get(it["key"], 0)) < float(it.get("every_days", 1)) * 86400:
                continue
            spec = ot._spec(slug=f"gemini-{it['key']}-{day}", title=it["title"], purpose=it["purpose"], outcome=it["outcome"],
                            verify="evidence/prospects.tsv has the exact header, 10+ http rows, and no contact already in the send corpus.",
                            estimate=int(it.get("estimate", 30)), keys=[f"feeder-gemini:{it['key']}:{day}"],
                            source="work_feeder.py gemini supply", extra=it.get("extra", "") + "\n" + GEMINI_COMMON,
                            category="analysis", lane="gemini", model="", area=it.get("area", "revenue"), value="A", score=3.0, kind="system", repo="")
            spec["verify"] = gemini_verify_script()
            spec["_key"] = it["key"]
            specs.append(spec)
        if not specs:
            return out
        staged = ot.stage_specs(q, specs, want_minutes=10 ** 6, dry_run=dry, max_jobs=len(specs),
                                log=lambda t, e, d: log_line(q, f"{t} {e} {d}"))
        if not dry:
            ot.promote_staged(q, lambda t, e, d: log_line(q, f"{t} {e} {d}"), dry, staged)
        by_slug = {s["slug"]: s for s in specs}
        for s in staged:
            did = deleg_add(q, f"Feeder gemini ticket {s['id']}: {s['title']}", "Gemini (agy) lane",
                            f"{q.name}/ready/{Path(str(s['folder'])).name}; gemini supply", dry=dry)
            out.append({"id": s["id"], "title": s["title"], "lane": "gemini", "did": did})
            log_line(q, f"CREATED {s['id']} lane=gemini {did} {s['title']}")
            if not dry:
                last[by_slug[s["slug"]]["_key"]] = now
    except Exception as e:  # noqa: BLE001
        log_line(q, f"gemini supply error {type(e).__name__}: {e}")
    return out


def run(q: Path, dry: bool = False, simulate_low: bool = False) -> dict:
    st = load_json(q / STATE_REL, {"seen": {}, "created": []})
    res = {"when": stamp(), "dry_run": dry, "simulate_low": simulate_low, "created": [], "skips": []}
    if (q / "FEEDER_OFF").exists():
        log_skip(q, st, "kill switch FEEDER_OFF present", dry)
        save_json(q / STATE_REL, st) if not dry else None
        res["action"] = "off"
        return res
    caps = ceilings(q)
    util = utilization(q)
    pause = pause_state(q)
    res.update({"caps": caps, "before": util, "pause": pause})
    res["reconciled"] = reconcile(q, st, dry)
    # Dec 4 2026 (Rodney 9:10 PM): never outrun execution capacity. Close finished/parked/orphaned rows first, then
    # stage only into lanes whose open delegations are below real capacity, and nothing above the global ceiling.
    import delegation_throttle as dt_
    if not dry:
        try:
            res["throttle_reconciled"] = len([d for d in dt_.reconcile(q, apply=True, only_generated=True) if d["action"] != "keep"])
        except Exception as e:  # noqa: BLE001
            res["throttle_reconciled"] = f"error {type(e).__name__}: {e}"
        # Dec 6 11:10: only_generated missed stale rows and the global ceiling starved cloud/gemini at 0 live.
        # If allowance is still 0 after the narrow reconcile, close finished and stale rows across the log.
        try:
            pre = dt_.allowance(q, "cloud")
            if pre[0] <= 0:
                res["throttle_reconciled_full"] = len([d for d in dt_.reconcile(q, apply=True, only_generated=False) if d["action"] != "keep"])
        except Exception as e:  # noqa: BLE001
            res["throttle_reconciled_full"] = f"error {type(e).__name__}: {e}"
    allow = {"cloud": dt_.allowance(q, "cloud"), "headless": dt_.allowance(q, "local")}
    res["throttle"] = {k: {"room": v[0], "why": v[1]} for k, v in allow.items()}

    # Back off: dispatcher strain or host load blocks headless (local) feeding only.
    strained = ("strained" in caps["headless_state"]) or caps["pressure_level"] >= 3 \
        or util["load_per_core"] >= LOAD_PER_CORE_BACKOFF
    want = {}
    cloud_cap = int(util.get("cloud_slots") or caps["cloud"])
    cloud_ready = int(util.get("cloud_eligible") or 0)
    cloud_live = int(util.get("cloud_live") or 0)
    # Fill every free cloud slot plus a small ready buffer (CLOUD_BUFFER) so a finishing job is replaced at once.
    want["cloud"] = max(0, cloud_cap + CLOUD_BUFFER - (0 if simulate_low else cloud_live + cloud_ready))
    # Supply floor: never let the cloud lane sit empty while quota remains (Rodney t2384u).
    floor = min(int(CLOUD_FLOOR), cloud_cap)
    if not simulate_low and (cloud_live + cloud_ready) < floor:
        want["cloud"] = max(want["cloud"], floor - (cloud_live + cloud_ready))
    headless_target = int(caps["codex_effective"]) + (int(caps["claude"]) if "available" in str(util.get("claude_provider") or "") else 0)
    if pause.get("MEETING_PAUSE") and caps.get("meeting"):
        headless_target = min(headless_target, int(caps["meeting"]))
    codex_ready = int(util.get("codex_eligible") or 0)
    want["headless"] = 0 if strained else max(0, headless_target - (0 if simulate_low else codex_ready))
    for lane in ("cloud", "headless"):
        if want[lane] > allow[lane][0]:
            res["skips"].append(f"{lane} throttled: {allow[lane][1]}")
        want[lane] = max(0, min(want[lane], allow[lane][0]))
    res["want"] = dict(want)
    res["strained"] = strained
    if strained:
        res["skips"].append("headless backoff: " + (caps["headless_state"] or f"load/core {util['load_per_core']}"))

    # Rate caps.
    now = time.time()
    created_ts = [t for t in st.get("created", []) if now - t < 86400]
    hour_n = len([t for t in created_ts if now - t < 3600])
    budget = min(PER_RUN_MAX, PER_HOUR_MAX - hour_n, PER_DAY_MAX - len(created_ts))
    if sum(want.values()) <= 0 and (allow["cloud"][0] <= 0 and allow["headless"][0] <= 0):
        log_skip(q, st, f"throttled: cloud {allow['cloud'][1]}; local {allow['headless'][1]}", dry)
        res["action"] = "throttled"
    elif sum(want.values()) <= 0:
        reason = (f"lanes at depth: cloud live {cloud_live} + ready {cloud_ready} vs cap {cloud_cap}+{CLOUD_BUFFER}; headless ready {codex_ready} "
                  f"of target {headless_target}" + ("; headless backed off for strain" if strained else ""))
        log_skip(q, st, reason, dry)
        res["action"] = "ok"
    elif budget <= 0:
        log_skip(q, st, f"rate cap reached ({hour_n} this hour, {len(created_ts)} today)", dry)
        res["action"] = "rate-capped"
    else:
        # 1) Let the existing cloud filler try first (it owns untested-file coverage and goal catalog).
        if want["cloud"] > 0 and not dry:
            try:
                import cloud_fill
                cf = cloud_fill.maybe_fill(q, log=lambda *a: log_line(q, "cloud_fill " + " ".join(map(str, a))))
                got = len(cf.get("staged") or [])
                res["cloud_fill"] = {"action": cf.get("action"), "reason": cf.get("reason"), "staged": cf.get("staged")}
                want["cloud"] = max(0, want["cloud"] - got)
            except Exception as e:  # noqa: BLE001
                res["cloud_fill"] = {"error": f"{type(e).__name__}: {e}"}
        cands = catalog(q, st)
        corpus = dedup_corpus(q)
        if not corpus["snapshot_ok"]:
            log_skip(q, st, "Task Board snapshot unreadable; refusing to feed without board dedup", dry)
            res["action"] = "no-board"
            if not dry:
                save_json(q / STATE_REL, st)
            return res
        specs, picked = [], []
        for c in cands:
            if len(specs) >= budget or sum(want.values()) <= 0:
                break
            why = safety_reason(c) or dup_reason(c, corpus, st)
            if why:
                res["skips"].append(f"{c['key']}: {why}")
                continue
            lane = lane_for(c, want)
            if not lane:
                continue
            spec = build_spec(c, lane)
            specs.append(spec)
            picked.append(c)
            want[lane] -= 1
            corpus["names"].append(spec["slug"] + " " + c["repo"])  # in-run dedup
        if not specs:
            log_skip(q, st, f"no unused safe backlog work ({len(cands)} candidates, all skipped or deduped)", dry)
            res["action"] = "dry-backlog"
        else:
            import overnight_topup as ot
            staged = ot.stage_specs(q, specs, want_minutes=10 ** 6, dry_run=dry, max_jobs=len(specs),
                                    log=lambda t, e, d: log_line(q, f"{t} {e} {d}"))
            prom = ot.promote_staged(q, lambda t, e, d: log_line(q, f"{t} {e} {d}"), dry, staged)
            res["promoted"] = prom
            by_slug = {s["slug"]: c for s, c in zip(specs, picked)}
            for s in staged:
                c = by_slug.get(s["slug"]) or {}
                folder = Path(s["folder"]).name
                did = deleg_add(q, f"Feeder ticket {s['id']}: {s['title']}",
                                "Codex Cloud" if s.get("lane") == "cloud" else "Codex headless lane (Claude window may claim)",
                                f"{q.name}/ready/{folder}; source {c.get('kind')} {c.get('ref','')}", dry=dry)
                res["created"].append({"id": s["id"], "title": s["title"], "lane": s.get("lane"), "did": did})
                log_line(q, f"CREATED {s['id']} lane={s.get('lane')} {did} {s['title']}")
                if not dry:
                    st.setdefault("seen", {})[c.get("key", s["slug"])] = {"id": s["id"], "did": did, "epoch": now}
                    st.setdefault("created", []).append(now)
                    if c.get("kind") == "standing":
                        st.setdefault("standing_last", {})[c["key"]] = now
            res["action"] = "fed"
    g_created = feed_gemini(q, st, dry, caps, util)
    if g_created:
        res["gemini_created"] = g_created
    st["created"] = [t for t in st.get("created", []) if now - t < 86400]
    st["last_run"] = res["when"]
    st["last_action"] = res.get("action")
    if not dry:
        save_json(q / STATE_REL, st)
    log_line(q, "RUN " + json.dumps({k: res.get(k) for k in ("action", "want", "strained", "created")}, default=str))
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--queue", default=str(QUEUE))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--simulate-low", action="store_true", help="treat ready depth as zero (test only)")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--no-idle", action="store_true", help="run only the no-idle rule check (rules/NO_IDLE_RULE.md)")
    a = ap.parse_args(argv)
    q = Path(a.queue)
    if a.status:
        print(json.dumps({"caps": ceilings(q), "util": utilization(q), "pause": pause_state(q),
                          "state": {k: v for k, v in load_json(q / STATE_REL, {}).items() if k != "seen"}},
                         indent=1, default=str))
        return 0
    import fcntl
    lock = q / "locks" / "work_feeder.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock, "a")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another feeder pass is running")
        return 0
    if a.no_idle:
        res = {"caps": ceilings(q), "before": utilization(q), "pause": pause_state(q)}
    else:
        res = run(q, dry=a.dry_run, simulate_low=a.simulate_low)
    # No-idle rule (rules/NO_IDLE_RULE.md): same 240 s launchd pass, no second loop.
    try:
        import no_idle
        ni = no_idle.check(q, res.get("caps") or ceilings(q), res.get("before") or utilization(q),
                           res.get("pause") or pause_state(q), dry=a.dry_run)
        res["no_idle"] = {"events": ni["events"], "unparsed_flagged": ni["unparsed_flagged"],
                          "lanes": {r["lane"]: r["state"] for r in ni["lanes"]}}
        for ev in ni["events"]:
            log_line(q, "NO_IDLE " + ev)
    except Exception as e:  # noqa: BLE001
        res["no_idle"] = {"error": f"{type(e).__name__}: {e}"}
    print(json.dumps(res, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
