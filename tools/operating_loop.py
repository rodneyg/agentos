#!/usr/bin/env python3
"""Autonomous operating loop (Rodney t1460u, Nov 26 2026 4:08 PM ET).

"We need to eliminate my role as the daily scheduler of this operation." Before this module the Mini had
many good reactive parts (dispatcher, value_dispatch, idle_cause, stall_detector, econ_supply,
opportunity_engine, discovery_strategies, outcome_engine, hold_resolver, supply_gate, policy) but nothing
owned the whole portfolio: nobody compared pathways by measured value, kept an explore budget, checked that a
corrective action actually worked, escalated to a different response when it did not, or learned which
responses work. Rodney was doing that by hand each morning, afternoon and night.

One deterministic tick (launchd, every 10 min, RunAtLoad) runs:
  1 OBSERVE   pure readers over existing records: capacity/live (events.log dispatch-capacity), eligible ready
              work by pathway and value class, launch mix, outcomes, value points (economic-pathways five
              levels + ATS confirmations + cash), Instinct/Dots handoffs (handoff-reconcile.tsv), model quotas
              (codex/gemini/claude), prohibitions (policy blackout windows, OUTREACH_HALT, Vercel pause,
              PAUSED, disk floor, supply_gate, state/operating-loop/prohibit.json), discovery strategy fit
              (opportunity-yield.tsv + opportunity-ledger.tsv), finished products, high-value opportunities.
  2 DETECT    queue_exhausted, handoff_stall, low_fit_strategy, quota_hit, product_done, high_value,
              prohibited, idle_with_work, plus template_flood and explore_starved.
  3 SCORE     value_weight[pathway] x expected outcome x urgency x compounding / cost; top actions per tick.
  4 ALLOCATE  state/operating-loop/allocation.json: explore share (20%, 10-30%), per-pathway floor 5% and
              cap 40%, prohibited activities, retired strategies, folder bias. dispatch_pass._dispatch_rank adds
              rank_bias() INSIDE a value class (execute > qualify > product > template never changes);
              opportunity_engine.pick_arms skips retired strategies.
  5 ACT       through existing actuators only (econ_supply, apply_stager, idle_cause, stall_detector state,
              overnight_topup.stage_specs, launchctl kickstart of the dispatcher, capacity-style parking).
              The loop itself never sends, posts, applies, purchases or signs anything.
  6 VERIFY    every decision carries a verify spec with a deadline. Verified early or failed at the deadline;
              a failed response escalates to the next rung of that detector's ladder.
  7 LEARN     response success rates reorder ladders; pathway weights move (EMA) toward measured value points
              per machine hour; exhausted ladders write state/postmortems.jsonl entries; a daily review ticket
              (LLM, bounded) may nudge weights within +-25%.

LLM use is bounded (llm_daily_max, Codex allowance must be open) and limited to: exploration ideas when the
curated list is used up, investigating an anomaly whose ladder is exhausted, and the daily outcome review.
Genuine exceptions go to needs_rodney_guard (batched into the 8:30 PM and 5:00 AM windows unless urgent).
Watchdog: `operating_loop.py watchdog` (own launchd job, every 15 min) alerts when the tick stops or the
loop stops producing value-weighted outcomes, and kickstarts the loop. The tick kickstarts a stale watchdog.

t1900u (Dec 1 2026) self-sustaining, goal-driven backlog, inside this loop (no parallel system): backlog depth per
agent lane in USEFUL agent-hours (capacity_view useful_h vs slots x horizon; templates, in-flight work and deliverables
Rodney does not consume are not useful), six work sources (goals, follow_through, lessons, experiments, maintenance,
external) with an empty source refilled through its existing generator (source_gap), lane_underutilized diagnosed
(provider, pause, CPU, holds, supply) and resolved by the actuator the diagnosis names, pregen_check before every
loop-staged spec (consumption preferences, prohibitions, open duplicates, dependencies, retired experiments), the
priority formula EV x P(success) x urgency x compounding / effort ordering dispatch inside a class, and experiment
results written to the Reflexion memory (postmortem.record_recovery_loop). Status lines: "Backlog useful agent-h",
"Sources", "Underutilized", "Top priority". Rejections: state/operating-loop/pregen-rejected.jsonl.
State: state/operating-loop/{state.json,allocation.json,decisions.jsonl,heartbeat.json,watchdog.json,
history.jsonl,escalations-pending.jsonl,status.txt,prohibit.json}. Config: config/operating_loop.json.
Usage: operating_loop.py tick [--dry-run] | watchdog | status | decisions [--n N] | allocation | observe
Stdlib only, Python 3.9. Every observer and actuator is isolated: one failure never stops the tick.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/Detroit")
except Exception:  # noqa: BLE001
    ET = None

PATHWAYS = ("jobs", "consulting", "products", "partnerships", "distribution", "explore")
APPROVAL = ("Approved by: Example Owner (t1460u, Nov 26 2026 4:08 PM ET: permanent autonomous operating loop; "
            "standing rule t1443u keep work going without asking; spending, sends, security and binding "
            "commitments keep their approval rules)")
DEFAULTS = {
    "tick_min": 10,
    "explore_share": 0.20, "explore_min": 0.10, "explore_max": 0.30,
    "pathway_floor": 0.05, "pathway_cap": 0.40,
    "mix_window_h": 3,
    "min_useful_ready": 6,
    "template_buffer": 12,
    "low_fit_min_n": 20, "low_fit_rate": 0.05, "exhausted_runs": 10, "retire_hours": 72,
    "handoff_unanswered_h": 3,
    "idle_ticks": 2, "idle_floor": 3,
    "llm_daily_max": 4,
    "stage_max_per_tick": 3,
    "max_actions_per_tick": 8,
    "heartbeat_stale_min": 35,
    "no_value_hours": 48,
    "points": {"opportunity_created": 0.2, "externally_validated": 5.0, "economic_commitment": 25.0,
               "money_earned": 100.0, "app_confirmed": 1.0, "cash_usd": 0.1},
    "report_windows": ["20:20-20:40", "04:45-05:05"],
    "learn_alpha": 0.2,
    "weight_min": 0.2, "weight_max": 3.0,
    "contact_blackout_factor": 0.5,
    "disk_floor_gb": 10, "disk_target_gb": 50,
    # CPU as a capacity signal: free slots are capped by CPU headroom (cpus x target load per core minus load1)
    "cpu_target_per_core": 1.5, "cpu_saturated_per_core": 2.0, "cpu_stage_max": 1,
    "capacity_view_max_age_min": 20,
    # t1484u/t1487u/t1488u daily caps (cheap-model tickets; CPU guard still caps staging per tick)
    # t1900u backlog depth in useful agent-hours: target = slots x horizon (longer overnight); a lane under
    # lane_underutil_ratio of its target with a free slot for lane_underutil_ticks ticks is diagnosed and resolved.
    "lane_depth_horizon_h": 2.0, "lane_depth_horizon_night_h": 4.0, "lane_underutil_ratio": 0.5,
    "lane_underutil_ticks": 2, "lane_depth_horizon_cap": {"cloud": 1.0},  # cloud_fill sizes cloud to 1 h (PR debt)
    "source_refill_every_h": 6, "source_refill_max": 3, "priority_bias_top": 10,
    "multiply_daily_max": 3, "multiply_parents_per_ticket": 3, "lane_daily_max": 4, "exp_daily_max": 3,
    "multiply_exclude": ["company-01", "company-02", "company-03", "company-04", "company-05", "company-06", "company-07", "company-08",
                         "company-09 studios", "company-10", "company-11", "Person-02", "Person-01", "formerco", "partnerco"],
    # t1466u workstreams: evidence-based invest more / hold / less
    "ws_min_actions": 5, "ws_patience_h": 72, "ws_more_factor": 1.15, "ws_less_factor": 0.85,
    "ws_pathways": {"agent-services": "consulting", "network-activation": "partnerships", "network": "partnerships",
                    "product-distribution": "distribution", "distribution": "distribution",
                    "demand-discovery": "explore"},  # interview-prep retired t1900u: Rodney does not read it
    "explore_candidates": [
        {"slug": "paid-technical-writing", "pathway": "consulting",
         "idea": "Paid technical writing programs (developer blogs that pay per article) for iOS, AI agents and payments topics Rodney already ships"},
        {"slug": "marketplace-integrations", "pathway": "products",
         "idea": "Monetizable listings for existing products in app marketplaces (Shopify App Store, Chrome Web Store paid tier, Raycast store) where buyers already search"},
        {"slug": "devrel-contracts", "pathway": "consulting",
         "idea": "Short developer-relations and sample-app contracts from API companies (paid sample apps, SDK quickstarts)"},
        {"slug": "workshops-cohorts", "pathway": "partnerships",
         "idea": "Paid workshops or guest sessions with existing course and community operators (Maven, bootcamps, meetups) on shipping AI agents"},
        {"slug": "existing-product-friction", "pathway": "products",
         "idea": "Top user-reported friction in SafeDose, Vouch, ScreenHawk or Safe (reviews, issues, support mail) fixed with existing code, then measured by activation or retention"},
        {"slug": "open-source-sponsorship", "pathway": "partnerships",
         "idea": "Company sponsorships and paid support for Rodney's public repos with measured stars or installs"},
        {"slug": "fractional-mobile-lead", "pathway": "jobs",
         "idea": "Fractional or contract-to-hire mobile and AI lead roles posted on funded-startup boards (not the ATS sweeps already running)"},
        {"slug": "agency-white-label", "pathway": "consulting",
         "idea": "White-label build capacity for small agencies that publicly list mobile or AI-agent overflow work"},
    ],
}

# Agent OS defaults (Rodney, Dec 2 2026, permanent): ambitious output (min 10 recipients per send, default 10-30 per wave)
# and aggressive 24/7 operation are infrastructure defaults loaded from tools/agent_os_defaults.py. config/operating_loop.json
# can still override a key; the consequential gate and policy gates are untouched.
try:
    import agent_os_defaults as _aod
    for _k, _v in _aod.operating_loop_defaults().items():
        DEFAULTS.setdefault(_k, _v)
except Exception:  # noqa: BLE001
    _aod = None

# pathway by slug; first match wins. "oploop-<pathway>-" tickets carry their pathway explicitly.
_PW_RULES = [
    ("explore", re.compile(r"(^|-)explore(-|$)|new-pathway")),
    ("jobs", re.compile(r"(^|-)(apply|job|jobs|role|roles|ats|recruiter|interview|resume|hiring|salary|"
                        r"job-discovery|workday|greenhouse|ashby|lever)(-|$)")),
    ("partnerships", re.compile(r"(^|-)(investor|investors|partner|partners|partnership|partnerships|affiliate|"
                                r"relationship|relationships|reconnect|intro|alumni|sponsor|grant|grants|"
                                r"fractional|referral|referrals)(-|$)")),
    ("consulting", re.compile(r"(^|-)(ada|a11y|consult|consulting|rfp|proposal|lead|leads|buyer|buyers|outreach|"
                              r"agency|subcontract|app-review|invoice|conversion|acquisition|revenue|offer|"
                              r"checkout|pricing)(-|$)")),
    ("distribution", re.compile(r"(^|-)(launch|product-hunt|ph|directory|directories|community|newsletter|"
                                r"distribution|awesome|submit|listing|seo|store-listing|reddit|hn|show-hn|"
                                r"screenshots|readme|demo|loom)(-|$)")),
]
CONTACT_RE = r"(^|-)(send|outreach-send|ada-outreach-send|nudge|follow-?up|reconnect|post|publish|reply-send|dm)(-|$)"
HV_STAGES = {"replied", "interested", "meeting", "call", "proposal", "negotiating", "won", "interview",
             "offer", "positive", "booked"}
_TID = re.compile(r"^(t-\d+[a-z]?(\.a\d+)?|os-\d+-\d+)-")


# --------------------------------------------------------------------------- basics
def now_et(now: float | None = None) -> dt.datetime:
    t = time.time() if now is None else float(now)
    return dt.datetime.fromtimestamp(t, ET) if ET else dt.datetime.fromtimestamp(t)


def stamp(now: float | None = None) -> str:
    return now_et(now).strftime("%Y-%m-%d %H:%M:%S ET")


def sd(q: Path) -> Path:
    p = Path(q) / "state" / "operating-loop"
    p.mkdir(parents=True, exist_ok=True)
    return p


def load_config(q: Path) -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    try:
        user = json.loads((Path(q) / "config" / "operating_loop.json").read_text(encoding="utf-8"))
        for k, v in user.items():
            if k.startswith("_"):
                continue
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    except (OSError, ValueError):
        pass
    return cfg


def _jload(path: Path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _jsave(path: Path, obj) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, default=str, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _append_jsonl(path: Path, obj) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(obj, default=str, sort_keys=True) + "\n")


def _tail(path: Path, max_bytes: int = 400_000) -> list:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - max_bytes))
            data = fh.read().decode("utf-8", "replace")
    except OSError:
        return []
    lines = data.splitlines()
    return lines[1:] if size > max_bytes else lines


def _tsv(path: Path) -> list:
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    if not lines:
        return []
    head = lines[0].split("\t")
    return [dict(zip(head, l.split("\t"))) for l in lines[1:] if l.strip()]


def _parse_ts(text: str):
    text = (text or "").strip().replace(" ET", "")
    if not text:
        return None
    for cand in (text, text[:25], text[:19]):
        try:
            d = dt.datetime.fromisoformat(cand)
            if d.tzinfo is None and ET:
                d = d.replace(tzinfo=ET)
            return d.timestamp()
        except ValueError:
            continue
    for fmt, n in (("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%d %H:%M", 16)):
        try:
            d = dt.datetime.strptime(text.replace("T", " ")[:n], fmt)
            if ET:
                d = d.replace(tzinfo=ET)
            return d.timestamp()
        except ValueError:
            continue
    return None


def slug_of(name) -> str:
    n = Path(str(name)).name.lower()
    n = _TID.sub("", n)
    return re.sub(r"^topup-", "", n)


def pathway_of(name) -> str:
    s = slug_of(name)
    m = re.match(r"^oploop-(jobs|consulting|products|partnerships|distribution|explore)-", s)
    if m:
        return m.group(1)
    for pw, rx in _PW_RULES:
        if rx.search(s):
            return pw
    return "products"


def work_class(name) -> str:
    try:
        import value_dispatch
        return value_dispatch.classify(name)
    except Exception:  # noqa: BLE001
        return "other"


def _log_event(q: Path, event: str, detail: str) -> None:
    try:
        with (Path(q) / "events.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp()}\toperating-loop\t{event}\t{detail.replace(chr(9), ' ')[:600]}\n")
    except OSError:
        pass


# --------------------------------------------------------------------------- observe
def obs_capacity(q: Path, now: float) -> dict:
    out = {"live": 0, "cap": 8, "free": 0, "eligible_ready": 0, "state": "unknown", "dispatcher_age_min": None,
           "dispatch_on": (q / "DISPATCH_ON").exists(),
           "paused": any((q / f).exists() for f in ("PAUSED", "MEETING_PAUSE"))}
    lines = _tail(q / "events.log", 1_500_000)
    for line in reversed(lines):
        if "\tdispatch-capacity\t" in line:
            for k in ("live", "cap", "eligible_ready", "cloud_live"):
                m = re.search(rf"\b{k}=(\d+)", line)
                if m:
                    out[k] = int(m.group(1))
            m = re.search(r"\bstate=(\w+)", line)
            out["state"] = m.group(1) if m else "unknown"
            out["capacity_at"] = _parse_ts(line[:19])
            break
    for line in reversed(lines):
        if "\tlaunchd-pass\tmode=dispatch" in line:
            t = _parse_ts(line[:19])
            if t:
                out["dispatcher_age_min"] = round((now - t) / 60, 1)
            break
    out["slot_free"] = max(0, out["cap"] - out["live"])
    out.update(host_load())
    if out.get("cpus"):
        cfg = load_config(q)
        head = max(0, int(out["cpus"] * float(cfg["cpu_target_per_core"]) - float(out["load1"])))
        out["cpu_headroom"] = head
        out["cpu_saturated"] = float(out["load_per_core"]) >= float(cfg["cpu_saturated_per_core"])
        out["free"] = min(out["slot_free"], head)
    else:
        out["free"] = out["slot_free"]
    return out


def host_load() -> dict:
    """load1 and cpu count. OPLOOP_LOADAVG="load1,cpus" overrides (tests run on the busy Mini)."""
    env = os.environ.get("OPLOOP_LOADAVG")
    try:
        if env:
            l1, n = (float(x) for x in env.split(","))
            n = int(n)
        else:
            l1, n = os.getloadavg()[0], (os.cpu_count() or 1)
        return {"load1": round(l1, 1), "cpus": n, "load_per_core": round(l1 / max(1, n), 2)}
    except (OSError, ValueError, AttributeError):
        return {}


def _eligible(folder: Path, claimed: Path, now: float) -> bool:
    try:
        import lane_supply
        return lane_supply._eligible(folder, claimed, now_et(now))
    except Exception:  # noqa: BLE001
        if not folder.is_dir() or (folder / "RESULT.md").exists() or (folder / "HOLD").exists():
            return False
        return (folder / "APPROVED").is_file() and (folder / "VERIFY.sh").is_file()


def obs_queue(q: Path, now: float) -> dict:
    claimed = q / "dispatch" / "claimed"
    out = {"by": {}, "useful": 0, "templates": [], "high_value": [], "staged": 0, "staged_by": {},
           "eligible": 0, "names": []}
    for root, key in ((q / "ready", "ready"), (q / "next-queue", "staged")):
        if not root.is_dir():
            continue
        for f in sorted(root.iterdir()):
            if not f.name.startswith("T-") or not _eligible(f, claimed, now):
                continue
            pw, cls = pathway_of(f.name), work_class(f.name)
            out["names"].append(f.name)
            if key == "staged":
                out["staged"] += 1
                out["staged_by"][pw] = out["staged_by"].get(pw, 0) + 1
                continue
            out["eligible"] += 1
            b = out["by"].setdefault(pw, {})
            b[cls] = b.get(cls, 0) + 1
            if cls == "template":
                try:
                    mt = f.stat().st_mtime
                except OSError:
                    mt = now
                out["templates"].append({"name": f.name, "family": re.sub(r"-\d{8}.*$|-r\d+$", "", slug_of(f.name)),
                                         "mtime": mt})
            else:
                out["useful"] += 1
            v = ""
            try:
                if (f / "VALUE").is_file():
                    v = (f / "VALUE").read_text(encoding="utf-8").strip()[:1].upper()
            except OSError:
                pass
            if v == "A":
                out["high_value"].append(f.name)
    return out


def _launch_rows(q: Path, since: float) -> list:
    rows = []
    for line in _tail(q / "dispatch" / "launched.tsv", 600_000):
        p = line.split("\t")
        if len(p) < 3:
            continue
        t = _parse_ts(p[2])
        if t is None or t < since:
            continue
        rows.append({"key": p[0], "name": Path(p[1]).name, "t": t})
    return rows


def obs_mix(q: Path, now: float, window_h: float) -> dict:
    rows = _launch_rows(q, now - window_h * 3600)
    by = {}
    for r in rows:
        pw = pathway_of(r["name"])
        by[pw] = by.get(pw, 0) + 1
    tot = sum(by.values())
    return {"n": tot, "by": by, "share": {k: v / tot for k, v in by.items()} if tot else {}, "rows": rows[-400:]}


def obs_outcomes(q: Path, now: float) -> dict:
    names = {r["key"]: r["name"] for r in _launch_rows(q, now - 8 * 86400)}
    out = {"24h": {}, "7d": {}, "machine_min_7d": {}, "passed_24h": []}
    for line in _tail(q / "dispatch" / "outcomes.tsv", 1_500_000):
        p = line.split("\t")
        if len(p) < 7:
            continue
        end = _parse_ts(p[2])
        if end is None or end < now - 7 * 86400:
            continue
        st = _parse_ts(p[1]) or end
        name = names.get(p[0], p[0])
        pw = pathway_of(name)
        ok = p[6].strip().upper() == "PASS"
        for win, since in (("24h", now - 86400), ("7d", now - 7 * 86400)):
            if end >= since:
                d = out[win].setdefault(pw, {"n": 0, "pass": 0})
                d["n"] += 1
                d["pass"] += int(ok)
        if ok and end >= now - 86400:
            out["passed_24h"].append(name)
        out["machine_min_7d"][pw] = round(out["machine_min_7d"].get(pw, 0.0) + max(0.0, (end - st) / 60), 1)
    out["passed_24h"] = out["passed_24h"][-2000:]
    return out


def obs_value(q: Path, now: float, cfg: dict) -> dict:
    pts = {pw: 0.0 for pw in PATHWAYS}
    W = cfg["points"]
    ep = _jload(q / "funnels" / "economic-pathways.json", {})
    for r in ep.get("five_levels") or []:
        name = str(r.get("pathway") or "")
        pw = ("jobs" if name == "employment" else "consulting" if name.startswith("consulting")
              else "products" if name.startswith("products") else "partnerships" if name == "relationships"
              else "explore")
        for lvl in ("opportunity_created", "externally_validated", "economic_commitment", "money_earned"):
            pts[pw] += float(r.get(lvl) or 0) * float(W.get(lvl, 0))
    apps = _tsv(q / "state" / "external_confirmations.tsv")
    pts["jobs"] += len(apps) * float(W["app_confirmed"])
    apps_24h = sum(1 for r in apps if (_parse_ts(r.get("confirmed_at", "")) or 0) >= now - 86400)
    cash = float(((ep.get("cash_received") or {}).get("amount")) or 0)
    pts["consulting"] += cash * float(W["cash_usd"])
    return {"points": {k: round(v, 2) for k, v in pts.items()}, "total": round(sum(pts.values()), 2),
            "apps_total": len(apps), "apps_24h": apps_24h, "cash": cash}


def obs_agents(q: Path, now: float, cfg: dict) -> dict:
    out = {}
    rows = _tsv(q / "state" / "handoff-reconcile.tsv")
    nudged = set((_jload(q / "state" / "stall-detector.json", {}) or {}).get("nudged") or [])
    conf = _tsv(q / "state" / "external_confirmations.tsv")
    for agent in ("instinct", "dots"):
        mine = [r for r in rows if r.get("agent") == agent]
        recent = [r for r in mine if (_parse_ts(r.get("sent_at", "")) or 0) >= now - 86400]

        def _n(r, k):
            try:
                return int(float(r.get(k) or 0))
            except ValueError:
                return 0
        unanswered = [r for r in recent if not (r.get("submitted") or "").strip() and not (r.get("skipped") or "").strip()
                      and _n(r, "confirmed") == 0
                      and (_parse_ts(r.get("sent_at", "")) or now) <= now - cfg["handoff_unanswered_h"] * 3600]
        done_ts = [_parse_ts(r.get("confirmed_at", "")) or 0 for r in conf if r.get("agent") == agent]
        done_ts += [_parse_ts(r.get("sent_at", "")) or 0 for r in mine
                    if _n(r, "confirmed") > 0 or (r.get("submitted") or "").strip()]
        last_done = max(done_ts + [0])
        last_sent = max([_parse_ts(r.get("sent_at", "")) or 0 for r in mine] + [0])
        out[agent] = {"batches_24h": len(recent), "unanswered": len(unanswered),
                      "unanswered_ids": [r.get("batch") for r in unanswered][-10:],
                      "nudged_open": sum(1 for r in unanswered if r.get("batch") in nudged),
                      "hours_since_completion": round((now - last_done) / 3600, 1) if last_done else 999.0,
                      "hours_since_sent": round((now - last_sent) / 3600, 1) if last_sent else 999.0}
    return out


def obs_quotas(q: Path, now: float) -> dict:
    out = {}
    try:
        import codex_quota
        allowed, why = codex_quota.launch_allowance(q)
        out["codex"] = {"held": allowed == 0, "why": why}
    except Exception as e:  # noqa: BLE001
        out["codex"] = {"held": (q / "CODEX_QUOTA.txt").exists(), "why": f"probe error {type(e).__name__}"}
    for name in ("gemini", "claude"):
        try:
            mod = __import__(f"{name}_quota")
            b, until, why = mod.is_blocked(q)
            out[name] = {"held": bool(b), "why": why, "until": until.isoformat() if until else ""}
        except Exception:  # noqa: BLE001
            out[name] = {"held": False, "why": "unknown"}
    return out


def obs_prohibitions(q: Path, now: float, cfg: dict) -> list:
    out = []
    n = now_et(now)
    rules = _jload(q / "config" / "policy_rules.json", {})
    for w in rules.get("blackout_windows") or []:
        try:
            s, e = dt.datetime.fromisoformat(w["start"]), dt.datetime.fromisoformat(w["end"])
        except (KeyError, ValueError):
            continue
        if s <= n < e:
            out.append({"activity": "contact", "match": CONTACT_RE, "pathways": ["consulting", "partnerships"],
                        "reason": w.get("name", "blackout"), "until": w.get("release", w["end"]), "source": "policy"})
    for rel in ("state/OUTREACH_HALT.flag", "OUTREACH_HALT.flag"):
        if (q / rel).exists():
            out.append({"activity": "contact", "match": CONTACT_RE, "pathways": ["consulting", "partnerships"],
                        "reason": "OUTREACH_HALT flag", "until": "", "source": rel})
    for rel in ("state/VERCEL_PAUSED.flag", "VERCEL_PAUSED.flag"):
        if (q / rel).exists():
            out.append({"activity": "deploy", "match": r"(^|-)(deploy|vercel|live-verify)(-|$)", "pathways": [],
                        "reason": "Vercel paused", "until": "", "source": rel})
    out.append({"activity": "business_acquisition", "pathways": [], "until": "", "source": "t1486u",
                "match": r"(^|-)(flippa|microacquire|acquire-com|bizbuysell|empire-flippers|search-fund|business-acquisitions?|"
                         r"(buy|acquire)-(a-|an-)?(existing-)?(business|company|saas|startup|app)s?)(-|$)",
                "reason": "Rodney t1486u: buying existing businesses is removed from opportunity generation"})
    # Dec 1 2026 t1892u/t1899u: Rodney does not read interview prep; never stage or rank it (skip and reallocate).
    out.append({"activity": "interview_prep", "pathways": [], "until": "", "source": "t1892u",
                "match": r"(^|-)(interview-prep|interview-package|prep-package|interview-brief|mock-interview)(-|$)",
                "reason": "Rodney t1892u/t1899u: no interview prep tasks, he does not read them"})
    for rel in ("PAUSED", "MEETING_PAUSE"):
        if (q / rel).exists():
            out.append({"activity": "all", "match": r".", "pathways": list(PATHWAYS), "reason": rel, "until": "",
                        "source": rel})
    try:
        free = shutil.disk_usage(str(q)).free / (1024 ** 3)
        if os.environ.get("DISK_GUARD_SIMULATE_FREE_GIB"):
            free = float(os.environ["DISK_GUARD_SIMULATE_FREE_GIB"])
    except (OSError, ValueError):
        free = 1e9
    if free < float(cfg["disk_floor_gb"]):
        out.append({"activity": "staging", "match": r".", "pathways": list(PATHWAYS),
                    "reason": f"disk {free:.1f} GB < {cfg['disk_floor_gb']} GB floor", "until": "", "source": "disk"})
    try:
        import supply_gate
        for pw in ("jobs", "consulting"):
            closed, why = supply_gate.closed(q, pw)
            if closed:
                out.append({"activity": "discovery", "match": r"(^|-)(scout|hunt|discover|sourcing|expand|econ-decline)(-|$)",
                            "pathways": [pw], "reason": why[:160], "until": "", "source": f"supply_gate:{pw}"})
    except Exception:  # noqa: BLE001
        pass
    for p in _jload(sd(q) / "prohibit.json", []) or []:
        until = _parse_ts(str(p.get("until") or "")) if p.get("until") else None
        if until is not None and until <= now:
            continue
        out.append({"activity": p.get("activity", "custom"), "match": p.get("match", r"$^"),
                    "pathways": p.get("pathways", []), "reason": p.get("reason", "manual prohibition"),
                    "until": p.get("until", ""), "source": "prohibit.json:" + str(p.get("activity", "custom"))})
    return out


def _new_disc():
    return {"runs_24h": 0, "fetched_24h": 0, "new_24h": 0, "qual_24h": 0, "staged_7d": 0, "rejected_7d": 0,
            "last_run": 0.0}


def obs_discovery(q: Path, now: float, cfg: dict) -> dict:
    out = {}
    for r in _tsv(q / "funnels" / "opportunity-yield.tsv"):
        try:
            ep = float(r.get("epoch") or 0)
        except ValueError:
            continue
        sid = (r.get("strategy") or "").strip()
        if not sid:
            continue
        d = out.setdefault(sid, _new_disc())
        d["last_run"] = max(d["last_run"], ep)
        if ep >= now - 86400:
            d["runs_24h"] += 1
            for k, col in (("fetched_24h", "fetched"), ("new_24h", "new"), ("qual_24h", "qualified")):
                try:
                    d[k] += int(float(r.get(col) or 0))
                except ValueError:
                    pass
    for r in _tsv(q / "funnels" / "opportunity-ledger.tsv"):
        sid = (r.get("strategy") or "").strip()
        if not sid:
            continue
        try:
            ep = float(r.get("last_seen_epoch") or 0)
        except ValueError:
            ep = 0
        if ep < now - 7 * 86400:
            continue
        d = out.setdefault(sid, _new_disc())
        d["last_run"] = max(d["last_run"], ep)
        state = (r.get("state") or "").strip()
        if state == "rejected":
            d["rejected_7d"] += 1
        elif state in ("staged", "qualified", "applied", "won"):
            d["staged_7d"] += 1
    for sid, d in out.items():
        n = d["staged_7d"] + d["rejected_7d"]
        d["fit_7d"] = round(d["staged_7d"] / n, 3) if n else None
        d["low_fit"] = bool(n >= cfg["low_fit_min_n"] and d["staged_7d"] / n < cfg["low_fit_rate"]
                            and d["last_run"] >= now - 2 * 86400)
        d["exhausted"] = bool(d["runs_24h"] >= cfg["exhausted_runs"] and d["new_24h"] == 0)
        d["pathway"] = pathway_of(sid.lower().replace("ds-", "").replace("_", "-"))
    return out


def obs_products(q: Path, now: float, passed: list) -> dict:
    keys = []
    for r in _tsv(q / "products.tsv"):
        k = (r.get("key") or "").strip().lower()
        if k and (r.get("kind") or "").strip().lower() in ("live", "beta", "launch", "ready", ""):
            keys.append(k)
    open_names = []
    for sub in ("ready", "next-queue"):
        d = q / sub
        if d.is_dir():
            open_names += [f.name.lower() for f in d.iterdir() if f.name.startswith("T-") and not (f / "RESULT.md").exists()]
    fw = _jload(q / "dispatch" / "funnel-weights.json", {})
    unmeasured = set()
    for g in ((fw.get("guidance") or {}).get("product") or []):
        if g.lower().startswith("no usage measurement"):
            unmeasured |= {x.strip().lower() for x in g.split(":", 1)[-1].split(",")}
    out = {}
    for k in keys:
        op = [n for n in open_names if k in n]
        done = [n for n in passed if k in str(n).lower()]
        out[k] = {"open": len(op), "passed_24h": len(done), "measured": k not in unmeasured,
                  "done": len(op) == 0 and len(done) > 0}
    return out


def obs_high_value(q: Path, now: float, queue_obs: dict) -> list:
    items = [{"id": n, "kind": "ticket", "name": n, "pathway": pathway_of(n)} for n in queue_obs.get("high_value", [])]
    for r in _tsv(q / "state" / "econ-stage-ledger.tsv"):
        if (r.get("stage") or "").strip().lower() in HV_STAGES:
            kind = (r.get("kind") or "").strip().lower()
            pw = "jobs" if kind in ("job", "jobs", "recruiter") else "partnerships" if kind in (
                "relationship", "investor", "partner") else "consulting"
            items.append({"id": "opp-" + (r.get("opp_id") or "")[:16], "kind": "opportunity", "name": r.get("name", ""),
                          "stage": r.get("stage", ""), "next_action": r.get("next_action", ""), "pathway": pw,
                          "due": r.get("due_et", ""), "url": r.get("url", "")})
    for r in _jload(sd(q) / "inbox-high-value.json", []) or []:  # other agents and tests can post items here
        if isinstance(r, dict) and r.get("id"):
            items.append(dict(r, kind=r.get("kind", "opportunity")))
    return items


WS_KINDS = ("evidence", "qualified", "actions", "responses", "progress")
_WS_ALIASES = {"evidence": "evidence", "evidence_collected": "evidence", "evidence_used": "evidence", "qualified": "qualified",
               "opportunities_qualified": "qualified", "action": "actions", "actions": "actions",
               "actions_completed": "actions", "response": "responses", "responses": "responses",
               "external_responses": "responses", "progress": "progress", "measurable_progress": "progress"}


def _ws_count(v, kind: str) -> float:
    """Workstream logs are free-form: numbers count as-is, lists by length, dicts by their reply/payment
    counters for responses (a 'sent' count is not a response) or by their number of keys otherwise."""
    if isinstance(v, bool) or v is None:
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, list):
        return float(len(v))
    if isinstance(v, dict):
        if kind == "responses":
            return float(sum(float(x) for kk, x in v.items() if isinstance(x, (int, float)) and not isinstance(x, bool)
                             and kk.lower() in ("replies", "responses", "paid", "calls", "meetings", "interviews",
                                                "positive", "booked", "investor_replies", "company_25_replies")))
        return float(len(v))
    return 0.0


def obs_workstreams(q: Path, now: float, cfg: dict) -> dict:
    """t1466u: state/workstreams/<name>.jsonl, one JSON object per line. Either an event
    {"ts", "kind": evidence|qualified|action|response|progress|learning|verdict, "count": 1, "note", "url"}
    or a counter row {"ts", "evidence": n, "qualified": n, "actions": n, "responses": n, "progress": n,
    "learned": "..."}. Counts are evidence only; no success probabilities are read."""
    out = {}
    d = q / "state" / "workstreams"
    if not d.is_dir():
        return out
    for f in sorted(d.glob("*.jsonl")):
        name = f.stem
        if name in UNCONSUMED_WORKSTREAMS:  # t1900u: Rodney does not consume this deliverable; never invest in it
            continue
        w = {"pathway": (cfg.get("ws_pathways") or {}).get(name, ""), "first": None, "last": None, "learned": "",
             "7d": {k: 0 for k in WS_KINDS}, "72h": {k: 0 for k in WS_KINDS}, "rows": 0}
        for line in _tail(f, 600_000):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if not isinstance(r, dict):
                continue
            t = r.get("ts") or r.get("t") or r.get("when")
            t = float(t) if isinstance(t, (int, float)) else _parse_ts(str(t or ""))
            if not t:
                continue
            w["rows"] += 1
            w["first"] = t if w["first"] is None else min(w["first"], t)
            w["last"] = t if w["last"] is None else max(w["last"], t)
            if r.get("pathway") in PATHWAYS:
                w["pathway"] = r["pathway"]
            inc = {}
            k = _WS_ALIASES.get(str(r.get("kind") or "").lower())
            if k:
                inc[k] = float(r.get("count", 1) or 0)
            for key, kk in _WS_ALIASES.items():
                if key not in r or (k and key == str(r.get("kind") or "").lower()):
                    continue
                inc[kk] = inc.get(kk, 0.0) + _ws_count(r[key], kk)
            if name == "interview-prep" and str(r.get("status", "")).upper() == "ACTIVE":
                inc["qualified"] = inc.get("qualified", 0.0) + 1  # an active interview is a qualified opportunity
            if str(r.get("package_status", "")).lower() == "complete":
                inc["actions"] = inc.get("actions", 0.0) + 1
            for kk, n in inc.items():
                if t >= now - 7 * 86400:
                    w["7d"][kk] += n
                if t >= now - 72 * 3600:
                    w["72h"][kk] += n
            if r.get("learned") or str(r.get("kind")) == "learning":
                w["learned"] = str(r.get("learned") or r.get("note") or "")[:240]
        if not w["pathway"]:
            w["pathway"] = pathway_of(name)
        out[name] = w
    return out


def ws_verdicts(obs: dict, cfg: dict) -> dict:
    """invest more / hold / less from evidence: external responses or measurable progress earn more; enough
    actions with no response and nothing qualified after the patience window earn less. A contact blackout
    pauses the 'less' clock for workstreams whose results need replies."""
    now = float(obs.get("now") or time.time())
    blackout = set()
    for p in obs.get("prohibitions") or []:
        if p.get("activity") == "contact":
            blackout |= set(p.get("pathways") or [])
    out = {}
    for name, w in (obs.get("workstreams") or {}).items():
        a, h = w["7d"], w["72h"]
        age_h = (now - float(w["first"])) / 3600 if w.get("first") else 0.0
        if a["responses"] > 0 or a["progress"] > 0:
            v, why = "more", f"{a['responses']:.0f} external responses, {a['progress']:.0f} progress in 7 d"
        elif (a["actions"] >= int(cfg["ws_min_actions"]) and a["qualified"] == 0 and age_h >= float(cfg["ws_patience_h"])
              and h["responses"] == 0):
            if w.get("pathway") in blackout and w.get("pathway") != "explore":
                v, why = "hold", f"{a['actions']:.0f} actions, 0 responses, but replies are impossible during the contact blackout"
            else:
                v, why = "less", f"{a['actions']:.0f} actions, 0 qualified, 0 responses in {age_h:.0f} h"
        elif a["qualified"] >= 2:
            v, why = "hold", f"{a['qualified']:.0f} qualified, waiting on responses"
        else:
            v, why = "hold", f"too early: {a['evidence']:.0f} evidence, {a['actions']:.0f} actions, {age_h:.0f} h old"
        f = {"more": float(cfg["ws_more_factor"]), "less": float(cfg["ws_less_factor"])}.get(v, 1.0)
        out[name] = {"verdict": v, "factor": f, "why": why, "pathway": w.get("pathway"), "counts_7d": a,
                     "learned": w.get("learned", ""), "last": stamp(w["last"]) if w.get("last") else ""}
    return out


# t1915u (Dec 2 2026) outcome-progress evaluator. Rodney: "The operating loop should continuously evaluate whether the
# organization is making meaningful progress, not simply whether agents are running." Reads existing records only:
# funnels/economic-pathways.json (five levels + Stripe cash), state/external_confirmations.tsv, MEETINGS.tsv, and
# merged PRs on github.com/rodneyg (gh, cached hourly). Snapshots go to state/operating-loop/outcome-snapshots.jsonl so
# deltas are measured, not cumulative totals. Categories: releases, users, employment, relationships, revenue.
OUTCOME_CATS = ("releases", "users", "employment", "relationships", "revenue")
_INTERVIEW_RE = re.compile(r"(?i)(interview|phone screen|recruiter|hiring|onsite|technical screen)")
_SKIP_MEETING_RE = re.compile(r"(?i)\b(CANCELL?ED|DECLINED_BY_GUEST|SUPERSEDED)\b")


def _merged_prs(q: Path, now: float, runner=None) -> dict:
    cache = sd(q) / "merged-prs-cache.json"
    c = _jload(cache, {})
    if c and now - float(c.get("epoch") or 0) < 3600:
        return c
    since = dt.datetime.fromtimestamp(now - 7 * 86400).strftime("%Y-%m-%d")
    gh = shutil.which("gh") or "/opt/homebrew/bin/gh"
    out = {"epoch": now, "d1": None, "d7": None, "by_repo_7d": {}}
    try:
        r = subprocess.run([gh, "search", "prs", "--owner", "rodneyg", "--merged", f">={since}", "--limit", "300",
                            "--json", "repository,closedAt"], capture_output=True, text=True, timeout=25)
        rows = json.loads(r.stdout or "[]") if r.returncode == 0 else None
    except Exception:  # noqa: BLE001
        rows = None
    if rows is None:
        return c or out
    d1 = d7 = 0
    for row in rows:
        ts = _parse_ts(str(row.get("closedAt") or ""))
        if ts is None:
            continue
        if ts >= now - 7 * 86400:
            d7 += 1
            name = str((row.get("repository") or {}).get("name") or "?")
            out["by_repo_7d"][name] = out["by_repo_7d"].get(name, 0) + 1
        if ts >= now - 86400:
            d1 += 1
    out.update({"d1": d1, "d7": d7})
    try:
        _jsave(cache, out)
    except Exception:  # noqa: BLE001
        pass
    return out


def outcome_totals(q: Path, now: float) -> dict:
    ep = _jload(q / "funnels" / "economic-pathways.json", {})
    t = {"users": 0.0, "employment": 0.0, "relationships": 0.0, "revenue_usd": 0.0, "commitments": 0.0}
    for r in ep.get("five_levels") or []:
        name = str(r.get("pathway") or "")
        val = float(r.get("externally_validated") or 0)
        com = float(r.get("economic_commitment") or 0)
        t["revenue_usd"] += float(r.get("money_earned_amount") or 0)
        t["commitments"] += com
        if name.startswith("products"):
            t["users"] += val
        elif name == "employment":
            t["employment"] += val + 3 * com
        elif name == "relationships":
            t["relationships"] += val + 3 * com
    t["revenue_usd"] += float(((ep.get("cash_received") or {}).get("amount")) or 0)
    t["employment"] += len(_tsv(q / "state" / "external_confirmations.tsv"))
    return {k: round(v, 2) for k, v in t.items()}


def _meetings_ahead(q: Path, now: float) -> dict:
    out = {"interviews_7d": 0, "relationship_calls_7d": 0}
    try:
        lines = (q / "MEETINGS.tsv").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 3 or _SKIP_MEETING_RE.search(parts[2]):
            continue
        ts = _parse_ts(parts[0].strip())
        if ts is None or not (now <= ts <= now + 7 * 86400):
            continue
        out["interviews_7d" if _INTERVIEW_RE.search(parts[2]) else "relationship_calls_7d"] += 1
    return out


# COS-255 (Dec 2 2026): outside-proof ambition scorecard (Fix-and-Verify Plan, Rodney voice go-ahead). Counts ONLY
# outside receipts: Gmail Sent message IDs that did not bounce, employer ATS confirmation emails, live public post URLs,
# and Stripe money received. Agent self-reports, drafts, staged or queued work never count. Thresholds = the plan.
SCORECARD_PASS = {"sends_24h": 20, "sends_72h": 100, "sends_7d": 300, "bounce_rate_max": 0.05,
                  "confirmations_24h": 25, "confirmations_7d": 175, "live_posts_24h": 3, "live_posts_7d": 70}


def ambition_scorecard(q: Path, now: float) -> dict:
    bounced = {(r.get("email") or "").strip().lower() for r in _tsv(q / "bounced-addresses.tsv")}
    sends = {"24h": set(), "72h": set(), "7d": set()}
    bounces = {"24h": 0, "72h": 0, "7d": 0}
    wins = (("24h", 86400), ("72h", 3 * 86400), ("7d", 7 * 86400))
    for r in _tsv(q / "sent-ledger.tsv"):
        mid = (r.get("gmail_message_id") or "").strip()
        st = (r.get("status") or "").strip().lower()
        to = (r.get("to_norm") or r.get("to") or "").strip().lower()
        t = _parse_ts(r.get("sent_at_et") or "")
        if not mid or not t or st not in ("sent", "bounced"):
            continue
        for w, age in wins:
            if t >= now - age:
                if st == "bounced" or to in bounced:
                    bounces[w] += 1
                else:
                    sends[w].add(to + "|" + mid)
    conf = {"24h": 0, "7d": 0}
    for r in _tsv(q / "state" / "external_confirmations.tsv"):
        t = _parse_ts(r.get("confirmed_at") or "")
        if t and (r.get("gmail_id") or "").strip():
            for w, age in (("24h", 86400), ("7d", 7 * 86400)):
                conf[w] += int(t >= now - age)
    posts = {"24h": set(), "7d": set()}
    for r in _tsv(q / "distribution-log.tsv"):
        url = (r.get("live_url") or "").strip()
        t = _parse_ts(r.get("date_et") or "")
        if t and url.startswith("http") and (r.get("status") or "").strip().lower() in ("live", "published") \
                and "linear.app" not in url:
            for w, age in (("24h", 86400), ("7d", 7 * 86400)):
                if t >= now - age:
                    posts[w].add(url)
    cash = (_jload(q / "funnels" / "economic-pathways.json", {}).get("cash_received") or {})
    n = {w: len(v) for w, v in sends.items()}
    br = round(bounces["24h"] / max(1, n["24h"] + bounces["24h"]), 3)
    P = SCORECARD_PASS
    verdicts = {
        "gap1_outreach_24h": "PASS" if n["24h"] >= P["sends_24h"] and br <= P["bounce_rate_max"] else "FAIL",
        "gap1_outreach_72h": "PASS" if n["72h"] >= P["sends_72h"] else "FAIL",
        "gap1_outreach_7d": "PASS" if n["7d"] >= P["sends_7d"] else "FAIL",
        "gap2_applications_24h": "PASS" if conf["24h"] >= P["confirmations_24h"] else "FAIL",
        "gap2_applications_7d": "PASS" if conf["7d"] >= P["confirmations_7d"] else "FAIL",
        "gap5_posts_24h": "PASS" if len(posts["24h"]) >= P["live_posts_24h"] else "FAIL",
        "gap5_posts_7d": "PASS" if len(posts["7d"]) >= P["live_posts_7d"] else "FAIL",
        "revenue": "PASS" if float(cash.get("amount") or 0) > 0 else "FAIL",
    }
    return {"sends_gmail_ids": n, "bounces": bounces, "bounce_rate_24h": br, "ats_confirmations": conf,
            "live_post_urls": {w: len(v) for w, v in posts.items()},
            "stripe_cash_usd": float(cash.get("amount") or 0), "stripe_as_of": cash.get("as_of", ""),
            "verdicts": verdicts, "passing": sum(v == "PASS" for v in verdicts.values()), "checks": len(verdicts)}


def obs_outcome_progress(q: Path, now: float, runner=None) -> dict:
    tot = outcome_totals(q, now)
    path = sd(q) / "outcome-snapshots.jsonl"
    snaps = []
    for line in _tail(path, 600_000):
        try:
            snaps.append(json.loads(line))
        except ValueError:
            continue
    try:
        sc = ambition_scorecard(q, now)
    except Exception as exc:  # noqa: BLE001
        sc = {"error": f"{type(exc).__name__}: {exc}"}
    if not snaps or now - float(snaps[-1].get("epoch") or 0) >= 1800:
        try:
            _append_jsonl(path, {"epoch": now, "when": stamp(now), **tot})
            _append_jsonl(sd(q) / "ambition-scorecard.jsonl", {"epoch": now, "when": stamp(now), **sc})
        except Exception:  # noqa: BLE001
            pass
        snaps.append({"epoch": now, **tot})

    def base(age):
        older = [x for x in snaps if float(x.get("epoch") or 0) <= now - age]
        return (older[-1] if older else snaps[0])

    b1, b7 = base(86400), base(7 * 86400)
    span_h = round((now - float(snaps[0].get("epoch") or now)) / 3600, 1)
    d1 = {k: round(tot[k] - float(b1.get(k) or 0), 2) for k in tot}
    d7 = {k: round(tot[k] - float(b7.get(k) or 0), 2) for k in tot}
    prs = _merged_prs(q, now, runner)
    ahead = _meetings_ahead(q, now)
    cats = {
        "releases": {"d1": prs.get("d1"), "d7": prs.get("d7"), "unit": "merged PRs", "by_repo_7d": prs.get("by_repo_7d")},
        "users": {"d1": d1["users"], "d7": d7["users"], "unit": "products externally validated"},
        "employment": {"d1": d1["employment"], "d7": d7["employment"], "unit": "validated/confirmed",
                       "interviews_next_7d": ahead["interviews_7d"]},
        "relationships": {"d1": d1["relationships"], "d7": d7["relationships"], "unit": "validated replies/commitments",
                          "calls_next_7d": ahead["relationship_calls_7d"]},
        "revenue": {"d1": d1["revenue_usd"], "d7": d7["revenue_usd"], "unit": "USD received",
                    "commitments_d7": d7["commitments"]},
    }
    moving = [k for k, v in cats.items() if (v.get("d1") or 0) > 0]
    if span_h >= 7 * 24:
        stalled = [k for k, v in cats.items() if (v.get("d7") or 0) <= 0 and not (
            k == "employment" and ahead["interviews_7d"]) and not (k == "relationships" and ahead["relationship_calls_7d"])]
    else:  # snapshot history still short: only flag what is zero outright (releases are windowed by gh already)
        stalled = [k for k in ("releases",) if (cats[k].get("d7") or 0) <= 0]
        if tot["revenue_usd"] <= 0:
            stalled.append("revenue (cumulative $0)")
    if moving:
        verdict = "progress"
    elif span_h < 24:
        verdict = "baseline (snapshot history < 24 h; releases measured)"
    else:
        verdict = "stalled_24h"
    return {"totals": tot, "cats": cats, "moving_24h": moving, "stalled_7d": stalled, "verdict": verdict,
            "history_h": span_h, "scorecard": sc}


def outcome_line(op: dict) -> str:
    if not op or not op.get("cats"):
        return "Outcome progress: unavailable"
    c = op["cats"]

    def f(v):
        return "?" if v is None else (f"+{v:g}" if isinstance(v, (int, float)) and v > 0 else f"{v:g}")
    return ("Outcome progress 24h/7d: releases " + f(c["releases"]["d1"]) + "/" + f(c["releases"]["d7"]) + " merged PRs; "
            "users " + f(c["users"]["d1"]) + "/" + f(c["users"]["d7"]) + "; employment " + f(c["employment"]["d1"]) + "/"
            + f(c["employment"]["d7"]) + f" (interviews next 7d {c['employment'].get('interviews_next_7d', 0)}); "
            "relationships " + f(c["relationships"]["d1"]) + "/" + f(c["relationships"]["d7"])
            + f" (calls next 7d {c['relationships'].get('calls_next_7d', 0)}); revenue $" + f(c["revenue"]["d1"]) + "/$"
            + f(c["revenue"]["d7"]) + f" (commitments 7d {c['revenue'].get('commitments_d7', 0):g}). Verdict: "
            + op.get("verdict", "?") + ("; stalled 7d: " + ", ".join(op["stalled_7d"]) if op.get("stalled_7d") else "")
            + f" [history {op.get('history_h')} h]" + _scorecard_tail(op.get("scorecard")))


def _scorecard_tail(sc) -> str:
    if not sc or sc.get("error"):
        return ""
    return (f" | Outside-proof scorecard {sc['passing']}/{sc['checks']} pass: sends 24h/7d "
            f"{sc['sends_gmail_ids']['24h']}/{sc['sends_gmail_ids']['7d']} (bounce {sc['bounce_rate_24h']:.0%}), "
            f"ATS confirmations {sc['ats_confirmations']['24h']}/{sc['ats_confirmations']['7d']}, live posts "
            f"{sc['live_post_urls']['24h']}/{sc['live_post_urls']['7d']}, Stripe cash ${sc['stripe_cash_usd']:g}")


def observe(q: Path, now: float | None = None, cfg: dict | None = None) -> dict:
    q = Path(q)
    now = time.time() if now is None else float(now)
    cfg = cfg or load_config(q)
    obs = {"now": now, "when": stamp(now), "errors": {}}

    def safe(name, fn, default):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            obs["errors"][name] = f"{type(e).__name__}: {e}"[:200]
            return default
    obs["capacity"] = safe("capacity", lambda: obs_capacity(q, now), {"live": 0, "cap": 8, "free": 0})
    obs["queue"] = safe("queue", lambda: obs_queue(q, now), {"by": {}, "useful": 0, "templates": [], "high_value": [],
                                                             "staged": 0, "staged_by": {}, "eligible": 0, "names": []})
    obs["mix"] = safe("mix", lambda: obs_mix(q, now, cfg["mix_window_h"]), {"n": 0, "by": {}, "share": {}, "rows": []})
    obs["outcomes"] = safe("outcomes", lambda: obs_outcomes(q, now), {"24h": {}, "7d": {}, "machine_min_7d": {},
                                                                      "passed_24h": []})
    obs["value"] = safe("value", lambda: obs_value(q, now, cfg), {"points": {}, "total": 0})
    obs["agents"] = safe("agents", lambda: obs_agents(q, now, cfg), {})
    obs["quotas"] = safe("quotas", lambda: obs_quotas(q, now), {})
    obs["prohibitions"] = safe("prohibitions", lambda: obs_prohibitions(q, now, cfg), [])
    obs["discovery"] = safe("discovery", lambda: obs_discovery(q, now, cfg), {})
    obs["products"] = safe("products", lambda: obs_products(q, now, obs["outcomes"].get("passed_24h", [])), {})
    obs["high_value"] = safe("high_value", lambda: obs_high_value(q, now, obs["queue"]), [])
    obs["holds"] = safe("holds", lambda: _jload(q / "state" / "hold-metrics.json", {}), {})
    obs["workstreams"] = safe("workstreams", lambda: obs_workstreams(q, now, cfg), {})
    obs["parents"] = safe("parents", lambda: qualified_parents(q, obs), [])
    obs["lineage"] = safe("lineage", lambda: lineage_rows(q)[-2000:], [])
    obs["assets"] = safe("assets", lambda: asset_leverage(q, obs["parents"], obs["lineage"], []), {})
    obs["experiments"] = safe("experiments", lambda: obs_experiments(q, obs, cfg), [])
    obs["lane_handoffs"] = safe("lane_handoffs", lambda: _lane_handoffs(q, now), [])
    obs["backlog"] = safe("backlog", lambda: obs_backlog(q, now, cfg), {})
    obs["outcome_progress"] = safe("outcome_progress", lambda: obs_outcome_progress(q, now), {})
    try:
        diag = {}
        for agent, ln in ((obs.get("backlog") or {}).get("lanes") or {}).items():
            if ln.get("target_h") and float(ln.get("useful_h") or 0) < float(cfg["lane_underutil_ratio"]) * float(ln["target_h"]):
                diag[agent] = diagnose_lane(q, agent, ln, obs)
        if obs.get("backlog") is not None:
            obs["backlog"]["diagnosis"] = diag
    except Exception as e:  # noqa: BLE001
        obs["errors"]["lane_diagnosis"] = f"{type(e).__name__}: {e}"[:200]
    return obs


def _lane_handoffs(q: Path, now: float) -> list:
    out = []
    for f in sorted((q / "state" / "workstreams").glob("problems-*.jsonl")) if (q / "state" / "workstreams").is_dir() else []:
        for line in _tail(f, 400_000):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("needs_rodney") and str(r.get("status", "")).lower() in ("built", "verified") and r.get("problem"):
                out.append(dict(r, lane=f.stem[len("problems-"):]))
    return out[-50:]


# --------------------------------------------------------------------------- t1484u: multiply, assets, handoffs, experiments
# Opportunity multiplication: every qualified opportunity is a parent; a cheap-model ticket looks for the adjacent
# opportunities it reveals; children are accepted only with concrete https evidence and after dedupe against the
# Jobs Sheet export, sent-ledger, send-queue, the Board, the econ ledger, workstream logs and earlier lineage.
# t1486u: buying existing businesses is not an opportunity pathway. Customer/user acquisition (distribution) stays.
BUSINESS_ACQ_RE = re.compile(r"(^|[^a-z])(flippa|microacquire|acquire\.com|acquire-com|bizbuysell|empire[ -]flippers|search[ -]fund|"
                             r"(buy|buying|acquire|acquiring|purchase)[ -](a[ -]|an[ -])?(existing[ -])?(business|company|saas|startup|app)s?|"
                             r"business[ -]acquisitions?|acquisition[ -](target|marketplace|deal)s?)([^a-z]|$)", re.I)


def is_business_acquisition(text: str) -> bool:
    return bool(BUSINESS_ACQ_RE.search(str(text or "").replace("_", " ")))


# t1486u scorer: usefulness of the problem solved, people who could benefit, our ability to execute and long-term
# compounding are the primary factors (1 to 5 each, multiplied). Revenue is a downstream signal (small bonus),
# never a gate. Explicit agent scores are used when present, otherwise evidence-based heuristics.
_USEFUL_RE = re.compile(r"save[sd]? (time|hours|money)|reduce[sd]? (cost|time|errors?)|remove[sd]? friction|"
                        r"manual|pain|broken|unmet|asked for|requests?|complain|workaround|bottleneck|safety|access", re.I)
_COMPOUND_RE = re.compile(r"reusable|template|open[ -]source|integration|workflow|library|sdk|plugin|platform|"
                          r"existing product|improve(s|ment)?|tool|automation|playbook", re.I)


def value_score(opp: dict, assets: list | None = None) -> dict:
    text = " ".join(str(opp.get(k) or "") for k in ("name", "why", "next_action", "text", "idea", "hypothesis", "method"))

    def given(k):
        try:
            v = float(opp.get(k))
            return max(1.0, min(5.0, v))
        except (TypeError, ValueError):
            return None
    urls = URL_RE.findall(text + " " + str(opp.get("evidence_url") or ""))
    useful = given("usefulness") or min(5.0, 1.0 + (1.5 if urls else 0) + min(2.0, 0.75 * len(_USEFUL_RE.findall(text))))
    reach = given("reach")
    if reach is None:
        try:
            n = float(opp.get("people") or 0)
        except (TypeError, ValueError):
            n = 0
        reach = 1.0 + min(4.0, (len(str(int(n))) - 1) * 0.8) if n >= 1 else 2.0
    overlap = _asset_overlap(text + " " + " ".join(opp.get("assets") or []), assets or []) if assets else list(opp.get("assets") or [])
    ability = given("ability") or min(5.0, 1.5 + 1.0 * len(set(overlap)))
    compounding = given("compounding") or min(5.0, 1.0 + 1.0 * len(_COMPOUND_RE.findall(text)) + (1.0 if overlap else 0))
    revenue = 1.1 if re.search(r"\$\s?\d|paid|budget|invoice|contract|salary", text, re.I) else 1.0
    base = useful * reach * ability * compounding
    if is_business_acquisition(text):
        base = 0.0
    return {"score": round(base * revenue, 2), "usefulness": round(useful, 2), "reach": round(reach, 2),
            "ability": round(ability, 2), "compounding": round(compounding, 2), "revenue_signal": revenue,
            "assets": sorted(set(overlap))[:6]}


CHILD_KINDS = {"job": ["consulting_demand", "lookalike_employer"], "buyer": ["lookalike_buyer"],
               "product_user": ["distribution_channel"], "relationship": ["introduction"]}
_WS_PARENT_KIND = {"agent-services": "buyer", "network": "relationship", "network-activation": "relationship",
                   "interview-prep": "job", "product-distribution": "product_user", "distribution": "product_user",
                   "demand-discovery": "buyer"}
_GENERIC_HOSTS = ("ashbyhq.com", "greenhouse.io", "lever.co", "linkedin.com", "google.com", "github.com",
                  "workable.com", "wellfound.com", "ycombinator.com", "indeed.com", "glassdoor.com", "x.com", "twitter.com",
                  "reddit.com", "news.ycombinator.com", "medium.com", "substack.com", "youtube.com", "rippling.com")
_DEDUPE_FILES = {"jobs": ["state/jobs-values-latest.json", "dispatch/jobs-values-latest.json", "opportunities-seen.tsv",
                          "TASKS.tsv"],
                 "contact": ["sent-ledger.tsv", "send-queue.tsv", "state/econ-stage-ledger.tsv", "suppression.tsv",
                             "TASKS.tsv"],
                 "channel": ["distribution-log.tsv", "TASKS.tsv"]}
_CHILD_DEDUPE = {"lookalike_employer": "jobs", "consulting_demand": "contact", "lookalike_buyer": "contact",
                 "introduction": "contact", "distribution_channel": "channel"}
URL_RE = re.compile(r"https://[^\s\"'<>)\]]+")


def _norm(s) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(s or "").lower()).strip("-")


def _host(url: str) -> str:
    m = re.match(r"https?://([^/]+)", str(url or ""))
    h = (m.group(1).lower() if m else "")
    return h[4:] if h.startswith("www.") else h


def lineage_rows(q: Path) -> list:
    out = []
    for line in _tail(sd(q) / "lineage.jsonl", 2_000_000):
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def qualified_parents(q: Path, obs: dict) -> list:
    """Qualified opportunities from the t1466u workstream logs, the econ ledger (high-value stages) and accepted
    children (depth < 2), so every accepted discovery can itself be multiplied once more."""
    out, seen = [], set()

    def put(pid, kind, ws, name, text, depth=0):
        pid = pid[:80]
        if pid in seen or kind not in CHILD_KINDS:
            return
        seen.add(pid)
        out.append({"id": pid, "kind": kind, "ws": ws, "name": str(name)[:120], "urls": URL_RE.findall(text)[:5],
                    "text": text[:500], "depth": depth})
    d = q / "state" / "workstreams"
    for f in sorted(d.glob("*.jsonl")) if d.is_dir() else []:
        ws = f.stem
        for line in _tail(f, 600_000):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if not isinstance(r, dict):
                continue
            kind = _WS_PARENT_KIND.get(ws, "")
            items = r.get("qualified") or r.get("opportunities_qualified") or []
            for it in items if isinstance(items, list) else []:
                if not isinstance(it, dict):
                    continue
                if str(it.get("status") or "QUALIFIED").upper() not in ("QUALIFIED", "ACTIVE", "QUALIFIED_SMALL"):
                    continue
                name = it.get("id") or it.get("offer") or it.get("who") or it.get("company") or it.get("name")
                k = kind
                path = str(it.get("path") or "").lower()
                if ws.startswith("network") and "employment" in path:
                    k = "relationship"
                put(f"{ws}:{_norm(name)[:40]}", k, ws, name, json.dumps(it, default=str))
            if ws == "interview-prep" and str(r.get("status", "")).upper() == "ACTIVE" and r.get("company"):
                put(f"{ws}:{_norm(r['company'])}", "job", ws, r["company"], json.dumps(r, default=str))
    for row in _tsv(q / "state" / "econ-stage-ledger.tsv"):
        if str(row.get("stage", "")).lower() in HV_STAGES:
            k = "job" if row.get("kind") in ("job", "jobs", "employment") else "buyer"
            put(f"ledger:{row.get('opp_id')}", k, "ledger", row.get("name"), json.dumps(row))
    for c in lineage_rows(q):
        if c.get("status") == "accepted" and int(c.get("depth", 1)) < 2 and c.get("kind") in _CHILD_TO_PARENT:
            put(f"child:{c['child_id']}", _CHILD_TO_PARENT[c["kind"]], c.get("ws", "multiplied"), c.get("name"),
                json.dumps(c), depth=int(c.get("depth", 1)))
    return out


_CHILD_TO_PARENT = {"lookalike_employer": "job", "lookalike_buyer": "buyer", "consulting_demand": "buyer",
                    "introduction": "relationship", "distribution_channel": "product_user"}


def _dedupe_corpus(q: Path, which: str, cache: dict) -> str:
    if which not in cache:
        parts = []
        for rel in _DEDUPE_FILES.get(which, []):
            try:
                parts.append((q / rel).read_text(encoding="utf-8", errors="replace")[-3_000_000:].lower())
            except OSError:
                pass
        d = q / "state" / "workstreams"
        for f in sorted(d.glob("*.jsonl")) if d.is_dir() else []:
            if f.name != "multiplied.jsonl":
                try:
                    parts.append(f.read_text(encoding="utf-8", errors="replace")[-1_000_000:].lower())
                except OSError:
                    pass
        cache[which] = "\n".join(parts)
    return cache[which]


def ingest_children(q: Path, items: list, source: str, cfg: dict, parents: dict | None = None, now: float | None = None) -> list:
    """Accept or reject candidate children; every decision is a lineage row (parent -> child)."""
    q = Path(q)
    now = time.time() if now is None else float(now)
    parents = parents if parents is not None else {p["id"]: p for p in qualified_parents(q, {})}
    prior = lineage_rows(q)
    known = {(r.get("child_key") or "") for r in prior}
    excl = [x.lower() for x in cfg.get("multiply_exclude") or []]
    cache: dict = {}
    out = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        pid = str(it.get("parent_id") or it.get("parent") or "")
        kind = str(it.get("kind") or "")
        name = str(it.get("name") or "").strip()
        url = str(it.get("evidence_url") or it.get("evidence") or "").strip()
        par = parents.get(pid) or {}
        key = f"{kind}:{_norm(name)}"
        row = {"ts": now, "when": stamp(now), "source": source, "parent": pid, "parent_name": par.get("name", ""),
               "ws": par.get("ws", ""), "kind": kind, "name": name[:160], "evidence_url": url[:300],
               "why": str(it.get("why") or "")[:400], "next_action": str(it.get("next_action") or "")[:300],
               "assets": [str(a)[:40] for a in (it.get("assets") or [])][:6], "needs_rodney": bool(it.get("needs_rodney")),
               "child_key": key, "child_id": hashlib.sha1(key.encode()).hexdigest()[:10],
               "depth": int(par.get("depth", 0)) + 1}
        low = (name + " " + url).lower()
        if not pid or not par:
            row["status"] = "rejected_no_parent"
        elif kind not in CHILD_KINDS.get(par.get("kind"), []):
            row["status"] = "rejected_wrong_kind"
        elif not name or not url.startswith("https://") or url in (par.get("urls") or []) or not row["why"] or not row["next_action"]:
            row["status"] = "rejected_speculative"  # no concrete evidence of its own, or no next action
        elif any(x and x in low for x in excl):
            row["status"] = "rejected_excluded"
        elif is_business_acquisition(name + " " + row["why"] + " " + row["next_action"]):
            row["status"] = "rejected_acquisition"  # t1486u
        elif key in known:
            row["status"] = "rejected_duplicate"
            row["dup_of"] = "lineage"
        else:
            corpus = _dedupe_corpus(q, _CHILD_DEDUPE.get(kind, "contact"), cache)
            h = _host(url)
            nm = name.lower()
            if (h and not any(h == g or h.endswith("." + g) for g in _GENERIC_HOSTS) and h in corpus) or \
                    (len(nm) >= 4 and nm in corpus):
                row["status"] = "rejected_duplicate"
                row["dup_of"] = _CHILD_DEDUPE.get(kind, "contact") + " records"
            else:
                row["status"] = "accepted"
        known.add(key)
        for k2 in ("usefulness", "reach", "ability", "compounding", "people"):
            if it.get(k2) is not None:
                row[k2] = it.get(k2)
        row["value"] = value_score(row, load_assets(q))
        _append_jsonl(sd(q) / "lineage.jsonl", row)
        if row["status"] == "accepted":
            _append_jsonl(q / "state" / "workstreams" / "multiplied.jsonl",
                          {"ts": stamp(now), "workstream": "multiplied", "kind": "evidence", "count": 1,
                           "parent": pid, "child": row["child_id"], "name": row["name"], "url": url})
        out.append(row)
    return out


def load_assets(q: Path) -> list:
    data = _jload(q / "config" / "assets.json", {})
    return [a for a in (data.get("assets") if isinstance(data, dict) else data) or [] if isinstance(a, dict) and a.get("id")]


def asset_leverage(q: Path, parents: list, children: list, experiments: list) -> dict:
    """Score reuse: which existing products, repos, experience, relationships and internal tools each open
    opportunity can exploit. Opportunities that reuse capabilities we already have rank first."""
    assets = load_assets(q)
    cands = ([{"id": p["id"], "text": (p.get("name", "") + " " + p.get("text", "")).lower(), "kind": "parent"} for p in parents]
             + [{"id": "child:" + c["child_id"], "text": (c.get("name", "") + " " + c.get("why", "") + " " +
                                                         " ".join(c.get("assets") or [])).lower(), "kind": "child"}
                for c in children if c.get("status") == "accepted"]
             + [{"id": "exp:" + e["id"], "text": (e.get("hypothesis", "") + " " + e.get("method", "")).lower(),
                 "kind": "experiment"} for e in experiments if e.get("status") in ("active", "expanding")])
    scored, reuse = [], []
    for a in assets:
        tags = [t.lower() for t in [a["id"], a.get("name", "")] + list(a.get("tags") or []) if t]
        hits = [c for c in cands if any(re.search(rf"(^|[^a-z0-9]){re.escape(t)}([^a-z0-9]|$)", c["text"]) for t in tags)]
        w = {"parent": 2.0, "child": 1.5, "experiment": 1.0}
        score = round(sum(w[c["kind"]] for c in hits) * float(a.get("strength", 1.0)), 2)
        scored.append({"id": a["id"], "kind": a.get("kind"), "score": score, "matches": len(hits),
                       "top": [c["id"] for c in hits[:5]], "unused": not hits})
        for c in hits[:3]:
            reuse.append({"asset": a["id"], "opportunity": c["id"], "kind": c["kind"]})
    scored.sort(key=lambda x: -x["score"])
    return {"assets": scored, "reuse": reuse[:40], "n_assets": len(assets)}


def _asset_overlap(text: str, assets: list) -> list:
    t = (text or "").lower()
    return [a["id"] for a in assets if any(re.search(rf"(^|[^a-z0-9]){re.escape(x.lower())}([^a-z0-9]|$)", t)
                                             for x in [a["id"], a.get("name", "")] + list(a.get("tags") or []) if x)]


# Handoff packets: an opportunity that genuinely needs Rodney is a normal stage. The packet holds context, value,
# the exact next action and the materials, and goes through needs_rodney_guard (batched into the reports).
def handoff_packet(q: Path, key: str, title: str, context: str, value: str, next_action: str, materials: list,
                   st: dict, now: float, urgent: bool = False, dry: bool = False) -> tuple:
    done = st.setdefault("handoffs", {})
    k = _norm(key)[:60]
    if k in done:
        return f"handoff {k} already prepared {done[k].get('when')}", True
    try:
        nr = (q / "needs-rodney.tsv").read_text(encoding="utf-8", errors="replace").lower()
    except OSError:
        nr = ""
    already = bool(title) and _norm(title)[:30] in _norm(nr)
    body = (f"# {title}\n\nPrepared {stamp(now)} by the operating loop (t1484u). A handoff is a normal stage, not a failure.\n\n"
            f"## Context\n{context}\n\n## Value\n{value}\n\n## Exact next action for Rodney\n{next_action}\n\n"
            "## Materials\n" + ("\n".join(f"- {m}" for m in materials) or "- none needed") + "\n")
    if dry:
        return f"dry-run handoff {k}", True
    hd = sd(q) / "handoffs"
    hd.mkdir(parents=True, exist_ok=True)
    (hd / f"{k}.md").write_text(body, encoding="utf-8")
    done[k] = {"when": stamp(now), "title": title[:120], "routed": not already}
    if already:
        return f"handoff packet {k} written; the ask is already in needs-rodney.tsv (not asked twice)", True
    item = {"ts": now, "key": f"handoff:{k}", "question": f"{title}: {next_action}"[:400],
            "context": f"{context[:300]} Value: {value[:200]}", "urgent": urgent}
    if urgent:
        return f"handoff packet {k}; " + _flush_one(q, item), True
    _append_jsonl(sd(q) / "escalations-pending.jsonl", item)
    return f"handoff packet {k} written; ask batched for the next 8:30 PM / 5:00 AM report", True


# Continuous experimentation: small independent experiments, one record each, measured from real records.
SEED_EXPERIMENTS = [
    {"id": "EXP-WS-AGENT-SERVICES", "source": {"type": "workstream", "name": "agent-services"}, "reply_dependent": True,
     "hypothesis": "Small public-sector web vendors pay $495 to $950 per RFP bid matrix built by our agents",
     "method": "free first requirement matrix offer to 4 named vendors (held drafts, Tue Dec 1 window), measure replies"},
    {"id": "EXP-WS-NETWORK", "source": {"type": "workstream", "name": "network"}, "reply_dependent": True,
     "hypothesis": "Warm relationships with a concrete, useful ask produce intros and consulting faster than cold outreach",
     "method": "specific asks tied to scheduled calls (COMPANY-22 to Positron, Company-21, Coco), measure responses and calls"},
    {"id": "EXP-WS-DISTRIBUTION", "source": {"type": "workstream", "name": "product-distribution"}, "reply_dependent": False,
     "hypothesis": "Channel tests for Vouch and ScreenHawk produce measured user behavior (installs, activation), not impressions",
     "method": "per-channel positioning tests, measured by vouch_stats and activation events"},
    {"id": "EXP-WS-INTERVIEW-PREP", "source": {"type": "workstream", "name": "interview-prep"}, "protect": "always",
     "hypothesis": "Company-specific prep packages improve advancement in active interviews",
     "method": "package per active interview, measured by stage progression (next round, offer)"},
    {"id": "EXP-WS-DEMAND-DISCOVERY", "source": {"type": "workstream", "name": "demand-discovery"},
     "hypothesis": "Problems with public evidence of active buyers yield qualified product or service opportunities",
     "method": "daily evidence scan, existing products checked first, advance only with demand, reach and a next action"},
    {"id": "EXP-JOBFILTER-3MO", "source": {"type": "slug", "pattern": r"(^|-)(apply|ashby|greenhouse|lever)(-|$)"},
     "protect": "channel", "baseline": "4 executable roles found by the 3-month rerun on 2026-11-26 (Authzed, Serif Health x2, MoonPay)",
     "hypothesis": "A 3-month posting window surfaces more executable senior US-remote roles than the 30-day window",
     "method": "rerun eligibility with the 3-month window and measure receipted applications"},
    {"id": "EXP-FW-1", "source": {"type": "slug", "pattern": r"(^|-)(greenhouse|fw-1)(-|$)"}, "protect": "channel",
     "hypothesis": "FW-1 Greenhouse batches plus 7-day follow-up keep producing receipted applications",
     "method": "flywheels/FW-1-greenhouse-batch.md, 3x per week"},
    {"id": "EXP-FW-2", "source": {"type": "slug", "pattern": r"(^|-)(ashby|fw-2)(-|$)"}, "protect": "channel",
     "hypothesis": "FW-2 Ashby preflight plus a Dots browser batch converts Ashby roles without CAPTCHA waste",
     "method": "flywheels/FW-2-ashby-dots.md, 3x per week"},
    {"id": "EXP-FW-3", "source": {"type": "slug", "pattern": r"(^|-)(inbound|reply-sweep|fw-3)(-|$)"}, "protect": "channel",
     "hypothesis": "FW-3 weekday inbound sweep turns recruiter threads into queued replies or one decision",
     "method": "flywheels/FW-3-inbound-replies.md, weekdays 8 AM"},
    {"id": "EXP-MULTIPLY", "source": {"type": "lineage"},
     "hypothesis": "Each qualified opportunity reveals at least one adjacent, evidenced, non-duplicate opportunity",
     "method": "operating loop multiplication tickets, children accepted only with https evidence and after dedupe"},
    {"id": "EXP-ASSET-REUSE", "source": {"type": "assets"},
     "hypothesis": "Opportunities that reuse existing products, code and tools advance faster than new builds",
     "method": "daily asset leverage scoring (config/assets.json) and one reuse investigation per day"},
]
EXP_RULES = {"expand": "age >= 48 h and (actionable >= 3 with quality >= 0.25, or any stage progression): stage an "
                       "expansion ticket (more of what worked)",
             "replace": "age >= 72 h, effort >= 5 and 0 actionable: retire and start the next untried candidate; "
                        "protected channels (job applications, interview prep) are tuned with a variant, never cut; "
                        "reply-dependent experiments are not judged during a contact blackout"}


def _exp_metrics(q: Path, e: dict, obs: dict, lin: list, assets: dict, now: float) -> dict:
    src = e.get("source") or {}
    m = {"discoveries": 0, "actionable": 0, "quality": 0.0, "effort": 0, "effort_unit": "", "progress": 0, "cost_usd": 0}
    if src.get("type") == "workstream":
        w = (obs.get("workstreams") or {}).get(src.get("name")) or {}
        c = w.get("7d") or {}
        m.update(discoveries=c.get("evidence", 0), actionable=c.get("qualified", 0), effort=c.get("actions", 0),
                 effort_unit="actions", progress=c.get("responses", 0) + c.get("progress", 0), present=bool(w))
    elif src.get("type") == "slug":
        pat = re.compile(src.get("pattern") or r"$^")
        rows = {r["key"]: r for r in _launch_rows(q, now - 7 * 86400) if pat.search(slug_of(r["name"]))}
        ok, mins = 0, 0.0
        for line in _tail(q / "dispatch" / "outcomes.tsv", 1_500_000):
            p = line.split("\t")
            if len(p) >= 7 and p[0] in rows:
                a, b = _parse_ts(p[1]), _parse_ts(p[2])
                if a and b:
                    mins += max(0.0, (b - a) / 60)
                ok += int(p[6].strip().upper() == "PASS")
        m.update(discoveries=len(rows), actionable=ok, effort=round(mins), effort_unit="machine min")
    elif src.get("type") == "lineage":
        rec = [r for r in lin if float(r.get("ts", 0)) >= now - 7 * 86400]
        acc = [r for r in rec if r.get("status") == "accepted"]
        m.update(discoveries=len(rec), actionable=len(acc), effort=len({r.get("source") for r in rec}),
                 effort_unit="multiply runs", progress=sum(1 for r in acc if r.get("needs_rodney")))
    elif src.get("type") == "lane":
        m.update(_lane_metrics(q, src.get("name"), now))
    elif src.get("type") == "assets":
        m.update(discoveries=len(assets.get("reuse") or []),
                 actionable=sum(1 for r in assets.get("reuse") or [] if r.get("kind") in ("parent", "child")),
                 effort=1 if assets.get("n_assets") else 0, effort_unit="scoring passes")
    d = float(m["discoveries"] or 0)
    m["quality"] = round(min(1.0, float(m["actionable"]) / d), 3) if d else 0.0
    return m


def obs_experiments(q: Path, obs: dict, cfg: dict) -> list:
    now = float(obs["now"])
    reg = _jload(sd(q) / "experiments.json", {})
    exps = reg.get("experiments") if isinstance(reg, dict) else None
    if not exps:
        exps = [dict(e, status="active", started=now, started_when=stamp(now)) for e in SEED_EXPERIMENTS]
    have = {e["id"] for e in exps}
    for e in LANE_EXPERIMENTS:  # t1487u lanes join an existing registry once
        if e["id"] not in have:
            exps.append(dict(e, status="active", started=now, started_when=stamp(now)))
    for e in exps:  # t1900u: an experiment on a deliverable Rodney does not consume is retired, not tuned
        src = e.get("source") or {}
        if e.get("status") in ("active", "expanding") and src.get("type") == "workstream" \
                and src.get("name") in UNCONSUMED_WORKSTREAMS:
            e.update(status="retired", retired=stamp(now), protect="",
                     retired_why="Rodney t1900u/t1892u: he does not read interview prep; never generate it")
    lin = lineage_rows(q)
    assets = obs.get("assets") or {}
    blackout = any(p.get("activity") == "contact" for p in obs.get("prohibitions") or [])
    for e in exps:
        if e.get("status") not in ("active", "expanding"):
            continue
        m = _exp_metrics(q, e, obs, lin, assets, now)
        e["metrics"], e["measured"] = m, stamp(now)
        age_h = (now - float(e.get("started") or now)) / 3600
        act = ""
        if age_h >= 48 and ((m["actionable"] >= 3 and m["quality"] >= 0.25) or m["progress"] >= 1) \
                and now - float(e.get("last_expand") or 0) > 72 * 3600:
            act = "expand"
        elif age_h >= 72 and float(m["effort"]) >= 5 and float(m["actionable"]) == 0 and float(m["progress"]) == 0:
            if e.get("reply_dependent") and blackout:
                act = ""
            elif e.get("protect") in ("channel", "always"):
                act = "tune" if now - float(e.get("last_tune") or 0) > 72 * 3600 else ""
            else:
                act = "replace"
        e["next"] = act
        e["rules"] = EXP_RULES
    return exps


# t1487u proactive problem solving: five approach lanes, each one experiment. A lane ticket runs the pipeline
# evidence -> existing-solution check -> smallest useful intervention -> build and verify locally -> stage delivery
# (PR text, issue comment, tool README) as a DRAFT -> handoff packet for the public step -> feedback and reuse.
# Public actions under Rodney's account (PRs, issues, comments, forum replies) are never taken by the loop.
PROBLEM_LANES = [
    {"id": "oss", "name": "Open-source contributions",
     "find": "valuable unresolved issues in actively used open-source projects (recent activity, many reactions or "
             "duplicates, maintainers asking for help, labels like help wanted or good first issue on popular repos) in "
             "Swift/iOS, TypeScript, Python, AI agent tooling, payments or accessibility",
     "deliver": "a tested fix on a local branch plus the exact PR title and body, after reading CONTRIBUTING.md and any "
                "AI-contribution policy (skip repos that forbid AI-assisted contributions)"},
    {"id": "help", "name": "Problem-to-solution",
     "find": "specific public requests for help (Stack Overflow, GitHub Discussions, Reddit, HN Ask, forums) from the "
             "last 30 days with no accepted solution",
     "deliver": "a verified fix, snippet, prototype or small tool and a drafted reply, only where no satisfactory solution exists"},
    {"id": "workflow", "name": "Workflow automation",
     "find": "repetitive, expensive or frustrating workflows people describe publicly (time spent, manual steps, cost) "
             "that our engineering and agent capabilities can improve",
     "deliver": "a working automation (script, template, integration) tested on sample data, with a one-page how-to"},
    {"id": "devex", "name": "Developer experience",
     "find": "confusing setup processes, broken integrations and documentation gaps that stop people using software "
             "(repeated setup issues, outdated quickstarts, failing examples)",
     "deliver": "a fixed quickstart, docs patch or working example verified from a clean checkout"},
    {"id": "utility", "name": "Public utilities",
     "find": "small demonstrated problems a tiny tool solves (people asking for a converter, checker, generator, CLI or "
             "browser tool that does not exist or is broken)",
     "deliver": "a small usable tool with a README and real test cases; usability and distribution over features"},
]
PROBLEM_LANES += [  # t1488u
    {"id": "integrations", "name": "Integration opportunities",
     "find": "missing or broken integrations between widely used products with demonstrated user demand (feature "
             "requests with many votes, forum threads, Zapier/Make gaps) that we can deliver WITHOUT platform changes "
             "(public APIs, webhooks, browser extensions, CLIs)",
     "deliver": "a working integration tested against the public API with a README and setup steps"},
    {"id": "usability", "name": "Usability improvement",
     "find": "first-time-user problems in OUR products (SafeDose, Vouch, ScreenHawk, Phantom, Safe, exampleowner site): "
             "run a fresh first-run test (public build or web, no logins you do not have), time each step, note confusing "
             "flows, failed onboarding, extra steps and broken screens",
     "deliver": "a fix on a branch of the product repo with a before/after measurement (steps, seconds, errors) from the "
                "same scripted first-run test; Safe, SafeAPI and phantom-audio-lab PRs stay unmerged for Rodney"},
    {"id": "reuse", "name": "Reusable engineering capabilities",
     "find": "solutions already delivered by other lanes or tickets (state/workstreams/problems-*.jsonl rows with "
             "status verified or delivered) that apply to a SECOND product or problem; only extract when there are at "
             "least two real uses (no premature abstraction)",
     "deliver": "a tested, documented component or workflow (tests passing, README, example) referenced by both uses"},
    {"id": "feedback", "name": "Continuous user feedback",
     "find": "people who already showed willingness to test or give feedback (existing replies, reviews, issues, "
             "community threads about our products); cluster repeated needs across sources",
     "deliver": "an organized findings table linking each repeated need to a concrete improvement ticket; any outreach "
                "only as drafts through tools/send_queue.py (blackout, caps, suppression and exclusions apply)"},
    {"id": "redeliver", "name": "Repeatable value delivery",
     "find": "solutions that worked (verified or delivered rows, merged PRs, tools with users) and other places, "
             "projects or organizations with the same problem (evidence URL for each)",
     "deliver": "a package (implementation, docs, tests, deploy steps) so the next delivery costs less, plus the list "
                "of next places with evidence"},
]
# t1512u media lane: turn verified work into draft distribution assets (demos, Beat The Odds clips, explainers).
# Same lane machinery (idle capacity, lane_daily_max, experiments, handoffs); no new scheduler. docs/media-loop.md.
MEDIA_BODY = (
    "Purpose: media drafts from real work (Rodney t1512u). Turn useful work we already did into reusable distribution "
    "assets. Read docs/media-loop.md first and follow it.\n"
    "Pick the top 1 or 2 rows with status queued from state/media/backlog.tsv (priority order: product demo, Beat The "
    "Odds clip, technical explainer). Prefer the format ids that docs/channel-scorecard.md and "
    "state/media/formats.tsv show producing signal (EXPAND); never repeat a REPLACE format on the same channel.\n"
    "Inputs must be real: existing screenshots, recordings, episode video or transcripts, merged PRs, RESULT.md and "
    "VERIFIED.md evidence, product docs. Never fabricate a capability, metric or quote. Only products on the demo "
    "allowlist in docs/media-loop.md get demos (Nov 26 2026: Vouch and ScreenHawk; SafeDose and Phantom are NOT ready, "
    "no promo even though products.tsv says live).\n"
    "Build: a script of 25 to 55 seconds tied to what the footage shows, a timed shot list, burned-in captions and a "
    "spec JSON, then render with media/venv/bin/python tools/media_render.py SPEC.json (outputs 9:16 1080x1920 and "
    "16:9 1920x1080 MP4 plus SRT). Narration: if state/media/narration/<id>.mp3 exists use it; otherwise render the "
    "captions-only cut and set needs_narration true (Company-26 runs through the connector with a stock premade voice; "
    "never clone or imitate Rodney's voice, never upload his raw transcripts). Higgsfield supporting video and Suno "
    "music are optional and only when they clearly improve the result; never buy credits.\n"
    "Copy: per platform (X, TikTok/Reels/Shorts, YouTube) caption in Rodney's voice per content/style-guide.md (plain, "
    "short, no hype, no hashtag stacks, no em or en dashes), one clear CTA, and a tagged link built with "
    "python3 tools/channel_funnel.py link PRODUCT CHANNEL SLUG. Hold anything that reads polished or AI written.\n"
    "Queue: save the draft under media/drafts/<id>/, append it to distribution-log.tsv with status queued through "
    "tools/distribution_log.py upsert semantics (one row per channel, ref in notes), and set the backlog row to drafted. "
    "Do NOT publish: public posts go out only through the existing publishing path and approvals; no standalone "
    "LinkedIn posts; follow each community's rules; outreach blackout until 6:00 AM ET Mon Nov 30.\n"
    "Append one JSON line per asset to state/workstreams/problems-media.jsonl with keys ts, run, problem (what the asset "
    "helps people discover), evidence_url (https link to the product, episode or PR it is based on), status (built when "
    "rendered, delivered once a live post exists with its ref), format, product, refs, needs_narration, reusable, "
    "people_reached. Also write evidence/media.json {\"items\": [same objects]} with at least 1 item.\n")
PROBLEM_LANES += [
    {"id": "media", "name": "Media drafts from real work",
     "find": "verified work that people would benefit from seeing: live product flows with real recordings, authentic "
             "Beat The Odds episode moments, problems we actually solved (state/media/backlog.tsv)",
     "deliver": "a rendered draft (9:16 and 16:9 MP4, SRT, per-platform captions with a tagged CTA) queued in "
                "distribution-log.tsv, never published by the loop",
     "body": MEDIA_BODY, "verify_file": "media.json", "min_items": 1},
]
LANE_EXPERIMENTS = [
    {"id": f"EXP-LANE-{ln['id'].upper()}", "source": {"type": "lane", "name": ln["id"]}, "lane": ln["id"],
     "hypothesis": f"{ln['name']}: {ln['find'][:120]} yields real problems we can solve and deliver",
     "method": f"lane pipeline (evidence, existing-solution check, smallest intervention, verify, staged delivery): {ln['deliver'][:120]}"}
    for ln in PROBLEM_LANES]


def _lane_metrics(q: Path, lane: str, now: float) -> dict:
    """state/workstreams/problems-<lane>.jsonl rows written by lane tickets: {"ts", "problem", "evidence_url",
    "existing_solution", "status": candidate|rejected_exists|built|verified|delivered|feedback, "people", "reusable"}."""
    m = {"discoveries": 0, "actionable": 0, "effort": 0, "effort_unit": "lane runs", "progress": 0,
         "problems_solved": 0, "solutions_delivered": 0, "people_reached": 0, "reusable_created": 0}
    runs = set()
    for line in _tail(q / "state" / "workstreams" / f"problems-{lane}.jsonl", 800_000):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        t = r.get("ts")
        t = float(t) if isinstance(t, (int, float)) else _parse_ts(str(t or ""))
        if not t or t < now - 7 * 86400:
            continue
        runs.add(r.get("run") or r.get("source") or stamp(t)[:13])
        stt = str(r.get("status") or "").lower()
        m["discoveries"] += 1
        if stt in ("candidate", "built", "verified", "delivered", "feedback") and str(r.get("evidence_url", "")).startswith("https://"):
            m["actionable"] += 1
        if stt in ("verified", "delivered", "feedback"):
            m["problems_solved"] += 1
        if stt in ("delivered", "feedback"):
            m["solutions_delivered"] += 1
            m["progress"] += 1
            try:
                m["people_reached"] += int(r.get("people_reached") or 0)
            except (TypeError, ValueError):
                pass
        if r.get("reusable"):
            m["reusable_created"] += 1
        if r.get("parent") or r.get("from_prior"):
            m["from_prior_success"] = m.get("from_prior_success", 0) + 1
    m["effort"] = len(runs)
    return m


def _lane_body(ln: dict) -> str:
    if ln.get("body"):  # t1512u lanes with their own pipeline (media)
        return ln["body"] + RULES
    return (f"Purpose: proactive problem solving, lane '{ln['name']}' (Rodney t1487u). Create something people genuinely need.\n"
            f"Find: {ln['find']}.\n"
            "Pipeline for each problem (record every step):\n"
            "1. Evidence: the public https URL where people report the problem, and how many are affected (reactions, "
            "duplicates, views, comments).\n"
            "2. Existing solution check: search for a satisfactory existing fix, tool or doc. If one exists, record "
            "status rejected_exists with its URL and stop. No duplicates, no speculative products.\n"
            "3. Smallest useful intervention: the least work that solves it.\n"
            "4. Build and verify locally on the Mini (tests or a reproduction that now passes). Keep CPU light: no "
            "full-repo builds of huge projects, no long-running watchers; skip if it needs heavy builds.\n"
            f"5. Delivery: {ln['deliver']}. Stage it as a DRAFT only in evidence/delivery/. Opening PRs, issues, "
            "comments or forum replies is a public action under Rodney's account: do NOT do it; the operating loop "
            "routes one batched approval to Rodney. Nothing public before 6:00 AM ET Mon Nov 30 (blackout).\n"
            "6. Reuse: note what part is reusable (template, script, library) for future problems.\n"
            "Prefer problems where Rodney's existing products, code and tools apply (config/assets.json). Score each "
            "1 to 5 on usefulness, reach (people who benefit), ability (can we execute) and compounding.\n"
            f"Append one JSON line per problem to state/workstreams/problems-{ln['id']}.jsonl with keys ts, run, problem, "
            "evidence_url, affected, existing_solution, status (candidate|rejected_exists|built|verified|delivered), "
            "intervention, usefulness, reach, ability, compounding, reusable, people_reached, parent (the earlier "
            "success or opportunity this came from, if any), needs_rodney (true when a public step is ready). Also write evidence/problems.json {\"items\": [same objects]} with at least 2 problems, each "
            "with evidence.\n" + RULES)


def _exp_save(q: Path, exps: list) -> None:
    _jsave(sd(q) / "experiments.json", {"generated": stamp(), "rules": EXP_RULES, "experiments": exps})


# --------------------------------------------------------------------------- t1900u self-sustaining backlog
# Rodney t1900u (Dec 1 2026): "I want the backlog to become self-sustaining and goal-driven." This block adds
# no new system. It measures what the existing pieces already produce and closes the gaps the audit found:
#   * backlog depth per agent lane in USEFUL agent-hours (capacity_view lists, measured_throughput minutes),
#     never ticket counts; templates and deliverables Rodney does not consume are not useful hours;
#   * six work sources (goals, follow-through, lessons, experiments, maintenance, external) measured, and a
#     source with no open work is refilled through its existing generator;
#   * pre-generation checks for every loop-staged spec (consumption preferences, prohibitions, open duplicates,
#     dependencies, retired experiments);
#   * one priority formula: expected value x probability of success x urgency x compounding / effort;
#   * an underutilized lane is diagnosed (provider, CPU, holds, supply) and resolved by an existing actuator.
SOURCES = ("goals", "follow_through", "lessons", "experiments", "maintenance", "external")
# Rodney Dec 1 2026 (t1892u/t1899u/t1900u): never create interview prep, company briefs, STAR stories or prep
# docs; he does not read them. Matched on slugs and titles (never on rule text that forbids them).
UNCONSUMED_PATTERNS = (
    r"interview[- ]?prep", r"\bprep[- ](doc|docs|package|packages|packet|kit|pack|materials?|session)\b",
    r"interview[- ](package|brief|packet|kit|guide|cheat[- ]?sheet|dossier)", r"mock[- ]interviews?",
    r"company[- ](brief|briefs|dossier|one[- ]pager)", r"\bstar[- ]stor(y|ies)\b",
    r"\bprep(are)?\b[^.;\n]{0,60}\b(take[- ]home|interview)[- ]materials?",
)
UNCONSUMED_WORKSTREAMS = ("interview-prep",)
_SRC_RULES = [
    ("lessons", re.compile(r"(^|-)(lesson|lessons|postmortem|cfix|constraint|constraints|pivot|retro|alternative|"
                           r"investigate|diagnos\w*|root-cause)(-|$)")),
    ("experiments", re.compile(r"(^|-)(exp|experiment|experiments|variant|ab-test|explore|lane-[a-z]+|multiply|"
                               r"asset-reuse|hypothesis)(-|$)")),
    ("follow_through", re.compile(r"(^|-)(followon|follow-on|followup|follow-up|followups|next-step|resume|retry|"
                                  r"continue|finish|reconcile|recheck|rebase|merge|refresh|handoff|advance)(-|$)")),
    ("maintenance", re.compile(r"(^|-)(fix|bugfix|test|tests|unit-test|coverage|ci|lint|docs|docs-drift|disk|"
                               r"health|product-health|verify|live-verify|prod-smoke|smoke|dependency|lockfile|"
                               r"cleanup|hygiene|guard|monitor|maintenance|ops|mini-ops|cloud-goal)(-|$)")),
    ("external", re.compile(r"(^|-)(buyer|buyers|lead|leads|reply|replies|inbound|opportunity|opportunities|"
                            r"relationship|relationships|investor|investors|partner|partners|partnership|demand|"
                            r"rfp|proposal|sweep|outreach|network|alumni|referral|feedback|community)(-|$)")),
]
_DETECTOR_SOURCE = {"queue_exhausted": "goals", "product_done": "follow_through", "handoff": "follow_through",
                    "high_value": "external", "multiply": "external", "asset_review": "external",
                    "ws_alternative": "lessons", "workstream_underperform": "lessons", "investigate": "lessons",
                    "experiment_expand": "experiments", "experiment_tune": "experiments",
                    "experiment_replace": "experiments", "problem_lane": "experiments", "explore_starved": "experiments",
                    "lane_underutilized": "maintenance", "source_gap": ""}
VALUE_EV = {"A": 5.0, "B": 3.0, "C": 1.5, "D": 0.5}
FAMILY_STATE_FACTOR = {"scale": 1.25, "keep": 1.0, "exempt": 1.0, "diminishing": 0.6, "stop": 0.3}


def _consumption(q: Path | None) -> dict:
    """state/operating-loop/consumption.json: {"unconsumed": [{"pattern", "why", "since"}]} adds learned or
    stated deliverable types Rodney does not use (the defaults above always apply)."""
    if q is None:
        return {}
    return _jload(sd(Path(q)) / "consumption.json", {}) or {}


def unconsumed_reason(text, q: Path | None = None) -> str:
    """Non-empty when TEXT (a slug, folder name or title) names a deliverable Rodney does not consume."""
    s = str(text or "").lower().replace("_", "-")
    s = _TID.sub("", s)
    pats = list(UNCONSUMED_PATTERNS) + [str(x.get("pattern")) for x in (_consumption(q).get("unconsumed") or [])
                                        if isinstance(x, dict) and x.get("pattern")]
    for p in pats:
        try:
            if re.search(p, s):
                return f"unconsumed deliverable /{p}/ (Rodney t1900u: do not generate deliverables he does not consume)"
        except re.error:
            continue
    return ""


def source_of(name, detector: str = "") -> str:
    """Which of the six work sources a ticket (or a loop decision) comes from."""
    if detector and _DETECTOR_SOURCE.get(detector):
        return _DETECTOR_SOURCE[detector]
    s = slug_of(name)
    for src, rx in _SRC_RULES:
        if rx.search(s):
            return src
    return "goals"


_DECLARED_SOURCE = (("failure-retry", "lessons"), ("failures", "lessons"), ("lesson", "lessons"),
                    ("followon", "follow_through"), ("followup", "follow_through"), ("follow-up", "follow_through"),
                    ("cloud_fill", "maintenance"), ("product-sweep", "maintenance"), ("opportunity", "external"),
                    ("discover", "external"), ("buyer", "external"), ("demand", "external"), ("experiment", "experiments"),
                    ("explore", "experiments"), ("apply_stager", "goals"), ("objective", "goals"))


def declared_source(folder: Path) -> str:
    """The generator a ticket names (OPLOOP json or the TASK.md 'Source:' line), mapped to one of SOURCES."""
    try:
        d = json.loads((folder / "OPLOOP").read_text(encoding="utf-8"))
        if d.get("source") in SOURCES:
            return d["source"]
    except (OSError, ValueError, AttributeError):
        pass
    if (folder / "OBJECTIVE").exists():
        return "goals"
    try:
        for ln in (folder / "TASK.md").read_text(encoding="utf-8", errors="replace").splitlines()[:40]:
            if ln.startswith("Source:"):
                low = (re.split(r"[\s(,;]+", ln[7:80].strip().lower()) or [""])[0].rstrip(".")  # generator id only
                for key, src in _DECLARED_SOURCE:
                    if key in low:
                        return src
                break
    except OSError:
        pass
    return ""


def _title_of(folder: Path) -> str:
    try:
        for ln in (folder / "TASK.md").read_text(encoding="utf-8", errors="replace").splitlines()[:12]:
            ln = ln.strip().lstrip("# ").strip()
            if ln and not ln.lower().startswith("board row"):
                return ln[:200]
    except OSError:
        pass
    return ""


def real_minutes(q: Path, folder: Path) -> float:
    """Expected real agent minutes: ESTIMATE_CALIBRATED as is, else ESTIMATE_MIN x measured actual/estimate
    ratio for the stream (measured_throughput; tasks finish in about 20 to 50% of their estimate)."""
    raw = "".join(ch for ch in _first_line(folder / "ESTIMATE_CALIBRATED") if ch.isdigit())
    if raw:
        return float(max(1, int(raw)))
    try:
        import measured_throughput as mt
        return float(max(1.0, mt.measured_minutes(q, folder)))
    except Exception:  # noqa: BLE001
        raw = "".join(ch for ch in _first_line(folder / "ESTIMATE_MIN") if ch.isdigit())
        return float(int(raw) if raw else 30)


def _first_line(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return ""


def useful_reason(q: Path, folder: Path) -> str:
    """'' when the ticket is useful work; else why it is not (template filler or an unconsumed deliverable)."""
    if work_class(folder.name) == "template":
        return "template"
    why = unconsumed_reason(folder.name, q) or unconsumed_reason(_title_of(folder), q)
    return "unconsumed" if why else ""


def priority(q: Path, folder: Path, weights: dict, fam_stats: dict, now: float, minutes: float | None = None) -> dict:
    """t1900u priority: EV x P(success) x urgency x compounding / effort hours.
    EV: VALUE tier (A 5, B 3, C 1.5, D 0.5) x the loop's measured pathway weight. P: the family's measured
    verified rate (outcome_engine ev-stats, >= 5 runs) times its scale/keep/diminishing/stop factor (what
    actually produces results). Urgency: deadline within 24 h x2, 72 h x1.4, live-interest A x1.5, waiting
    over 72 h x1.1. Compounding x1.5 for reusable work, lessons and maintenance. Effort: real hours, floor 0.25.
    Template filler x0.2 and unconsumed deliverables score 0: busy is not progress."""
    name = folder.name
    tier = (_first_line(folder / "VALUE")[:1] or "C").upper()
    pw = pathway_of(name)
    w = max(0.2, min(3.0, float((weights or {}).get(pw, 1.0))))
    ev = VALUE_EV.get(tier, 1.5) * w
    fam = ""
    try:
        import outcome_engine
        fam = outcome_engine.family(name)
    except Exception:  # noqa: BLE001
        pass
    fs = (fam_stats or {}).get(fam) or {}
    p = float(fs.get("p_verified")) if int(fs.get("n") or 0) >= 5 and fs.get("p_verified") is not None else 0.5
    p = max(0.05, min(1.0, p)) * FAMILY_STATE_FACTOR.get(str(fs.get("state") or "keep"), 1.0)
    urg = 1.0
    for fn in ("DEADLINE", "NOT_AFTER", "DUE"):
        t = _parse_ts(_first_line(folder / fn))
        if t:
            left_h = (t - now) / 3600
            urg = max(urg, 2.0 if left_h <= 24 else 1.4 if left_h <= 72 else 1.0)
    if tier == "A":
        urg = max(urg, 1.5)
    try:
        if now - folder.stat().st_mtime > 72 * 3600:
            urg *= 1.1
    except OSError:
        pass
    src = declared_source(folder) or source_of(name)
    title = _title_of(folder)
    comp = 1.5 if (_COMPOUND_RE.search(slug_of(name).replace("-", " ") + " " + title.lower())
                   or src in ("lessons", "maintenance")) else 1.0
    mins = float(minutes if minutes is not None else real_minutes(q, folder))
    effort_h = max(0.25, mins / 60.0)
    why = useful_reason(q, folder)
    mult = 0.0 if why == "unconsumed" else 0.2 if why == "template" else 1.0
    score = ev * p * urg * comp * mult / effort_h
    return {"name": name, "score": round(score, 3), "ev": round(ev, 2), "p": round(p, 3), "urgency": round(urg, 2),
            "compounding": comp, "effort_h": round(effort_h, 2), "source": src, "pathway": pw, "tier": tier,
            "family": fam, "useful": not why, "not_useful": why}


def _horizon_h(cfg: dict, now: float) -> float:
    h = now_et(now).hour
    night = h >= 22 or h < 6
    return float(cfg["lane_depth_horizon_night_h"] if night else cfg["lane_depth_horizon_h"])


def obs_backlog(q: Path, now: float, cfg: dict) -> dict:
    """Useful agent-hours per lane (from state/capacity-view.json, refreshed every tick by capacity_view.py),
    per source, and the priority-ranked eligible queue. Read only."""
    st = _jload(sd(q) / "state.json", {})
    fam_stats = (_jload(q / "dispatch" / "ev-stats.json", {}) or {}).get("families") or {}
    claimed = q / "dispatch" / "claimed"
    items, rejected = [], []
    src = {s: {"n": 0, "h": 0.0} for s in SOURCES}
    for root in (q / "ready", q / "next-queue"):
        if not root.is_dir():
            continue
        for f in sorted(root.iterdir()):
            if not f.name.startswith("T-") or not _eligible(f, claimed, now):
                continue
            mins = real_minutes(q, f)
            pr = priority(q, f, st.get("weights") or {}, fam_stats, now, mins)
            pr["root"] = root.name
            pr["hours"] = round(mins / 60.0, 2)
            if not pr["useful"]:
                rejected.append({"name": f.name, "why": pr["not_useful"]})
                continue
            items.append(pr)
            src[pr["source"]]["n"] += 1
            src[pr["source"]]["h"] = round(src[pr["source"]]["h"] + mins / 60.0, 2)
    items.sort(key=lambda r: -r["score"])
    cv_path = q / "state" / "capacity-view.json"
    # t1909u (Dec 2 2026): one status line mixed two snapshots and two definitions: lanes from capacity-view.json
    # (up to 20+ min old) and "queue total" from a fresh ready/+next-queue scan with another eligibility rule
    # ("claude-window 0.0/0.0 ... queue total 2.26 h" while capacity_view said 5.29 h). Lanes AND totals now come
    # from the same capacity_view snapshot (its time is printed); the ranked scan is reported separately as such.
    cv = _jload(cv_path, {}) or {}
    try:
        cv_age = round((now - cv_path.stat().st_mtime) / 60, 1)
    except OSError:
        cv_age = None
    horizon = _horizon_h(cfg, now)
    lanes = {}
    for a in cv.get("agents") or []:
        name = a.get("agent")
        if not name:
            continue
        slots = a.get("slots") or a.get("live") or 0
        useful_h = a.get("useful_h")
        if useful_h is None:  # an older capacity view: fall back to raw eligible minutes x measured ratio 0.47
            useful_h = round(float(a.get("eligible_min") or 0) * 0.47 / 60, 2)
        up = str(a.get("provider") or "").startswith("available")
        target_h = (float(a["target_h"]) if a.get("target_h") is not None else round(float(slots) * horizon, 2)) \
            if up else 0.0  # a dead provider has no capacity to fill
        lanes[name] = {"provider": a.get("provider", ""), "slots": slots, "live": a.get("live"), "free": a.get("free"),
                       "useful_n": a.get("useful_now", a.get("eligible_now")), "useful_h": float(useful_h),
                       "target_h": target_h, "ratio": round(float(useful_h) / target_h, 2) if target_h else None,
                       "held": a.get("held") or {}, "starved": bool(a.get("starved"))}
    # Dec 6 2026 (T-994841232299592121795516482041): the Claude window and Codex draw from one ready/ pool, but
    # capacity_view reports held tickets only under codex, so claude-window always showed held={} and was diagnosed
    # as a generic "supply" gap (refill_existing then investigate, every tick). Show it the shared pool's holds.
    cw, cx = lanes.get("claude-window"), lanes.get("codex")
    if cw is not None and cx is not None and not cw["held"]:
        cw["held"] = dict(cx["held"])
    ranked_h = round(sum(r["hours"] for r in items), 2)
    return {"when": stamp(now), "horizon_h": horizon, "capacity_view_age_min": cv_age, "lanes": lanes,
            "snapshot": cv.get("when"), "definition": cv.get("definition", ""),
            # one shared definition (capacity_view): eligible = useful unclaimed ready/ hours on provider-up lanes
            "eligible_h_total": cv.get("eligible_h_total", cv.get("useful_h_total")),
            "blocked_h_total": cv.get("blocked_h_total"), "held_n": cv.get("held_n") or {},
            "useful_h_total": cv.get("eligible_h_total", ranked_h),
            "ranked_h_total": ranked_h,  # priority list scope: ready/ + next-queue/ (staged, not yet runnable)
            "target_h_total": round(sum(v["target_h"] for v in lanes.values()), 2),
            "sources": src, "top": items[:15], "rejected": rejected[:40], "n_useful": len(items)}


def _cloud_goal_unused(q: Path) -> int:
    """Goal-catalog entries cloud_fill has not staged yet. -1 when there is no catalog yet (a refill can still create one)."""
    if not (q / "playbooks" / "cloud-fill-goals.json").is_file():
        return -1
    try:
        cat = json.loads((q / "playbooks" / "cloud-fill-goals.json").read_text(encoding="utf-8"))
        st = json.loads((q / "dispatch" / "cloud-fill-state.json").read_text(encoding="utf-8")) if \
            (q / "dispatch" / "cloud-fill-state.json").is_file() else {}
    except (OSError, ValueError):
        return 0
    used = set(st.get("staged_paths") or [])
    return sum(1 for x in cat if isinstance(x, dict) and str(x.get("key")) not in used) if isinstance(cat, list) else 0


def diagnose_lane(q: Path, agent: str, lane: dict, obs: dict) -> dict:
    """Why a lane has less useful work than its capacity, and which existing actuator fixes it."""
    cap = obs.get("capacity") or {}
    prov = str(lane.get("provider") or "")
    held = lane.get("held") or {}
    nheld = sum(int(v) for v in held.values())
    if prov and not prov.startswith("available"):
        return {"cause": "provider_out", "detail": prov, "fix": "none (quota_hit reroutes)", "actionable": False}
    if (q / "MEETING_PAUSE").exists() or (q / "PAUSED").exists():
        return {"cause": "paused", "detail": "PAUSED or MEETING_PAUSE", "fix": "none", "actionable": False}
    if cap.get("cpu_saturated"):
        return {"cause": "cpu_saturated", "detail": f"load {cap.get('load_per_core')}/core", "fix": "none (intentional)",
                "actionable": False}
    if nheld >= 3 and nheld >= 2 * int(lane.get("useful_n") or 0):
        top = max(held.items(), key=lambda kv: kv[1])[0] if held else ""
        if agent == "screen" and top == "not-before":
            # Dec 5 2026: overnight_backlogs paces screen-apply tickets one per 25 min from 22:30 to 05:00 on purpose
            # (one screen slot, Rodney's daytime use). Counting that pacing as an underused lane re-staged an
            # investigation ticket every tick and refill could not help. Not actionable until the pacing is not the cause.
            return {"cause": "held:not-before:paced", "detail": f"{nheld} held ({held}), intentional overnight screen pacing",
                    "fix": "none (overnight_backlogs paces screen-apply from 22:30 ET)", "actionable": False}
        return {"cause": f"held:{top}", "detail": f"{nheld} held ({held}), {lane.get('useful_h')} useful h",
                "fix": "hold_resolver, then refill the lane's supply", "actionable": True}
    if agent == "cloud":
        # Dec 2 2026: the old text claimed an exhausted catalog without looking. Count the real unused goal items;
        # when none are left, refill and investigation cannot help (only a new goal source can), so say so and stop
        # re-staging an investigation ticket on every tick.
        unused = _cloud_goal_unused(q)
        if unused == 0:
            return {"cause": "supply:cloud_fill_exhausted",
                    "detail": "cloud_fill coverage complete, goal catalog has 0 unused items and open issues add none",
                    "fix": "none in the loop: needs a new goal source (new issues or catalog entries)", "actionable": False}
        return {"cause": "supply:cloud_fill", "detail": "no goal catalog yet" if unused < 0 else
                f"goal catalog has {unused} unused items not yet staged",
                "fix": "cloud_fill.refresh_goal_catalog + cloud_fill --force", "actionable": True}
    if agent == "screen":
        return {"cause": "supply:screen", "detail": "no eligible screen work", "fix": "apply_stager", "actionable": True}
    return {"cause": "supply", "detail": f"{lane.get('useful_h')} useful h < {lane.get('target_h')} h target",
            "fix": "refill_existing (econ_supply, apply_stager, outcome_engine followups)", "actionable": True}


def pregen_check(q: Path, spec: dict, obs: dict | None = None) -> str:
    """'' when a spec may be staged, else the reason it may not. Runs before every loop-staged ticket."""
    slug, title = str(spec.get("slug") or ""), str(spec.get("title") or "")
    why = unconsumed_reason(slug, q) or unconsumed_reason(title, q)
    if why:
        return why
    if is_business_acquisition(slug + " " + title):
        return "business acquisition is removed from opportunity generation (t1486u)"
    for p in (obs or {}).get("prohibitions") or []:
        if p.get("activity") in ("all", "staging"):
            return f"staging prohibited: {p.get('reason')}"
    hit = prohibited_match(f"T-0-{slug}", (obs or {}).get("prohibitions") or [])
    if hit and hit.get("activity") not in ("discovery",):
        return f"prohibited activity {hit.get('activity')}: {hit.get('reason')}"
    fam = re.sub(r"-(\d{8}|\d{4}-\d{4}|r\d+)$", "", slug)
    for root in (q / "ready", q / "next-queue"):
        try:
            for f in root.glob("T-*"):
                if (f / "RESULT.md").exists():
                    continue
                # a ticket parked behind HOLD for over 6 h is not running; it must not block restaging
                # (3-day-old held ideation ticket made every explore_stage return "nothing")
                try:
                    if (f / "HOLD").exists() and time.time() - (f / "HOLD").stat().st_mtime > 6 * 3600:
                        continue
                except OSError:
                    pass
                other = re.sub(r"-(\d{8}|\d{4}-\d{4}|r\d+)$", "", slug_of(f.name))
                if fam and other == fam:
                    return f"open duplicate {f.name}"
        except OSError:
            continue
    for dep in spec.get("depends_on") or []:
        done = any((root / "RESULT.md").exists() for root in list(q.parent.glob(f"T-*-{dep}")) + list((q / "completed").glob(f"T-*-{dep}")))
        if not done:
            return f"dependency {dep} not finished"
    retired = {e.get("id") for e in (obs or {}).get("experiments") or [] if e.get("status") == "retired"}
    for eid in retired:
        if eid and _norm(eid)[:30] and f"-exp-{_norm(eid)[:30]}-" in slug:
            return f"experiment {eid} is retired (failed): change the approach instead"
    return ""


def _record_pregen(q: Path, spec: dict, why: str, dry: bool) -> None:
    if dry:
        return
    _append_jsonl(sd(q) / "pregen-rejected.jsonl", {"ts": time.time(), "when": stamp(), "slug": spec.get("slug"),
                                                  "title": spec.get("title"), "why": why})


def _record_experiment_lesson(q: Path, e: dict, outcome: str, change: str) -> None:
    """Experiment results go into the Reflexion memory (postmortem.record_recovery_loop), so later tickets
    retrieve what worked and what failed before they run."""
    try:
        import postmortem
        postmortem.record_recovery_loop(route=f"experiment:{e.get('id')}", outcome=outcome,
                                        evidence=f"metrics {json.dumps(e.get('metrics'))[:300]}; {change}"[:500],
                                        situation=str(e.get("hypothesis") or e.get("id"))[:300],
                                        component="operating-loop experiments", tool="operating_loop.py", queue=q)
    except Exception:  # noqa: BLE001
        pass


SOURCE_REFILL = {
    "goals": "econ_supply and apply_stager (goal pathways)",
    "follow_through": "outcome_engine followups and finished-task next steps (overnight_topup.fetch_day_followons)",
    "lessons": "today's lessons and failures (overnight_topup.fetch_lessons_ideas, fetch_day_failures)",
    "experiments": "explore_stage (next untried experiment candidate)",
    "maintenance": "cloud_fill (test coverage and goal catalog)",
    "external": "opportunity_engine (demand, buyers, relationships)",
}


def _refill_source(q: Path, src: str, obs: dict, st: dict, cfg: dict, dry: bool, runner, logf, budget: dict) -> tuple:
    py = sys.executable or "/usr/bin/python3"
    alog = str(sd(q) / "actuators.log")
    if src == "goals":
        return ("econ_supply " + _run([py, str(HERE / "econ_supply.py"), "--queue", str(q), "--force", "--fast-scouts"],
                                      runner, detach=True, log_path=alog)), True
    if src == "external":
        if any(p.get("activity") == "discovery" for p in obs.get("prohibitions") or []):
            return "external discovery prohibited by the supply gate (execute backlog is deep): nothing staged", True
        return "opportunity_engine " + _run([py, str(HERE / "opportunity_engine.py"), "--queue", str(q)], runner,
                                            detach=True, log_path=alog), True
    if src == "maintenance":
        return "cloud_fill " + _run([py, str(HERE / "cloud_fill.py"), "--queue", str(q), "--force"], runner, 240), True
    if src == "experiments":
        if budget["stage"] <= 0:
            return "stage budget for this tick used", False
        budget["stage"] -= 1
        return _explore(q, obs, st, cfg, dry, logf)
    # follow_through and lessons: reuse the nightly harvesters during the day, through the loop's checks
    if budget["stage"] <= 0:
        return "stage budget for this tick used", False
    parts = []
    if src == "follow_through":
        parts.append("outcome_engine " + _run([py, str(HERE / "outcome_engine.py"), "followups", "--queue", str(q)], runner,
                                              detach=True, log_path=alog))
    if runner is not None:
        return "; ".join(parts + [f"{src} harvest (simulated)"]), True
    try:
        import overnight_topup as ot
        when = ot.now_et(dt.datetime.fromtimestamp(float(obs["now"]), ET))
        home = q.parent
        if src == "follow_through":
            cands = ot.fetch_day_followons(q, home, when)
        else:
            cands = ot.fetch_lessons_ideas(q, when) + ot.fetch_day_failures(q, home, when)
        recent = ot.recent_task_slugs(q, home, when)
        ok_specs = []
        for s in cands:
            sl = str(s.get("slug") or "").lower()
            why = ("already staged in 36 h" if sl in recent else
                   ot.is_blocked(s.get("title", ""), s.get("category", ""), "", slug=sl, purpose=s.get("purpose", ""))
                   or pregen_check(q, s, obs))
            if why:
                continue
            ok_specs.append(s)
            if len(ok_specs) >= int(cfg["source_refill_max"]):
                break
        staged = [] if not ok_specs else (ot.stage_specs(q, ok_specs, want_minutes=10 ** 6, log=logf, dry_run=dry,
                                                          max_jobs=len(ok_specs)) or [])
        budget["stage"] -= 1
        parts.append(f"{src} harvest {len(cands)} candidates, {len(ok_specs)} passed checks, staged "
                     + (", ".join(str(x.get("id")) for x in staged) or "none"))
        return "; ".join(parts), True
    except Exception as e:  # noqa: BLE001
        return "; ".join(parts + [f"{src} harvest error {type(e).__name__}: {e}"[:200]]), bool(parts)


def _resolve_lane(q: Path, p: dict, obs: dict, st: dict, cfg: dict, dry: bool, runner, logf, budget: dict) -> tuple:
    """Resolve an underutilized lane through the actuator its diagnosis names (never a new mechanism)."""
    py = sys.executable or "/usr/bin/python3"
    alog = str(sd(q) / "actuators.log")
    agent, dg = p.get("agent"), p.get("diagnosis") or {}
    cause = str(dg.get("cause") or "")
    head = f"{agent}: {cause} ({dg.get('detail')}) -> "
    pre = ""
    if cause.startswith("held:"):  # recover artificial holds first; holds that wait on people stay, so refill too
        pre = "hold_resolver " + _run([py, str(HERE / "hold_resolver.py"), "--queue", str(q)], runner, 240) + "; "
    if agent == "cloud":
        parts = []
        if runner is None and not dry:
            try:
                import cloud_fill
                parts.append("goal catalog " + json.dumps(cloud_fill.refresh_goal_catalog(q)))
            except Exception as e:  # noqa: BLE001
                parts.append(f"goal catalog error {type(e).__name__}: {e}"[:160])
        parts.append("cloud_fill " + _run([py, str(HERE / "cloud_fill.py"), "--queue", str(q), "--force"], runner, 240))
        return head + pre + "; ".join(parts), True
    if agent == "screen":
        return head + pre + "apply_stager " + _run([py, str(HERE / "apply_stager.py"), "--queue", str(q)], runner, 240), True
    parts = ["econ_supply " + _run([py, str(HERE / "econ_supply.py"), "--queue", str(q), "--force", "--fast-scouts"],
                                   runner, detach=True, log_path=alog)]
    res, _ok = _refill_source(q, "follow_through", obs, st, cfg, dry, runner, logf, budget)
    parts.append(res)
    return head + pre + "; ".join(parts), True


# --------------------------------------------------------------------------- allocate
def prohibited_match(name: str, prohibitions: list):
    s = slug_of(name)
    for p in prohibitions:
        try:
            if p.get("activity") in ("all", "staging"):
                continue
            if re.search(p.get("match") or r"$^", s):
                return p
        except re.error:
            continue
    return None


def compute_allocation(obs: dict, st: dict, cfg: dict) -> dict:
    weights = dict(st.get("weights") or {})
    for pw in PATHWAYS:
        weights.setdefault(pw, 1.0)
    exploit = [pw for pw in PATHWAYS if pw != "explore"]
    factor = {pw: 1.0 for pw in exploit}
    contact = False
    for p in obs.get("prohibitions", []):
        if p.get("activity") == "contact":
            contact = True
            for pw in p.get("pathways", []):
                if pw in factor:
                    factor[pw] = min(factor[pw], float(cfg["contact_blackout_factor"]))
        if p.get("activity") in ("all",):
            for pw in factor:
                factor[pw] = min(factor[pw], 0.01)
    if st.get("degraded_agents"):
        factor["jobs"] = min(factor["jobs"], 0.75)
    wsv = ws_verdicts(obs, cfg)
    for name, v in wsv.items():  # evidence from the t1466u workstreams moves their pathway's share
        if v["pathway"] in factor and v["factor"] != 1.0:
            factor[v["pathway"]] *= v["factor"]
    explore = min(cfg["explore_max"], max(cfg["explore_min"], float(cfg["explore_share"])))
    if (wsv.get("demand-discovery") or {}).get("verdict") == "more":
        explore = min(cfg["explore_max"], explore * float(cfg["ws_more_factor"]))
    raw = {pw: max(1e-6, float(weights[pw]) * factor[pw]) for pw in exploit}
    tot = sum(raw.values())
    tgt = {pw: (1 - explore) * raw[pw] / tot for pw in exploit}
    floor, cap = float(cfg["pathway_floor"]), float(cfg["pathway_cap"])
    for _ in range(8):  # clamp to [floor, cap], hand the surplus or deficit to the unclamped pathways
        clamped = {pw: min(cap, max(floor, v)) for pw, v in tgt.items()}
        free = [pw for pw in exploit if floor < clamped[pw] < cap]
        surplus = (1 - explore) - sum(clamped.values())
        if abs(surplus) < 1e-9 or not free:
            tgt = clamped
            break
        fsum = sum(clamped[pw] for pw in free) or 1.0
        tgt = {pw: clamped[pw] + (surplus * clamped[pw] / fsum if pw in free else 0.0) for pw in exploit}
    tgt["explore"] = explore
    actual = (obs.get("mix") or {}).get("share") or {}
    bias = {}
    for pw in PATHWAYS:
        a, t = float(actual.get(pw, 0.0)), max(1e-6, tgt[pw])
        bias[pw] = round(max(-0.45, min(0.45, 0.45 * (a - t) / t)), 3) if actual else 0.0
    folder_bias = {}
    for name in (obs.get("queue") or {}).get("high_value", []):
        folder_bias[name] = -1.0
    for name, b in (st.get("folder_bias") or {}).items():
        folder_bias[name] = b
    # t1900u: the priority formula orders work inside its class (top items first, unconsumed work last)
    pro_now = [p for p in obs.get("prohibitions") or [] if p.get("activity") not in ("staging", "all")]
    top = [it for it in (obs.get("backlog") or {}).get("top") or []
           if not prohibited_match(it["name"], pro_now)][: int(cfg.get("priority_bias_top", 10))]
    for i, it in enumerate(top):
        b = -0.6 + 0.05 * i
        folder_bias[it["name"]] = min(float(folder_bias.get(it["name"], 0.0)), round(b, 3))
    for it in (obs.get("backlog") or {}).get("rejected") or []:
        if it.get("why") == "unconsumed":
            folder_bias[it["name"]] = 0.9
    now = float(obs.get("now") or time.time())
    return {"generated": obs.get("when"), "epoch": now, "targets": {k: round(v, 3) for k, v in tgt.items()},
            "actual": {k: round(v, 3) for k, v in actual.items()}, "bias": bias,
            "weights": {k: round(float(v), 3) for k, v in weights.items()},
            "prohibited": [{"activity": p.get("activity"), "match": p.get("match"), "reason": p.get("reason"),
                            "until": p.get("until")} for p in obs.get("prohibitions", [])
                           if p.get("activity") not in ("staging", "all")],
            "contact_blackout": contact,
            "retired_strategies": {k: v for k, v in (st.get("retired") or {}).items()
                                   if float(v.get("until_epoch") or 0) > now},
            "degraded_agents": st.get("degraded_agents") or {},
            "codex_held": bool(((obs.get("quotas") or {}).get("codex") or {}).get("held")),
            "cpu": {k: (obs.get("capacity") or {}).get(k) for k in ("load1", "cpus", "load_per_core", "cpu_headroom",
                                                                    "cpu_saturated", "slot_free", "free")},
            "workstreams": wsv,
            "folder_bias": folder_bias}


_ALLOC_CACHE: dict = {}


def _alloc_for(queue: Path) -> dict:
    p = Path(queue) / "state" / "operating-loop" / "allocation.json"
    try:
        mt = p.stat().st_mtime
    except OSError:
        return {}
    hit = _ALLOC_CACHE.get(str(p))
    if hit and hit[0] == mt:
        data = hit[1]
    else:
        data = _jload(p, {})
        _ALLOC_CACHE[str(p)] = (mt, data)
    if time.time() - float(data.get("epoch") or 0) > 3 * 3600:  # a stale allocation is neutral
        return {}
    return data


def rank_bias(entry) -> float:
    """Added to dispatch_pass's value key INSIDE a work class. 0.0 when the loop has no fresh allocation."""
    try:
        entry = Path(str(entry))
        alloc = _alloc_for(entry.parent.parent)
        if not alloc:
            return 0.0
        b = float((alloc.get("bias") or {}).get(pathway_of(entry.name), 0.0))
        b += float((alloc.get("folder_bias") or {}).get(entry.name, 0.0))
        if prohibited_match(entry.name, alloc.get("prohibited") or []):
            b += 0.9
        return max(-1.5, min(0.95, b))
    except Exception:  # noqa: BLE001
        return 0.0


def retired_strategies(queue) -> dict:
    """{strategy_id: {...}} retired by the loop (opportunity_engine.pick_arms skips their arms)."""
    try:
        return dict(_alloc_for(Path(queue)).get("retired_strategies") or {})
    except Exception:  # noqa: BLE001
        return {}


# --------------------------------------------------------------------------- detect / decide
LADDERS = {
    "queue_exhausted": ["refill_existing", "explore_stage", "investigate"],
    "handoff_stall": ["confirm_nudge", "reallocate_from_agent", "escalate_agent"],
    "low_fit_strategy": ["retire_strategy", "investigate"],
    "quota_hit": ["quota_reroute", "investigate"],
    "product_done": ["product_followon"],
    "high_value": ["hv_advance", "escalate_hv"],
    "prohibited": ["prohibit_reallocate"],
    "idle_with_work": ["idle_diagnose", "kick_dispatcher", "investigate"],
    "template_flood": ["park_templates"],
    "workstream_underperform": ["ws_rebalance", "ws_alternative", "investigate"],
    "multiply": ["multiply_stage"], "problem_lane": ["lane_stage"], "asset_review": ["asset_stage"],
    "experiment_expand": ["exp_expand"], "experiment_tune": ["exp_tune"], "experiment_replace": ["exp_replace"],
    "handoff": ["handoff_prepare"],
    "explore_starved": ["explore_stage"],
    "lane_underutilized": ["lane_resolve", "refill_existing", "investigate"],
    "source_gap": ["source_refill"],
}
GROWTH_DETECTORS = {"multiply", "problem_lane", "asset_review", "experiment_expand", "experiment_tune",
                    "experiment_replace", "handoff", "source_gap"}
LAST_RESORT = ("investigate", "escalate_agent", "escalate_hv")


def _ladder(st: dict, det: str) -> list:
    base = list(LADDERS[det])
    stats = st.get("response_stats") or {}

    def rate(r):
        s = stats.get(f"{det}|{r}") or {}
        n, ok = int(s.get("n", 0)), int(s.get("ok", 0))
        return (ok + 1) / (n + 2) if n >= 3 else 0.5
    # learned order: with >= 3 samples a response that verifies more often moves ahead; last resorts stay last
    head = sorted([r for r in base if r not in LAST_RESORT], key=lambda r: (-rate(r), base.index(r)))
    return head + [r for r in base if r in LAST_RESORT]


def _pending(st: dict, key: str):
    for d in st.get("pending") or []:
        if d.get("key") == key:
            return d
    return None


def _mk(det, key, situation, pw, score, verify, params=None, st=None, escalate=None):
    st = st or {}
    lad = (st.get("ladder") or {}).get(key) or {}
    rung = int(lad.get("rung", 0))
    ladder = _ladder(st, det)
    if rung >= len(ladder):
        # exhausted: retry from the top at most every 6 h (the postmortem is already logged)
        if float(st.get("_now") or time.time()) - float(lad.get("exhausted_at") or 0) < 6 * 3600:
            return None
        rung = 0
    return {"detector": det, "key": key, "situation": situation, "pathway": pw, "rung": rung,
            "response": ladder[rung], "score": round(float(score), 3), "verify": verify, "params": params or {},
            "escalate": escalate}


def decide(obs: dict, st: dict, cfg: dict) -> list:
    now = float(obs["now"])
    W = st.get("weights") or {}

    def w(pw):
        return float(W.get(pw, 1.0))
    cap, q, mix = obs.get("capacity") or {}, obs.get("queue") or {}, obs.get("mix") or {}
    pro = obs.get("prohibitions") or []
    paused = any(p.get("activity") == "all" for p in pro)
    no_stage = any(p.get("activity") in ("all", "staging") for p in pro)
    out = []

    def add(d):
        if d and not _pending(st, d["key"]) and not any(x["key"] == d["key"] for x in out):
            out.append(d)

    # (g) a prohibited activity: skip it and reallocate its capacity, never bypass
    active_keys = set()
    for p in pro:
        k = f"prohibited:{p.get('activity')}:{p.get('source')}"
        active_keys.add(k)
        if k in (st.get("prohibited_seen") or {}) or _pending(st, k):
            continue
        add(_mk("prohibited", k, f"{p.get('activity')} prohibited: {p.get('reason')} (until {p.get('until') or 'cleared'})",
                "", 5.0, {"metric": "no_prohibited_launch", "match": p.get("match"), "within_min": 30},
                {"prohibition": p}, st))
    st["prohibited_active"] = sorted(active_keys)
    if paused:
        return sorted(out, key=lambda d: -d["score"])
    useful, staged = int(q.get("useful", 0)), int(q.get("staged", 0))
    free, live = int(cap.get("free", 0)), int(cap.get("live", 0))
    need = max(int(cfg["min_useful_ready"]), free)
    # (a) the useful queue runs out (templates are not useful work)
    if useful < need and not no_stage:
        deficit = _deficit_pathway(obs, st, cfg)
        add(_mk("queue_exhausted", "queue_exhausted",
                f"useful ready {useful} (+{staged} staged) < {need}; templates {len(q.get('templates') or [])}; "
                f"deficit pathway {deficit}", deficit, 8.0 * w(deficit),
                {"metric": "useful_ready_gt", "baseline": useful + staged, "within_min": 40}, {"pathway": deficit}, st))
    # (h) agents idle although valuable work exists
    idle_ticks = int(st.get("idle_ticks", 0))
    if free > 0 and useful > 0 and live < int(cfg["idle_floor"]) and idle_ticks + 1 >= int(cfg["idle_ticks"]):
        add(_mk("idle_with_work", "idle_with_work", f"live {live}/{cap.get('cap')} with {useful} useful eligible for "
                f"{idle_ticks + 1} ticks; dispatcher last pass {cap.get('dispatcher_age_min')} min ago", "", 9.0,
                {"metric": "live_ge", "target": min(int(cfg["idle_floor"]), int(cap.get("cap", 8))), "within_min": 25},
                {"dispatcher_age_min": cap.get("dispatcher_age_min"), "dispatch_on": cap.get("dispatch_on")}, st))
    # (b) agents stop completing handoffs
    for agent, a in sorted((obs.get("agents") or {}).items()):
        if a.get("batches_24h", 0) and a.get("unanswered", 0) >= 2 and a.get("hours_since_completion", 0) >= cfg["handoff_unanswered_h"]:
            add(_mk("handoff_stall", f"handoff_stall:{agent}",
                    f"{agent}: {a['unanswered']} of {a['batches_24h']} batches in 24 h unanswered, last completion "
                    f"{a['hours_since_completion']} h ago", "jobs", 7.0 * w("jobs"),
                    {"metric": "agent_progress", "agent": agent, "within_min": 120, "baseline_h": a.get("hours_since_completion")},
                    {"agent": agent, "batches": a.get("unanswered_ids")}, st,
                    escalate={"urgent": False, "question": f"{agent.title()} has not completed an application handoff in "
                              f"{a['hours_since_completion']:.0f} h ({a['unanswered']} batches unanswered). Is {agent.title()} running?"}))
    # (c) a discovery strategy produces low-fit results, or is exhausted
    retired = st.get("retired") or {}
    for sid, d in sorted((obs.get("discovery") or {}).items()):
        if sid in retired and float(retired[sid].get("until_epoch") or 0) > now:
            continue
        if d.get("low_fit") or d.get("exhausted"):
            why = (f"fit {d.get('fit_7d')} on {d['staged_7d'] + d['rejected_7d']} candidates in 7 d" if d.get("low_fit")
                   else f"{d['runs_24h']} runs, {d['fetched_24h']} fetched, 0 new in 24 h")
            add(_mk("low_fit_strategy", f"low_fit:{sid}", f"{sid}: {why}", d.get("pathway", "explore"), 4.0,
                    {"metric": "strategy_quiet", "strategy": sid, "within_min": 180}, {"strategy": sid, "why": why}, st))
    # (d) a model reaches its quota
    for model, s in sorted((obs.get("quotas") or {}).items()):
        if s.get("held"):
            add(_mk("quota_hit", f"quota:{model}", f"{model} held: {s.get('why')}", "", 6.0,
                    {"metric": "quota_rerouted", "model": model, "within_min": 30}, {"model": model}, st))
    # (e) product work finishes
    for key, p in sorted((obs.get("products") or {}).items()):
        if p.get("done") and float((st.get("followon") or {}).get(key, 0)) < now - 72 * 3600 and not no_stage:
            add(_mk("product_done", f"product_done:{key}", f"{key}: no open tickets, {p['passed_24h']} verified in 24 h; "
                    f"usage {'measured' if p.get('measured') else 'NOT measured'}",
                    "distribution" if p.get("measured") else "products", 5.0 * w("distribution"),
                    {"metric": "staged_slug", "slug": f"-{key}-", "prefix": "oploop-", "within_min": 30},
                    {"product": key, "measured": p.get("measured")}, st))
    # (f) a high-value opportunity appears
    seen = set(st.get("hv_seen") or [])
    for it in obs.get("high_value") or []:
        if it["id"] in seen:
            continue
        pw = it.get("pathway") or "partnerships"
        add(_mk("high_value", f"hv:{it['id']}", (f"high-value {it.get('kind')}: {it.get('name')} {it.get('stage', '')} "
                                                 f"{it.get('next_action', '')}").strip(), pw, 20.0 * w(pw),
                {"metric": "hv_moving", "item": it, "within_min": 60}, {"item": it}, st,
                escalate={"urgent": True, "question": f"High-value {pw} opportunity {it.get('name')} ({it.get('stage', '')}) "
                          f"needs your decision: {it.get('next_action', '')}"} if it.get("needs_rodney") else None))
    # t1466u workstream underperforming on evidence: change approach instead of repeating it
    for name, v in sorted(ws_verdicts(obs, cfg).items()):
        if v["verdict"] == "less":
            c = v["counts_7d"]
            add(_mk("workstream_underperform", f"ws:{name}", f"workstream {name}: {v['why']}", v["pathway"] or "explore", 4.5,
                    {"metric": "ws_progress", "ws": name, "baseline": c["responses"] + c["qualified"] + c["progress"],
                     "within_min": 1440}, {"ws": name, "why": v["why"], "learned": v.get("learned", "")}, st))
    # t1484u opportunity multiplication: qualified parents not yet multiplied, best value first
    day = now_et(now).strftime("%Y%m%d")
    daily = (st.get("daily") or {}).get(day) or {}
    assets_list = None
    if not no_stage:
        done_p = set(st.get("multiplied") or [])
        todo = [p for p in obs.get("parents") or [] if p["id"] not in done_p]
        if todo and int(daily.get("multiply", 0)) < int(cfg["multiply_daily_max"]):
            assets_list = assets_list or []
            todo.sort(key=lambda p: -value_score(p)["score"])
            pick = todo[: int(cfg["multiply_parents_per_ticket"])]
            add(_mk("multiply", "multiply", f"{len(todo)} qualified opportunities not yet multiplied; next: "
                    + ", ".join(p["name"][:40] for p in pick), "explore", 5.5,
                    {"metric": "staged_slug", "slug": "-multiply-", "prefix": "oploop-", "within_min": 30},
                    {"parents": pick}, st))
        # t1487u/t1488u problem-solving lanes run on idle capacity only (CPU headroom and free slots)
        if free > 0 and int(daily.get("lane", 0)) < int(cfg["lane_daily_max"]):
            lanes = [e for e in obs.get("experiments") or [] if e.get("lane") and e.get("status") in ("active", "expanding")]
            last = st.get("lane_last") or {}
            lanes.sort(key=lambda e: (0 if e.get("status") == "expanding" else 1, float(last.get(e["lane"], 0))))
            if lanes:
                e = lanes[0]
                add(_mk("problem_lane", f"lane:{e['lane']}", f"idle capacity ({free} free): run lane {e['id']}", "explore", 4.0,
                        {"metric": "staged_slug", "slug": f"-lane-{e['lane']}-", "prefix": "oploop-", "within_min": 30},
                        {"lane": e["lane"]}, st))
        for e in obs.get("experiments") or []:
            nx = e.get("next")
            if nx in ("expand", "tune", "replace") and int(daily.get("exp", 0)) < int(cfg["exp_daily_max"]):
                add(_mk(f"experiment_{nx}", f"exp:{e['id']}", f"experiment {e['id']} -> {nx}: {json.dumps(e.get('metrics'))[:200]}",
                        "explore", 3.5, {"metric": "exp_status", "exp": e["id"], "within_min": 30}, {"exp": e["id"]}, st))
        unused = [a for a in (obs.get("assets") or {}).get("assets") or [] if a.get("unused")]
        if unused and st.get("asset_review_day") != day:
            add(_mk("asset_review", "asset_review", f"{len(unused)} existing assets have no matching opportunity; review "
                    f"{unused[0]['id']} for reuse", "explore", 3.0,
                    {"metric": "staged_slug", "slug": "-asset-reuse-", "prefix": "oploop-", "within_min": 30},
                    {"asset": unused[0]["id"]}, st))
    # t1484u human handoff: an opportunity that needs Rodney gets a packet (a stage, not a failure)
    hd = st.get("handoffs") or {}
    for c in obs.get("lineage") or []:
        k = _norm(f"child-{c.get('child_id')}")[:60]
        if c.get("status") == "accepted" and c.get("needs_rodney") and k not in hd:
            add(_mk("handoff", f"handoff:{k}", f"{c.get('name')} needs Rodney: {c.get('next_action')}", c.get("ws") or "",
                    6.0, {"metric": "handoff_ready", "key": k, "within_min": 15}, {"key": k, "child": c}, st))
    for r in obs.get("lane_handoffs") or []:
        k = _norm(f"lane-{r.get('lane')}-{r.get('problem')}")[:60]
        if k not in hd:
            add(_mk("handoff", f"handoff:{k}", f"{r.get('lane')}: public step ready for {str(r.get('problem'))[:80]}",
                    "explore", 5.0, {"metric": "handoff_ready", "key": k, "within_min": 15}, {"key": k, "lane_row": r}, st))
    # t1900u: a lane holds fewer useful agent-hours than its capacity target: diagnose and resolve it
    bl = obs.get("backlog") or {}
    low = st.setdefault("lane_low", {})
    for agent, ln in sorted((bl.get("lanes") or {}).items()):
        tgt, have = float(ln.get("target_h") or 0), float(ln.get("useful_h") or 0)
        if tgt <= 0 or have >= float(cfg["lane_underutil_ratio"]) * tgt:
            low.pop(agent, None)
            continue
        low[agent] = int(low.get(agent, 0)) + 1
        dg = (bl.get("diagnosis") or {}).get(agent) or {}
        if low[agent] >= int(cfg["lane_underutil_ticks"]) and dg.get("actionable") and not no_stage:
            add(_mk("lane_underutilized", f"lane_under:{agent}",
                    f"{agent}: {have:.1f} useful agent-h < {float(cfg['lane_underutil_ratio']):.0%} of its {tgt:.1f} h "
                    f"capacity target ({ln.get('free')} free); cause {dg.get('cause')}: {dg.get('detail')}", "",
                    6.0 if int(ln.get("free") or 0) > 0 else 4.0,
                    {"metric": "lane_depth_up", "agent": agent, "baseline_h": have, "within_min": 60},
                    {"agent": agent, "diagnosis": dg}, st))
    # t1900u: each of the six work sources keeps open useful work; an empty source is refilled by its generator
    srcs = bl.get("sources") or {}
    last_src = st.get("source_refill_last") or {}
    # an empty queue is queue_exhausted's job; this keeps the mix of sources when useful work exists
    if srcs and int(bl.get("n_useful") or 0) > 0 and not no_stage:
        for s_ in SOURCES:
            if s_ == "experiments" and now - float(st.get("last_explore", 0)) < 6 * 3600:
                continue  # the explore budget's own cadence (explore_starved) governs new experiments
            if int((srcs.get(s_) or {}).get("n", 0)) == 0 and \
                    now - float(last_src.get(s_, 0)) > float(cfg["source_refill_every_h"]) * 3600:
                add(_mk("source_gap", f"source_gap:{s_}", f"no open useful work from source {s_}; refill through "
                        f"{SOURCE_REFILL[s_]}", "", 3.0, {"metric": "source_up", "source": s_, "baseline": 0,
                                                          "within_min": 120}, {"source": s_}, st))
    # template flood: low-yield filler occupying the ready queue (value, not task counts)
    tmpl = q.get("templates") or []
    if len(tmpl) > 2 * int(cfg["template_buffer"]):
        add(_mk("template_flood", "template_flood", f"{len(tmpl)} template tickets in ready (buffer {cfg['template_buffer']}); "
                f"{useful} useful", "", 3.0, {"metric": "templates_le", "target": int(cfg["template_buffer"]), "within_min": 15},
                {"count": len(tmpl)}, st))
    # explore budget starvation
    exp_share = float((mix.get("share") or {}).get("explore", 0.0))
    exp_open = sum((q.get("by") or {}).get("explore", {}).values()) + int((q.get("staged_by") or {}).get("explore", 0))
    if exp_share < 0.5 * float(cfg["explore_share"]) and exp_open == 0 and not no_stage \
            and now - float(st.get("last_explore", 0)) > 6 * 3600:
        add(_mk("explore_starved", "explore_starved", f"explore share {exp_share:.0%} of launches in {cfg['mix_window_h']} h "
                f"is under half of the {float(cfg['explore_share']):.0%} budget and no explore ticket is queued", "explore", 3.5,
                {"metric": "staged_slug", "slug": "oploop-explore-", "prefix": "oploop-", "within_min": 30}, {}, st))
    # Optional qualitative advisor runs only at deterministic trigger points. It can reorder
    # eligible candidates, while every action remains one already selected by existing rules.
    try:
        import ai_decide
        # Isolated regression queues must never borrow live credentials or spend API budget.
        if Path(q).resolve() != ai_decide.ROOT.resolve():
            return sorted(out, key=lambda d: -d["score"])
        # Discovery decline: only a measured low-fit signal with enough recent samples.
        for candidate in out:
            if candidate["detector"] == "low_fit_strategy":
                strategy = candidate.get("params", {}).get("strategy", "")
                measured = (obs.get("discovery") or {}).get(strategy) or {}
                runs = int(measured.get("runs_24h", 0) or 0)
                useful = int(measured.get("new_24h", 0) or 0)
                if runs >= int(ai_decide._config().get("discovery_window_k", 5)) and useful / max(1, runs) < float(ai_decide._config().get("discovery_min_rate", 0.2)):
                    advice = ai_decide.decide("discovery_decline", {"strategy": strategy, "runs": runs, "useful": useful,
                                    "existing_response": candidate["response"], "situation": candidate["situation"]})
                    if not advice.get("fallback") and advice["recommended_action"] == "retire_strategy" and "retire_strategy" in LADDERS[candidate["detector"]]:
                        candidate["response"] = "retire_strategy"
                        candidate["ai_decision_id"] = advice["decision_id"]
        # Prioritization: compare candidates only when two scores are genuinely close.
        ranked = sorted(out, key=lambda d: -d["score"])
        band = float(ai_decide._config().get("prioritization_band", 1.0))
        if len(ranked) >= 2 and ranked[0]["score"] - ranked[1]["score"] <= band:
            choice = ai_decide.decide("prioritization", {"items": [{"key": d["key"], "detector": d["detector"],
                    "score": d["score"], "pathway": d["pathway"], "situation": d["situation"]} for d in ranked[:5]],
                    "complexity_score": min(10, len(ranked))})
            if not choice.get("fallback") and choice.get("recommended_action") in ("keep_rule", "select_highest_value", "select_compounding"):
                if choice["recommended_action"] in ("select_highest_value", "select_compounding"):
                    ranked.sort(key=lambda d: (0 if d["pathway"] in ("jobs", "partnerships", "consulting") else 1, -d["score"]))
                return _bind_ai_decision_to_winner(ranked, choice["decision_id"])
        # Opportunity evaluation may only advance the already-approved stage action.
        for candidate in out:
            if candidate["detector"] == "high_value" and not (candidate.get("escalate") or {}).get("urgent"):
                advice = ai_decide.decide("opportunity_eval", {"opportunity": candidate["params"].get("item", {}),
                                "criteria": ["usefulness", "people helped", "ability to execute", "compounding", "revenue small bonus"]})
                if not advice.get("fallback") and advice["recommended_action"] == "defer_for_evidence":
                    candidate["score"] = min(candidate["score"], 0.0)
                    candidate["ai_decision_id"] = advice["decision_id"]
        # Repeated failure considers earlier responses for this detector after existing recovery.
        for candidate in out:
            if candidate["rung"] > 0:
                ladder = (st.get("ladder") or {}).get(candidate["key"]) or {}
                failures = int(ladder.get("fails", ladder.get("rung", 0)))
                exhausted = failures >= max(int(ai_decide._config().get("repeated_failure_n", 3)), len(LADDERS[candidate["detector"]]))
                if exhausted:
                    advice = ai_decide.decide("repeated_failure", {"key": candidate["key"], "detector": candidate["detector"],
                                    "failed_responses": failures, "current_response": candidate["response"],
                                    "complexity_score": failures})
                    choices = _ladder(st, candidate["detector"])
                    if not advice.get("fallback") and advice["recommended_action"] == "try_next_existing_response" and candidate["response"] in choices:
                        idx = choices.index(candidate["response"])
                        if idx + 1 < len(choices):
                            candidate["response"] = choices[idx + 1]
                            candidate["ai_decision_id"] = advice["decision_id"]
    except Exception:
        pass
    return sorted(out, key=lambda d: -d["score"])


def _bind_ai_decision_to_winner(ranked: list[dict], decision_id: str) -> list[dict]:
    """Carry the prioritization decision id into the chosen work's verification record."""
    if ranked and decision_id:
        ranked[0]["ai_decision_id"] = decision_id
    return ranked


def _deficit_pathway(obs: dict, st: dict, cfg: dict) -> str:
    alloc = compute_allocation(obs, st, cfg)
    actual = alloc.get("actual") or {}
    best, gap = "explore", -9.0
    for pw, t in alloc["targets"].items():
        g = float(t) - float(actual.get(pw, 0.0))
        if g > gap:
            best, gap = pw, g
    return best


# --------------------------------------------------------------------------- act
VERIFY_EVIDENCE = r'''#!/bin/bash
# operating-loop ticket: a real evidence file with the required fields (no local-only claims).
set -e
f="$(cd "$(dirname "$0")" && pwd)/evidence/__FILE__"
test -s "$f"
/usr/bin/python3 - "$f" <<'EOF'
import json, re, sys
p = sys.argv[1]
t = open(p, encoding="utf-8").read()
if p.endswith(".json"):
    d = json.loads(t)
    items = d if isinstance(d, list) else (d.get("items") or d.get("ideas") or [])
    assert len(items) >= __MIN__, "too few items"
    for i in items:
        assert re.search(r"https?://", json.dumps(i)), "each item needs a source URL"
else:
    for word in __MUST__:
        assert word.lower() in t.lower(), "missing " + word
print("ok")
EOF
'''


def _verify_script(file: str, min_items: int = 1, must=("evidence",)) -> str:
    return (VERIFY_EVIDENCE.replace("__FILE__", file).replace("__MIN__", str(int(min_items)))
            .replace("__MUST__", repr([str(m) for m in must])))


RULES = ("Rules: do not send, post, apply, purchase, sign or commit to anything; drafts only. Respect "
         "config/policy_rules.json (contact blackout windows, active-interview exclusions, never-contact list). "
         "Never produce interview prep, company briefs, STAR stories or prep docs (Rodney does not read them). Never reveal Rodney's address or phone. Public sources only, no logins. No em or en dashes.")


def _spec(slug, title, body, verify, estimate=20, value="", tier="", lane="headless"):
    return {"slug": slug, "title": title, "body": body, "verify": verify, "estimate": estimate, "value": value,
            "model_tier": tier, "lane": lane, "seed": "operating-loop"}


def _exists_slug(q: Path, slug: str) -> bool:
    for root in (q / "ready", q / "next-queue", q.parent):
        try:
            if any(root.glob(f"T-*-{slug}")):
                return True
        except OSError:
            continue
    return False


def _stage(q: Path, specs: list, dry: bool, log, obs: dict | None = None) -> list:
    specs = [s for s in specs if not _exists_slug(q, s["slug"])]  # never stage the same loop ticket twice
    kept = []
    for s in specs:  # t1900u pre-generation checks: preferences, prohibitions, open duplicates, dependencies
        why = pregen_check(q, s, obs if obs is not None else _STAGE_OBS.get("obs"))
        if why:
            _record_pregen(q, s, why, dry)
            continue
        kept.append(s)
    specs = kept
    if not specs:
        return []
    import overnight_topup
    staged = overnight_topup.stage_specs(q, [dict(s) for s in specs], want_minutes=10 ** 6, log=log, dry_run=dry,
                                         max_jobs=len(specs)) or []
    by = {s["slug"]: s for s in specs}
    for item in staged:
        folder = Path(str(item.get("folder") or ""))
        spec = by.get(item.get("slug")) or {}
        if dry or not folder.is_dir():
            continue
        try:
            (folder / "APPROVED").write_text(f"{APPROVAL}\nApproved at: {now_et().strftime('%Y-%m-%d %H:%M')}\n"
                                             f"Board row: {item.get('id')}\n", encoding="utf-8")
            if spec.get("value"):
                (folder / "VALUE").write_text(spec["value"] + "\n", encoding="utf-8")
            if spec.get("model_tier") == "high":
                (folder / "MODEL_TIER").write_text("high\n", encoding="utf-8")
            (folder / "OPLOOP").write_text(json.dumps({"seed": "operating-loop", "slug": spec.get("slug"),
                                                       "source": spec.get("source") or source_of(spec.get("slug", ""))})
                                           + "\n", encoding="utf-8")
        except OSError:
            pass
    return [str(i.get("folder")) for i in staged]


def _llm_ok(obs: dict, st: dict, cfg: dict) -> tuple:
    day = now_et(obs["now"]).strftime("%Y-%m-%d")
    used = int((st.get("llm") or {}).get(day, 0))
    if used >= int(cfg["llm_daily_max"]):
        return False, f"LLM budget used {used}/{cfg['llm_daily_max']} today"
    if ((obs.get("quotas") or {}).get("codex") or {}).get("held"):
        return False, "Codex held"
    return True, ""


def _llm_used(st: dict, obs: dict) -> None:
    day = now_et(obs["now"]).strftime("%Y-%m-%d")
    llm = st.setdefault("llm", {})
    llm[day] = int(llm.get(day, 0)) + 1
    cutoff = now_et(obs["now"] - 7 * 86400).strftime("%Y-%m-%d")
    for k in [k for k in llm if k < cutoff]:
        llm.pop(k, None)


def _run(cmd, runner=None, timeout=240, detach=False, log_path=None):
    if runner is not None:
        return runner(cmd)
    try:
        if detach:
            fh = open(log_path or os.devnull, "a")
            p = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
            return f"started pid {p.pid}"
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        tail = (p.stdout or p.stderr or "").strip().splitlines()
        return f"rc={p.returncode} {tail[-1][:200] if tail else ''}"
    except Exception as e:  # noqa: BLE001
        return f"error {type(e).__name__}: {e}"


def _staged_msg(got: list) -> str:
    return "staged " + (", ".join(Path(x).name for x in got) if got else "nothing (duplicate or gated)")


_STAGE_OBS: dict = {}


def act(q: Path, decisions: list, obs: dict, st: dict, cfg: dict, dry: bool = False, runner=None) -> list:
    q = Path(q)
    _STAGE_OBS["obs"] = obs  # pregen_check sees this tick's prohibitions and experiment results
    py = sys.executable or "/usr/bin/python3"
    alog = str(sd(q) / "actuators.log")
    done, budget = [], {"stage": int(cfg["stage_max_per_tick"])}
    if (obs.get("capacity") or {}).get("cpu_saturated"):  # CPU is the bottleneck: stage less, never add load blindly
        budget["stage"] = min(budget["stage"], int(cfg["cpu_stage_max"]))

    def logf(tid, ev, det):
        _log_event(q, ev, f"{tid} {det}")
    # bookkeeping (noting a prohibition) does not use one of the per-tick action slots
    _real = [d for d in decisions if d["response"] != "prohibit_reallocate"][: int(cfg["max_actions_per_tick"])]
    for d in [d for d in decisions if d["response"] == "prohibit_reallocate" or d in _real]:
        r, p = d["response"], d.get("params") or {}
        res, ok = "", True
        try:
            if dry:
                res = "dry-run"
            elif r == "prohibit_reallocate":
                pr = p.get("prohibition") or {}
                st.setdefault("prohibited_seen", {})[d["key"]] = obs["now"]
                res = (f"{pr.get('activity')} skipped until {pr.get('until') or 'cleared'}: matching tickets rank last, "
                       f"the loop stages none, and its pathways' target share is lowered and given to the others")
            elif r == "refill_existing":
                pw = p.get("pathway")
                parts = []
                if pw in ("jobs", "explore"):
                    parts.append("apply_stager " + _run([py, str(HERE / "apply_stager.py"), "--queue", str(q)], runner, 240))
                parts.append("econ_supply " + _run([py, str(HERE / "econ_supply.py"), "--queue", str(q), "--force",
                                                    "--fast-scouts"], runner, detach=True, log_path=alog))
                if pw in ("products", "distribution"):
                    parts.append("outcome_engine " + _run([py, str(HERE / "outcome_engine.py"), "followups", "--queue", str(q)], runner,
                                                          detach=True, log_path=alog))
                res = f"deficit pathway {pw}: " + "; ".join(parts)
            elif r == "lane_resolve":
                res, ok = _resolve_lane(q, p, obs, st, cfg, dry, runner, logf, budget)
            elif r == "source_refill":
                st.setdefault("source_refill_last", {})[p["source"]] = obs["now"]
                res, ok = _refill_source(q, p["source"], obs, st, cfg, dry, runner, logf, budget)
            elif r in ("multiply_stage", "lane_stage", "asset_stage", "exp_expand", "exp_tune", "exp_replace", "handoff_prepare"):
                res, ok = _act_growth(q, d, obs, st, cfg, dry, logf, budget)
            elif r == "ws_rebalance":
                res = (f"{p['ws']}: invest less ({p['why']}); its pathway share x{cfg['ws_less_factor']} in allocation.json and "
                       "state/workstreams/allocation.json until responses or qualified opportunities arrive")
            elif r == "ws_alternative":
                if budget["stage"] <= 0:
                    ok, res = False, "stage budget for this tick used"
                else:
                    ws = p["ws"]
                    slug = "oploop-explore-ws-" + re.sub(r"[^a-z0-9]+", "-", ws.lower()).strip("-")[:30] + "-alternative"
                    body = (f"Purpose: the {ws} workstream is underperforming on evidence ({p['why']}). Last learning: "
                            f"{p.get('learned') or 'none recorded'}. Read state/workstreams/{ws}.jsonl and "
                            "state/workstreams/allocation.json. Do NOT repeat the same approach. Propose two different "
                            "approaches (different buyer, channel or offer), each with public evidence of demand (https URLs), "
                            "pick one, and complete its first concrete internal step (research, draft, list), with outreach as "
                            "drafts only. Append a row to the workstream's jsonl ({\"ts\", \"kind\": \"learning\", \"note\"}). "
                            "Write evidence/alternative.json: {\"items\": [{\"approach\", \"evidence\", \"next_action\"}]}.\n" + RULES)
                    got = _stage(q, [_spec(slug, f"Workstream {ws}: alternative approach", body,
                                           _verify_script("alternative.json", min_items=1), 25, "B")], dry, logf)
                    budget["stage"] -= 1
                    res, ok = _staged_msg(got), bool(got)
            elif r == "explore_stage":
                if budget["stage"] <= 0:
                    ok, res = False, "stage budget for this tick used"
                else:
                    res, ok = _explore(q, obs, st, cfg, dry, logf, hint=p.get("pathway"))
                    budget["stage"] -= 1
            elif r == "investigate":
                okllm, why = _llm_ok(obs, st, cfg)
                if not okllm:
                    ok, res = False, f"investigation deferred: {why}"
                else:
                    slug = "oploop-explore-investigate-" + re.sub(r"[^a-z0-9]+", "-", d["key"].lower()).strip("-")[:40]
                    body = (f"Purpose: the operating loop's deterministic responses did not resolve this situation.\n"
                            f"Situation: {d['situation']}\nTried: {', '.join(LADDERS[d['detector']][:d['rung']]) or 'none'}\n"
                            "Investigate from the Mini's own records (events.log, dispatch/*.tsv, state/operating-loop/, "
                            "tools/postmortem.sh search). Write evidence/diagnosis.md with sections Evidence, Root cause, "
                            "Fix (a code change plus a test, through tools/safe_change.sh), Next check.\nmodel_tier: high\n" + RULES)
                    got = _stage(q, [_spec(slug, f"Operating loop investigation: {d['detector']}", body,
                                           _verify_script("diagnosis.md", must=("root cause", "fix")), 30, "B", "high")],
                                 dry, logf)
                    if got:
                        _llm_used(st, obs)
                    res, ok = _staged_msg(got), bool(got)
            elif r == "confirm_nudge":
                agent = p["agent"]
                nudged = set((_jload(q / "state" / "stall-detector.json", {}) or {}).get("nudged") or [])
                batches = [b for b in (p.get("batches") or []) if b]
                missing = [b for b in batches if b not in nudged]
                res = (f"{agent}: stall_detector nudged {len(batches) - len(missing)} of {len(batches)} unanswered batches "
                       f"(one nudge per batch; it runs every 5 min); channel stays open, never paused")
            elif r == "reallocate_from_agent":
                agent = p["agent"]
                st.setdefault("degraded_agents", {})[agent] = {"since": obs["now"], "why": d["situation"]}
                res = (f"{agent} marked unresponsive for allocation: jobs target x0.75 while it stays silent (channel "
                       f"NOT paused, batches still go out); freed Mini capacity goes to measured-value pathways")
            elif r in ("escalate_agent", "escalate_hv"):
                res, ok = _escalate(q, d, obs, urgent=bool((d.get("escalate") or {}).get("urgent")))
            elif r == "retire_strategy":
                sid = p["strategy"]
                st.setdefault("retired", {})[sid] = {"since": obs["now"], "until_epoch": obs["now"] + float(cfg["retire_hours"]) * 3600,
                                                     "why": p.get("why"), "pathway": d.get("pathway")}
                res = f"{sid} retired for {cfg['retire_hours']} h (opportunity_engine.pick_arms skips its arms)"
                if budget["stage"] > 0 and now_et(obs["now"]).strftime("%Y%m%d") != st.get("retire_explore_day"):
                    r2, _ok2 = _explore(q, obs, st, cfg, dry, logf, hint=d.get("pathway"))
                    budget["stage"] -= 1
                    st["retire_explore_day"] = now_et(obs["now"]).strftime("%Y%m%d")
                    res += f"; replacement exploration: {r2}"
            elif r == "quota_reroute":
                model = p["model"]
                parts = [f"{model} held: Codex-lane specs are not staged while held (overnight_topup) and dispatch "
                         f"reroutes held-lane tickets"]
                if model == "codex":
                    parts.append("apply_stager " + _run([py, str(HERE / "apply_stager.py"), "--queue", str(q)], runner, 240))
                    parts.append("econ_supply " + _run([py, str(HERE / "econ_supply.py"), "--queue", str(q), "--force"],
                                                       runner, detach=True, log_path=alog))
                st.setdefault("quota_since", {}).setdefault(model, obs["now"])
                res = "; ".join(parts)
            elif r == "product_followon":
                key = p["product"]
                if p.get("measured"):
                    slug = f"oploop-distribution-{key}-next-channel"
                    body = (f"Purpose: {key} product work just finished; turn it into users. Pick the single best next "
                            f"distribution channel for {key} from dispatch/funnel-weights.json channel outcomes and "
                            "distribution-log.tsv (channels with measured outcomes first, skip channels at 0 outcomes). "
                            "Prepare the submission or post as a DRAFT only: public posts need Rodney's approval and contact "
                            "blackouts in config/policy_rules.json apply. Write evidence/followon.md with the channel, the "
                            "evidence of fit (https URL), the draft and the expected outcome.\n" + RULES)
                else:
                    slug = f"oploop-products-{key}-usage-measurement"
                    body = (f"Purpose: {key} product work just finished but usage is not measured, so the loop cannot value "
                            "it. Add privacy-respecting usage measurement (installs or weekly actives) with the product's "
                            "existing stack, as a PR in the 5-part format (tools/pr_body_check.py). Never merge Safe, SafeAPI "
                            "or phantom-audio-lab PRs. Write evidence/followon.md with the PR URL and how the number is read.\n" + RULES)
                got = _stage(q, [_spec(slug, f"Operating loop follow-on: {key}", body,
                                       _verify_script("followon.md", must=("http",)), 30, "B")], dry, logf)
                st.setdefault("followon", {})[key] = obs["now"]
                res = _staged_msg(got)
            elif r == "hv_advance":
                it = p["item"]
                st.setdefault("hv_seen", []).append(it["id"])
                st["hv_seen"] = st["hv_seen"][-500:]
                if it.get("kind") == "ticket":
                    st.setdefault("folder_bias", {})[it["name"]] = -1.0
                    res = f"{it['name']} pinned to the front of its class (VALUE A plus folder bias -1.0)"
                else:
                    pw = it.get("pathway") or "partnerships"
                    slug = f"oploop-{pw}-advance-" + re.sub(r"[^a-z0-9]+", "-", str(it["id"]).lower()).strip("-")[:30]
                    body = (f"Purpose: a high-value opportunity appeared and must move to its next stage now.\n"
                            f"Item: {json.dumps(it)}\nPrepare the next step: a reply draft in Rodney's voice "
                            "(style/rodney-voice.md), a proposal outline, or meeting options per the meeting lead-time rule. "
                            "Do not send: sends go through the send queue and tools/policy.py. Anything binding (price, terms, "
                            "dates) goes to tools/needs_rodney_guard.py. Write evidence/advance.md with the source thread "
                            "(https URL), the drafted next step and who must act.\n" + RULES)
                    got = _stage(q, [_spec(slug, f"Advance high-value opportunity {it.get('name', '')}", body,
                                           _verify_script("advance.md", must=("http",)), 20, "A")], dry, logf)
                    for g in got:
                        st.setdefault("folder_bias", {})[Path(g).name] = -1.0
                    res = _staged_msg(got) + " at VALUE A"
                if d.get("escalate"):
                    r2, _ = _escalate(q, d, obs, urgent=True)
                    res += "; " + r2
            elif r == "idle_diagnose":
                res = "idle_cause " + _run([py, str(HERE / "idle_cause.py"), "--queue", str(q), "--act", "--force"], runner, 420)
            elif r == "kick_dispatcher":
                age = p.get("dispatcher_age_min")
                if not p.get("dispatch_on"):
                    ok, res = False, "DISPATCH_ON absent: the dispatcher is deliberately off; not overridden"
                elif age is not None and float(age) < 10:
                    res = f"dispatcher alive (last pass {float(age):.0f} min ago); idle_cause owns the remedy"
                else:
                    res = "kickstart " + _run(["/bin/launchctl", "kickstart", "-k",
                                               f"gui/{os.getuid()}/com.exampleowner.agentqueue.dispatcher"], runner, 30)
            elif r == "park_templates":
                res = _park_templates(q, obs, cfg, dry)
            else:
                ok, res = False, f"unknown response {r}"
        except Exception as e:  # noqa: BLE001
            ok, res = False, f"error {type(e).__name__}: {e}"[:300]
        done.append(dict(d, result=str(res)[:600], acted_ok=ok))
    return done


def _bump_daily(st: dict, now: float, k: str) -> None:
    day = now_et(now).strftime("%Y%m%d")
    dd = st.setdefault("daily", {})
    for old in [x for x in dd if x != day]:
        dd.pop(old, None)
    cur = dd.setdefault(day, {})
    cur[k] = int(cur.get(k, 0)) + 1


def _act_growth(q: Path, d: dict, obs: dict, st: dict, cfg: dict, dry: bool, logf, budget: dict) -> tuple:
    """t1484u/t1486u/t1487u/t1488u responses: multiply, lanes, asset reuse, experiments, handoffs."""
    r, p, now = d["response"], d.get("params") or {}, float(obs["now"])
    day = now_et(now).strftime("%Y%m%d")
    assets = load_assets(q)
    asset_line = ", ".join(f"{a['id']} ({a.get('kind')})" for a in assets[:20]) or "see config/assets.json"
    if r == "handoff_prepare":
        k = p["key"]
        c, lr = p.get("child") or {}, p.get("lane_row") or {}
        if c:
            res, ok = handoff_packet(q, k, f"{c.get('name')} (from {c.get('parent_name') or c.get('parent')})",
                                     f"Adjacent opportunity revealed by {c.get('parent_name') or c.get('parent')}: {c.get('why')}",
                                     f"usefulness {c.get('value', {}).get('usefulness')}, reach {c.get('value', {}).get('reach')}, "
                                     f"ability {c.get('value', {}).get('ability')}, compounding {c.get('value', {}).get('compounding')}",
                                     c.get("next_action") or "", [c.get("evidence_url") or ""], st, now, dry=dry)
        else:
            res, ok = handoff_packet(q, k, f"Public step ready: {str(lr.get('problem'))[:90]}",
                                     f"Lane {lr.get('lane')}; evidence {lr.get('evidence_url')}; existing solution check: "
                                     f"{lr.get('existing_solution')}", f"affected: {lr.get('affected')}; reusable: {lr.get('reusable')}",
                                     f"Approve the staged public action (PR, issue comment or reply): {lr.get('intervention')}",
                                     [str(lr.get("evidence_url") or ""), str(lr.get("delivery") or "draft in the lane ticket evidence/delivery/")],
                                     st, now, dry=dry)
        return res, ok
    if budget["stage"] <= 0:
        return "stage budget for this tick used (CPU guard or per-tick cap)", False
    budget["stage"] -= 1
    if r == "multiply_stage":
        par = p.get("parents") or []
        n = int(((st.get("daily") or {}).get(day) or {}).get("multiply", 0)) + 1
        slug = f"oploop-explore-multiply-{day}-{n}"
        kinds = "; ".join(f"{x['id']} ({x['kind']}) -> {', '.join(CHILD_KINDS.get(x['kind'], []))}" for x in par)
        body = ("Purpose: opportunity multiplication (Rodney t1484u). Each parent below is a QUALIFIED opportunity. Find "
                "the adjacent opportunities it naturally reveals: a job reveals consulting demand at that company or similar "
                "companies (consulting_demand) and look-alike employers (lookalike_employer); a buyer reveals look-alike buyers "
                "(lookalike_buyer); a product user reveals a distribution channel (distribution_channel); a relationship "
                "reveals relevant introductions (introduction).\n"
                f"Parents and allowed child kinds: {kinds}\nParent details: {json.dumps(par, default=str)[:3000]}\n"
                "Rules: every child needs its OWN concrete https evidence (posting, page, thread), a why and an exact next "
                "action; no speculative children. Skip anything already in the Jobs Sheet, sent-ledger.tsv, send-queue.tsv, "
                "TASKS.tsv or state/workstreams/*.jsonl. Prefer children that reuse existing assets: " + asset_line + ". "
                "Score each 1 to 5: usefulness (of the problem solved), reach (people who benefit), ability (can we deliver "
                "with existing capabilities), compounding. Never buying or acquiring businesses. Set needs_rodney true only "
                "when the next step genuinely needs Rodney (a call he is on, his approval, his relationship).\n"
                "Write evidence/children.json {\"items\": [{\"parent_id\", \"kind\", \"name\", \"evidence_url\", \"why\", "
                "\"next_action\", \"assets\", \"usefulness\", \"reach\", \"ability\", \"compounding\", \"needs_rodney\"}]}; "
                "the operating loop dedupes and records lineage.\n" + RULES)
        got = _stage(q, [_spec(slug, "Opportunity multiplication", body, _verify_script("children.json", min_items=1), 25, "B")],
                     dry, logf)
        if got:
            _bump_daily(st, now, "multiply")
            st.setdefault("multiplied", []).extend(x["id"] for x in par)
            st["multiplied"] = st["multiplied"][-1000:]
        return _staged_msg(got), bool(got)
    if r == "lane_stage":
        ln = next((x for x in PROBLEM_LANES if x["id"] == p["lane"]), None)
        if not ln:
            return f"unknown lane {p['lane']}", False
        slug = f"oploop-explore-lane-{ln['id']}-{day}"
        got = _stage(q, [_spec(slug, f"Problem solving: {ln['name']}", _lane_body(ln),
                               _verify_script(ln.get("verify_file", "problems.json"), min_items=ln.get("min_items", 2)),
                               30, "B")], dry, logf)
        st.setdefault("lane_last", {})[ln["id"]] = now
        if got:
            _bump_daily(st, now, "lane")
        return _staged_msg(got), bool(got)
    if r == "asset_stage":
        a = p["asset"]
        st["asset_review_day"] = day
        slug = f"oploop-explore-asset-reuse-{_norm(a)[:30]}-{day}"
        body = (f"Purpose: asset leverage (Rodney t1484u). Existing asset '{a}' (config/assets.json) has no matching open "
                "opportunity. Find up to 3 concrete, evidenced ways to reuse it to solve real problems for people or "
                "organizations (an improvement others asked for, an integration, a contribution, a reuse in another product, "
                "consulting demand that needs exactly this). Each needs an https URL showing the need. Judge usefulness, "
                "reach, ability and compounding (1 to 5). No new startups by default, never business acquisitions. "
                "Write evidence/reuse.json {\"items\": [{\"asset\", \"problem\", \"evidence\", \"smallest_intervention\", "
                "\"usefulness\", \"reach\", \"ability\", \"compounding\"}]}.\n" + RULES)
        got = _stage(q, [_spec(slug, f"Asset reuse: {a}", body, _verify_script("reuse.json", min_items=1), 20, "B")], dry, logf)
        return _staged_msg(got), bool(got)
    # experiments
    exps = obs.get("experiments") or []
    e = next((x for x in exps if x["id"] == p["exp"]), None)
    if e is None:
        return f"experiment {p['exp']} not found", False
    e["acted_at"] = now
    _bump_daily(st, now, "exp")
    if r in ("exp_expand", "exp_tune"):
        word = "expand" if r == "exp_expand" else "tune"
        e["last_" + word] = now
        if r == "exp_expand":
            e["status"] = "expanding"
        _record_experiment_lesson(q, e, "succeeded" if word == "expand" else "failed",
                                  "worked: expanded the same source or channel" if word == "expand"
                                  else "underperformed: tuned to one different variant")
        if e.get("lane"):
            return f"{e['id']} {word}: lane {e['lane']} now runs first among lanes", True
        slug = f"oploop-explore-exp-{_norm(e['id'])[:30]}-{word}-{day}"
        body = (f"Purpose: continuous experimentation (Rodney t1484u). Experiment {e['id']}: {e.get('hypothesis')}\n"
                f"Method so far: {e.get('method')}\nMetrics (7 d): {json.dumps(e.get('metrics'))}\n"
                + ("It is working: do MORE of exactly what produced the actionable results (same channel or source, "
                   "next slice), and record what made it work." if word == "expand" else
                   "It is underperforming but is a protected channel (job applications are never cut): "
                   "design ONE variant (different source slice, copy, timing or targeting), not a pause.")
                + " Write evidence/experiment.json {\"items\": [{\"change\", \"evidence\", \"expected_effect\"}]}.\n" + RULES)
        got = _stage(q, [_spec(slug, f"Experiment {word}: {e['id']}", body, _verify_script("experiment.json", min_items=1), 20, "B")],
                     dry, logf)
        return _staged_msg(got), bool(got)
    # replace: retire the loser and start the next untried candidate as a new experiment
    e["status"], e["retired"], e["retired_why"] = "retired", stamp(now), json.dumps(e.get("metrics"))[:200]
    _record_experiment_lesson(q, e, "failed", "failed: retired and replaced by the next untried approach")
    used = {x.get("candidate") for x in exps}
    cands = [c for c in list(st.get("explore_ideas") or []) + list(cfg.get("explore_candidates") or [])
             if c.get("slug") not in used and not is_business_acquisition(c.get("slug", "") + " " + c.get("idea", ""))]
    cands.sort(key=lambda c: -value_score(c, assets)["score"])
    if not cands:
        return f"{e['id']} retired; no untried candidate left (ideation runs through explore_stage)", True
    c = cands[0]
    exps.append({"id": f"EXP-{_norm(c['slug']).upper()[:30]}", "candidate": c["slug"], "status": "active", "started": now,
                 "started_when": stamp(now), "source": {"type": "slug", "pattern": rf"(^|-){re.escape(c['slug'])}(-|$)"},
                 "hypothesis": c.get("idea", ""), "method": "exploration ticket, then the cheapest real test",
                 "replaces": e["id"]})
    res, ok = _explore(q, obs, st, cfg, dry, logf, hint=c.get("pathway"))
    return f"{e['id']} retired ({e['retired_why'][:80]}); replacement EXP-{_norm(c['slug']).upper()[:30]} started: {res}", ok


def _explore(q: Path, obs: dict, st: dict, cfg: dict, dry: bool, logf, hint=None) -> tuple:
    tried = set(st.get("explore_tried") or [])
    cands = list(st.get("explore_ideas") or []) + list(cfg.get("explore_candidates") or [])
    blocked = set()
    for p in obs.get("prohibitions") or []:
        if p.get("activity") in ("all", "staging"):
            blocked |= set(p.get("pathways") or [])
    fresh = [c for c in cands if c.get("slug") not in tried and c.get("pathway") not in blocked
             and not is_business_acquisition(c.get("slug", "") + " " + c.get("idea", ""))]
    _as = load_assets(q)
    fresh.sort(key=lambda c: -value_score(c, _as)["score"])
    pick = next((c for c in fresh if c.get("pathway") == hint), None) or (fresh[0] if fresh else None)
    st["last_explore"] = obs["now"]
    if pick is None:
        okllm, why = _llm_ok(obs, st, cfg)
        if not okllm:
            return f"no untried exploration idea and LLM ideation deferred ({why})", False
        slug = "oploop-explore-ideas-" + now_et(obs["now"]).strftime("%Y%m%d")
        body = ("Purpose: the operating loop's exploration list is used up. Propose 5 genuinely new economic pathways for "
                "Rodney (senior iOS and AI engineer with shipped products) that are NOT already in "
                "state/operating-loop/state.json explore_tried, funnels/opportunity-yield.tsv strategies or "
                "dispatch/funnel-weights.json. For each: slug, pathway (jobs|consulting|products|partnerships|distribution), "
                "idea, an https evidence URL that buyers or employers exist, the cheapest 1-day test, expected value. "
                "Write evidence/ideas.json as a list.\n" + RULES)
        got = _stage(q, [_spec(slug, "Operating loop: new pathway ideas", body, _verify_script("ideas.json", min_items=3), 25, "B")],
                     dry, logf)
        if got:
            _llm_used(st, obs)
        return "LLM ideation " + _staged_msg(got), bool(got)
    st.setdefault("explore_tried", []).append(pick["slug"])
    slug = f"oploop-explore-{pick['slug']}"[:70]
    body = (f"Purpose: the exploration budget (about 20% of capacity) tests a genuinely new pathway.\n"
            f"Pathway: {pick.get('pathway')}\nIdea: {pick.get('idea')}\nDo: find at least 3 concrete, current, public examples "
            "that the demand is real (posting, program page, marketplace listing, comparable sale) with https URLs; estimate "
            "value and effort; design the cheapest test the Mini can run without logins, payments or sends; give go or no-go "
            "with the reason. Write evidence/explore.json as {\"items\": [{\"url\", \"what\", \"value_estimate\"}], \"test\": ..., "
            "\"verdict\": ...}.\n" + RULES)
    got = _stage(q, [_spec(slug, f"Explore: {pick['slug']}", body, _verify_script("explore.json", min_items=3), 25, "B")],
                 dry, logf)
    return _staged_msg(got), bool(got)


def _park_templates(q: Path, obs: dict, cfg: dict, dry: bool) -> str:
    tmpl = sorted((obs.get("queue") or {}).get("templates") or [], key=lambda t: -float(t.get("mtime") or 0))
    # Reserve one slot per useful non-template ready task. The previous cap kept 12 templates
    # plus a newly staged useful refill, violating the total ready-folder buffer.
    queue = obs.get("queue") or {}
    buf = max(0, int(cfg["template_buffer"]) - int(queue.get("useful", 0)))
    fams = {}
    for t in tmpl:  # newest first; keep at most ceil(buf / families) per family and buf overall
        fams.setdefault(t["family"], []).append(t)
    per = max(1, -(-buf // max(1, len(fams))))
    keep, park = [], []
    for items in fams.values():
        keep += items[:per]
        park += items[per:]
    keep.sort(key=lambda t: -float(t.get("mtime") or 0))
    park += keep[buf:]
    if dry:
        return f"would park {len(park)} of {len(tmpl)} templates"
    pdir = q / "parked"
    pdir.mkdir(exist_ok=True)
    n = 0
    for t in park:
        src, dst = q / "ready" / t["name"], pdir / t["name"]
        if not src.is_dir() or dst.exists():
            continue
        try:
            (src / "PARKED.md").write_text(
                f"{stamp()}\nParked by operating_loop template_flood: low-yield template beyond the {buf}-ticket buffer "
                f"while {(obs.get('queue') or {}).get('useful', 0)} higher-value tickets wait. Restore: move it back to ready/.\n",
                encoding="utf-8")
            shutil.move(str(src), str(dst))
            n += 1
        except OSError:
            continue
    return f"parked {n} of {len(tmpl)} template tickets in parked/ (kept {len(tmpl) - n}; reversible)"


def _in_window(now: float, windows: list) -> bool:
    hm = now_et(now).strftime("%H:%M")
    for w in windows:
        a, _, b = w.partition("-")
        if a <= hm <= b:
            return True
    return False


def _escalate(q: Path, d: dict, obs: dict, urgent: bool) -> tuple:
    esc = d.get("escalate") or {}
    if not esc.get("question"):
        return "no escalation needed", True
    item = {"ts": obs["now"], "key": d["key"], "question": esc["question"], "context": d["situation"], "urgent": urgent}
    if urgent:
        return _flush_one(q, item), True
    _append_jsonl(sd(q) / "escalations-pending.jsonl", item)
    return "queued for the next 8:30 PM / 5:00 AM report (needs_rodney_guard decides if it is a real ask)", True


def _flush_one(q: Path, item: dict) -> str:
    try:
        import needs_rodney_guard as g
        r = g.append_ask(item["question"], context=item.get("context", ""), task="operating-loop", agent="operating-loop",
                         queue=Path(q))
        return f"needs_rodney_guard: {json.dumps(r, default=str)[:200]}"
    except Exception as e:  # noqa: BLE001
        return f"needs_rodney_guard error {type(e).__name__}: {e}"[:200]


def flush_escalations(q: Path, now: float, cfg: dict, force: bool = False) -> list:
    path = sd(q) / "escalations-pending.jsonl"
    if not path.exists() or not (force or _in_window(now, cfg["report_windows"])):
        return []
    items, seen = [], set()
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            it = json.loads(line)
        except ValueError:
            continue
        if it.get("key") in seen:
            continue
        seen.add(it.get("key"))
        items.append(it)
    out = [_flush_one(q, it) for it in items]
    path.rename(path.with_name(f"escalations-flushed-{int(now)}.jsonl"))
    return out


# --------------------------------------------------------------------------- verify
def _metric(obs: dict, v: dict, since: float, st: dict) -> bool:
    m = v.get("metric")
    q, cap = obs.get("queue") or {}, obs.get("capacity") or {}
    rows = (obs.get("mix") or {}).get("rows") or []
    if m == "useful_ready_gt":
        return int(q.get("useful", 0)) + int(q.get("staged", 0)) > int(v.get("baseline", 0))
    if m == "live_ge":
        return int(cap.get("live", 0)) >= int(v.get("target", 1))
    if m == "agent_progress":
        a = (obs.get("agents") or {}).get(v.get("agent"), {})
        progressed = float(a.get("hours_since_completion", 999)) < float(v.get("baseline_h", 999))
        rerouted = v.get("agent") in (st.get("degraded_agents") or {}) and int(cap.get("live", 0)) >= 1
        return progressed or rerouted
    if m == "strategy_quiet":
        d = (obs.get("discovery") or {}).get(v.get("strategy"), {})
        return float(d.get("last_run") or 0) < since + 60
    if m == "quota_rerouted":
        qs = (obs.get("quotas") or {}).get(v.get("model")) or {}
        if not qs.get("held"):
            return True
        return int(cap.get("live", 0)) >= 1 or int(q.get("staged", 0)) > 0
    if m == "staged_slug":
        launched = [r["name"] for r in rows if r.get("t", 0) >= since - 60]
        return any(v.get("slug", "") in n.lower() and v.get("prefix", "") in n.lower() for n in (q.get("names") or []) + launched)
    if m == "hv_moving":
        it = v.get("item") or {}
        names = (q.get("names") or []) + [r["name"] for r in rows]
        if it.get("kind") == "ticket":
            return any(r["name"] == it.get("name") for r in rows) or it.get("name") in (q.get("names") or [])
        key = re.sub(r"[^a-z0-9]+", "-", str(it.get("id", "")).lower()).strip("-")[:30]
        return any(f"advance-{key}" in n.lower() for n in names)
    if m == "handoff_ready":
        return v.get("key") in (st.get("handoffs") or {})
    if m == "exp_status":
        return any(e["id"] == v.get("exp") and (e.get("acted_at") or 0) >= since - 1 for e in obs.get("experiments") or [])
    if m == "ws_progress":
        c = ((obs.get("workstreams") or {}).get(v.get("ws")) or {}).get("7d") or {}
        return float(c.get("responses", 0)) + float(c.get("qualified", 0)) + float(c.get("progress", 0)) > float(v.get("baseline", 0))
    if m == "lane_depth_up":
        ln = ((obs.get("backlog") or {}).get("lanes") or {}).get(v.get("agent")) or {}
        return float(ln.get("useful_h") or 0) > float(v.get("baseline_h") or 0) + 0.05 or float(ln.get("ratio") or 0) >= 0.5
    if m == "source_up":
        srcs = (obs.get("backlog") or {}).get("sources") or {}
        return int((srcs.get(v.get("source")) or {}).get("n", 0)) > int(v.get("baseline", 0))
    if m == "templates_le":
        return len(q.get("templates") or []) <= int(v.get("target", 0))
    if m == "no_prohibited_launch":
        bad = [r for r in rows if r.get("t", 0) >= since and v.get("match") and re.search(v["match"], slug_of(r["name"]))]
        return not bad
    return False


def verify_pending(q: Path, obs: dict, st: dict) -> list:
    now = float(obs["now"])
    keep, results = [], []
    for d in st.get("pending") or []:
        v = d.get("verify") or {}
        since = float(d.get("acted_at", now))
        due = since + float(v.get("within_min", 30)) * 60
        try:
            ok = bool(d.get("acted_ok", True)) and _metric(obs, v, since, st)
        except Exception:  # noqa: BLE001
            ok = False
        if ok or now >= due:
            status = "verified" if ok else "failed"
            results.append(dict(d, status=status, verified_at=now))
            k = f"{d['detector']}|{d['response']}"
            s = st.setdefault("response_stats", {}).setdefault(k, {"n": 0, "ok": 0})
            s["n"] += 1
            s["ok"] += int(ok)
            lad = st.setdefault("ladder", {}).setdefault(d["key"], {"rung": 0, "fails": 0})
            if ok:
                lad.update({"rung": 0, "fails": 0, "verified_at": now})
            else:
                lad["rung"] = int(d.get("rung", 0)) + 1
                lad["fails"] = int(lad.get("fails", 0)) + 1
                if lad["rung"] >= len(LADDERS.get(d["detector"], [])):
                    lad["exhausted_at"] = now
        else:
            keep.append(d)
    st["pending"] = keep
    return results


# --------------------------------------------------------------------------- learn
def learn(q: Path, obs: dict, st: dict, cfg: dict) -> dict:
    now = float(obs["now"])
    hist_path = sd(q) / "history.jsonl"
    pts = (obs.get("value") or {}).get("points") or {}
    if pts and now - float(st.get("last_history", 0)) >= 3600:
        _append_jsonl(hist_path, {"t": now, "points": pts, "mm7d": (obs.get("outcomes") or {}).get("machine_min_7d", {})})
        st["last_history"] = now
    hist = []
    for line in _tail(hist_path, 400_000):
        try:
            hist.append(json.loads(line))
        except ValueError:
            pass
    base = next((h for h in hist if h["t"] >= now - 7 * 86400), None)
    mm = (obs.get("outcomes") or {}).get("machine_min_7d") or {}
    rates = {}
    for pw in PATHWAYS:
        cur = float(pts.get(pw, 0.0))
        delta = (cur - float((base or {}).get("points", {}).get(pw, cur))) if base else 0.0
        hours = float(mm.get(pw, 0.0)) / 60
        cum = cur / max(1.0, hours + 50.0)  # long-run value per machine hour (smoothed)
        rec = delta / max(1.0, hours)  # this week's value per machine hour
        rates[pw] = 0.5 * cum + 0.5 * rec + 0.05
    exploit = [pw for pw in PATHWAYS if pw != "explore"]
    mean = sum(rates[pw] for pw in exploit) / len(exploit)
    review = st.get("review_factor") or {}
    a = float(cfg["learn_alpha"])
    W = st.setdefault("weights", {pw: 1.0 for pw in PATHWAYS})
    if now - float(st.get("last_weights", 0)) >= 3600:
        for pw in PATHWAYS:
            if pw == "explore":
                W[pw] = 1.0
                continue
            target = (rates[pw] / mean if mean else 1.0) * float(review.get(pw, 1.0))
            W[pw] = round(min(float(cfg["weight_max"]), max(float(cfg["weight_min"]),
                                                            (1 - a) * float(W.get(pw, 1.0)) + a * target)), 3)
        st["last_weights"] = now
    st["rates"] = {k: round(v, 4) for k, v in rates.items()}
    _ingest_completed(q, st)
    return {"weights": dict(W), "rates": st["rates"]}


def _ingest_completed(q: Path, st: dict) -> None:
    """Close the loop on the loop's own LLM tickets: ideas feed the explore list, reviews nudge weights."""
    seen = set(st.get("ingested") or [])
    roots = [q.parent, q / "completed"]
    found = []
    for root in roots:
        for pat in ("T-*-oploop-explore-ideas-*", "T-*-oploop-explore-review-outcomes-*", "T-*-oploop-explore-multiply-*"):
            try:
                found += list(root.glob(pat))
            except OSError:
                pass
    for f in found:
        if f.name in seen or not (f / "RESULT.md").exists():
            continue
        seen.add(f.name)
        try:
            if "-multiply-" in f.name:
                data = json.loads((f / "evidence" / "children.json").read_text(encoding="utf-8"))
                ingest_children(q, data.get("items", []) if isinstance(data, dict) else data, f.name, load_config(q))
            elif "-ideas-" in f.name:
                ideas = json.loads((f / "evidence" / "ideas.json").read_text(encoding="utf-8"))
                for i in ideas if isinstance(ideas, list) else ideas.get("items", []):
                    if i.get("slug") and i.get("pathway") in PATHWAYS:
                        st.setdefault("explore_ideas", []).append(
                            {"slug": re.sub(r"[^a-z0-9-]+", "-", str(i["slug"]).lower())[:40], "pathway": i["pathway"],
                             "idea": str(i.get("idea", ""))[:300]})
            else:
                rv = json.loads((f / "evidence" / "review.json").read_text(encoding="utf-8"))
                for pw, fac in (rv.get("weight_adjustments") or {}).items():
                    if pw in PATHWAYS:
                        st.setdefault("review_factor", {})[pw] = min(1.25, max(0.75, float(fac)))
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    st["ingested"] = sorted(seen)[-400:]


def maybe_review(q: Path, obs: dict, st: dict, cfg: dict, dry: bool) -> str:
    day = now_et(obs["now"]).strftime("%Y%m%d")
    if st.get("last_review_day") == day or now_et(obs["now"]).hour < 4:
        return ""
    if any(p.get("activity") in ("all", "staging") for p in (obs.get("prohibitions") or [])):
        return "daily review deferred: queue paused or disk floor"
    okllm, why = _llm_ok(obs, st, cfg)
    if not okllm:
        return f"daily review deferred: {why}"
    slug = f"oploop-explore-review-outcomes-{day}"
    body = ("Purpose: daily outcome review for the autonomous operating loop. Read state/operating-loop/decisions.jsonl "
            "(last 24 h), state/operating-loop/state.json (weights, rates, response_stats), funnels/economic-pathways.json "
            "and dispatch/funnel-weights.json. Judge which pathways produced value-weighted outcomes (replies, interviews, "
            "commitments, money), which loop responses failed, and what to change. Write evidence/review.json: "
            "{\"items\": [{\"finding\", \"evidence\"}], \"weight_adjustments\": {\"<pathway>\": 0.75 to 1.25}, \"retire\": [], "
            "\"explore\": []}; each item cites an https link where one exists (Sheet, PR, posting).\n" + RULES)
    got = _stage(q, [_spec(slug, "Operating loop daily outcome review", body, _verify_script("review.json", min_items=1), 20, "B")],
                 dry, lambda *a: None)
    st["last_review_day"] = day
    if got:
        _llm_used(st, obs)
    return "daily review " + _staged_msg(got)


def _postmortems(q: Path, results: list, st: dict, now: float) -> list:
    out = []
    try:
        import postmortem as pm
    except Exception:  # noqa: BLE001
        return out
    logged = st.setdefault("pm_logged", [])
    for r in results:
        if r.get("status") != "failed":
            continue
        lad = (st.get("ladder") or {}).get(r["key"]) or {}
        if int(lad.get("rung", 0)) < len(LADDERS.get(r["detector"], [])):
            continue
        sig = f"{r['detector']}:{now_et(now).strftime('%Y-%m-%d')}"
        if sig in logged or r["detector"] in GROWTH_DETECTORS:  # growth steps retry next tick; not a bottleneck
            continue
        try:
            e = pm.add({"status": "open", "component": f"operating_loop {r['detector']}", "symptom": r["situation"][:300],
                        "attempts": [f"{x}" for x in LADDERS[r["detector"]]],
                        "actual": f"every rung failed verification; last result: {str(r.get('result', ''))[:200]}",
                        "tags": ["operating-loop", r["detector"]],
                        "lesson": "Operating loop ladder exhausted: needs a code fix or a new response, not a retry."}, queue=q)
            logged.append(sig)
            out.append(e.get("id"))
            # t1795u: the exhausted ladder is itself a failed recovery loop (and each prior rung, if any).
            try:
                pm.record_recovery_loop(
                    route=f"operating_loop:{r['detector']}",
                    outcome="failed",
                    evidence=f"every rung failed; last={str(r.get('result', ''))[:200]}",
                    situation=str(r.get("situation") or r["detector"])[:300],
                    component="operating-loop",
                    tool="operating_loop.py",
                    queue=q,
                )
            except Exception:
                pass
        except Exception:  # noqa: BLE001
            continue
    st["pm_logged"] = logged[-200:]
    return out


# --------------------------------------------------------------------------- tick / status / watchdog
def _lock(q: Path):
    p = sd(q) / "tick.lock"
    for _ in range(2):
        try:
            p.mkdir()
            (p / "pid").write_text(str(os.getpid()))
            return p
        except FileExistsError:
            try:
                pid = int((p / "pid").read_text())
                os.kill(pid, 0)
                if time.time() - p.stat().st_mtime < 1800:
                    return None
            except (OSError, ValueError):
                pass
            shutil.rmtree(p, ignore_errors=True)
    return None


def tick(q: Path, now: float | None = None, dry: bool = False, runner=None, obs: dict | None = None) -> dict:
    q = Path(q)
    t0 = time.time()
    now = time.time() if now is None else float(now)
    cfg = load_config(q)
    if (sd(q) / "OFF").exists():  # operator off switch: no observation, no action, the watchdog stays quiet
        return {"skip": "state/operating-loop/OFF present"}
    lock = None if dry else _lock(q)
    if not dry and lock is None:
        return {"skip": "another tick running"}
    try:
        try:
            import objectives
            if dry or not objectives.enabled(q):
                objective_result = {"off": True, "processed": 0, "seeded": 0}
            else:
                objective_result = objectives.process(q, now=now)
        except Exception as exc:  # objective bookkeeping must never interrupt normal loop work
            objective_result = {"error": type(exc).__name__}
        st = _jload(sd(q) / "state.json", {})
        st["_now"] = now
        obs = obs or observe(q, now, cfg)
        constraints_result = None
        try:
            import constraints
            constraints_result = constraints.snapshot(q, now, obs, persist=not dry)
            if not dry:
                rec_line = constraints_result.get('summary', '')
                if rec_line:
                    _log_event(q, 'constraints-scan', rec_line)
        except Exception as exc:  # constraint discovery must never break the operating tick
            if not dry:
                _log_event(q, 'constraints-error', type(exc).__name__)
        cap, qq = obs.get("capacity") or {}, obs.get("queue") or {}
        idle_now = (int(cap.get("free", 0)) > 0 and int(qq.get("useful", 0)) > 0
                    and int(cap.get("live", 0)) < int(cfg["idle_floor"]))
        verified = verify_pending(q, obs, st)
        try:
            import ai_decide
            for result in verified:
                did = result.get("ai_decision_id")
                if did:
                    passed = result.get("status") == "verified"
                    ai_decide.record_outcome(did, passed, "existing loop verification result")
                    import ai_learn
                    ai_learn.record_outcome(did, "SUCCESS" if passed else "FAILED",
                                            "goal metric verified" if passed else "goal metric did not verify")
            import ai_learn
            ai_learn.tick(q, now=now)
        except Exception:
            pass
        # t1774u behavior 6: every tick, recorded recoveries are applied to work that is blocked right now.
        retro = None
        if not dry:
            try:
                import postmortem
                retro = postmortem.retro_unblock(q)
                if retro.get("asks_returned") or retro.get("holds_lifted"):
                    _log_event(q, "learning-retro-unblock", f"asks={retro['asks_returned'][:5]} holds={retro['holds_lifted'][:5]}")
            except Exception as exc:  # learning must never break the operating tick
                _log_event(q, "learning-retro-error", type(exc).__name__)
            try:  # t1807u Reflexion: keep memory bounded and non-contradictory (retire duplicate rules)
                import postmortem
                con = postmortem.consolidate(q)
                if con.get("retired"):
                    _log_event(q, "learning-consolidated", f"retired={con['retired'][:5]}")
            except Exception as exc:  # noqa: BLE001
                _log_event(q, "learning-consolidate-error", type(exc).__name__)
            try:  # t1809u: every recorded send is checked against Gmail Sent (reads only when unchecked rows exist)
                import gmail_sent_verify
                ga = gmail_sent_verify.audit(q, hours=48, limit=8)
                if ga.get("checked") or ga.get("invalid"):
                    _log_event(q, "gmail-sent-audit", f"checked={ga['checked']} verified={ga['verified']} corrected={len(ga['corrected'])} "
                                                      f"invalid={[(b['task'], b['to']) for b in ga['invalid']][:3]} unconfirmed={len(ga['unconfirmed'])} "
                                                      f"unavailable={ga['unavailable']}")
            except Exception as exc:  # noqa: BLE001
                _log_event(q, "gmail-sent-audit-error", type(exc).__name__)
        # t1784u: continuous completeness audit, owned on the Mini (remediation tickets go to the Codex lane), every
        # resolution verified by a separate model (Claude) against raw evidence. Throttled inside (30 min scans).
        audit = None
        # Injected-runner ticks are simulations and tests; only the real loop (runner None) audits the live queue.
        if not dry and runner is None and os.environ.get("COMPLETENESS_AUDIT", "1") != "0":
            try:
                import completeness_audit
                audit = completeness_audit.tick(q, now=now)
                if audit.get("ran") and (audit.get("new") or audit.get("auto_resolved") or audit.get("staged")):
                    _log_event(q, "completeness-audit", f"new={len(audit.get('new') or [])} auto={len(audit.get('auto_resolved') or [])} "
                                                      f"staged={len(audit.get('staged') or [])} verified={len(audit.get('verified') or [])}")
            except Exception as exc:  # the audit must never break the operating tick
                _log_event(q, "completeness-audit-error", type(exc).__name__)
        learned = learn(q, obs, st, cfg)
        # prohibitions that ended are forgotten, so a new window is detected again
        decisions = decide(obs, st, cfg)
        active = set(st.get("prohibited_active") or [])
        st["prohibited_seen"] = {k: v for k, v in (st.get("prohibited_seen") or {}).items() if k in active}
        for agent in list((st.get("degraded_agents") or {})):
            a = (obs.get("agents") or {}).get(agent) or {}
            if float(a.get("hours_since_completion", 999)) < float(cfg["handoff_unanswered_h"]):
                st["degraded_agents"].pop(agent, None)  # the agent recovered: restore its share
        acted = act(q, decisions, obs, st, cfg, dry=dry, runner=runner)
        st["idle_ticks"] = int(st.get("idle_ticks", 0)) + 1 if idle_now else 0
        new = []
        for i, d in enumerate(acted):
            d = dict(d, acted_at=now, id=f"OL-{int(now)}-{i}")
            new.append(d)
            st.setdefault("pending", []).append(d)
        alloc = compute_allocation(obs, st, cfg)
        review = "" if dry else maybe_review(q, obs, st, cfg, dry)
        flushed = [] if dry else flush_escalations(q, now, cfg)
        pms = [] if dry else _postmortems(q, verified, st, now)
        keys = ("id", "detector", "key", "response", "rung", "situation", "result", "acted_ok", "pathway", "score")
        rec = {"ts": now, "when": stamp(now), "acted": [{k: d.get(k) for k in keys} for d in new],
               "verified": [{k: r.get(k) for k in keys + ("status",)} for r in verified],
               "review": review, "flushed": flushed, "postmortems": pms, "errors": obs.get("errors"), "retro": retro,
               "completeness": ({k: audit.get(k) for k in ("ran", "found", "new", "auto_resolved", "staged", "verified")}
                                if audit else None)}
        st.pop("_now", None)
        if not dry:
            for d in rec["acted"]:
                _append_jsonl(sd(q) / "decisions.jsonl", dict(d, ts=now, when=stamp(now), status="acted"))
                _log_event(q, f"oploop-{d['detector']}", f"{d['response']}: {d['situation']} -> {d['result']}")
            for r in rec["verified"]:
                _append_jsonl(sd(q) / "decisions.jsonl", dict(r, ts=now, when=stamp(now)))
                _log_event(q, f"oploop-verify-{r['status']}", f"{r['detector']} {r['response']}: {str(r.get('result', ''))[:200]}")
            _jsave(sd(q) / "allocation.json", alloc)
            if alloc.get("workstreams"):  # what each t1466u workstream reads back: invest more, hold or less, and why
                _jsave(q / "state" / "workstreams" / "allocation.json",
                       {"generated": stamp(now), "workstreams": alloc["workstreams"],
                        "targets": alloc.get("targets"), "cpu": alloc.get("cpu")})
            rec["capacity_view"] = _refresh_capacity_view(q, now, cfg, runner)
            try:
                import refresh_waiting_on_rodney as _wor
                wor_out = _wor.maybe_refresh(q)
                if wor_out:
                    rec["waiting_on_rodney"] = {
                        "refreshed": True,
                        "open": sum(1 for i in wor_out.get("items") or [] if i.get("status") == "open" and not i.get("stale")),
                        "generated_at_et": wor_out.get("generated_at_et"),
                    }
                    _log_event(q, "waiting-on-rodney-refresh", rec["waiting_on_rodney"]["generated_at_et"])
            except Exception as exc:
                rec["waiting_on_rodney"] = {"error": type(exc).__name__}
            if obs.get("experiments"):
                _exp_save(q, obs["experiments"])
            if obs.get("assets"):
                _jsave(sd(q) / "asset-leverage.json", dict(obs["assets"], generated=stamp(now)))
            st["last_tick"] = now
            st["ticks"] = int(st.get("ticks", 0)) + 1
            _jsave(sd(q) / "state.json", st)
            _jsave(sd(q) / "heartbeat.json", {"epoch": now, "when": stamp(now), "ok": not obs.get("errors"),
                                              "errors": obs.get("errors"), "acted": len(new), "verified": len(verified),
                                              "secs": round(time.time() - t0, 2)})
            _write_status(q, obs, st, alloc, rec)
        rec.update({"allocation": alloc, "learned": learned, "state": st, "constraints": constraints_result,
                    "objectives": objective_result})
        return rec
    finally:
        if lock is not None:
            shutil.rmtree(lock, ignore_errors=True)


def _refresh_capacity_view(q: Path, now: float, cfg: dict, runner=None) -> str:
    """state/capacity-view.json was only written when someone ran capacity_view.py by hand (stale 2:35 PM view
    still claimed a Codex limit). Refresh it from live state when older than capacity_view_max_age_min, detached
    so a slow scan never delays the tick."""
    p = q / "state" / "capacity-view.json"
    try:
        age = (now - p.stat().st_mtime) / 60
    except OSError:
        age = 1e9
    if age < float(cfg["capacity_view_max_age_min"]):
        return f"fresh ({age:.0f} min)"
    py = sys.executable or "/usr/bin/python3"
    return "refresh " + _run([py, str(HERE / "capacity_view.py"), "--queue", str(q), "--json"], runner, detach=True,
                             log_path=os.devnull)


def _decisions_since(q: Path, since: float) -> list:
    out = []
    for line in _tail(sd(q) / "decisions.jsonl", 3_000_000):
        try:
            r = json.loads(line)
            ts = float(r.get("ts", 0)) if isinstance(r, dict) else None
        except (ValueError, TypeError):  # one malformed row must not crash tick status or the watchdog
            continue
        if ts is not None and ts >= since:
            out.append(r)
    return out


def _write_status(q: Path, obs: dict, st: dict, alloc: dict, rec: dict) -> None:
    rows = _decisions_since(q, obs["now"] - 86400)
    ver = [r for r in rows if r.get("status") in ("verified", "failed")]
    okn = sum(1 for r in ver if r["status"] == "verified")
    cap, qq = obs.get("capacity") or {}, obs.get("queue") or {}
    lines = [f"Operating loop {obs['when']} (tick {st.get('ticks', 0)})",
             f"Capacity live {cap.get('live')}/{cap.get('cap')} ({cap.get('state')}), useful ready {qq.get('useful')}, "
             f"staged {qq.get('staged')}, templates {len(qq.get('templates') or [])}",
             "Targets: " + ", ".join(f"{k} {v:.0%}" for k, v in alloc["targets"].items()),
             "Actual 3 h: " + (", ".join(f"{k} {v:.0%}" for k, v in sorted(alloc["actual"].items())) or "no launches"),
             "Weights: " + ", ".join(f"{k} {v}" for k, v in sorted((st.get("weights") or {}).items())),
             f"Decisions 24 h: {sum(1 for r in rows if r.get('status') == 'acted')} acted, {okn}/{len(ver)} verified",
             "Prohibited: " + ("; ".join(f"{p['activity']} ({p['reason']})" for p in alloc["prohibited"]) or "none"),
             "Retired strategies: " + (", ".join(sorted(alloc["retired_strategies"])) or "none"),
             "Unresponsive agents: " + (", ".join(sorted(alloc["degraded_agents"])) or "none"),
             f"CPU: load {cap.get('load1')} on {cap.get('cpus')} cores ({cap.get('load_per_core')}/core), headroom "
             f"{cap.get('cpu_headroom')} -> free {cap.get('free')} of {cap.get('slot_free')} slot(s)"
             + (" SATURATED: staging capped" if cap.get("cpu_saturated") else ""),
             "Workstreams: " + ("; ".join(f"{k} {v['verdict']} ({v['why']})" for k, v in sorted((alloc.get("workstreams") or {}).items()))
                                or "no state/workstreams/*.jsonl yet")]
    bl = obs.get("backlog") or {}
    if bl.get("lanes"):
        lines.append(f"Backlog useful agent-h (horizon {bl.get('horizon_h')} h/slot): " + ", ".join(
            f"{k} {v['useful_h']:.1f}/{v['target_h']:.1f}" for k, v in sorted(bl["lanes"].items()))
            + f"; eligible {bl.get('eligible_h_total')} h of {bl.get('target_h_total')} h target, blocked "
            f"{bl.get('blocked_h_total')} h, held {sum((bl.get('held_n') or {}).values())} tickets "
            f"(capacity_view snapshot {bl.get('snapshot')}); ranked ready+staged {bl.get('ranked_h_total')} h "
            f"in {bl.get('n_useful')} useful tickets")
        lines.append("Sources (open useful tickets/h): " + ", ".join(
            f"{k} {v['n']}/{v['h']:.1f}" for k, v in (bl.get("sources") or {}).items()))
        if bl.get("diagnosis"):
            lines.append("Underutilized: " + "; ".join(f"{k} {v.get('cause')} -> {v.get('fix')}"
                                                       for k, v in sorted(bl["diagnosis"].items())))
        if bl.get("top"):
            lines.append("Top priority: " + "; ".join(f"{t['name'][:60]} {t['score']} [{t['source']}]" for t in bl["top"][:3]))
        if bl.get("rejected"):
            lines.append(f"Not useful (ranked last): {sum(1 for r in bl['rejected'] if r['why'] == 'unconsumed')} unconsumed, "
                         f"{sum(1 for r in bl['rejected'] if r['why'] == 'template')} templates")
    try:  # Agent OS defaults (Rodney, Dec 2 2026): ambitious output + aggressive 24/7, loaded from code
        lines.append(_aod.status_line(q) if _aod else "Agent OS defaults: loader unavailable")
    except Exception:  # noqa: BLE001
        lines.append("Agent OS defaults: unavailable")
    try:
        lines.append(outcome_line(obs.get("outcome_progress") or {}))
    except Exception:  # noqa: BLE001
        lines.append("Outcome progress: unavailable")
    try:
        import constraints
        lines.append(constraints.summary(q))
    except Exception:
        lines.append("Constraints: scan unavailable")
    for d in rec["acted"][:10]:
        lines.append(f"- {d['detector']}/{d['response']}: {str(d['result'])[:160]}")
    (sd(q) / "status.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def status_line(q: Path) -> str:
    """One line for build_monitor_brief.py."""
    q = Path(q)
    hb = _jload(sd(q) / "heartbeat.json", {})
    if not hb:
        return "Operating loop: no heartbeat yet"
    age = (time.time() - float(hb.get("epoch") or 0)) / 60
    st = _jload(sd(q) / "state.json", {})
    rows = _decisions_since(q, time.time() - 86400)
    ver = [r for r in rows if r.get("status") in ("verified", "failed")]
    pend = 0
    try:
        pend = len((sd(q) / "escalations-pending.jsonl").read_text().splitlines())
    except OSError:
        pass
    return (f"Operating loop: last tick {age:.0f} min ago; {sum(1 for r in rows if r.get('status') == 'acted')} decisions in 24 h, "
            f"{sum(1 for r in ver if r['status'] == 'verified')}/{len(ver)} verified; {pend} exception(s) queued for the report; "
            "weights " + ", ".join(f"{k} {v}" for k, v in sorted((st.get("weights") or {}).items()))
            + "; workstreams " + (", ".join(f"{k} {v.get('verdict')}" for k, v in sorted(
                ((_jload(sd(q) / "allocation.json", {}) or {}).get("workstreams") or {}).items())) or "none"))


def watchdog(q: Path, now: float | None = None, runner=None, alert=None) -> dict:
    q = Path(q)
    now = time.time() if now is None else float(now)
    cfg = load_config(q)
    out = {"when": stamp(now), "alerts": [], "actions": []}
    hb = _jload(sd(q) / "heartbeat.json", {})
    age_min = (now - float(hb.get("epoch") or 0)) / 60 if hb else 1e9
    out["heartbeat_age_min"] = round(age_min, 1) if hb else None

    def _alert(kind, reason, imsg):
        out["alerts"].append(kind)
        if alert is not None:
            return alert(kind, reason, imsg)
        try:
            import raise_alert
            raise_alert.raise_alert(q, kind, reason, send_imsg=imsg)
        except Exception:  # noqa: BLE001
            pass

    def _clear(kind):
        if alert is not None:
            return
        try:
            import raise_alert
            raise_alert.clear_alert(q, kind)
        except Exception:  # noqa: BLE001
            pass
    if (sd(q) / "OFF").exists():
        _clear("OPLOOP-DOWN")
        out["off"] = True
        return out
    paused = any((q / f).exists() for f in ("PAUSED", "MEETING_PAUSE"))
    if age_min > float(cfg["heartbeat_stale_min"]) and not paused:
        _alert("OPLOOP-DOWN", f"operating loop has not ticked for {min(age_min, 99999):.0f} min (last {hb.get('when', 'never')}); "
               "kickstarting com.exampleowner.agentqueue.operating-loop", True)
        out["actions"].append(_run(["/bin/launchctl", "kickstart", "-k",
                                    f"gui/{os.getuid()}/com.exampleowner.agentqueue.operating-loop"], runner, 30))
    else:
        _clear("OPLOOP-DOWN")
    hist = []
    for line in _tail(sd(q) / "history.jsonl", 400_000):
        try:
            h = json.loads(line)
            if isinstance(h, dict) and isinstance(h.get("points"), dict):
                hist.append(dict(h, t=float(h["t"])))
        except (ValueError, TypeError, KeyError):  # skip malformed rows instead of crashing the watchdog
            pass
    H = float(cfg["no_value_hours"])
    old = next((h for h in hist if h["t"] >= now - H * 3600), None)
    newest = hist[-1] if hist else None
    gained = None
    if old and newest and newest["t"] - old["t"] >= 0.75 * H * 3600:
        gained = round(sum(newest["points"].values()) - sum(old["points"].values()), 2)
    rows = _decisions_since(q, now - 86400)
    ver = [r for r in rows if r.get("status") in ("verified", "failed")]
    vrate = (sum(1 for r in ver if r["status"] == "verified") / len(ver)) if ver else None
    blackout = any(p.get("activity") == "contact" for p in _safe_prohibitions(q, now, cfg))
    out.update({"value_gained": gained, "verify_rate_24h": None if vrate is None else round(vrate, 3),
                "contact_blackout": blackout})
    if gained is not None and gained <= 0 and not blackout:
        _alert("OPLOOP-NO-VALUE", f"no value-weighted outcomes in {H:.0f} h (points flat at "
               f"{sum(newest['points'].values()):.1f}); the loop keeps reallocating; see state/operating-loop/status.txt", False)
    elif gained is not None and gained > 0:
        _clear("OPLOOP-NO-VALUE")
    if vrate is not None and len(ver) >= 6 and vrate < 0.3:
        _alert("OPLOOP-INEFFECTIVE", f"only {vrate:.0%} of {len(ver)} operating-loop decisions verified in 24 h", False)
    elif vrate is not None and vrate >= 0.3:
        _clear("OPLOOP-INEFFECTIVE")
    _jsave(sd(q) / "watchdog.json", dict(out, epoch=now))
    return out


def _safe_prohibitions(q, now, cfg):
    try:
        return obs_prohibitions(q, now, cfg)
    except Exception:  # noqa: BLE001
        return []


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Autonomous operating loop")
    ap.add_argument("cmd", nargs="?", default="tick", choices=["tick", "watchdog", "status", "decisions", "allocation", "observe"])
    ap.add_argument("--queue", default=str(Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--n", type=int, default=40)
    a = ap.parse_args(argv)
    q = Path(a.queue)
    if a.cmd == "tick":
        r = tick(q, dry=a.dry_run)
        wd = _jload(sd(q) / "watchdog.json", {})
        if not a.dry_run and wd and time.time() - float(wd.get("epoch") or 0) > 3600:  # mutual watch
            _run(["/bin/launchctl", "kickstart", f"gui/{os.getuid()}/com.exampleowner.agentqueue.operating-loop-watchdog"])
        r.pop("state", None)
        if not a.dry_run:
            r.pop("allocation", None)
        print(json.dumps(r, default=str)[:40000])
    elif a.cmd == "watchdog":
        print(json.dumps(watchdog(q), default=str))
    elif a.cmd == "status":
        p = sd(q) / "status.txt"
        print(p.read_text() if p.exists() else status_line(q))
    elif a.cmd == "decisions":
        for r in _decisions_since(q, 0)[-a.n:]:
            print(f"{r.get('when')}\t{r.get('status')}\t{r.get('detector')}\t{r.get('response')}\t{str(r.get('result') or '')[:200]}")
    elif a.cmd == "allocation":
        print(json.dumps(_jload(sd(q) / "allocation.json", {}), indent=1))
    elif a.cmd == "observe":
        o = observe(q)
        o["queue"].pop("names", None)
        o["mix"].pop("rows", None)
        o["outcomes"].pop("passed_24h", None)
        print(json.dumps(o, indent=1, default=str)[:40000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
