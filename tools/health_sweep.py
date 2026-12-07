#!/usr/bin/env python3
"""Standing health sweep (Rodney, voice, Dec 4 2026 7:30 PM ET).

One launchd job (com.exampleowner.agentqueue.health-sweep, every 15 min) that checks the Mini,
the core loop, deploys, CI, tool auth, backups and the calendar, folds in every ALERT-*.flag,
and pings Rodney ONLY for severe items (rules/ESCALATION_SEVERITY_RULE.md). Everything else is
logged and written to a daily digest file. Nothing routine is ever pushed to him.

Severe = exactly one of: security, money, destructive, outward, calendar (see classify()).
Where severe items go: Slack #needs-rodney through tools/slack_post.py (same webhook path as
needs_rodney_guard), one bundled message per sweep, counted against slack_rate's exception cap,
with iMessage (tools/imsg_send.sh rodney-self) only as the documented fallback if Slack fails.
Dedupe: the same item (id + fingerprint) alerts at most once per 24 h unless it changes; one
reminder after 24 h while still open, then silent (it stays in the digest).

Usage:
  health_sweep.py [--queue DIR] [--dry-run] [--checks a,b,c] [--no-seed] [--json]
--dry-run: runs checks and classification, prints what WOULD be posted, posts nothing, heals
nothing, moves nothing, saves no state. No model calls. Never deletes files.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/Detroit")
except Exception:  # pragma: no cover
    ET = dt.timezone(dt.timedelta(hours=-5))

CATEGORIES = ("security", "money", "destructive", "outward", "calendar")
REALERT_SEC = 24 * 3600
MAX_REMINDERS = 1
CORE_STALE_SEC = 10 * 60          # routine: a core job missed passes
CORE_SEVERE_SEC = 60 * 60         # severe: core loop unrecovered for an hour (commitments at risk)
HEAL_COOLDOWN_SEC = 30 * 60
BACKUP_MAX_AGE_H = 26
CAL_STALE_H = 3
CI_MAX_AGE_H = 72
DEPLOY_MAX_AGE_H = 48
LAUNCHD_PREFIX = "com.exampleowner.agentqueue."
CORE_JOBS = {"dispatcher": "launchd-pass", "guardian": "launchd-pass", "watchdog": "pass"}
CORE_STALE_OVERRIDE = {"guardian": 15 * 60}   # guardian passes take ~4 min
ALL_CHECKS = ("inbox", "flags", "mini", "core", "deploys", "ci", "auth", "secrets", "backup", "calendar", "board", "followups", "advisor_recs")

# Every old ALERT kind, mapped. Only kinds listed in SEVERE_KINDS are severe by name; all others are
# routine unless the text matches one of the five severe patterns below.
SEVERE_KINDS = {"SCHEDULING": "calendar"}
ROUTINE_KINDS = (
    "ACTIVE-OPPORTUNITY AGENT-QUESTION CAPACITY CHROME CODEX-DOWN DEAD DEADLINE DISCOVERY "
    "DISPATCHER-DOWN DISPATCH-CRASH DOCS-STALE EMAIL-SLA-STALE GEMINI-QUOTA GSYNC GUARD-SELFTEST "
    "GUARDIAN-DOWN IDLE LINKEDIN-HANDOFF-STALLED LINKEDIN-READ-FAILED LINKEDIN-STALE LINKEDIN-UNANSWERED "
    "MORNING-PROOF OVERNIGHT REDDIT SEND-BODY SPOTLIGHT STALL TIKTOK-LOGIN WATCHDOG-DOWN FIFO-HEAD"
).split()
INFRA_DOWN_KINDS = {"DISPATCHER-DOWN", "GUARDIAN-DOWN", "WATCHDOG-DOWN", "DISPATCH-CRASH"}

_NEG_MONEY = re.compile(r"(?i)\b(already approved|approved by rodney|paid in full|refund(ed)?|receipt only)\b")
_MONEY_KW = re.compile(r"(?i)\b(pay|paid|payment|charge[sd]?|purchase|invoice|subscription|renew\w*|checkout|card|billing|spend|buy|overage)\b")
_AMOUNT = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)")
PATTERNS = {
    "security": re.compile(
        r"(?i)((secret|api[ _-]?key|token|credential|password|private key)s?\b.{0,60}\b(expos|leak|publi[cs]|committed|compromis|stolen|pushed)"
        r"|\b(expos\w+|leak\w*|compromis\w+)\b.{0,60}\b(secret|api[ _-]?key|token|credential|password|private key)"
        r"|\bbreach\b|\bcompromised\b|unauthori[sz]ed access|suspicious (login|sign-?in|activity)|gitleaks (flagged|found)"
        r"|world[- ]readable secret|permissions? too open)"),
    "destructive": re.compile(
        r"(?i)(permanently delet|irreversibl|cannot be undone|force[- ]push|\bwipe\b|drop (table|database)|rm -rf"
        r"|delete (the )?(account|repo|repository|database|production))"),
    "outward": re.compile(
        r"(?i)\b(send|sending|sent|post|posting|email|reply)\b.{0,40}\b(as rodney|under (his|rodney'?s) name|to a real person|on his behalf|public post)\b"
        r"|needs the send card"),
    "calendar": re.compile(
        r"(?i)(?<!merge )(?<!git )\b(double[- ]?book\w*|calendar conflict|clash(es|ed)? with|conflicts? with (his|rodney'?s|your) (calendar|meeting))"
        r"|\binterview\b.{0,40}\b(today|tomorrow|tonight|in \d+ ?(h|hour|min)|reschedul|cancel|conflict)"
        r"|\b(family|medical|legal matter)\b.{0,30}\b(urgent|today|conflict|deadline)"),
}


# ---------------------------------------------------------------- helpers
def now_et(now=None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(tz=ET)
    return now.astimezone(ET) if now.tzinfo else now.replace(tzinfo=ET)


def stamp(now=None) -> str:
    return now_et(now).strftime("%Y-%m-%d %H:%M:%S ET")


def sha(text: str, n: int = 12) -> str:
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:n]


def norm_fp(text: str) -> str:
    """Fingerprint of an item's content with volatile numbers (ages, counts) removed."""
    t = re.sub(r"\d+(\.\d+)?\s?(min|mins|minutes|h|hr|hours|s|sec|seconds)\b", "N", text or "")
    t = re.sub(r"\b\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?( ET)?\b", "T", t)
    return sha(re.sub(r"\s+", " ", t).strip().lower())


def run(cmd, timeout=25, cwd="/tmp"):
    env = dict(os.environ)
    env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:%s/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin" % Path.home()
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd, env=env)
        return p.returncode, (p.stdout or ""), (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except OSError as exc:
        return 127, "", str(exc)


def item(source, key, title, detail="", category=None, auto="", severity=None):
    """Build a finding. severity/category are decided by classify() unless given."""
    it = {"id": "%s:%s" % (source, key), "source": source, "title": title.strip(), "detail": (detail or "").strip(),
          "category": category, "auto": auto, "severity": severity}
    return it


def classify(kind, text, category=None):
    """Return (severity, category, why). severity is 'severe' or 'routine'. Pure; unit tested."""
    if category:
        c = str(category).strip().lower()
        if c in CATEGORIES:
            return "severe", c, "explicit category %s" % c
        return "routine", None, "invalid category %r ignored" % category
    k = (kind or "").strip().upper().replace("_", "-")
    if k in SEVERE_KINDS:
        return "severe", SEVERE_KINDS[k], "kind %s is calendar" % k
    body = text or ""
    for cat in ("security", "destructive", "outward", "calendar"):
        if PATTERNS[cat].search(body):
            return "severe", cat, "text matches %s pattern" % cat
    if _MONEY_KW.search(body) and not _NEG_MONEY.search(body):
        for m in _AMOUNT.finditer(body):
            try:
                if float(m.group(1).replace(",", "")) > 25:
                    return "severe", "money", "amount over $25 with a spend word and no approval"
            except ValueError:
                pass
    return "routine", None, "no severe condition named"


# ---------------------------------------------------------------- state
class Store:
    def __init__(self, queue: Path):
        self.dir = Path(queue) / "state" / "health-sweep"
        self.path = self.dir / "state.json"
        self.data = {}
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}
        self.data.setdefault("alerted", {})
        self.data.setdefault("first_seen", {})
        self.data.setdefault("heal", {})
        self.data.setdefault("routine_day", "")
        self.data.setdefault("routine", {})
        self.data.setdefault("events", [])
        self.data.setdefault("severe_today", [])

    def save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(self.path)


# ---------------------------------------------------------------- checks (each returns findings only)
def read_products(queue: Path):
    rows = []
    p = Path(queue) / "products.tsv"
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return rows
    if not lines:
        return rows
    head = lines[0].split("\t")
    for ln in lines[1:]:
        if not ln.strip():
            continue
        cells = ln.split("\t") + [""] * len(head)
        rows.append(dict(zip(head, cells)))
    return rows


def check_inbox(ctx):
    out = []
    d = ctx["store"].dir / "inbox"
    for f in sorted(d.glob("*.json")) if d.is_dir() else []:
        try:
            obj = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            out.append(item("inbox", f.name, "Unreadable inbox item %s" % f.name, str(exc)))
            ctx["consume"].append(f)
            continue
        key = str(obj.get("id") or f.stem)
        text = "%s %s" % (obj.get("title", ""), obj.get("detail", ""))
        out.append(item(str(obj.get("source") or "inbox"), key, str(obj.get("title") or key), str(obj.get("detail") or ""),
                        category=obj.get("category"), auto=str(obj.get("auto") or "")))
        ctx["consume"].append(f)
    return out


def check_flags(ctx):
    """Fold in every live ALERT-*.flag. The flag files stay (other tools own them); we only read."""
    out = []
    q = ctx["queue"]
    now = ctx["now_ts"]
    for flag in sorted(q.glob("ALERT-*.flag")):
        kind = flag.name[len("ALERT-"):-len(".flag")]
        try:
            raw = flag.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        parts = raw.split("\t")
        reason = ""
        epoch = None
        if len(parts) >= 3 and parts[0].isdigit():
            epoch, reason = float(parts[0]), parts[2]
        else:
            txt = q / ("ALERT-%s.txt" % kind)
            try:
                lines = [l for l in txt.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
                reason = lines[1] if len(lines) > 1 else (lines[0] if lines else raw[:300])
            except OSError:
                reason = raw[:300]
            epoch = flag.stat().st_mtime
        age_h = (now - epoch) / 3600.0 if epoch else 0
        title = "ALERT-%s: %s" % (kind, reason[:220])
        sev_override = None
        if kind in INFRA_DOWN_KINDS and epoch and (now - epoch) >= CORE_SEVERE_SEC:
            sev_override = ("severe", "calendar")
        it = item("flag", kind, title, "open %.1fh; %s" % (age_h, reason))
        # classify on kind + reason only (not the wrapper text)
        sev, cat, why = classify(kind, reason)
        if sev_override:
            sev, cat, why = sev_override[0], sev_override[1], "core loop down unrecovered over %d min (commitments at risk)" % (CORE_SEVERE_SEC // 60)
        it.update({"severity": sev, "category": cat, "why": why, "fp_text": reason})
        out.append(it)
    return out


def _cmd_out(cmd, timeout=25):
    rc, so, se = run(cmd, timeout=timeout)
    return rc, so, se


# COS-343 (Dec 4 2026): ~/agent-queue/archive reached 31 GB on the internal disk and long `log show` scans
# (12h window, many at once) held 55% CPU. Flag both early. Archives belong in gdrive:Mac-Mini-Offload
# (see state/offload-20261204/offload.sh). tools/test_mini_stability_guard.py pins this.
ARCHIVE_MAX_GB = 5.0
LOG_SCAN_MAX_SEC = 60


def _dir_gb(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total / 1e9


def _etime_sec(text):
    days, _, rest = text.strip().rpartition("-")
    parts = [int(x) for x in rest.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    return (int(days) if days else 0) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def log_scan_items(ps_text):
    """ps -axo etime,args lines -> items for /usr/bin/log show|stream running longer than LOG_SCAN_MAX_SEC."""
    out = []
    for line in (ps_text or "").splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2 or not parts[1].startswith("/usr/bin/log "):
            continue
        try:
            sec = _etime_sec(parts[0])
        except ValueError:
            continue
        if sec > LOG_SCAN_MAX_SEC:
            out.append(item("mini", "log-scan", "Long /usr/bin/log process (%ds): %s" % (sec, parts[1][:120]),
                            "threshold %ds; pollers must use short windows and a shared cache (COS-343)" % LOG_SCAN_MAX_SEC))
    return out


def mini_growth_items(queue, archive_gb=None, ps_text=None):
    out = []
    if archive_gb is None:
        arch = Path(queue) / "archive"
        archive_gb = _dir_gb(arch) if arch.is_dir() else 0.0
    if archive_gb > ARCHIVE_MAX_GB:
        out.append(item("mini", "archive", "agent-queue/archive is %.1f GB on the internal disk" % archive_gb,
                        "threshold %.0f GB; relocate to gdrive:Mac-Mini-Offload with state/offload-20261204/offload.sh" % ARCHIVE_MAX_GB))
    if ps_text is None:
        _rc, ps_text, _ = _cmd_out(["ps", "-axo", "etime=,args="], timeout=10)
    out.extend(log_scan_items(ps_text))
    return out


def check_mini(ctx):
    out = []
    q = ctx["queue"]
    m = {}
    ncpu = os.cpu_count() or 1
    try:
        m["load1"] = os.getloadavg()[0]
    except OSError:
        m["load1"] = -1
    rc, so, _ = _cmd_out(["top", "-l", "2", "-n", "0", "-s", "1"], timeout=20)
    mm = re.findall(r"CPU usage:.*?([\d.]+)% idle", so)
    m["cpu_idle"] = float(mm[-1]) if mm else -1
    rc, so, _ = _cmd_out(["memory_pressure"], timeout=15)
    mm = re.search(r"free percentage:\s*(\d+)%", so)
    m["mem_free_pct"] = int(mm.group(1)) if mm else -1
    rc, so, _ = _cmd_out(["sysctl", "-n", "vm.swapusage"], timeout=10)
    mm = re.search(r"total = ([\d.]+)M\s+used = ([\d.]+)M", so)
    m["swap_used_mb"] = float(mm.group(2)) if mm else -1
    m["swap_total_mb"] = float(mm.group(1)) if mm else -1
    try:
        du = shutil.disk_usage(str(Path.home()))
        m["disk_free_gb"] = du.free / 1e9
        m["disk_used_pct"] = 100.0 * du.used / du.total
    except OSError:
        m["disk_free_gb"] = -1
        m["disk_used_pct"] = -1
    ctx["metrics"] = m
    out.extend(mini_growth_items(q))
    if 0 <= m["disk_free_gb"] < 20:
        out.append(item("mini", "disk", "Disk low: %.0f GB free (%.0f%% used)" % (m["disk_free_gb"], m["disk_used_pct"]),
                        "threshold 20 GB; disk-cleanup and disk-hygiene launchd jobs handle routine cleanup", auto="logged; disk-cleanup job owns cleanup"))
    if 0 <= m["mem_free_pct"] < 10:
        out.append(item("mini", "memory", "Memory pressure: only %d%% free" % m["mem_free_pct"], "threshold 10%"))
    if m["swap_total_mb"] > 0 and m["swap_used_mb"] > 6000 and m["swap_used_mb"] / m["swap_total_mb"] > 0.8:
        out.append(item("mini", "swap", "Swap heavy: %.1f GB used of %.1f GB" % (m["swap_used_mb"] / 1000, m["swap_total_mb"] / 1000), "threshold 6 GB and 80%"))
    # sustained CPU saturation: this sample plus the previous two are all under 5% idle
    hist = ctx["store"].dir / "metrics.tsv"
    prev = []
    try:
        prev = [l.split("\t") for l in hist.read_text().splitlines()[-2:]]
    except OSError:
        pass
    try:
        low = [m["cpu_idle"]] + [float(p[2]) for p in prev if len(p) > 2]
        if len(low) == 3 and all(0 <= v < 5 for v in low):
            out.append(item("mini", "cpu", "CPU saturated for 3 sweeps (idle %s%%)" % ", ".join("%.0f" % v for v in low), "load1 %.0f on %d cores" % (m["load1"], ncpu)))
    except ValueError:
        pass
    return out


def check_core(ctx):
    out = []
    try:
        import heartbeat_check
        seen = heartbeat_check.last_pass(ctx["queue"])
    except Exception as exc:  # noqa: BLE001
        return [item("core", "heartbeat-read", "Cannot read core heartbeats", str(exc))]
    now = ctx["now_ts"]
    uid = os.getuid()
    for label in CORE_JOBS:
        last = seen.get(label)
        age = None if last is None else now - last
        limit = CORE_STALE_OVERRIDE.get(label, CORE_STALE_SEC)
        key = "%s-down" % label
        fs = ctx["store"].data["first_seen"]
        if age is not None and age <= limit:
            fs.pop("core:" + label, None)
            continue
        first = fs.setdefault("core:" + label, now)
        down_for = now - min(first, last or first)
        sev = "severe" if (last is not None and age >= CORE_SEVERE_SEC) else None
        it = item("core", key, "%s not completing passes (last pass %s ago)" % (label, "never seen" if age is None else "%d min" % (age // 60)),
                  "expected every 60 s; stale limit %d min" % (limit // 60))
        if sev:
            it.update({"severity": "severe", "category": "calendar",
                       "why": "core loop down unrecovered over %d min: meetings, sends and deadlines are at risk" % (CORE_SEVERE_SEC // 60)})
        # auto-heal: start the launchd job if it is not running (no -k, never kills a live pass)
        heal = ctx["store"].data["heal"]
        if age is None or age > 2 * limit:
            if now - heal.get(label, 0) >= HEAL_COOLDOWN_SEC:
                if ctx["dry_run"]:
                    it["auto"] = "dry-run: would launchctl kickstart %s%s" % (LAUNCHD_PREFIX, label)
                else:
                    rc, so, se = run(["launchctl", "kickstart", "gui/%d/%s%s" % (uid, LAUNCHD_PREFIX, label)], timeout=15)
                    heal[label] = now
                    it["auto"] = "launchctl kickstart %s%s rc=%d" % (LAUNCHD_PREFIX, label, rc)
                    ctx["events"].append("auto-heal: kickstart %s rc=%d" % (label, rc))
        out.append(it)
    # launchd plists loaded?
    rc, so, _ = run(["launchctl", "list"], timeout=15)
    if rc == 0:
        for label in CORE_JOBS:
            if (LAUNCHD_PREFIX + label) not in so:
                out.append(item("core", "%s-unloaded" % label, "launchd job %s is not loaded" % label, "launchctl list has no entry"))
    return out


def check_deploys(ctx):
    out = []
    rows = read_products(ctx["queue"])
    projects = []
    for r in rows:
        v = (r.get("vercel") or "").strip()
        if v and (r.get("loop") or "").strip() == "yes" and v not in projects:
            projects.append(v)
    if not projects:
        projects = ["safe-dose", "vouch", "phantom-personal"]
    rc, so, se = run(["vercel", "whoami"], timeout=20)
    if rc != 0:
        return [item("deploys", "vercel-auth", "Vercel CLI not signed in; deploy status unavailable", (se or so)[:200])]
    now_ms = ctx["now_ts"] * 1000
    for proj in projects:
        rc, so, se = run(["vercel", "ls", proj, "--json", "--limit", "8", "--yes", "--scope", "rodneygs-projects"], timeout=40)
        if rc != 0:
            out.append(item("deploys", "ls-" + proj, "Vercel status check failed for %s" % proj, (se or so)[-200:]))
            continue
        try:
            body = so[so.index("{"):]
            deps = json.loads(body).get("deployments", [])
        except (ValueError, KeyError):
            out.append(item("deploys", "parse-" + proj, "Vercel output unreadable for %s" % proj))
            continue
        prod = [d for d in deps if d.get("target") == "production"] or deps
        prod.sort(key=lambda d: d.get("createdAt", 0), reverse=True)
        if not prod:
            continue
        latest = prod[0]
        age_h = (now_ms - latest.get("createdAt", now_ms)) / 3.6e6
        if latest.get("state") == "ERROR" and age_h <= DEPLOY_MAX_AGE_H:
            out.append(item("deploys", proj, "Vercel deploy ERROR on %s (%.0fh ago)" % (proj, age_h),
                            "latest deployment %s; a later READY deploy clears this" % latest.get("id", "")[:16],
                            auto="logged; proof-of-work smoke test decides if the live site is actually broken"))
    return out


def check_ci(ctx):
    out = []
    rows = read_products(ctx["queue"])
    repos = []
    for r in rows:
        rp = (r.get("repo") or "").strip()
        if rp and (r.get("loop") or "").strip() == "yes" and rp.lower() not in [x.lower() for x in repos]:
            repos.append(rp)
    for extra in ("rodneyg/agent-os",):
        if extra.lower() not in [x.lower() for x in repos]:
            repos.append(extra)
    rc, so, se = run(["gh", "auth", "status"], timeout=20)
    if rc != 0:
        return [item("ci", "gh-auth", "gh not signed in; CI status unavailable", (se or so)[:200])]
    for repo in repos:
        rc, so, se = run(["gh", "run", "list", "-R", repo, "-b", "main", "-L", "20", "--json",
                          "name,status,conclusion,createdAt,workflowName,url"], timeout=40)
        if rc != 0:
            out.append(item("ci", "list-" + repo, "CI status check failed for %s" % repo, (se or so)[-160:]))
            continue
        try:
            runs = json.loads(so or "[]")
        except ValueError:
            continue
        latest = {}
        for r in runs:  # newest first
            if r.get("status") != "completed" or r.get("conclusion") in ("skipped", "cancelled", "neutral", "stale", None, ""):
                continue
            latest.setdefault(r.get("workflowName") or r.get("name"), r)
        for wf, r in latest.items():
            if r.get("conclusion") not in ("failure", "timed_out", "startup_failure"):
                continue
            try:
                created = dt.datetime.fromisoformat(r["createdAt"].replace("Z", "+00:00")).timestamp()
            except (KeyError, ValueError):
                continue
            age_h = (ctx["now_ts"] - created) / 3600.0
            if age_h <= CI_MAX_AGE_H:
                out.append(item("ci", "%s:%s" % (repo, wf), "CI failing on main: %s / %s (%.0fh ago)" % (repo, wf, age_h),
                                r.get("url", ""), auto="logged; PR sweep and Codex own the fix"))
    return out


def check_auth(ctx):
    out = []
    checks = (
        ("gh", ["gh", "auth", "status"]),
        ("vercel", ["vercel", "whoami"]),
        ("claude", ["claude", "auth", "status"]),
    )
    for name, cmd in checks:
        if not shutil.which(cmd[0], path="/opt/homebrew/bin:/usr/local/bin:%s/.local/bin:/usr/bin" % Path.home()):
            out.append(item("auth", name + "-missing", "%s CLI not found on the Mini" % name))
            continue
        rc, so, se = run(cmd, timeout=30)
        bad = rc != 0
        if name == "claude" and rc == 0:
            try:
                bad = not json.loads(so).get("loggedIn", False)
            except ValueError:
                bad = False
        if bad:
            out.append(item("auth", name, "%s auth expired or signed out" % name, "route the sign-in to Codex per ROUTING_AND_HANDOFF_RULE; no secret printed",
                            auto="logged; sign-in goes to the Codex sign-in lane"))
    # codex: no CLI on PATH, so read the token expiry from auth.json (values never printed)
    try:
        import base64
        auth = json.loads((Path.home() / ".codex" / "auth.json").read_text())
        tok = (auth.get("tokens") or {}).get("access_token")
        last = auth.get("last_refresh") or ""
        if tok:
            p = tok.split(".")[1]
            p += "=" * (-len(p) % 4)
            exp = json.loads(base64.urlsafe_b64decode(p)).get("exp", 0)
            try:
                lr = dt.datetime.fromisoformat(last.replace("Z", "+00:00")).timestamp()
            except ValueError:
                lr = ctx["now_ts"]
            if exp < ctx["now_ts"] and (ctx["now_ts"] - lr) > 10 * 86400:
                out.append(item("auth", "codex", "codex login looks expired (token expired, last refresh %.0f days ago)" % ((ctx["now_ts"] - lr) / 86400),
                                "no secret printed", auto="logged; sign-in goes to the Codex sign-in lane"))
    except (OSError, ValueError, IndexError, KeyError):
        out.append(item("auth", "codex-read", "codex auth file unreadable"))
    # agy (Gemini lane, Antigravity CLI). Passive only: never call agy here (an expired sign-in opens an OAuth
    # window on Rodney's desktop). Reads the marker, the binary, and the lane breaker.
    try:
        q = Path(ctx["queue"]) if ctx.get("queue") else Path.home() / "agent-queue"
        if not (Path.home() / ".local" / "bin" / "agy").exists():
            out.append(item("auth", "agy-missing", "Gemini lane: agy (Antigravity CLI) is not installed at ~/.local/bin/agy"))
        if (q / "state" / "AGY_AUTH_EXPIRED").exists():
            out.append(item("auth", "agy", "Gemini lane: Antigravity sign-in expired (state/AGY_AUTH_EXPIRED)",
                            "sign in as owner@example.com via an idle-time Mini screen job; then move the marker aside",
                            auto="logged; lane refuses agy until the marker is cleared"))
        br = json.loads((q / "dispatch" / "breaker.json").read_text()).get("agy") or {}
        if br.get("state") not in (None, "closed"):
            out.append(item("auth", "agy-breaker", "Gemini lane breaker is %s (agy failing repeatedly)" % br.get("state"),
                            "check the newest gemini.log for sign-in or quota errors", auto="logged"))
    except (OSError, ValueError, KeyError):
        pass
    # gcloud: not installed on this Mini, nothing to check (documented in the rule).
    return out


def check_secrets(ctx):
    """Security: credential files readable by group or others."""
    out = []
    home = Path.home()
    cands = [home / ".config" / "slack-webhooks.env", home / ".codex" / "auth.json"]
    cands += list((home / ".config" / "safedose").glob("*.key")) if (home / ".config" / "safedose").is_dir() else []
    for p in cands:
        try:
            mode = p.stat().st_mode & 0o777
        except OSError:
            continue
        if mode & 0o077:
            it = item("secrets", p.name, "Credential file readable by others: %s (mode %o)" % (p.name, mode),
                      "a credential could be exposed; fix is chmod 600 (reversible, not auto-applied)", category="security")
            out.append(it)
    return out


def check_backup(ctx):
    out = []
    p = ctx["queue"] / "state" / "backup_log.tsv"
    try:
        rows = [l.split("\t") for l in p.read_text(encoding="utf-8").splitlines()[1:] if l.strip()]
    except OSError:
        return [item("backup", "log-missing", "backup_log.tsv missing")]
    if not rows:
        return [item("backup", "log-empty", "backup log has no rows")]
    last = rows[-1]
    note = last[7] if len(last) > 7 else ""
    status = last[1] if len(last) > 1 else ""
    if status == "failed" and re.search(r"(?i)gitleaks", note):
        out.append(item("backup", "gitleaks", "Backup blocked: gitleaks flagged a possible secret in the latest backup", note[:200], category="security"))
    elif status == "failed":
        out.append(item("backup", "failed", "Latest backup failed", note[:200]))
    ok = [r for r in rows if len(r) > 1 and r[1] in ("ok", "pushed")]
    if ok:
        try:
            when = dt.datetime.strptime(ok[-1][0].replace(" ET", ""), "%Y-%m-%d %H:%M").replace(tzinfo=ET).timestamp()
            age_h = (ctx["now_ts"] - when) / 3600.0
            if age_h > BACKUP_MAX_AGE_H:
                out.append(item("backup", "stale", "No successful backup in %.0f hours (3 AM run expected daily)" % age_h, "last ok %s" % ok[-1][0]))
        except ValueError:
            pass
    else:
        out.append(item("backup", "none-ok", "No successful backup recorded"))
    return out


def _parse_iso(s):
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


_CAL_SKIP = re.compile(r"(?i)optional|\bhold\b|tentative|\btbd\b|payday|reminder|\bfocus\b|\bbusy\b")
_STOP = {"with", "from", "call", "meeting", "person", "that", "this", "your", "reservation"}


def _tokens(s):
    s = re.sub(r"hair\s+cut", "haircut", (s or "").lower())  # "The Hair Cut" and "Haircut with X" are one event
    return {w for w in re.findall(r"[a-z]{4,}", s) if w not in _STOP}


def calendar_conflicts(events, now_ts, horizon_h=48):
    """Pure. events = [{start,end,summary}]. Returns [(a,b,overlap_min)] of real double-bookings."""
    keep = []
    for e in events:
        s, en = _parse_iso(e.get("start", "")), _parse_iso(e.get("end", ""))
        if not s or not en or "T" not in e.get("start", ""):
            continue
        if _CAL_SKIP.search(e.get("summary", "")):
            continue
        if en.timestamp() <= now_ts or s.timestamp() >= now_ts + horizon_h * 3600:
            continue
        keep.append((s, en, e.get("summary", "")))
    keep.sort(key=lambda t: t[0])
    # Merge same-start listings of one event (one dinner can appear as 3 calendar entries): link events with the
    # same start time that share a meaningful word, transitively, and treat each cluster as one event.
    parent = list(range(len(keep)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(len(keep)):
        for j in range(i + 1, len(keep)):
            if keep[i][0] == keep[j][0] and (_tokens(keep[i][2]) & _tokens(keep[j][2])):
                parent[find(j)] = find(i)
    clusters = {}
    for i, e in enumerate(keep):
        clusters.setdefault(find(i), []).append(e)
    merged = []
    for grp in clusters.values():
        merged.append((grp[0][0], max(g[1] for g in grp), grp[0][2]))
    merged.sort(key=lambda t: t[0])
    out = []
    for i in range(len(merged)):
        for j in range(i + 1, len(merged)):
            a, b = merged[i], merged[j]
            if b[0] >= a[1]:
                continue
            ov = (min(a[1], b[1]) - b[0]).total_seconds() / 60.0
            if ov > 0:
                out.append((a, b, ov))
    return out


def check_calendar(ctx):
    out = []
    p = ctx["queue"] / "state" / "calendar-busy.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [item("calendar", "no-data", "Calendar snapshot missing or unreadable (state/calendar-busy.json)")]
    fetched = _parse_iso(data.get("fetched_at", ""))
    if fetched and (ctx["now_ts"] - fetched.timestamp()) / 3600.0 > CAL_STALE_H:
        out.append(item("calendar", "stale", "Calendar snapshot is %.0fh old; conflict check may be blind" % ((ctx["now_ts"] - fetched.timestamp()) / 3600.0),
                        "calendar-refresh launchd job owns the refresh"))
    for a, b, ov in calendar_conflicts(data.get("busy", []), ctx["now_ts"]):
        key = sha("%s|%s|%s|%s" % (a[0].isoformat(), a[2], b[0].isoformat(), b[2]))
        when = a[0].astimezone(ET).strftime("%a %b %d %H:%M")
        out.append(item("calendar", key, "Double-booking %s: \"%s\" overlaps \"%s\" by %d min" % (when, a[2][:50], b[2][:50], ov),
                        "", category="calendar"))
    return out


def check_board(ctx):
    """Board integrity (Dec 4 2026, tools/board_integrity_check.py): stale holds, aged Board ops, stale flush or
    export, quarantine growth, low sync %. Routine items; the detector raises or clears ALERT-BOARD-INTEGRITY
    through raise_alert (no iMessage) unless this is a dry run."""
    sys.path.insert(0, str(TOOLS))
    import board_integrity_check as bic
    dry = bool(ctx.get("dry_run"))
    res = bic.run(ctx["queue"], ctx["now_ts"], save_state=not dry, alert=not dry)
    out = []
    for f in res.get("findings", []):
        it = item("board", f["id"], "Board integrity: " + f["title"], json.dumps(res.get("facts", {}))[:300])
        it.update({"severity": "routine", "category": None, "why": "board integrity is routine (rules/HEALTH_SWEEP_RULE.md)",
                   "fp_text": f["kind"]})
        out.append(it)
    return out


def check_followups(ctx):
    """Promised-step follow-ups (rules/PROMISED_STEP_FOLLOWUP_RULE.md). Overdue items go to the digest as routine.
    Severe only when the item is on Rodney's escalation list (it has a severe category) AND is more than 24 h overdue."""
    import followups as fu
    out = []
    for r in fu.overdue(ctx["queue"], ctx["now"]):
        title = "Follow-up %s overdue %.0f h: %s (owner %s)" % (r["id"], r["hours_over"], r["task"], r["owner"])
        it = item("followups", r["id"], title, "due %s ET; close with tools/followups.py close %s --proof ..." % (r["due_at"], r["id"]))
        if r["severe"]:
            it.update({"severity": "severe", "category": r["category"],
                       "why": "promised step on Rodney's escalation list (%s) more than %d h overdue" % (r["category"], fu.SEVERE_AFTER_H),
                       "fp_text": "followup %s severe" % r["id"]})
        else:
            it.update({"severity": "routine", "category": None, "why": "overdue follow-up is routine unless on the escalation list and over 24 h",
                       "fp_text": "followup %s" % r["id"]})
        out.append(it)
    return out


def check_advisor_recs(ctx):
    """Adopted Advisor Loop recs (tools/advisor_rec_check.py): ticket within 1 h, started within 3 h, proof on finish.
    The checker raises or clears ALERT-ADVISOR-RECS itself (flag file, no iMessage) unless this is a dry run."""
    sys.path.insert(0, str(TOOLS))
    import advisor_rec_check as arc
    dry = bool(ctx.get("dry_run"))
    res = arc.run(ctx["queue"], now=ctx["now_ts"], alert=not dry, write=not dry)
    out = []
    for r in res.get("rows", []):
        if r["status"] in arc.FAIL_STATES:
            it = item("advisor_recs", "%s:%s" % (r["session"], r["rec"]),
                      "Advisor rec %s %s is %s: %s" % (r["session"][-13:], r["rec"], r["status"], r["reason"]), r["ticket"])
            it.update({"severity": "routine", "category": None, "why": "adopted advisor recs without proof are routine, the checker alerts itself",
                       "fp_text": "advisor rec " + r["status"]})
            out.append(it)
    return out


CHECKS = {"inbox": check_inbox, "flags": check_flags, "mini": check_mini, "core": check_core, "deploys": check_deploys,
          "ci": check_ci, "auth": check_auth, "secrets": check_secrets, "backup": check_backup, "calendar": check_calendar,
          "board": check_board, "followups": check_followups, "advisor_recs": check_advisor_recs}


# ---------------------------------------------------------------- decide, alert, digest
def finalize_items(items):
    for it in items:
        if it.get("severity") in ("severe", "routine") and it.get("why"):
            continue
        sev, cat, why = classify(it["source"].upper() if it["source"] == "flag" else "", it.get("fp_text") or ("%s %s" % (it["title"], it["detail"])),
                                 category=it.get("category"))
        if it.get("severity") == "severe":
            sev, cat = "severe", it.get("category") or cat
        it.update({"severity": sev, "category": cat, "why": why})
    return items


def fp_of(it):
    return norm_fp(it.get("fp_text") or "%s|%s" % (it["title"], it.get("detail", "")))


def plan_alerts(store, severe, now_ts, seed):
    """Decide which severe items alert now. Mutates store['alerted']. Returns (to_alert, suppressed)."""
    al = store.data["alerted"]
    to_alert, suppressed = [], []
    live_ids = set()
    for it in severe:
        iid, fp = it["id"], fp_of(it)
        live_ids.add(iid)
        rec = al.get(iid)
        reason = None
        if seed:
            al[iid] = {"fp": fp, "first": now_ts, "last_alert": now_ts, "count": 0, "open": True, "baseline": True, "title": it["title"]}
            suppressed.append((it, "baseline at install"))
            continue
        if rec is None:
            reason = "new"
        elif rec.get("fp") != fp:
            reason = "changed"
        elif now_ts - rec.get("last_alert", 0) >= REALERT_SEC and rec.get("count", 0) < MAX_REMINDERS and rec.get("open", True):
            reason = "reminder (still open after 24h)"
        elif not rec.get("open", True) and now_ts - rec.get("last_alert", 0) >= REALERT_SEC:
            reason = "recurred after 24h"
        if reason is None:
            if rec is not None:
                rec["open"] = True
            suppressed.append((it, "deduped: alerted %.1fh ago" % ((now_ts - rec.get("last_alert", now_ts)) / 3600.0)))
            continue
        to_alert.append((it, reason))
    for iid, rec in al.items():
        if iid not in live_ids:
            rec["open"] = False
    return to_alert, suppressed


def compose_message(to_alert, now=None):
    import slack_format
    n = len(to_alert)
    bullets = []
    for it, reason in to_alert:
        tag = it.get("category") or "severe"
        bullets.append("%s: %s%s" % (tag.capitalize(), it["title"][:170], "" if reason == "new" else " (%s)" % reason.split(" (")[0]))
    title = "Needs you: %d severe health item%s" % (n, "" if n == 1 else "s")
    return slack_format.compose(title, status="alert", bullets=bullets)


def post_severe(ctx, to_alert):
    """Post one bundled message. Returns (status, text)."""
    import slack_post
    import slack_rate
    text = compose_message(to_alert, ctx["now"])
    if ctx["dry_run"]:
        return "dry-run (no post)", text
    poster = ctx.get("poster") or slack_post.post
    q = ctx["queue"]
    try:
        allowed, why = slack_rate.can_post_exception(q, "needs-rodney", now=ctx["now"])
        if allowed:
            poster("needs-rodney", text)
            slack_rate.record_exception(q, "needs-rodney", now=ctx["now"])
            return "posted to #needs-rodney", text
        slack_rate.enqueue_items(q, "needs-rodney", [{"id": "hs-" + sha(text), "kind": "text", "text": text}], now=ctx["now"])
        return "held for next #needs-rodney digest (%s)" % why, text
    except Exception as exc:  # noqa: BLE001
        status = "slack-failed: %s" % str(exc)[:120]
        fb = ctx.get("imsg_fallback")
        if fb is not None:
            try:
                fb(text)
                return status + "; iMessage fallback sent", text
            except Exception as exc2:  # noqa: BLE001
                return status + "; fallback failed: %s" % str(exc2)[:80], text
        return status, text


def imsg_fallback_real(queue):
    def send(text):
        folder = Path(queue) / "msgs-system-alert"
        folder.mkdir(parents=True, exist_ok=True)
        f = folder / "health-sweep.txt"
        f.write_text(re.sub(r"[*:]", "", text) + "\n", encoding="utf-8")
        rc, so, se = run([str(Path(queue) / "tools" / "imsg_send.sh"), "+15555550103", str(f)], timeout=120)
        if rc != 0:
            raise RuntimeError("imsg rc=%d %s" % (rc, (so or se)[:80]))
    return send


def write_digest(ctx, store, result):
    d = store.dir / "digests"
    d.mkdir(parents=True, exist_ok=True)
    day = now_et(ctx["now"]).strftime("%Y-%m-%d")
    lines = ["# Health sweep digest %s (non-severe items; never pushed to Rodney)" % day,
             "Last sweep: %s. Severe items alerted today: %d. Routine items open: %d." % (stamp(ctx["now"]), len(store.data["severe_today"]), len(store.data["routine"])), ""]
    if store.data["severe_today"]:
        lines.append("## Severe items alerted today (already sent)")
        for s in store.data["severe_today"]:
            lines.append("- %s  [%s] %s" % (s["at"], s["category"], s["title"]))
        lines.append("")
    base = [(i, r) for i, r in store.data["alerted"].items() if r.get("baseline") and r.get("open")]
    if base:
        lines.append("## Severe items already open when the sweep was installed (baseline, not re-posted)")
        for i, r in base:
            lines.append("- %s: %s" % (i, r.get("title", "")))
        lines.append("")
    by = {}
    for iid, r in store.data["routine"].items():
        by.setdefault(r["source"], []).append((iid, r))
    lines.append("## Routine items (logged and auto-handled where possible)")
    if not by:
        lines.append("- none")
    for src in sorted(by):
        lines.append("### %s" % src)
        for iid, r in sorted(by[src], key=lambda t: t[1]["first"]):
            lines.append("- %s (first %s, seen %d sweeps)%s" % (r["title"], r["first_at"], r["n"], "; auto: %s" % r["auto"] if r.get("auto") else ""))
    if store.data["events"]:
        lines += ["", "## Auto-handled actions today"] + ["- %s" % e for e in store.data["events"][-40:]]
    m = ctx.get("metrics")
    if m:
        lines += ["", "## Mini now", "- cpu idle %.0f%%, load1 %.0f, memory free %d%%, swap used %.1f GB, disk free %.0f GB" % (
            m["cpu_idle"], m["load1"], m["mem_free_pct"], m["swap_used_mb"] / 1000.0, m["disk_free_gb"])]
    (d / ("%s.md" % day)).write_text("\n".join(lines) + "\n", encoding="utf-8")


def sweep(queue, dry_run=False, checks=None, seed=True, now=None, poster=None, imsg_fallback=None):
    queue = Path(queue)
    now = now_et(now)
    now_ts = now.timestamp()
    store = Store(queue)
    ctx = {"queue": queue, "store": store, "now": now, "now_ts": now_ts, "dry_run": dry_run, "consume": [], "events": store.data["events"],
           "poster": poster, "imsg_fallback": imsg_fallback}
    day = now.strftime("%Y-%m-%d")
    if store.data["routine_day"] != day:
        store.data.update({"routine_day": day, "routine": {}, "events": [], "severe_today": []})
        ctx["events"] = store.data["events"]
    findings, errors = [], []
    for name in (checks or ALL_CHECKS):
        fn = CHECKS.get(name)
        if not fn:
            errors.append("unknown check %s" % name)
            continue
        try:
            findings.extend(fn(ctx))
        except Exception as exc:  # noqa: BLE001 - a broken check is a routine finding, never a crash
            findings.append(item("sweep", "check-" + name, "Health check '%s' crashed: %s" % (name, str(exc)[:120])))
    finalize_items(findings)
    severe = [f for f in findings if f["severity"] == "severe"]
    routine = [f for f in findings if f["severity"] != "severe"]
    first_run = not store.data.get("seeded")
    do_seed = seed and first_run and not dry_run
    to_alert, suppressed = plan_alerts(store, severe, now_ts, do_seed) if not dry_run else _plan_readonly(store, severe, now_ts)
    status, text = "none", ""
    posted = False
    if to_alert:
        status, text = post_severe(ctx, to_alert)
        posted = status.startswith("posted") or status.startswith("held") or "fallback sent" in status
        if not dry_run:
            for it, reason in to_alert:
                rec = store.data["alerted"].get(it["id"])
                if posted:
                    cnt = 0 if reason in ("new", "changed", "recurred after 24h") else (rec or {}).get("count", 0) + 1
                    store.data["alerted"][it["id"]] = {"fp": fp_of(it), "first": (rec or {}).get("first", now_ts), "last_alert": now_ts,
                                                       "count": cnt, "open": True, "title": it["title"]}
                    store.data["severe_today"].append({"at": now.strftime("%H:%M"), "category": it.get("category"), "title": it["title"]})
                else:
                    store.data["alerted"].pop(it["id"], None)  # retry next sweep
    for it in routine:
        r = store.data["routine"].setdefault(it["id"], {"source": it["source"], "title": it["title"], "first": now_ts, "first_at": now.strftime("%H:%M"), "n": 0, "auto": ""})
        r["n"] += 1
        r["title"] = it["title"]
        if it.get("auto"):
            r["auto"] = it["auto"]
    # routine items that cleared are dropped from today's open list
    live = {i["id"] for i in routine}
    for iid in list(store.data["routine"]):
        if iid not in live and now_ts - store.data["routine"][iid]["first"] > 0 and store.data["routine"][iid].get("n", 0) >= 1:
            store.data["routine"][iid]["cleared"] = True
    store.data["routine"] = {k: v for k, v in store.data["routine"].items() if not v.get("cleared")}
    dispositions = build_dispositions(to_alert, suppressed, posted, status, do_seed, dry_run)
    result = {"at": stamp(now), "dry_run": dry_run, "dispositions": dispositions, "drift_reading": drift_trigger_context(queue), "findings": len(findings), "severe": len(severe), "routine": len(routine),
              "alert_status": status, "alerted": [(i["id"], r) for i, r in to_alert],
              "suppressed": [(i["id"], w) for i, w in suppressed], "seeded": do_seed, "errors": errors,
              "would_post": text if dry_run else "", "routine_titles": [r["title"] for r in routine][:60],
              "severe_titles": [(s["id"], s["category"], s["title"]) for s in severe]}
    if not dry_run:
        if do_seed:
            store.data["seeded"] = True
        for f in ctx["consume"]:
            try:
                shutil.move(str(f), str(store.dir / "processed" / ("%s-%s" % (now.strftime("%Y%m%d-%H%M%S"), f.name))))
            except OSError:
                pass
        m = ctx.get("metrics")
        if m:
            with (store.dir / "metrics.tsv").open("a", encoding="utf-8") as fh:
                fh.write("%s\t%.1f\t%.1f\t%d\t%.0f\t%.0f\n" % (stamp(now), m["load1"], m["cpu_idle"], m["mem_free_pct"], m["swap_used_mb"], m["disk_free_gb"]))
        store.data["events"] = store.data["events"][-200:]
        store.save()
        write_digest(ctx, store, result)
        dp = store.dir / "dispositions.tsv"
        new = not dp.exists()
        with dp.open("a", encoding="utf-8") as fh:
            if new:
                fh.write("\t".join(DISP_COLS) + "\n")
            for d in dispositions:
                fh.write("\t".join([stamp(now), d["id"], d["category"], "yes" if d["eligible"] else "no", d["disposition"],
                                     re.sub(r"[\t\n]+", " ", d["reason"])[:160], "no"]) + "\n")
        with (store.dir / "sweep.log.tsv").open("a", encoding="utf-8") as fh:
            fh.write("%s\tsevere=%d\troutine=%d\talerted=%d\t%s\n" % (stamp(now), len(severe), len(routine), len(to_alert), status))
        try:
            import mini_watch_common
            mini_watch_common.log_event(queue, "health-sweep", "sweep", "severe=%d routine=%d alerted=%d status=%s" % (len(severe), len(routine), len(to_alert), status))
        except Exception:  # noqa: BLE001
            pass
        try:  # deliver any held #needs-rodney digest that has come due
            import slack_rate
            import slack_post
            if slack_rate.pending_items(queue, "needs-rodney"):
                slack_rate.flush_due(queue, now=now, poster=poster or slack_post.post, channels=["needs-rodney"])
        except Exception:  # noqa: BLE001
            pass
        try:
            import reroute_guard
            reroute_guard.scan(queue=queue, now=now)
        except Exception:  # noqa: BLE001
            pass
    return result


DISP_COLS = ["at_et", "id", "category", "eligible", "disposition", "reason", "dry_run"]


def build_dispositions(to_alert, suppressed, posted, status, seeded, dry_run):
    """One row per severe finding: eligible flag plus alerted | deduplicated | suppressed with a reason.
    Pure; unit tested. eligible is False only for the install-time baseline (open before the sweep existed)."""
    rows = []
    for it, reason in to_alert:
        if dry_run:
            disp, why = "suppressed", "dry run, would alert (%s)" % reason
        elif posted:
            disp, why = "alerted", "%s; %s" % (reason, status)
        else:
            disp, why = "suppressed", "delivery failed, retried next sweep (%s)" % status[:80]
        rows.append({"id": it["id"], "category": it.get("category") or "", "eligible": True, "disposition": disp, "reason": why})
    for it, why in suppressed:
        deduped = why.startswith("deduped")
        rows.append({"id": it["id"], "category": it.get("category") or "", "eligible": not seeded,
                     "disposition": "deduplicated" if deduped else "suppressed", "reason": why})
    return rows


def drift_trigger_context(queue):
    """Last taskboard_drift reading with its trigger type (scheduled or event), so an event-triggered reading
    is never mistaken for a scheduled check. Empty dict when there is no log."""
    try:
        import taskboard_drift as td
        p = Path(queue) / "state" / "taskboard_drift.tsv"
        lines = p.read_text(encoding="utf-8").splitlines() if p.is_file() else []
        if len(lines) < 2:
            return {}
        row = dict(zip(lines[0].split("\t"), lines[-1].split("\t")))
        return {"at": row.get("date_et", ""), "status": row.get("status", ""), "trigger": td.trigger_type(row.get("note", "")),
                "streak": row.get("streak", "")}
    except Exception:  # noqa: BLE001
        return {}


def _plan_readonly(store, severe, now_ts):
    """Dry-run planning on a copy of the alert state, so nothing is mutated or saved."""
    import copy
    real = store.data["alerted"]
    store.data["alerted"] = copy.deepcopy(real)
    try:
        return plan_alerts(store, severe, now_ts, False)
    finally:
        store.data["alerted"] = real


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--queue", default=str(Path(os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--checks", default="")
    ap.add_argument("--no-seed", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    queue = Path(a.queue)
    (queue / "state" / "health-sweep").mkdir(parents=True, exist_ok=True)
    lock = (queue / "state" / "health-sweep" / "sweep.lock").open("a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("health-sweep: another sweep is running; skipping")
        return 0
    checks = [c.strip() for c in a.checks.split(",") if c.strip()] or None
    real_queue = queue.resolve() == (Path.home() / "agent-queue").resolve()
    live_ok = real_queue or os.environ.get("AQ_SLACK_NOTIFY") == "1"
    dry = a.dry_run or not live_ok  # a throwaway queue never posts to Slack unless explicitly enabled
    fb = imsg_fallback_real(queue) if (live_ok and not dry) else None
    res = sweep(queue, dry_run=dry, checks=checks, seed=not a.no_seed, imsg_fallback=fb)
    if a.json or dry:
        print(json.dumps(res, indent=1, default=str))
    else:
        print("health-sweep %s severe=%d routine=%d alerted=%d status=%s" % (res["at"], res["severe"], res["routine"], len(res["alerted"]), res["alert_status"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
