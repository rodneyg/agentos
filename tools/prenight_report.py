#!/usr/bin/env python3
"""Pre-Night Report Card (Rodney t2210u area 8, Dec 4 2026 7:35 PM ET). Zero AI, local ledgers plus gh.

Complements tools/morning_report_doc.py and reuses its helpers (outcomes collect, VERIFIED vs NOT VERIFIED,
reports/*.md plus a Google Doc via tools/gdoc_create.mjs, a latest-URL file). It does not post anywhere.

  prenight_report.py [--no-doc] [--now "YYYY-MM-DD HH:MM"]   build the card (runs safe fixes first, writes
                                                              tonight's expectations if missing)
  prenight_report.py expectations [--force]                   write state/prenight_expectations/YYYY-MM-DD.json
  prenight_report.py compare [--date YYYY-MM-DD] [--learn]    overnight actual vs that night's expectations
                                                              (morning_report_doc.py section 12 calls this)
  prenight_report.py resume-check [--day YYYYMMDD]            verify the scheduled resume and productive operation

Expectations are explicit numbers the morning card checks: verified tickets per lane, PRs opened and merged,
dispatcher uptime, and key items with a machine check each. Each big miss becomes one learning-log row through
tools/incident_log.py, and actual/expected per lane is saved to calibration.json so the next night's
expectations are planned from real overnight results instead of daytime rates.
"""
from __future__ import annotations

import argparse, csv, datetime as dt, glob, json, os, plistlib, re, shutil, statistics, subprocess, sys, time
from collections import Counter, defaultdict
from pathlib import Path

Q = Path(os.environ.get("AQ_ROOT") or os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")
sys.path.insert(0, str(Q / "tools"))
import morning_report_doc as mrd  # noqa: E402  shared helpers, single implementation

ET = mrd.ET
REPORTS = Q / "reports"
EXP_DIR = Q / "state" / "prenight_expectations"
FIX_DIR = Q / "state" / "prenight"
URL_FILE = REPORTS / "prenight-report-latest-url.txt"
LA = Path.home() / "Library" / "LaunchAgents"
LANE_NAMES = {"headless": "Codex CLI", "cloud": "Codex Cloud", "claude": "Claude Code", "gemini": "Gemini (Antigravity)",
              "screen": "Screen (Codex computer use)", "browser": "Browser lane", "browser-parallel": "Browser lane",
              "desktop": "Screen (Codex computer use)"}
CAP_FILES = {"cloud": "CLOUD_CAP", "claude": "CLAUDE_CAP", "gemini": "GEMINI_CAP", "browser-parallel": "BP_CAP"}
STATE_PRE = Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue") / "state" / "prenight"
HANDOFF_BOTS = ("Instinct", "Dots", "Muse")
OWNER = "rodneyg"
BIG_MISS_RATIO = 0.5


def now_et() -> dt.datetime:
    return dt.datetime.now(ET)


def _read(p: Path, n: int = 200000) -> str:
    try:
        return p.read_text(errors="ignore")[:n]
    except OSError:
        return ""


def _first(p: Path) -> str:
    t = _read(p, 4000).strip().splitlines()
    for line in t:
        if line.strip() and not line.startswith("#"):
            return line.strip()
    return ""


def _int(s, d=0):
    try:
        return int(str(s).strip())
    except (TypeError, ValueError):
        return d


def _alive(pid) -> bool:
    try:
        os.kill(int(str(pid).strip().splitlines()[0]), 0)
        return True
    except (OSError, ValueError, IndexError):
        return False


def _sh(cmd, timeout=40) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:  # noqa: BLE001
        return ""


def events_since(since: dt.datetime, max_bytes: int = 12_000_000):
    """events.log rows (ts, source, kind, detail) at or after since. Reads only the tail of the file."""
    p = Q / "events.log"
    out = []
    try:
        size = p.stat().st_size
        with p.open("rb") as fh:
            fh.seek(max(0, size - max_bytes))
            data = fh.read().decode("utf-8", "ignore")
    except OSError:
        return out
    key = since.strftime("%Y-%m-%d %H:%M:%S")
    for line in data.splitlines():
        if len(line) < 20 or not line[:4].isdigit() or line[:19] < key or line[10] != " ":
            continue
        parts = line.split("\t", 3)
        if len(parts) >= 3:
            out.append((line[:19], parts[1], parts[2], parts[3] if len(parts) > 3 else ""))
    return out


# ---------------------------------------------------------------- tickets and lanes

def launched_names() -> dict:
    names = {}
    for r in mrd.tsv(Q / "dispatch" / "launched.tsv"):
        if len(r) >= 2:
            names[r[0]] = r[1]
    return names


def lane_of_folder(folder: str) -> str:
    if not folder:
        return "headless"
    cands = [Path(folder), Q / "completed" / Path(folder).name, Q / "failed" / Path(folder).name,
             Q / "parked" / Path(folder).name, Q / "ready" / Path(folder).name]
    for c in cands:
        orig = _first(c / "LANE.original")
        lane = orig or _first(c / "LANE")
        if lane:
            return lane.lower()
    return "headless"


def ticket_stats(start: dt.datetime, end: dt.datetime, names: dict | None = None) -> dict:
    names = names or launched_names()
    c = mrd.collect(mrd.Window(start, end), names)
    finished_bases, lane_fin, lane_pass, mins = set(), defaultdict(set), defaultdict(set), defaultdict(list)
    for r in mrd.tsv(Q / "dispatch" / "outcomes.tsv"):
        if len(r) < 7:
            continue
        fin = mrd.parse_ts(r[2])
        if not mrd.Window(start, end).has(fin):
            continue
        base = r[0].split(".")[0]
        lane = lane_of_folder(names.get(r[0]) or names.get(base) or "")
        lane = "screen" if lane in ("desktop",) else lane
        finished_bases.add(base)
        lane_fin[lane].add(base)
        if r[6].strip().upper() == "PASS":
            lane_pass[lane].add(base)
            st = mrd.parse_ts(r[1])
            if st and fin:
                mins[lane].append(max(1.0, (fin - st).total_seconds() / 60))
    verified = {x["base"] for x in c["verified"]}
    return {"attempts": c["attempts"], "finished_tickets": len(finished_bases), "verified_tickets": len(verified),
            "verdicts": dict(c["verdicts"]), "lane_finished": {k: len(v) for k, v in lane_fin.items()},
            "lane_verified": {k: len(v) for k, v in lane_pass.items()},
            "lane_median_min": {k: round(statistics.median(v), 1) for k, v in mins.items() if v},
            "codex_launches": c.get("codex_launches", 0), "recovered": len(c["recovered"])}


def gh_prs(start: dt.datetime, end: dt.datetime) -> dict:
    """PRs opened and merged in [start, end) across OWNER repos (GitHub search, UTC bounds)."""
    s = start.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    e = end.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = {"opened": None, "opened_merged": None, "merged": None, "by_repo_merged": {}, "error": ""}
    def search(q):
        raw = _sh(["gh", "api", "-X", "GET", "search/issues", "--paginate", "-f", f"q={q}", "-f", "per_page=100",
                   "--jq", ".items[] | [.repository_url, (.number|tostring), (.pull_request.merged_at // \"\")] | @tsv"], 90)
        return [l.split("\t") for l in raw.splitlines() if l.strip()]
    try:
        opened = search(f"is:pr owner:{OWNER} created:{s}..{e}")
        merged = search(f"is:pr owner:{OWNER} merged:{s}..{e}")
        out["opened"] = len(opened)
        out["opened_merged"] = sum(1 for r in opened if len(r) > 2 and r[2])
        out["merged"] = len(merged)
        out["by_repo_merged"] = dict(Counter(r[0].rsplit("/", 1)[-1] for r in merged).most_common(12))
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"[:160]
    if out["opened"] == 0 and out["merged"] == 0 and not _sh(["gh", "auth", "status"], 20):
        out["error"] = "gh not signed in or offline"
    return out


def pr_merged(repo: str, number: int) -> bool | None:
    raw = _sh(["gh", "pr", "view", str(number), "-R", repo, "--json", "state,mergedAt"], 40)
    try:
        d = json.loads(raw)
        return bool(d.get("mergedAt"))
    except ValueError:
        return None


def delegation_stats(day: dt.date) -> dict:
    rows = mrd.tsv(Q / "state" / "delegation_log.tsv")
    if not rows:
        return {"finished": 0, "success": 0, "pending": [], "by_bot": {}}
    hdr = rows[0]
    ix = {h: i for i, h in enumerate(hdr)}
    last = {}
    for r in rows[1:]:
        if len(r) < len(hdr) - 2:
            continue
        last[r[ix["id"]]] = r
    fin = succ = 0
    pend, by_bot = [], defaultdict(Counter)
    for did, r in last.items():
        out = r[ix["outcome"]].strip().lower()
        bot = r[ix["bot"]].strip()
        by_bot[bot][out] += 1
        rec = (r[ix.get("recorded_at", ix["date_et"])] if "recorded_at" in ix else r[ix["date_et"]])[:10]
        if out in ("success", "partial", "failed") and rec == day.isoformat():
            fin += 1
            succ += out == "success"
        if out == "pending":
            pend.append((did, bot, r[ix["task"]][:110]))
    return {"finished": fin, "success": succ, "pending": pend, "by_bot": {k: dict(v) for k, v in by_bot.items()}}


def cap_of(lane: str) -> int | None:
    if lane == "headless":  # effective local Codex cap is computed each pass (base 16, max 20, load-reduced)
        for line in _read(Q / "dispatch" / "capacity.state", 4000).splitlines():
            if line.startswith("HEADLESS_CAP="):
                return _int(line.split("=", 1)[1], None)
    f = CAP_FILES.get(lane)
    if not f:
        return None
    v = _first(Q / f)
    return _int(v, None) if v else None


def live_in(lane: str) -> int:
    root = Q / {"cloud": "cloud", "gemini": "gemini", "claude": "claude"}.get(lane, "headless")
    n = 0
    for p in root.glob("*.pid"):
        if _alive(_read(p, 100)):
            n += 1
    return n


def ready_by_lane(now: dt.datetime) -> dict:
    by, a_list = Counter(), []
    for e in (Q / "ready").iterdir() if (Q / "ready").is_dir() else []:
        if not e.is_dir() or not e.name.startswith("T-") or (e / "HOLD").exists():
            continue
        nb = mrd.parse_ts(_first(e / "NOT_BEFORE")) if (e / "NOT_BEFORE").exists() else None
        if nb and nb > now + dt.timedelta(hours=9):
            continue
        lane = (_first(e / "LANE") or "headless").lower()
        by[lane] += 1
        v = _first(e / "VALUE") or "?"
        a_list.append((v, lane, mrd.short(e.name)))
    order = {"A": 0, "B": 1, "C": 2, "D": 3}
    return {"by_lane": dict(by), "top": sorted(a_list, key=lambda x: (order.get(x[0], 9), x[2]))[:10], "total": sum(by.values())}


# ---------------------------------------------------------------- health

def health() -> dict:
    h = {}
    l1, l5, l15 = os.getloadavg()
    cores = os.cpu_count() or 1
    h.update(load1=round(l1, 1), load5=round(l5, 1), load15=round(l15, 1), cores=cores)
    m = re.search(r"free percentage:\s*(\d+)%", _sh(["memory_pressure", "-Q"], 20))
    h["mem_free_pct"] = int(m.group(1)) if m else None
    m = re.search(r"used = ([\d.]+)M", _sh(["sysctl", "vm.swapusage"], 10))
    h["swap_used_mb"] = float(m.group(1)) if m else None
    try:
        h["disk_free_gb"] = round(shutil.disk_usage(str(Path.home())).free / 1e9, 1)
    except OSError:
        h["disk_free_gb"] = None
    spot = 0.0
    n_md = 0
    for line in _sh(["ps", "-axo", "%cpu=,comm="], 20).splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and re.search(r"/(mds|mds_stores|mdworker|mdworker_shared)$|^(mds|mdworker)", parts[1]):
            try:
                spot += float(parts[0]); n_md += 1
            except ValueError:
                pass
    h["spotlight_cpu"] = round(spot, 1)
    h["spotlight_procs"] = n_md
    h["stall_flag"] = (Q / "ALERT-STALL.flag").exists()
    h["stall_text"] = " ".join(_read(Q / "ALERT-STALL.txt", 2000).splitlines()[1:2]) if h["stall_flag"] else ""
    cap = {}
    for line in _read(Q / "dispatch" / "capacity.state", 4000).splitlines():
        if "=" in line:
            k, v = line.split("=", 1); cap[k] = v
    h["capacity_state"] = cap.get("HEADLESS_STATE", "")
    h["headless_effective_cap"] = cap.get("HEADLESS_CAP", "")
    return h


def launchd_audit(since: dt.datetime | None = None) -> dict:
    """Every com.rodney* LaunchAgent: loaded, last exit, ran since `since`, overdue interval jobs."""
    listing = {}
    for l in _sh(["launchctl", "list"], 20).splitlines()[1:]:
        p = l.split("\t")
        if len(p) == 3:
            listing[p[2]] = (p[0], p[1])
    ev_sources = Counter(e[1] for e in events_since(since)) if since else Counter()
    rows = []
    now = time.time()
    recent = {e[1] for e in events_since(now_et() - dt.timedelta(minutes=10), 3_000_000)}
    for f in sorted(LA.glob("com.rodney*.plist")):
        try:
            d = plistlib.load(open(f, "rb"))
        except Exception:  # noqa: BLE001
            continue
        lab = d.get("Label") or f.stem
        iv = d.get("StartInterval")
        logs = [x for x in (d.get("StandardOutPath"), d.get("StandardErrorPath")) if x]
        mt = max([os.path.getmtime(x) for x in logs if os.path.exists(x)] or [0])
        st = listing.get(lab)
        short = lab.rsplit(".", 1)[-1]
        ran = bool(since) and (mt >= since.timestamp() or ev_sources.get(short, 0) > 0)
        overdue = bool(st) and bool(iv) and iv <= 3600 and not d.get("WatchPaths") and since is not None \
            and (now - since.timestamp()) > iv * 2 + 120 and not ran and st[0] == "-"
        rows.append({"label": lab, "short": short, "loaded": bool(st), "pid": st[0] if st else "",
                     "exit": st[1] if st else "", "interval": iv, "keepalive": bool(d.get("KeepAlive")),
                     "ran_since": ran, "overdue": overdue, "plist_mtime": f.stat().st_mtime,
                     "log_mtime": mt})
    return {"jobs": rows,
            "failing": [r for r in rows if r["loaded"] and r["exit"] not in ("0", "", "-") and r["pid"] == "-"],
            # A KeepAlive job between passes briefly shows no pid; count it down only with no events for 10 minutes.
            "keepalive_down": [r for r in rows if r["loaded"] and r["keepalive"] and r["pid"] == "-"
                               and r["short"] not in recent and time.time() - r["log_mtime"] > 600],
            "overdue": [r for r in rows if r["overdue"]],
            "not_loaded_new": [r for r in rows if not r["loaded"] and now - r["plist_mtime"] < 86400]}


def resume_check(day: str | None = None, now: dt.datetime | None = None) -> dict:
    now = now or now_et()
    day = day or now.strftime("%Y%m%d")
    logs = sorted((Q / "state").glob(f"resume-*-{day}.log"))
    out = {"resume_log": str(logs[-1]) if logs else "", "resumed_at": None, "paused_now": (Q / "PAUSED").exists()}
    if not logs:
        return out
    m = re.search(r"at (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) ET", _read(logs[-1]))
    if not m:
        return out
    since = dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET)
    out["resumed_at"] = since
    ev = events_since(since)
    out["dispatch_passes"] = sum(1 for e in ev if e[1] == "dispatcher" and e[2] == "launchd-pass")
    out["watchdog_passes"] = sum(1 for e in ev if e[1] == "watchdog" and e[2] == "pass")
    out["guardian_passes"] = sum(1 for e in ev if e[1] == "guardian" and e[2] == "launchd-pass")
    out["paused_deferrals_after"] = sum(1 for e in ev if e[2] == "dispatch-deferred" and e[3].strip() == "PAUSED")
    launches = [r for r in mrd.tsv(Q / "dispatch" / "launched.tsv") if len(r) >= 3 and (mrd.parse_ts(r[2]) or since) > since]
    out["launches"] = len(launches)
    names = launched_names()
    lanes = Counter(lane_of_folder(r[1]) for r in launches)
    out["launch_lanes"] = dict(lanes)
    outs, first_pass = [], None
    for r in mrd.tsv(Q / "dispatch" / "outcomes.tsv"):
        if len(r) < 7:
            continue
        fin = mrd.parse_ts(r[2])
        if fin and fin > since:
            outs.append(r)
            if r[6].strip().upper() == "PASS" and (first_pass is None or fin < first_pass[0]):
                first_pass = (fin, mrd.short(Path(names.get(r[0], r[0])).name))
    out["outcomes"] = len(outs)
    out["passes"] = sum(1 for r in outs if r[6].strip().upper() == "PASS")
    out["first_pass"] = first_pass
    out["launchd"] = launchd_audit(since)
    return out


# ---------------------------------------------------------------- safe fixes before delivery

def fixes_path(now: dt.datetime) -> Path:
    return FIX_DIR / f"fixes-{now:%Y%m%d}.tsv"


def record_fix(now: dt.datetime, what: str, evidence: str) -> None:
    FIX_DIR.mkdir(parents=True, exist_ok=True)
    with fixes_path(now).open("a") as fh:
        fh.write(f"{now_et():%Y-%m-%d %H:%M} ET\t{mrd.clean(what)}\t{mrd.clean(evidence)}\n")


def safe_fixes(now: dt.datetime, audit: dict) -> list[str]:
    """Only reversible, in-authority fixes: kickstart an overdue loaded interval job or a down KeepAlive job.
    Never deletes, never unloads, never touches money, sends or credentials."""
    done = []
    uid = os.getuid()
    for r in audit.get("overdue", []) + audit.get("keepalive_down", []):
        rc = subprocess.run(["launchctl", "kickstart", f"gui/{uid}/{r['label']}"], capture_output=True, text=True).returncode
        msg = f"kickstarted {r['short']} (interval {r['interval']}s, no run since resume or KeepAlive down) rc={rc}"
        record_fix(now, msg, "launchctl kickstart")
        done.append(msg)
    return done


def fixes_today(now: dt.datetime) -> list[list[str]]:
    return [r for r in mrd.tsv(fixes_path(now)) if len(r) >= 2]


# ---------------------------------------------------------------- comms, security, learning

def comms() -> dict:
    out = {}
    try:
        out["coverage"] = json.loads(_read(Q / "state" / "comms-coverage.json"))
    except ValueError:
        out["coverage"] = {}
    out["linkedin_last_read"] = _first(Q / "state" / "linkedin-last-read.txt")
    flags = []
    for f in sorted(Q.glob("ALERT-*.flag")):
        name = f.stem.replace("ALERT-", "")
        txt = _read(Q / f"ALERT-{name}.txt", 3000).splitlines()
        flags.append((name, dt.datetime.fromtimestamp(f.stat().st_mtime, ET), (txt[1] if len(txt) > 1 else (txt[0] if txt else ""))[:160]))
    out["flags"] = flags
    return out


SEC_RX = re.compile(r"\b(credentials?|tokens?|secrets?|exposure|exposed|leak(ed|s)?|security incident|api keys?|private key|revok\w*|rotat\w*)\b", re.I)
SEC_SKIP = re.compile(r"passwordless|sign-?in needed|cannot complete lastpass|security-sensitive pr", re.I)


def security(exp: dict | None = None) -> list[str]:
    seen = {}
    for line in _read(Q / "state" / "postmortems.jsonl", 30_000_000).splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        blob = f"{r.get('component','')} {r.get('symptom','')}"
        if r.get("id") and SEC_RX.search(blob) and not SEC_SKIP.search(blob):
            seen[r.get("id")] = r
    L = []
    for pid, r in seen.items():
        if str(r.get("status", "open")).lower() not in ("resolved", "fixed", "closed"):
            L.append(f"{pid} ({r.get('opened_at','')[:10]}): {mrd.clean(r.get('component',''))[:60]}: {mrd.clean(r.get('symptom',''))[:120]}")
    for item in (exp or {}).get("open_incidents", []):
        L.append(f"{item.get('id')}: {item.get('summary')} (status as found: {item.get('status')})")
    return L


def learning(day: dt.date) -> dict:
    rows = mrd.tsv(Q / "state" / "learning_log.tsv")
    hdr = rows[0] if rows else []
    ix = {h: i for i, h in enumerate(hdr)}
    cur = {}
    for r in rows[1:]:  # append-only log: the latest revision of each L-#### wins
        if "lid" in ix and len(r) > ix.get("verify_status", 0):
            cur[r[ix["lid"]]] = r
    first_seen = {}
    for r in rows[1:]:
        if "lid" in ix and len(r) > ix.get("recorded_at", 0):
            first_seen.setdefault(r[ix["lid"]], r[ix["recorded_at"]])
    today = [(lid, r[ix["title"]][:110], r[ix["verify_status"]]) for lid, r in cur.items()
             if first_seen.get(lid, "").startswith(day.isoformat())]
    start = dt.datetime.combine(day, dt.time(0, 0), ET)
    ev = events_since(start)
    lessons = sum(1 for e in ev if e[2] == "dispatch-lessons-retrieved")
    launches = sum(1 for e in ev if e[2] == "dispatch-launched")
    reroutes = Counter(e[2] for e in ev if re.search(r"reroute|rerouted|lesson-route|route-change|skip-apply", e[2]))
    pms = {}
    for line in _read(Q / "state" / "postmortems.jsonl", 60_000_000).splitlines():
        if day.isoformat() not in line:
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("id"):
            pms[r["id"]] = r  # append-update: last record per id wins
    pm_open = sum(1 for r in pms.values() if str(r.get("opened_at", "")).startswith(day.isoformat()))
    pm_res = sum(1 for r in pms.values() if str(r.get("status", "")).lower() in ("resolved", "fixed", "closed")
                 and day.isoformat() in str(r.get("resolved_at", "") or r.get("updated_at", "")))
    return {"today": today, "lessons_retrieved": lessons, "launches": launches, "reroutes": dict(reroutes),
            "pm_opened": pm_open, "pm_resolved": pm_res}


# ---------------------------------------------------------------- expectations

def exp_path(day: dt.date) -> Path:
    return EXP_DIR / f"{day.isoformat()}.json"


def calibration() -> dict:
    try:
        return json.loads(_read(EXP_DIR / "calibration.json"))
    except ValueError:
        return {}


def prior_night(now: dt.datetime) -> tuple[dt.datetime, dt.datetime]:
    s = (now - dt.timedelta(days=1)).replace(hour=21, minute=30, second=0, microsecond=0)
    return s, s.replace(hour=6, minute=0) + dt.timedelta(days=1)


def build_expectations(now: dt.datetime, extra: dict | None = None) -> dict:
    """Plan tonight from last night's measured per-lane results (same clock window), scaled to tonight's
    hours and corrected by calibration.json (actual/expected from earlier mornings). A lane with no
    overnight history falls back to half its daytime rate. Lanes out of quota are planned at zero."""
    start = now
    end = (now + dt.timedelta(days=1)).replace(hour=6, minute=0, second=0, microsecond=0)
    hours = max(1.0, (end - start).total_seconds() / 3600)
    names = launched_names()
    ps, pe = prior_night(now)
    prior_h = (pe - ps).total_seconds() / 3600
    prior = ticket_stats(ps, pe, names)
    day = ticket_stats(now - dt.timedelta(hours=12), now, names)
    rb = ready_by_lane(now)
    cal = calibration()
    lr = cal.get("lane_ratio", {})
    claude_out = ""
    try:
        cu = json.loads(_read(Q / "state" / "claude-usage-latest.json")).get("parsed", {})
        if (cu.get("week_pct") or 0) >= 95:
            claude_out = f"weekly Claude use {cu.get('week_pct')}%, resets {cu.get('week_reset')}"
    except ValueError:
        pass
    lanes = {}
    for lane in sorted(set(prior["lane_verified"]) | set(day["lane_verified"]) | set(rb["by_lane"]) | {"headless", "cloud", "gemini", "claude"}):
        ratio = float(lr.get(lane, 1.0))
        pn = prior["lane_verified"].get(lane, 0)
        if pn:
            exp = int(round(pn * hours / prior_h * ratio))
            basis = f"last night {pn} verified in {prior_h:.1f} h, scaled to {hours:.1f} h, x{ratio:.2f} calibration"
        else:
            dn = day["lane_verified"].get(lane, 0)
            exp = int(round(dn / 12.0 * hours * 0.5 * ratio))
            basis = f"no overnight history; half of daytime rate ({dn} in 12 h), x{ratio:.2f} calibration"
        if lane == "claude" and claude_out:
            exp, basis = 0, f"planned at 0: {claude_out}"
        lanes[lane] = {"expected_verified": exp, "basis": basis + f"; ready now {rb['by_lane'].get(lane, 0)}"}
    pprs = gh_prs(ps, pe)
    pr_ratio = float(cal.get("pr_ratio", 1.0))
    scale = hours / prior_h * pr_ratio
    e = {"schema": 1, "date": now.date().isoformat(), "written_at": now.isoformat(timespec="minutes"),
         "window_start": start.isoformat(timespec="minutes"), "window_end": end.isoformat(timespec="minutes"),
         "lanes": lanes,
         "prs": {"expected_opened": int(round((pprs.get("opened") or 0) * scale)),
                 "expected_merged": int(round((pprs.get("merged") or 0) * scale)),
                 "basis": f"last night opened {pprs.get('opened')} merged {pprs.get('merged')} in {prior_h:.1f} h, scaled to {hours:.1f} h, x{pr_ratio:.2f}"},
         "uptime": {"expected_pct": 95, "measure": "share of 5-minute buckets in the window with at least one dispatcher launchd-pass event",
                    "last_night_pct": uptime_pct(ps, pe)},
         "key_items": [], "open_incidents": [], "notes": ""}
    if extra:
        for k, v in extra.items():
            e[k] = v
        apply_overrides(e)
    return e


def write_expectations(now: dt.datetime, force: bool = False, extra: dict | None = None) -> Path:
    p = exp_path(now.date())
    if p.exists() and not force:
        return p
    EXP_DIR.mkdir(parents=True, exist_ok=True)
    e = build_expectations(now, extra)
    if p.exists():  # keep hand-set items when regenerating numbers
        old = json.loads(_read(p) or "{}")
        for k in ("key_items", "open_incidents", "notes", "cos_snapshot", "lane_notes", "manual_overrides", "priorities", "ladder", "revenue_links", "targets_10x", "morning_approval_batch", "prs_override", "agent_assignments"):
            if old.get(k):
                e[k] = old[k]
        shutil.copy2(p, p.with_suffix(f".json.bak-{now:%H%M}"))
    apply_overrides(e)
    p.write_text(json.dumps(e, indent=1) + "\n")
    return p


def apply_overrides(e: dict) -> None:
    """manual_overrides.lanes.<lane> = {"expected_verified": N, "why": "..."}: a judged plan beats the formula,
    and the reason is kept next to the number so the morning comparison can tell which one missed."""
    for lane, o in (e.get("manual_overrides") or {}).get("lanes", {}).items():
        d = e["lanes"].setdefault(lane, {"expected_verified": 0, "basis": ""})
        if "formula" not in d:
            d["formula"] = d.get("expected_verified", 0)
        d["expected_verified"] = int(o["expected_verified"])
        d["basis"] = f"manual {o['expected_verified']} ({o.get('why', '')}); formula said {d['formula']}: {d.get('basis', '')}"[:400]


def load_expectations(day: dt.date) -> dict | None:
    try:
        return json.loads(_read(exp_path(day)))
    except ValueError:
        return None


# ---------------------------------------------------------------- morning comparison

def uptime_pct(start: dt.datetime, end: dt.datetime) -> float | None:
    ev = [e for e in events_since(start, 25_000_000) if e[1] == "dispatcher" and e[2] == "launchd-pass" and e[0] < end.strftime("%Y-%m-%d %H:%M:%S")]
    n = max(1, int((end - start).total_seconds() // 300))
    hit = set()
    for e in ev:
        t = dt.datetime.strptime(e[0], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET)
        hit.add(int((t - start).total_seconds() // 300))
    return round(100.0 * len([b for b in hit if 0 <= b < n]) / n, 1)


def check_item(item: dict, start: dt.datetime, end: dt.datetime, stats: dict) -> tuple[bool | None, str]:
    c = item.get("check") or {}
    t = c.get("type")
    try:
        if t == "pr_merged":
            m = pr_merged(c["repo"], int(c["number"]))
            return m, f"{c['repo']}#{c['number']} merged={m}"
        if t == "lane_verified_min":
            got = stats["lane_verified"].get(c["lane"], 0)
            return got >= int(c["min"]), f"{c['lane']} verified {got} (needed {c['min']})"
        if t == "launchd_ran":
            p = LA / f"{c['label']}.plist"
            d = plistlib.load(open(p, "rb"))
            logs = [x for x in (d.get("StandardOutPath"), d.get("StandardErrorPath")) if x and os.path.exists(x)]
            mt = max([os.path.getmtime(x) for x in logs] or [0])
            return mt >= start.timestamp(), f"{c['label']} last log write {dt.datetime.fromtimestamp(mt, ET):%m-%d %H:%M} ET" if mt else f"{c['label']} never wrote a log"
        if t == "event_since":
            hits = [e for e in events_since(start, 25_000_000) if e[0] < end.strftime("%Y-%m-%d %H:%M:%S")
                    and (not c.get("source") or e[1] == c["source"]) and re.search(c["kind_re"], e[2]) and re.search(c.get("detail_re", "."), e[3])]
            return bool(hits), f"{len(hits)} matching events" + (f", last {hits[-1][0]}" if hits else "")
        if t == "outbox_pending_max":
            ev = [e for e in events_since(end - dt.timedelta(hours=2), 25_000_000) if e[2] == "google-outbox-flush" and e[0] < end.strftime("%Y-%m-%d %H:%M:%S")]
            m = re.search(r"pending=(\d+)", ev[-1][3]) if ev else None
            if not m:
                return None, "no google-outbox-flush event near the window end"
            return int(m.group(1)) <= int(c["max"]), f"pending={m.group(1)} (target <= {c['max']})"
        if t == "file_mtime_since":  # the file was written inside the window, and recently before its end
            f = Q / c["path"]
            mt = f.stat().st_mtime if f.exists() else 0
            fresh = mt >= start.timestamp() and (end.timestamp() - mt) <= float(c.get("max_age_min", 10**6)) * 60
            return fresh, f"{c['path']} last written {dt.datetime.fromtimestamp(mt, ET):%m-%d %H:%M} ET" if mt else f"{c['path']} missing"
        if t == "verified_name_min":  # verified tickets in the window whose name matches a regex (e.g. apply-auto)
            rx = re.compile(c["name_re"], re.I)
            got = sum(1 for x in mrd.collect(mrd.Window(start, end), launched_names())["verified"] if rx.search(x.get("name", "")))
            return got >= int(c["min"]), f"{got} verified matching /{c['name_re']}/ (target {c['min']})"
        if t == "prs_merged_min":  # merged PRs in the window across the listed repos (GitHub search)
            pr = gh_prs(start, end)
            if pr.get("merged") is None:
                return None, f"GitHub unavailable ({pr.get('error')})"
            got = sum(v for k, v in pr["by_repo_merged"].items() if k.split("/")[-1].lower() in {r.lower() for r in c["repos"]})
            return got >= int(c["min"]), f"{got} merged in {', '.join(c['repos'])} (target {c['min']})"
        if t == "file_count_min":  # artifacts written in the window under a glob (count from a JSON list key if given)
            n = 0
            for f in glob.glob(str(Q / c["glob"])):
                if os.path.getmtime(f) < start.timestamp():
                    continue
                if c.get("list_key"):
                    v = json.loads(_read(Path(f)) or "{}").get(c["list_key"]) or []
                    n += len(v) if isinstance(v, list) else 0
                else:
                    n += 1
            return n >= int(c["min"]), f"{n} counted under {c['glob']} (target {c['min']})"
        if t == "file_json":
            d = json.loads(_read(Q / c["path"]))
            v = d
            for k in c["key"].split("."):
                v = v.get(k) if isinstance(v, dict) else None
            ok = (v is not None) if "equals" not in c else (str(v) == str(c["equals"]))
            return ok, f"{c['path']}:{c['key']}={str(v)[:60]}"
    except Exception as exc:  # noqa: BLE001
        return None, f"check error {type(exc).__name__}: {str(exc)[:80]}"
    return None, "no machine check"


def compare(day: dt.date, learn: bool = False, now: dt.datetime | None = None) -> dict | None:
    exp = load_expectations(day)
    if not exp:
        return None
    start = dt.datetime.fromisoformat(exp["window_start"])
    end = min(dt.datetime.fromisoformat(exp["window_end"]), now or now_et())
    stats = ticket_stats(start, end)
    prs = gh_prs(start, end)
    up = uptime_pct(start, end)
    rows, misses = [], []
    for lane, d in sorted(exp.get("lanes", {}).items()):
        want = int(d.get("expected_verified", 0))
        got = stats["lane_verified"].get(lane, 0)
        rows.append({"what": f"{LANE_NAMES.get(lane, lane)} verified tickets", "expected": want, "actual": got, "delta": got - want})
        if want >= 3 and got < want * BIG_MISS_RATIO:
            misses.append((f"{LANE_NAMES.get(lane, lane)} verified {got} of {want} expected overnight", lane))
    pe = exp.get("prs", {})
    for k, label in (("opened", "PRs opened"), ("merged", "PRs merged")):
        want = int(pe.get(f"expected_{k}", 0))
        got = prs.get(k)
        rows.append({"what": label, "expected": want, "actual": got, "delta": None if got is None else got - want})
        if got is not None and want >= 3 and got < want * BIG_MISS_RATIO:
            misses.append((f"{label} {got} of {want} expected overnight", "prs"))
    uw = exp.get("uptime", {}).get("expected_pct", 95)
    rows.append({"what": "Dispatcher uptime %", "expected": uw, "actual": up, "delta": None if up is None else round(up - uw, 1)})
    if up is not None and up < uw - 10:
        misses.append((f"Dispatcher uptime {up}% vs {uw}% expected", "uptime"))
    items = []
    for it in exp.get("key_items", []):
        ok, ev = check_item(it, start, end, stats)
        items.append({"name": it.get("name"), "met": ok, "evidence": ev, "owner": it.get("owner", "")})
        if ok is False:
            misses.append((f"Key item not finished: {it.get('name')} ({ev})", "key"))
    res = {"date": day.isoformat(), "window": f"{start:%a %I:%M %p} to {end:%a %I:%M %p} ET", "rows": rows, "items": items,
           "misses": [m[0] for m in misses], "learning_ids": [], "stats": stats}
    marker = EXP_DIR / f"{day.isoformat()}.compare.json"
    prior = json.loads(_read(marker) or "{}") if marker.exists() else {}
    if learn and not prior.get("learning_ids"):
        for text, kind in misses:
            lid = log_miss(day, text, kind)
            if lid:
                res["learning_ids"].append(lid)
        update_calibration(exp, stats, prs)
    elif prior.get("learning_ids"):
        res["learning_ids"] = prior["learning_ids"]
    if learn or not marker.exists():
        marker.write_text(json.dumps(res, indent=1, default=str) + "\n")
    return res


def log_miss(day: dt.date, text: str, kind: str) -> str:
    tool = Q / "tools" / "incident_log.py"
    if not tool.exists():
        return ""
    args = ["/usr/bin/python3", str(tool), "--queue", str(Q), "record", "--title", f"Overnight miss {day.isoformat()}: {text}"[:180],
            "--area", "overnight-planning", "--occurred-at", f"{(day + dt.timedelta(days=1)).isoformat()} 06:00",
            "--keywords", f"overnight,{kind},prenight",
            "--root-cause", "UNKNOWN (found by the morning comparison against the pre-night expectations; the owning lane investigates)",
            "--why-not-caught", "Only measured at the morning comparison; no overnight alert fired for this shortfall",
            "--fix", "Pre-night planning now uses calibration.json (actual over expected per lane) so the next expectation reflects this result; owning lane to find the cause",
            "--confidence", "low", "--verify-status", "pending", "--no-link", "--written-by", "prenight_report.py compare",
            "--evidence", str(EXP_DIR / f"{day.isoformat()}.compare.json")]
    r = subprocess.run(args, capture_output=True, text=True, timeout=60)
    m = re.search(r"L-\d{4,}", r.stdout + r.stderr)
    return m.group(0) if m else ""


def update_calibration(exp: dict, stats: dict, prs: dict) -> None:
    cal = calibration()
    lr = cal.get("lane_ratio", {})
    for lane, d in exp.get("lanes", {}).items():
        want = int(d.get("expected_verified", 0))
        got = stats["lane_verified"].get(lane, 0)
        if want > 0:
            old = float(lr.get(lane, 1.0))
            # Expected was planned with `old`; scale it by what actually happened and smooth.
            lr[lane] = round(max(0.1, min(1.5, 0.5 * old + 0.5 * old * got / want)), 3)  # old defaults to 1.0
    cal["lane_ratio"] = lr
    pe = exp.get("prs", {})
    if pe.get("expected_merged") and prs.get("merged") is not None:
        old = float(cal.get("pr_ratio", 1.0))
        cal["pr_ratio"] = round(max(0.1, min(1.5, 0.5 * old + 0.5 * old * prs["merged"] / pe["expected_merged"])), 3)
    cal["updated_at"] = now_et().isoformat(timespec="minutes")
    cal.setdefault("history", []).append({"date": exp.get("date"), "lane_verified": stats["lane_verified"], "prs_merged": prs.get("merged")})
    cal["history"] = cal["history"][-30:]
    (EXP_DIR / "calibration.json").write_text(json.dumps(cal, indent=1) + "\n")


def approval_batch_lines(now: dt.datetime) -> list[str]:
    """Top of the morning card (Rodney 8:51 PM ET Dec 4: one morning approval batch first). Reads last night's
    expectations morning_approval_batch plus state/morning_approval_batch.json (written by Launch Lead, Jobs, Content
    Engine or the Chief of Staff). Read only: nothing here sends; every item waits for Rodney's own OK."""
    day = (now - dt.timedelta(days=1)).date()
    exp = load_expectations(day) or {}
    items = list(exp.get("morning_approval_batch") or [])
    try:
        live = json.loads(_read(Q / "state" / "morning_approval_batch.json") or "{}")
        items += [x for x in live.get("items", []) if x not in items]
    except ValueError:
        pass
    if not items:
        return []
    L = ["APPROVAL BATCH FOR RODNEY (one reply covers all; nothing below has been sent)"]
    for i, x in enumerate(items, 1):
        if isinstance(x, dict):
            L.append(f"{i}. {x.get('what', '')} | owner {x.get('owner', '?')} | file {x.get('file', '?')} | status {x.get('status', 'held')}")
        else:
            L.append(f"{i}. {x}")
    return L + [""]


def compare_lines(now: dt.datetime, learn: bool = False) -> list[str]:
    """Section text for the morning card: last night's expectations vs actual."""
    day = (now - dt.timedelta(days=1)).date()
    res = compare(day, learn=learn, now=now)
    if res is None:
        return [f"No pre-night expectations file for {day.isoformat()} ({exp_path(day)}). Nothing to compare."]
    L = [f"Window {res['window']}. Expectations: {exp_path(day)}."]
    for r in res["rows"]:
        d = r["delta"]
        L.append(f"- {r['what']}: expected {r['expected']}, actual {r['actual'] if r['actual'] is not None else 'unknown'}"
                 + (f", delta {d:+}" if isinstance(d, (int, float)) else ""))
    for it in res["items"]:
        mark = "MET" if it["met"] else ("NOT MET" if it["met"] is False else "UNKNOWN")
        L.append(f"- Key item {mark}: {it['name']} ({it['evidence']})")
    if res["misses"]:
        L.append("Big misses: " + "; ".join(res["misses"]))
        L.append("Learning log rows: " + (", ".join(res["learning_ids"]) or "not written yet (written by the 6:30 AM run)"))
    else:
        L.append("Big misses: none.")
    return L


# ---------------------------------------------------------------- the card

def _pct(a, b):
    return mrd.pct(a, b)


RUNGS = ("P1 Revenue", "P2 Jobs", "P3 Products", "P4 Distribution")
RUNG_RX = [  # order follows rules/PRIORITY_LADDER.md (Rodney, Dec 4 8:47 PM ET: revenue first)
    ("P1 Revenue", re.compile(r"revenue|pilot|agentos|agent-os-service|docomomo|rfp|bid|proposal|stripe|pay-?link|invoice|institutional|austin|burien|checkout|offer|sales|outreach|prime|buyer|lead", re.I)),
    ("P2 Jobs", re.compile(r"job|apply|applic|interview|company-09|company-13|resume|cover-letter|recruit|take-home|linkedin-alumni", re.I)),
    ("P3 Products", re.compile(r"safedose|safe-|vouch|screenhawk|phantom|release|cws|testflight|app-store|product", re.I)),
    ("P4 Distribution", re.compile(r"content|tiktok|instagram|beehiiv|newsletter|build-in-public|clip|post-", re.I)),
]


def rung_of(name: str) -> str:
    for r, rx in RUNG_RX:
        if rx.search(name or ""):
            return r
    return "other"


def ready_by_rung(now: dt.datetime) -> Counter:
    c = Counter()
    for e in (Q / "ready").iterdir() if (Q / "ready").is_dir() else []:
        if e.is_dir() and e.name.startswith("T-") and not (e / "HOLD").exists():
            c[rung_of(e.name)] += 1
    return c


BURN_EARLY_DAYS = 1.5  # Rodney 8:52 PM ET Dec 4: burn each free agent out 1 to 2 days before its reset


def _burn(used, reset: dt.datetime | None, window_days: float, now: dt.datetime) -> tuple[str, bool | None]:
    """Pace to full burn BURN_EARLY_DAYS before reset: needed% = elapsed / (window - early)."""
    if used is None or reset is None:
        return "pace unknown", None
    elapsed = window_days - (reset - now).total_seconds() / 86400
    need = min(100.0, max(0.0, elapsed / max(0.5, window_days - BURN_EARLY_DAYS) * 100))
    ok = used >= need - 5
    return f"{used:.0f}% used vs {need:.0f}% needed now to burn out {BURN_EARLY_DAYS:g} days early ({'ON PACE' if ok else 'UNDERUSED'})", ok


def agent_usage(now: dt.datetime) -> list[dict]:
    """Usage percent, reset and burn pace per agent from the Mini's existing meters (read only).
    Mini Ops' tracker (state/free_agent_usage.json, if present) overrides or adds agents."""
    rows = []
    try:
        cx = json.loads(_read(Q / "state" / "codex-rate-limits.json"))["primary"]
        rs = dt.datetime.fromtimestamp(cx["resets_at"], ET)
        pace, ok = _burn(float(cx["used_percent"]), rs, cx.get("window_minutes", 10080) / 1440, now)
        for a in ("Codex CLI", "Codex Cloud"):
            rows.append({"agent": a, "used": cx["used_percent"], "reset": f"{rs:%a %b %d %I:%M %p} ET (shared Codex weekly limit)", "pace": pace, "ok": ok})
    except (OSError, ValueError, KeyError, TypeError):
        rows += [{"agent": a, "used": None, "reset": "unknown", "pace": "no meter read", "ok": None} for a in ("Codex CLI", "Codex Cloud")]
    try:
        cl = json.loads(_read(Q / "state" / "claude-rate-limits.json"))
        rs = dt.datetime.fromisoformat(cl["weekly_resets_at"])
        u = float(cl["weekly_used_percent"])
        pace, ok = _burn(u, rs, 7, now)
        if u >= 99:
            pace, ok = f"{u:.0f}% used, burned out {max(0, (rs - now).total_seconds() / 3600):.0f} h before reset (FULL BURN)", True
        rows.append({"agent": "Claude Code", "used": u, "reset": f"{rs:%a %b %d %I:%M %p} ET", "pace": pace, "ok": ok})
    except (OSError, ValueError, KeyError, TypeError):
        rows.append({"agent": "Claude Code", "used": None, "reset": "unknown", "pace": "no meter read", "ok": None})
    try:
        gb = json.loads(_read(Q / "state" / "grok_budget.json"))
        m = re.search(r"([\d.]+)% used, projected ([\d.]+)% at reset", " ".join(gb.get("reasons") or []))
        if m:
            rows.append({"agent": "Grok", "used": float(m.group(1)), "reset": "weekly (grok_budget.json)",
                         "pace": f"{m.group(1)}% used, projected {m.group(2)}% at reset" + (" (UNDERUSED, would not burn out early)" if float(m.group(2)) < 100 else " (ON PACE)"),
                         "ok": float(m.group(2)) >= 100})
    except (OSError, ValueError):
        pass
    for a in ("Gemini (agy)", "Muse", "Instinct", "Dots (ChatGPT)"):
        rows.append({"agent": a, "used": None, "reset": "unknown", "pace": "no usage meter on the Mini yet (Mini Ops usage tracker pending)", "ok": None})
    try:
        tr = json.loads(_read(Q / "state" / "free_agent_usage.json") or "{}").get("agents", {})
        for name, v in tr.items():
            rs = dt.datetime.fromisoformat(v["resets_at"]) if v.get("resets_at") else None
            pace, ok = _burn(v.get("used_pct"), rs, float(v.get("window_days", 7)), now)
            row = {"agent": name, "used": v.get("used_pct"), "reset": f"{rs:%a %b %d %I:%M %p} ET" if rs else "unknown", "pace": pace, "ok": ok}
            rows = [r for r in rows if r["agent"].split(" (")[0].lower() != name.split(" (")[0].lower()] + [row]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return rows


PRIO_GENERIC = set("rodney donald bauer review users current convert upcoming hold tentative call podcast check first revenue gmail awaiting outreach sent chrome store web platform engineer interview".split())
PRIO_STOP = set("the a an and or to of in on for with is are next current first put build users hands finish start ship".split())


def morning_followthrough(now: dt.datetime, ver_names: list[str]) -> dict:
    """Grade this morning's NEXT 3 HIGHEST-VALUE OUTCOMES (reports/morning-report-doc-YYYYMMDD.md) against
    today's verified ticket names. This is the morning -> pre-night half of the feedback loop."""
    md = REPORTS / f"morning-report-doc-{now:%Y%m%d}.md"
    txt, items = _read(md), []
    m = re.search(r"NEXT 3 HIGHEST-VALUE OUTCOMES[^\n]*\n((?:\d+\. [^\n]*\n?)+)", txt)
    for line in (m.group(1).splitlines() if m else []):
        t = re.sub(r"^\d+\. ", "", line).strip()
        head = t.split(":")[0]
        words = {w.lower() for w in re.findall(r"\b[A-Z][A-Za-z0-9]{3,}\b", t) if w.lower() not in PRIO_STOP} - PRIO_GENERIC
        rung = rung_of(head.replace(" ", "-"))
        hits = [n for n in ver_names if any(re.search(r"(^|[-_])" + re.escape(w) + r"($|[-_])", n.lower()) for w in words)]
        items.append({"text": t, "rung": rung, "hits": len(hits), "examples": [mrd.short(n)[:50] for n in hits[:3]]})
    return {"source": md.name, "items": items, "met": sum(1 for i in items if i["hits"])}


def _receipts(now: dt.datetime) -> dict:
    return json.loads(_read(STATE_PRE / f"receipts-{now:%Y%m%d}.json") or "{}")


def live_receipts(now: dt.datetime) -> dict:
    """Live Mini receipts (Rodney 8:56 PM ET): top CPU, top disk folders, disk freed today, pending delegations."""
    r = {}
    out = _sh(["ps", "-Ao", "pcpu=,comm="], 20).splitlines()
    rows = sorted(((float(x.split(None, 1)[0]), x.split(None, 1)[1].strip()) for x in out if x.strip() and len(x.split(None, 1)) == 2), reverse=True)[:5]
    r["top_cpu"] = [f"{c:.0f}% {Path(n).name}" for c, n in rows]
    du = Q / "work" / "prenight-20261204" / "du-top.txt"
    cache = sorted(Q.glob("work/prenight-*/du-top.txt"), key=lambda p: p.stat().st_mtime)
    if cache:
        du = cache[-1]
        r["top_disk_asof"] = f"{dt.datetime.fromtimestamp(du.stat().st_mtime, ET):%I:%M %p} ET"
        r["top_disk"] = [f"{int(l.split()[0]) / 1048576:.1f} GB {l.split(None, 1)[1].strip().lstrip('./')}" for l in du.read_text().splitlines()[:5] if l.strip()]
    freed, first, last = 0.0, None, None
    for l in _read(Q / "state" / "disk-hygiene.log").splitlines():
        if l.startswith(f"{now:%Y-%m-%d}") and "sweep-summary" in l and '"mode": "real"' in l:
            m = re.search(r'"freed_gib": ([\d.]+)', l)
            freed += float(m.group(1)) if m else 0
    for row in mrd.tsv(Q / "state" / "disk-free.tsv"):
        if row and row[0].startswith(f"{now:%Y-%m-%d}"):
            first = first or row
            last = row
    r["disk_freed_sweeps_gib"] = round(freed, 2)
    if first and last:
        r["disk_free_first"] = f"{first[1]} GiB at {first[0][11:16]}"
        r["disk_free_last"] = f"{last[1]} GiB at {last[0][11:16]}"
    return r


def build(now: dt.datetime, exp: dict) -> tuple[str, str]:
    """Rodney 9:01 PM ET Dec 4: internal activity counts for zero. Only verified external reality is graded:
    stability (load, disk, failure rate), live deployments, delivered buyer outreach, adoption, revenue."""
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    names = launched_names()
    ts = ticket_stats(day_start, now, names)
    dl = delegation_stats(now.date())
    h = health()
    rc = resume_check(now.strftime("%Y%m%d"), now)
    au = rc.get("launchd") or launchd_audit(day_start)
    rb = ready_by_lane(now)
    cm = comms()
    sec_l = security(exp)
    lr = learning(now.date())
    fx = fixes_today(now)
    rx = _receipts(now)
    lv = live_receipts(now)
    G = []  # (condition, ok, receipt)
    title = f"Mini pre-night report card {now:%a %b %d %Y} {now:%I:%M %p} ET"
    L = [title, f"Covers {day_start:%a %b %d} 12:00 AM to {now:%I:%M %p} ET. Built by tools/prenight_report.py, no AI. "
         "Rule (Rodney 9:01 PM ET): internal activity counts for zero. Ticket counts, launches, heartbeats and unmerged code are not progress. "
         "Nothing gets PASS without a receipt shown next to it."]

    def sec(n, name):
        L.append(""); L.append(f"{n}. {name.upper()}")

    fail_rate = 100 - round(100 * ts["verified_tickets"] / ts["attempts"]) if ts["attempts"] else None
    tk_fail = 100 - round(100 * ts["verified_tickets"] / ts["finished_tickets"]) if ts["finished_tickets"] else None
    sec(1, "Daytime effectiveness (verified external reality only)")
    for it in rx.get("external", []):
        L.append(f"- {it['status']}: {it['what']} | receipt: {it['receipt']}")
        if it.get("grade"):
            G.append((it["what"], it["status"] in ("LIVE", "DONE", "PASS", "DELIVERED", "APPROVED"), it["receipt"]))
    L.append(f"- Failure rate (stability, not progress): {fail_rate}% of attempts did not verify today ({ts['attempts'] - ts['verified_tickets']} of {ts['attempts']}, "
             f"the same basis as the daily report's 967 finished and 447 verified); {tk_fail}% of distinct tickets ended unverified (dispatch/outcomes.tsv).")
    G.append(("Attempt failure rate under 25%", fail_rate is not None and fail_rate < 25, f"{fail_rate}% of attempts unverified"))
    tri = Q / "state" / f"verification_triage_{now:%Y%m%d}.md"
    if tri.exists():
        rx["triage"] = {"source": str(tri.relative_to(Q)), "quote": " ".join(_read(tri, 4000).split())[:1500]}
    else:
        L.append(f"- Failure triage: state/verification_triage_{now:%Y%m%d}.md not written yet (Mini Ops), so no top-3 causes are claimed here.")
    if rx.get("triage"):
        L.append(f"- Failure triage ({rx['triage'].get('source', '')}): " + rx["triage"].get("quote", ""))
    for n_ in rx.get("neglected", []):
        L.append(f"- NEGLECTED OR INEFFECTIVE: {n_}")

    sec(2, "Follow-through on this morning's priorities")
    for it in rx.get("morning_followthrough", []):
        L.append(f"- {it['status']}: {it['what']} | receipt: {it['receipt']}")
    G.append(("Morning priorities met with external receipts", sum(1 for i in rx.get("morning_followthrough", []) if i["status"] == "MET") * 2 >= max(1, len(rx.get("morning_followthrough", []))),
              f"{sum(1 for i in rx.get('morning_followthrough', []) if i['status'] == 'MET')} of {len(rx.get('morning_followthrough', []))} met"))
    for it in rx.get("handoffs", []):
        L.append(f"- {it['status']}: {it['what']} | receipt: {it['receipt']}")

    sec(3, "Backlog readiness (plan, not progress)")
    L.append(f"- Ready work: Codex Cloud {rb['by_lane'].get('cloud', 0)}, Gemini {rb['by_lane'].get('gemini', 0)}, Codex CLI {rb['by_lane'].get('headless', 0)} (Mini, throttled). "
             "work-feeder (every 4 min) and overnight-topup (9:30 PM) refill as lanes drain.")
    rr_ = ready_by_rung(now)
    L.append(f"- Revenue (P1) work ready on the Mini: {rr_.get('P1 Revenue', 0)}; the revenue volume runs on the box (Launch Lead) and Codex Cloud, not the Mini.")

    sec(4, "Capacity readiness and burn pace")
    sp = exp.get("split_plan") or {}
    if sp:
        L.append("- Full burn (cloud and external): " + "; ".join(sp.get("cloud_external_full_burn", [])))
        L.append("- Throttled (local Mini): " + "; ".join(sp.get("local_mini_throttled", [])) + f". Unthrottle when {sp.get('unthrottle_when', '')}.")
    asg = exp.get("agent_assignments") or {}
    usage = agent_usage(now)
    for u in usage:
        L.append(f"- {u['agent']}: reset {u['reset']}; {u['pace']}. Tonight: {asg.get(u['agent'], 'no assignment')}")
    under = [u["agent"] for u in usage if u["ok"] is False]
    G.append(("No metered free agent underused (burn out 1 to 2 days before reset)", not under, ("UNDERUSED: " + ", ".join(under)) if under else "all metered agents on pace"))
    L.append(f"- Caps now: Codex Cloud {cap_of('cloud')}, Gemini {cap_of('gemini')}, Codex CLI effective {h['headless_effective_cap']} ({h['capacity_state']}), Claude {cap_of('claude')}.")

    sec(5, "Operational health (live receipts)")
    L.append(f"- Load {h['load1']}/{h['load5']}/{h['load15']} on {h['cores']} cores (target under 12); memory free {h['mem_free_pct']}%; swap used {h['swap_used_mb']} MB; disk free {h['disk_free_gb']} GB (target over 50).")
    G.append(("Mini load under 12", h["load5"] < 12, f"load5 {h['load5']}"))
    G.append(("Mini disk free over 50 GB", (h["disk_free_gb"] or 0) > 50, f"{h['disk_free_gb']} GB free"))
    L.append("- Top 5 CPU processes now: " + "; ".join(lv.get("top_cpu", [])))
    if lv.get("top_disk"):
        L.append(f"- Top 5 disk folders (du of the 11 largest known home folders at {lv['top_disk_asof']}; a full home scan of about 2,000 task folders was stopped because it added load): " + "; ".join(lv["top_disk"]))
    L.append(f"- Disk freed today: {lv.get('disk_freed_sweeps_gib', 0)} GiB by real disk-hygiene sweeps; free space went from {lv.get('disk_free_first', '?')} to {lv.get('disk_free_last', '?')} (state/disk-free.tsv).")
    L.append(f"- Pending delegations: exactly {len(dl['pending'])} (state/delegation_log.tsv latest revisions; target under 5).")
    G.append(("Pending delegations under 5", len(dl["pending"]) < 5, f"{len(dl['pending'])} pending"))
    L.append(f"- Spotlight {h['spotlight_cpu']}% CPU across {h['spotlight_procs']} processes. Stall alert: {h['stall_text'] if h['stall_flag'] else 'none'}.")
    bad = [f"{r['short']} (exit {r['exit']})" for r in au["failing"]] + [f"{r['short']} (down)" for r in au["keepalive_down"]] + [f"{r['short']} (overdue)" for r in au.get("overdue", [])]
    L.append("- Watchers, dispatchers, recovery: " + (("failing: " + ", ".join(bad)) if bad else "every LaunchAgent's last run exited 0") + ".")
    G.append(("No watcher, dispatcher or recovery job failing", not bad, ", ".join(bad) or "all exit 0"))
    sr = Q / "state" / "self_recovery" / "last_run.json"
    if sr.exists():
        L.append(f"- Self recovery last ran {(now.timestamp() - sr.stat().st_mtime) / 60:.0f} min ago (state/self_recovery/last_run.json).")
    cov = cm["coverage"]; li, em = cov.get("linkedin", {}), cov.get("email", {})
    L.append(f"- Comms: LinkedIn {li.get('live_unanswered', '?')} unanswered, email {em.get('open_threads', '?')} open threads (state/comms-coverage.json).")
    L += [f"- Security OPEN: {x}" for x in sec_l]

    sec(6, "Learning")
    L.append(f"- New lessons today: {len(lr['today'])}. Most relevant: " + "; ".join(f"{a} {b} ({c})" for a, b, c in lr["today"][:4]))
    for x in rx.get("learning_changes", []):
        L.append(f"- Changed tonight because of it: {x}")

    sec(7, "Overnight priorities (each removes a failure bottleneck or puts a paid offer in front of buyers)")
    L.append(f"- Ladder: {exp.get('ladder', 'P1 Revenue > P2 Jobs > P3 Products > P4 Distribution')}")
    for i, p_ in enumerate(exp.get("priorities", []), 1):
        L.append(f"- {i}. {p_}")
    if exp.get("killed"):
        L.append("- Killed or deferred: " + "; ".join(exp["killed"]))
    links = []
    for u in exp.get("revenue_links", []):
        links.append((u, _sh(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "-L", "--max-time", "15", u], 25).strip()))
    if links:
        L.append("- Paid offer links checked now: " + "; ".join(f"{u} HTTP {c}" for u, c in links))
        G.append(("Paid offer and booking links live", all(c == "200" for _, c in links), "; ".join(f"{u.split('/')[-1]} {c}" for u, c in links)))
    L.append("- Expectations saved for the 6:30 AM card: " + str(exp_path(now.date())) + " (targets, owners, key items; section 12 grades them and logs big misses).")

    sec(8, "Readiness grade (receipts only)")
    ok = sum(1 for _, g, _ in G if g)
    share = ok / len(G) if G else 0
    letter = "A" if share >= 0.9 else "B" if share >= 0.75 else "C" if share >= 0.6 else "D" if share >= 0.4 else "F"
    L.append(f"- Grade {letter}: {ok} of {len(G)} conditions pass on a shown receipt ({round(share * 100)}%).")
    L += [f"- {'PASS' if g else 'FAIL'} {n} ({e})" for n, g, e in G]
    L.append("- Fixed before this card:")
    L += [f"- {r[0]}: {r[1]}" + (f" ({r[2]})" if len(r) > 2 and r[2] else "") for r in fx] or ["- Nothing needed fixing."]
    text = mrd.clean("\n".join(L)) + "\n"
    return title, text


def write_url(lines):
    REPORTS.mkdir(parents=True, exist_ok=True)
    tmp = URL_FILE.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n")
    os.replace(tmp, URL_FILE)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", nargs="?", default="card", choices=["card", "expectations", "compare", "resume-check"])
    ap.add_argument("--no-doc", action="store_true")
    ap.add_argument("--no-fix", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--learn", action="store_true")
    ap.add_argument("--now")
    ap.add_argument("--date")
    ap.add_argument("--day")
    a = ap.parse_args(argv)
    now = mrd.parse_ts(a.now) if a.now else now_et()
    if a.cmd == "expectations":
        print(write_expectations(now, force=a.force)); return 0
    if a.cmd == "compare":
        day = dt.date.fromisoformat(a.date) if a.date else (now - dt.timedelta(days=1)).date()
        print(json.dumps(compare(day, learn=a.learn, now=now), indent=1, default=str)); return 0
    if a.cmd == "resume-check":
        r = resume_check(a.day, now)
        r.pop("launchd", None)
        print(json.dumps(r, indent=1, default=str)); return 0
    if URL_FILE.exists() and f"generated_at: {now:%Y-%m-%d}" in _read(URL_FILE) and not a.force:
        print(json.dumps({"skipped": "card already built today; use --force to rebuild", "url_file": str(URL_FILE)}))
        return 0
    if not a.no_fix:
        rc = resume_check(now.strftime("%Y%m%d"), now)
        audit = rc.get("launchd") or launchd_audit(now - dt.timedelta(hours=2))
        safe_fixes(now, audit)
    p = write_expectations(now)
    exp = load_expectations(now.date()) or {}
    title, text = build(now, exp)
    REPORTS.mkdir(parents=True, exist_ok=True)
    md = REPORTS / f"prenight-report-{now:%Y%m%d}.md"
    md.write_text(text)
    url, detail = "", "skipped (--no-doc)"
    if not a.no_doc:
        try:
            pr = subprocess.run(["/opt/homebrew/bin/node", str(Q / "tools" / "gdoc_create.mjs")], input=json.dumps({"title": title, "text": text}),
                                capture_output=True, text=True, timeout=900, cwd=str(Q))
            res = json.loads((pr.stdout or "{}").strip().splitlines()[-1] or "{}")
            url, detail = (res.get("url") or ""), res.get("detail", "")
            if not res.get("ok"):
                detail, url = f"doc failed: {detail}" + (f" (Doc created but body not confirmed: {url})" if url else ""), ""
        except Exception as exc:  # noqa: BLE001
            detail = f"doc failed: {type(exc).__name__}: {exc}"[:300]
    stamp = f"generated_at: {now_et():%Y-%m-%d %H:%M:%S} ET"
    write_url([stamp, f"url: {url or 'FALLBACK ' + str(md)}", f"title: {title}", f"expectations: {p}", f"local_markdown: {md}"] + ([f"reason: {detail}"] if not url else []))
    try:
        with (Q / "events.log").open("a") as fh:
            fh.write(f"{now_et():%Y-%m-%d %H:%M:%S} ET\tprenight-report\tprenight-report\turl={url or 'FALLBACK'} md={md.name} {detail[:160]}\n")
    except OSError:
        pass
    print(json.dumps({"url": url, "markdown": str(md), "expectations": str(p), "detail": detail}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
