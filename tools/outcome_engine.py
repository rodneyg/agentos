#!/usr/bin/env python3
"""Grok-free outcome engine: learn from real results, rank by expected value, follow up, pivot.

Rodney t1102u (Nov 21 2026, items 3-6). Built from the Nov 16-21 execution history:
  * 2,292 attempts -> 7 recruiter replies, 3 interviews, $0 revenue, 0 measured installs.
  * Replies inside existing threads converted 14 of 18 (78%); cold applications 7 of 351 (2%).
  * 56% of blocked code-PR attempts were merge conflicts, many in task artifacts committed to main.
  * The same blocker (signed-out channel, no Gmail tool, captcha) repeated across many tickets.

Pieces (all deterministic, stdlib only, Python 3.9, never raises into the dispatcher):
  family(name)          task family from the folder slug.
  signature(text)       blocker signature from RESULT.md text.
  learn(queue)          -> dispatch/ev-stats.json: per family and lane x family verified rate,
                        minutes, measured outcomes, outcome points, EV per minute, state
                        (scale/keep/diminishing/stop), active blocker loops.
  sort_adjust(entry)    fraction added to value_tier's rank: EV order inside a tier, a one-tier
                        demotion for stop/diminishing families, and a large penalty for a ready
                        ticket that matches an active blocker loop (it then runs only when nothing
                        else is ready, so the Mini never idles because of this).
  followups(queue)      tickets from results: PR check recheck+merge, PR conflict refresh, Gemini
                        review findings -> fix, pivot ticket when a family loops on one blocker,
                        one batched Instinct handoff for signed-in channels. Deduped forever by key.
  rodney_triggers(queue) the only asks that reach Rodney (purchase, legal signature, ID/passkey,
                        send in his name, fact only he knows), through needs_rodney_guard.append_ask,
                        and only when the same blocker stops >= 3 tasks in 24 h. One per 72 h.
  after_pass(queue,log) throttled hook called at the end of each dispatch pass.
CLI: outcome_engine.py learn|report|followups [--dry-run]|triggers [--dry-run] [--queue Q]
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path

QUEUE_DEFAULT = Path(os.environ.get("AGENT_QUEUE") or (Path.home() / "agent-queue"))
STATS_REL = "dispatch/ev-stats.json"
SEEN_REL = "dispatch/followups-seen.tsv"
STATE_REL = "dispatch/outcome-engine-state.json"
LEARN_EVERY_S = 30 * 60
FOLLOW_EVERY_S = 10 * 60
WINDOW_H = 72
MAX_FOLLOWUPS_PER_RUN = 6

# Outcome points (economic yardstick, Nov 21 2026): interview 100, recruiter reply 30,
# conversation 20, $1 of revenue 1. Everything else is scaled against those.
PTS_INTERVIEW, PTS_REPLY, PTS_CONVO = 100.0, 30.0, 20.0

FAMILIES = [
    ("reply_in_thread", r"repl(y|ies)|recruiter|lead-reply|thank-?you|follow-?up|booking|calendly"),
    ("handoff", r"route-the|handoff|dots-pack|instinct-pack"),
    ("apply_preflight", r"apply.*(preflight|backlog|coverage|audit|guard|locks|gap)|application.*(gap|audit|answer)|jobs-(source|audit|research)|discover.*(roles|greenhouse|ashby|lever|workday)|job-discovery"),
    ("pr_merge", r"merge|pr-recheck|recheck"),
    ("pr_refresh", r"pr-refresh|refresh|conflict|rebase"),
    ("apply_sourcing", r"apply-src|apply-(fresh|night|auto)|jobs-src|apply-.*-batch"),
    ("apply", r"apply|application|ashby|greenhouse|lever|workable|workday|rippling"),
    ("outreach", r"outreach|alumni|sponsor|warm|reconnect|intro|investor"),
    ("distribution", r"dist|awesome|product-?hunt|(^|-)ph-|directory|cws|listing|submit|devpost|uneed|show-?hn|seo|backlink|launch"),
    ("gemini_review", r"gemini.*(review|a11y|access|error|pr-|risk)"),
    ("research", r"gemini|research|events|analysis|scout|benchmark"),
    ("discovery", r"pipeline-ahead|topup|discover|expand|seed-|followon|sweep|hunt"),
    ("code_tests", r"tests?(-|$)|jsdoc|changelog|automated"),
    ("code_pr", r"github-pr|(^|-)pr-|fix|feature|open-|issue|bug|ci-|cloud-"),
    ("verify", r"verify|smoke|audit|check"),
    ("internal", r"lesson|sheet|ledger|board|docs|log|report|cleanup|dedupe|backfill"),
]
_FAM = [(n, re.compile(rx)) for n, rx in FAMILIES]

# Rodney t1103u (Nov 21 2026): the job application process is owned by Rodney's settings
# and is not tuned by measured reply rates. These families stay on the original value-tier
# order and lanes: no stop/diminishing, no EV reordering, no blocker demotion, no MODEL_AUTO
# routing, and no try-a-different-approach tickets.
JOB_APP_FAMILIES = frozenset({"apply", "apply_sourcing", "apply_preflight"})

# Blocker signatures. transient=True means retrying later can work (no loop detection).
SIGS = [
    ("needs_signin", r"requires? (a )?sign(ed)?[- ]?in|sign[- ]?in required|login (page|wall|required)|signed[- ]?out|requires an account|account creation|requires a signed", False),
    ("no_gmail_tool", r"no gmail (tools?|draft)|does not expose gmail|exposes? no gmail|had no gmail|no gmail draft tool", False),
    ("checks_pending", r"(checks?|ci)[^.\n]{0,40}(pending|queued|in progress)|pending checks", True),
    ("pr_conflict", r"conflict", True),
    ("lane_mismatch", r"headless run excludes|headless.*(cannot|can.t).*(messages|chatgpt)|documented dots delivery|delivery channels require", False),
    ("captcha", r"captcha|turnstile|security verification", False),
    ("quota", r"quota|usage limit|rate.?limit|http 429", True),
    ("legal_or_fact", r"legal name|cannot be known|only rodney|date of birth|social security", False),
    ("paid_required", r"payment required|requires payment|paid (plan|listing|placement) required|\$\d+ (fee|listing)", False),
    ("passkey_or_id", r"passkey|identity verification|verify your identity|id verification|two-factor|2fa", False),
    ("signature_required", r"e-?signature|docusign|sign the (agreement|contract)", False),
    ("missing_input", r"(folder|task) (lacks|does not contain)|missing (input|file)|promised repo", False),
    ("not_found", r"\b404\b|\b410\b|no longer (exists|available)|former submission", False),
    ("batch_target_unmet", r"target (of|remains|was not)|remains incomplete|not met", False),
]
_SIG = [(n, re.compile(rx, re.I), t) for n, rx, t in SIGS]
RODNEY_SIGS = {  # the only categories that may reach Rodney (standing rule)
    "paid_required": "purchase",
    "signature_required": "legal signature",
    "passkey_or_id": "ID verification or passkey",
    "legal_or_fact": "fact only Rodney knows",
}
CHANNELS = ("medium", "bluesky", "linkedin", "g2", "capterra", "product-hunt", "producthunt", "reddit",
            "twitter", "devto", "dev-to", "hashnode", "indie-hackers", "indiehackers", "futurepedia",
            "alternativeto", "saashub", "betalist", "substack", "youtube", "patreon", "discord", "slack",
            "mastodon", "threads", "facebook", "instagram", "tiktok", "quora", "stackshare")
PR_URL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
STATUS_RE = re.compile(r"^\s*STATUS:\s*(SUCCESS|BLOCKED|FAILED)", re.I)


def _now(now=None) -> float:
    return time.time() if now is None else float(now)


def _et(epoch=None) -> str:
    return dt.datetime.fromtimestamp(_now(epoch)).astimezone().strftime("%Y-%m-%d %H:%M ET")


def slug_of(name: str) -> str:
    name = Path(str(name)).name.lower()
    name = re.sub(r"^(t-\d+[a-z]?|os-\d+-\d+)-", "", name)
    name = re.sub(r"^retry-t-?\d+[a-z]?-", "", name)
    name = re.sub(r"^followup-", "", name)  # outcome_engine's own prefix is not a recruiter follow-up
    return name


def family(name) -> str:
    s = slug_of(name)
    for fam, rx in _FAM:
        if rx.search(s):
            return fam
    return "other"


def is_job_app(name) -> bool:
    """True for job-application and job-source task types (Rodney t1103u). Never raises."""
    try:
        if str(name) in JOB_APP_FAMILIES:
            return True
        return family(name) in JOB_APP_FAMILIES
    except Exception:
        return False


def signature(text: str) -> list:
    text = (text or "")[:1500]
    out = [n for n, rx, _t in _SIG if rx.search(text)]
    return out or ["unclassified"]


def is_transient(sig: str) -> bool:
    for n, _rx, t in _SIG:
        if n == sig:
            return t
    return True


def _read(path: Path, limit: int = 4000) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            return fh.read(limit)
    except OSError:
        return ""


def _epoch(iso: str):
    try:
        return dt.datetime.fromisoformat(iso).timestamp()
    except (TypeError, ValueError):
        return None


def _funnels(queue: Path) -> dict:
    try:
        return json.loads((queue / "dispatch" / "funnels.json").read_text())
    except (OSError, ValueError):
        return {}


def _val(seg: dict, key: str):
    v = (seg or {}).get(key)
    if isinstance(v, dict):
        v = v.get("value")
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def priors(queue: Path) -> dict:
    """Outcome points per unit, from the measured funnels (tools/funnels.py). Neutral when absent."""
    f = (_funnels(queue).get("funnels") or {})
    jobs = (f.get("jobs") or {}).get("segments") or {}
    allj = jobs.get("all") or {}
    apps = _val(allj, "applications") or 0.0
    per_app = 0.0
    if apps > 0:
        per_app = ((_val(allj, "interviews") or 0) * PTS_INTERVIEW + (_val(allj, "recruiter_replies") or 0) * PTS_REPLY) / apps
    per_source = {}
    for seg, m in jobs.items():
        if seg.startswith("source:"):
            a = _val(m, "applications") or 0.0
            if a >= 5:
                per_source[seg[7:]] = ((_val(m, "interviews") or 0) * PTS_INTERVIEW + (_val(m, "recruiter_replies") or 0) * PTS_REPLY) / a
    rel = (f.get("relationships") or {}).get("segments") or {}
    def rate(seg):
        m = rel.get(seg) or {}
        s, r = _val(m, "outreach_sent") or 0.0, _val(m, "replies") or 0.0
        c = _val(m, "conversations") or 0.0
        return ((r * PTS_REPLY * 0.5 + c * PTS_CONVO) / s) if s >= 5 else None
    thread = rate("campaign:reply-in-thread")
    cold = rate("all")
    prod = (f.get("product") or {}).get("segments") or {}
    measured = sorted(k for k, m in prod.items() if (_val(m, "actual_usage") or 0) > 0)
    return {
        "per_application": round(per_app, 3) if apps else 1.5,
        "per_application_by_source": {k: round(v, 3) for k, v in per_source.items()},
        "per_thread_reply": round(thread, 2) if thread is not None else 30.0,
        "per_cold_outreach": round(cold, 2) if cold is not None else 3.0,
        "products_with_usage": measured,
        "revenue_payments": _val(((f.get("revenue") or {}).get("segments") or {}).get("all") or {}, "payments") or 0.0,
    }


_SUBMITTED = re.compile(r"\t(applied|submitted)\t|\tyes\t|\tsubmitted\b|\tapplied\s*$", re.I)


def measured_outcomes(folder: Path, fam: str, pri: dict) -> tuple:
    """(count, points) of outcomes evidenced inside the task folder. Conservative: no file, no credit."""
    count, pts = 0, 0.0
    apply_tsv = _read(folder / "apply.tsv", 20000)
    if apply_tsv:
        lines = apply_tsv.splitlines()
        header = [h.strip().lower() for h in lines[0].split("\t")] if lines else []
        for line in lines[1:]:
            cells = line.split("\t")
            row = dict(zip(header, cells))
            st = (row.get("status") or "").strip().lower()
            sub = (row.get("submitted") or "").strip().lower()
            if st in ("applied", "submitted") or sub in ("yes", "true", "submitted"):
                count += 1
                url = (row.get("url") or "").lower()
                src = next((s for s in pri.get("per_application_by_source", {}) if s in url), None)
                pts += pri["per_application_by_source"].get(src, pri["per_application"]) if src else pri["per_application"]
    delivery = _read(folder / "DELIVERY.json", 200000)
    if delivery:
        try:
            d = json.loads(delivery)
            for pr in d.get("prs") or []:
                ev = pr.get("evidence") or {}
                if (ev.get("pr") or {}).get("merged") and (ev.get("pr") or {}).get("base") in (None, "", (ev.get("pr") or {}).get("default_branch")):
                    count += 1
                    url = (pr.get("pr") or "").lower()
                    used = any(p in url.replace("-", "") for p in pri.get("products_with_usage", []))
                    pts += 2.0 if used else 0.25  # product without measured users: small credit
        except ValueError:
            pass
    return count, pts


def _attempt_rows(queue: Path) -> list:
    path = queue / "dispatch" / "attempts.tsv"
    try:
        with path.open(newline="", encoding="utf-8", errors="ignore") as fh:
            return list(csv.DictReader(fh, delimiter="\t"))
    except OSError:
        return []


def _bump(d: dict, key: str, **inc):
    cur = d.setdefault(key, {"n": 0, "verified": 0, "blocked": 0, "failed": 0, "minutes": 0.0,
                             "outcomes": 0, "points": 0.0, "recent_n": 0, "recent_outcomes": 0,
                             "prior_n": 0, "prior_outcomes": 0})
    for k, v in inc.items():
        cur[k] = cur.get(k, 0) + v
    return cur


def learn(queue: Path = QUEUE_DEFAULT, now=None, write: bool = True) -> dict:
    queue = Path(queue)
    t_now = _now(now)
    pri = priors(queue)
    rows = _attempt_rows(queue)
    fams, lanes, models, sigs_recent, dup = {}, {}, {}, {}, {}
    signin_channels = {}
    horizon = t_now - WINDOW_H * 3600
    for r in rows:
        fin = _epoch(r.get("finished") or r.get("recorded") or "")
        if fin is None or fin < horizon:
            continue
        folder = Path(r.get("folder") or "")
        fam = family(folder.name)
        lane = (r.get("lane") or "headless").strip() or "headless"
        st = _epoch(r.get("started") or "")
        mins = max(0.5, (fin - st) / 60.0) if st else 5.0
        stage = (r.get("stage") or "").upper()
        inc = {"n": 1, "minutes": mins}
        if stage == "VERIFIED":
            inc["verified"] = 1
        elif stage == "BLOCKED":
            inc["blocked"] = 1
        elif stage in ("RUN_FAILED", "VERIFY_FAILED"):
            inc["failed"] = 1
        oc, pts = (0, 0.0)
        if stage == "VERIFIED" and folder.is_dir():
            oc, pts = measured_outcomes(folder, fam, pri)
        inc["outcomes"], inc["points"] = oc, pts
        recent = fin >= t_now - 24 * 3600
        inc["recent_n" if recent else "prior_n"] = 1
        inc["recent_outcomes" if recent else "prior_outcomes"] = oc
        _bump(fams, fam, **inc)
        _bump(lanes, lane + "|" + fam, **inc)
        if lane == "headless":
            model = _read(folder / "MODEL", 80).strip()
            if model:
                _bump(models, model + "|" + fam, **inc)
        if recent:
            ds = dup.setdefault(slug_of(folder.name), {"blocked": 0, "verified": 0, "last_block": 0.0, "tasks": []})
            if stage == "BLOCKED":
                ds["blocked"] += 1
                ds["last_block"] = max(ds["last_block"], fin)
                if len(ds["tasks"]) < 12:
                    ds["tasks"].append(folder.name)
            elif stage == "VERIFIED":
                ds["verified"] += 1
        if stage == "BLOCKED" and recent:
            text = _read(folder / "RESULT.md", 1500)
            sig = signature(text)[0]
            key = fam + "|" + sig
            s = sigs_recent.setdefault(key, {"family": fam, "signature": sig, "count": 0, "tasks": [],
                                             "last": 0.0, "transient": is_transient(sig)})
            s["count"] += 1
            s["last"] = max(s["last"], fin)
            if len(s["tasks"]) < 12:
                s["tasks"].append(folder.name)
            if sig == "needs_signin":
                low = (slug_of(folder.name) + " " + text.lower())
                for ch in CHANNELS:
                    if re.search(r"(^|[^a-z])" + re.escape(ch) + r"([^a-z]|$)", low):
                        signin_channels[ch] = signin_channels.get(ch, 0) + 1
    # last verified time per family, to decide whether a blocker loop is still active
    last_ok = {}
    for r in rows:
        if (r.get("stage") or "").upper() == "VERIFIED":
            fin = _epoch(r.get("finished") or "")
            if fin:
                fam = family(Path(r.get("folder") or "").name)
                last_ok[fam] = max(last_ok.get(fam, 0.0), fin)
    pts_prior = {  # value per verified task when the folder cannot show the outcome itself
        "reply_in_thread": pri["per_thread_reply"], "outreach": pri["per_cold_outreach"],
        "apply": 0.0, "apply_sourcing": 0.0, "pr_merge": 0.0, "pr_refresh": 0.0, "code_pr": 0.0,
        "code_tests": 0.0, "distribution": 0.3, "discovery": 0.6, "research": 0.1, "gemini_review": 0.3,
        "verify": 0.2, "internal": 0.1, "other": 0.2, "apply_preflight": 0.2, "handoff": 0.2,
    }
    for fam, s in fams.items():
        n = s["n"]
        p = (s["verified"] + 1.0) / (n + 2.0)
        avg = s["minutes"] / n if n else 5.0
        per_task = (s["points"] / s["verified"]) if s["verified"] and s["points"] > 0 else 0.0
        value = max(per_task, pts_prior.get(fam, 0.2))
        s["p_verified"] = round(p, 3)
        s["avg_minutes"] = round(avg, 2)
        s["value_per_verified"] = round(value, 3)
        s["ev_per_min"] = round(p * value / max(avg, 0.5), 4)
        state, why = "keep", ""
        measurable = fam in ("code_pr", "code_tests", "pr_merge", "pr_refresh")
        if n >= 10 and s["verified"] / n < 0.25:
            state, why = "stop", f"{s['verified']}/{n} verified in {WINDOW_H}h"
        elif measurable and s["recent_n"] >= 10 and s["prior_n"] >= 10:
            r_now = s["recent_outcomes"] / s["recent_n"]
            r_old = s["prior_outcomes"] / s["prior_n"]
            if r_old > 0 and r_now < 0.3 * r_old:
                state, why = "diminishing", f"outcomes per attempt fell {r_old:.2f} -> {r_now:.2f}"
        if state == "keep" and measurable and s["recent_n"] >= 8 and s["recent_outcomes"] == 0 and s["outcomes"] == 0:
            state, why = "diminishing", f"{s['recent_n']} attempts in 24h, 0 measured outcomes"
        if state == "keep" and s["ev_per_min"] >= 0.5:
            state, why = "scale", f"EV {s['ev_per_min']}/min"
        if is_job_app(fam):
            state, why = "exempt", "job application process is owned by Rodney; not tuned by reply rates"
        s["state"], s["why"] = state, why
    for key, s in list(lanes.items()) + list(models.items()):
        n = s["n"]
        s["p_verified"] = round((s["verified"] + 1.0) / (n + 2.0), 3)
        s["avg_minutes"] = round(s["minutes"] / n, 2) if n else 0
    loops = []
    for key, s in sigs_recent.items():
        # captcha is a designed route (screen apply backlog), not a dead end
        if s["transient"] or s["signature"] in ("unclassified", "batch_target_unmet", "captcha") or s["count"] < 3:
            continue
        if is_job_app(s.get("family")):
            continue
        loops.append({k: v for k, v in s.items()})
    for sl, ds in dup.items():
        if ds["blocked"] >= 3 and ds["verified"] == 0:
            if is_job_app(sl):
                continue
            loops.append({"family": family(sl), "signature": "duplicate_slug", "slug": sl, "count": ds["blocked"],
                          "tasks": ds["tasks"], "last": ds["last_block"], "transient": False})
    out = {
        "generated": _et(t_now), "generated_epoch": t_now, "window_h": WINDOW_H,
        "priors": pri, "families": fams, "lanes": lanes, "models": models,
        "blockers_24h": sorted(sigs_recent.values(), key=lambda x: -x["count"]),
        "loops": loops, "signin_channels": signin_channels,
    }
    ranked = sorted((f for f in fams if fams[f]["n"] >= 3 and not is_job_app(f)),
                    key=lambda f: -fams[f]["ev_per_min"])
    out["ev_order"] = ranked
    if write:
        path = queue / STATS_REL
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(out, indent=1, sort_keys=True))
        os.replace(tmp, path)
    return out


_CACHE = {"path": None, "mtime": None, "data": None}


def load_stats(queue: Path = QUEUE_DEFAULT):
    path = Path(queue) / STATS_REL
    try:
        m = path.stat().st_mtime
    except OSError:
        return None
    if _CACHE["path"] == str(path) and _CACHE["mtime"] == m:
        return _CACHE["data"]
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if time.time() - float(data.get("generated_epoch") or 0) > 6 * 3600:
        data = None  # stale stats are neutral
    _CACHE.update(path=str(path), mtime=m, data=data)
    return data


def _queue_of(entry: Path) -> Path:
    for parent in entry.parents:
        if (parent / "dispatch").is_dir() and (parent / "ready").is_dir():
            return parent
    return QUEUE_DEFAULT


def loop_match(entry: Path, stats: dict) -> str:
    """Reason string when this ready ticket would hit an active blocker loop, else ''."""
    if is_job_app(getattr(entry, "name", entry)):
        return ""
    fam = family(entry.name)
    lane = _read(entry / "LANE", 50).strip().lower() or "headless"
    slug = slug_of(entry.name)
    for lp in stats.get("loops") or []:
        if lp.get("signature") == "duplicate_slug":
            if lp.get("slug") == slug:
                return f"duplicate_slug loop: {lp.get('count')} identical tickets blocked in 24h, 0 verified"
            continue
        if lp.get("family") != fam:
            continue
        sig = lp.get("signature")
        if sig == "needs_signin":
            if lane in ("screen", "browser-parallel", "instinct"):
                continue
            chans = [c for c in (stats.get("signin_channels") or {}) if re.search(r"(^|-)" + re.escape(c) + r"(-|$)", slug)]
            if chans:
                return f"{sig} loop ({lp.get('count')} in 24h) on {','.join(chans)}; headless cannot sign in"
            continue
        if sig == "no_gmail_tool":
            body = _read(entry / "TASK.md", 6000).lower()
            if "metamcp" in body and "gmail" in body:
                return f"{sig} loop ({lp.get('count')} in 24h): MetaMCP route has no Gmail tools"
            continue
        if sig == "lane_mismatch" and lane in ("screen", "browser-parallel"):
            continue
        if sig == "lane_mismatch":
            return f"{sig} loop ({lp.get('count')} in 24h): headless cannot use Messages"
        # Other family-level blockers are advisory, never suppress a distinct eligible task.
        continue
    return ""


def sort_adjust(entry) -> float:
    """Added to value_tier's integer rank. 0 when no fresh stats. Never raises."""
    try:
        entry = Path(entry)
        stats = load_stats(_queue_of(entry))
        if not stats:
            return 0.0
        if is_job_app(entry.name):
            return 0.0
        fam = family(entry.name)
        fs = (stats.get("families") or {}).get(fam)
        order = stats.get("ev_order") or []
        adj = 0.0
        if fam in order and len(order) > 1:
            adj += 0.9 * order.index(fam) / (len(order) - 1)  # inside the tier band
        else:
            adj += 0.5
        if fs and fs.get("state") in ("stop", "diminishing"):
            adj += 1.0
        if loop_match(entry, stats):
            adj += 5.0
        return adj
    except Exception:
        return 0.0


def choose_model(fam: str, stats: dict, default="gpt-6.2-sol") -> str:
    """Cheapest observed headless model whose smoothed pass rate >=.8 and within .1 of best.
    Requires >=8 comparable attempts; no token prices are invented. Only terra/sol allowed.
    Small observational samples are not proof of model causality. Explicit MODEL is untouched.
    """
    choices = []
    for model in ("gpt-6.1-terra", "gpt-6.2-sol"):
        m = (stats.get("models") or {}).get(model + "|" + fam) or {}
        if m.get("n", 0) >= 8:
            choices.append((model, m.get("p_verified", 0)))
    if not choices:
        return default
    best = max(p for _, p in choices)
    for model, p in choices:
        if p >= .8 and p >= best - .1:
            return model
    return default


def route_ready(queue: Path, stats=None, dry_run=False) -> list:
    """Apply learned model only to explicit MODEL_AUTO tickets, never change a lane or cap."""
    queue = Path(queue)
    stats = stats or load_stats(queue) or {}
    out = []
    for entry in (queue / "ready").glob("T-*"):
        if not (entry / "MODEL_AUTO").exists() or (entry / "RESULT.md").exists() or (entry / "HOLD").exists():
            continue
        if _read(entry / "LANE", 50).strip() != "headless":
            continue
        if is_job_app(entry.name):
            continue
        model = choose_model(family(entry.name), stats, _read(entry / "MODEL", 80).strip() or "gpt-6.2-sol")
        old = _read(entry / "MODEL", 80).strip()
        if old != model:
            out.append({"task": entry.name, "old": old, "new": model})
            if not dry_run:
                (entry / "MODEL").write_text(model + "\n")
    return out


# ---------------------------------------------------------------- follow-ups

def _seen(queue: Path) -> set:
    path = queue / SEEN_REL
    try:
        return {line.split("\t", 1)[0] for line in path.read_text().splitlines() if line.strip()}
    except OSError:
        return set()


def _mark_seen(queue: Path, key: str, tid: str, why: str):
    path = queue / SEEN_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"{key}\t{tid}\t{_et()}\t{why}\n")


def _recent_results(queue: Path, since: float, now: float) -> list:
    """(folder, stage, text) for attempts recorded since `since`, newest last, one per folder."""
    out, seen = [], set()
    for r in reversed(_attempt_rows(queue)):
        rec = _epoch(r.get("recorded") or r.get("finished") or "")
        if rec is None or rec < since or rec > now + 60:
            continue
        folder = Path(r.get("folder") or "")
        if str(folder) in seen or not folder.is_dir():
            continue
        seen.add(str(folder))
        out.append((folder, (r.get("stage") or "").upper(), _read(folder / "RESULT.md", 6000)))
    return list(reversed(out))


PLAYBOOK_NOTE = ("Read ~/agent-queue/playbooks/{pb}.md first and follow its Proven steps. "
                 "Standing rule (Rodney): merge PRs when real CI is green; ignore the QUEUED "
                 "`.github/dependabot.yml` check; read Vercel from the status context `state`. "
                 "Never merge a PR whose diff contains agent task artifacts (ATTEMPTS.md, RESULT.md, "
                 "CHECKPOINT.md, TASK.md, VERIFIED.md, error.log, codex.log, fix.tsv, pr.tsv, pending-*.tsv, "
                 ".metadata_never_index, evidence/): remove them from the branch first.")


def _verify_pr(url: str) -> str:
    return ("#!/bin/bash\nset -euo pipefail\ncd \"$(dirname \"$0\")\"\n"
            "head -1 RESULT.md | grep -Eq '^STATUS: (SUCCESS|BLOCKED)'\n"
            "test -s evidence/followup.tsv\n"
            f"grep -q '{url}' evidence/followup.tsv\n"
            "grep -Eq $'\\t(merged|open-green-held|closed|already-merged|conflict-resolved|blocked-upstream)\\t' evidence/followup.tsv\n")


def _verify_generic(needle: str) -> str:
    return ("#!/bin/bash\nset -euo pipefail\ncd \"$(dirname \"$0\")\"\n"
            "head -1 RESULT.md | grep -Eq '^STATUS: SUCCESS'\n"
            f"test -s {needle}\n")


def gh_pr_state(url: str) -> str:
    """OPEN, MERGED, CLOSED, or '' when unknown. Read-only `gh pr view`, 10 s timeout, never raises.
    First live run (T-10147, Nov 21 09:34 ET) refreshed vouch #139, merged 3 h earlier."""
    try:
        import subprocess
        res = subprocess.run(["gh", "pr", "view", url, "--json", "state", "-q", ".state"],
                             capture_output=True, text=True, timeout=10)
        return (res.stdout or "").strip().upper() if res.returncode == 0 else ""
    except Exception:
        return ""


def plan_followups(queue: Path, now=None, since=None, pr_state_fn=None) -> list:
    """Deterministic follow-up specs from recent results. Read-only."""
    pr_state_fn = pr_state_fn or gh_pr_state
    queue = Path(queue)
    t_now = _now(now)
    since = since if since is not None else t_now - 6 * 3600
    seen = _seen(queue)
    specs = []
    open_text = ""  # PR URLs already named by a queued ticket are not followed up again
    for sub in ("ready", "next-queue"):
        for t in (queue / sub).glob("T-*/TASK.md"):
            open_text += _read(t, 8000)
    gem = 0
    for folder, stage, text in _recent_results(queue, since, t_now):
        fam = family(folder.name)
        sigs = signature(text) if stage == "BLOCKED" else []
        prs = ["https://github.com/%s/pull/%s" % m for m in PR_URL.findall(text)]
        prs = list(dict.fromkeys(prs))
        if stage == "BLOCKED" and prs and fam in ("pr_merge", "code_pr", "code_tests", "pr_refresh"):
            # Only conflicts get a follow-up: merge sweeps already recheck pending checks every few
            # hours (287 pr_merge attempts in 72 h), but they never resolve conflicts.
            kind = "pr-refresh" if "pr_conflict" in sigs else ""
            for url in prs[:2]:
                if not kind:
                    break
                key = f"{kind}|{url}"
                if key in seen or url in open_text:
                    continue
                if pr_state_fn(url) in ("MERGED", "CLOSED"):
                    _mark_seen(queue, key, "", "skipped: PR no longer open")
                    seen.add(key)
                    continue
                n = url.rsplit("/", 1)[-1]
                repo = url.split("github.com/")[1].split("/pull/")[0]
                if repo.lower() in {"rodneyg/safe", "rodneyg/safeapi"}:
                    _mark_seen(queue, key, "", "skipped: repo in merge exclusions")
                    seen.add(key)
                    continue
                pb = "pr-refresh" if kind == "pr-refresh" else "pr-merge"
                title = (f"Resolve conflicts on {repo} PR #{n} and merge when green" if kind == "pr-refresh"
                         else f"Recheck {repo} PR #{n} checks and merge when green")
                specs.append({
                    "key": key, "slug": f"followup-{kind}-{repo.split('/')[-1].lower()}-{n}",
                    "title": title, "estimate": 20, "lane": "headless", "model": "gpt-6.2-sol", "value": "B",
                    "not_before_min": 20 if kind == "pr-recheck" else 0,
                    "body": (f"Follow-up generated by tools/outcome_engine.py from {folder.name} (STATUS BLOCKED, "
                             f"signature {','.join(sigs)}). PR: {url}\n\n" + PLAYBOOK_NOTE.format(pb=pb) +
                             "\n\nSteps: read the PR state with `gh pr view`. If already merged or closed, record it. "
                             + ("Rebase onto the default branch in an isolated clone under this folder, keep both sides' "
                                "behavior, run the repo tests, push with --force-with-lease against the recorded head. "
                                if kind == "pr-refresh" else "") +
                             "If real CI is green and the PR is mergeable and its body passes "
                             "`python3 ~/agent-queue/tools/pr_body_check.py`, merge it. If the PR has a HOLD note or "
                             "another job owns it, do not merge: record open-green-held.\n\n"
                             "Write evidence/followup.tsv with header `pr_url\tstate\tevidence` and one row: the PR URL, "
                             "one of merged|open-green-held|closed|already-merged|conflict-resolved|blocked-upstream, and the "
                             "merge SHA or check URL. Then RESULT.md (STATUS: SUCCESS when merged/already-merged/closed/"
                             "conflict-resolved, else STATUS: BLOCKED with the exact remaining blocker)."),
                    "verify": _verify_pr(url), "source": folder.name, "playbook": pb,
                })
        if stage == "VERIFIED" and fam == "gemini_review":
            m = re.search(r"(\d+)\s+(actionable|high[- ]risk|medium[- ]risk)\s+(issues?|findings?)", text, re.I)
            hi = re.search(r"\b([1-9]\d*)\s+high[- ]risk", text, re.I)
            count = int(m.group(1)) if m else 0
            launch_product = re.search(r"safedose|vouch|screenhawk|templetoss", folder.name)
            if (count >= 2 or hi) and launch_product and gem < 2 and f"gemini-fix|{folder.name}" not in seen:
                gem += 1
                specs.append({
                    "key": f"gemini-fix|{folder.name}", "slug": f"followup-fix-gemini-findings-{folder.name.split('-')[1]}",
                    "title": f"Fix the actionable findings from Gemini review {folder.name.split('-', 2)[0]}-{folder.name.split('-')[1]}",
                    "estimate": 30, "lane": "headless", "model": "gpt-6.2-sol", "value": "C",
                    "body": (f"Follow-up generated by tools/outcome_engine.py. The Gemini review in ~/{folder.name}/RESULT.md "
                             f"reported {count or 'high-risk'} actionable findings that no ticket consumed (Nov 16-21 history: "
                             "only 13 of 307 Gemini results fed any later ticket). Read that RESULT.md and its evidence/. For each "
                             "finding that still reproduces on the default branch, fix it with a test in an isolated clone and "
                             "open ONE PR per repo in the mandatory PR format; skip findings already fixed on main and say why.\n\n"
                             "Write evidence/findings.tsv (finding, repo, still_reproduces yes/no, pr_url or reason)."),
                    "verify": _verify_generic("evidence/findings.tsv"), "source": folder.name, "playbook": "",
                })
    stats = load_stats(queue) or {}
    day = dt.datetime.fromtimestamp(t_now).strftime("%Y%m%d")
    pivots = 0
    for lp in stats.get("loops") or []:
        fam, sig = lp.get("family"), lp.get("signature")
        if sig in RODNEY_SIGS:
            continue  # handled by rodney_triggers
        if sig == "needs_signin":
            key = f"instinct-batch|{day}"
            if key in seen:
                continue
            chans = sorted((stats.get("signin_channels") or {}).keys())
            specs.append({
                "key": key, "slug": f"followup-instinct-signed-in-channels-{day}",
                "title": "Prepare one Instinct handoff packet for signed-in channels, do not send",
                "estimate": 15, "lane": "headless", "model": "gpt-6.1-terra", "value": "B",
                "body": ("Follow-up generated by tools/outcome_engine.py. Headless tickets hit `needs sign-in` "
                         f"{lp.get('count')} times in 24 h ({', '.join(lp.get('tasks', [])[:8])}). Channels: {', '.join(chans) or 'see tasks'}. "
                         "Browser jobs on Rodney's signed-in accounts go to Instinct by iMessage (standing rule). Read "
                         "~/agent-queue/playbooks/agent-handoff.md. Build ONE handoff: for each channel, the product, the exact "
                         "listing/post text already drafted in those task folders, the target URL, and the proof Instinct must "
                         "return (live listing URL or submission confirmation). Never include local file paths in the "
                         "message to Instinct: inline the text. Do NOT send it: save the exact proposed message in evidence/handoff.md for the parent agent to review and send.\n\n"
                         "Write evidence/handoff.tsv (channel, product, target_url, status=drafted-not-sent)."),
                "verify": _verify_generic("evidence/handoff.tsv"), "source": "outcome_engine loops", "playbook": "agent-handoff",
            })
            continue
        if fam == "handoff" or sig in ("duplicate_slug", "lane_mismatch"):
            continue  # demoted in dispatch; the fix belongs to the generator or a Messages-capable lane
        if is_job_app(fam):
            continue  # Rodney t1103u: never open a try-a-different-approach ticket for applications
        key = f"pivot|{fam}|{sig}|{day}"
        if key in seen or pivots >= 2 or sum(1 for k in seen if k.startswith("pivot|") and k.endswith(day)) >= 2:
            continue
        pivots += 1
        specs.append({
            "key": key, "slug": f"followup-pivot-{fam.replace('_', '-')}-{sig.replace('_', '-')}"[:70].rstrip("-"),
            "title": f"Pivot {fam.replace('_', ' ')}: same blocker ({sig}) {lp.get('count')} times in 24h",
            "estimate": 20, "lane": "headless", "model": "gpt-6.1-terra", "value": "C",
            "body": (f"Follow-up generated by tools/outcome_engine.py (diminishing returns). Family `{fam}` was blocked by "
                     f"`{sig}` {lp.get('count')} times in 24 h with no verified success since: {', '.join(lp.get('tasks', [])[:8])}. "
                     "Read those RESULT.md files and LESSONS.md. Do NOT retry the same approach. Propose and test the cheapest "
                     "different approach or source that avoids this blocker (another platform, a pre-screened list instead of "
                     "sourcing+acting in one ticket, an API instead of a form, a different lane). Execute one small proof of the "
                     "new approach. Write evidence/pivot.tsv (old_approach, blocker, new_approach, proof_url_or_result, "
                     "recommend scale|stop) and append one LESSONS.md line."),
            "verify": _verify_generic("evidence/pivot.tsv"), "source": "outcome_engine loops", "playbook": "",
        })
    # one per key, capped
    uniq, keys = [], set()
    for s in specs:
        if s["key"] in keys:
            continue
        keys.add(s["key"])
        uniq.append(s)
    return uniq[:MAX_FOLLOWUPS_PER_RUN]


def stage_followups(queue: Path, specs: list, log=None, dry_run: bool = False, stage_fn=None, promote_fn=None) -> list:
    """Stage through overnight_topup.stage_specs (the existing writer + lint), then promote."""
    if not specs:
        return []
    queue = Path(queue)
    if stage_fn is None:
        import overnight_topup
        stage_fn = overnight_topup.stage_specs
    staged = stage_fn(queue, [dict(s) for s in specs], want_minutes=10 ** 6, log=log, dry_run=dry_run,
                      max_jobs=len(specs))
    by_slug = {s["slug"]: s for s in specs}
    for item in staged or []:
        spec = by_slug.get(item.get("slug"))
        if not spec:
            continue
        folder = Path(item.get("folder"))
        if not dry_run and folder.is_dir():
            try:
                (folder / "PROVENANCE").write_text(
                    f"origin=mini\nsource={spec['source']}\ngenerator=outcome_engine.py\nkey={spec['key']}\n")
                if spec.get("playbook"):
                    (folder / "PLAYBOOK").write_text(spec["playbook"] + "\n")
                nb = int(spec.get("not_before_min") or 0)
                if nb:
                    when = dt.datetime.now() + dt.timedelta(minutes=nb)
                    (folder / "NOT_BEFORE").write_text(when.strftime("%Y-%m-%d %H:%M") + "\n")
            except OSError:
                pass
            _mark_seen(queue, spec["key"], item.get("id", ""), spec["title"])
    if not dry_run and staged:
        try:
            if promote_fn is None:
                import promote_next_queue
                promote_fn = promote_next_queue.promote
            promote_fn(queue, log=log)
        except Exception as error:  # noqa: BLE001
            if log:
                log("watchdog", "outcome-engine-promote-error", f"{type(error).__name__}: {error}")
    return staged or []


# ---------------------------------------------------------------- Rodney triggers

def plan_rodney_triggers(queue: Path, now=None) -> list:
    """Only surface explicit, complete request packets, never infer legal/ID facts from prose.

    RODNEY_ASK.json: category in allowed list, question, context, evidence_url. The packet
    must belong to a blocked attempt and match >=3 blockers in 24h; guard reclassifies it.
    This writes no outgoing message, it uses the existing needs-rodney gate only.
    """
    queue = Path(queue)
    stats = load_stats(queue) or {}
    t_now = _now(now)
    seen = _seen(queue)
    out = []
    allowed = {"purchase", "legal signature", "ID verification or passkey", "send in Rodney's name", "fact only Rodney knows"}
    material = {b.get("signature") for b in stats.get("blockers_24h", []) if b.get("count", 0) >= 3}
    for folder, stage, text in _recent_results(queue, t_now - 86400, t_now):
        if stage != "BLOCKED" or not material.intersection(signature(text)):
            continue
        try:
            packet = json.loads((folder / "RODNEY_ASK.json").read_text())
        except (OSError, ValueError):
            continue
        cat = packet.get("category")
        q, ctx, url = (str(packet.get(k) or "").strip() for k in ("question", "context", "evidence_url"))
        if cat not in allowed or not q or not ctx or not url.startswith("https://"):
            continue
        key = "rodney|" + folder.name
        if key not in seen:
            out.append({"key": key, "question": q, "context": ctx + " Evidence: " + url,
                        "signature": signature(text)[0], "category": cat})
    return out


def rodney_triggers(queue: Path, dry_run: bool = False, ask_fn=None, now=None) -> list:
    queue = Path(queue)
    plans = plan_rodney_triggers(queue, now=now)
    done = []
    for p in plans:
        if dry_run:
            done.append({**p, "result": "dry-run"})
            continue
        if ask_fn is None:
            import needs_rodney_guard
            ask_fn = needs_rodney_guard.append_ask
        res = ask_fn(p["question"], context=p["context"], task="outcome_engine", agent="outcome_engine", queue=queue)
        _mark_seen(queue, p["key"], "", (res or {}).get("status", ""))
        done.append({**p, "result": (res or {}).get("status", "")})
    return done


# ---------------------------------------------------------------- dispatcher hook

def _state(queue: Path) -> dict:
    try:
        return json.loads((queue / STATE_REL).read_text())
    except (OSError, ValueError):
        return {}


def _save_state(queue: Path, st: dict):
    path = queue / STATE_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(st, indent=1))


def after_pass(queue: Path = QUEUE_DEFAULT, log=None, now=None) -> dict:
    """Throttled: learn every 30 min, follow-ups every 10 min. Never raises."""
    queue = Path(queue)
    out = {}
    try:
        if (queue / "OUTCOME_ENGINE_OFF").exists():
            return {"off": True}
        t = _now(now)
        st = _state(queue)
        if t - float(st.get("learned", 0)) >= LEARN_EVERY_S:
            stats = learn(queue, now=t)
            out["routed"] = len(route_ready(queue, stats))
            st["learned"] = t
            out["learned"] = len(stats.get("families", {}))
            if log:
                log("watchdog", "outcome-engine-learn", f"families={out['learned']} loops={len(stats.get('loops') or [])} order={','.join(stats.get('ev_order', [])[:5])}")
        if t - float(st.get("followed", 0)) >= FOLLOW_EVERY_S:
            since = float(st.get("followed") or (t - 6 * 3600))
            specs = plan_followups(queue, now=t, since=since - 120)
            staged = stage_followups(queue, specs, log=log)
            trig = rodney_triggers(queue, now=t)
            st["followed"] = t
            out["followups"] = len(staged)
            out["rodney"] = len(trig)
            if log and (staged or trig):
                log("watchdog", "outcome-engine-followups", f"staged={len(staged)} rodney_asks={len(trig)}")
        _save_state(queue, st)
    except Exception as error:  # noqa: BLE001
        if log:
            log("watchdog", "outcome-engine-error", f"{type(error).__name__}: {error}")
        out["error"] = f"{type(error).__name__}: {error}"
    return out


def report(stats: dict) -> str:
    lines = [f"Outcome engine stats {stats.get('generated')} (window {stats.get('window_h')}h)",
             f"{'family':18s} {'n':>5s} {'ver%':>5s} {'blk%':>5s} {'min':>5s} {'outc':>5s} {'pts':>7s} {'EV/min':>7s} state"]
    for fam in sorted(stats.get("families", {}), key=lambda f: -stats["families"][f]["n"]):
        s = stats["families"][fam]
        n = s["n"] or 1
        lines.append(f"{fam:18s} {s['n']:5d} {100*s['verified']/n:5.0f} {100*s['blocked']/n:5.0f} {s['avg_minutes']:5.1f} "
                     f"{s['outcomes']:5d} {s['points']:7.1f} {s['ev_per_min']:7.3f} {s['state']} {s.get('why','')}")
    lines.append("Active blocker loops:")
    for lp in stats.get("loops") or []:
        lines.append(f"  {lp['family']} x {lp['signature']}: {lp['count']} in 24h, e.g. {', '.join(lp['tasks'][:3])}")
    lines.append("EV order: " + " > ".join(stats.get("ev_order") or []))
    return "\n".join(lines)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["learn", "report", "followups", "triggers", "pass"])
    ap.add_argument("--queue", default=str(QUEUE_DEFAULT))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--since-hours", type=float, default=6.0)
    a = ap.parse_args(argv)
    q = Path(a.queue)
    sys.path.insert(0, str(q / "tools"))
    pr = lambda *x: print("\t".join(map(str, x)), flush=True)
    if a.cmd == "learn":
        print(report(learn(q)))
    elif a.cmd == "report":
        print(report(load_stats(q) or learn(q, write=False)))
    elif a.cmd == "followups":
        specs = plan_followups(q, since=time.time() - a.since_hours * 3600)
        for s in specs:
            pr(s["key"], s["slug"], s["title"])
        if not a.dry_run:
            staged = stage_followups(q, specs, log=pr)
            pr("staged", len(staged))
    elif a.cmd == "triggers":
        for t in rodney_triggers(q, dry_run=a.dry_run):
            pr(t["key"], t["result"], t["question"])
    elif a.cmd == "pass":
        print(json.dumps(after_pass(q, log=pr)))


if __name__ == "__main__":
    main()
